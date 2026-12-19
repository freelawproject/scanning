/**
 * The blocking review: every open blocking card of one volume, one
 * after the next.
 *
 * One section per opinion (opinion_blocking_review.html). The script
 * asks the cards endpoint for each opinion's cards, draws the crop of
 * each from the redacted PDF with pdf.js, and answers a card through
 * the review page's own endpoints: a chosen or typed word is a text
 * edit of the block (the one "Edit text" writes), a "looks right" is
 * the dismissal of the page's card, and the approval is the approval.
 * After every write the cards of the opinion are asked for again, so
 * what the page shows is always the stamped document and its two
 * revisions, which every write names.
 *
 * The crop is an estimate: no engine draws a box below the block, so
 * the server guesses the line from the word's place in the text
 * (blocking_review.crop_of), and the highlight is widened over it.
 *
 * Keys: ArrowDown and ArrowUp move down and up the rows of the card in
 * view, Return chooses the focused row; in the typed row, Return sends
 * what was typed.
 */
(function () {
    'use strict';

    /** The PDF page is drawn at this many pixels per point. */
    var SCALE = 2;

    var root = null;
    /** The level the page walks: 'blocking', or 'warning' for the
     *  warnings review, which gates nothing (``data-level``). */
    var level = 'blocking';

    /** The confirm of an approval (#499). The approval sends the
     *  approved text to the case-law block tagger on RunPod, a paid
     *  job, so the page asks first, the rule of the paid buttons of
     *  step 1, and the "Approve all ready" button asks once for its
     *  whole chain. Nothing to ask where the server says the stage is
     *  off (``data-tagger-on-approval``): the approval then starts no
     *  run, and a confirm that named a cost would promise one. */
    function confirmApproval(count) {
        if (!root || root.dataset.taggerOnApproval !== '1') { return true; }
        var asked = count > 1
            ? 'Approve the text of these ' + count + ' opinions and send each '
                + 'to the case-law block tagger on RunPod?'
            : 'Approve the text of this opinion and send it to the case-law '
                + 'block tagger on RunPod?';
        return window.confirm(asked + ' This will incur costs $$$.');
    }

    /** The card rows (``data-mode="rows"``, the volunteers' page): an
     *  answer is stored on its ``OpinionCard`` row and written later by
     *  ``apply_card_answers``, so nothing here edits the text, settles a
     *  page or approves. */
    var rowsMode = false;
    var sections = [];

    function el(tag, className, text) {
        var node = document.createElement(tag);
        if (className) { node.className = className; }
        if (text !== undefined && text !== null) { node.textContent = text; }
        return node;
    }

    function note(text, tone) {
        return el('p', 'bk-note' + (tone ? ' bk-' + tone : ''), text);
    }

    /** A rejected request answers like a refused one, so a chain of
     *  writes goes on past it and the page shows the reason. */
    function failed(error) {
        return { ok: false, data: { message: 'The request did not reach the server: ' + error.message } };
    }

    function getJson(url) {
        return fetch(url, { credentials: 'same-origin' }).then(function (response) {
            return response.json().then(function (data) {
                return { ok: response.ok, data: data };
            });
        }).catch(failed);
    }

    function postJson(url, body) {
        return fetch(url, {
            method: 'POST',
            credentials: 'same-origin',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': csrfToken()
            },
            body: JSON.stringify(body || {})
        }).then(function (response) {
            return response.json().catch(function () { return {}; }).then(function (data) {
                return { ok: response.ok, data: data };
            });
        }).catch(failed);
    }

    function fold(text) {
        return text.replace(/\s+/g, ' ').trim();
    }

    /** The CSRF token of the page, from the field the template renders. */
    function csrfToken() {
        var field = document.querySelector('[name=csrfmiddlewaretoken]');
        return field ? field.value : '';
    }

    /** The key a card keeps across reloads: its kind, page, block and
     *  place. The block is its box in points, never its id: the ids
     *  number the kept blocks of the page, so a "Not text" drop moves
     *  every later block's id down by one, and a kept mark keyed by
     *  id would land on another block's word. The place is the base
     *  position the card answers for (a gap's, marked, since it
     *  starts where the word after it starts; a word of a run with
     *  its place in the run), because every rebuild renews the
     *  finding rows and an edit before the word moves its offset, and
     *  a kept word must still be kept after an answer elsewhere
     *  rebuilt the opinion. A card with no position (a block, a
     *  single block, a link) is one per block or per check. */
    function keyOf(card) {
        var block = card.box_pt
            ? card.box_pt.map(function (v) { return Math.round(v * 10) / 10; }).join(',')
            : '';
        var place;
        if (card.position !== undefined && card.position !== null) {
            place = (card.gap ? 'gap@' : 'p') + card.position
                + (card.run_index !== undefined && card.run_index !== null ? 'r' + card.run_index : '');
        } else {
            place = card.check || ('s' + (card.start || 0) + ':' + (card.length || 0));
        }
        return [card.kind, card.page_in_opinion, block, place].join(':');
    }

    // ── one opinion ──────────────────────────────────────────────────
    function Section(node) {
        this.node = node;
        this.cardsUrl = node.dataset.cardsUrl;
        this.pdfUrlEndpoint = node.dataset.pdfUrlEndpoint;
        this.editTextUrl = node.dataset.editTextUrl;
        this.editDropUrl = node.dataset.editDropUrl;
        this.approveUrl = node.dataset.approveUrl;
        this.withdrawUrl = node.dataset.withdrawUrl;
        this.reviewUrl = node.dataset.reviewUrl;
        /** What was answered here, each with the card it answered and
         *  its undo, the review page's own: the edit withdrawn, the card
         *  reopened. The card stays on the page, greyed, in its place,
         *  with the Undo on it. */
        this.answers = [];
        this.cardsNode = node.querySelector('[data-role="cards"]');
        this.metaNode = node.querySelector('[data-role="meta"]');
        this.approveButton = node.querySelector('[data-role="approve"]');
        this.opinion = null;
        this.cards = [];
        this.kept = {};
        this.skipped = {};
        // The cards a saved skip released, by key (the rows mode).
        this.skippedCards = {};
        /** The findings a settle is dismissing, by pk. */
        this.settling = {};
        this.answered = 0;
        this.pdf = null;
        this.pages = {};
        this.approved = false;
        var self = this;
        this.approveButton.addEventListener('click', function () {
            if (confirmApproval(1)) { self.approve(); }
        });
    }

    /** Ask for the cards again. ``cause`` is the answer whose write
     *  brought the reload about, when one did: a dismissal settle sends
     *  on the way is that answer's doing, and its Undo takes it back. */
    Section.prototype.load = function (cause) {
        var self = this;
        return getJson(this.cardsUrl).then(function (answer) {
            if (!answer.ok) {
                self.cardsNode.replaceChildren(note(answer.data.message || 'The cards did not load.', 'error'));
                self.cards = [];
                return;
            }
            self.opinion = answer.data.opinion;
            self.cards = answer.data.cards;
            if (rowsMode) {
                // A stored answer is an answered card, with its Undo:
                // the row's answer taken back.
                self.answers = self.cards.filter(function (card) { return card.stored !== null; })
                    .map(function (card) {
                        var label = card.flagged
                            ? 'set aside: ' + card.stored
                            : (card.applied ? 'applied: ' : 'answered: ')
                                + (card.drop ? 'not text' : '"' + shorten(card.stored) + '"');
                        return {
                            card: card,
                            label: label,
                            undo: card.applied ? null : { url: card.answer_url, body: { answer: null } }
                        };
                    });
                self.cards = self.cards.filter(function (card) { return card.stored === null; });
                // A card skipped here was released on the server, so the
                // person's list no longer sends it: it stays on the page,
                // with its Undo, until the page is left.
                var shown = {};
                self.cards.forEach(function (card) { shown[keyOf(card)] = true; });
                Object.keys(self.skippedCards).forEach(function (key) {
                    if (!shown[key]) { self.cards.push(self.skippedCards[key]); }
                });
            }
            // The open blocking cards, whatever this page walks: the
            // approval stays behind the gate.
            self.blockingOpen = answer.data.blocking_open || 0;
            self.render();
            return self.settle(cause);
        }).catch(function (error) {
            self.cardsNode.replaceChildren(note('The cards did not load: ' + error.message, 'error'));
        });
    };

    /** The cards a person has not answered or kept. */
    Section.prototype.open = function () {
        var self = this;
        return this.cards.filter(function (card) { return !self.kept[keyOf(card)]; });
    };

    Section.prototype.render = function () {
        var self = this;
        var nodes = [];
        if (this.approved) {
            nodes.push(note('Approved.', 'ok'));
        } else if (rowsMode && !this.cards.length && !this.answers.length) {
            // No approval is offered here: the cards page stores answers.
            nodes.push(note('No card of this filter is left in this opinion.', 'ok'));
        } else if (!rowsMode && !this.cards.length) {
            nodes.push(note('No blocking card is open. The text can be approved.', 'ok'));
        } else {
            // The open cards and the answered ones together, in the
            // order of the page: an answered card keeps its place.
            var entries = this.cards.map(function (card) { return { card: card, answer: null }; })
                .concat(this.answers.map(function (answer) { return { card: answer.card, answer: answer }; }));
            entries.sort(function (a, b) {
                return (a.card.page_in_opinion - b.card.page_in_opinion)
                    || ((a.card.start || 0) - (b.card.start || 0));
            });
            entries.forEach(function (entry, index) {
                nodes.push(cardNode(self, entry.card, index + 1, entries.length, entry.answer));
            });
        }
        this.cardsNode.replaceChildren.apply(this.cardsNode, nodes);
        this.metaNode.textContent = (this.opinion ? this.opinion.page_count + ' pages · ' : '')
            + this.open().length + ' card(s) open';
        this.approveButton.disabled = this.approved || this.cards.length > 0
            || (level === 'warning' && this.blockingOpen > 0);
        this.cards.concat(this.answers.map(function (a) { return a.card; })).forEach(function (card) {
            if (card.kind !== 'link' && card.crop) { drawCrop(self, card); }
        });
        countAll();
    };

    Section.prototype.reload = function (cause) {
        return this.load(cause).then(function () { focusNextCard(); });
    };

    /** Write the text of a block, the edit "Edit text" writes. */
    /** Store an answer on a card's row (the rows mode): the words for
     *  the card's place, written into the text later by the apply. */
    Section.prototype.store = function (card, value, node, body) {
        var self = this;
        var state = node.querySelector('.bk-state');
        state.textContent = 'saving…';
        return postJson(card.answer_url, body || { answer: value }).then(function (answer) {
            if (!answer.ok) {
                state.textContent = answer.data.message || 'The answer was refused.';
                state.classList.add('bk-error');
                return;
            }
            self.answered += 1;
            return self.reload();
        });
    };

    Section.prototype.write = function (card, text, node) {
        var self = this;
        var state = node.querySelector('.bk-state');
        state.textContent = 'writing…';
        return postJson(this.editTextUrl, {
            page_in_opinion: card.page_in_opinion,
            group_id: card.group_id,
            text: text,
            // The span judged: a word card answers its word, and the
            // block's other open words stay open; a block card
            // answers the block.
            span: card.kind === 'word'
                ? [card.start, card.start + card.length] : null,
            glue_revision: this.opinion.glue_revision,
            edit_revision: this.opinion.edit_revision
        }).then(function (answer) {
            if (!answer.ok) {
                state.textContent = answer.data.message || 'The edit was refused.';
                state.classList.add('bk-error');
                return;
            }
            self.answered += 1;
            var entry = null;
            if (answer.data.edit_id) {
                entry = {
                    card: card,
                    label: 'written as "' + shorten(text) + '"',
                    undo: { url: self.withdrawUrl, body: { edit_id: answer.data.edit_id } }
                };
                self.answers.push(entry);
            }
            return self.reload(entry);
        });
    };

    /** Take the whole block out of the text: it is not text of the
     *  opinion (the bleed-through of the page behind, a stray mark).
     *  The ``DROP`` edit of the review page, with the same Undo. */
    Section.prototype.drop = function (card, node) {
        var self = this;
        var state = node.querySelector('.bk-state');
        state.textContent = 'taking the block out…';
        return postJson(this.editDropUrl, {
            page_in_opinion: card.page_in_opinion,
            group_id: card.group_id,
            glue_revision: this.opinion.glue_revision,
            edit_revision: this.opinion.edit_revision
        }).then(function (answer) {
            if (!answer.ok) {
                state.textContent = answer.data.message || 'The edit was refused.';
                state.classList.add('bk-error');
                return;
            }
            self.answered += 1;
            var entry = null;
            if (answer.data.edit_id) {
                entry = {
                    card: card,
                    label: 'taken out of the text as not text',
                    undo: { url: self.withdrawUrl, body: { edit_id: answer.data.edit_id } }
                };
                self.answers.push(entry);
            }
            return self.reload(entry);
        });
    };

    /** Dismiss the finding of a card: what is shown is right.
     *  ``keys`` names the kept cards the dismissal closes, so its Undo
     *  can open them again; they leave ``kept`` once it is sent, or a
     *  card a curator restores elsewhere would be matched by them on
     *  the next reload and dismissed again with no click. ``cause`` is
     *  the answer whose reload settled this finding, when one did: the
     *  dismissal is listed under that answer, and that answer's Undo
     *  restores it too, or the word the edit put back would come back
     *  with its page's card closed and the approval open. */
    Section.prototype.dismiss = function (card, node, keys, cause) {
        var self = this;
        var state = node ? node.querySelector('.bk-state') : null;
        if (!card.dismiss_url) {
            if (state) { state.textContent = 'This card has no dismissal here; open the document.'; }
            return Promise.resolve();
        }
        if (state) { state.textContent = 'dismissing the card…'; }
        return postJson(card.dismiss_url, {}).then(function (answer) {
            if (!answer.ok) {
                if (state) {
                    state.textContent = answer.data.message || 'The dismissal was refused.';
                    state.classList.add('bk-error');
                }
                return;
            }
            self.answered += 1;
            var closed = keys || [keyOf(card)];
            closed.forEach(function (key) { delete self.kept[key]; });
            if (card.restore_url) {
                var entry = {
                    card: card,
                    label: 'kept as shown, the page\'s card closed',
                    undo: { url: card.restore_url, body: {} },
                    keys: closed,
                    cause: cause || null
                };
                self.answers.push(entry);
                if (cause) { (cause.settled = cause.settled || []).push(entry); }
            }
            return self.reload(cause);
        });
    };

    /** Send the dismissal of every finding whose cards are all kept.
     *  A keep sends it at the click when it is the last of its
     *  finding; after an answer elsewhere rebuilt the opinion, the
     *  cards come back with new findings and the kept ones among
     *  them are matched by their place, so a finding that is now all
     *  kept is closed here, once. */
    Section.prototype.settle = function (cause) {
        var self = this;
        // A row's answer settles nothing until the apply writes it.
        if (rowsMode) { return Promise.resolve(); }
        var byFinding = {};
        this.cards.forEach(function (card) {
            if (!card.finding_pk) { return; }
            (byFinding[card.finding_pk] = byFinding[card.finding_pk] || []).push(card);
        });
        var due = Object.keys(byFinding).filter(function (pk) {
            return !self.settling[pk] && byFinding[pk].every(function (card) { return self.kept[keyOf(card)]; });
        });
        if (!due.length) { return Promise.resolve(); }
        var pk = due[0];
        var cards = byFinding[pk];
        this.settling[pk] = true;
        var node = this.cardsNode.querySelector('[data-key="' + keyOf(cards[0]) + '"]');
        return this.dismiss(cards[0], node, cards.map(keyOf), cause).then(function () {
            delete self.settling[pk];
        });
    };

    /** Take one answer back: the review page's own undo. The cards are
     *  asked for again afterwards, the rule of every write here. An
     *  edit whose reload settled a page's card takes that dismissal
     *  back first (``settled``), because the dismissal is stored by
     *  page and check and outlives every rebuild: left standing, the
     *  word the Undo puts back would get no card. */
    Section.prototype.undo = function (entry) {
        var self = this;
        var index = this.answers.indexOf(entry);
        if (index >= 0) { this.answers.splice(index, 1); }
        if (entry.cause && entry.cause.settled) {
            // Taken back on its own: its cause no longer owns it.
            entry.cause.settled = entry.cause.settled.filter(function (d) { return d !== entry; });
        }
        // A dismissal undone reopens the cards it closed: none is kept.
        (entry.keys || []).forEach(function (key) { delete self.kept[key]; });
        var settled = (entry.settled || []).filter(function (d) { return self.answers.indexOf(d) >= 0; });
        entry.settled = [];
        return settled.reduce(function (chain, d) {
            return chain.then(function () { return self.undoOne(d); });
        }, Promise.resolve()).then(function () {
            return self.undoOne(entry);
        }).then(function (ok) {
            if (ok) { return self.reload(); }
        });
    };

    /** Send one answer's undo and count it; the error, if any, goes on
     *  the page and the entry stays listed. */
    Section.prototype.undoOne = function (entry) {
        var self = this;
        var index = this.answers.indexOf(entry);
        if (index >= 0) { this.answers.splice(index, 1); }
        return postJson(entry.undo.url, entry.undo.body).then(function (answer) {
            if (!answer.ok) {
                self.answers.push(entry);
                self.cardsNode.insertBefore(note(answer.data.message || 'The undo was refused.', 'error'), self.cardsNode.firstChild);
                return false;
            }
            self.answered = Math.max(0, self.answered - 1);
            return true;
        });
    };

    /** Release a card kept or skipped here, before anything was
     *  written: it is open again. */
    Section.prototype.release = function (card) {
        delete this.kept[keyOf(card)];
        delete this.skipped[keyOf(card)];
        delete this.skippedCards[keyOf(card)];
        this.render();
        countAll();
        var node = this.cardsNode.querySelector('[data-key="' + keyOf(card) + '"]');
        if (node) { setActive(node); }
    };

    /** A card kept as shown: the word, the block or the single-engine
     *  block reads right. The page's finding counts every such card
     *  of the page (one ``NO_MAJORITY`` row for its word and block
     *  cards, one ``SINGLE_ENGINE`` row for its single cards), so it
     *  is dismissed once every card of that finding is kept, never
     *  before: a dismissal closes them all. */
    Section.prototype.keep = function (card, node) {
        var self = this;
        if (rowsMode) { return this.store(card, shownValue(card), node); }
        this.kept[keyOf(card)] = true;
        node.classList.add('bk-done');
        node.querySelector('.bk-state').textContent = 'kept as shown';
        var siblings = this.cards.filter(function (other) {
            return other.finding_pk === card.finding_pk;
        });
        var allKept = siblings.every(function (other) { return self.kept[keyOf(other)]; });
        if (allKept) { return this.dismiss(card, node, siblings.map(keyOf)); }
        node.querySelector('.bk-state').textContent = 'kept as shown; the page\'s card closes once its other cards are answered';
        this.render();
        countAll();
        focusNextCard();
        return Promise.resolve();
    };

    function shorten(text) {
        return text.length > 60 ? text.slice(0, 57) + '…' : text;
    }

    /** Whether the opinion can be approved from here: loaded, not
     *  approved yet, and no card left, link cards included. */
    Section.prototype.ready = function () {
        return !!this.opinion && !this.approved && this.cards.length === 0
            && (level !== 'warning' || this.blockingOpen === 0);
    };

    Section.prototype.approve = function () {
        var self = this;
        if (!this.opinion) { return Promise.resolve(); }
        this.approveButton.disabled = true;
        return postJson(this.approveUrl, {
            glue_revision: this.opinion.glue_revision,
            edit_revision: this.opinion.edit_revision
        }).then(function (answer) {
            if (!answer.ok) {
                self.cardsNode.replaceChildren(note(answer.data.message || 'The approval was refused.', 'error'));
                self.approveButton.disabled = false;
                return;
            }
            self.approved = true;
            self.node.classList.add('bk-approved');
            // The approval stands either way; a warning says the
            // tagger did not start, and the review page is the retry.
            var warned = answer.data.level === 'warning';
            self.cardsNode.replaceChildren(note(answer.data.message || 'Approved.', warned ? 'warn' : 'ok'));
            self.metaNode.textContent = warned ? 'approved, tagger not started' : 'approved';
            countAll();
            focusNextCard();
        });
    };

    // ── the ready list ───────────────────────────────────────────────
    /** One opinion of the filter with nothing open, listed under the
     *  cards: the server rendered its approval address and the two
     *  revisions of its text. */
    function Ready(node) {
        this.node = node;
        this.approveUrl = node.dataset.approveUrl;
        this.glueRevision = parseInt(node.dataset.glueRevision, 10);
        this.editRevision = parseInt(node.dataset.editRevision, 10);
        this.state = node.querySelector('[data-role="state"]');
        this.button = node.querySelector('[data-role="approve-one"]');
        this.approved = false;
        var self = this;
        this.button.addEventListener('click', function () {
            if (confirmApproval(1)) { self.approve().then(countAll); }
        });
    }

    Ready.prototype.ready = function () { return !this.approved; };

    Ready.prototype.approve = function () {
        var self = this;
        this.button.disabled = true;
        this.state.textContent = 'approving…';
        return postJson(this.approveUrl, {
            glue_revision: this.glueRevision,
            edit_revision: this.editRevision
        }).then(function (answer) {
            if (!answer.ok) {
                self.state.textContent = answer.data.message || 'The approval was refused.';
                self.state.classList.add('bk-error');
                self.button.disabled = false;
                return;
            }
            self.approved = true;
            self.node.classList.add('bk-approved');
            if (answer.data.level === 'warning') {
                self.state.textContent = answer.data.message || 'approved, tagger not started';
                self.state.classList.add('bk-warn');
                return;
            }
            self.state.textContent = 'approved';
            self.state.classList.add('bk-ok');
        });
    };

    var readyRows = [];

    /** Approve every section and every ready row that is ready, one
     *  after the next: one request at a time, each judged by the
     *  server's own gate, after one confirm that counts them. */
    function approveAllReady() {
        var button = root.querySelector('[data-role="approve-all"]');
        var ready = sections.filter(function (section) { return section.ready(); })
            .concat(readyRows.filter(function (row) { return row.ready(); }));
        if (!ready.length || !confirmApproval(ready.length)) { return; }
        if (button) { button.disabled = true; }
        ready.reduce(function (chain, item) {
            return chain.then(function () { return item.approve(); });
        }, Promise.resolve()).then(countAll);
    }

    // ── the PDF ──────────────────────────────────────────────────────
    Section.prototype.getPdf = function () {
        if (!this.pdf) {
            this.pdf = getJson(this.pdfUrlEndpoint).then(function (answer) {
                if (!answer.ok || !answer.data.url) {
                    throw new Error(answer.data.message || 'no PDF');
                }
                return pdfjsLib.getDocument({ url: answer.data.url }).promise;
            });
        }
        return this.pdf;
    };

    /** The whole page drawn once at SCALE, cached per section. */
    Section.prototype.getPage = function (number) {
        if (!this.pages[number]) {
            this.pages[number] = this.getPdf().then(function (pdf) {
                return pdf.getPage(number);
            }).then(function (page) {
                var viewport = page.getViewport({ scale: SCALE });
                var canvas = document.createElement('canvas');
                canvas.width = Math.ceil(viewport.width);
                canvas.height = Math.ceil(viewport.height);
                return page.render({ canvasContext: canvas.getContext('2d'), viewport: viewport }).promise
                    .then(function () { return canvas; });
            });
        }
        return this.pages[number];
    };

    /** Give a crop its height before it is drawn: the crop's own shape,
     *  so a redraw (every answer reloads the opinion's cards) never
     *  collapses it and moves the page. The whole page draws free. */
    function holdCropHeight(wrap, card) {
        var box = card.crop && card.crop.crop;
        if (card.full || !box) { return; }
        var width = box[2] - box[0];
        var height = box[3] - box[1];
        if (width > 0 && height > 0) { wrap.style.aspectRatio = width + ' / ' + height; }
    }

    /** The rows of an answered card, greyed and still: the reading it
     *  was answered with is marked, a typed answer stands in its box. */
    function freezeRows(rows, card) {
        var stored = card.stored !== undefined && card.stored !== null ? fold(card.stored) : null;
        var matched = false;
        rows.querySelectorAll('.bk-opt').forEach(function (row) {
            row.classList.add('bk-frozen');
            if (row.tagName === 'BUTTON') {
                row.disabled = true;
                var val = row.querySelector('.bk-val');
                if (stored !== null && !matched && val && fold(row.dataset.value || '') === stored) {
                    row.classList.add('bk-chosen');
                    matched = true;
                }
            }
        });
        var input = rows.querySelector('.bk-typed input');
        if (input) {
            input.disabled = true;
            if (stored && !matched && !card.drop && !card.flagged) {
                input.value = card.stored;
                input.closest('.bk-opt').classList.add('bk-chosen');
            }
        }
    }

    function drawCrop(section, card) {
        var wrap = section.cardsNode.querySelector('[data-key="' + keyOf(card) + '"] .bk-cropwrap');
        if (!wrap) { return; }
        var canvas = wrap.querySelector('canvas');
        var box = card.crop.crop;
        section.getPage(card.page_in_opinion + 1).then(function (pageCanvas) {
            // The whole page when the card is opened (f): the crop is a
            // guess at the line, and the page says where the guess sits.
            if (card.full) { box = [0, 0, pageCanvas.width / SCALE, pageCanvas.height / SCALE]; }
            var x0 = Math.max(0, Math.floor(box[0] * SCALE));
            var y0 = Math.max(0, Math.floor(box[1] * SCALE));
            var x1 = Math.min(pageCanvas.width, Math.ceil(box[2] * SCALE));
            var y1 = Math.min(pageCanvas.height, Math.ceil(box[3] * SCALE));
            var width = Math.max(1, x1 - x0);
            var height = Math.max(1, y1 - y0);
            canvas.width = width;
            canvas.height = height;
            var context = canvas.getContext('2d');
            context.drawImage(pageCanvas, x0, y0, width, height, 0, 0, width, height);
            // The blocks of a cover card, outlined where the engines
            // read them: the box is a fact of the document, not a guess.
            (card.boxes || []).forEach(function (b) {
                context.strokeStyle = '#dc2626';
                context.lineWidth = 2;
                context.strokeRect(b[0] * SCALE - x0, b[1] * SCALE - y0,
                    (b[2] - b[0]) * SCALE, (b[3] - b[1]) * SCALE);
            });
            // On the whole page, the crop itself is outlined, so the eye
            // finds the line the card is about.
            if (card.full && !(card.boxes || []).length) {
                var c = card.crop.crop;
                context.strokeStyle = '#2f5d8a';
                context.lineWidth = 2;
                context.strokeRect(c[0] * SCALE - x0, c[1] * SCALE - y0,
                    (c[2] - c[0]) * SCALE, (c[3] - c[1]) * SCALE);
            }
        }).catch(function (error) {
            wrap.replaceChildren(note('The scan did not load: ' + error.message, 'error'));
        });
    }

    // ── the cards ────────────────────────────────────────────────────
    var ENGINE_ROWS = ['r0', 'r1', 'r2'];

    function cardNode(section, card, index, total, answer) {
        // An answered or kept card is never the open one: it is greyed
        // and the next card is the reader's.
        if (card.full && (answer || section.kept[keyOf(card)])) { card.full = false; }
        var node = el('article', 'bk-card bk-' + card.kind + (card.kind === 'block' ? ' bk-single' : '')
            + (card.full ? ' cr-expanded' : ''));
        node.dataset.key = keyOf(card);
        if (answer) { node.classList.add('bk-done', 'bk-answered'); }
        var header = el('header');
        header.appendChild(el('span', 'bk-step', 'Fix ' + index + ' of ' + total));
        header.appendChild(el('span', 'bk-where', card.where + ' · ' + describe(card)));
        if (card.reason_label) { header.appendChild(el('span', 'bk-type', card.reason_label)); }
        if (card.minor_warning) {
            var minorTag = el('span', 'bk-type bk-minor', 'minor warning');
            minorTag.title = 'The engines agree on the letters; only spacing, punctuation, quotes or capitals differ. No approval waits on this card.';
            header.appendChild(minorTag);
        }
        if (card.note) { header.appendChild(el('span', 'bk-note-line', card.note)); }
        if (card.kind !== 'link' && card.crop) {
            // The whole page and back, as the step-2 card review has it
            // (f, Esc back): a crop is a guess at the line, and the
            // page is where a reader checks the guess.
            var full = el('button', 'cr-full-btn', card.full ? 'Back to the crop (Esc)' : 'Full page');
            full.type = 'button';
            full.dataset.key = 'f';
            full.title = 'Key: f';
            full.addEventListener('click', function (event) {
                event.stopPropagation();
                // In place, on this node alone: a render would rebuild
                // every card of the opinion and wipe what is typed.
                card.full = !card.full;
                node.classList.toggle('cr-expanded', card.full);
                var cropWrap = node.querySelector('.bk-cropwrap');
                if (cropWrap) {
                    cropWrap.classList.toggle('cr-cropwrap', card.full);
                    cropWrap.classList.toggle('cr-fullpage', card.full);
                    // The whole page draws in its own shape, and the
                    // crop's held height comes back with the crop.
                    cropWrap.style.aspectRatio = '';
                    holdCropHeight(cropWrap, card);
                }
                full.textContent = card.full ? 'Back to the crop (Esc)' : 'Full page';
                drawCrop(section, card);
                setActive(node);
            });
            header.appendChild(full);
        }
        node.appendChild(header);
        if (card.kind === 'link') {
            node.appendChild(note(card.message));
        } else if (card.kind === 'cover') {
            // The redacted page around the blocks a box covers in part,
            // each outlined: a word that shows past the box is a
            // redaction drawn short.
            var coverWrap = el('div', 'bk-cropwrap' + (card.full ? ' cr-cropwrap cr-fullpage' : ''));
            coverWrap.appendChild(el('canvas'));
            holdCropHeight(coverWrap, card);
            node.appendChild(coverWrap);
            node.appendChild(note(card.message));
        } else {
            // The crop alone, no highlight: the line is a guess from the
            // word's place in the block's text, and a box drawn on a
            // guess points at the wrong words more often than not.
            var wrap = el('div', 'bk-cropwrap' + (card.full ? ' cr-cropwrap cr-fullpage' : ''));
            wrap.appendChild(el('canvas'));
            holdCropHeight(wrap, card);
            node.appendChild(wrap);
            if (card.kind === 'word') { node.appendChild(snippet(card)); }
            // An answered card keeps its rows, greyed, with the answer
            // marked: a card that shrank on an answer moved every card
            // below it, and the page under the reader. The Undo below
            // is the way to another answer.
            var rows = stack(section, card, node);
            // A saved skip is closed too: its card is no longer the
            // person's, so only its Undo is offered.
            if (answer || (rowsMode && section.skippedCards[keyOf(card)])) { freezeRows(rows, card); }
            node.appendChild(rows);
        }
        var footer = el('footer');
        var kept = section.kept[keyOf(card)];
        var skipped = section.skipped[keyOf(card)];
        var state = el('span', 'bk-state',
            answer ? answer.label : (kept ? 'kept as shown' : (skipped ? 'skipped' : 'not yet decided')));
        footer.appendChild(state);
        footer.appendChild(el('span', 'bk-grow'));
        // A volunteer has no review page to open (``scanning.volunteers``):
        // the section carries no address, and the card offers no link.
        if (section.reviewUrl) {
            var open = el('a', 'btn-ghost text-xs', 'Open in the document');
            // The review page names its page containers ``op-page-{index}``,
            // 0-based, and jumps to the one in the hash (viewer_step3.js).
            open.href = section.reviewUrl + '#op-page-' + card.page_in_opinion;
            footer.appendChild(open);
        }
        if (answer) {
            // An applied row's answer is an edit now: its Undo is the
            // review page's, so the cards page offers none.
            if (answer.undo) {
                var back = el('button', 'btn-outline text-xs', 'Undo');
                back.type = 'button';
                back.dataset.key = 'u';
                keyBadge(back);
                back.title = rowsMode
                    ? 'Take the answer back: the card is open again'
                    : (answer.finding_pk
                        ? 'Reopen the card of this page'
                        : 'Withdraw the edit: the block reads as the engines left it');
                back.addEventListener('click', function () { back.disabled = true; section.undo(answer); });
                footer.appendChild(back);
            }
        } else if (kept || skipped) {
            var release = el('button', 'btn-outline text-xs', 'Undo');
            release.type = 'button';
            release.dataset.key = 'u';
            keyBadge(release);
            release.title = 'Open this card again';
            release.addEventListener('click', function () {
                if (skipped && rowsMode && card.answer_url) {
                    // A saved skip is taken back on the server first: the
                    // card is assigned to the person again, unless someone
                    // else has claimed it meanwhile.
                    release.disabled = true;
                    postJson(card.answer_url, { skip: false }).then(function (answer) {
                        if (!answer || !answer.ok) {
                            release.disabled = false;
                            showToast((answer && answer.data && answer.data.message) || 'The card could not be taken back.');
                            return;
                        }
                        section.release(card);
                    });
                    return;
                }
                section.release(card);
            });
            footer.appendChild(release);
        } else if (card.kind === 'cover' && card.dismiss_url) {
            var covered = el('button', 'btn-outline text-xs', 'Looks right');
            covered.type = 'button';
            covered.dataset.key = 'g';
            keyBadge(covered);
            covered.title = 'Dismiss this card: no word shows past the'
                + ' redaction in the outlined block(s)';
            covered.addEventListener('click', function () {
                covered.disabled = true;
                section.dismiss(card, node);
            });
            footer.appendChild(covered);
        } else if (card.kind === 'link' && card.dismiss_url) {
            // A card that only points at the page: once the page was
            // looked at, the dismissal closes it, with the Undo of
            // every dismissal.
            var fine = el('button', 'btn-outline text-xs', 'Looks right');
            fine.type = 'button';
            fine.dataset.key = 'g';
            keyBadge(fine);
            fine.title = 'Dismiss this card: the page was looked at and'
                + ' reads right';
            fine.addEventListener('click', function () {
                fine.disabled = true;
                section.dismiss(card, node);
            });
            footer.appendChild(fine);
        }
        // No "Looks good" on a card with readings: choosing the reading
        // the text holds keeps it (``choose`` reads a value that leaves
        // the text as shown as a keep), and a button that keeps an
        // unnamed reading read as "the first option".
        if (rowsMode && card.answer_url && !answer && !section.skippedCards[keyOf(card)]) {
            // Saved on the row like any answer: the apply takes the
            // block out, or staff take the card from here. One quiet
            // group after the answers, so the footer reads as the
            // answer first and the problem second.
            var flags = el('span', 'bk-flags');
            flags.appendChild(el('span', 'bk-flags-label', 'Problem:'));
            if (card.kind !== 'link' && card.kind !== 'cover') {
                flags.appendChild(rowButton('Whole block is not text', 't',
                    'Every word of this block is not text of the opinion (the bleed-through of the page behind, a stamp): the apply takes the whole block out. For one stray mark or word, pick the reading without it instead',
                    function () {
                        // The block is the whole aligned unit, often a
                        // paragraph, not the word in dispute: say what goes.
                        var text = card.text || '';
                        var shown = text.length > 160 ? text.slice(0, 157) + '…' : text;
                        if (!window.confirm('Take out this whole block (' + text.length
                                + ' characters), every word of it?\n\n"' + shown + '"')) {
                            node.querySelectorAll('[data-key="t"]').forEach(function (b) { b.disabled = false; });
                            return;
                        }
                        section.store(card, '', node, { drop: true });
                    }));
            }
            flags.appendChild(rowButton('Bad scan', 'r',
                'The page image is bad (blurred, cut off, crooked): ask for the page to be scanned again (the repair queue), and set this card aside',
                function () { section.store(card, null, node, { flag: 'rescan' }); }));
            flags.appendChild(rowButton('Redaction wrong', 'x',
                'A redaction box here is wrong (it cuts a word, hides text, or misses a name): set the card aside for staff, who fix it in review 2',
                function () { section.store(card, null, node, { flag: 'redaction' }); }));
            footer.appendChild(flags);
        }
        if (card.kind !== 'link' && card.kind !== 'cover' && !answer && !kept && !skipped && !rowsMode) {
            var junk = el('button', 'btn-outline text-xs', 'Not text');
            junk.type = 'button';
            junk.dataset.key = 't';
            keyBadge(junk);
            junk.title = 'Take the whole block out of the text: it is not'
                + ' text of the opinion (the bleed-through of the page'
                + ' behind, a stray mark)';
            junk.addEventListener('click', function () {
                if (!window.confirm('Take this whole block out of the text?'
                        + ' Every card of the block closes with it; the'
                        + ' Undo puts it back.')) { return; }
                junk.disabled = true;
                section.drop(card, node);
            });
            footer.appendChild(junk);
        }
        if (card.kind !== 'link' && card.kind !== 'cover' && !answer && !kept && !skipped) {
            var skip = el('button', 'btn-outline text-xs', 'Skip');
            skip.type = 'button';
            skip.dataset.key = 's';
            keyBadge(skip);
            skip.addEventListener('click', function () {
                if (rowsMode && card.answer_url) {
                    // On the cards page a skip is saved: the card goes back
                    // to the pool, so the next claim does not wait on it.
                    skip.disabled = true;
                    postJson(card.answer_url, { skip: true }).then(function (answer) {
                        if (!answer || !answer.ok) {
                            skip.disabled = false;
                            showToast((answer && answer.data && answer.data.message) || 'The skip was refused.');
                            return;
                        }
                        section.skipped[keyOf(card)] = true;
                        section.skippedCards[keyOf(card)] = card;
                        section.render();
                        focusNextCard();
                    });
                    return;
                }
                section.skipped[keyOf(card)] = true;
                section.render();
                focusNextCard();
            });
            footer.appendChild(skip);
        }
        node.appendChild(footer);
        if (kept || skipped) { node.classList.add('bk-done'); }
        return node;
    }

    /** Show a button's key beside its label. */
    function keyBadge(button) {
        button.appendChild(el('kbd', 'bk-kbd bk-kbd-btn', button.dataset.key));
    }

    function rowButton(label, key, title, act) {
        var button = el('button', 'bk-flag', label);
        button.type = 'button';
        button.dataset.key = key;
        keyBadge(button);
        button.title = title;
        button.addEventListener('click', function () { button.disabled = true; act(); });
        return button;
    }

    function describe(card) {
        if (card.level === 'warning') {
            if (card.kind === 'word' && card.gap) {
                return 'one engine read words here that the others did not: keep the gap or put them in';
            }
            if (card.kind === 'word') {
                return 'a majority settled this word over one engine: bless it or pick the other reading';
            }
            if (card.kind === 'block') {
                return (card.silent && card.silent.length
                    ? card.silent.join(', ') + ' read nothing here'
                    : 'the engines did not all read this block alike')
                    + ': keep it as shown or pick a reading';
            }
        }
        if (card.kind === 'word' && card.gap) { return 'no two engines agree on what is in this gap'; }
        if (card.kind === 'word') { return 'no two engines agree on a word'; }
        if (card.kind === 'block') {
            return (card.table ? 'a table' : 'a block') + ' with ' + card.open
                + ' word(s) no two engines agree on: pick a reading';
        }
        if (card.kind === 'single') { return 'one engine alone read this block (' + card.engine + ')'; }
        if (card.kind === 'cover') {
            return 'a box covers part of the outlined block(s): does any word show past it?';
        }
        return card.check_label || card.check;
    }

    function snippet(card) {
        var p = el('p', 'bk-snippet');
        p.appendChild(document.createTextNode('… ' + card.before + ' '));
        if (card.gap) {
            // A gap between two words: some engine read words here
            // that the shown engine did not.
            var gap = el('mark', 'bk-gap', '[ ]');
            gap.title = 'A gap: an engine read words here that the shown engine did not';
            p.appendChild(gap);
        } else {
            p.appendChild(el('mark', null, card.token));
        }
        p.appendChild(document.createTextNode(' ' + card.after + ' …'));
        return p;
    }

    function stack(section, card, node) {
        var list = el('div', 'bk-stack');
        if (card.kind === 'word') {
            card.readings.forEach(function (reading, index) {
                list.appendChild(option(section, card, node, reading.engine, reading.word, ENGINE_ROWS[index] || 'r2', card.before, card.after));
            });
            // Nothing there, one row on every word card with one key (0):
            // a stray mark read as a word (a perpendicular read as "1" or
            // "la") goes, and a gap stays empty.
            var blank = option(section, card, node, 'leave blank', '', 'bk-blank', '', '');
            var nothing = blank.querySelector('.bk-nothing');
            if (nothing) { nothing.textContent = card.gap ? 'nothing goes in the gap' : 'take the word out'; }
            blank.title = card.gap
                ? 'Nothing goes into the gap'
                : 'Take the word out: nothing is there on the page (a stray mark, a perpendicular)';
            list.appendChild(blank);
        } else if (card.kind === 'single') {
            var row = option(section, card, node, card.engine, card.text, 'r0', '', '');
            row.title = 'The block reads right as shown: dismiss the card of this page';
            list.appendChild(row);
            if (card.table) {
                // A table takes no text edit (the review page's rule).
                list.appendChild(note('A table takes no text edit here; open the document to change it.'));
                numberRows(list);
                return list;
            }
        } else if (card.kind === 'block') {
            card.readings.forEach(function (reading, index) {
                var whole = option(section, card, node, reading.engine, reading.text, ENGINE_ROWS[index] || 'r2', '', '');
                if (card.table && fold(reading.text) !== fold(card.text)) {
                    // A table takes no text edit (the review page's rule):
                    // the shown reading can be kept, another cannot be chosen.
                    whole.disabled = true;
                    whole.title = 'A table takes no text edit here; open the document.';
                } else {
                    whole.title = fold(reading.text) === fold(card.text)
                        ? 'The block reads right as shown: dismiss the card of this page'
                        : 'Write this reading as the text of the block';
                }
                list.appendChild(whole);
            });
            if (card.table) { numberRows(list); return list; }
        }
        list.appendChild(typedRow(section, card, node));
        // The one formatting a person types (#666): the server reads
        // the tildes into a strikethrough (``markup.strikes``).
        list.appendChild(el('p', 'bk-typed-hint', TYPED_HINT));
        numberRows(list);
        return list;
    }

    /** Key the rows of a card: 1, 2, 3 ... choose an engine's reading,
     *  e goes to the typed row. The key shows on the row. */
    function numberRows(list) {
        var n = 0;
        Array.prototype.forEach.call(list.querySelectorAll('.bk-opt'), function (row) {
            var key = row.classList.contains('bk-typed') ? 'e'
                : row.classList.contains('bk-blank') ? '0' : String(++n);
            if (row.tagName === 'BUTTON' && row.disabled) { return; }
            row.dataset.key = key;
            var who = row.querySelector('.bk-who');
            if (who) { who.insertBefore(el('kbd', 'bk-kbd', key), who.firstChild); }
        });
    }

    /** One engine's row. For a word card the value is the word; for a
     *  single block it is the whole text, and choosing it is "looks
     *  right". */
    function option(section, card, node, engine, value, rowClass, before, after) {
        var button = el('button', 'bk-opt ' + rowClass);
        button.type = 'button';
        button.dataset.value = value;
        button.appendChild(el('span', 'bk-who', engine));
        var val = el('span', 'bk-val');
        // The reading that is in the text now, marked with a tick in
        // the warnings review alone: there a majority chose it. On a
        // blocking card nothing chose it, it stands by the engines'
        // rank, so no row carries a tick and the choice is the
        // person's. Choosing the shown reading keeps the text as shown.
        var inText = card.gap ? value === '' : value !== '' && (card.kind === 'word'
            ? fold(value) === fold(card.token)
            : fold(value) === fold(card.text));
        var shown = inText && level !== 'blocking';
        if (value === '') {
            val.appendChild(el('span', 'bk-nothing', 'read nothing here'));
        } else {
            if (before) { val.appendChild(el('span', 'bk-ctx', lastWords(before, 1) + ' ')); }
            val.appendChild(document.createTextNode(value));
            if (after) { val.appendChild(el('span', 'bk-ctx', ' ' + firstWords(after, 1))); }
        }
        if (shown) {
            button.classList.add('bk-shown');
            button.title = 'This reading is in the text now; choosing it keeps the text as shown';
            val.appendChild(el('span', 'bk-shown-tag', '\u2713'));
        }
        button.appendChild(val);
        button.addEventListener('click', function () {
            markChosen(node, button);
            if (card.kind === 'single' || (card.kind === 'block' && fold(value) === fold(card.text))
                    || (card.gap && value === '')) {
                // Right as shown (a gap kept empty): the page's card
                // waits for its siblings.
                section.keep(card, node);
                return;
            }
            choose(section, card, node, value);
        });
        return button;
    }

    /** The hint under the typed answer, the practice page's too. */
    var TYPED_HINT = 'Words crossed out on the page? Type them between two tildes: '
        + '~~old words~~ new words';

    function typedRow(section, card, node) {
        var label = el('label', 'bk-opt bk-typed');
        label.appendChild(el('span', 'bk-who', 'you'));
        var input = el('input');
        input.type = 'text';
        input.placeholder = card.gap
            ? 'Type the words the page has in the gap and press Return'
            : card.kind === 'word'
                ? 'Type what the page says and press Return'
                : 'Type the whole block as the page has it and press Return';
        input.addEventListener('keydown', function (event) {
            if (event.key !== 'Enter') { return; }
            answeredByMouse = false;
            event.preventDefault();
            var value = fold(input.value);
            if (!value && (card.kind === 'single' || card.gap)) { return; }
            markChosen(node, label);
            choose(section, card, node, value);
        });
        label.appendChild(input);
        return label;
    }

    function markChosen(node, chosen) {
        node.querySelectorAll('.bk-opt').forEach(function (other) { other.classList.remove('bk-chosen'); });
        chosen.classList.add('bk-chosen');
    }

    /** Apply a value to a card: the block's text with the word replaced
     *  (a word card), or the typed text (a single block). A value that
     *  leaves the text as shown keeps the card. */
    /** What a card's place reads as shown: its word, nothing in a gap,
     *  or the whole block. Kept as shown, it is the row's answer. */
    function shownValue(card) {
        if (card.kind === 'word' && card.gap) { return ''; }
        if (card.kind === 'word') { return card.token; }
        return card.text;
    }

    function choose(section, card, node, value) {
        if (rowsMode) {
            section.store(card, value, node);
            return;
        }
        var text;
        if (card.kind === 'word' && card.gap) {
            // The words go into the gap; the text around it stays.
            text = fold(card.text.slice(0, card.start) + ' ' + value + ' ' + card.text.slice(card.start));
        } else if (card.kind === 'word') {
            text = fold(card.text.slice(0, card.start) + value + card.text.slice(card.start + card.length));
        } else {
            // A single block or a whole block: the value is the text.
            text = fold(value);
        }
        if (text === fold(card.text)) {
            section.keep(card, node);
            return;
        }
        section.write(card, text, node);
    }

    function lastWords(text, n) { return text.split(' ').slice(-n).join(' '); }
    function firstWords(text, n) { return text.split(' ').slice(0, n).join(' '); }

    // ── the page ─────────────────────────────────────────────────────
    function countAll() {
        var open = 0, answered = 0;
        sections.forEach(function (section) {
            open += section.open().length;
            answered += section.answered;
        });
        var total = root.querySelector('[data-role="total"]');
        var done = root.querySelector('[data-role="done"]');
        if (total) { total.textContent = String(open); }
        if (done) { done.textContent = String(answered); }
        var ready = sections.filter(function (section) { return section.ready(); }).length
            + readyRows.filter(function (row) { return row.ready(); }).length;
        var readyNode = root.querySelector('[data-role="ready"]');
        var approveAll = root.querySelector('[data-role="approve-all"]');
        if (readyNode) { readyNode.textContent = String(ready); }
        if (approveAll) { approveAll.disabled = ready === 0; }
    }

    function openCards() {
        return Array.prototype.slice.call(root.querySelectorAll('.bk-card:not(.bk-done)'));
    }

    /** The card nearest the middle of the screen, answered or not: an
     *  answered card in view takes u for its Undo. */
    function cardInView() {
        var middle = window.innerHeight / 2;
        var best = null, distance = Infinity;
        root.querySelectorAll('.bk-card').forEach(function (card) {
            var rect = card.getBoundingClientRect();
            var gap = Math.abs((rect.top + rect.bottom) / 2 - middle);
            if (gap < distance) { best = card; distance = gap; }
        });
        return best;
    }

    /** Where the curator is: the section and the place of the active
     *  card in it. It outlives the card, which a reload redraws and an
     *  answer takes out, so the next card is the one below it and the
     *  page never jumps back to its first open card. */
    var cursor = null;

    function focusNextCard() {
        var all = Array.prototype.slice.call(root.querySelectorAll('.bk-opinion'));
        var start = cursor ? all.indexOf(cursor.section) : 0;
        var next = null;
        for (var s = Math.max(0, start); s < all.length && !next; s++) {
            var cards = Array.prototype.slice.call(all[s].querySelectorAll('.bk-card'));
            var from = (cursor && s === start) ? cursor.index : 0;
            for (var i = from; i < cards.length; i++) {
                if (!cards[i].classList.contains('bk-done')) { next = cards[i]; break; }
            }
        }
        setActive(next);
        if (next && !answeredByMouse) {
            window.setTimeout(function () { next.scrollIntoView({ behavior: 'smooth', block: 'center' }); }, 120);
        }
        answeredByMouse = false;
    }

    function setActive(card) {
        root.querySelectorAll('.bk-card.bk-active').forEach(function (other) { other.classList.remove('bk-active'); });
        if (!card) { return; }
        card.classList.add('bk-active');
        var section = card.closest('.bk-opinion');
        cursor = {
            section: section,
            index: Array.prototype.indexOf.call(section.querySelectorAll('.bk-card'), card)
        };
    }

    var TYPING_IN = { INPUT: true, TEXTAREA: true, SELECT: true };

    // Whether the last answer came by mouse. A click answers in place:
    // the reader is where the mouse is, and a scroll under it is a
    // jump. Return moves on to the next open card, as before. Read off
    // the click itself: a real click has a detail count, the click()
    // that Return sends through onKey has none.
    var answeredByMouse = false;

    function onKey(event) {
        // The browser's own shortcuts (Cmd+F, Ctrl+F, Alt+...) are not ours.
        if (event.metaKey || event.ctrlKey || event.altKey) { return; }
        var typing = Boolean(document.activeElement && TYPING_IN[document.activeElement.tagName]);
        var opened = root.querySelector('.bk-card.cr-expanded');
        if (opened && event.key === 'Escape') {
            event.preventDefault();
            opened.querySelector('.cr-full-btn').click();
            return;
        }
        if (!typing && (event.key === 'f' || event.key === 'F')) {
            // f closes the open card, else opens the card in view.
            var target = opened || root.querySelector('.bk-card.bk-active') || cardInView();
            var button = target && target.querySelector('.cr-full-btn');
            if (button) { event.preventDefault(); button.click(); }
            return;
        }
        if (typing && event.key === 'Escape') {
            // Out of the typed box, back to the keys of the card.
            event.preventDefault();
            document.activeElement.blur();
            return;
        }
        if (typing) { return; }
        if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
            // Through the options of the selected card: right goes down
            // the rows, left goes up; Return chooses the outlined one.
            var current = root.querySelector('.bk-card.bk-active') || cardInView();
            if (!current) { return; }
            event.preventDefault();
            setActive(current);
            var rows = optionsOf(current);
            if (!rows.length) { return; }
            var at = rows.findIndex(function (row) { return row.classList.contains('bk-focus'); });
            var next = event.key === 'ArrowRight'
                ? Math.min(rows.length - 1, at + 1)
                : Math.max(0, at < 0 ? 0 : at - 1);
            focusOption(current, rows, next);
            return;
        }
        if (event.key === 'Enter') {
            var chosen = root.querySelector('.bk-card.bk-active .bk-opt.bk-focus');
            if (chosen && chosen.tagName === 'BUTTON' && !chosen.disabled) {
                event.preventDefault();
                chosen.click();
            }
            return;
        }
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
            // From the selected card to the next or the one before, as
            // in the step-2 card review; the card is centred.
            event.preventDefault();
            step(event.key === 'ArrowDown' ? 1 : -1);
            return;
        }
        var key = String(event.key).toLowerCase();
        var card = root.querySelector('.bk-card.bk-active') || cardInView();
        if (!card) { return; }
        var button = card.querySelector('[data-key="' + key + '"]');
        if (!button || button.disabled) { return; }
        event.preventDefault();
        setActive(card);
        if (key === 'e') {
            var input = button.querySelector('input');
            if (input) { input.focus(); }
            return;
        }
        button.click();
    }

    /** The rows of a card that can be chosen: its readings, the blank
     *  row and the typed box; an answered card's are still. */
    function optionsOf(card) {
        return Array.prototype.slice.call(card.querySelectorAll('.bk-opt'))
            .filter(function (row) { return !row.disabled && !row.classList.contains('bk-frozen'); });
    }

    /** Outline one row of a card; the typed box takes the cursor. */
    function focusOption(card, rows, index) {
        card.querySelectorAll('.bk-opt.bk-focus').forEach(function (row) { row.classList.remove('bk-focus'); });
        var row = rows[index];
        if (!row) { return; }
        row.classList.add('bk-focus');
        var input = row.querySelector('input');
        if (input) { input.focus(); }
        row.scrollIntoView({ block: 'nearest' });
    }

    /** Select the card ``delta`` away from the selected one, and centre
     *  it. Answered cards are stepped over too: Undo is on them. */
    function step(delta) {
        var list = Array.prototype.slice.call(root.querySelectorAll('.bk-card'));
        if (!list.length) { return; }
        var at = list.indexOf(root.querySelector('.bk-card.bk-active'));
        if (at < 0) { at = list.indexOf(cardInView()); }
        var next = list[Math.max(0, Math.min(list.length - 1, at + delta))];
        if (document.activeElement && TYPING_IN[document.activeElement.tagName]) {
            document.activeElement.blur();
        }
        setActive(next);
        next.scrollIntoView({ behavior: 'auto', block: 'center' });
    }

    /** The selection follows the reader's scroll: once the selected card
     *  is out of sight, the card in view is the selected one, so the
     *  keys act on what is in front of the reader. */
    var following = false;
    function followScroll() {
        if (following) { return; }
        following = true;
        window.requestAnimationFrame(function () {
            following = false;
            var active = root.querySelector('.bk-card.bk-active');
            if (!active || !seen(active)) {
                var inView = cardInView();
                if (inView) { setActive(inView); }
            }
        });
    }

    function seen(card) {
        var rect = card.getBoundingClientRect();
        return rect.bottom > 0 && rect.top < window.innerHeight;
    }

    document.addEventListener('DOMContentLoaded', function () {
        root = document.getElementById('blocking-review');
        level = (root && root.dataset.level) || 'blocking';
        rowsMode = !!root && root.dataset.mode === 'rows';
        if (!root) { return; }
        if (window.pdfjsLib) {
            pdfjsLib.GlobalWorkerOptions.workerSrc =
                'https://cdn.jsdelivr.net/npm/pdfjs-dist@3.11.174/build/pdf.worker.min.js';
        }
        sections = Array.prototype.slice.call(root.querySelectorAll('.bk-opinion')).map(function (node) {
            return new Section(node);
        });
        document.addEventListener('keydown', onKey);
        window.addEventListener('scroll', followScroll, { passive: true });
        // Before any button's own handler: the answer that follows
        // knows which hand it came from.
        root.addEventListener('click', function (event) { answeredByMouse = event.detail > 0; }, true);
        var approveAll = root.querySelector('[data-role="approve-all"]');
        if (approveAll) { approveAll.addEventListener('click', approveAllReady); }
        readyRows = Array.prototype.slice.call(root.querySelectorAll('.bk-ready')).map(function (node) {
            return new Ready(node);
        });
        countAll();
        // One opinion after the next, so the first cards show at once.
        sections.reduce(function (chain, section) {
            return chain.then(function () { return section.load(); });
        }, Promise.resolve()).then(function () {
            countAll();
            if (!root.querySelector('.bk-card.bk-active')) { setActive(openCards()[0] || null); }
        });
    });
})();
