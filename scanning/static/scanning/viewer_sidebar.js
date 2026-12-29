/**
 * Sidebar interactions for the scan process viewer (steps 2-3).
 *
 * Handles opinion navigation, keyboard shortcuts, scroll tracking,
 * detection actions, issue dismissal, and opinion pairing.
 *
 * Expects SCAN_CONFIG global: { csrfToken, docId, step }
 */

var _currentOpinionIdx = -1;
var _opinions = [];

// A click on a finding card moves the PDF pane, the scroll tracking
// selects the opinion under it, and the selected card would scroll
// into view, carrying the findings off the top of the aside out from
// under the reader's hand. The click holds the aside still for the
// moment the pane takes to settle, and no longer: an arrow step or the
// reader's own scroll brings the selected card into view as before.
var _asideHeldUntil = 0;
var ASIDE_HOLD_MS = 1500;
function holdAside() {
    _asideHeldUntil = Date.now() + ASIDE_HOLD_MS;
}

(function () {
    var cfg = window.SCAN_CONFIG;
    if (!cfg || cfg.step < 2) return;

    try {
        _opinions = JSON.parse(
            document.getElementById("opinions-data").textContent
        );
    } catch (e) {}

    // --- Opinion sidebar highlighting ---

    function _highlightSidebarOpinion(idx) {
        var cards = document.querySelectorAll(".opinion-nav");
        cards.forEach(function (c, i) {
            if (i === idx) {
                c.classList.add("selected");
                if (Date.now() >= _asideHeldUntil) {
                    c.scrollIntoView({ behavior: "smooth", block: "nearest" });
                }
            } else {
                c.classList.remove("selected");
            }
        });
    }

    window.selectOpinion = function (el, pageNum) {
        _currentOpinionIdx = parseInt(el.dataset.index || "0");
        _highlightSidebarOpinion(_currentOpinionIdx);
        if (_opinions.length && _currentOpinionIdx < _opinions.length) {
            var op = _opinions[_currentOpinionIdx];
            if (window.highlightOpinion) {
                window.highlightOpinion(
                    op.caption_page,
                    op.key_page,
                    _currentOpinionIdx
                );
            }
        } else {
            goToPage(pageNum);
        }
    };

    function _clearDim() {
        // The viewer holds the selection the masks are drawn from, and
        // draws them again at every render, so it owns the clear. Step 1
        // loads this file without the viewer, and has no masks (#311).
        if (window.clearOpinionDim) window.clearOpinionDim();
    }

    // --- Step 3: view mode ---

    if (cfg.step === 3) {
        var _viewMode = "redacted";
        var _currentOpinionCard = null;

        window.setViewMode = function (mode) {
            _viewMode = mode;
            ["redacted", "unredacted"].forEach(function (m) {
                var btn = document.getElementById("mode-" + m);
                if (!btn) return;
                if (m === mode) {
                    btn.className =
                        btn.className.replace(
                            /bg-white.*border-gray-\d+[^'"]*/g,
                            ""
                        ) + " bg-blue-600 text-white border-blue-600";
                } else {
                    btn.className =
                        btn.className.replace(
                            /bg-blue-600 text-white border-blue-600/g,
                            ""
                        ) +
                        " bg-white dark:bg-gray-800 text-gray-600 dark:text-gray-300 border-gray-300 dark:border-gray-600";
                }
            });
            if (_currentOpinionCard)
                viewOpinionByMode(_currentOpinionIdx, _currentOpinionCard);
        };

        window.viewOpinionByMode = function (index, el) {
            var pk = el.dataset.opinionPk || "0";
            var variantMap = {
                redacted: "redacted",
                unredacted: "original",
            };
            var variant = variantMap[_viewMode] || "redacted";
            _currentOpinionIdx = index;
            _currentOpinionCard = el;
            window._currentOpinionPk = parseInt(pk);
            window._currentViewMode = _viewMode;
            document
                .querySelectorAll("aside .issue-card")
                .forEach(function (c, i) {
                    c.style.outline = i === index ? "2px solid #2563eb" : "";
                });
            // The card carries the address (#334). The route moved
            // under opinions/legacy/, and a path this script spelled
            // by hand went stale with no test to catch it.
            var url =
                variant === "redacted"
                    ? el.dataset.redactedUrl
                    : el.dataset.unredactedUrl;
            if (!url) return;
            if (window.loadOpinionUrl) {
                window.loadOpinionUrl(url);
            } else if (window.loadOpinion) {
                window.loadOpinion(url);
            }
        };

        window.viewOpinion = function (index, filename) {
            var cards = document.querySelectorAll("aside .issue-card");
            if (cards[index]) viewOpinionByMode(index, cards[index]);
        };
    }

    // --- Visible page helper ---

    function _getVisiblePageNum() {
        var viewer = document.querySelector(".viewer-panel");
        if (!viewer) return -1;
        var vRect = viewer.getBoundingClientRect();
        var pages = viewer.querySelectorAll(".lazy-page");
        for (var i = 0; i < pages.length; i++) {
            var r = pages[i].getBoundingClientRect();
            if (r.bottom > vRect.top && r.top < vRect.bottom) {
                return parseInt(pages[i].dataset.pageNum || "0");
            }
        }
        return -1;
    }

    // --- Keyboard navigation ---

    var cardSelector =
        cfg.step === 3 ? "aside .issue-card" : ".opinion-nav";

    document.addEventListener("keydown", function (e) {
        if (
            e.target.tagName === "INPUT" ||
            e.target.tagName === "TEXTAREA" ||
            e.target.tagName === "SELECT"
        )
            return;
        var cards = document.querySelectorAll(cardSelector);
        if (e.key === "ArrowRight" && cards.length) {
            e.preventDefault();
            _currentOpinionIdx = Math.min(
                _currentOpinionIdx + 1,
                cards.length - 1
            );
            if (_currentOpinionIdx < 0) _currentOpinionIdx = 0;
            cards[_currentOpinionIdx].click();
        } else if (e.key === "ArrowLeft" && cards.length) {
            e.preventDefault();
            _currentOpinionIdx = Math.max(_currentOpinionIdx - 1, 0);
            cards[_currentOpinionIdx].click();
        } else if (e.key === "ArrowDown" || e.key === "PageDown") {
            // One page at a time, to its top: the next page whose top
            // is below the viewer's. Page Down is the same move, so a
            // screenful never lands mid-page. The jump settles after
            // the lazy render, the rule of scrollPageIntoView.
            e.preventDefault();
            _clearDim();
            var pages = document.querySelectorAll(".lazy-page");
            var viewer = document.querySelector(".viewer-panel");
            if (viewer && pages.length) {
                var vTop = viewer.getBoundingClientRect().top;
                for (var i = 0; i < pages.length; i++) {
                    if (pages[i].getBoundingClientRect().top - vTop > 5) {
                        window.scrollPageIntoView(pages[i]);
                        break;
                    }
                }
            }
        } else if (e.key === "ArrowUp" || e.key === "PageUp") {
            e.preventDefault();
            _clearDim();
            var pages = document.querySelectorAll(".lazy-page");
            var viewer = document.querySelector(".viewer-panel");
            if (viewer && pages.length) {
                var vTop = viewer.getBoundingClientRect().top;
                for (var i = pages.length - 1; i >= 0; i--) {
                    if (pages[i].getBoundingClientRect().top - vTop < -5) {
                        window.scrollPageIntoView(pages[i]);
                        break;
                    }
                }
            }
        } else if (e.key === "Escape") {
            _clearDim();
            document
                .querySelectorAll(".opinion-nav, .issue-card")
                .forEach(function (c) {
                    c.style.outline = "";
                });
            _currentOpinionIdx = -1;
        }
    });

    // --- Auto-highlight sidebar opinion on scroll ---

    document.addEventListener("DOMContentLoaded", function () {
        var viewer = document.querySelector(".viewer-panel");
        if (!viewer) return;
        var cards = document.querySelectorAll(".opinion-nav");
        if (!cards.length) return;

        function _opinionForPage(pageNum) {
            for (var i = 0; i < cards.length; i++) {
                var cap = parseInt(cards[i].dataset.captionPage || "0");
                var key = parseInt(cards[i].dataset.keyPage || "0");
                if (pageNum >= cap && pageNum <= key) return i;
            }
            return -1;
        }

        var _lastIdx = -1;
        var _timer;
        function _onScroll() {
            clearTimeout(_timer);
            _timer = setTimeout(function () {
                var viewerRect = viewer.getBoundingClientRect();
                var pages = viewer.querySelectorAll(".lazy-page");
                var bestPageNum = -1;
                for (var i = 0; i < pages.length; i++) {
                    var r = pages[i].getBoundingClientRect();
                    if (
                        r.bottom > viewerRect.top &&
                        r.top < viewerRect.bottom
                    ) {
                        // data-caption-page / data-key-page on the cards
                        // are 1-based PDF pages, so compare pdf index + 1
                        // (logical numbers can repeat across the scan).
                        bestPageNum =
                            parseInt(pages[i].dataset.pdfIndex || "-1") + 1;
                        break;
                    }
                }
                if (bestPageNum < 1) return;
                var idx = _opinionForPage(bestPageNum);
                if (idx === _lastIdx) return;
                _lastIdx = idx;
                if (idx >= 0) {
                    _currentOpinionIdx = idx;
                    _highlightSidebarOpinion(idx);
                }
            }, 120);
        }

        viewer.addEventListener("scroll", _onScroll);
        setTimeout(_onScroll, 800);
    });
})();

// --- Global functions (called from template onclick handlers) ---

function goToPage(elOrNum) {
    if (typeof elOrNum === "object" && elOrNum.classList && elOrNum.classList.contains("finding-card")) {
        holdAside();
    }
    // Opinion image/headnote badges carry data-pdf-index: resolve to that
    // exact page. Logical page numbers can repeat (e.g. unnumbered front
    // matter borrowing the real pages' numbers), so pdf_index is unambiguous.
    if (typeof elOrNum === "object" && elOrNum.dataset.pdfIndex !== undefined) {
        var pel = document.querySelector(
            '.lazy-page[data-pdf-index="' + elOrNum.dataset.pdfIndex + '"]'
        );
        if (pel) {
            window.scrollPageIntoView(pel);
            pel.style.outline = "3px solid #2563eb";
            setTimeout(function () {
                pel.style.outline = "";
            }, 2000);
            // A row that carries boxes (the missing-caption row's guess
            // of where the caption is) flashes them on the page.
            if (elOrNum.dataset.boxes) {
                var boxes = elOrNum.dataset.boxes.split(";").map(function (s) {
                    return s.split(",").map(parseFloat);
                });
                _flashBoxes(
                    pel,
                    boxes,
                    parseInt(elOrNum.dataset.imgW, 10),
                    parseInt(elOrNum.dataset.imgH, 10)
                );
            }
        }
        return;
    }
    var pageNum = (typeof elOrNum === "object") ? elOrNum.dataset.page : elOrNum;
    var el =
        document.getElementById("pv-page-" + pageNum) ||
        document.getElementById("page-" + pageNum);
    if (el) {
        window.scrollPageIntoView(el);
        el.style.outline = "3px solid #2563eb";
        setTimeout(function () {
            el.style.outline = "";
        }, 2000);
    }
}

function highlightDetection(el) {
    var d = _getDetectionData(el);
    if (!d) return;
    holdAside();
    // Resolve by pdf index: logical page numbers can repeat (e.g.
    // unnumbered front matter colliding with the real pages), so
    // 'pv-page-<logical>' ids are ambiguous.
    var container = document.querySelector(
        '.lazy-page[data-pdf-index="' + d.pageIndex + '"]'
    );
    if (!container) return;
    window.scrollPageIntoView(container);
    container.style.outline = "3px solid #2563eb";
    setTimeout(function () {
        container.style.outline = "";
    }, 2000);
    _flashBoxes(container, [d.guess || d.bbox], d.imgW, d.imgH);
}

// The "add" of a missed-bracket card: a HEADNOTE_BRACKET box drawn
// where the card's guess puts the bracket, through the same endpoint
// as the drawer. The endpoint rebuilt the findings, so the card goes
// when the section is fetched again: a live bracket box covers the
// reading. The viewer draws the row at once.
function addGuessedDetection(btn, variant) {
    var d = _getDetectionData(btn);
    if (!d || !d.guess) return;
    var cfg = window.SCAN_CONFIG;
    // The text card's second answer: a footnote box over the block
    // itself, with the label the card carries from the server. The
    // column add takes the card's guess, the column the block sits in
    // on a page with no column box.
    var footnote = variant === "footnote";
    if (footnote && !(cfg.footnoteLabel && cfg.footnoteLabelId)) {
        // Never fall back to a column box: the page did not say which
        // label a footnote is, so the press does nothing.
        showToast("The page carries no footnote label; reload it.", "error");
        return;
    }
    var label = btn.textContent;
    btn.disabled = true;
    btn.textContent = "...";
    var det = {
        page_index: d.pageIndex,
        label: footnote ? cfg.footnoteLabel : d.label,
        label_id: footnote ? cfg.footnoteLabelId : d.labelId,
        confidence: 1.0,
        bbox: footnote ? d.bbox : d.guess,
        img_width: d.imgW,
        img_height: d.imgH,
    };
    fetch("/scans/" + cfg.docId + "/add-single-detection/", {
        method: "POST",
        headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": cfg.csrfToken,
        },
        body: JSON.stringify(det),
    })
        .then(function (r) { return r.json(); })
        .then(function (data) {
            if (!data || data.status === "error" || data.error) {
                btn.disabled = false;
                btn.textContent = label;
                showToast((data && (data.message || data.error)) || "Could not add the box");
                return;
            }
            if (data.added === false) {
                if (window.adoptDetection) window.adoptDetection(data.replaced_id, data.detection_id);
            } else if (window.addDetectionRow) {
                det.id = data.detection_id;
                window.addDetectionRow(det);
            }
            showSaved(data);
            refreshFindings();
        })
        .catch(function () {
            btn.disabled = false;
            btn.textContent = label;
            showToast("Could not add the box");
        });
}

