"""The headnote brackets the reader saw and the model did not (#328).

A headnote bracket must be redacted. YOLO finds the box, and a missed
box leaves the bracket in the deliverable. ``uncovered_headnote`` asks
whether a redaction covers a box the model found; no check asked
whether a box is absent.

**dots.mocr is the second witness, and it is too noisy alone.** It
writes the bracket as text, so a bracket with no box shows up. Measured
on scan 2845 (387 So.3d, 1293 pages) the comparison gives 18
candidates, of which 5 are true: the other 13 are the star-pagination
mark, a bar with a small page number under it, which dots.mocr writes
as ``[5]``, ``[6]`` or ``[120]``.

**The bracket numbers are the third witness, and they remove the
noise.** West numbers the headnotes of an opinion from 1 upwards, and
the brackets in the body name every number, so the numbers of one
opinion have no hole. A candidate that fills a hole is a missed
bracket; a candidate whose number the opinion already names is the
star-pagination mark. Measured: 5 candidates on scan 2845, all 5 true,
and none on scan 1828, whose 61 brackets all have a box.

The rule, in :func:`missing`, and nothing else writes the finding:

    A bracket the reader saw and the model did not, whose number the
    opinion is missing, is a finding. No live ``HEADNOTE_BRACKET`` box
    covers it; at least one number it names is named by no covered
    bracket of its opinion; and its lowest number is not above that
    opinion's highest plus one.

Two halves, in two places. :func:`write_rows` runs in the compute,
which holds the OCR document, and stores one ``BracketReading`` row per
reading. :func:`missing` runs in ``findings.rebuild``, reads rows only
and no S3, and judges. So a curator who draws the missing box makes the
card go at the next rebuild, with no recompute.

**Three limits, named rather than guarded.**

1. *The last headnote of an opinion is invisible.* The highest number
   is what the boxes name, so nothing above it makes a hole. Closing it
   needs the count of headnotes, and that count is not readable: the
   ``HEADNOTE`` boxes equal it in only 6 of the 8 opinions of scan
   1828, because a headnote that breaks over a column gives a second
   box.
2. *A star-pagination mark whose number is exactly the highest plus one
   gives a card.* The mark passes both tests: its number is a hole, and
   it is not above the sequence. Measured over scans 1828 and 2845, no
   mark is in that position, and no fourth witness separates the two:
   the mark and the bracket both open a paragraph, and **no** reading
   of either volume holds the token alone -- 0 of 956, so the length of
   the cell says nothing.
3. *A card names the page of the reading, not of the missed bracket.*
   When a mark fills a real hole, the curator is sent to the mark. The
   number on the card is still the right one to look for.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from statistics import median

from blackletter.models import Label
from django.db import transaction

from scanning import boundaries, detections
from scanning.models import (
    ApplyRun,
    BracketReading,
    CheckName,
    Detection,
    Issue,
    OpinionBoundary,
    Scan,
)

logger = logging.getLogger(__name__)

#: A headnote bracket, at the **start** of a cell. The offset is the
#: filter, not a nicety: a bracketed number inside a paragraph is the
#: star-pagination mark of a regional reporter, and matching those
#: turned 18 candidates into 93 on scan 2845. A bracket is always the
#: first characters of its cell: all 61 on scan 1828, 913 of 988
#: tokens on scan 2845.
#: The one group is what the brackets hold, a number and any run of
#: ``, n`` and ``-n`` after it: a paragraph that answers three headnotes
#: or more opens with ``[10, 11, 12]`` (#721). :func:`expand` reads it.
_TOKEN_BODY = r"\[\s*(\d{1,3}(?:\s*[,\-–—]\s*\d{1,3})*)\s*\]"
TOKEN = re.compile("^" + _TOKEN_BODY)

#: The numbers and the separators of what a token holds, in order.
_TOKEN_PART = re.compile(r"\d{1,3}|[,\-–—]")

#: A headnote bracket at the start of **any line** of a text, with the
#: white space around it, for the OCR text of an opinion (#373). The
#: engines other than dots.mocr join paragraphs, so one block can hold
#: a bracket at the start of each of its lines. One token per line: in
#: ``[10] [22] Next`` the second token is a star-pagination mark. A
#: bracketed number inside a line is a footnote reference or a bracket
#: the page prints, and stays. The groups are :data:`TOKEN`'s, so
#: :func:`expand` reads a match of either.
LINE_TOKEN = re.compile(r"(?m)^[ \t]*" + _TOKEN_BODY + r"[ \t]*")

#: The label of the boxes this module compares itself with.
BRACKET_LABEL = "HEADNOTE_BRACKET"

#: The most of a token a reading keeps, the width of
#: ``BracketReading.raw``. The card sizes its box by the token's
#: characters (:func:`_guess`), so the token is kept whole: a list of
#: thirty numbers fits (#721).
MAX_RAW_CHARS = 128

#: A number above this is not a headnote number. A West opinion with
#: more than 99 headnotes does not exist in the corpus, and the cap
#: keeps a printed page number out of the sequence.
MAX_NUMBER = 99

#: How far outside a cell the centre of a box may sit and still count
#: as covering it, as a fraction of the page. dots.mocr and the model
#: read two renders of one page, exact to about one pixel.
COVER_PAD = 0.005


@dataclass(frozen=True)
class Reading:
    """One bracket the OCR read, in the pixels of its own render.

    :param page_index: The 0-based page of the document read.
    :param bbox: The cell box, ``(x0, y0, x1, y1)``.
    :param width: The render width in pixels.
    :param height: The render height in pixels.
    :param numbers: The headnote numbers, expanded.
    :param raw: The token as dots.mocr wrote it.
    """

    page_index: int
    bbox: tuple[float, float, float, float]
    width: float
    height: float
    numbers: tuple[int, ...]
    raw: str


def expand(match: re.Match) -> tuple[int, ...]:
    """Return the headnote numbers one token names.

    ``[7]`` is one number, ``[1, 2]`` is two, ``[10, 11, 12]`` is three,
    and ``[16-19]`` is the four it spans: a curator reads a range as
    every number in it, and so does the sequence. A list may hold a
    range, ``[1-3, 7]``.

    The token is refused whole, never read in part: when one of its
    numbers is no headnote number, when a number is below the one
    before it, or when a range starts at the end of another
    (``[1-3-5]``). So ``[120]`` and ``[9-2]`` stay what they were, a
    printed page number and no headnote.

    :param match: A :data:`TOKEN` or :data:`LINE_TOKEN` match.
    :returns: The numbers, in order; empty when they are not headnote
        numbers.
    """
    parts = _TOKEN_PART.findall(match.group(1))
    first = int(parts[0])
    if not 1 <= first <= MAX_NUMBER:
        return ()
    numbers = [first]
    spanned = False
    for separator, text in zip(parts[1::2], parts[2::2], strict=True):
        number = int(text)
        last = numbers[-1]
        if not 1 <= number <= MAX_NUMBER or number < last:
            return ()
        if separator == ",":
            numbers.append(number)
            spanned = False
            continue
        if spanned:
            return ()
        numbers.extend(range(last + 1, number + 1))
        spanned = True
    return tuple(numbers)


def strip_line_tokens(text: str) -> tuple[str, list[str]]:
    """Delete the headnote bracket at the start of every line (#373).

    A match whose numbers :func:`expand` refuses stays, so ``[120]``, a
    printed page number, is not deleted. The white space before the
    token stays and the white space after it goes. A token that fills
    its line takes the whole line with it, one newline included, so
    ``[3]\\nText`` gives ``Text`` and no empty line.

    :param text: One unit's text, as the engine wrote it.
    :returns: ``(the text, the tokens deleted)``, each token as the
        engine wrote it; the text unchanged and an empty list when no
        line starts with a token.
    :rtype: tuple[str, list[str]]
    """
    stripped, removed, _ = strip_line_token_spans(text)
    return stripped, removed


def strip_line_token_spans(
    text: str,
) -> tuple[str, list[str], list[tuple[int, int]]]:
    """:func:`strip_line_tokens`, plus where each deletion was.

    :param text: One unit's text.
    :returns: ``(the text, the tokens deleted, the spans deleted)``,
        each span ``(start, end)`` in the offsets of ``text`` before the
        deletions, so a caller moves its standoff marks over them
        (``markup.shift``, #404).
    :rtype: tuple[str, list[str], list[tuple[int, int]]]
    """
    parts: list[str] = []
    removed: list[str] = []
    spans: list[tuple[int, int]] = []
    kept = 0
    for match in LINE_TOKEN.finditer(text):
        if not expand(match):
            continue
        whole = match.group(0)
        start = match.start() + len(whole) - len(whole.lstrip(" \t"))
        end = match.end()
        if end == len(text) or text[end] == "\n":
            start = match.start()
            if end < len(text):
                end += 1
            elif start > kept and text[start - 1] == "\n":
                start -= 1
        parts.append(text[kept:start])
        removed.append(whole.strip(" \t"))
        spans.append((start, end))
        kept = end
    if not removed:
        return text, [], []
    parts.append(text[kept:])
    return "".join(parts), removed, spans


def read_document(document: dict | None) -> dict[int, list[Reading]]:
    """Read the bracket readings of a glued OCR document, by page.

    The markdown and the cell text of a volume are large, so nothing is
    kept but the readings: a 1300-page document gives about 900 of
    them.

    :param document: The document ``text_fit.load_document`` returns,
        or None.
    :returns: ``{page_index: [Reading]}``; a page with no bracket has
        no entry.
    :rtype: dict[int, list[Reading]]
    """
    out: dict[int, list[Reading]] = {}
    for page in (document or {}).get("pages") or []:
        index = page.get("page_index")
        width = page.get("origin_width") or 0
        height = page.get("origin_height") or 0
        if index is None or not width or not height:
            continue
        for cell in page.get("cells") or []:
            match = TOKEN.match((cell.get("text") or "").lstrip())
            if match is None:
                continue
            numbers = expand(match)
            box = cell.get("bbox") or []
            if not numbers or len(box) != 4:
                continue
            out.setdefault(index, []).append(
                Reading(
                    page_index=index,
                    bbox=(
                        float(box[0]),
                        float(box[1]),
                        float(box[2]),
                        float(box[3]),
                    ),
                    width=float(width),
                    height=float(height),
                    numbers=numbers,
                    raw=match.group(0),
                )
            )
    return out


def write_rows(scan: Scan, document: dict | None, run: ApplyRun | None) -> int:
    """Delete the scan's readings of ``run`` and write them again.

    A disposable row, the rule of a model ``Detection``: the compute
    owns them, and a second compute replaces the set. **Every reading
    of the scan goes, not only the run's.** The compute writes the set
    of the space it measures and :func:`missing` reads that space
    alone, so a superseded run's readings are 900 rows a volume that
    nothing will ever read again.

    A document that did not load leaves the rows alone, because an
    empty set would withdraw every card of a volume whose S3 read
    failed.

    :param scan: The scan.
    :param document: The glued OCR document, or None.
    :param run: The apply run whose space the document's pages are in.
    :returns: How many readings were written.
    """
    if document is None:
        logger.warning(
            "scan %s: no OCR document, so the bracket readings stay as "
            "they were",
            scan.pk,
        )
        return 0
    by_page = read_document(document)
    rows = []
    for index in sorted(by_page):
        edit_id, source_page = detections.source_for_index(scan, index, run)
        for reading in by_page[index]:
            rows.append(
                BracketReading(
                    scan=scan,
                    apply_run=run,
                    source_edit_id=edit_id,
                    source_page=source_page,
                    source_fingerprint=scan.source_fingerprint or "",
                    page_index=index,
                    x0=reading.bbox[0],
                    y0=reading.bbox[1],
                    x1=reading.bbox[2],
                    y1=reading.bbox[3],
                    img_width=int(reading.width),
                    img_height=int(reading.height),
                    numbers=list(reading.numbers),
                    raw=reading.raw[:MAX_RAW_CHARS],
                )
            )
    with transaction.atomic():
        BracketReading.objects.filter(scan=scan).delete()
        BracketReading.objects.bulk_create(rows)
    logger.info(
        "scan %s: %d bracket reading(s) written for run %s",
        scan.pk,
        len(rows),
        run.pk if run else None,
    )
    return len(rows)


def _covers(row: Detection, reading: BracketReading) -> bool:
    """Return whether a box sits in a reading's cell.

    Both boxes are pixels of a 200 dpi render of one page, but of two
    renders, so each is normalized to the fraction of its own render it
    covers. The test is the box's centre, the test
    ``findings._uncovered_headnote_findings`` uses: a cell is a
    paragraph, so a centre inside it is the whole answer.
    """
    if not row.img_width or not row.img_height:
        return False
    if not reading.img_width or not reading.img_height:
        return False
    cx = (row.x0 + row.x1) / 2 / row.img_width
    cy = (row.y0 + row.y1) / 2 / row.img_height
    x0 = reading.x0 / reading.img_width - COVER_PAD
    x1 = reading.x1 / reading.img_width + COVER_PAD
    y0 = reading.y0 / reading.img_height - COVER_PAD
    y1 = reading.y1 / reading.img_height + COVER_PAD
    return x0 <= cx <= x1 and y0 <= cy <= y1


def opinion_of(
    reading: BracketReading,
    ordered: list[tuple[tuple, OpinionBoundary]],
    columns: dict[int, float],
) -> OpinionBoundary | None:
    """Return the standing opinion that holds a reading.

    The last opinion that starts at or before the reading, in the
    reading order ``boundaries.reading_key`` defines, and only when the
    reading is not past that opinion's end page. The order, not the
    page span alone, is what settles a page two opinions share: one
    ends high in the left column and the next starts in the right one.

    :param reading: The reading.
    :param ordered: ``[(key, boundary)]``, sorted, from
        :func:`_ordered_opinions`.
    :param columns: ``boundaries.column_boundaries`` for the pages.
    :returns: The boundary, or None when no opinion holds the reading.
    """
    x, y = boundaries.to_points(
        reading.x0, reading.y0, reading.img_width, reading.img_height
    )
    key = boundaries.position_key(reading.page_index, x, y, columns)
    found = None
    for start, row in ordered:
        if start > key:
            break
        found = row
    if found is None or reading.page_index > found.end_page_index:
        return None
    return found


def _ordered_opinions(
    scan: Scan, rows: list[OpinionBoundary], pages: set[int]
) -> tuple[list[tuple[tuple, OpinionBoundary]], dict[int, float]]:
    """Return the standing opinions with their sort keys, and the columns.

    One query for the column boxes of the pages that matter: the
    opinion starts, plus the pages that hold a reading.
    """
    starts = {row.start_page_index for row in rows}
    columns = boundaries.column_boundaries(scan, starts | pages)
    ordered = sorted(
        (
            (boundaries.reading_key(row, columns), row)
            for row in rows
            if not row.is_dismissed
        ),
        key=lambda pair: pair[0],
    )
    return ordered, columns


def missing(
    scan: Scan, rows: list[OpinionBoundary], run: ApplyRun | None
) -> Iterator[dict]:
    """Yield one finding per bracket the model missed.

    Rows only: the readings of the measured run, the live
    ``HEADNOTE_BRACKET`` rows, and the standing boundaries. No S3 read
    and no render, so ``findings.rebuild`` may call it in a request.

    :param scan: The scan.
    :param rows: ``boundaries.standing(scan)``.
    :param run: The apply run the rows are measured against, or None.
    :yields: The finding dicts ``findings.rebuild`` writes.
    """
    readings = list(
        BracketReading.objects.filter(scan=scan, apply_run=run).order_by(
            "page_index", "y0", "x0"
        )
    )
    if not readings or not rows:
        return
    boxes: dict[int, list[Detection]] = {}
    for row in Detection.objects.live().filter(scan=scan, label=BRACKET_LABEL):
        boxes.setdefault(row.page_index, []).append(row)

    pages = {reading.page_index for reading in readings}
    ordered, columns = _ordered_opinions(scan, rows, pages)

    # Two passes over the readings. The first says which are covered,
    # and their numbers are the sequence of each opinion; the second
    # judges the uncovered ones against it. One pass cannot do it: a
    # candidate is judged against brackets that come after it.
    named: dict[int, set[int]] = {}
    uncovered: list[tuple[BracketReading, OpinionBoundary]] = []
    samples: list[tuple[float, float, float, float]] = []
    for reading in readings:
        opinion = opinion_of(reading, ordered, columns)
        if opinion is None:
            continue
        cover = next(
            (
                row
                for row in boxes.get(reading.page_index, [])
                if _covers(row, reading)
            ),
            None,
        )
        if cover is not None:
            named.setdefault(opinion.pk, set()).update(reading.numbers)
            samples.append(_shape_sample(cover, reading))
        else:
            uncovered.append((reading, opinion))

    shape = _bracket_shape(samples)
    for reading, opinion in uncovered:
        covered = named.get(opinion.pk, set())
        # An opinion whose brackets the model found none of says
        # nothing, and the reading is written as a finding: the model
        # missing every bracket of an opinion is the fault this check
        # exists for. Measured over scans 1828 and 2845, no opinion is
        # in that state, so the branch costs nothing either way.
        holes = sorted(set(reading.numbers) - covered)
        if not holes:
            # The opinion already names every number this token names,
            # so the token is the star-pagination mark.
            continue
        if covered and min(reading.numbers) > max(covered) + 1:
            # Above the sequence: a page number, not a headnote.
            continue
        yield _finding(reading, holes, _guess(reading, shape))


#: The render width the bracket shape is measured at: a reporter page
#: at 200 dpi. A reading of another render scales the shape by its own
#: width, so the two meet without either knowing the other's density.
REFERENCE_WIDTH = 1700.0

#: The bracket's place in its cell when the volume has no model bracket
#: to measure it from, in the pixels of :data:`REFERENCE_WIDTH`: the
#: paragraph indent, the drop from the cell's top, the width of one
#: character of the token and the token's height. Measured on
#: 722 S.W.3d, where a 51 by 30 px ``[nn]`` sits 32 px in from the
#: cell's edge. Per character, so ``[31, 32]`` is twice ``[30]``; in
#: pixels and not shares of the cell, so a one-line cell gets a bracket
#: the size of its type and not a fraction of its short width.
DEFAULT_SHAPE = (32.0, 0.0, 12.75, 30.0)


#: How far in from its column's left edge a headnote bracket may start,
#: in the pixels of :data:`REFERENCE_WIDTH`: the bracket opens its
#: paragraph, so at most the first-line indent (32 px on 722 S.W.3d,
#: :data:`DEFAULT_SHAPE`) and a column box drawn loose of the text lie
#: before it. A bracketed letter or word further in (a court's ``[a]``)
#: is no headnote bracket.
LEFT_EDGE_PX = 120.0


def at_column_left(row: Detection, column_rows: list[Detection]) -> bool:
    """Say whether a bracket box sits at the left edge of its column.

    The column is the group of ``TEXT_COLUMN`` boxes of the page
    (``columns.column_groups``) whose extent holds the middle of the
    box, and its left edge is that group's least ``x0``. A box no
    column holds, or a page with no column box, is not judged and
    answers True: only a box that a column holds and that starts more
    than :data:`LEFT_EDGE_PX` in from that column's edge answers False.

    :param row: The bracket box.
    :param column_rows: The live ``TEXT_COLUMN`` rows of its page.
    :returns: Whether the box may be a headnote bracket by its place.
    :rtype: bool
    """
    from scanning import columns

    width = float(row.img_width or REFERENCE_WIDTH)
    spans = [
        (
            c.x0 * width / float(c.img_width or width),
            c.x1 * width / float(c.img_width or width),
        )
        for c in column_rows
    ]
    middle = (row.x0 + row.x1) / 2.0
    for group in columns.column_groups(spans):
        left = min(spans[i][0] for i in group)
        right = max(spans[i][1] for i in group)
        if left <= middle <= right:
            return row.x0 - left <= LEFT_EDGE_PX * width / REFERENCE_WIDTH
    return True


def _shape_sample(row: Detection, reading: BracketReading) -> tuple:
    """Return where ``row`` sits in ``reading``'s cell, in reference pixels.

    The offset of the box from the cell's top-left corner, the box's
    width per character of the token the reading printed, and its
    height, all scaled to :data:`REFERENCE_WIDTH`, so that a cell of
    any width places its own bracket by the type of this volume.
    """
    scale = REFERENCE_WIDTH / float(reading.img_width or REFERENCE_WIDTH)
    sx = float(reading.img_width) / float(row.img_width or reading.img_width)
    sy = float(reading.img_height) / float(
        row.img_height or reading.img_height
    )
    chars = max(len(reading.raw or ""), 1)
    return (
        (row.x0 * sx - reading.x0) * scale,
        (row.y0 * sy - reading.y0) * scale,
        (row.x1 - row.x0) * sx * scale / chars,
        (row.y1 - row.y0) * sy * scale,
    )


def _bracket_shape(samples: list[tuple]) -> tuple:
    """Return the volume's bracket shape: the median of each measure.

    The brackets the model did find say where a bracket sits in a
    paragraph of this volume's type and how wide its characters are;
    with none found, the shape of 722 S.W.3d stands in.
    """
    if not samples:
        return DEFAULT_SHAPE
    return tuple(median(sample[i] for sample in samples) for i in range(4))


def _guess(reading: BracketReading, shape: tuple) -> list[float]:
    """Return where the missed bracket is, inside the reading's cell.

    The cell is the paragraph; the bracket is its first token. The
    guess is the volume's bracket shape laid at the cell's top-left
    corner, as wide as the token's characters, scaled to the reading's
    render and held inside the cell, so the card can flash the token
    and not the paragraph, and an "add" can draw the box there.
    """
    x0, y0, x1, y1 = (float(v) for v in reading.bbox)
    scale = float(reading.img_width or REFERENCE_WIDTH) / REFERENCE_WIDTH
    dx, dy, per_char, h = (measure * scale for measure in shape)
    w = per_char * max(len(reading.raw or ""), 1)
    gx0 = min(max(x0 + dx, x0), x1)
    gy0 = min(max(y0 + dy, y0), y1)
    gx1 = min(max(gx0 + w, gx0 + 1.0), x1)
    gy1 = min(max(gy0 + h, gy0 + 1.0), y1)
    return [round(v, 1) for v in (gx0, gy0, gx1, gy1)]


def _finding(
    reading: BracketReading, holes: list[int], guess: list[float]
) -> dict:
    """Build the finding dict of one missed bracket.

    The metadata is what ``findings.address_of`` keys a dismissal by
    (``bbox``, the cell), and what ``_getDetectionData`` in
    ``viewer_sidebar.js`` reads off a detection card. ``guess`` is the
    bracket's own place in the cell, the box the card flashes and the
    box its "add" draws as a ``HEADNOTE_BRACKET`` detection.
    """
    numbers = ", ".join(str(n) for n in holes)
    plural = "s" if len(holes) > 1 else ""
    return {
        "check_name": CheckName.MISSING_HEADNOTE_BRACKET,
        "target": Issue.Target.DETECTION,
        "page_number": reading.page_index + 1,
        "message": (
            f"The reader found headnote bracket{plural} {numbers} "
            f"here ({reading.raw}), and the model did not."
        ),
        "metadata": {
            "page_index": reading.page_index,
            "label": BRACKET_LABEL,
            "bbox": reading.bbox,
            "img_width": reading.img_width,
            "img_height": reading.img_height,
            "source_edit": reading.source_edit_id,
            "source_page": reading.source_page,
            "raw": reading.raw,
            "numbers": holes,
            "guess": guess,
            "label_id": Label[BRACKET_LABEL].value,
        },
    }
