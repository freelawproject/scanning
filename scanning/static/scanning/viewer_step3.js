/**
 * The text review of one opinion (issue #365).
 *
 * The page shows the redacted PDF of an opinion beside the text the
 * OCR ensemble wrote from it. Two columns, one block per page: the
 * left column draws the pages with pdf.js, the right column draws one
 * node per group of the ensemble document.
 *
 * Five rules, and where each one lives:
 *
 * - **The browser reads both objects from the bucket.** The container
 *   carries the address of the two routes that mint a presigned GET
 *   (``opinion_pdf_url``, ``opinion_ensemble_url``). This module
 *   spells no path of its own (#334), and the web pod reads no byte of
 *   either object.
 * - **Every overlay is drawn at every render.** A box holds the points
 *   of the volume page, and the scale follows the width of the column,
 *   so the render draws the boxes again. Nothing is positioned one
 *   time (#311). A page holds the scale it was drawn at, so it is
 *   drawn again only when that scale changes.
 * - **The document holds no markup.** A group holds a plain text,
 *   standoff marks over it and a kind (#404), a voted group holds
 *   tokens with a ``low_confidence`` flag, and this module builds the
 *   nodes (:func:`markedNodes`). Every string enters the DOM with
 *   ``textContent``. The words that differ are measured here too
 *   (#380), over the text as it is shown and never over the key of
 *   ``ensemble.compare_text``.
 * - **A box takes no pointer.** One hit test on the wrapper finds the
 *   box under the pointer, the rule of ``ocr_text.js``: a box that
 *   took the pointer would swallow the clicks of the page.
 * - **Each column scrolls alone.** The two columns are two scroll
 *   boxes, and a jump moves one column and never the window: a scroll
 *   of the window would take the text out from under the pointer that
 *   asked for the jump.
 *
 * The link between the columns is the group id. A text node carries
 * ``data-page`` and ``data-group``; so does its box.
 *
 * A group says its section (#399), and the section is read off the
 * group and never off its place in the list: a page shows its body
 * text, then its footnotes in a block of their own, and the page
 * draws its footnote zones under the boxes. A footnote a person set
 * gets a band of its own (:func:`handFootnoteBands`, #419), which is
 * never a zone.
 *
 * A blockquote is a run the document writes (``page.blockquotes``,
 * #411), and the viewer never derives one: the groups of a run go in
 * one ``<blockquote>`` element, and the page draws the blockquote
 * zones beside the footnote zones.
 *
 * A group says its risk (``level``, #419), and the viewer reads it and
 * derives nothing: ``ensemble.disagreement_level`` is the one rule of
 * the cards, the colours and the badge. A ``blocking`` group is red, a
 * ``warning`` group is yellow, and the box of a group with no level
 * (every engine read it alike) is quiet: it shows while its group is
 * selected, or while the reviewer asks for every box. A document of an
 * older schema has no level, and the page says so.
 *
 * A double click locks one group (#419): the pointer no longer moves
 * the selection, and the readings of the group open under it. A
 * single click outside the group, its readings and its box releases
 * the lock.
 *
 * The human edits of the text (#376) are the buttons of the locked
 * group's toolbar, and a write control exists nowhere else, so a hover
 * or a stray click never edits. The toolbar offers what the endpoints
 * take: a text edit on a group with a ``level``, a move, a section,
 * and the Undo of each standing edit, all read off the document. A
 * text edit opens a modal with the old and the new text and their
 * difference. Every answer is a Django message, so the page reloads to
 * show it, and the locked group is found again by its box and locked
 * again: a move gives the groups other ids.
 */