// The text card's "Grow footnote": the page's footnote box beside the
// block is resized over it, through the endpoint a drag of its handles
// uses, so one footnote box covers the line it stopped short of and no
// seam is left. A model box becomes a hand-drawn one the next compute
// keeps; the viewer follows the id the server answers.
function growDetection(btn) {
    var d = _getDetectionData(btn);
    var id = parseInt(btn.dataset.growId, 10);
    var bbox = (btn.dataset.growBbox || "").split(",").map(function (v) { return parseFloat(v); });
    if (!d || !id || bbox.length !== 4 || bbox.some(isNaN)) return;
    var cfg = window.SCAN_CONFIG;
    var label = btn.textContent;
    btn.disabled = true;
    btn.textContent = "...";
    fetch("/scans/" + cfg.docId + "/update-detection/", {
        method: "POST",
        headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": cfg.csrfToken,
        },
        body: JSON.stringify({ detection_id: id, new_bbox: bbox }),
    })
        .then(function (r) { return r.json(); })
        .then(function (data) {
            if (!data || data.status === "error" || data.error) {
                btn.disabled = false;
                btn.textContent = label;
                showToast((data && (data.message || data.error)) || "Could not grow the box");
                return;
            }
            if (window.moveDetectionBox) {
                window.moveDetectionBox(id, data.detection_id, bbox, d.pageIndex);
            }
            showSaved(data);
            refreshFindings();
        })
        .catch(function () {
            btn.disabled = false;
            btn.textContent = label;
            showToast("Could not grow the box");
        });
}
// "Cover the line" of a card about a redaction that covers part of a
// line of text: the box is moved to cover the whole line (the card's
// ``cover``, the box grown over the reader's cell), through the same
// endpoint as a drag of its handles. A computed box becomes a
// hand-drawn one the next compute keeps, and the endpoint rebuilt the
// findings, so the card goes.
function coverCutLine(btn) {
    var row = btn.closest("[data-redaction-id]");
    if (!row) return;
    var cfg = window.SCAN_CONFIG;
    var id = parseInt(row.dataset.redactionId);
    var cover = row.dataset.cover.split(",").map(function (v) { return parseFloat(v); });
    var bbox = { x0: cover[0], y0: cover[1], x1: cover[2], y1: cover[3] };
    var label = btn.textContent;
    btn.disabled = true;
    btn.textContent = "...";
    fetch("/scans/" + cfg.docId + "/redactions/" + id + "/move/", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": cfg.csrfToken },
        body: JSON.stringify(bbox),
    })
        .then(function (r) { return r.json(); })
        .then(function (data) {
            if (!data || data.status !== "ok") {
                btn.disabled = false;
                btn.textContent = label;
                showToast((data && data.message) || "Could not move the box");
                return;
            }
            if (window.applyRedactionMove) {
                window.applyRedactionMove(parseInt(row.dataset.pageIndex), id, data.id, bbox);
            }
            showSaved(data);
            refreshFindings();
        })
        .catch(function () {
            btn.disabled = false;
            btn.textContent = label;
            showToast("Could not move the box");
        });
}

// "Cover with margin" of a dismissed "text in no box" card: the page's
// bottom margin strip is pulled up to just over the card's block, through
// the endpoint a drag of the strip's handles uses, so the block and
// everything under it is whited out. The boxes the strip then covers are
// dismissed by the server, dropped from the page with one Undo.
//
// The state is the page's, never the button's: every card the strip was
// pulled up for, the strip's place before the first cover, the computed
// row it replaced, and the boxes it dismissed. A second card of the page
// pulls it further up, or only joins when it is covered already.
// "Uncover", from any of them, puts the page back as it was before the
// first cover: the computed strip through its own restore (which takes
// the moved copy away), a hand-drawn one moved back, the dismissed boxes
// restored. The state lives here, outside the sidebar, which every write
// draws again; it lasts the page load.
var _marginCovers = {};

function _marginCoverRow(btn) {
    return btn.closest("[data-bbox]");
}

function _marginCoverKey(row) {
    return row.dataset.pageIndex + ":" + row.dataset.bbox;
}

// The buttons say what a press would do, after every draw of the sidebar.
function labelMarginCovers() {
    document.querySelectorAll("[data-cover-margin]").forEach(function (btn) {
        var row = _marginCoverRow(btn);
        if (!row) return;
        var page = _marginCovers[row.dataset.pageIndex];
        var covered = page && page.keys.indexOf(_marginCoverKey(row)) !== -1;
        btn.textContent = covered ? "Uncover" : "Cover with margin";
    });
}