(function () {
    'use strict';

    // The scale the pages are drawn at. The page fits the width of the
    // column to start with, and the zoom buttons move it between these
    // two: the reviewer reads the page against the text, so the page
    // must be readable, and a page wider than the column is scrolled
    // to the box that is marked.
    var MIN_SCALE = 0.3;
    var MAX_SCALE = 3.0;
    var ZOOM_STEP = 0.25;

    // What the page frame and the scroll bar take off the column.
    var COLUMN_PAD = 24;

    // How far outside the column a page is drawn, for the lazy render.
    var RENDER_MARGIN = '600px';

    // The longest reading the panel compares word by word (#380). The
    // table of the comparison is quadratic, and a group is one
    // paragraph, so this guard never fires on real work. It is here
    // because a whole page in one group would otherwise hold the
    // browser.
    var MAX_DIFF_WORDS = 1000;

    // The two sections of a page (#399), the values of
    // ``ensemble.BODY`` and ``ensemble.FOOTNOTES``.
    var BODY = 'text';
    var FOOTNOTES = 'footnotes';

    // The first schema of the ensemble document that writes ``level``
    // on its groups (``ensemble.SCHEMA_VERSION``, #419).
    var LEVEL_SCHEMA = 6;

    // The key of the reviewer's choice to see every box, in this
    // browser alone. A convenience: the page works without it.
    var QUIET_KEY = 'opinion-review-show-quiet';

    // The first schema of the ensemble document that holds the human
    // edits (``ensemble.SCHEMA_VERSION``, #376). An older document has
    // no ``edit_revision``, and every edit of it would be refused.
    var EDIT_SCHEMA = 7;

    // The key of the locked group over the reload of an edit (#376),
    // in this tab alone. A convenience: the page works without it.
    var PLACE_KEY = 'opinion-review-place';

    // The least IoU of the stored box and a group's box that finds the
    // locked group again after the reload: ``ensemble.OVERLAP``, the
    // rule an edit lands by.
    var PLACE_OVERLAP = 0.5;

    var root = null;
    var pagesColumn = null;
    var textColumn = null;

    // The ensemble document, once it is read. Null until then.
    var doc = null;
    var pdfDoc = null;
    var observer = null;

    // The group under the pointer, so a move clears the one before it.
    var selected = null;

    // The group a double click locked, or null (#419). ``opened`` says
    // whether the lock opened its readings, so the release closes the
    // panel it opened and no other.
    var locked = null;

    // True for a moment after the curator kept their typed text at the
    // release prompt (#376). A double click on another block is a click
    // and then a ``dblclick``, and the second must not ask again.
    var kept = false;

    // The page a card of the findings asked for before the text was
    // read. The text column holds no block until then, so the jump is
    // done again when the blocks exist.
    var pending = null;

    // The size of page one, in points. Every placeholder takes it, so
    // the column has its true height before a page is drawn.
    var pageSize = null;

    // The scale the reviewer asked for, or null for the fit.
    var zoom = null;

    function endpoint(name) {
        return root ? root.dataset[name] : '';
    }

    /**
     * Return the CSRF token of the page.
     *
     * The hidden input of the header's sign-out form, which every page
     * of the portal has, and which the other viewers read the same
     * way.
     *
     * @returns {string} The token.
     */
    function csrfToken() {
        var field = document.querySelector('[name=csrfmiddlewaretoken]');
        return field ? field.value : '';
    }

    /**
     * Read one of the two routes and return the presigned URL.
     *
     * @param {string} name - The dataset key that holds the route.
     * @returns {Promise<string>} The URL, or a rejection that carries
     *     the message of the route.
     */
    function askForUrl(name) {
        var address = endpoint(name);
        if (!address) { return Promise.reject(new Error('no route')); }
        return fetch(address, { credentials: 'same-origin' })
            .then(function (response) {
                return response.json().then(function (data) {
                    if (!response.ok || !data.url) {
                        throw new Error(
                            data.error || 'the object is not in the bucket'
                        );
                    }
                    return data.url;
                });
            });
    }

    // -----------------------------------------------------------------
    // The left column: the pages of the redacted PDF
    // -----------------------------------------------------------------

    /**
     * Return the scale one page is drawn at.
     *
     * The width of the column decides it while the reviewer has asked
     * for nothing: a page fills the column and needs no sideways
     * scroll, and a resize draws the pages again at the new width.
     * After a press of a zoom button, that scale is the answer for
     * every page, and a page wider than the column scrolls.
     *
     * @param {number} width - The width of the page, in points.
     * @returns {number} The scale.
     */
    function scaleFor(width) {
        if (zoom !== null) { return zoom; }
        if (!pagesColumn || !width) { return MIN_SCALE; }
        var room = (pagesColumn.clientWidth - COLUMN_PAD) / width;
        return Math.min(MAX_SCALE, Math.max(MIN_SCALE, room));
    }

    /**
     * Show the scale the pages are drawn at.
     */
    function showZoom() {
        var label = document.getElementById('zoom-level');
        if (!label || !pageSize) { return; }
        label.textContent = Math.round(scaleFor(pageSize.width) * 100) + '%';
    }

    /**
     * Draw every page again at a scale the reviewer asked for.
     *
     * @param {string} action - ``in``, ``out`` or ``fit``.
     */
    function changeZoom(action) {
        if (!pageSize) { return; }
        var before = scaleFor(pageSize.width);
        if (action === 'fit') {
            zoom = null;
        } else {
            var step = action === 'in' ? ZOOM_STEP : -ZOOM_STEP;
            zoom = Math.min(MAX_SCALE, Math.max(MIN_SCALE, before + step));
        }
        var after = scaleFor(pageSize.width);
        sizePlaceholders();
        redrawRenderedPages();
        // The column keeps its place in the opinion: every page grew
        // or shrank by the same factor, and an offset in the old
        // pixels points at another page in the new ones.
        if (before) {
            pagesColumn.scrollTop *= after / before;
            pagesColumn.scrollLeft *= after / before;
        }
        showZoom();
    }

    function bindZoom() {
        document.querySelectorAll('[data-zoom]').forEach(function (button) {
            button.addEventListener('click', function () {
                changeZoom(button.dataset.zoom);
            });
        });
    }

    /**
     * Give every placeholder the size of a drawn page.
     *
     * A bare canvas lays out at 300 by 150 pixels, and a placeholder
     * of that size puts a jump to page nine several pages out. The
     * size of page one is the size of the others, so the whole column
     * takes it as soon as the PDF opens.
     */
    function sizePlaceholders() {
        if (!pageSize) { return; }
        var scale = scaleFor(pageSize.width);
        pagesColumn.querySelectorAll('.opinion-page').forEach(function (page) {
            if (page.dataset.rendered === '1') { return; }
            var wrapper = page.querySelector('.canvas-wrapper');
            wrapper.style.width = (pageSize.width * scale) + 'px';
            wrapper.style.height = (pageSize.height * scale) + 'px';
            page.style.width = (pageSize.width * scale) + 'px';
        });
    }

    /**
     * Build one empty container per page of the opinion.
     *
     * The containers exist before the PDF opens, so both columns hold
     * the same blocks from the first paint, and a card of the findings
     * reaches a page that is not drawn yet.
     *
     * @param {number} count - How many pages the opinion has.
     */
    function createPlaceholders(count) {
        for (var index = 0; index < count; index++) {
            var page = document.createElement('div');
            page.className = 'page-container opinion-page';
            page.id = 'op-page-' + index;
            page.dataset.pageIndex = String(index);

            var label = document.createElement('div');
            label.className = 'page-label';
            label.textContent = 'Page ' + (index + 1);
            page.appendChild(label);

            var wrapper = document.createElement('div');
            wrapper.className = 'canvas-wrapper';
            var canvas = document.createElement('canvas');
            canvas.className = 'pdf-canvas';
            wrapper.appendChild(canvas);
            page.appendChild(wrapper);
            pagesColumn.appendChild(page);
        }
    }

    /**
     * Draw a page when it comes near the column, and no page before.
     *
     * An opinion is a few pages, but a long one is fifty, and a render
     * of every page at once holds the tab. The rule is the step-2
     * viewer's: the observer draws what the reviewer is about to see.
     */
    function observePages() {
        observer = new IntersectionObserver(function (entries) {
            entries.forEach(function (entry) {
                var page = entry.target;
                if (!entry.isIntersecting) {
                    discardPage(page);
                    return;
                }
                renderPage(page, parseInt(page.dataset.pageIndex, 10));
            });
        }, { root: pagesColumn, rootMargin: RENDER_MARGIN });
        // A page that leaves the column and comes back is drawn
        // again at every crossing without the guard in
        // :func:`renderPage`, the rule of ``renderedPages`` in the
        // step-2 viewer.
        pagesColumn.querySelectorAll('.opinion-page').forEach(function (page) {
            observer.observe(page);
        });
    }

    /**
     * Take back the canvas of a page that left the column.
     *
     * A drawn page holds a bitmap of some megabytes, and a long
     * opinion has fifty pages. The rule is the step-2 viewer's
     * ``discardPage``: the container keeps its size, so the column
     * does not jump, and the page is drawn again when it comes back.
     * The boxes go with the canvas, because they hold the scale of
     * that render.
     *
     * @param {HTMLElement} pageDiv - The container of the page.
     */
    function discardPage(pageDiv) {
        if (pageDiv.dataset.rendered !== '1') { return; }
        if (pageDiv._renderTask) {
            try { pageDiv._renderTask.cancel(); } catch (e) { /* gone */ }
            pageDiv._renderTask = null;
        }
        var canvas = pageDiv.querySelector('.pdf-canvas');
        canvas.width = 0;
        canvas.height = 0;
        clearOverlays(pageDiv.querySelector('.canvas-wrapper'));
        pageDiv.dataset.rendered = '';
        pageDiv.dataset.renderedScale = '';
    }

    /**
     * Draw one page and its boxes.
     *
     * @param {HTMLElement} pageDiv - The container of the page.
     * @param {number} index - The 0-based page of the opinion.
     */
    function renderPage(pageDiv, index) {
        if (!pdfDoc || index >= pdfDoc.numPages) { return; }
        pdfDoc.getPage(index + 1).then(function (page) {
            var scale = scaleFor(page.getViewport({ scale: 1 }).width);
            // The page holds the scale it was drawn at, so a page that
            // crosses the margin again is not drawn again, and a
            // resize that changes the scale is.
            if (pageDiv.dataset.renderedScale === String(scale)) { return; }
            var viewport = page.getViewport({ scale: scale });
            var canvas = pageDiv.querySelector('.pdf-canvas');
            var wrapper = pageDiv.querySelector('.canvas-wrapper');
            canvas.width = viewport.width;
            canvas.height = viewport.height;
            wrapper.style.width = viewport.width + 'px';
            wrapper.style.height = viewport.height + 'px';
            pageDiv.style.width = viewport.width + 'px';
            pageDiv.dataset.rendered = '1';
            pageDiv.dataset.renderedScale = String(scale);

            if (pageDiv._renderTask) {
                try { pageDiv._renderTask.cancel(); } catch (e) { /* gone */ }
            }
            var task = page.render({
                canvasContext: canvas.getContext('2d'),
                viewport: viewport
            });
            pageDiv._renderTask = task;
            task.promise.then(function () {
                if (pageDiv._renderTask === task) {
                    pageDiv._renderTask = null;
                }
                // The scale is the render's own, so the boxes follow a
                // resize with no second rule.
                drawBoxes(pageDiv, index, viewport.scale);
            }, function () { /* swallow a cancel */ });
        }, function (error) {
            // A page that does not open leaves a blank canvas and no
            // word of why, and a presigned URL that died is the
            // likeliest reason, so the page says so.
            pageDiv.dataset.rendered = '';
            pageDiv.dataset.renderedScale = '';
            failed(
                pageDiv,
                'Page ' + (index + 1) + ' did not open: ' + error.message
            );
        });
    }

    /**
     * Put one line on a page that did not open.
     *
     * @param {HTMLElement} pageDiv - The container of the page.
     * @param {string} message - What failed.
     */
    function failed(pageDiv, message) {
        if (pageDiv.querySelector('.opinion-text-error')) { return; }
        pageDiv.appendChild(note('opinion-text-error', message));
    }

    /**
     * Draw the footnote zones and the box of every group of one page.
     *
     * A box is in the points of the volume page, and the opinion PDF
     * keeps the page size, so the scale of the render is the only
     * conversion. The zones go in first, so every box is drawn over
     * them. A zone is not a box: :func:`boxUnder` reads the boxes
     * alone, so a zone never takes the hit test (#399).
     *
     * @param {HTMLElement} pageDiv - The container of the page.
     * @param {number} index - The 0-based page of the opinion.
     * @param {number} scale - The scale of the render.
     */
    function drawBoxes(pageDiv, index, scale) {
        var wrapper = pageDiv.querySelector('.canvas-wrapper');
        clearOverlays(wrapper);
        var page = pageOf(index);
        if (!page) { return; }
        ((page.zones || {}).footnotes || []).forEach(function (box) {
            var zone = document.createElement('div');
            zone.className = 'ensemble-zone';
            placeOver(zone, box, scale);
            wrapper.appendChild(zone);
        });
        handFootnoteBands(page).forEach(function (box) {
            var zone = document.createElement('div');
            zone.className = 'ensemble-zone ensemble-hand-zone';
            zone.title = 'Footnotes set by hand';
            placeOver(zone, box, scale);
            wrapper.appendChild(zone);
        });
        ((page.zones || {}).blockquotes || []).forEach(function (box) {
            var zone = document.createElement('div');
            zone.className = 'ensemble-zone ensemble-quote-zone';
            placeOver(zone, box, scale);
            wrapper.appendChild(zone);
        });
        ((page.zones || {}).syllabus || []).forEach(function (box) {
            var zone = document.createElement('div');
            zone.className = 'ensemble-zone ensemble-syllabus-zone';
            zone.title = 'The syllabus starts here';
            placeOver(zone, box, scale);
            wrapper.appendChild(zone);
        });
        handDropped(page).forEach(function (drop) {
            if (!drop.box_pt) { return; }
            var junk = document.createElement('div');
            junk.className = 'ensemble-junk';
            junk.title = 'Taken out of the text as not text';
            placeOver(junk, drop.box_pt, scale);
            wrapper.appendChild(junk);
        });
        (page.groups || []).forEach(function (group) {
            var box = group.box_pt;
            if (!box) { return; }
            var el = document.createElement('div');
            el.className = 'ensemble-box';
            el.dataset.page = String(index);
            el.dataset.group = String(group.id);
            el.dataset.agreement = group.agreement;
            el.dataset.section = sectionOf(group);
            if (group.weak) { el.classList.add('weak'); }
            if (group.footnote_doubt) { el.classList.add('ensemble-doubt'); }
            if (group.blockquote) { el.dataset.blockquote = 'true'; }
            if (group.quote_span) { el.dataset.blockquote = 'part'; }
            if (hasLevels()) {
                if (group.level) {
                    el.dataset.level = group.level;
                } else {
                    el.classList.add('ensemble-quiet');
                }
            }
            placeOver(el, box, scale);
            wrapper.appendChild(el);
        });
        if (selected && selected.page === index) { paintSelection(); }
    }

    /**
     * Return the bands of the footnotes a person set on one page (#419).
     *
     * One band per column: the union of the boxes of the groups that a
     * ``SECTION`` edit put in the footnotes. A union over both columns
     * would cover the body text between them. The band is a view of
     * the edits and never a zone: ``ensemble.section`` reads
     * ``zones.footnotes`` alone, and so does the footnote doubt.
     *
     * @param {Object} page - The page entry.
     * @returns {number[][]} The bands, in points.
     */
    function handFootnoteBands(page) {
        var bands = {};
        var order = [];
        (page.groups || []).forEach(function (group) {
            var box = group.box_pt;
            if (!box || !group.section_edit) { return; }
            if (sectionOf(group) !== FOOTNOTES) { return; }
            var key = String(group.column);
            var band = bands[key];
            if (!band) {
                bands[key] = box.slice();
                order.push(key);
                return;
            }
            band[0] = Math.min(band[0], box[0]);
            band[1] = Math.min(band[1], box[1]);
            band[2] = Math.max(band[2], box[2]);
            band[3] = Math.max(band[3], box[3]);
        });
        return order.map(function (key) { return bands[key]; });
    }

    /**
     * Remove every overlay of one page: the boxes and the zones.
     *
     * @param {HTMLElement} wrapper - The canvas wrapper of the page.
     */
    function clearOverlays(wrapper) {
        wrapper.querySelectorAll('.ensemble-box, .ensemble-zone')
            .forEach(function (el) { el.remove(); });
    }

    /**
     * Put one element over a box of the page.
     *
     * @param {HTMLElement} el - The element.
     * @param {number[]} box - ``[x0, y0, x1, y1]`` in points.
     * @param {number} scale - The scale of the render.
     */
    function placeOver(el, box, scale) {
        el.style.left = (box[0] * scale) + 'px';
        el.style.top = (box[1] * scale) + 'px';
        el.style.width = ((box[2] - box[0]) * scale) + 'px';
        el.style.height = ((box[3] - box[1]) * scale) + 'px';
    }

    /**
     * Return the section of one group: ``text`` or ``footnotes``.
     *
     * The group says it (``ensemble.section``, #399). The order of the
     * groups is not the section, and a document written before the
     * sections (schema 2) holds no ``section``, so its groups are body
     * text, as they were.
     *
     * @param {Object} group - The group entry.
     * @returns {string} The section.
     */
    function sectionOf(group) {
        return group.section === FOOTNOTES ? FOOTNOTES : BODY;
    }

    /**
     * Return the page entry of the document, or null.
     *
     * @param {number} index - The 0-based page of the opinion.
     * @returns {Object|null} The entry.
     */
    function pageOf(index) {
        if (!doc || !doc.pages) { return null; }
        for (var i = 0; i < doc.pages.length; i++) {
            if (doc.pages[i].page_in_opinion === index) {
                return doc.pages[i];
            }
        }
        return null;
    }

    /**
     * Draw the boxes of every page that is already drawn.
     *
     * The document and the PDF arrive in either order. When the PDF is
     * first, its pages are drawn with no box on them, and this puts
     * the boxes on them once the document lands. It draws no page: the
     * canvas holds the render, and the scale is the one it was drawn
     * at.
     */
    function redrawBoxes() {
        if (!pagesColumn) { return; }
        pagesColumn.querySelectorAll('.opinion-page').forEach(function (page) {
            if (page.dataset.rendered !== '1') { return; }
            drawBoxes(
                page,
                parseInt(page.dataset.pageIndex, 10),
                parseFloat(page.dataset.renderedScale)
            );
        });
    }

    /**
     * Draw every page that is already drawn, at the scale it needs now.
     *
     * A resize changes the width of the column and therefore the
     * scale; a page whose scale did not change is left alone by
     * :func:`renderPage`.
     */
    function redrawRenderedPages() {
        if (!pagesColumn) { return; }
        pagesColumn.querySelectorAll('.opinion-page').forEach(function (page) {
            if (page.dataset.rendered !== '1') { return; }
            renderPage(page, parseInt(page.dataset.pageIndex, 10));
        });
    }

    // -----------------------------------------------------------------
    // The right column: the text
    // -----------------------------------------------------------------

    /**
     * Build the text column from the document.
     *
     * A page shows its body text, then its footnotes in a block of
     * their own (#399). Each group says its section, and the order of
     * the groups does not: the split reads :func:`sectionOf` and never
     * the page's ``footnotes`` string, which is the text and not the
     * groups. A page with no footnote group has no block.
     */
    function drawText() {
        textColumn.textContent = '';
        (doc.pages || []).forEach(function (page) {
            var block = document.createElement('div');
            block.className = 'opinion-text-page';
            block.id = 'op-text-' + page.page_in_opinion;
            block.dataset.pageIndex = String(page.page_in_opinion);

            var label = document.createElement('div');
            label.className = 'opinion-text-label';
            label.textContent = 'Page ' + (page.page_in_opinion + 1);
            if (Object.keys(page.order_edits || {}).length) {
                label.textContent += ' (order set by hand)';
            }
            block.appendChild(label);
            if ((page.unresolved_edits || []).length) {
                block.appendChild(unresolvedList(page.unresolved_edits));
            }
            var junk = handDropped(page);
            if (junk.length) {
                block.appendChild(droppedList(junk));
            }

            if (page.error) {
                block.appendChild(note('opinion-text-error', page.error));
            } else if (!(page.groups || []).length) {
                block.appendChild(note(
                    'opinion-text-error', 'No block of this page holds text.'
                ));
            } else {
                var footnotes = [];
                var runs = runOfGroup(page);
                var quote = null;
                var quoteRun = -1;
                page.groups.forEach(function (group) {
                    if (sectionOf(group) === FOOTNOTES) {
                        footnotes.push(group);
                        return;
                    }
                    var run = runs[group.id];
                    // A group that quotes part of its text draws its
                    // own quote inside its node (#419): the text around
                    // the span is not in the quote.
                    if (run === undefined || group.quote_span) {
                        quote = null;
                        block.appendChild(groupNode(page, group));
                        return;
                    }
                    if (!quote || quoteRun !== run) {
                        quote = blockquoteNode(page.blockquotes[run]);
                        quoteRun = run;
                        block.appendChild(quote);
                    }
                    quote.appendChild(groupNode(page, group));
                });
                if (footnotes.length) {
                    block.appendChild(footnoteBlock(page, footnotes));
                }
            }
            textColumn.appendChild(block);
        });
    }

    /**
     * Return the blockquote run of every quoted group of one page.
     *
     * The runs are the document's (``ensemble.blockquote_runs``,
     * #411): the viewer reads them and never finds its own, so the
     * text column shows the quote the tagger reads.
     *
     * @param {Object} page - The page entry.
     * @returns {Object} ``{group id: index into page.blockquotes}``.
     */
    function runOfGroup(page) {
        var runs = {};
        (page.blockquotes || []).forEach(function (run, index) {
            (run.groups || []).forEach(function (id) { runs[id] = index; });
        });
        return runs;
    }

    /**
     * Return whether a group is a list group of its blockquote (#411):
     * the ensemble says so, off the engines that read it as a list.
     *
     * @param {Object} page - The page entry.
     * @param {Object} group - The group entry.
     * @returns {boolean} Whether it is.
     */
    function isQuotedList(page, group) {
        return (page.blockquotes || []).some(function (run) {
            return (run.list_groups || []).indexOf(group.id) >= 0;
        });
    }

    /**
     * Build the footnote block of one page.
     *
     * @param {Object} page - The page entry.
     * @param {Object[]} groups - The footnote groups, in document order.
     * @returns {HTMLElement} The block.
     */
    function footnoteBlock(page, groups) {
        var block = document.createElement('div');
        block.className = 'ensemble-footnotes';
        var label = document.createElement('div');
        label.className = 'ensemble-footnotes-label';
        label.textContent = 'Footnotes';
        label.title = 'The text under the footnote zone of this page.';
        block.appendChild(label);
        groups.forEach(function (group) {
            block.appendChild(groupNode(page, group));
        });
        return block;
    }

    function note(className, text) {
        var el = document.createElement('p');
        el.className = className;
        el.textContent = text;
        return el;
    }

    /**
     * The element a group's kind draws (#404). A table is built from
     * its rows and holds no text of its own. A list item is a ``div``:
     * a group holds one item or several, or the rest of an item above,
     * and its items are the ``li`` marks (#428, :func:`itemParents`).
     */
    var KIND_ELEMENTS = {
        heading: 'h3',
        list_item: 'div',
        table: 'div',
        figure: 'figure',
        paragraph: 'p'
    };

    /**
     * CSS pixels per point: a picture of the text is drawn at the size
     * it has on the page (#463), the rule of ``casebody.PIXELS_PER_POINT``.
     */
    var PIXELS_PER_POINT = 96 / 72;

    /**
     * Draw one picture of the text in its node (#463).
     *
     * The daemon cut it from the original, and ``opinion_figure_url``
     * answers a presigned URL for it, named by the volume page and the
     * box the document gives: the server builds the key, so the script
     * spells no path. The picture holds the width it has on the page,
     * and no more than the column. A picture the daemon has not cut
     * says so, in text.
     *
     * @param {HTMLElement} node - The group node, a ``figure``.
     * @param {Object} page - The page entry.
     * @param {Object} group - The group entry.
     */
    function drawFigure(node, page, group) {
        var size = group.figure || {};
        var image = document.createElement('img');
        image.className = 'ensemble-figure';
        image.alt = 'A picture of the text, cut from the original';
        if (size.width_pt) {
            image.style.width = Math.round(size.width_pt * PIXELS_PER_POINT)
                + 'px';
        }
        node.appendChild(image);
        var address = endpoint('figureUrlEndpoint');
        if (!address) { return; }
        var query = '?page=' + encodeURIComponent(page.page_index)
            + '&box=' + encodeURIComponent((group.box_pt || []).join(','));
        fetch(address + query, { credentials: 'same-origin' })
            .then(function (response) {
                // A server fault can answer a page and no JSON: the line
                // is then ours, never the parser's.
                return response.json().catch(function () {
                    return {};
                }).then(function (data) {
                    if (!response.ok || !data.url) {
                        throw new Error(
                            data.error || 'The picture could not be loaded.'
                        );
                    }
                    image.src = data.url;
                });
            })
            .catch(function (error) {
                node.removeChild(image);
                var line = document.createElement('p');
                line.className = 'ensemble-figure-missing';
                line.textContent = error.message;
                node.appendChild(line);
            });
    }

    /**
     * Put one element per item of a list item group in its node (#428).
     *
     * The items are the group's ``li`` marks, which the ensemble voted,
     * so the viewer finds none of its own. The text before the first
     * item is the rest of an item above, and it gets an element with
     * no bullet. A bullet list draws its bullet from the stylesheet
     * (``data-list``); a numbered list has its numbers in the text.
     *
     * @param {HTMLElement} node - The group node.
     * @param {Object} group - The group entry.
     * @returns {Object} ``{cuts, parentAt}``: the offsets where the
     *     text changes element, and the element of one offset.
     */
    function itemParents(node, group) {
        var text = group.text || '';
        var items = (group.marks || []).filter(function (mark) {
            return mark.kind === 'li';
        }).sort(function (a, b) { return a.start - b.start; });
        if (!items.length) {
            return {
                cuts: [0, text.length],
                parentAt: function () { return node; }
            };
        }
        node.dataset.list = group.list || 'ul';
        var rest = null;
        if (items[0].start > 0) {
            rest = document.createElement('span');
            rest.className = 'ensemble-item ensemble-item-rest';
            node.appendChild(rest);
        }
        var parents = items.map(function () {
            var element = document.createElement('span');
            element.className = 'ensemble-item';
            node.appendChild(element);
            return element;
        });
        var cuts = [0];
        items.forEach(function (mark) {
            if (mark.start > 0) { cuts.push(mark.start); }
        });
        cuts.push(text.length);
        return {
            cuts: cuts,
            parentAt: function (offset) {
                for (var i = items.length - 1; i >= 0; i -= 1) {
                    if (offset >= items[i].start) { return parents[i]; }
                }
                return rest || node;
            }
        };
    }

    /**
     * Fill ``parent`` with ``text`` and its marks.
     *
     * The marks are standoff: ``{start, end, kind}`` over ``text``,
     * with ``kind`` one of ``em``, ``strong``, ``s`` and ``sup``. The text is
     * cut at every mark edge, and each piece is a text node wrapped
     * in one element per mark that covers it, the innermost first.
     * Every string still enters the DOM with ``textContent``.
     *
     * @param {HTMLElement} parent - The node to fill.
     * @param {string} text - The plain text.
     * @param {Object[]} marks - Its marks, in its own offsets.
     */
    function markedNodes(parent, text, marks) {
        var edges = {0: true};
        edges[text.length] = true;
        (marks || []).forEach(function (mark) {
            edges[mark.start] = true;
            edges[mark.end] = true;
        });
        var cuts = Object.keys(edges).map(Number).sort(function (a, b) {
            return a - b;
        });
        for (var i = 0; i + 1 < cuts.length; i += 1) {
            var start = cuts[i];
            var end = cuts[i + 1];
            var piece = document.createTextNode(text.slice(start, end));
            var wrapped = piece;
            ['sup', 's', 'em', 'strong'].forEach(function (kind) {
                var covers = (marks || []).some(function (mark) {
                    return mark.kind === kind
                        && mark.start <= start && end <= mark.end;
                });
                if (covers) {
                    var element = document.createElement(kind);
                    element.appendChild(wrapped);
                    wrapped = element;
                }
            });
            parent.appendChild(wrapped);
        }
    }

    /**
     * The marks of one token of a voted group, in the token's own
     * offsets: the group's marks cut to ``[at, at + length)``.
     *
     * @param {Object[]} marks - The group's marks.
     * @param {number} at - Where the token starts in the group text.
     * @param {number} length - The token's length.
     * @returns {Object[]} The clipped marks.
     */
    function clipMarks(marks, at, length) {
        var out = [];
        (marks || []).forEach(function (mark) {
            var start = Math.max(mark.start, at) - at;
            var end = Math.min(mark.end, at + length) - at;
            if (end > start) {
                out.push({start: start, end: end, kind: mark.kind});
            }
        });
        return out;
    }

    /**
     * Build the table of a group whose kind is a table.
     *
     * @param {Object} group - The group entry.
     * @returns {HTMLElement} The table.
     */
    function tableNode(group) {
        var table = document.createElement('table');
        table.className = 'ensemble-table';
        var body = document.createElement('tbody');
        (group.table || []).forEach(function (row) {
            var tr = document.createElement('tr');
            row.forEach(function (cell) {
                var td = document.createElement('td');
                td.textContent = cell;
                tr.appendChild(td);
            });
            body.appendChild(tr);
        });
        table.appendChild(body);
        return table;
    }

    /**
     * Build the node of one group.
     *
     * A voted group is built token by token, so a word with no
     * majority carries its own mark. Every other group is one string.
     * The document holds no markup, and this is the one place that
     * decides what a reading looks like: the element follows the
     * group's ``kind`` and the text its ``marks`` (#404).
     *
     * @param {Object} page - The page entry.
     * @param {Object} group - The group entry.
     * @returns {HTMLElement} The node.
     */
    function groupNode(page, group) {
        var kind = group.kind || 'paragraph';
        // A quote over part of the text (#419) puts the parts in
        // elements of the group's kind inside a ``div``, because a
        // ``p`` holds no blockquote.
        var span = kind !== 'table' ? group.quote_span : null;
        var node = document.createElement(
            span ? 'div' : (KIND_ELEMENTS[kind] || 'p')
        );
        node.className = 'ensemble-group';
        if (span) { node.classList.add('ensemble-part-quoted'); }
        node.dataset.page = String(page.page_in_opinion);
        node.dataset.group = String(group.id);
        node.dataset.agreement = group.agreement;
        node.dataset.kind = kind;
        if (group.weak) { node.classList.add('weak'); }
        if (group.footnote_doubt) { node.classList.add('ensemble-doubt'); }
        if (group.human) { node.classList.add('ensemble-human'); }
        if (hasLevels() && group.level) { node.dataset.level = group.level; }

        if (kind === 'figure') {
            // A picture holds no text and no reading to compare (#463).
            drawFigure(node, page, group);
            return node;
        }
        if (kind === 'table' && (group.table || []).length) {
            node.appendChild(tableNode(group));
        } else if (span) {
            // The text before the span, the span in a blockquote, and
            // the text after.
            var text = group.text || '';
            [[0, span[0], null], [span[0], span[1], 'quote'],
                [span[1], text.length, null]].forEach(function (part) {
                // The space between two parts is no word of either,
                // and the column keeps whitespace.
                while (part[0] < part[1] && /\s/.test(text[part[0]])) {
                    part[0] += 1;
                }
                while (part[1] > part[0] && /\s/.test(text[part[1] - 1])) {
                    part[1] -= 1;
                }
                if (part[1] <= part[0]) { return; }
                var el = document.createElement(KIND_ELEMENTS[kind] || 'p');
                el.className = 'ensemble-part';
                fillText(el, group, part[0], part[1]);
                if (part[2]) {
                    var quote = document.createElement('blockquote');
                    quote.className = 'ensemble-blockquote';
                    quote.title = 'A person quoted this part of the block.';
                    quote.appendChild(el);
                    node.appendChild(quote);
                } else {
                    node.appendChild(el);
                }
            });
        } else {
            // One element per item of a list (#428), each drawn by the
            // same helper, so a voted item keeps its token marks.
            var whole = group.text || '';
            var items = itemParents(node, group);
            for (var cut = 0; cut + 1 < items.cuts.length; cut += 1) {
                var from = items.cuts[cut];
                // The whitespace before the next item is its line
                // break, which the item element draws.
                var to = from + whole.slice(from, items.cuts[cut + 1])
                    .replace(/\s+$/, '').length;
                fillText(items.parentAt(from), group, from, to);
            }
        }
        // The note and the badge go after the last words of the group.
        var tail = span && node.lastElementChild
            ? (node.lastElementChild.querySelector('.ensemble-part')
                || node.lastElementChild)
            : node;

        var line = groupNote(page, group);
        if (line) {
            var tag = document.createElement('span');
            tag.className = 'ensemble-note';
            tag.textContent = line;
            tag.title = 'What the engines did here. Double-click the'
                + ' block to see each reading.';
            tail.appendChild(document.createTextNode(' '));
            tail.appendChild(tag);
        }
        var readers = readerCount(group);
        if (readers < (page.engines || []).length) {
            tail.appendChild(document.createTextNode(' '));
            tail.appendChild(compareButton(page, group, node, readers));
        }
        return node;
    }

    /**
     * Put the words of one part of a group's text in an element.
     *
     * The part is ``[from, to)`` of the group's ``text``. A voted group
     * draws its tokens with their flags; the words join with one space,
     * none before a token that carries ``attach`` (a mark printed
     * against its word, ``ensemble.join_tokens``), the rule the
     * document's own ``text`` follows, so a token starts where the one
     * before it ends, plus one unless it is attached, and a part cut at word
     * edges (``opinion_edits.snap_span``) never cuts a token. Every
     * other group draws its text with its marks cut to the part.
     *
     * @param {HTMLElement} target - The element.
     * @param {Object} group - The group entry.
     * @param {number} from - The first character of the part.
     * @param {number} to - The character after the part.
     */
    function fillText(target, group, from, to) {
        var tokens = (group.tokens || []).filter(function (token) {
            return token.text;
        });
        var marked = group.agreement === 'voted'
            || group.agreement === 'human';
        if (!(marked && tokens.length)) {
            markedNodes(
                target, (group.text || '').slice(from, to),
                clipMarks(group.marks, from, to - from)
            );
            return;
        }
        var at = 0;
        var seen = false;
        var first = true;
        tokens.forEach(function (token) {
            if (seen && !token.attach) { at += 1; }
            seen = true;
            var start = at;
            at += token.text.length;
            if (start < from || start >= to) { return; }
            var span = document.createElement('span');
            markedNodes(
                span, token.text,
                clipMarks(group.marks, start, token.text.length)
            );
            if (token.low_confidence && token.inserted) {
                span.className = 'ensemble-low';
                span.title = 'The first engine that read here did'
                    + ' not read this word. The engines that read'
                    + ' it put it in.';
            } else if (token.low_confidence) {
                span.className = 'ensemble-low';
                span.title = 'No majority settled this word. It is'
                    + ' the reading of the first engine that read'
                    + ' here.';
            } else if (token.majority) {
                span.className = 'ensemble-voted';
                span.title = 'A majority chose this word, and not'
                    + ' every engine read it so.';
            }
            if (token.gap || token.gap_after) {
                // A gap beside this word: some engine read words there
                // that the shown engine did not, and they are not in
                // the text. The level is the gap's own.
                var gapLevel = token.gap || token.gap_after;
                span.classList.add(gapLevel === 'blocking' ? 'ensemble-low' : 'ensemble-voted');
                span.title = (token.gap_after ? 'After' : 'Before') + ' this word an engine'
                    + ' read words the shown engine did not'
                    + (gapLevel === 'blocking'
                        ? ', and no two engines read the same there.'
                        : '; the other engines read nothing there.')
                    + ' None of them is in the text; the readings show them.';
            }
            if (!first && !token.attach) {
                // The separator the text holds there: a line break a
                // person kept (``opinion_edits.fold``) stays one.
                var between = (group.text || '').charAt(start - 1);
                target.appendChild(document.createTextNode(
                    between === '\n' ? '\n' : ' '
                ));
            }
            first = false;
            target.appendChild(span);
        });
    }

    /**
     * Build the element of one blockquote run (#411). The groups go in
     * it as the run lists them.
     *
     * @param {Object} run - The run entry of ``page.blockquotes``.
     * @returns {HTMLElement} The element.
     */
    function blockquoteNode(run) {
        var quote = document.createElement('blockquote');
        quote.className = 'ensemble-blockquote';
        quote.title = 'The text under a blockquote detection of this page.';
        if ((run.list_groups || []).length) {
            quote.classList.add('ensemble-quote-list');
            quote.title = 'The text under a blockquote detection of this '
                + 'page. Engines read part of it as a list, so it may be '
                + 'a list and not a quote.';
        }
        return quote;
    }

    /**
     * Return whether the document says the risk of its groups.
     *
     * A document of a schema before ``LEVEL_SCHEMA`` holds no
     * ``level``, and the viewer derives none (#419): its groups keep
     * the colour of their agreement and every box is drawn.
     *
     * @returns {boolean} Whether the groups carry ``level``.
     */
    function hasLevels() {
        return !!doc && (doc.schema_version || 0) >= LEVEL_SCHEMA;
    }

    /**
     * Return how many engines read words in one group.
     *
     * An engine with a box and no word here is ``silent``, and it is
     * not a reading.
     *
     * @param {Object} group - The group entry.
     * @returns {number} The count.
     */
    function readerCount(group) {
        var silent = group.silent || [];
        return Object.keys(group.engines || {}).filter(function (name) {
            return silent.indexOf(name) < 0;
        }).length;
    }

    /**
     * Build the badge of a group fewer engines read than the page
     * holds (#419). Most groups hold a reading of every engine, and a
     * badge on each would say nothing; the double click opens the
     * readings of every group.
     *
     * @param {Object} page - The page entry.
     * @param {Object} group - The group entry.
     * @param {HTMLElement} node - The node of the group.
     * @param {number} readers - How many engines read words here.
     * @returns {HTMLElement} The button.
     */
    function compareButton(page, group, node, readers) {
        var button = document.createElement('button');
        button.type = 'button';
        button.className = 'ensemble-compare';
        button.textContent = readers + (readers === 1 ? ' reading' : ' readings');
        button.title = 'Only ' + readers + ' of the '
            + (page.engines || []).length + ' engines read words here.'
            + ' Show what each engine read, and why this reading won';
        button.addEventListener('click', function (event) {
            event.stopPropagation();
            if (readingsOf(node)) {
                closeReadings(node);
            } else {
                openReadings(page, group, node);
            }
        });
        return button;
    }

    /**
     * Return the readings panel open under one node, or null.
     *
     * @param {HTMLElement} node - The node of a group.
     * @returns {HTMLElement|null} The panel.
     */
    function readingsOf(node) {
        var next = node.nextSibling;
        return (next && next.classList
            && next.classList.contains('ensemble-variants')) ? next : null;
    }

    /**
     * Open the readings of one group under its node, once.
     *
     * @param {Object} page - The page entry.
     * @param {Object} group - The group entry.
     * @param {HTMLElement} node - The node of the group.
     */
    function openReadings(page, group, node) {
        if (!readingsOf(node)) {
            node.parentNode.insertBefore(
                variantsPanel(page, group), node.nextSibling
            );
        }
        var button = node.querySelector('.ensemble-compare');
        if (button) { button.classList.add('open'); }
    }

    /**
     * Close the readings of one group.
     *
     * @param {HTMLElement} node - The node of the group.
     */
    function closeReadings(node) {
        var panel = readingsOf(node);
        if (panel) { panel.remove(); }
        var button = node.querySelector('.ensemble-compare');
        if (button) { button.classList.remove('open'); }
    }

    /**
     * Build the panel that holds one reading per engine.
     *
     * Every engine of the page has a line, in the order of the
     * document, which is the order of ``opinion_ocr.ENGINES`` and
     * therefore the same on every group of every opinion. The source
     * engine carries the mark, wherever it falls; an engine that read
     * nothing here, and an engine that drew no box at all, each say
     * which of the two they are. The reading enters the DOM with
     * ``textContent``.
     *
     * The text above shows the source engine's own reading, except in
     * a voted group, where the words are voted over it and a word of
     * another engine can win. So the panel opens with the reason that
     * engine is the source (#380), each line marks the words that
     * differ from the text above, and the button beside the reason
     * opens the rules of the vote.
     *
     * @param {Object} page - The page entry.
     * @param {Object} group - The group entry.
     * @returns {HTMLElement} The panel.
     */
    function variantsPanel(page, group) {
        var panel = document.createElement('div');
        panel.className = 'ensemble-variants';

        var reason = winnerReason(page, group);
        var why = document.createElement('p');
        why.className = 'ensemble-why';
        why.textContent = reason;
        why.appendChild(document.createTextNode(' '));
        why.appendChild(helpButton(why));
        panel.appendChild(why);

        var marks = panelMarks(page, group);
        (page.engines || []).forEach(function (name) {
            var unit = (group.engines || {})[name];
            var line = document.createElement('div');
            line.className = 'ensemble-variant';

            var who = document.createElement('span');
            who.className = 'ensemble-engine';
            who.textContent = name;
            if (name === group.source) {
                who.classList.add('winner');
                who.title = reason;
            }
            line.appendChild(who);

            var reading = document.createElement('span');
            reading.className = 'ensemble-reading';
            if (!unit) {
                reading.classList.add('absent');
                reading.textContent = 'no box here';
            } else if (!unit.text) {
                reading.classList.add('absent');
                reading.textContent = 'read nothing here';
            } else {
                readingNodes(reading, unit.text, marks[name]);
            }
            line.appendChild(reading);
            panel.appendChild(line);
        });
        return panel;
    }

    /**
     * Return the sentence that says why the text shows one reading.
     *
     * The green check on an engine name says which engine won and not
     * why (#380). The reason is the agreement of the group plus the
     * rank, and the rank is the order of the engines of the page,
     * which is the order of ``opinion_ocr.ENGINES``. So this viewer
     * spells no engine name of its own, and a fourth engine costs it
     * no change.
     *
     * @param {Object} page - The page entry.
     * @param {Object} group - The group entry.
     * @returns {string} The sentence.
     */
    function winnerReason(page, group) {
        var source = group.source;
        var agreeing = group.agreeing || [];
        var reason;
        if (group.agreement === 'human') {
            // A person wrote the text (#376); the readings below are
            // the engines' own, and none of them won.
            return 'A person wrote this text'
                + (group.human && group.human.by
                    ? ' (' + group.human.by + ')' : '')
                + '. The readings of the engines are below.';
        }
        if (group.agreement === 'single') {
            reason = source + ' alone read words here, so the text'
                + ' shows its reading.';
        } else if (group.agreement === 'voted') {
            reason = 'No reading held a majority, so the words were'
                + ' voted one by one over ' + source + "'s reading,"
                + ' which ranks first of the engines that read.';
        } else if (group.agreement === 'majority') {
            reason = agreeing.join(' and ') + ' read this the same, and'
                + ' the text shows ' + source + "'s own reading,"
                + ' which ranks first of them.';
        } else {
            reason = 'Every engine that read words here read them the'
                + ' same, and the text shows ' + source + "'s own"
                + ' reading, which ranks first.';
        }
        return reason + ' The rank is '
            + (page.engines || []).join(', ') + '.';
    }

    /**
     * Build the button that opens the rules of the vote.
     *
     * @param {HTMLElement} why - The reason line, which the block
     *     goes under.
     * @returns {HTMLElement} The button.
     */
    function helpButton(why) {
        var button = document.createElement('button');
        button.type = 'button';
        button.className = 'ensemble-ask';
        button.textContent = '?';
        button.title = 'How the ensemble chooses a reading';
        button.addEventListener('click', function (event) {
            event.stopPropagation();
            var standing = why.nextSibling;
            if (standing && standing.classList
                    && standing.classList.contains('ensemble-help')) {
                standing.remove();
                button.classList.remove('open');
                return;
            }
            why.parentNode.insertBefore(voteHelp(), why.nextSibling);
            button.classList.add('open');
        });
        return button;
    }

    //: The rules of the vote, as a reader of the panel needs them.
    //: One line per outcome, in the order the ensemble tries them.
    var VOTE_RULES = [
        ['Every engine alike', 'the text shows the reading of the'
            + ' first engine by rank.'],
        ['Most of them alike', 'the text shows the reading of the'
            + ' first of those, and the reason line names them.'],
        ['No majority', 'the words are voted one by one over the first'
            + ' engine that read. A word most engines read carries a'
            + ' light mark. A word no majority settled carries a'
            + ' strong one, and so does a word that engine did not'
            + ' read at all.'],
        ['One engine alone', 'the others read nothing here, so its'
            + ' reading stands.'],
        ['The vote', 'compares the readings with the quotes, the'
            + ' dashes and the markdown marks folded, so typography'
            + ' never decides it. The marks in this panel do show'
            + ' typography.']
    ];

    /**
     * Build the block that holds the rules of the vote.
     *
     * @returns {HTMLElement} The block.
     */
    function voteHelp() {
        var help = document.createElement('div');
        help.className = 'ensemble-help';
        VOTE_RULES.forEach(function (rule) {
            var row = document.createElement('p');
            var name = document.createElement('span');
            name.className = 'ensemble-help-name';
            name.textContent = rule[0];
            row.appendChild(name);
            row.appendChild(document.createTextNode(' \u2014 ' + rule[1]));
            help.appendChild(row);
        });
        return help;
    }

    // -----------------------------------------------------------------
    // The words that differ (#380)
    //
    // **The comparison is the text as it is shown.** ``compare_text``
    // is the rule of the vote, and it folds the quotes, the dashes and
    // the markdown marks, because those are not differences of
    // reading. This is another question: where must the eye go? A
    // curly quote against a straight one is what the reviewer came to
    // see. So this code holds no table and normalizes nothing, and a
    // reader must not copy ``ensemble.compare_word`` into it.
    //
    // The mark says nothing about the vote. The group's ``level``
    // alone says where the engines did not read alike (#419).
    // -----------------------------------------------------------------

    /**
     * Return the words of one reading, each with its own range.
     *
     * The range is into the reading itself, so the panel draws the
     * spacing the engine wrote.
     *
     * @param {string} text - One engine's reading.
     * @returns {Array} ``[{text, start, end}]``.
     */
    function words(text) {
        var pattern = /\S+/g;
        var found = [];
        var match = pattern.exec(text);
        while (match !== null) {
            found.push({
                text: match[0],
                start: match.index,
                end: match.index + match[0].length
            });
            match = pattern.exec(text);
        }
        return found;
    }

    /**
     * Return the ranges of one reading that the text above lacks.
     *
     * The common start and the common end go first, which is most of
     * two readings of one paragraph. What is left is compared word by
     * word, and a middle longer than ``MAX_DIFF_WORDS`` is marked
     * whole: the reviewer still sees where the two readings part.
     *
     * @param {string} shown - The text above, which the ensemble wrote.
     * @param {string} reading - One engine's own reading.
     * @returns {Array} ``[[start, end]]``, into ``reading``.
     */
    function diffSpans(shown, reading) {
        var left = words(shown);
        var right = words(reading);
        var head = 0;
        var tail = 0;
        while (head < left.length && head < right.length
                && left[head].text === right[head].text) {
            head += 1;
        }
        while (tail < left.length - head && tail < right.length - head
                && left[left.length - 1 - tail].text
                    === right[right.length - 1 - tail].text) {
            tail += 1;
        }
        var a = left.slice(head, left.length - tail);
        var b = right.slice(head, right.length - tail);
        if (!a.length && !b.length) { return []; }
        if (a.length > MAX_DIFF_WORDS || b.length > MAX_DIFF_WORDS) {
            return ranges(b, null);
        }
        return ranges(b, uncommon(a, b).right);
    }

    /**
     * Mark the words of the second list that the first does not hold.
     *
     * The longest common subsequence of the two, and every word of
     * ``b`` outside it is marked. The table is built from the end, and
     * the walk from the start takes the same path the table was built
     * on.
     *
     * @param {Array} a - The words of the text above.
     * @param {Array} b - The words of one engine's reading.
     * @returns {Object} ``{right: [boolean]}``, one flag per word of
     *     ``b``.
     */
    function uncommon(a, b) {
        var width = b.length + 1;
        var table = new Uint16Array((a.length + 1) * width);
        var right = [];
        var i;
        var j;
        for (i = a.length - 1; i >= 0; i -= 1) {
            for (j = b.length - 1; j >= 0; j -= 1) {
                table[i * width + j] = a[i].text === b[j].text
                    ? table[(i + 1) * width + j + 1] + 1
                    : Math.max(
                        table[(i + 1) * width + j],
                        table[i * width + j + 1]
                    );
            }
        }
        for (j = 0; j < b.length; j += 1) { right.push(true); }
        i = 0;
        j = 0;
        while (i < a.length && j < b.length) {
            if (a[i].text === b[j].text) {
                right[j] = false;
                i += 1;
                j += 1;
            } else if (table[(i + 1) * width + j]
                    >= table[i * width + j + 1]) {
                i += 1;
            } else {
                j += 1;
            }
        }
        return { right: right };
    }

    /**
     * Return the ranges of the marked words, joined where they touch.
     *
     * Two words that follow each other in the list have only
     * whitespace between them, so one mark carries both.
     *
     * @param {Array} list - The words, each with its range.
     * @param {Array} marked - One flag per word, or null for every
     *     word.
     * @returns {Array} ``[[start, end]]``.
     */
    function ranges(list, marked) {
        var found = [];
        var open = null;
        var previous = -2;
        list.forEach(function (word, position) {
            if (marked && !marked[position]) { return; }
            if (open && position === previous + 1) {
                open[1] = word.end;
            } else {
                open = [word.start, word.end];
                found.push(open);
            }
            previous = position;
        });
        return found;
    }

    /**
     * Return the ranges each engine's line marks.
     *
     * **Every engine is compared with the text above**, and never with
     * the line that carries the check. The two are the same reading in
     * a single, a majority and a unanimous group, because the source
     * engine is always inside the agreeing set. They are not the same
     * in a voted group: the words are voted one by one, and the text
     * above holds another engine's word wherever the others outvoted
     * the source. So each line marks what it alone did, and the line
     * of the source marks the words the vote took from it.
     *
     * @param {Object} page - The page entry.
     * @param {Object} group - The group entry.
     * @returns {Object} ``{engine: [[start, end]]}``.
     */
    function panelMarks(page, group) {
        var shown = group.text || '';
        var engines = group.engines || {};
        var marks = {};
        if (!shown) { return marks; }
        (page.engines || []).forEach(function (name) {
            var unit = engines[name];
            if (!unit || !unit.text) { return; }
            marks[name] = diffSpans(shown, unit.text);
        });
        return marks;
    }

    /**
     * Draw one reading, with a span over each marked range.
     *
     * Every string enters the DOM with ``textContent``, the rule of
     * this module. A reading with no range is one text node, so a
     * group the engines read alike loses nothing.
     *
     * @param {HTMLElement} parent - The node of the reading.
     * @param {string} text - The reading.
     * @param {Array} spans - The ranges to mark, or nothing.
     * @returns {void}
     */
    function readingNodes(parent, text, spans) {
        var at = 0;
        (spans || []).forEach(function (span) {
            if (span[0] > at) {
                parent.appendChild(
                    document.createTextNode(text.slice(at, span[0]))
                );
            }
            var mark = document.createElement('span');
            mark.className = 'ensemble-diff';
            mark.textContent = text.slice(span[0], span[1]);
            parent.appendChild(mark);
            at = span[1];
        });
        if (at < text.length) {
            parent.appendChild(document.createTextNode(text.slice(at)));
        }
    }

    /**
     * Return the quiet note of one group, or an empty string.
     *
     * The note says why a reader must look at the group, in the order
     * the ensemble decides it: one engine alone, a silent engine, a
     * majority, then a weak alignment.
     *
     * @param {Object} page - The page entry.
     * @param {Object} group - The group entry.
     * @returns {string} The note.
     */
    function groupNote(page, group) {
        var names = Object.keys(group.engines || {});
        var silent = group.silent || [];
        var absent = (page.engines || []).filter(function (name) {
            return names.indexOf(name) < 0;
        });
        var parts = [];
        if (group.human) {
            parts.push('edited by ' + (group.human.by || 'a person'));
        }
        if (group.section_edit) {
            parts.push('section set by hand');
        }
        if (group.agreement === 'single') {
            // The engine that read, and not every engine with a box
            // here: a silent engine has a box and no word in it, and
            // it is named by the clause below as what it is.
            parts.push(group.source + ' alone');
        } else if (group.agreement === 'majority') {
            parts.push((group.agreeing || []).join(', ') + ' agree');
        }
        // A silent engine read nothing here, or read it only under a
        // redaction or a mask, which the ensemble took out of its
        // reading: the entry says which (``excluded``).
        var covered = silent.filter(function (name) {
            return !!((group.engines || {})[name] || {}).excluded;
        });
        var quiet = silent.filter(function (name) {
            return covered.indexOf(name) < 0;
        });
        if (quiet.length) {
            parts.push(quiet.join(', ') + ' read nothing here');
        }
        if (covered.length) {
            parts.push(covered.join(', ') + ' read it only under a box');
        }
        if (absent.length) {
            parts.push('no box from ' + absent.join(', '));
        }
        if (group.weak) {
            parts.push('the boxes hardly meet');
        }
        if (group.footnote_doubt) {
            // The group is in the body, because the zone alone decides
            // (#399). The engines named here are the document's own.
            var labellers = group.footnote_by || [];
            parts.push(
                labellers.join(', ')
                + (labellers.length === 1 ? ' calls' : ' call')
                + ' this a footnote; no footnote zone here'
            );
        }
        if (isQuotedList(page, group)) {
            // The tag stays: the card warns and changes nothing (#411).
            parts.push(
                (group.list_by || []).join(', ')
                + ' read this as a list; the blockquote may be a list'
            );
        }
        return parts.length ? '[' + parts.join('; ') + ']' : '';
    }

    // -----------------------------------------------------------------
    // The link between the columns
    // -----------------------------------------------------------------

    /**
     * Mark one group in both columns, and bring the other one into view.
     *
     * @param {number} page - The 0-based page of the opinion.
     * @param {number} group - The id of the group inside that page.
     * @param {string} from - ``text`` or ``page``: the column the
     *     pointer is in, which is the column that does not move.
     */
    function select(page, group, from) {
        if (selected && selected.page === page && selected.group === group) {
            return;
        }
        clearSelection();
        selected = { page: page, group: group };
        paintSelection();
        if (from === 'text') {
            // A page the observer has not drawn has no box yet, and
            // the pages column is what must move before it draws one.
            // So the container of the page is the answer, and it is
            // there from the first paint.
            scrollWithin(
                pagesColumn,
                boxFor(page, group)
                    || document.getElementById('op-page-' + page)
            );
        } else {
            scrollWithin(textColumn, nodeFor(page, group));
        }
    }

    function clearSelection() {
        if (!selected) { return; }
        root.querySelectorAll('.ensemble-selected').forEach(function (el) {
            el.classList.remove('ensemble-selected');
        });
        selected = null;
    }

    function paintSelection() {
        if (!selected) { return; }
        [
            boxFor(selected.page, selected.group),
            nodeFor(selected.page, selected.group)
        ].forEach(function (el) {
            if (!el) { return; }
            el.classList.add('ensemble-selected');
            if (locked) { el.classList.add('ensemble-locked'); }
        });
    }

    /**
     * Return the group entry of one page, or null.
     *
     * @param {Object} page - The page entry.
     * @param {number} id - The id of the group inside that page.
     * @returns {Object|null} The group.
     */
    function groupOf(page, id) {
        var found = null;
        ((page && page.groups) || []).forEach(function (group) {
            if (group.id === id) { found = group; }
        });
        return found;
    }

    /**
     * Lock one group, and open its readings (#419).
     *
     * The pointer no longer moves the selection, so the reviewer can
     * take the mouse to the readings. A lock of the group locked
     * already changes nothing; a lock of another group moves it.
     *
     * @param {number} page - The 0-based page of the opinion.
     * @param {number} group - The id of the group inside that page.
     * @param {string} from - ``text`` or ``page``: the column of the
     *     double click, which is the column that does not move.
     */
    function lock(page, group, from) {
        if (locked && locked.page === page && locked.group === group) {
            return;
        }
        if (kept || !release()) { return; }
        select(page, group, from);
        var node = nodeFor(page, group);
        var entry = groupOf(pageOf(page), group);
        // A picture has no readings to open (#463).
        var opened = !!(node && entry && entry.kind !== 'figure'
            && !readingsOf(node));
        if (opened) { openReadings(pageOf(page), entry, node); }
        locked = {
            page: page, group: group, opened: opened, bar: null, editor: null
        };
        if (node && entry && canEdit()) {
            locked.bar = editBar(pageOf(page), entry);
            var after = readingsOf(node) || node;
            after.parentNode.insertBefore(locked.bar, after.nextSibling);
        }
        paintSelection();
    }

    /**
     * Release the lock: close the readings it opened, and clear the
     * selection. An editor with typed text asks first (#376).
     *
     * @returns {boolean} Whether the lock was released.
     */
    function release() {
        if (!locked) { return true; }
        // An open editor with typed text is the curator's work (#376):
        // a stray click or a double click on another block must not
        // throw it away without a word.
        if (hasUnsavedText() && !window.confirm(
            'Discard the text you typed for this block?'
        )) {
            return false;
        }
        var node = nodeFor(locked.page, locked.group);
        if (node && locked.opened) { closeReadings(node); }
        if (locked.bar) { locked.bar.remove(); }
        root.querySelectorAll('.ensemble-locked').forEach(function (el) {
            el.classList.remove('ensemble-locked');
        });
        locked = null;
        clearSelection();
        return true;
    }

    /**
     * Return whether the editor of the locked group holds text the
     * curator typed and did not save (#376).
     *
     * @returns {boolean} Whether it does.
     */
    function hasUnsavedText() {
        var editor = locked && locked.editor;
        if (!editor || !editor.area.isConnected) { return false; }
        return editor.area.value.trim() !== editor.base.trim();
    }

    /**
     * Return whether a click belongs to the locked group: its node, its
     * readings, or its box on the page.
     *
     * @param {MouseEvent} event - The click.
     * @returns {boolean} Whether it is inside.
     */
    function insideLock(event) {
        var node = nodeFor(locked.page, locked.group);
        var panel = node ? readingsOf(node) : null;
        if (node && node.contains(event.target)) { return true; }
        if (panel && panel.contains(event.target)) { return true; }
        if (locked.bar && locked.bar.contains(event.target)) { return true; }
        var wrapper = event.target.closest
            ? event.target.closest('.canvas-wrapper') : null;
        if (!wrapper) { return false; }
        var box = boxAt(wrapper, event);
        return !!box
            && parseInt(box.dataset.page, 10) === locked.page
            && parseInt(box.dataset.group, 10) === locked.group;
    }

    function boxFor(page, group) {
        return root.querySelector(
            '.ensemble-box[data-page="' + page + '"]' +
            '[data-group="' + group + '"]'
        );
    }

    function nodeFor(page, group) {
        return root.querySelector(
            '.ensemble-group[data-page="' + page + '"]' +
            '[data-group="' + group + '"]'
        );
    }

    /**
     * Bring one element into the middle of its own column.
     *
     * The column is the scroll box, so this writes ``scrollTop`` and
     * ``scrollLeft`` and never calls ``scrollIntoView``, which would
     * move the window and take the other column out from under the
     * pointer. A page zoomed past the width of the column scrolls
     * sideways too, so the box the reviewer marked is in front of them
     * and not off the edge.
     *
     * An element taller or wider than the column is put at its start,
     * because the middle of a whole page is not what the reviewer
     * asked for.
     *
     * @param {HTMLElement} column - The scroll box.
     * @param {HTMLElement} el - The element inside it.
     */
    function scrollWithin(column, el) {
        if (!column || !el) { return; }
        var frame = column.getBoundingClientRect();
        var box = el.getBoundingClientRect();
        if (box.top < frame.top || box.bottom > frame.bottom) {
            var top = box.top - frame.top + column.scrollTop;
            column.scrollTop = (
                box.height > frame.height
                    ? top
                    : top - (frame.height - box.height) / 2
            );
        }
        if (box.left < frame.left || box.right > frame.right) {
            var left = box.left - frame.left + column.scrollLeft;
            column.scrollLeft = (
                box.width > frame.width
                    ? left
                    : left - (frame.width - box.width) / 2
            );
        }
    }

    /**
     * Find the group under the pointer on one page.
     *
     * The boxes take no pointer, so this test is what opens one. The
     * smallest box under the pointer wins: a block inside a column box
     * is the one the reviewer means.
     *
     * @param {HTMLElement} wrapper - The wrapper of the page.
     * @param {number} x - The pointer, in the wrapper's own pixels.
     * @param {number} y - The pointer, in the wrapper's own pixels.
     * @returns {HTMLElement|null} The box.
     */
    function boxUnder(wrapper, x, y) {
        var found = null;
        var smallest = Infinity;
        wrapper.querySelectorAll('.ensemble-box').forEach(function (el) {
            var left = el.offsetLeft;
            var top = el.offsetTop;
            var width = el.offsetWidth;
            var height = el.offsetHeight;
            if (x < left || x > left + width) { return; }
            if (y < top || y > top + height) { return; }
            var size = width * height;
            if (size < smallest) { smallest = size; found = el; }
        });
        return found;
    }

    /**
     * Find the box under one pointer event on a page.
     *
     * @param {HTMLElement} wrapper - The wrapper of the page.
     * @param {MouseEvent} event - The event.
     * @returns {HTMLElement|null} The box.
     */
    function boxAt(wrapper, event) {
        var frame = wrapper.getBoundingClientRect();
        return boxUnder(
            wrapper,
            event.clientX - frame.left,
            event.clientY - frame.top
        );
    }

    function bindPointers() {
        textColumn.addEventListener('mouseover', function (event) {
            if (locked) { return; }
            var node = event.target.closest('.ensemble-group');
            if (!node) { return; }
            select(
                parseInt(node.dataset.page, 10),
                parseInt(node.dataset.group, 10),
                'text'
            );
        });
        pagesColumn.addEventListener('mousemove', function (event) {
            if (locked) { return; }
            var wrapper = event.target.closest('.canvas-wrapper');
            if (!wrapper) { return; }
            var box = boxAt(wrapper, event);
            if (!box) { clearSelection(); return; }
            select(
                parseInt(box.dataset.page, 10),
                parseInt(box.dataset.group, 10),
                'page'
            );
        });
        bindLock();
    }

    /**
     * The lock of one group (#419): a double click sets it, a single
     * click outside releases it.
     */
    function bindLock() {
        // A double click selects a word of the text; the lock is what
        // the reviewer asked for, so the second press selects nothing.
        textColumn.addEventListener('mousedown', function (event) {
            if (event.detail > 1 && event.target.closest('.ensemble-group')) {
                event.preventDefault();
            }
        });
        textColumn.addEventListener('dblclick', function (event) {
            if (event.target.closest('button')) { return; }
            var node = event.target.closest('.ensemble-group');
            if (!node) { return; }
            lock(
                parseInt(node.dataset.page, 10),
                parseInt(node.dataset.group, 10),
                'text'
            );
        });
        pagesColumn.addEventListener('dblclick', function (event) {
            var wrapper = event.target.closest('.canvas-wrapper');
            if (!wrapper) { return; }
            var box = boxAt(wrapper, event);
            if (!box) { return; }
            lock(
                parseInt(box.dataset.page, 10),
                parseInt(box.dataset.group, 10),
                'page'
            );
        });
        // The clicks of a double click are one and two; the first one
        // on another group releases the lock, and the double click
        // then sets the new one. A click of the keyboard has a detail
        // of 0 and releases it too. The listener runs in the capture
        // phase, so a button that stops the click (a readings badge)
        // releases the lock as well.
        document.addEventListener('click', function (event) {
            if (!locked || event.detail > 1) { return; }
            if (insideLock(event)) { return; }
            // The modal of an edit belongs to the locked group (#376).
            if (event.target.closest && event.target.closest('.edit-modal')) {
                return;
            }
            // The guide explains the lock, so a look at it keeps it.
            if (event.target.closest && event.target.closest(
                '#text-review-help-btn, #text-review-help-panel'
            )) {
                return;
            }
            if (!release()) {
                kept = true;
                setTimeout(function () { kept = false; }, 600);
            }
        }, true);
    }

    /**
     * Take both columns to the page a card of the findings names.
     */
    function bindFindings() {
        document.querySelectorAll('.finding-card[data-page]').forEach(
            function (card) {
                card.classList.add('finding-card-live');
                card.addEventListener('click', function () {
                    goToPage(parseInt(card.dataset.page, 10));
                });
            }
        );
        // The dismissal of a card, and its undo (#419). The template
        // writes the address; the answer's line survives the reload,
        // because the counts of the strip are the server's.
        document.querySelectorAll('.finding-dismiss, .finding-restore')
            .forEach(function (button) {
                button.addEventListener('click', function (event) {
                    event.stopPropagation();
                    postAndReload(
                        button.dataset.dismissUrl || button.dataset.restoreUrl,
                        button
                    );
                });
            });
    }

    /**
     * Post to one address, and reload the page on success.
     *
     * @param {string} address - The route.
     * @param {HTMLButtonElement} button - The button that asked.
     */
    function postAndReload(address, button) {
        button.disabled = true;
        fetch(address, {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'X-CSRFToken': csrfToken() }
        })
            .then(function (response) {
                return response.json().then(function (data) {
                    return { ok: response.ok, data: data };
                });
            })
            .then(function (result) {
                if (!result.ok) {
                    showToast(result.data.message, 'error');
                    button.disabled = false;
                    return;
                }
                showSavedAfterReload(result.data);
                window.location.reload();
            })
            .catch(function () {
                showToast('The request failed. Try again.', 'error');
                button.disabled = false;
            });
    }

    /**
     * The guide of the page (#419): the "?" opens it and closes it, and
     * Escape closes it. It never opens by itself, and it keeps no key
     * in the storage: the guide of review 2 opens once per session, and
     * a reviewer of many opinions would meet this one on every page.
     */
    function bindHelp() {
        var button = document.getElementById('text-review-help-btn');
        var panel = document.getElementById('text-review-help-panel');
        if (!button || !panel) { return; }
        function setOpen(open) {
            panel.hidden = !open;
            button.setAttribute('aria-expanded', open ? 'true' : 'false');
        }
        button.addEventListener('click', function () {
            setOpen(panel.hidden);
        });
        document.addEventListener('keydown', function (event) {
            if (event.key === 'Escape' && !panel.hidden) { setOpen(false); }
        });
    }

    /**
     * The choice to see the boxes every engine read alike (#419). They
     * are quiet by default: nothing there asks for the reviewer's eye.
     * The choice is kept in this browser, and the page works without
     * the storage.
     */
    function bindQuiet() {
        var box = document.getElementById('show-quiet');
        if (!box || !pagesColumn) { return; }
        var stored = null;
        try {
            stored = window.localStorage.getItem(QUIET_KEY);
        } catch (error) { stored = null; }
        box.checked = stored === '1';
        pagesColumn.classList.toggle('show-quiet', box.checked);
        box.addEventListener('change', function () {
            pagesColumn.classList.toggle('show-quiet', box.checked);
            try {
                window.localStorage.setItem(QUIET_KEY, box.checked ? '1' : '0');
            } catch (error) { /* the page works without it */ }
        });
    }

    /**
     * Take both columns to one page.
     *
     * @param {number} index - The 0-based page of the opinion.
     */
    function goToPage(index) {
        var text = document.getElementById('op-text-' + index);
        // Neither column can answer before its own load. The text
        // column holds no block until the document is read; the pages
        // column holds containers of 300 by 150 pixels until the PDF
        // opens and gives them the size of a page, and a jump measured
        // against those lands pages away. A card is live from the
        // first paint, so the jump is kept and done again by whichever
        // load is still out.
        pending = (text && pageSize) ? null : index;
        scrollWithin(textColumn, text);
        scrollWithin(pagesColumn, document.getElementById('op-page-' + index));
    }

    // -----------------------------------------------------------------
    // The human edits of the text (#376)
    // -----------------------------------------------------------------

    /**
     * Return whether the page offers the edits: the view says the
     * opinion takes a write, and the document holds the edits.
     *
     * @returns {boolean} Whether it does.
     */
    function canEdit() {
        return endpoint('canEdit') === '1'
            && !!doc && (doc.schema_version || 0) >= EDIT_SCHEMA;
    }

    /**
     * Return the groups of one section of one page, in the order of the
     * document, which is the order the text column shows.
     *
     * @param {Object} page - The page entry.
     * @param {string} section - ``text`` or ``footnotes``.
     * @returns {Object[]} The groups.
     */
    function sectionGroups(page, section) {
        return (page.groups || []).filter(function (group) {
            return sectionOf(group) === section;
        });
    }

    function barButton(label, title, onClick, disabled) {
        var button = document.createElement('button');
        button.type = 'button';
        button.className = 'ensemble-edit-button';
        button.textContent = label;
        button.title = title;
        button.disabled = !!disabled;
        button.addEventListener('click', function (event) {
            event.stopPropagation();
            onClick(button);
        });
        return button;
    }

    /**
     * Build the toolbar of the locked group: the one place a curator
     * writes (#376). Each button is there only when the endpoint takes
     * it, read off the document.
     *
     * @param {Object} page - The page entry.
     * @param {Object} group - The group entry.
     * @returns {HTMLElement} The toolbar.
     */
    function editBar(page, group) {
        var bar = document.createElement('div');
        bar.className = 'ensemble-edit-bar';
        fillBar(bar, page, group);
        return bar;
    }

    function fillBar(bar, page, group) {
        bar.textContent = '';
        var section = sectionOf(group);
        var same = sectionGroups(page, section);
        var place = same.indexOf(group);
        var orderEdit = (page.order_edits || {})[section];
        // A picture takes a move and a section alone (#463, #486): it
        // is an IMAGE box of the redaction review, so it has no text and
        // is no quote, and it is not for this review to take out; the
        // three other edit views refuse it. A footnote can hold it.
        var figure = group.kind === 'figure';

        if (group.human) {
            bar.appendChild(barButton(
                'Undo the text edit',
                'Give the block back the text the engines read',
                function (button) {
                    if (!window.confirm('Undo the text edit of this block?'
                            + ' It goes back to the text the engines'
                            + ' read.')) { return; }
                    withdrawEdit(group.human.edit_id, button);
                }
            ));
        } else if (group.level && group.kind !== 'table' && !figure) {
            bar.appendChild(barButton(
                'Edit text',
                'Write the text of this block. The engines did not read'
                    + ' it alike.',
                function () { openEditor(bar, page, group); }
            ));
        }
        bar.appendChild(barButton(
            'Move up',
            'Put this block before the one above it',
            function (button) { moveBlock(page, group, 'up', button); },
            place <= 0
        ));
        bar.appendChild(barButton(
            'Move down',
            'Put this block after the one below it',
            function (button) { moveBlock(page, group, 'down', button); },
            place < 0 || place >= same.length - 1
        ));
        if (orderEdit) {
            bar.appendChild(barButton(
                'Undo the order',
                'Give the blocks of this part of the page the order the'
                    + ' geometry read',
                function (button) {
                    if (!window.confirm('Undo the order set by hand on this'
                            + ' part of the page?')) { return; }
                    withdrawEdit(orderEdit, button);
                }
            ));
        }
        var other = section === FOOTNOTES ? BODY : FOOTNOTES;
        // The body blocks below this one go to the footnotes with it
        // (#419). The build names them (``ensemble.blocks_below``), and
        // the endpoint reads the same list, so the count here is the
        // count the server writes.
        var below = other === FOOTNOTES ? (group.below || []).length : 0;
        bar.appendChild(barButton(
            other === FOOTNOTES ? 'Put in the footnotes' : 'Put in the body text',
            other === FOOTNOTES
                ? (below
                    ? 'This block and the ' + below + ' block(s) below it'
                        + ' are footnotes'
                    : 'This block is a footnote')
                : 'This block is body text, not a footnote',
            function (button) {
                var asked = other === FOOTNOTES
                    ? (below
                        ? 'Put this block and the ' + below + ' block(s)'
                            + ' below it in the footnotes of the page? Each'
                            + ' block gets its own Undo.'
                        : 'Put this block in the footnotes of the page?')
                    : 'Put this block in the body text of the page?';
                if (!window.confirm(asked)) { return; }
                postEdit(endpoint('editSectionUrl'), {
                    page_in_opinion: page.page_in_opinion,
                    group_id: group.id,
                    section: other
                }, button);
            }
        ));
        if (group.section_edit) {
            bar.appendChild(barButton(
                'Undo the section',
                'Give the block back the section the zones read',
                function (button) {
                    if (!window.confirm('Undo the section set by hand on'
                            + ' this block?')) { return; }
                    withdrawEdit(group.section_edit, button);
                }
            ));
        }
        if (figure) {
            return;
        }
        quoteButtons(bar, page, group);
        bar.appendChild(dropButton(page, group));
    }

    /**
     * Return the button that takes a block out of the text, a ``DROP``
     * edit. A picture takes none (#463): it is a box of the redaction
     * review, and the drop view refuses it.
     *
     * @param {Object} page - The page entry.
     * @param {Object} group - The group entry.
     * @returns {HTMLElement} The button.
     */
    function dropButton(page, group) {
        return barButton(
            'Not text',
            'Take this block out of the text: it is not text of the'
                + ' opinion (the bleed-through of the page behind, a'
                + ' stray mark)',
            function (button) {
                if (!window.confirm('Take this block out of the text? It is'
                        + ' left out of the opinion until the edit is undone'
                        + ' from the list under the page\'s label.')) {
                    return;
                }
                postEdit(endpoint('editDropUrl'), {
                    page_in_opinion: page.page_in_opinion,
                    group_id: group.id
                }, button);
            }
        );
    }

    /**
     * Return the blocks of a page a person took out of the text: the
     * drops that carry an edit (``ensemble.DROP_HUMAN``).
     *
     * @param {Object} page - The page entry.
     * @returns {Array} The drops.
     */
    function handDropped(page) {
        return (page.dropped || []).filter(function (drop) {
            return !!(drop.edit && drop.edit.id);
        });
    }

    /**
     * Build the list of the blocks a person took out of one page, each
     * with its Undo. A dropped block has no node to lock, so this list
     * is the one place its Undo lives, the rule of the unresolved
     * edits.
     *
     * @param {Array} drops - The drops of :func:`handDropped`.
     * @returns {HTMLElement} The list.
     */
    function droppedList(drops) {
        var list = document.createElement('div');
        list.className = 'ensemble-dropped';
        drops.forEach(function (drop) {
            var line = document.createElement('div');
            line.className = 'ensemble-dropped-line';
            var said = document.createElement('span');
            said.textContent = 'A block taken out of the text as not text'
                + ' by ' + (drop.edit.by || 'a person');
            line.appendChild(said);
            if (canEdit()) {
                line.appendChild(barButton(
                    'Undo',
                    'Put the block back in the text',
                    function (button) {
                        if (!window.confirm('Put this block back in the'
                                + ' text?')) { return; }
                        withdrawEdit(drop.edit.id, button);
                    }
                ));
            }
            list.appendChild(line);
        });
        return list;
    }

    /**
     * Add the blockquote buttons of the locked group (#419): the whole
     * block, a part of it, and the Undo. A footnote and a table hold no
     * quote, the refusals of ``edit_opinion_blockquote``.
     *
     * @param {HTMLElement} bar - The toolbar.
     * @param {Object} page - The page entry.
     * @param {Object} group - The group entry.
     */
    function quoteButtons(bar, page, group) {
        if (sectionOf(group) !== BODY || group.kind === 'table') { return; }
        function post(button, payload) {
            payload.page_in_opinion = page.page_in_opinion;
            payload.group_id = group.id;
            postEdit(endpoint('editBlockquoteUrl'), payload, button);
        }
        if (group.blockquote || group.quote_span) {
            bar.appendChild(barButton(
                'Not a blockquote',
                'No part of this block is a quote',
                function (button) {
                    if (!window.confirm('Take this block out of the'
                            + ' blockquote?')) { return; }
                    post(button, { quoted: false });
                }
            ));
        }
        if (!group.blockquote) {
            bar.appendChild(barButton(
                'Make a blockquote',
                'The whole block is a quote',
                function (button) {
                    if (!window.confirm('Make the whole block a'
                            + ' blockquote?')) { return; }
                    post(button, { quoted: true });
                }
            ));
        }
        bar.appendChild(barButton(
            'Quote part of it',
            'Select the words of this block that are a quote',
            function () { openQuotePicker(bar, page, group, post); }
        ));
        if (group.quote_edit) {
            bar.appendChild(barButton(
                'Undo the blockquote',
                'Give the block back the quote the zones read',
                function (button) {
                    if (!window.confirm('Undo the blockquote set by hand'
                            + ' on this block?')) { return; }
                    withdrawEdit(group.quote_edit, button);
                }
            ));
        }
    }

    /**
     * Replace the toolbar with a picker of the quoted words (#419).
     *
     * The text is read-only: the curator selects the words, and the
     * server moves the selection to the edges of its words. The offsets
     * are of ``group.text``, the text the textarea holds.
     *
     * @param {HTMLElement} bar - The toolbar.
     * @param {Object} page - The page entry.
     * @param {Object} group - The group entry.
     * @param {Function} post - The post of :func:`quoteButtons`.
     */
    function openQuotePicker(bar, page, group, post) {
        bar.textContent = '';
        bar.classList.add('ensemble-editor');
        bar.appendChild(note(
            'ensemble-edit-hint',
            'Select the words that are a quote, then push Save.'
        ));
        var area = document.createElement('textarea');
        area.className = 'ensemble-edit-area';
        area.readOnly = true;
        area.value = group.text || '';
        area.rows = Math.min(12, Math.max(3, Math.ceil(area.value.length / 80)));
        if (group.quote_span) {
            area.setSelectionRange(group.quote_span[0], group.quote_span[1]);
        }
        bar.appendChild(area);
        var row = document.createElement('div');
        row.className = 'ensemble-edit-row';
        row.appendChild(barButton('Save', 'Quote the selected words',
            function (button) {
                if (area.selectionEnd <= area.selectionStart) {
                    showToast('Select the words of the quote first.', 'error');
                    return;
                }
                post(button, {
                    quoted: true,
                    span: [area.selectionStart, area.selectionEnd]
                });
            }));
        row.appendChild(barButton('Cancel', 'Keep the block as it is',
            function () {
                bar.classList.remove('ensemble-editor');
                fillBar(bar, page, group);
            }));
        bar.appendChild(row);
        area.focus();
    }

    /**
     * The text of a block as its editor shows it: the crossed-out
     * words between ``~~`` (#666), the syntax the server reads back
     * (``markup.strikes``). The twin of ``markup.struck``.
     *
     * @param {Object} group - The group entry.
     * @returns {string} The text, with the tildes of its ``s`` marks.
     */
    function editorText(group) {
        var text = group.text || '';
        var ranges = [];
        (group.marks || []).filter(function (mark) {
            return mark.kind === 's';
        }).sort(function (a, b) {
            return a.start - b.start || a.end - b.end;
        }).forEach(function (mark) {
            var start = Math.max(0, mark.start);
            var end = Math.min(mark.end, text.length);
            while (start < end && /\s/.test(text.charAt(start))) { start += 1; }
            while (end > start && /\s/.test(text.charAt(end - 1))) { end -= 1; }
            if (start >= end) { return; }
            var last = ranges[ranges.length - 1];
            if (last && !/\S/.test(text.slice(last[1], start))) {
                last[1] = Math.max(last[1], end);
            } else {
                ranges.push([start, end]);
            }
        });
        for (var i = ranges.length - 1; i >= 0; i -= 1) {
            text = text.slice(0, ranges[i][0]) + '~~'
                + text.slice(ranges[i][0], ranges[i][1]) + '~~'
                + text.slice(ranges[i][1]);
        }
        return text;
    }

    /**
     * Replace the toolbar with the editor of the block's text.
     *
     * @param {HTMLElement} bar - The toolbar.
     * @param {Object} page - The page entry.
     * @param {Object} group - The group entry.
     */
    function openEditor(bar, page, group) {
        bar.textContent = '';
        bar.classList.add('ensemble-editor');
        var shown = editorText(group);
        var area = document.createElement('textarea');
        area.className = 'ensemble-edit-area';
        area.value = shown;
        if (locked) { locked.editor = { area: area, base: area.value }; }
        area.rows = Math.min(12, Math.max(3, Math.ceil(area.value.length / 80)));
        bar.appendChild(area);
        bar.appendChild(note(
            'ensemble-edit-hint',
            'Words the page prints crossed out go between two tildes: '
            + '~~five hundred~~ one thousand.'
        ));
        var row = document.createElement('div');
        row.className = 'ensemble-edit-row';
        row.appendChild(barButton('Save', 'Compare the two texts, then save',
            function (button) {
                var text = area.value;
                if (text.trim() === shown.trim()) {
                    showToast('The text did not change.', 'error');
                    return;
                }
                // The modal's own Save goes to the post, so a request
                // with no answer gives that button back.
                confirmText(shown, text, function (saving) {
                    postEdit(endpoint('editTextUrl'), {
                        page_in_opinion: page.page_in_opinion,
                        group_id: group.id,
                        text: text
                    }, saving);
                });
            }));
        row.appendChild(barButton('Cancel', 'Keep the text as it is',
            function () {
                if (locked) { locked.editor = null; }
                bar.classList.remove('ensemble-editor');
                fillBar(bar, page, group);
            }));
        bar.appendChild(row);
        area.focus();
    }

    /**
     * Ask the curator to confirm a text edit: the old text and the new
     * one side by side, each with the words the other does not hold
     * marked, by the comparison of the readings panel (#380).
     *
     * @param {string} before - The text the block shows.
     * @param {string} after - The text the curator wrote.
     * @param {Function} onConfirm - What Save does. It takes the
     *     modal's Save button, which the post disables and gives back.
     */
    function confirmText(before, after, onConfirm) {
        var modal = document.createElement('div');
        modal.className = 'edit-modal';
        var box = document.createElement('div');
        box.className = 'edit-modal-box';
        box.setAttribute('role', 'dialog');
        box.setAttribute('aria-modal', 'true');
        var title = document.createElement('h3');
        title.className = 'edit-modal-title';
        title.textContent = 'Save this text?';
        box.appendChild(title);
        var columns = document.createElement('div');
        columns.className = 'edit-modal-columns';
        [
            ['Before', before, diffSpans(after, before)],
            ['After', after, diffSpans(before, after)]
        ].forEach(function (side) {
            var column = document.createElement('div');
            var label = document.createElement('div');
            label.className = 'edit-modal-label';
            label.textContent = side[0];
            column.appendChild(label);
            var text = document.createElement('div');
            text.className = 'edit-modal-text';
            readingNodes(text, side[1], side[2]);
            column.appendChild(text);
            columns.appendChild(column);
        });
        box.appendChild(columns);
        var row = document.createElement('div');
        row.className = 'ensemble-edit-row';

        function close() {
            document.removeEventListener('keydown', onKey);
            modal.remove();
        }
        function onKey(event) {
            if (event.key === 'Escape') { close(); }
        }
        row.appendChild(barButton('Save', 'Save the text on the right',
            function (button) { onConfirm(button); }));
        row.appendChild(barButton('Cancel', 'Go back to the text',
            function () { close(); }));
        box.appendChild(row);
        modal.appendChild(box);
        modal.addEventListener('click', function (event) {
            if (event.target === modal) { close(); }
        });
        document.addEventListener('keydown', onKey);
        document.body.appendChild(modal);
    }

    /**
     * Build the list of the edits a build did not apply (#376), each
     * with its Undo. Such an edit has no block to lock, or its block
     * offers no Undo, so this list is its one way out, and the
     * ``UNRESOLVED_EDIT`` card waits on it. The line is the document's
     * own (``said``); the browser spells no reason.
     *
     * @param {Object[]} entries - ``unresolved_edits`` of a page or of
     *     the document.
     * @returns {HTMLElement} The list.
     */
    function unresolvedList(entries) {
        var list = document.createElement('div');
        list.className = 'ensemble-unresolved';
        entries.forEach(function (entry) {
            var line = document.createElement('div');
            line.className = 'ensemble-unresolved-line';
            var said = document.createElement('span');
            said.textContent = entry.said || entry.kind;
            line.appendChild(said);
            if (canEdit()) {
                line.appendChild(barButton(
                    'Undo',
                    'Take this edit back. The text is written again'
                        + ' without it.',
                    function (button) {
                        if (!window.confirm('Undo this edit? It is not'
                                + ' in the text now.')) { return; }
                        withdrawEdit(entry.edit_id, button);
                    }
                ));
            }
            list.appendChild(line);
        });
        return list;
    }

    /**
     * Put the Undo of each unresolved edit on its card of the findings
     * (#376): the card says to undo it, so the card holds the button.
     * A card with no page is about the whole opinion.
     */
    function bindUnresolvedCards() {
        document.querySelectorAll(
            '.finding-card[data-check="unresolved_edit"]'
        ).forEach(function (card) {
            var entries = card.dataset.page === undefined
                ? doc.unresolved_edits
                : (pageOf(parseInt(card.dataset.page, 10)) || {})
                    .unresolved_edits;
            if ((entries || []).length) {
                card.appendChild(unresolvedList(entries));
            }
        });
    }

    function moveBlock(page, group, direction, button) {
        postEdit(endpoint('editMoveUrl'), {
            page_in_opinion: page.page_in_opinion,
            group_id: group.id,
            direction: direction
        }, button);
    }

    function withdrawEdit(editId, button) {
        postEdit(endpoint('editWithdrawUrl'), { edit_id: editId }, button);
    }

    /**
     * Post one edit, and reload the page to show its answer.
     *
     * Every answer of an edit, a success or a refusal, is a Django
     * message the page shows after the reload (#376), so the script
     * writes no line of its own. The revisions of the document go with
     * the edit, and the server refuses an edit of a page drawn over
     * another text. A request that got no answer reached no database,
     * and it is the one line this script shows.
     *
     * @param {string} address - The route.
     * @param {Object} payload - The body, without the revisions.
     * @param {HTMLButtonElement} button - The button that asked.
     */
    function postEdit(address, payload, button) {
        if (button) { button.disabled = true; }
        payload.glue_revision = (doc.opinion || {}).glue_revision;
        payload.edit_revision = doc.edit_revision;
        fetch(address, {
            method: 'POST',
            credentials: 'same-origin',
            headers: {
                'X-CSRFToken': csrfToken(),
                'Content-Type': 'application/json'
            },
            body: JSON.stringify(payload)
        })
            .then(function (response) { return response.json(); })
            .then(function () {
                rememberPlace();
                window.location.reload();
            })
            .catch(function () {
                showToast('The request got no answer. Try again.', 'error');
                if (button) { button.disabled = false; }
            });
    }

    /**
     * Keep the locked group over the reload of an edit: its page and
     * its box, because a move gives the groups other ids.
     */
    function rememberPlace() {
        if (!locked) { return; }
        var entry = groupOf(pageOf(locked.page), locked.group);
        if (!entry) { return; }
        try {
            window.sessionStorage.setItem(PLACE_KEY, JSON.stringify({
                where: endpoint('ensembleUrlEndpoint'),
                page: locked.page,
                box: entry.box_pt
            }));
        } catch (error) { /* the page works without it */ }
    }

    function boxIou(a, b) {
        var width = Math.min(a[2], b[2]) - Math.max(a[0], b[0]);
        var height = Math.min(a[3], b[3]) - Math.max(a[1], b[1]);
        if (width <= 0 || height <= 0) { return 0; }
        var inter = width * height;
        var union = (a[2] - a[0]) * (a[3] - a[1])
            + (b[2] - b[0]) * (b[3] - b[1]) - inter;
        return union > 0 ? inter / union : 0;
    }

    /**
     * Lock again the group an edit was made on, after the reload.
     */
    function restorePlace() {
        var stored = null;
        try {
            stored = window.sessionStorage.getItem(PLACE_KEY);
        } catch (error) { stored = null; }
        try {
            window.sessionStorage.removeItem(PLACE_KEY);
        } catch (error) { /* the page works without it */ }
        var place = null;
        try {
            place = JSON.parse(stored);
        } catch (error) { place = null; }
        if (!place || place.where !== endpoint('ensembleUrlEndpoint')) {
            return;
        }
        var page = pageOf(place.page);
        if (!page || !place.box) { return; }
        var best = null;
        var score = PLACE_OVERLAP;
        (page.groups || []).forEach(function (group) {
            var here = boxIou(place.box, group.box_pt || [0, 0, 0, 0]);
            if (here >= score) { score = here; best = group; }
        });
        if (!best) { return; }
        lock(place.page, best.id, 'text');
        scrollWithin(textColumn, nodeFor(place.page, best.id));
    }

    // -----------------------------------------------------------------
    // The button
    // -----------------------------------------------------------------

    function bindRerun() {
        var button = document.getElementById('rerun-ensemble');
        if (!button) { return; }
        button.addEventListener('click', function () {
            var label = button.innerHTML;
            button.disabled = true;
            button.textContent = 'Reading…';

            function giveBack() {
                button.disabled = false;
                button.innerHTML = label;
            }

            fetch(endpoint('rerunUrl'), {
                method: 'POST',
                credentials: 'same-origin',
                headers: { 'X-CSRFToken': csrfToken() }
            })
                .then(function (response) {
                    return response.json().then(function (data) {
                        return { ok: response.ok, data: data };
                    });
                })
                .then(function (result) {
                    if (!result.ok) {
                        showToast(result.data.message, 'error');
                        giveBack();
                        return;
                    }
                    // The text is another document, so the page reads
                    // it again from the start. The server's line
                    // survives the reload (#322).
                    showSavedAfterReload(result.data);
                    window.location.reload();
                })
                .catch(function () {
                    showToast('The request failed. Try again.', 'error');
                    giveBack();
                });
        });
    }

    /**
     * The approval of the text, and its staff reopen (#375).
     *
     * The approval sends the revisions of the text this page drew
     * (``postEdit``), so the curator approves the text they saw, and a
     * page older than the stamped text is refused. Every approval asks
     * for a confirm, which counts the open warning cards and names the
     * cost of the tagger (#499): the approval sends the approved text
     * to a paid RunPod job where the stage is on, a fact the template
     * writes (``data-tagger-on-approval``), so the script promises no
     * run of its own. A blocking card holds the button, which the
     * template writes disabled, and the server refuses it too. Both
     * answers are Django messages, so the page reloads to show them.
     */
    function holdOldApproval() {
        // The approval reads a document of this schema or later (#375),
        // and the endpoint refuses an older one. The render never reads
        // the bucket, so the page holds the button once it has the
        // document, and the template writes the least schema.
        var approve = document.getElementById('approve-text');
        if (!approve || !doc) { return; }
        var least = Number(approve.dataset.minSchema || 0);
        if ((doc.schema_version || 0) >= least) { return; }
        approve.disabled = true;
        approve.title = 'This text was written by an older version. Press '
            + '"Read the OCR documents again", then approve.';
        approve.textContent = 'Read the OCR documents again to approve';
    }

    function bindApproval() {
        var approve = document.getElementById('approve-text');
        if (approve) {
            approve.addEventListener('click', function () {
                if (approve.disabled) { return; }
                if (!doc) {
                    showToast('The text is not loaded yet. Wait, then '
                        + 'approve.', 'error');
                    return;
                }
                var warnings = Number(approve.dataset.openWarnings || 0);
                var tagged = approve.dataset.taggerOnApproval === '1';
                var asked = warnings
                    ? warnings + ' warning(s) of this opinion are open. '
                        + 'Approve the text anyway'
                    : 'Approve the text of this opinion';
                asked += tagged
                    ? ' and send it to the case-law block tagger on RunPod? '
                        + 'This will incur costs $$$.'
                    : '?';
                if (!window.confirm(asked)) { return; }
                postEdit(endpoint('approveUrl'), {}, approve);
            });
        }
        var reopen = document.getElementById('reopen-text');
        if (reopen) {
            reopen.addEventListener('click', function () {
                if (!window.confirm('Open the text review of this opinion '
                    + 'again? The approved text stays until the next '
                    + 'approval.')) { return; }
                reopen.disabled = true;
                fetch(endpoint('reopenUrl'), {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'X-CSRFToken': csrfToken() }
                })
                    .then(function () { window.location.reload(); })
                    .catch(function () {
                        showToast('The request got no answer. Try again.',
                            'error');
                        reopen.disabled = false;
                    });
            });
        }
        // The tagger of the approved text (#272), the retry since the
        // approval starts it (#499). A press is a paid RunPod job, so
        // it asks first, the rule of the paid buttons of step 1. The
        // server answers a Django message either way, so the page
        // reloads to show it.
        var tag = document.getElementById('start-tagger');
        if (tag) {
            tag.addEventListener('click', function () {
                if (tag.disabled) { return; }
                if (!window.confirm('Send the approved text to the case-law '
                    + 'block tagger on RunPod? This will incur costs $$$.')) {
                    return;
                }
                tag.disabled = true;
                fetch(endpoint('tagUrl'), {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'X-CSRFToken': csrfToken() }
                })
                    .then(function () { window.location.reload(); })
                    .catch(function () {
                        showToast('The request got no answer. Try again.',
                            'error');
                        tag.disabled = false;
                    });
            });
        }
    }

    // -----------------------------------------------------------------
    // The load
    // -----------------------------------------------------------------

    /**
     * Put the counts of the document beside the heading of the column.
     */
    function summarise() {
        var summary = document.getElementById('ensemble-summary');
        if (!summary || !doc) { return; }
        var counts = doc.counts || {};
        var footnotes = counts.footnote_groups
            ? ', ' + counts.footnote_groups + ' of them footnotes'
            : '';
        summary.textContent = (
            '— ' + (doc.engines || []).join(', ') + ', ' +
            (counts.groups || 0) + ' block(s)' + footnotes + ', ' +
            (counts.low_confidence || 0) + ' word(s) with no majority'
        );
    }

    /**
     * Move the marks of a document from the server's offsets to this
     * script's. The server counts characters and a JavaScript string
     * counts UTF-16 units, so a character outside the basic plane (a
     * mathematical letter, an emoji) is one there and two here, and
     * every mark after it would sit a unit early: the strike of #666
     * on the wrong letters, in the text and in the editor, whose
     * tildes are saved. Once, at the load, so every reader of
     * ``group.marks`` slices with offsets of its own string. A text
     * with no such character, nearly every one, is left as it is.
     *
     * @param {Object} data - The ensemble document, changed in place.
     * @returns {Object} The document.
     */
    function marksInUnits(data) {
        ((data && data.pages) || []).forEach(function (page) {
            (page.groups || []).forEach(function (group) {
                var text = group.text || '';
                if (!/[\uD800-\uDBFF]/.test(text)) { return; }
                // units[n] is where character n starts in the string.
                var units = [];
                for (var i = 0; i < text.length; i += 1) {
                    units.push(i);
                    var code = text.charCodeAt(i);
                    if (code >= 0xD800 && code <= 0xDBFF) { i += 1; }
                }
                units.push(text.length);
                var last = units.length - 1;
                (group.marks || []).forEach(function (mark) {
                    mark.start = units[Math.min(Math.max(mark.start, 0), last)];
                    mark.end = units[Math.min(Math.max(mark.end, 0), last)];
                });
            });
        });
        return data;
    }

    function loadText() {
        if (!textColumn) { return; }
        askForUrl('ensembleUrlEndpoint')
            .then(function (url) { return fetch(url); })
            .then(function (response) { return response.json(); })
            .then(function (data) {
                doc = marksInUnits(data);
                drawText();
                if ((doc.unresolved_edits || []).length) {
                    textColumn.insertBefore(
                        unresolvedList(doc.unresolved_edits),
                        textColumn.firstChild
                    );
                }
                bindUnresolvedCards();
                holdOldApproval();
                if (!hasLevels()) {
                    textColumn.insertBefore(note(
                        'opinion-text-error',
                        'This text was written before the risk levels, so'
                        + ' no block shows its level and every box is drawn.'
                        + ' Press "Read the OCR documents again" to write'
                        + ' it again.'
                    ), textColumn.firstChild);
                }
                summarise();
                redrawBoxes();
                if (pending !== null) { goToPage(pending); }
                restorePlace();
            })
            .catch(function (error) {
                textColumn.appendChild(note(
                    'opinion-text-error',
                    'The text of this opinion did not load: ' + error.message
                ));
            });
    }

    function loadPdf() {
        if (!pagesColumn) { return; }
        askForUrl('pdfUrlEndpoint')
            .then(function (url) {
                return pdfjsLib.getDocument({ url: url }).promise;
            })
            .then(function (pdf) {
                pdfDoc = pdf;
                return pdf.getPage(1).then(function (page) {
                    var size = page.getViewport({ scale: 1 });
                    pageSize = { width: size.width, height: size.height };
                    sizePlaceholders();
                    observePages();
                    showZoom();
                    if (pending !== null) { goToPage(pending); }
                });
            })
            .catch(function (error) {
                pagesColumn.appendChild(note(
                    'opinion-text-error',
                    'The redacted PDF did not load: ' + error.message
                ));
            });
    }

    /** The walk buttons count their cards: a finding is one row per
     *  page, and a page makes a card per open word or gap, so the
     *  server's number is the finding count until the cards endpoint
     *  answers with the real one. */
    function bindCardCounts() {
        var links = Array.prototype.slice.call(document.querySelectorAll('[data-card-count-url]'));
        if (!links.length) { return; }
        // One request for both numbers: the endpoint reads the document
        // once and answers the two lengths, no card over the wire.
        fetch(links[0].dataset.cardCountUrl + '?counts=1', { credentials: 'same-origin' })
            .then(function (response) { return response.ok ? response.json() : null; })
            .then(function (data) {
                if (!data || data.status !== 'ok' || !data.counts) { return; }
                links.forEach(function (link) {
                    var count = link.querySelector('[data-card-count]');
                    var value = data.counts[link.dataset.cardLevel];
                    if (count && typeof value === 'number') { count.textContent = value; }
                });
            })
            .catch(function () { /* the finding count stays */ });
    }

    /**
     * Send "Open the volume" to the page in view.
     *
     * The link is written with the opinion's first page in its hash.
     * Before it is followed the hash is moved to the first page still
     * showing in the pages column: page ``n`` of the opinion is page
     * ``start + n`` of the volume, in the space of the apply run the
     * link names. A row with no run keeps its plain link.
     *
     * The click alone would miss a middle click and "Open link in new
     * tab", which follow the link with no click event. So the hash is
     * moved when a pointer goes down on the link, when its menu opens
     * and when a key is pressed on it, all of which come before the
     * browser reads the address.
     */
    function bindVolumeLink() {
        var link = document.getElementById('open-volume');
        if (!link || !pagesColumn || !link.dataset.applyRun) { return; }
        var start = parseInt(link.dataset.startIndex, 10);
        function aim() {
            var top = pagesColumn.getBoundingClientRect().top;
            var pages = pagesColumn.querySelectorAll('.opinion-page');
            var inView = 0;
            for (var i = 0; i < pages.length; i++) {
                if (pages[i].getBoundingClientRect().bottom > top + 1) {
                    inView = parseInt(pages[i].dataset.pageIndex, 10);
                    break;
                }
            }
            link.hash = '#pdf=' + (start + inView) +
                '&run=' + link.dataset.applyRun;
        }
        ['pointerdown', 'contextmenu', 'keydown', 'click'].forEach(
            function (name) { link.addEventListener(name, aim); }
        );
    }

    document.addEventListener('DOMContentLoaded', function () {
        root = document.getElementById('opinion-review');
        if (!root) { return; }
        pagesColumn = document.getElementById('opinion-pages');
        textColumn = document.getElementById('opinion-text');
        bindRerun();
        bindApproval();
        bindFindings();
        bindCardCounts();
        bindZoom();
        bindQuiet();
        bindHelp();
        bindVolumeLink();
        if (pagesColumn) {
            pdfjsLib.GlobalWorkerOptions.workerSrc =
                'https://cdn.jsdelivr.net/npm/pdfjs-dist@3.11.174/' +
                'build/pdf.worker.min.js';
            createPlaceholders(parseInt(root.dataset.pageCount, 10) || 0);
            loadPdf();
        }
        loadText();
        // A link from the blocking review names a page in the hash
        // (``#op-page-{index}``, the id of the page's container). The
        // jump is kept until both loads are in, the rule of a card's
        // jump, and a stored place of a reload still wins over it.
        var jump = /^#op-page-(\d+)$/.exec(window.location.hash || '');
        if (jump) { goToPage(parseInt(jump[1], 10)); }
        if (pagesColumn && textColumn) { bindPointers(); }
        // A resize changes the width of a column, and the scale
        // follows that width, so the pages are drawn again. A page
        // whose scale did not change is left alone by
        // :func:`renderPage`.
        var timer = null;
        window.addEventListener('resize', function () {
            clearTimeout(timer);
            timer = setTimeout(function () {
                sizePlaceholders();
                redrawRenderedPages();
                showZoom();
            }, 200);
        });
    });
}());