function _marginMove(id, bbox) {
    var cfg = window.SCAN_CONFIG;
    return fetch("/scans/" + cfg.docId + "/redactions/" + id + "/move/", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": cfg.csrfToken },
        body: JSON.stringify(bbox),
    }).then(function (r) { return r.json(); });
}

function _marginRestore(id) {
    var cfg = window.SCAN_CONFIG;
    return fetch("/scans/" + cfg.docId + "/redactions/" + id + "/restore/", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": cfg.csrfToken },
    }).then(function (r) { return r.json(); });
}

function coverWithMargin(btn) {
    var row = _marginCoverRow(btn);
    if (!row || !window.marginCoverFor) return;
    var pageIndex = parseInt(row.dataset.pageIndex);
    var key = _marginCoverKey(row);
    var page = _marginCovers[row.dataset.pageIndex];
    var label = btn.textContent;
    var fail = function (message) {
        btn.disabled = false;
        btn.textContent = label;
        showToast(message || "Could not move the margin");
    };

    if (page && page.keys.indexOf(key) !== -1) {
        // Uncover: the page as it was before its first cover.
        btn.disabled = true;
        btn.textContent = "...";
        var back = page.computedId
            ? _marginRestore(page.computedId)
            : _marginMove(page.id, page.from);
        back.then(function (data) {
            if (!data || data.status !== "ok") { fail(data && data.message); return; }
            delete _marginCovers[row.dataset.pageIndex];
            if (page.computedId) {
                if (window.reloadRedactionPage) window.reloadRedactionPage(pageIndex);
            } else if (window.applyRedactionMove) {
                window.applyRedactionMove(pageIndex, page.id, data.id, page.from);
            }
            if (page.dismissed.length && window.marginCoverRestore) {
                // Restores the boxes one by one, then refreshes the cards
                // and shows the server's line.
                window.marginCoverRestore(page.dismissed, page.removed, pageIndex);
            } else {
                showSaved(data);
                refreshFindings();
            }
        }).catch(function () { fail(); });
        return;
    }

    var plan = window.marginCoverFor(
        pageIndex,
        row.dataset.bbox.split(",").map(function (v) { return parseFloat(v); }),
        parseFloat(row.dataset.imgW),
        parseFloat(row.dataset.imgH)
    );
    if (!plan) {
        showToast("This page has no bottom margin strip to move (or it has not loaded: open the page first)");
        return;
    }
    if (plan.to.y0 >= plan.from.y0) {
        if (page) {
            // The strip another card pulled up covers this block too.
            page.keys.push(key);
            labelMarginCovers();
        } else {
            showToast("The bottom margin already covers this block");
        }
        return;
    }
    btn.disabled = true;
    btn.textContent = "...";
    _marginMove(plan.id, plan.to).then(function (data) {
        if (!data || data.status !== "ok") { fail(data && data.message); return; }
        if (!page) {
            page = _marginCovers[row.dataset.pageIndex] = {
                computedId: plan.origin === "computed" ? plan.id : null,
                from: plan.from,
                keys: [],
                dismissed: [],
                removed: [],
            };
        }
        page.id = data.id;
        page.keys.push(key);
        if (window.applyRedactionMove) window.applyRedactionMove(pageIndex, plan.id, data.id, plan.to);
        var removed = window.marginCoverDropped ? window.marginCoverDropped(data, pageIndex) : [];
        if (removed.length || (data.dismissed || []).length) {
            page.dismissed = page.dismissed.concat(data.dismissed || []);
            page.removed = page.removed.concat(removed);
        } else {
            showSaved(data);
        }
        // The move rebuilt the page's cards under new ids: the sidebar is
        // drawn again, and the labels follow the state above.
        refreshFindings();
    }).catch(function () { fail(); });
}

// "Remove the box" of the same card: the box reaches into text that
// should stay (a headnote box over a line of the opinion), so it goes,
// through the endpoint of the box's own Dismiss button. The endpoint
// rebuilt the findings, so the card goes.
function removeCutBox(btn) {
    var row = btn.closest("[data-redaction-id]");
    if (!row) return;
    var cfg = window.SCAN_CONFIG;
    var id = parseInt(row.dataset.redactionId);
    var label = btn.textContent;
    btn.disabled = true;
    btn.textContent = "...";
    fetch("/scans/" + cfg.docId + "/redactions/" + id + "/dismiss/", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": cfg.csrfToken },
    })
        .then(function (r) { return r.json(); })
        .then(function (data) {
            if (!data || data.status !== "ok") {
                btn.disabled = false;
                btn.textContent = label;
                showToast((data && data.message) || "Could not remove the box");
                return;
            }
            if (window.applyRedactionRemove) {
                window.applyRedactionRemove(parseInt(row.dataset.pageIndex), id);
            }
            showSaved(data);
            refreshFindings();
        })
        .catch(function () {
            btn.disabled = false;
            btn.textContent = label;
            showToast("Could not remove the box");
        });
}

// The "+" of a missing-caption row under an opinion card: a caption
// box drawn where the card guesses the caption is (the row's boxes,
// the ones a click flashes), through the same endpoint as the drawer.
// The guess is usually the right shape and nearly the right place, so
// the curator places it with one press and resizes it on the page when
// it is off. The endpoint rebuilt the findings, and a live caption box
// in the pairing's place answers the card; the row says so, because
// the opinion cards are drawn with the page and are not fetched again.
function addMissingCaption(btn) {
    var row = btn.closest(".missing-opinion");
    if (!row || !row.dataset.boxes) return;
    var cfg = window.SCAN_CONFIG;
    var box = row.dataset.boxes.split(",").map(function (s) { return parseFloat(s.trim()); });
    if (box.length !== 4 || box.some(isNaN)) return;
    btn.disabled = true;
    btn.textContent = "...";
    var det = {
        page_index: parseInt(row.dataset.pdfIndex),
        label: row.dataset.label,
        label_id: parseInt(row.dataset.labelId),
        confidence: 1.0,
        bbox: box,
        img_width: parseInt(row.dataset.imgW),
        img_height: parseInt(row.dataset.imgH),
    };
    fetch("/scans/" + cfg.docId + "/add-single-detection/", {
        method: "POST",
        headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": cfg.csrfToken,
        },
        body: JSON.stringify(det),
    })
        .then(function (r) { return r.json(); })
        .then(function (data) {
            if (!data || data.status === "error" || data.error) {
                btn.disabled = false;
                btn.textContent = "+";
                showToast((data && (data.message || data.error)) || "Could not add the box");
                return;
            }
            if (data.added === false) {
                if (window.adoptDetection) window.adoptDetection(data.replaced_id, data.detection_id);
            } else if (window.addDetectionRow) {
                det.id = data.detection_id;
                window.addDetectionRow(det);
            }
            btn.remove();
            row.classList.add("opacity-60");
            var tag = row.querySelector(".bg-red-600");
            if (tag) {
                tag.textContent = "caption added";
                tag.classList.remove("bg-red-600");
                tag.classList.add("bg-green-600");
            }
            showSaved(data);
            refreshFindings();
        })
        .catch(function () {
            btn.disabled = false;
            btn.textContent = "+";
            showToast("Could not add the box");
        });
}

// Pulse one or more boxes over a page for a few seconds: the box a
// finding card names, or the image boxes an opinion card's chip names.
// The boxes are in the detection's image pixels. The page is drawn
// lazily, so the draw waits for its canvas, up to a few seconds: a page
// far from the one in view is fetched and rendered after the scroll.
// A link into the viewer with a page in its hash jumps there once the
// page list exists: ``#pdf=<index>`` is the position in the drawn space
// (data-pdf-index), and ``box=x0,y0,x1,y1&w=<width>&h=<height>``, in
// image pixels, flashes that box on the page. The card review opens
// step 2 at the card's page this way, into one named tab per volume, so
// a hash change in that tab jumps again. A link may name the apply run
// its index belongs to (``run=<pk>``, the opinion review's link): the
// jump is then made only when the viewer draws that run, since the
// same index is another page in a newer run or in the volume as
// uploaded. A hash with no run jumps as before.
function jumpToHashTarget(attempt) {
    attempt = attempt || 0;
    var params = new URLSearchParams((location.hash || "").replace(/^#/, ""));
    var index = parseInt(params.get("pdf"), 10);
    if (isNaN(index)) return;
    var run = params.get("run");
    if (run !== null && run !== String(SCAN_CONFIG.finalRun)) return;
    var target = document.querySelector('.lazy-page[data-pdf-index="' + index + '"]');
    if (!target) {
        if (attempt < 75) {
            setTimeout(function () { jumpToHashTarget(attempt + 1); }, 200);
        }
        return;
    }
    var el = document.createElement("span");
    el.dataset.pdfIndex = String(index);
    var box = (params.get("box") || "").split(",").map(parseFloat);
    var imgW = parseInt(params.get("w"), 10);
    var imgH = parseInt(params.get("h"), 10);
    if (box.length === 4 && box.every(isFinite) && imgW > 0 && imgH > 0) {
        el.dataset.boxes = box.join(",");
        el.dataset.imgW = String(imgW);
        el.dataset.imgH = String(imgH);
    }
    goToPage(el);
}
document.addEventListener("DOMContentLoaded", function () { jumpToHashTarget(0); });
window.addEventListener("hashchange", function () { jumpToHashTarget(0); });

function _flashBoxes(container, boxes, imgW, imgH, attempt) {
    attempt = attempt || 0;
    if (!attempt) {
        document.querySelectorAll(".unmatched-highlight").forEach(function (e) {
            e.remove();
        });
    }
    setTimeout(function () {
        var wrapper = container.querySelector(".canvas-wrapper");
        var canvas = container.querySelector(".pdf-canvas");
        if (!wrapper || !canvas || !canvas.offsetWidth) {
            if (attempt < 15) _flashBoxes(container, boxes, imgW, imgH, attempt + 1);
            return;
        }

        var sx = canvas.offsetWidth / (imgW || 1);
        var sy = canvas.offsetHeight / (imgH || 1);

        boxes.forEach(function (bbox) {
            var div = document.createElement("div");
            div.className = "unmatched-highlight";
            div.style.position = "absolute";
            div.style.left = bbox[0] * sx + "px";
            div.style.top = bbox[1] * sy + "px";
            div.style.width = (bbox[2] - bbox[0]) * sx + "px";
            div.style.height = (bbox[3] - bbox[1]) * sy + "px";
            div.style.border = "3px solid #f59e0b";
            div.style.background = "rgba(245, 158, 11, 0.15)";
            div.style.zIndex = "20";
            div.style.pointerEvents = "none";
            div.style.borderRadius = "2px";
            div.style.animation = "unmatched-pulse 1s ease-in-out 3";
            wrapper.appendChild(div);

            setTimeout(function () {
                div.remove();
            }, 5000);
        });
    }, 400);
}

function approveDetection(btn) {
    var d = _getDetectionData(btn);
    if (!d) return;
    var cfg = window.SCAN_CONFIG;
    btn.disabled = true;
    btn.textContent = "...";
    fetch("/scans/" + cfg.docId + "/approve-detection/", {
        method: "POST",
        headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": cfg.csrfToken,
        },
        body: JSON.stringify({detection_id: d.detectionId}),
    })
        .then(function (r) {
            return r.json();
        })
        .then(function (data) {
            // A refusal (409, 404) must not read as work done (#240).
            if (!data || data.status === "error") {
                btn.disabled = false;
                btn.textContent = "Approve";
                showToast((data && data.message) || "Failed to approve detection");
                return;
            }
            // Not an automatic re-pair (#196): the pairing endpoint
            // now queues the whole redaction computation, which
            // renders every page and takes the volume out of review,
            // and re-pairing on request is off for now. The view says
            // what the edit did and did not change (#322): the
            // approval makes the box the curator's own (#414), which
            // the next pairing reads at 1.0, and the card stays (its
            // chip reads 1.0 and loses the check mark) until that
            // pairing runs. The page's box follows the row that holds
            // it now, and the section is fetched again (#240 PR D).
            if (window.adoptDetection) {
                window.adoptDetection(data.replaced_id, data.detection_id);
            }
            showSaved(data);
            refreshFindings();
        })
        .catch(function () {
            console.error("Failed to approve detection");
            showToast("Failed to approve detection");
        });
}

function deleteUnmatchedDetection(btn) {
    var d = _getDetectionData(btn);
    if (!d) return;
    var cfg = window.SCAN_CONFIG;
    btn.disabled = true;
    btn.textContent = "...";
    fetch("/scans/" + cfg.docId + "/delete-detection/", {
        method: "POST",
        headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": cfg.csrfToken,
        },
        body: JSON.stringify({detection_id: d.detectionId}),
    })
        .then(function (r) {
            return r.json();
        })
        .then(function (data) {
            if (!data || data.status === "error") {
                btn.disabled = false;
                // The button is a glyph, not a word (#299): the old text
                // here wrote "Delete" over the cross after a refusal.
                btn.textContent = "\u2715";
                showToast(
                    (data && data.message) || "Could not dismiss the detection"
                );
                return;
            }
            showSaved(data);
            refreshFindings();
        })
        .catch(function () {
            console.error("Failed to dismiss detection");
            showToast("Could not dismiss the detection");
        });
}

// --- The findings of review 2 (#240 PR D) ---
//
// One section, rendered by the server from the Issue rows, and fetched
// again after every write: the endpoints rebuild the findings, so the
// cards are true the moment the answer comes back. The action bar is
// refreshed with it, because the approve button carries the open count.

function _applyFindings(data) {
    var section = document.getElementById("review-findings");
    if (!section) return;
    if (data && typeof data.html === "string") section.innerHTML = data.html;
    labelFindingCards();
    labelMarginCovers();
    if (typeof window.refreshProcessActionBar === "function") {
        window.refreshProcessActionBar();
    }
}

function refreshFindings() {
    var cfg = window.SCAN_CONFIG;
    if (!document.getElementById("review-findings")) return Promise.resolve();
    return fetch("/scans/" + cfg.docId + "/findings/", {
        headers: { "X-Requested-With": "XMLHttpRequest" },
    })
        .then(function (r) { return r.json(); })
        .then(_applyFindings)
        .catch(function () { /* keep the stale section; a reload still works */ });
}
window.refreshFindings = refreshFindings;

// The cheap recompute (#305). The endpoint writes the cards again from
// the detection, boundary and redaction rows and answers the section it
// wrote, so one request does the rebuild and the swap. It moves no box:
// the measurement that pairs the opinions again is the action bar's
// "Recompute redactions" button.
function rebuildFindings(btn) {
    var cfg = window.SCAN_CONFIG;
    if (btn) btn.disabled = true;
    fetch("/scans/" + cfg.docId + "/findings/rebuild/", {
        method: "POST",
        headers: {
            "X-CSRFToken": cfg.csrfToken,
            "Content-Type": "application/json",
        },
    })
        .then(function (r) { return r.json(); })
        .then(function (data) {
            if (!data || data.status !== "ok") {
                if (btn) btn.disabled = false;
                showToast((data && data.message) || "Could not rebuild the findings.", "error");
                return;
            }
            // The button is inside the section, so the swap replaces it
            // with a fresh, enabled one. Nothing to enable here.
            _applyFindings(data);
            showSaved(data);
        })
        .catch(function () {
            if (btn) btn.disabled = false;
            showToast("Could not rebuild the findings.", "error");
        });
}
window.rebuildFindings = rebuildFindings;

// The server renders a card's page as its position (p.<n>), because the
// fragment has no printed-page map. The viewer has one, in the page map
// it draws the pages from, so it writes the printed number over the
// position, on load and after every swap. Both renders then agree.
function labelFindingCards() {
    var viewer = document.getElementById("pdf-viewer");
    if (!viewer || !viewer.dataset.pageMap) return;
    var logical = {};
    try {
        JSON.parse(viewer.dataset.pageMap).forEach(function (entry) {
            if (entry && entry.pdf_index !== undefined && entry.logical_number !== undefined) {
                logical[entry.pdf_index] = entry.logical_number;
            }
        });
    } catch (e) { return; }
    document.querySelectorAll("#review-findings [data-finding-page]").forEach(function (el) {
        var idx = parseInt(el.dataset.findingPage, 10);
        if (isNaN(idx)) return;
        var label = logical[idx];
        el.textContent = "p." + (label !== undefined && label !== null ? label : idx + 1);
    });
}
window.labelFindingCards = labelFindingCards;
document.addEventListener("DOMContentLoaded", labelFindingCards);

function _postFinding(path, issueId) {
    var cfg = window.SCAN_CONFIG;
    return fetch("/scans/" + cfg.docId + "/findings/" + path + "/", {
        method: "POST",
        headers: {
            "X-CSRFToken": cfg.csrfToken,
            "Content-Type": "application/json",
        },
        body: JSON.stringify({ issue_id: issueId }),
    }).then(function (r) { return r.json(); });
}

function _findingAction(btn, path, issueId, failure) {
    btn.disabled = true;
    _postFinding(path, issueId)
        .then(function (data) {
            if (!data || data.status !== "ok") {
                btn.disabled = false;
                showToast((data && data.message) || failure, "error");
                return;
            }
            showSaved(data);
            refreshFindings();
        })
        .catch(function () {
            btn.disabled = false;
            showToast(failure, "error");
        });
}

function dismissFinding(btn, issueId) {
    _findingAction(btn, "dismiss", issueId, "Could not dismiss the finding.");
}

function restoreFinding(btn, issueId) {
    _findingAction(btn, "restore", issueId, "Could not take the dismissal back.");
}

function withdrawStaleEdit(btn, issueId) {
    _findingAction(btn, "withdraw", issueId, "Could not withdraw the decision.");
}

function deleteDuplicates(btn) {
    var cfg = window.SCAN_CONFIG;
    var msg = btn.dataset.message;
    var match = msg.match(/\[([0-9, ]+)\]/);
    if (!match) return;
    var pdfPages = match[1].split(",").map(function (s) {
        return parseInt(s.trim());
    });
    var toDelete = pdfPages.slice(1);
    if (
        !confirm(
            "Delete duplicate PDF page(s) " +
                toDelete.join(", ") +
                "? (keeping page " +
                pdfPages[0] +
                ")"
        )
    )
        return;
    Promise.all(
        toDelete.map(function (p) {
            return fetch("/scans/" + cfg.docId + "/delete-page/", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRFToken": cfg.csrfToken,
                },
                body: JSON.stringify({ pdf_page: p }),
            }).then(function (r) {
                return r.json();
            });
        })
    ).then(function () {
        btn.textContent = "Deleted";
        btn.disabled = true;
        btn.closest(".issue-card").style.opacity = "0.3";
    });
}

/**
 * Mark the unnumbered front of the volume for deletion in one step.
 *
 * The card's message ends with the run in brackets, the way the
 * duplicate card carries its pages. One request names them all, so
 * the curator confirms once, and the page containers already drawn
 * take the deleted look without a reload.
 *
 * @param {HTMLElement} btn - The card's button.
 */
function deleteFrontMatter(btn) {
    var cfg = window.SCAN_CONFIG;
    var match = (btn.dataset.message || "").match(/\[([0-9, ]+)\]/);
    if (!match) return;
    var pdfPages = match[1].split(",").map(function (s) {
        return parseInt(s.trim());
    });
    var span = pdfPages.length === 1 ? "PDF page " + pdfPages[0]
        : "PDF pages " + pdfPages[0] + "-" + pdfPages[pdfPages.length - 1];
    if (!confirm("Mark " + span + " (" + pdfPages.length + " page" +
        (pdfPages.length === 1 ? "" : "s") + ") for deletion?")) {
        return;
    }
    fetch("/scans/" + cfg.docId + "/delete-page/", {
        method: "POST",
        headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": cfg.csrfToken,
        },
        body: JSON.stringify({ pdf_pages: pdfPages }),
    })
        .then(function (r) { return r.json(); })
        .then(function (data) {
            if (data.status !== "ok") {
                showToast(data.error || "Could not mark these pages for deletion.");
                return;
            }
            pdfPages.forEach(function (p) {
                if (Array.isArray(window.deletedPages) && window.deletedPages.indexOf(p) === -1) {
                    window.deletedPages.push(p);
                }
                var pageDiv = document.getElementById("page-" + p);
                if (pageDiv && typeof markPageAsDeleted === "function") {
                    markPageAsDeleted(pageDiv, p, "PDF p.", cfg.csrfToken, cfg.docId);
                }
            });
            btn.textContent = "Marked";
            btn.disabled = true;
            btn.closest(".issue-card").style.opacity = "0.3";
            if (typeof window.refreshProcessActionBar === "function") {
                window.refreshProcessActionBar();
            }
            if (typeof window.onPageEditSaved === "function") {
                window.onPageEditSaved();
            }
        });
}

// --- Opinion boundaries (#240 PR C) ---
//
// Every card names a boundary row. Dismiss and Undo post the row id and
// reload, as recomputeRedactions does: the cards are rendered by the
// server, and a reload is the one path that cannot disagree with it.
// The two anchor buttons enter a pick mode; the viewer
// (viewer_step2.js) calls window.boundaryPickTarget() on a click on a
// detection box, and finishBoundaryPick posts the move.

function _postBoundary(path, body) {
    var cfg = window.SCAN_CONFIG;
    return fetch("/scans/" + cfg.docId + "/boundaries/" + path + "/", {
        method: "POST",
        headers: {
            "X-CSRFToken": cfg.csrfToken,
            "Content-Type": "application/json",
        },
        body: JSON.stringify(body),
    }).then(function (r) {
        return r.json().then(function (data) {
            data._httpOk = r.ok;
            return data;
        });
    });
}

function _boundaryFailed(data) {
    // The endpoint's refusal (a 409 with a message) or a transport
    // fault: say what came back, and leave the card as it was.
    var msg = (data && data.message) || "The change was not saved.";
    if (window.showToast) showToast(msg, "error");
    else alert(msg);
}

function dismissBoundary(btn) {
    var card = btn.closest(".opinion-nav");
    if (!card) return;
    btn.disabled = true;
    _postBoundary("dismiss", { boundary_id: parseInt(card.dataset.boundaryId) })
        .then(function (data) {
            if (data.status !== "ok") { btn.disabled = false; _boundaryFailed(data); return; }
            showSavedAfterReload(data);
            window.location.reload();
        })
        .catch(function (err) { btn.disabled = false; _boundaryFailed({ message: String(err) }); });
}

function restoreBoundary(btn) {
    var card = btn.closest(".opinion-nav");
    if (!card) return;
    btn.disabled = true;
    _postBoundary("restore", { boundary_id: parseInt(card.dataset.boundaryId) })
        .then(function (data) {
            if (data.status !== "ok") { btn.disabled = false; _boundaryFailed(data); return; }
            showSavedAfterReload(data);
            window.location.reload();
        })
        .catch(function (err) { btn.disabled = false; _boundaryFailed({ message: String(err) }); });
}

var _boundaryPick = null;

function pickBoundaryAnchor(btn, which) {
    var card = btn.closest(".opinion-nav");
    if (!card) return;
    var idx = parseInt(card.dataset.index || "0");
    var op = _opinions[idx];
    if (!op) return;
    cancelBoundaryPick();
    _boundaryPick = { boundaryId: op.id, which: which, op: op, card: card };
    document.body.classList.add("boundary-pick");
    card.classList.add("picking");
    var banner = document.createElement("div");
    banner.id = "boundary-pick-banner";
    banner.className = "rounded bg-purple-700 text-white text-xs px-3 py-2 shadow";
    banner.textContent = which === "start"
        ? "Click a case caption box to set the start of opinion #" + (idx + 1) + " (Esc to cancel)"
        : "Click a key icon box to set the end of opinion #" + (idx + 1) + " (Esc to cancel)";
    document.body.appendChild(banner);
}

function cancelBoundaryPick() {
    if (!_boundaryPick) return;
    _boundaryPick.card.classList.remove("picking");
    _boundaryPick = null;
    document.body.classList.remove("boundary-pick");
    var banner = document.getElementById("boundary-pick-banner");
    if (banner) banner.remove();
}

// Called by the viewer with the detection under the click. Returns true
// when the click was consumed by the pick mode.
window.boundaryPickTarget = function (det) {
    if (!_boundaryPick || !det) return false;
    var wanted = _boundaryPick.which === "start" ? "CASE_CAPTION" : "KEY_ICON";
    if (det.label !== wanted) {
        if (window.showToast) showToast("Pick a " + wanted.replace("_", " ").toLowerCase() + " box.", "warning");
        return true;
    }
    var op = _boundaryPick.op;
    var start, end;
    if (_boundaryPick.which === "start") {
        start = { detection_id: det.id };
        end = op.key_detection_id
            ? { detection_id: op.key_detection_id }
            : { page_index: op.key_page, x: op.end.x, y: op.end.y };
    } else {
        end = { detection_id: det.id };
        start = op.caption_detection_id
            ? { detection_id: op.caption_detection_id }
            : { page_index: op.caption_page, x: op.start.x, y: op.start.y };
    }
    // The row is replaced whatever wrote it: the endpoint dismisses a
    // computed boundary, and withdraws a curator's addition while it
    // carries its dismissal, so a second move leaves one boundary.
    var body = { start: start, end: end, replaces: op.id };
    cancelBoundaryPick();
    _postBoundary("add", body)
        .then(function (data) {
            if (data.status !== "ok") { _boundaryFailed(data); return; }
            showSavedAfterReload(data);
            window.location.reload();
        })
        .catch(function (err) { _boundaryFailed({ message: String(err) }); });
    return true;
};

document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") cancelBoundaryPick();
});

// The expensive recompute (#305). The endpoint queues the work and
// answers at once (#196): the pairing, the redaction boxes and the
// margin strips are measured together on the daemon, because they all
// read the same detections and the measurement renders every page. The
// reload below shows the progress bar, which reloads again when the
// daemon parks the scan.
function recomputeRedactions() {
    var cfg = window.SCAN_CONFIG;
    if (cfg.step < 2) return false;
    var btn = document.getElementById("recompute-btn");
    if (!btn) return false;
    // The confirm says what the measurement keeps and what it can
    // change (#305). Every row stays, and a dismiss lands again on the
    // box it named; but a text box the new reading makes much narrower
    // can lose its dismiss and come back, as a "not applied" card.
    if (!window.confirm(
        "The redactions are measured again from the boxes as they are now. " +
        "This volume leaves the review while the server works, and the page " +
        "reloads when the server is done. Your boxes and your decisions are " +
        "kept. A text box you dismissed can come back when the new reading " +
        "makes it much narrower. Continue?"
    )) return false;
    btn.textContent = "Queueing...";
    btn.disabled = true;
    fetch("/scans/" + cfg.docId + "/compute-redactions/", {
        method: "POST",
        headers: { "X-CSRFToken": cfg.csrfToken },
    })
        .then(function (r) {
            return r.json();
        })
        .then(function (data) {
            // The refusal shape of every other endpoint of step 2:
            // {status: "error", message} (#305).
            if (!data || data.status !== "queued") {
                btn.textContent = "Recompute redactions";
                btn.disabled = false;
                showToast((data && data.message) || "Could not queue the recompute.", "error");
                return;
            }
            showSavedAfterReload(data);
            window.location.reload();
        })
        .catch(function (err) {
            btn.textContent = "Recompute redactions";
            btn.disabled = false;
            showToast("Could not queue the recompute: " + err, "error");
        });
    return false;
}
window.recomputeRedactions = recomputeRedactions;

// --- Helper to read detection data from data-* attributes ---

function _getDetectionData(el) {
    var row = el.closest("[data-unmatched-page]");
    if (!row) return null;
    return {
        logicalPage: parseInt(row.dataset.logicalPage),
        pageIndex: parseInt(row.dataset.pageIndex),
        bbox: row.dataset.bbox.split(",").map(function (s) { return parseFloat(s.trim()); }),
        imgW: parseInt(row.dataset.imgW),
        imgH: parseInt(row.dataset.imgH),
        label: row.dataset.unmatchedLabel,
        labelId: parseInt(row.dataset.labelId),
        detectionId: parseInt(row.dataset.detectionId),
        // A missed-bracket card: the bracket's own place in the cell.
        guess: row.dataset.guess
            ? row.dataset.guess.split(",").map(function (s) { return parseFloat(s.trim()); })
            : null,
    };
}
