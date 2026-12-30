"""The final XML of an opinion: the approved text and the tagger's spans (#432).

Two inputs, and nothing else:

- the approved text (#375), the object at ``Opinion.approved_text_key``:
  the paragraphs of ``body`` with their marks, the ``footnotes``, and
  the page table with the printed numbers;
- the tagger's spans (#272), the object at ``Opinion.tag_key``: one
  ``{paragraph, start, end, label}`` per span, in the offsets of
  ``body[paragraph]["text"]``.

:func:`build` merges them into one XML document in the shape of the
CAP casebody, the shape CourtListener reads (``harvard_opinions.py``,
#408): the citations (#435), the head matter (``parties``,
``docketnumber``, ``court``, ``decisiondate``, ``attorneys``, ...)
before one ``opinion`` for each
writing of the cluster (#442), whose paragraphs carry the marks of the
approved text, the ``page-number`` of every page the text crosses, and
the ``footnote`` elements of that writing at its end.

**A writing starts at its author.** The majority starts where the head
matter ends (:func:`head_matter_end`); a concurrence or a dissent
starts at an ``author`` span that starts its paragraph
(:func:`opinion_starts`), and its ``type`` is read from its words
(:func:`opinion_type`, :data:`OPINION_TYPES`). A type the table does
not read refuses the XML (:class:`OpinionTypeError`), never a guess,
so a developer adds the phrase. A footnote goes to the writing that
holds its mark (:func:`assign_footnotes`).

**The spans are the tags, the approved text is the rest.** A span that
covers a whole paragraph is that paragraph's element (``<court>``); a
span that covers a part is an inline element inside it. The tagger was
trained on its own label names, and :data:`ELEMENTS` is the one table
from a label to the CAP element. ``heading`` and ``separator`` have no
CAP element and keep their own name. The spans are read through
:func:`repair_spans` first (#474): the tagger labels tokens and the
engines read a caption as one block, and the stored spans stay as the
tagger wrote them. The head matter has no bold (#474).

**The syllabus is the untagged run under its heading (#518).** The
tagger has no label for it, so :func:`syllabus_range` reads it off two
signals: the start is the paragraph the ensemble stamped
``syllabus_start`` (the ``SYLLABUS`` detection over the heading line)
or a head-matter heading whose words are in :data:`SYLLABUS_HEADINGS`,
and the end is the first later paragraph that the caption spans cover
most of (the disposition line, the vote line, the attorneys), else the
author line. Each paragraph of the run is one ``<syllabus>`` element
with no span inside it, the CAP shape; the heading keeps its place,
its page number and its footnote mark. The run is head matter whatever
:func:`head_matter_end` says.

**The text is the text the tagger read.** The approved text keeps a
``\\n`` where a line or a column ended, and a word cut there. The XML
writes the characters of ``markup.projected_characters``, the rule of
the tagger's input, so a word is joined and a paragraph reads as one
line, and every span and every mark moves through the same map.

The review page computes the document at each request, and the export
for CourtListener (``final_xml``, #408) stores the same build. Pure
standard library plus ``markup`` and eyecite, on purpose, like
``paragraphs``: a test builds it from two dicts. The citation of the
case in its own reporter comes from the row, so the caller passes it
(:func:`main_citation`). :func:`display_html` and :func:`source_html`
are the two views of the review page's display
(``views_process.opinion_final_xml``).
"""

from __future__ import annotations

import html as _html
import re
import xml.etree.ElementTree as ET
from bisect import bisect_left
from dataclasses import dataclass, field

from scanning import markup

#: The tagger label and the CAP element it writes. A label that is not
#: here is written by :func:`element_of`, so a new label of the model
#: shows in the XML and does not break the build.
ELEMENTS = {
    "party": "party",
    "separator": "separator",
    "docketnumber": "docketnumber",
    "court": "court",
    "datefiled": "decisiondate",
    "otherdate": "otherdate",
    "history": "history",
    "attorneys": "attorneys",
    "judges": "judges",
    "disposition": "disposition",
    "author": "author",
    "heading": "heading",
}

#: The version of the document :func:`build` writes, the ``schema``
#: attribute of ``<casebody>``. Raise it when the same two inputs give
#: another XML: the export (``final_xml``, #408) then writes every
#: stored document again, and CourtListener reads the number. 2 writes
#: the syllabus (#518). CourtListener's ``import_scanned_opinions``
#: skips a number it does not support, and the public XML reference on
#: the FLP wiki has to describe it (see "The final XML" in the README).
SCHEMA = 2

#: The CAP element that holds a run of ``party`` and ``separator``.
PARTIES = "parties"
PARTY_ELEMENTS = frozenset({ELEMENTS["party"], ELEMENTS["separator"]})

#: The label whose first paragraph starts the opinion (:func:`head_matter_end`).
AUTHOR = "author"
HEADING = "heading"
HISTORY = "history"
JUDGES = "judges"
#: The labels of the caption alone. ``judges``, ``disposition`` and
#: ``heading`` are not here: the end of a main opinion and its body
#: hold them too.
HEAD_MATTER_LABELS = frozenset({
    "party", "separator", "docketnumber", "court", "datefiled",
    "otherdate", "attorneys", "history",
})  # fmt: skip

#: The element of a paragraph of the syllabus (#518), the CAP element
#: CourtListener's importer reads into ``OpinionCluster.syllabus``, one
#: element per paragraph, which it joins. Not a tagger label.
SYLLABUS = "syllabus"
#: The words of a heading that opens a syllabus, folded by
#: :func:`heading_words`: the Supreme Court Reporter prints the first,
#: N.W.2d, S.E.2d, F.4th and A.3d the second. A closed table: the
#: detection opens a syllabus under any other wording.
SYLLABUS_HEADINGS = frozenset({"syllabus", "syllabus by the court"})
#: The labels whose spans close the syllabus: a caption line, the vote
#: line, the disposition. A paragraph they cover :data:`CLOSER_SHARE`
#: of ends the run; a span that merely appears does not, because a
#: syllabus paragraph can start with a party name, and the tagger
#: reads a citation inside the run as ``docketnumber``.
CLOSER_LABELS = HEAD_MATTER_LABELS | frozenset({JUDGES, "disposition"})
CLOSER_SHARE = 0.5

#: The element of a citation of the case (#435), the one CourtListener's
#: importer reads (``import_scanned_opinions.get_citation_strings``).
CITATION = "citation"
#: The element of a ``sup`` mark whose text is a footnote label.
FOOTNOTE_MARK = "footnotemark"
PAGE_NUMBER = "page-number"

#: The element of a picture of the text (#463), and the image inside
#: it: CourtListener draws the stored XML as HTML, so the picture is an
#: ``img`` whose ``src`` is the JPEG as a data URI, sized to the place it
#: has on the page.
FIGURE = "figure"
IMAGE = "img"
#: CSS pixels per point: an ``img`` takes its size in CSS pixels, 96 to
#: the inch, and a point is 1/72 of one, so the printed size holds.
PIXELS_PER_POINT = 96 / 72
#: The only ``src`` the XML writes and the display draws.
_DATA_URI = re.compile(r"^data:image/(?:jpeg|png);base64,[A-Za-z0-9+/=]+$")

#: The elements that give the text its shape. Every other element is a
#: role: a tag of the tagger (or ``parties``), drawn with the tint of its
#: role, the review sheet of centralia.
STRUCTURE = frozenset({
    "casebody", "opinion", "p", "blockquote", "heading", "footnote",
    "ul", "ol", "li", "table", "tr", "td", "em", "strong", "sup", "s",
    FOOTNOTE_MARK, PAGE_NUMBER, FIGURE, IMAGE,
})  # fmt: skip

#: The ``type`` of a CAP ``opinion`` (#442). Every value is a key of
#: CourtListener's map from the Harvard type to ``Opinion.type``
#: (``harvard_opinions.map_opinion_type`` and
#: ``harvard_merge.HarvardConversionUtil.types_mapping``, which agree
#: at courtlistener 58784cac); :data:`CL_TYPES` is that key set, and a
#: test pins every type to it. A value outside it is ``combined`` in one
#: importer and an error in the other.
MAJORITY = "majority"
PLURALITY = "plurality"
UNANIMOUS = "unanimous"
CONCURRENCE = "concurrence"
IN_PART = "concurring-in-part-and-dissenting-in-part"
DISSENT = "dissent"
REHEARING = "rehearing"
REMITTITUR = "remittitur"
ON_THE_MERITS = "on-the-merits"
ON_MOTION_TO_STRIKE = "on-motion-to-strike-cost-bill"
CL_TYPES = frozenset({
    UNANIMOUS, MAJORITY, PLURALITY, CONCURRENCE, IN_PART, DISSENT,
    REMITTITUR, REHEARING, ON_THE_MERITS, ON_MOTION_TO_STRIKE,
})  # fmt: skip

#: The word forms of a role, a closed set: "concurrent" and
#: "concurrently" are no role.
_CONCUR = r"concur(?:s|red|ring|rence|rences)?\b"
_DISSENT = r"dissent(?:s|ed|ing)?\b"
#: The words of a writing that name its type, tried in this order over
#: the folded text of :func:`role_text`. "Dissenting in part" alone is
#: the type of both, the one CAP value of a partial dissent. Between
#: ``concur`` and ``dissent`` the earlier word wins
#: (:func:`opinion_type`), so "dissenting, in which X concurs" is a
#: dissent. A stage of the case comes last: its heading can sit above
#: the author of a dissent.
OPINION_TYPES: tuple[tuple[re.Pattern, str], ...] = (
    (
        re.compile(
            rf"\b{_CONCUR},? in part,? (?:and|&|but) {_DISSENT} in part\b"
            rf"|\b{_DISSENT},? in part,? (?:and|&|but) {_CONCUR} in part\b"
            rf"|\b{_DISSENT} in part\b"
        ),
        IN_PART,
    ),
    (re.compile(rf"\b(?:{_CONCUR}|{_DISSENT})"), ""),
    (re.compile(r"\brehearing\b"), REHEARING),
    (re.compile(r"\bon the merits\b"), ON_THE_MERITS),
    (re.compile(r"\bremittitur\b"), REMITTITUR),
    (re.compile(r"\bmotion to strike\b"), ON_MOTION_TO_STRIKE),
)
#: The start of a text after the author line that names its role:
#: "(dissenting).", "concurring.", "I respectfully dissent." A sentence
#: that names a role later ("We concur with the trial court that ...")
#: is the opinion's text, not its role.
_ROLE_LEAD = re.compile(
    r"\(?\s*(?:i\s+(?:respectfully\s+)?|specially\s+)?"
    rf"(?:{_CONCUR}|{_DISSENT})"
)
#: The types of a writing that end the one before it when its author
#: line is the first after the head matter: a per curiam majority has no
#: author line, and its first author is a concurrence's or a dissent's.
SEPARATE_TYPES = frozenset({CONCURRENCE, IN_PART, DISSENT})
#: The words of the first writing that make it other than the majority.
FIRST_OPINION_TYPES: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(r"\bplurality\b"), PLURALITY),
    (re.compile(r"\bunanimous"), UNANIMOUS),
)
#: How much of the text after the author :func:`role_text` reads: its
#: first sentence, cut at a period that does not end an abbreviation
#: of a name or a title ("J.", "C. J.", "Mr.").
_ROLE_REACH = 300
_SENTENCE_STOP = re.compile(
    r"(?<!\b[A-Z])(?<!\bJJ)(?<!\bMr)(?<!\bMrs)(?<!\bCh)(?<!\bJr)"
    r"[.;:!?](?=\s|$)"
)


#: The layers of the inline elements, outermost first: a list item
#: holds a span, and a span holds the marks of the approved text.
_BLOCK, _SPAN, _INLINE = 0, 1, 2
_INLINE_RANK = {
    markup.STRONG: 0,
    markup.EM: 1,
    markup.STRIKE: 2,
    markup.SUP: 3,
}


#: What a span may leave out at the edges of a paragraph it covers
#: whole: space and punctuation, never a word.
_EDGE = " \n\t.,;:"


def _covers(text: str, start: int, end: int) -> bool:
    """Return whether a span covers a paragraph whole.

    The worker trims a span to its words, so a span that leaves out
    only :data:`_EDGE` at the edges covers it whole. The one rule of
    "this paragraph is that element", and of "this paragraph is a
    caption line" (:func:`head_matter_end`).

    :param text: The paragraph's text.
    :param start: The span's start in it.
    :param end: The span's end, exclusive.
    :rtype: bool
    """
    return start <= len(text) - len(text.lstrip(_EDGE)) and end >= len(
        text.rstrip(_EDGE)
    )


class CasebodyError(Exception):
    """The spans do not describe the approved text."""


class OpinionTypeError(CasebodyError):
    """A writing whose words :data:`OPINION_TYPES` does not read (#442).

    The view logs it as an error, so a developer adds the phrase.
    """


@dataclass
class _Element:
    start: int
    end: int
    layer: int
    rank: int
    name: str
    attrs: dict = field(default_factory=dict)


#: An XML name, less the colon of a namespace. A label that is not one
#: (``other date``) would write a document no parser reads.
_XML_NAME = re.compile(r"[A-Za-z_][\w.-]*\Z")
#: The characters XML 1.0 does not allow, which OCR text can carry
#: (a vertical tab, a form feed, a lone surrogate).
_NOT_XML = dict.fromkeys(
    [
        *range(0x00, 0x09),
        0x0B,
        0x0C,
        *range(0x0E, 0x20),
        *range(0xD800, 0xE000),
        0xFFFE,
        0xFFFF,
    ]
)


def element_of(label: str) -> str:
    """Return the CAP element of one tagger label.

    A label of :data:`ELEMENTS` gives its CAP name. Any other label
    keeps its own name where that is an XML name; otherwise every
    character an XML name cannot hold is a ``-``. A ``label-`` goes
    before a name that would start badly, start with ``xml`` (the
    prefix XML keeps for itself), or be an element of the structure
    (:data:`STRUCTURE`, ``parties``), which a reader would take for
    one. So a new label of the model shows in the XML
    and never breaks it; the spans object keeps the label as it was.
    """
    if label in ELEMENTS:
        return ELEMENTS[label]
    name = re.sub(r"[^\w.-]", "-", label) or "label"
    if (
        not _XML_NAME.match(name)
        or name.lower().startswith("xml")
        or name in STRUCTURE
        or name == PARTIES
    ):
        name = f"label-{name}"
    return name


def _escape(text: str) -> str:
    return _html.escape(text.translate(_NOT_XML), quote=False)


def _attrs(attrs: dict) -> str:
    return "".join(
        f' {name}="{_html.escape(str(value).translate(_NOT_XML), quote=True)}"'
        for name, value in attrs.items()
        if value is not None
    )


def _open(element: _Element) -> str:
    return f"<{element.name}{_attrs(element.attrs)}>"


def _write(
    text: str, elements: list[_Element], inserts: dict[int, list[str]]
) -> str:
    """Write ``text`` with its elements, every one closed in its parent.

    At each edge the elements that cover the next character are sorted
    outermost first (layer, then start, then the longer one); the ones
    already open and still wanted stay open, and the rest close and
    open again. So an element that crosses the edge of another is cut
    there, and every other element is written once. An insert (a page
    number) goes after the closes and before the opens of its edge.
    """
    edges = sorted(
        {0, len(text), *inserts}
        | {e.start for e in elements}
        | {e.end for e in elements}
    )
    edges = [edge for edge in edges if 0 <= edge <= len(text)]
    stack: list[_Element] = []
    parts: list[str] = []
    for index, edge in enumerate(edges):
        wanted = sorted(
            (e for e in elements if e.start <= edge < e.end),
            key=lambda e: (e.layer, e.start, -e.end, e.rank),
        )
        shared = 0
        while (
            shared < min(len(stack), len(wanted))
            and stack[shared] is wanted[shared]
        ):
            shared += 1
        parts.extend(f"</{e.name}>" for e in reversed(stack[shared:]))
        parts.extend(inserts.get(edge, []))
        parts.extend(_open(e) for e in wanted[shared:])
        stack = wanted
        if index + 1 < len(edges):
            parts.append(_escape(text[edge : edges[index + 1]]))
    return "".join(parts)


def _page_number(printed: str) -> str:
    return (
        f'<{PAGE_NUMBER} label="{_html.escape(printed, quote=True)}">'
        f"*{_escape(printed)}</{PAGE_NUMBER}>"
    )


def _paragraph(
    paragraph: dict,
    spans: list[dict],
    labels: frozenset[str],
    breaks: dict[int, str],
) -> tuple[str, str]:
    """Write one paragraph of the approved text.

    :param paragraph: A paragraph of ``body`` or of a footnote.
    :param spans: The spans on it, in the offsets of its ``text``.
    :param labels: The footnote labels, for :data:`FOOTNOTE_MARK`.
    :param breaks: ``{offset in text: printed number}`` of the pages
        that start in it.
    :returns: The element, and its inner XML.
    :rtype: tuple[str, str]
    """
    if paragraph.get("kind") == markup.FIGURE:
        return FIGURE, _figure(paragraph, breaks)
    if paragraph.get("kind") == markup.TABLE:
        # A page that starts at a table is numbered in its first cell:
        # the star number is a citation anchor, and no page may lose it.
        numbers = "".join(_page_number(breaks[at]) for at in sorted(breaks))
        table = [list(row) for row in paragraph.get("table") or [] if row]
        cells = [[_escape(cell) for cell in row] for row in table] or [[""]]
        cells[0][0] = numbers + cells[0][0]
        if not table and not numbers:
            cells = []
        rows = "".join(
            "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>"
            for row in cells
        )
        return "table", rows
    source = paragraph.get("text") or ""
    marks = paragraph.get("marks") or []
    items = frozenset(
        mark["start"]
        for mark in marks
        if mark.get("kind") == markup.ITEM and mark.get("start", 0) > 0
    )
    # The characters of the tagger's input, less the line end before an
    # item, which the projection writes as a block edge.
    kept = [
        (position, char)
        for position, char in markup.projected_characters(source, items)
        if not (position + 1 in items and source[position] == "\n")
    ]
    text = "".join(char for _, char in kept)
    sources = [position for position, _ in kept]

    def at(offset: int) -> int:
        return bisect_left(sources, offset)

    listed = paragraph.get("kind") == markup.LIST_ITEM and any(
        mark.get("kind") == markup.ITEM for mark in marks
    )
    if listed:
        name = (
            markup.NUMBERED_LIST
            if paragraph.get("list") == markup.NUMBERED_LIST
            else markup.BULLET_LIST
        )
    elif paragraph.get("kind") == markup.HEADING:
        name = "heading"
    else:
        name = "p"

    elements: list[_Element] = []
    for mark in marks:
        kind = mark.get("kind")
        start, end = at(mark.get("start", 0)), at(mark.get("end", 0))
        if end <= start:
            continue
        if kind == markup.ITEM:
            elements.append(_Element(start, end, _BLOCK, 0, "li"))
        elif kind in _INLINE_RANK:
            element = kind
            if kind == markup.SUP and text[start:end].strip() in labels:
                element = FOOTNOTE_MARK
            elements.append(
                _Element(start, end, _INLINE, _INLINE_RANK[kind], element)
            )

    whole = None
    for span in spans:
        start, end = at(span["start"]), at(span["end"])
        if not text[start:end].strip():
            continue
        element = element_of(span["label"])
        if (
            whole is None
            and name in ("p", "heading")
            and not paragraph.get("blockquote")
            and _covers(text, start, end)
        ):
            whole = element
            continue
        elements.append(_Element(start, end, _SPAN, 0, element))
    if whole:
        name = whole
    # A span named as its paragraph adds nothing: its text stays.
    elements = [
        e for e in elements if not (e.layer == _SPAN and e.name == name)
    ]
    inserts: dict[int, list[str]] = {}
    for offset, printed in breaks.items():
        inserts.setdefault(at(offset), []).append(_page_number(printed))
    inner = _write(text, elements, inserts)
    if paragraph.get("blockquote"):
        if name == "p":
            name = "blockquote"
        else:
            inner = f"<{name}>{inner}</{name}>"
            name = "blockquote"
    return name, inner


def _figure(paragraph: dict, breaks: dict[int, str]) -> str:
    """Write the inner XML of one picture of the text (#463).

    The page numbers of a page that starts at the picture, then one
    ``img``: the JPEG the approval embedded, as a data URI, at the size
    the picture has on the page. A picture with no image (a cut that is
    not a JPEG or a PNG in base64) writes no ``img``, never a broken
    one.

    :param paragraph: A ``figure`` paragraph of the approved body.
    :param breaks: ``{offset: printed number}`` of the pages that start
        at it; a picture has one offset, 0.
    :returns: The inner XML.
    :rtype: str
    """
    numbers = "".join(_page_number(breaks[at]) for at in sorted(breaks))
    figure = paragraph.get("figure") or {}
    src = (
        f"data:{figure.get('content_type') or ''};base64,"
        f"{figure.get('data') or ''}"
    )
    if not _DATA_URI.match(src):
        return numbers
    attrs = {"src": src, "alt": ""}
    for name, key in (("width", "width_pt"), ("height", "height_pt")):
        size = figure.get(key)
        if isinstance(size, int | float) and size > 0:
            attrs[name] = str(round(size * PIXELS_PER_POINT))
    return f"{numbers}<{IMAGE}{_attrs(attrs)}/>"


def _spans_by_paragraph(body: list[dict], spans: list[dict]) -> dict:
    by: dict[int, list[dict]] = {}
    for span in spans:
        index, start, end = (
            span.get("paragraph"),
            span.get("start"),
            span.get("end"),
        )
        if not (
            isinstance(index, int)
            and isinstance(start, int)
            and isinstance(end, int)
            and isinstance(span.get("label"), str)
        ):
            raise CasebodyError(f"a span has no address: {str(span)[:200]}")
        if not 0 <= index < len(body):
            raise CasebodyError(
                f"a span names paragraph {index} of a body of {len(body)}"
            )
        if not 0 <= start < end <= len(body[index].get("text") or ""):
            raise CasebodyError(
                f"a span of paragraph {index} is outside its text: "
                f"{start}-{end}"
            )
        by.setdefault(index, []).append(span)
    return {
        index: sorted(rows, key=lambda s: s["start"])
        for index, rows in by.items()
    }


def _first_author(body: list[dict], by: dict[int, list[dict]]) -> int:
    """Return the first paragraph with an ``author`` span, or the
    length of the body when none has one."""
    return next(
        (
            index
            for index in sorted(by)
            if any(span["label"] == AUTHOR for span in by[index])
        ),
        len(body),
    )


def head_matter_end(body: list[dict], by: dict[int, list[dict]]) -> int:
    """Return the index of the first paragraph of the opinion.

    The head matter ends at the first ``author`` span. The tagger can
    miss a line of the caption (a "Rehearing denied" line, an OCR
    fragment), so a paragraph with no span does not end it: it ends
    after the last paragraph before that author that a span of
    :data:`HEAD_MATTER_LABELS` covers whole (:func:`_covers`), where
    that is later than the leading run of tagged paragraphs. A per curiam opinion has no author line,
    and the first author span is its dissent's; its text holds none of
    those labels, so its head matter ends with the leading run.

    :param body: The body paragraphs.
    :param by: The spans of each paragraph (:func:`_spans_by_paragraph`).
    :returns: The index.
    :rtype: int
    """
    author = _first_author(body, by)
    run = 0
    while run < author and run in by:
        run += 1
    # A caption line is a whole block: a date or a court named in a
    # sentence of the opinion is a span over some of its words.
    caption = [
        index
        for index in sorted(by)
        if index < author
        and any(
            span["label"] in HEAD_MATTER_LABELS
            and _covers(
                body[index].get("text") or "", span["start"], span["end"]
            )
            for span in by[index]
        )
    ]
    return max(run, caption[-1] + 1) if caption else run


# ── The syllabus (#518) ─────────────────────────────────────────────
_LETTERS = re.compile(r"[^a-z]+")


def heading_words(text: str | None) -> str:
    """Return the words of a text, letters alone, one space between
    them: "Syllabus *" and "SYLLABUS." both read ``syllabus``."""
    return " ".join(_LETTERS.sub(" ", (text or "").lower()).split())


def is_syllabus_heading(text: str | None) -> bool:
    """Return whether a text is the heading that opens a syllabus, by
    its words (:data:`SYLLABUS_HEADINGS`). The one test of the words,
    read by :func:`syllabus_range` and by the ensemble's card
    (``ensemble.syllabus_doubts``, #518)."""
    return heading_words(text) in SYLLABUS_HEADINGS


def _heading_words(paragraph: dict) -> str:
    return heading_words(paragraph.get("text"))


def _is_heading(paragraph: dict, spans: list[dict]) -> bool:
    """Return whether a paragraph is a heading: by its kind, or by a
    ``heading`` span that covers it whole."""
    if paragraph.get("kind") == markup.HEADING:
        return True
    text = paragraph.get("text") or ""
    return any(
        span["label"] == HEADING and _covers(text, span["start"], span["end"])
        for span in spans
    )


def _closer_share(paragraph: dict, spans: list[dict]) -> float:
    """Return the share of a paragraph's characters that spans of
    :data:`CLOSER_LABELS` cover.

    A ``heading`` span counts beside a closer label: on a caption line
    in capitals or italics the model changes the label word by word
    (the flicker of :func:`_one_caption_label`), and reads "Appeal
    from the Circuit Court of Mercer County, The Honorable ..., Judge,
    Civil Action No. ..." as ``heading`` then ``history``. The
    syllabus paragraphs carry no span, so a heading span alone, with
    no caption label beside it, is a heading and closes nothing.
    """
    length = len((paragraph.get("text") or "").strip(_EDGE))
    if not length:
        return 0.0
    labels = CLOSER_LABELS
    if any(span["label"] in CLOSER_LABELS for span in spans):
        labels = CLOSER_LABELS | {HEADING}
    covered = sum(
        max(0, span["end"] - span["start"])
        for span in spans
        if span["label"] in labels
    )
    return min(covered / length, 1.0)


def _bound(body: list[dict], by: dict[int, list[dict]], split: int) -> int:
    """Return the paragraph the syllabus can never reach.

    The first author line when it is the majority's. A per curiam has
    no author line, and its first ``author`` span is a dissent's
    (:func:`head_matter_end`), so the bound is then ``split``, the end
    of the head matter: a stamp or a heading inside the per curiam's
    own text opens nothing, and a run with no closer never takes the
    majority for the syllabus.

    :param body: The body paragraphs.
    :param by: The spans of each paragraph.
    :param split: :func:`head_matter_end`.
    :rtype: int
    """
    author = _first_author(body, by)
    if author == len(body):
        return split
    words = role_text(body, by, author)
    if _type_of(words, OPINION_TYPES) in SEPARATE_TYPES:
        return split
    return author


def syllabus_range(
    body: list[dict], by: dict[int, list[dict]], split: int
) -> range:
    """Return the paragraphs of the syllabus, empty for none.

    **The start** is the first paragraph before :func:`_bound` that the
    ensemble stamped ``syllabus_start`` (the ``SYLLABUS`` detection of
    the run, or a curator's box in review 2), or that is a heading
    whose words are in :data:`SYLLABUS_HEADINGS`, and whose run holds a
    paragraph: a stamped caption line closes itself and falls through
    to the heading below. A start with those
    words is the heading: it keeps its place, with its page number and
    its footnote mark, and the run begins after it. A stamped start
    with other words is the first paragraph of the syllabus itself (a
    box a curator drew over the text), and the run begins at it.

    **The end** is the first later paragraph that spans of
    :data:`CLOSER_LABELS` cover :data:`CLOSER_SHARE` of: the
    disposition line, the vote line or the attorneys. With no such
    paragraph the run ends at the bound: the majority's author line,
    or the end of the head matter when there is none, so a syllabus
    never runs into an opinion the spans do not mark off.

    :param body: The body paragraphs.
    :param by: The spans of each paragraph (:func:`_spans_by_paragraph`).
    :param split: :func:`head_matter_end`.
    :returns: The range of the syllabus paragraphs.
    :rtype: range
    """
    bound = _bound(body, by, split)
    starts = [
        index
        for index, paragraph in enumerate(body[:bound])
        if paragraph.get("syllabus_start")
        or (
            _is_heading(paragraph, by.get(index, []))
            and _heading_words(paragraph) in SYLLABUS_HEADINGS
        )
    ]
    # The first start whose run holds a paragraph: a box drawn a line
    # high stamps the caption line above the heading, which closes
    # itself, and the heading below it opens the run instead.
    for start in starts:
        heading = _heading_words(body[start]) in SYLLABUS_HEADINGS
        first = start + 1 if heading else start
        end = next(
            (
                index
                for index in range(first, bound)
                if _closer_share(body[index], by.get(index, []))
                >= CLOSER_SHARE
            ),
            bound,
        )
        if end > first:
            return range(first, end)
    return range(0)


def _syllabus_paragraph(
    paragraph: dict, labels: frozenset[str], breaks: dict[int, str]
) -> tuple[str, str]:
    """Write one paragraph of the syllabus: a ``syllabus`` element
    with the text's marks and page numbers, no span inside it and no
    list item, the CAP shape. A picture or a table keeps its element."""
    plain = dict(
        paragraph,
        kind=(
            paragraph["kind"]
            if paragraph.get("kind") in (markup.FIGURE, markup.TABLE)
            else "paragraph"
        ),
        blockquote=False,
        marks=[
            mark
            for mark in paragraph.get("marks") or []
            if mark.get("kind") != markup.ITEM
        ],
    )
    name, inner = _paragraph(plain, [], labels, breaks)
    return (SYLLABUS if name == "p" else name), inner


# ── The repair of the spans (#474) ──────────────────────────────────
#: The labels that two spans of one line keep apart: two parties of one
#: line are two elements of ``parties``.
_NEVER_JOINED = frozenset({"party", "separator"})
#: A word, with the letters after an apostrophe: "court's" is one word.
_WORD = re.compile(r"\w+(?:['\u2019]\w+)*")


def _words(paragraph: dict) -> list[tuple[int, int]]:
    """Return the ``(start, end)`` of each word in the paragraph's text.

    A word is found in the characters :func:`_paragraph` writes
    (``markup.projected_characters``), so a word cut at a line end
    ("Color-\\nado") is one word, as the tagger read it and the XML
    writes it. The offsets are the source text's.

    :param paragraph: A body paragraph.
    :rtype: list[tuple[int, int]]
    """
    source = paragraph.get("text") or ""
    items = frozenset(
        mark["start"]
        for mark in paragraph.get("marks") or []
        if mark.get("kind") == markup.ITEM and mark.get("start", 0) > 0
    )
    kept = markup.projected_characters(source, items)
    text = "".join(char for _, char in kept)
    return [
        (kept[word.start()][0], kept[word.end() - 1][0] + 1)
        for word in _WORD.finditer(text)
    ]


def _snap_to_words(paragraph: dict, rows: list[dict]) -> list[dict]:
    """Give every word a span edge cuts to the longest span that touches it.

    The tagger labels tokens, and a token is often part of a word, so a
    label can change inside it (``Color|ado``, ``TR|UST`` with the
    ``TR`` left out). The longest span is the one the model was surest
    of: the line it labels whole. The other spans lose their share of
    the word, and a span left with no text is dropped. The words are
    :func:`_words`.

    The first word of a paragraph never goes to an ``author`` span that
    did not start it: an author span that starts its paragraph opens a
    writing (:func:`opinion_starts`), and the tagger cuts the judge's
    name of a vote line ("Ciklin, J., concurs in part.") into a
    ``judges`` and an ``author`` span.

    :param paragraph: A body paragraph.
    :param rows: Its spans, copies the caller owns.
    :returns: The spans in text order.
    :rtype: list[dict]
    """
    text = paragraph.get("text") or ""
    for start, end in _words(paragraph):
        touching = [r for r in rows if r["start"] < end and r["end"] > start]
        if not touching or (
            len(touching) == 1
            and touching[0]["start"] <= start
            and touching[0]["end"] >= end
        ):
            continue
        owners = touching
        if not text[:start].strip(_EDGE):
            owners = [
                r
                for r in touching
                if r["label"] != AUTHOR or r["start"] <= start
            ]
            if not owners:
                continue
        owner = max(owners, key=lambda r: r["end"] - r["start"])
        for row in touching:
            if row is owner:
                row["start"] = min(row["start"], start)
                row["end"] = max(row["end"], end)
                continue
            if row["start"] >= start:
                row["start"] = max(row["start"], end)
            if row["end"] <= end:
                row["end"] = min(row["end"], start)
    kept = sorted(
        (
            row
            for row in rows
            if row["start"] < row["end"]
            and text[row["start"] : row["end"]].strip()
        ),
        key=lambda r: r["start"],
    )
    merged: list[dict] = []
    for row in kept:
        # Two pieces of one label that now share a word are one span.
        if (
            merged
            and merged[-1]["label"] == row["label"]
            and row["start"] <= merged[-1]["end"]
        ):
            merged[-1]["end"] = max(merged[-1]["end"], row["end"])
        else:
            merged.append(row)
    return merged


def _one_caption_label(rows: list[dict]) -> set[int]:
    """Give a caption line's flickers its one caption label.

    On a line in capitals the model changes the label word by word
    (``history``, ``heading``, ``history``, ``judges``: "APPEAL FROM
    THE UNITED STATES DISTRICT COURT ... [Hon. John J. McConnell, Jr.,
    U.S. District Judge]"). On a head-matter line with one label of
    :data:`HEAD_MATTER_LABELS` that covers more characters than the
    other spans together, a ``heading`` span takes that label, and so
    does any other span with that label on both sides. A ``judges``
    span takes it on a ``history`` line alone, where CAP writes the
    judge below ("[Hon. ..., U.S. District Judge]"): the judges and the
    attorneys are never mixed, and a panel the engines read into an
    attorneys block keeps its label. A line with two caption labels is
    two elements (:func:`_cut_caption_paragraph`).

    :param rows: The spans of one head-matter paragraph, changed in place.
    :returns: The ``id`` of every span it relabeled: a piece of the
        element beside it, which :func:`_join_touching` joins to it
        whatever the label.
    :rtype: set[int]
    """
    caption = {
        row["label"] for row in rows if row["label"] in HEAD_MATTER_LABELS
    }
    if len(caption) != 1:
        return set()
    (label,) = caption
    own = sum(r["end"] - r["start"] for r in rows if r["label"] == label)
    other = sum(r["end"] - r["start"] for r in rows if r["label"] != label)
    if own <= other:
        return set()
    labels = [row["label"] for row in rows]
    relabeled = set()
    for at, row in enumerate(rows):
        if row["label"] == label:
            continue
        inside = 0 < at < len(rows) - 1 and (
            labels[at - 1] == label == labels[at + 1]
        )
        if row["label"] == JUDGES and label != HISTORY:
            continue
        if row["label"] == HEADING or inside:
            relabeled.add(id(row))
    for row in rows:
        if id(row) in relabeled:
            row["label"] = label
    return relabeled


#: The number of a defendant, as a caption prints it: "(1)".
_PARTY_NUMBER = re.compile(r"\(\d+\)")
#: The words of a caption's own separator, in lower case.
_VERSUS = re.compile(r"(?:v|vs|versus)\Z")
#: Words that are a separator in any case, and never a part of a name.
_VERSUS_WORD = re.compile(r"(?:vs|versus)\Z", re.IGNORECASE)


def _number_parties(
    text: str, rows: list[dict], party_next: bool = False
) -> list[dict]:
    """Give the number of a defendant to the party it numbers (#734).

    A caption can number its defendants ("v. (1) John ROE, (2) Jane
    DOE"), and the tagger gives the number a ``party`` span of its own,
    or leaves it at the end of the span before ("John ROE, (2)").
    CourtListener names the case by the first ``party`` after the
    separator, and a number is no name.

    A ``party`` span that is a number alone joins the ``party`` span
    after it. A ``party`` span that starts with a number and ends with
    another gives that last number to the ``party`` span after it: the
    first number shows the caption numbers its parties, so the last one
    is the next party's and never a part of this one's name ("John DOE
    (2)").

    A number alone that ends its paragraph, with the party it numbers
    at the start of the next one (``party_next``), loses its span: a
    span cannot run over two paragraphs, and the number with no tag is
    no party.

    :param text: The text of a head-matter paragraph.
    :param rows: Its spans in text order, copies the caller owns.
    :param party_next: Whether the next paragraph is of the head matter
        and starts with a ``party`` span.
    :returns: The spans in text order.
    :rtype: list[dict]
    """
    if (
        party_next
        and rows
        and rows[-1]["label"] == "party"
        and not text[rows[-1]["end"] :].strip(_EDGE)
        and _PARTY_NUMBER.fullmatch(
            text[rows[-1]["start"] : rows[-1]["end"]].strip(_EDGE)
        )
    ):
        rows = rows[:-1]
    out: list[dict] = []
    for at, row in enumerate(rows):
        following = rows[at + 1] if at + 1 < len(rows) else None
        if (
            row["label"] != "party"
            or following is None
            or following["label"] != "party"
            or text[row["end"] : following["start"]].strip(_EDGE)
        ):
            out.append(row)
            continue
        words = text[row["start"] : row["end"]].rstrip(_EDGE)
        offset = len(words) - len(words.lstrip(_EDGE))
        numbers = list(_PARTY_NUMBER.finditer(words))
        if not numbers or numbers[0].start() != offset:
            out.append(row)
            continue
        last = numbers[-1]
        if last.end() != len(words):
            out.append(row)
            continue
        following["start"] = row["start"] + last.start()
        if len(numbers) == 1:
            # The number alone: the span is the next party's start.
            continue
        row["end"] = row["start"] + len(words[: last.start()].rstrip())
        out.append(row)
    return out


def _name_separators(
    body: list[dict], by: dict[int, list[dict]], split: int
) -> set[int]:
    """Relabel a part of a party's name the tagger read as a separator.

    The tagger gives the ``separator`` label to a part of a name that
    reads like one: the "V" of "John J. ROE, V, Appellant" (the fifth),
    the initial of "JANE V., Plaintiff", a last name ("Kham
    VONGPHAKDY, Petitioner"). The party is then cut there, and
    CourtListener takes the role after it for the second party (#734).

    A ``separator`` span of the head matter is a ``party`` when:

    - its words are not a "v." in lower case, nor a "vs." or a
      "versus" in any case, which are never a part of a name;
    - the next ``separator`` span is a "v.", a "vs." or a "versus" in
      lower case, the caption's own;
    - at most one span stands between the two, a ``party``: the role
      of the name ("Appellant"). Two parties between them are the end
      of one case and the start of the next ("STATE V. ROE" and "Jane
      DOE v. COUNTY"), and both separators are real.

    A caption with no such separator after it is left as it is.

    :param body: The body paragraphs.
    :param by: The spans of each paragraph, changed in place.
    :param split: :func:`head_matter_end`.
    :returns: The ``id`` of every span it relabeled, which
        :func:`_join_touching` joins to the ``party`` beside it.
    :rtype: set[int]
    """
    relabeled: set[int] = set()
    # The separator that can be a part of a name, and the labels of the
    # spans after it.
    doubt: dict | None = None
    between: list[str] = []
    for index in sorted(by):
        if index >= split:
            break
        text = body[index].get("text") or ""
        for row in by[index]:
            if row["label"] != "separator":
                between.append(row["label"])
                continue
            words = text[row["start"] : row["end"]].strip(_EDGE)
            own = bool(_VERSUS.match(words))
            if own and doubt is not None and between in ([], ["party"]):
                doubt["label"] = "party"
                relabeled.add(id(doubt))
            doubt = None if own or _VERSUS_WORD.match(words) else row
            between = []
    return relabeled


def _join_touching(
    text: str, rows: list[dict], relabeled: set[int] = frozenset()
) -> list[dict]:
    """Join the spans of one label that only :data:`_EDGE` separates.

    The model cuts one element at a bracket or a full stop
    (``[`` and ``June 5, 2024]``, ``Bradley S`` and ``Davis``). Two
    ``party`` or ``separator`` spans (:data:`_NEVER_JOINED`) are two
    elements, unless one of the pair is a span
    :func:`_one_caption_label` relabeled: a flicker inside one party
    ("Michael R. BARBER" and a ``heading`` on "Appellant") is that
    party, never a second one.

    :param text: The paragraph's text.
    :param rows: Its spans in text order.
    :param relabeled: The ``id`` of each span step 2 relabeled.
    :returns: The spans in text order.
    :rtype: list[dict]
    """
    joined: list[dict] = []
    # Whether the last piece of joined[-1] is a relabeled span.
    last_relabeled = False
    for row in rows:
        flicker = id(row) in relabeled
        if (
            joined
            and joined[-1]["label"] == row["label"]
            and (
                row["label"] not in _NEVER_JOINED or flicker or last_relabeled
            )
            and not text[joined[-1]["end"] : row["start"]].strip(_EDGE)
        ):
            joined[-1]["end"] = max(joined[-1]["end"], row["end"])
        else:
            joined.append(row)
        last_relabeled = flicker
    return joined


def _leading_citation(paragraph: dict, rows: list[dict]) -> int:
    """Return where a printed citation in front of the spans ends, or 0.

    The engines can read a case's own citation and its caption as one
    block (#716: ``38 Cal.App.5th 421 MISSIONARY GUADALUPANAS ...``, one
    engine of three). The tagger leaves the citation out of the
    ``party``, having no label for it, and a ``p`` that holds a
    citation beside a tag is one CourtListener's importer does not
    read. The untagged text before the first span is that citation when
    it is one full citation (:func:`full_citation`) and holds no page
    break and no ``sup`` mark, the tests :func:`citation_paragraphs`
    puts a whole line to.

    :param paragraph: A head-matter paragraph.
    :param rows: Its spans in text order.
    :returns: The offset of the first span, or 0 for no such citation.
    :rtype: int
    """
    if not rows:
        return 0
    cut = rows[0]["start"]
    head = (paragraph.get("text") or "")[:cut]
    if not head.strip(_EDGE):
        return 0
    if any(e["offset"] < cut for e in paragraph.get("page_breaks") or []):
        return 0
    if any(
        mark.get("kind") == markup.SUP and mark["start"] < cut
        for mark in paragraph.get("marks") or []
    ):
        return 0
    return cut if full_citation(head) else 0


def _is_caption_block(
    paragraph: dict, rows: list[dict], lead: int = 0
) -> bool:
    """Return whether caption spans cover a paragraph between them.

    Two spans or more, every one of :data:`HEAD_MATTER_LABELS`, and
    only :data:`_EDGE` outside them: the engines read the caption lines
    as one block. A line where the spans leave words is a sentence, and
    a ``heading`` beside a ``disposition`` is no caption. With ``lead``,
    the text before it is a printed citation (:func:`_leading_citation`)
    and one span is enough: the cut is the citation and the caption.

    :param paragraph: A head-matter paragraph.
    :param rows: Its spans in text order.
    :param lead: :func:`_leading_citation` of the paragraph.
    :rtype: bool
    """
    if len(rows) < (1 if lead else 2) or paragraph.get("blockquote"):
        return False
    if paragraph.get("kind") in (markup.TABLE, markup.LIST_ITEM):
        return False
    if any(row["label"] not in HEAD_MATTER_LABELS for row in rows):
        return False
    text = paragraph.get("text") or ""
    at = lead
    for row in rows:
        if text[at : row["start"]].strip(_EDGE):
            return False
        at = row["end"]
    return not text[at:].strip(_EDGE)


def _cut_caption_paragraph(
    paragraph: dict, rows: list[dict], lead: int = 0
) -> list[tuple[dict, dict | None]]:
    """Cut a caption block into one paragraph per span.

    With ``lead``, the printed citation before it is a first piece with
    no span (:func:`_leading_citation`), which :func:`citation_paragraphs`
    then writes as a ``citation`` (#716).

    A piece runs from its span's start to the next span's start, so the
    punctuation after a span stays with it, less the space at its end.
    The marks are clipped to the piece. A page break and a join go to
    the piece that holds their offset, and a piece's ``pages`` start at
    the page in effect at its first character, so ``breaks_of`` in
    :func:`build` writes every star number once.

    :param paragraph: A paragraph :func:`_is_caption_block` accepts.
    :param rows: Its spans in text order.
    :param lead: :func:`_leading_citation` of the paragraph.
    :returns: ``(piece, span)`` pairs, the span in the piece's offsets,
        None for the citation's piece.
    :rtype: list[tuple[dict, dict | None]]
    """
    text = paragraph.get("text") or ""
    pages = paragraph.get("pages") or []
    breaks = sorted(
        paragraph.get("page_breaks") or [], key=lambda e: e["offset"]
    )
    owners: list[dict | None] = list(rows)
    bounds = [0, *(row["start"] for row in rows[1:]), len(text)]
    if lead:
        owners = [None, *rows]
        bounds = [0, lead, *bounds[1:]]
    out: list[tuple[dict, dict | None]] = []
    for row, start, end in zip(owners, bounds, bounds[1:], strict=False):
        piece = dict(paragraph)
        piece["text"] = text[start:end].rstrip()
        length = len(piece["text"])
        piece["marks"] = [
            dict(
                mark,
                start=max(mark["start"], start) - start,
                end=min(mark["end"] - start, length),
            )
            for mark in paragraph.get("marks") or []
            if mark["start"] < start + length and mark["end"] > start
        ]
        before = [e for e in breaks if e["offset"] <= start]
        inside = [e for e in breaks if start < e["offset"] < end]
        first = before[-1]["page_in_opinion"] if before else None
        if first is None and pages:
            first = pages[0]
        piece["pages"] = ([] if first is None else [first]) + [
            e["page_in_opinion"] for e in inside
        ]
        piece["page_breaks"] = [
            dict(e, offset=e["offset"] - start) for e in inside
        ]
        piece["joins"] = [
            dict(j, offset=j["offset"] - start)
            for j in paragraph.get("joins") or []
            if start <= j["offset"] < end
        ]
        out.append(
            (
                piece,
                None
                if row is None
                else dict(
                    row, start=row["start"] - start, end=row["end"] - start
                ),
            )
        )
    return out


def repair_spans(
    body: list[dict], spans: list[dict]
) -> tuple[list[dict], list[dict]]:
    """Return the body and the spans :func:`build` writes (#474).

    The tagger labels tokens and the engines read a caption as one
    block, so the spans as stored cut words, change label inside a
    line, cut one element in two, and share one paragraph among the
    caption elements. Four steps, in this order:

    1. A word a span edge cuts goes whole to the longest span that
       touches it (:func:`_snap_to_words`), in every paragraph.
    2. A head-matter line with one caption label gives it to its other
       spans (:func:`_one_caption_label`). A part of a name read as a
       ``separator`` is a ``party`` (:func:`_name_separators`), and the
       number of a defendant goes to its party
       (:func:`_number_parties`, #734).
    3. The spans of one label that only :data:`_EDGE` separates are
       one (:func:`_join_touching`), in every paragraph.
    4. A head-matter paragraph that caption spans cover is one
       paragraph per span (:func:`_cut_caption_paragraph`), so each is
       an element of ``casebody`` and the ``party`` run is one
       ``parties``. A printed citation in front of the spans is a
       paragraph of its own (:func:`_leading_citation`, #716).

    Step 1 comes first, or step 4 writes the two halves of a cut word
    as two elements. The head matter is read again before step 4,
    because a join can make a line a caption line. Pure: the stored
    spans never change, so a better rule is a new export and never a
    tagger run.

    :param body: The body paragraphs of the approved text.
    :param spans: The spans of the tagger.
    :returns: The body and the spans, the spans in the new body's
        paragraph offsets.
    :rtype: tuple[list[dict], list[dict]]
    :raises CasebodyError: When a span does not address the body.
    """
    by = {
        index: _snap_to_words(body[index], [dict(row) for row in rows])
        for index, rows in _spans_by_paragraph(body, spans).items()
    }
    by = {index: rows for index, rows in by.items() if rows}
    split = head_matter_end(body, by)
    names = _name_separators(body, by, split)
    for index, rows in by.items():
        text = body[index].get("text") or ""
        relabeled = set()
        if index < split:
            relabeled = _one_caption_label(rows) | names
            after = by.get(index + 1) if index + 1 < split else None
            party_next = bool(
                after
                and after[0]["label"] == "party"
                and not (body[index + 1].get("text") or "")[
                    : after[0]["start"]
                ].strip(_EDGE)
            )
            rows = _number_parties(text, rows, party_next)
        by[index] = _join_touching(text, rows, relabeled)
    split = head_matter_end(body, by)
    new_body: list[dict] = []
    new_spans: list[dict] = []
    for index, paragraph in enumerate(body):
        rows = by.get(index, [])
        lead = _leading_citation(paragraph, rows) if index < split else 0
        if index < split and _is_caption_block(paragraph, rows, lead):
            for piece, row in _cut_caption_paragraph(paragraph, rows, lead):
                if row is not None:
                    new_spans.append(dict(row, paragraph=len(new_body)))
                new_body.append(piece)
            continue
        new_spans.extend(dict(row, paragraph=len(new_body)) for row in rows)
        new_body.append(paragraph)
    return new_body, new_spans


def _plain_head_matter(body: list[dict], split: int) -> list[dict]:
    """Return the body with no ``strong`` mark before ``split`` (#474).

    The engines read a caption in bold, and a CAP head matter has no
    bold. An italic case name and a footnote mark keep their marks, and
    the opinion keeps its bold.

    :param body: The body paragraphs.
    :param split: :func:`head_matter_end`.
    :returns: A new list; the paragraphs it changes are copies.
    :rtype: list[dict]
    """
    return [
        dict(
            paragraph,
            marks=[
                mark
                for mark in paragraph.get("marks") or []
                if mark.get("kind") != markup.STRONG
            ],
        )
        if index < split
        else paragraph
        for index, paragraph in enumerate(body)
    ]


def main_citation(volume, cite_name: str, first_page) -> str:
    """Return the citation of an opinion in its own reporter (#435).

    :param volume: The volume number of the scan.
    :param cite_name: The reporter's abbreviation (``Reporter.cite_name``).
    :param first_page: The printed number of the opinion's first page.
    :rtype: str
    """
    return f"{volume} {cite_name} {first_page}"


def full_citation(text: str) -> str | None:
    """Return the one full case citation that is ``text`` whole, or None.

    The rule of "this line is a citation" (#435): eyecite, the parser
    CourtListener's importer reads every ``citation`` element with,
    finds exactly one full case citation, and it covers the text less
    :data:`_EDGE`. A sentence that holds a citation is not one.

    :param text: The text of one line.
    :returns: The citation as eyecite corrects it, or None.
    :rtype: str | None
    """
    # Imported here: eyecite takes half a second to import, and only the
    # final XML reads it.
    from eyecite import get_citations
    from eyecite.models import FullCaseCitation

    clean = re.sub(r"\s+", " ", text).strip(_EDGE)
    if not clean:
        return None
    found = get_citations(clean)
    if len(found) != 1 or not isinstance(found[0], FullCaseCitation):
        return None
    if not _covers(clean, *found[0].span()):
        return None
    return found[0].corrected_citation()


def citation_paragraphs(
    body: list[dict], by: dict[int, list[dict]], split: int
) -> list[int]:
    """Return the head-matter paragraphs that are a citation (#435).

    A parallel citation (``2025 WY 115`` above a P.3d case) is a line of
    the head matter the tagger has no label for. A paragraph before
    ``split`` with no span, no list, no table and no quote, whose text
    is one full citation (:func:`full_citation`), is that citation. A
    line eyecite does not read stays a paragraph of the head matter, and
    so does a line that starts a page or crosses one: moved to the top,
    it would take the page's star number above the text of the page
    before, the rule of ``breaks_of`` in :func:`build`. A line with a
    ``sup`` mark stays too: a footnote mark after the page number
    (``2025 WY 115`` and a ``1``) reads as page 1151.

    :param body: The body paragraphs.
    :param by: The spans of each paragraph (:func:`_spans_by_paragraph`).
    :param split: The first paragraph of the opinion (:func:`head_matter_end`).
    :returns: The indexes, in body order.
    :rtype: list[int]
    """
    found = []
    last_page = None
    for index, paragraph in enumerate(body[:split]):
        pages = paragraph.get("pages") or []
        new_page = last_page is not None and pages and pages[0] != last_page
        if pages:
            last_page = pages[-1]
        if (
            index in by
            or new_page
            or paragraph.get("page_breaks")
            or any(
                mark.get("kind") == markup.SUP
                for mark in paragraph.get("marks") or []
            )
            or paragraph.get("blockquote")
            or paragraph.get("kind") in (markup.TABLE, markup.LIST_ITEM)
        ):
            continue
        if full_citation(paragraph.get("text") or ""):
            found.append(index)
    return found


def _starts_paragraph(text: str, span: dict) -> bool:
    """Return whether a span starts at the first word of its paragraph."""
    return not text[: span["start"]].strip(_EDGE)


def opinion_starts(
    body: list[dict], by: dict[int, list[dict]], split: int
) -> list[int]:
    """Return the first paragraph of every writing after the head matter.

    A writing starts at an ``author`` span that starts its paragraph,
    the author line of a concurrence or a dissent ("Ciklin, J.,
    concurring in part and dissenting in part.", or "Andrews, J.
    (dissenting). Assisting ..."). The vote line names its judges in
    the middle of a sentence ("Ciklin, J., concurs in part and dissents
    in part with opinion."), where the tagger cuts it into ``judges``
    and ``author`` spans of a word or two (scan 3593, opinion 826.0);
    none of those starts its paragraph, so none starts a writing.

    The first entry is ``split`` whatever it holds. The first author
    line after it starts a writing only where its words name a
    concurrence or a dissent (:data:`SEPARATE_TYPES`): a per curiam
    majority has no author line, and its first author is a dissent's;
    an untagged line the head matter did not take ("OPINION") can come
    before the majority's own author line. Every later author line
    starts a writing.

    :param body: The body paragraphs.
    :param by: The spans of each paragraph (:func:`_spans_by_paragraph`).
    :param split: :func:`head_matter_end`.
    :returns: The indexes, ``split`` first, rising.
    :rtype: list[int]
    """
    starts = [split]
    authors = [
        index
        for index in sorted(by)
        if index >= split
        and any(
            span["label"] == AUTHOR
            and _starts_paragraph(body[index].get("text") or "", span)
            for span in by[index]
        )
    ]
    if authors and authors[0] > split:
        # The first author line ends the majority only when it names a
        # concurrence or a dissent; else it is the majority's own, after
        # an untagged line the head matter did not take ("OPINION").
        words = role_text(body, by, authors[0])
        if not any(
            _type_of(words, OPINION_TYPES) == value for value in SEPARATE_TYPES
        ):
            authors = authors[1:]
    starts.extend(index for index in authors if index > split)
    return starts


def _author_line(
    body: list[dict], by: dict[int, list[dict]], start: int, end: int
) -> int:
    """Return the author line of the first writing, or ``start``.

    The first writing can open with an untagged line the head matter did
    not take ("OPINION") before its author line, and its type ("a
    plurality opinion") is in that author line (:func:`opinion_starts`).

    :param body: The body paragraphs.
    :param by: The spans of each paragraph.
    :param start: The first paragraph of the writing.
    :param end: The first paragraph after it.
    :returns: The first paragraph in that range that an ``author`` span
        starts, or ``start`` when none does (a per curiam).
    :rtype: int
    """
    return next(
        (
            index
            for index in range(start, end)
            if any(
                span["label"] == AUTHOR
                and _starts_paragraph(body[index].get("text") or "", span)
                for span in by.get(index, [])
            )
        ),
        start,
    )


def _first_sentence(text: str) -> str:
    """Return the first sentence of a text, at most :data:`_ROLE_REACH`."""
    text = text[:_ROLE_REACH]
    stop = _SENTENCE_STOP.search(text)
    return text[: stop.end()] if stop else text


def role_text(body: list[dict], by: dict[int, list[dict]], index: int) -> str:
    """Return the words that name the type of the writing at ``index``.

    The author line, and the first sentence after it where that
    sentence starts with a role (:data:`_ROLE_LEAD`): in the same
    paragraph ("Andrews, J. (dissenting). Assisting ..."), or in the
    next one when the author line is a paragraph of its own (the CAP
    shape of Palsgraf, ``<author>`` then ``<p>(dissenting). ...``). A
    heading just above the author goes first: a stage of the case
    ("ON PETITION FOR REHEARING") is named there.

    :param body: The body paragraphs.
    :param by: The spans of each paragraph.
    :param index: The first paragraph of the writing.
    :returns: The text, folded: lower case, one space between words.
    :rtype: str
    """
    if index >= len(body):
        return ""
    text = body[index].get("text") or ""
    author = next(
        (
            span
            for span in by.get(index, [])
            if span["label"] == AUTHOR and _starts_paragraph(text, span)
        ),
        None,
    )
    end = author["end"] if author else 0
    parts = []
    if index > 0 and body[index - 1].get("kind") == markup.HEADING:
        parts.append(body[index - 1].get("text") or "")
    parts.append(text[:end])
    rest = text[end:]
    if not rest.strip(_EDGE) and index + 1 < len(body):
        rest = body[index + 1].get("text") or ""
    sentence = _first_sentence(rest.lstrip(_EDGE))
    if _ROLE_LEAD.match(sentence.lower()):
        parts.append(sentence)
    return " ".join(" ".join(parts).lower().split())


def _type_of(words: str, table) -> str | None:
    """Return the type of the first rule of ``table`` that ``words``
    match, or None. The rule of no value is ``concur`` or ``dissent``,
    whichever comes first."""
    for pattern, value in table:
        found = pattern.search(words)
        if found:
            if value:
                return value
            return (
                DISSENT if found.group().startswith("dissent") else CONCURRENCE
            )
    return None


def opinion_type(
    body: list[dict], by: dict[int, list[dict]], index: int, first: bool
) -> str:
    """Return the CAP ``type`` of the writing that starts at ``index``.

    The first writing is the majority, a plurality or a unanimous
    opinion where its author line says so (:data:`FIRST_OPINION_TYPES`).
    Every later one is read from its words by :data:`OPINION_TYPES`:
    the first rule that matches decides, and the rule of ``concur`` and
    ``dissent`` takes the word that comes first.

    :param body: The body paragraphs.
    :param by: The spans of each paragraph.
    :param index: The first paragraph of the writing.
    :param first: Whether it is the first writing of the cluster.
    :returns: A value of :data:`CL_TYPES`.
    :rtype: str
    :raises OpinionTypeError: When a later writing names no type the
        table reads.
    """
    words = role_text(body, by, index)
    if first:
        return _type_of(words, FIRST_OPINION_TYPES) or MAJORITY
    value = _type_of(words, OPINION_TYPES)
    if value:
        return value
    raise OpinionTypeError(
        f"paragraph {index} starts a writing whose type is not read: "
        f"{words[:200]!r}"
    )


def footnote_marks(paragraph: dict, labels: frozenset[str]) -> list[str]:
    """Return the footnote labels a paragraph cites, in order.

    The rule of :data:`FOOTNOTE_MARK` in :func:`_paragraph`: a ``sup``
    mark whose text is a footnote label.

    :param paragraph: A body paragraph.
    :param labels: The footnote labels.
    :rtype: list[str]
    """
    text = paragraph.get("text") or ""
    return [
        text[mark["start"] : mark["end"]].strip()
        for mark in sorted(
            paragraph.get("marks") or [], key=lambda m: m.get("start", 0)
        )
        if mark.get("kind") == markup.SUP
        and text[mark.get("start", 0) : mark.get("end", 0)].strip() in labels
    ]


def assign_footnotes(
    body: list[dict], notes: list[dict], starts: list[int]
) -> list[int]:
    """Return the writing each footnote belongs to (#442).

    A note goes to the first writing, at or after the writing of the
    note before it, that holds a mark of its label no note took yet.
    The walk never goes back, so a dissent that numbers its notes from
    1 again takes its own note 1 (``paragraphs.mark_restarts`` keeps
    that note apart in the approved text). The search stops at the
    last of those writings that holds the note's first page: a note
    whose mark is not a ``sup`` must not take the mark of the dissent's
    note of the same label. A note with no such mark goes to the first
    writing that holds its first page, and with no page to the writing
    of the note before it.

    :param body: The body paragraphs.
    :param notes: The footnotes of the approved text, in reading order.
    :param starts: :func:`opinion_starts`.
    :returns: An index into ``starts`` for every note.
    :rtype: list[int]
    """
    labels = frozenset(
        str(note["label"]) for note in notes if note.get("label") is not None
    )
    bounds = list(zip(starts, [*starts[1:], len(body)], strict=True))
    marks = []
    pages = []
    for start, end in bounds:
        cited: dict[str, int] = {}
        held: set = set()
        for paragraph in body[start:end]:
            for label in footnote_marks(paragraph, labels):
                cited[label] = cited.get(label, 0) + 1
            held.update(paragraph.get("pages") or [])
        marks.append(cited)
        pages.append(held)
    owners = []
    cursor = 0
    for note in notes:
        label = note.get("label")
        first = (note.get("pages") or [None])[0]
        holders = [
            at for at in range(cursor, len(bounds)) if first in pages[at]
        ]
        # A mark never takes a note past the writings of its first page:
        # a mark an engine did not read as ``sup`` would else send the
        # note, and every note after it, to the next writing that holds
        # a mark of the same label. The last of them is the bound, as a
        # dissent can start in the middle of a page.
        last = holders[-1] if holders else len(bounds) - 1
        owner = next(
            (
                at
                for at in range(cursor, last + 1)
                if label is not None and marks[at].get(str(label), 0) > 0
            ),
            None,
        )
        if owner is not None:
            marks[owner][str(label)] -= 1
        else:
            owner = holders[0] if holders else cursor
        owners.append(owner)
        cursor = owner
    return owners


def _comment(text: str) -> str:
    return "<!-- " + re.sub(r"-{2,}", "-", text) + " -->"


def build(
    approved: dict,
    tags: dict,
    citation: str = "",
    *,
    ids: dict | None = None,
) -> str:
    """Return the final XML of one opinion: one ``opinion`` per writing.

    The citations go first in ``casebody``, the place CourtListener's
    importer reads them, and the first is the case's own (#435): the
    main ``citation``, then every head-matter paragraph that is a
    citation (:func:`citation_paragraphs`), moved there from its place
    with its printed characters: eyecite judges the line and never
    rewrites it. A printed copy of the main one is kept too; CourtListener adds
    a citation its cluster already holds once.

    :param approved: The approved object (``paragraphs.approved_document``).
    :param tags: The spans object (``tagger.glue_run``).
    :param citation: The citation in the scan's reporter
        (:func:`main_citation`), or ``""`` for none.
    :param ids: The ``scan-id`` and ``opinion-id`` attributes of
        ``<casebody>`` (#408): the portal's primary keys, which the
        approved object does not hold. CourtListener keeps the XML and
        reads them from it, so the two ids name the redacted PDF later.
    :returns: The XML document, one block element per line.
    :rtype: str
    :raises CasebodyError: When a span does not address the body.
    :raises OpinionTypeError: When a writing names no type the table
        reads (:func:`opinion_type`).
    """
    body, spans = repair_spans(
        approved.get("body") or [], tags.get("spans") or []
    )
    by = _spans_by_paragraph(body, spans)
    split = head_matter_end(body, by)
    syllabus = syllabus_range(body, by, split)
    # The syllabus is head matter wherever the caption ends.
    split = max(split, syllabus.stop) if syllabus else split
    body = _plain_head_matter(body, split)
    notes = approved.get("footnotes") or []
    labels = frozenset(
        str(note["label"]) for note in notes if note.get("label") is not None
    )
    printed = {
        page.get("page_in_opinion"): page.get("printed")
        for page in approved.get("pages") or []
    }
    opinion = approved.get("opinion") or {}

    def breaks_of(paragraph: dict, last_page) -> dict[int, str]:
        breaks = {}
        pages = paragraph.get("pages") or []
        if last_page is not None and pages and pages[0] != last_page:
            breaks[0] = printed.get(pages[0])
        for entry in paragraph.get("page_breaks") or []:
            breaks[entry["offset"]] = printed.get(entry["page_in_opinion"])
        return {offset: value for offset, value in breaks.items() if value}

    blocks: list[tuple[str, str]] = []
    last_page = None
    for index, paragraph in enumerate(body):
        if index in syllabus:
            name, inner = _syllabus_paragraph(
                paragraph, labels, breaks_of(paragraph, last_page)
            )
        else:
            name, inner = _paragraph(
                paragraph,
                by.get(index, []),
                labels,
                breaks_of(paragraph, last_page),
            )
        blocks.append((name, inner))
        pages = paragraph.get("pages") or []
        if pages:
            last_page = pages[-1]

    def lines(rows: list[tuple[str, str]], indent: str) -> list[str]:
        out: list[str] = []
        at = 0
        while at < len(rows):
            if rows[at][0] in PARTY_ELEMENTS:
                run = []
                while at < len(rows) and rows[at][0] in PARTY_ELEMENTS:
                    run.append(f"<{rows[at][0]}>{rows[at][1]}</{rows[at][0]}>")
                    at += 1
                out.append(f"{indent}<{PARTIES}>{' '.join(run)}</{PARTIES}>")
                continue
            name, inner = rows[at]
            out.append(f"{indent}<{name}>{inner}</{name}>")
            at += 1
        return out

    # A syllabus paragraph is the syllabus, whatever eyecite reads in it.
    cited = [
        index
        for index in citation_paragraphs(body, by, split)
        if index not in syllabus
    ]
    cites = [_escape(citation)] if citation else []
    # The printed characters alone: a citation is a string the importer
    # hands eyecite, and a bold or an italic adds nothing to it.
    cites.extend(
        _escape(re.sub(r"\s+", " ", body[index].get("text") or "").strip())
        for index in cited
    )
    starts = opinion_starts(body, by, split)
    ends = [*starts[1:], len(body)]
    types = [
        opinion_type(
            body,
            by,
            _author_line(body, by, start, end) if at == 0 else start,
            first=at == 0,
        )
        for at, (start, end) in enumerate(zip(starts, ends, strict=True))
    ]
    owners = assign_footnotes(body, notes, starts)
    out = ['<?xml version="1.0" encoding="utf-8"?>']
    out.append(
        _comment(
            f"scan {opinion.get('scan')}, opinion "
            f"{opinion.get('first_printed_page')}.{opinion.get('index_in_page')}; "
            f"approved text {tags.get('approved_text_key')}; "
            f"tagger run {tags.get('run')}, model {tags.get('model')}"
        )
    )
    out.append(
        "<casebody"
        + _attrs(
            {
                "firstpage": opinion.get("first_printed_page"),
                "lastpage": opinion.get("last_printed_page"),
                **(ids or {}),
                "schema": SCHEMA,
            }
        )
        + ">"
    )
    out.extend(f"  <{CITATION}>{cite}</{CITATION}>" for cite in cites)
    out.extend(
        lines(
            [
                block
                for at, block in enumerate(blocks[:split])
                if at not in cited
            ],
            "  ",
        )
    )
    for at, (start, end) in enumerate(zip(starts, ends, strict=True)):
        out.append(f"  <opinion{_attrs({'type': types[at]})}>")
        out.extend(lines(blocks[start:end], "    "))
        for note, owner in zip(notes, owners, strict=True):
            if owner != at:
                continue
            label = note.get("label")
            out.append(f"    <footnote{_attrs({'label': label})}>")
            for paragraph in note.get("paragraphs") or []:
                name, inner = _paragraph(paragraph, [], labels, {})
                out.append(f"      <{name}>{inner}</{name}>")
            out.append("    </footnote>")
        out.append("  </opinion>")
    out.append("</casebody>")
    xml = "\n".join(out) + "\n"
    try:
        ET.fromstring(xml)
    except ET.ParseError as exc:
        # A rule above missed a case: refuse it, never send it.
        raise CasebodyError(f"the XML is not well-formed: {exc}") from exc
    return xml


# ── The display (#432) ──────────────────────────────────────────────
#: The marks of the approved text, drawn as the text they format.
_PLAIN = frozenset(
    {"em", "strong", "sup", "s", "ul", "ol", "li", "blockquote"}
)


def _role(tag: str) -> str:
    return _html.escape(tag, quote=True)


def _note_id(label: str, writing: int) -> str:
    """Return the HTML id of the footnote with this label in a writing.

    Every character that is not a letter or a digit is spelled as its
    code point, so ``*`` and ``†`` give ids too, and two labels never
    give one id. The writing is in the id because a concurrence or a
    dissent can number its notes from 1 again (#442), the rule of
    centralia's ``render_opinion_ingest``.
    """
    safe = re.sub(r"[^A-Za-z0-9]", lambda m: f"_{ord(m.group()):x}", label)
    return f"cb-fn-{writing}-{safe}"


#: The words a person reads for each ``type`` of a writing (#442).
TYPE_NAMES = {
    MAJORITY: "Majority",
    PLURALITY: "Plurality",
    UNANIMOUS: "Unanimous",
    CONCURRENCE: "Concurrence",
    IN_PART: "Concurring in part and dissenting in part",
    DISSENT: "Dissent",
    REHEARING: "Rehearing",
    REMITTITUR: "Remittitur",
    ON_THE_MERITS: "On the merits",
    ON_MOTION_TO_STRIKE: "On motion to strike cost bill",
}


def _writing_author(opinion: ET.Element) -> str:
    """Return the author line that opens one writing, or ``""``.

    The author is the author line that opens the writing, a paragraph
    of its own or the start of the first one; a per curiam writing has
    none, and an ``author`` span of its vote line is no author line.

    :param opinion: An ``opinion`` element of :func:`build`.
    :returns: The text, one space between words.
    """
    first = next((child for child in opinion if child.tag != "footnote"), None)
    author = None
    if first is not None and first.tag == AUTHOR:
        author = first
    elif (
        first is not None
        and len(first)
        and first[0].tag == AUTHOR
        and not (first.text or "").strip()
    ):
        author = first[0]
    if author is None:
        return ""
    return " ".join("".join(author.itertext()).split())


def _writing_title(opinion: ET.Element) -> str:
    """Return the name of one writing: its type, then its author.

    :param opinion: An ``opinion`` element of :func:`build`.
    :returns: Escaped HTML.
    """
    kind = opinion.get("type") or ""
    name = TYPE_NAMES.get(kind, kind or "Opinion")
    who = _writing_author(opinion)
    return _escape(f"{name} — {who}" if who else name)


def display_html(xml: str) -> str:
    """Return the XML drawn as the opinion reads, with its tags tinted.

    The shape of centralia's review sheet: the head matter is one block
    of rows, each tinted by its role, and the role is named in the left
    margin where a run of it starts; the opinion is text in paragraphs
    under a rule; a tag inside a paragraph is a tint on its words; the
    footnotes close the opinion. ``data-role`` names the element, so
    the style sheet keys every colour off one attribute. Everything is
    escaped here, so the template marks the result safe.

    A footnote mark links to its footnote, and the footnote's label
    links back to the first mark of that label (:func:`_note_id`); a
    note that more marks cite links back to each. The XML carries no
    such link: CAP names a note by its label alone. A mark links only
    inside its own writing, whose notes can repeat the labels of
    another.

    Every writing of the cluster is a section of its own, headed by its
    type and its author, and a cluster of two or more writings opens
    with one link to each (#442).

    :param xml: From :func:`build`.
    :returns: The HTML fragment.
    :rtype: str
    """
    root = ET.fromstring(xml)
    #: The mark ids of each footnote label of the writing being drawn,
    #: in the order they read.
    marks: dict[str, list[str]] = {}
    # The head matter's notes belong to the first writing
    # (:func:`assign_footnotes`), so its marks link there.
    writing = 1

    def inline(node: ET.Element) -> str:
        """The content of a node, its children drawn inline."""
        return _escape(node.text or "") + "".join(
            draw_inline(child) + _escape(child.tail or "") for child in node
        )

    def draw_inline(node: ET.Element) -> str:
        tag = node.tag
        inner = inline(node)
        if tag in _PLAIN:
            return f"<{tag}>{inner}</{tag}>"
        if tag == FOOTNOTE_MARK:
            label = "".join(node.itertext()).strip()
            refs = marks.setdefault(label, [])
            ref = f"{_note_id(label, writing)}-ref-{len(refs) + 1}"
            refs.append(ref)
            return (
                f'<sup class="cb-fnmark" id="{ref}" title="footnotemark">'
                f'<a href="#{_note_id(label, writing)}">{inner}</a></sup>'
            )
        if tag == PAGE_NUMBER:
            return f'<span class="cb-pg" title="page-number">{inner}</span>'
        if tag in STRUCTURE:
            return inner
        return (
            f'<span class="cb-tag" data-role="{_role(tag)}" '
            f'title="{_role(tag)}">{inner}</span>'
        )

    def draw_figure(node: ET.Element) -> str:
        """A picture of the text (#463), its ``src`` a data URI alone."""
        numbers = "".join(
            draw_inline(child) for child in node if child.tag == PAGE_NUMBER
        )
        image = node.find(IMAGE)
        if image is None or not _DATA_URI.match(image.get("src") or ""):
            return f'<figure class="cb-figure">{numbers}</figure>'
        size = "".join(
            f' {name}="{_escape(image.get(name))}"'
            for name in ("width", "height")
            if (image.get(name) or "").isdigit()
        )
        return (
            f'<figure class="cb-figure">{numbers}<img src="'
            f'{_escape(image.get("src"))}" alt=""{size}></figure>'
        )

    def rows(children: list[ET.Element]) -> str:
        """Blocks in order; a run of one role is named once, in the margin."""
        out = []
        last = None
        for child in children:
            tag = child.tag
            if tag == "p":
                out.append(f"<p>{inline(child)}</p>")
                last = None
            elif tag == "heading":
                out.append(f'<h3 class="cb-heading">{inline(child)}</h3>')
                last = None
            elif tag == FIGURE:
                out.append(draw_figure(child))
                last = None
            elif tag in ("blockquote", "ul", "ol"):
                out.append(draw_inline(child))
                last = None
            elif tag == "table":
                cells = "".join(
                    "<tr>"
                    + "".join(f"<td>{inline(cell)}</td>" for cell in row)
                    + "</tr>"
                    for row in child
                )
                out.append(f'<table class="cb-tb">{cells}</table>')
                last = None
            else:
                start = " role-start" if tag != last else ""
                out.append(
                    f'<div class="cb-row{start}" data-role="{_role(tag)}">'
                    f"{inline(child)}</div>"
                )
                last = tag
        return "".join(out)

    opinions = root.findall("opinion")
    head = [child for child in root if child.tag != "opinion"]
    parts = ['<div class="cb-doc">']
    if len(opinions) > 1:
        links = "".join(
            f'<li><a href="#cb-op-{n}">{_writing_title(opinion)}</a></li>'
            for n, opinion in enumerate(opinions, start=1)
        )
        parts.append(
            '<nav class="cb-opinions" aria-label="Opinions of the cluster">'
            f"<h2>{len(opinions)} opinions</h2><ol>{links}</ol></nav>"
        )
    if head:
        parts.append(
            '<section class="cb-headmatter"><h2>headmatter</h2>'
            f"{rows(head)}</section>"
        )
    for n, opinion in enumerate(opinions, start=1):
        writing = n
        if n > 1:
            # The first writing keeps the marks of the head matter.
            marks = {}
        kind = opinion.get("type") or ""
        body = [child for child in opinion if child.tag != "footnote"]
        notes = [child for child in opinion if child.tag == "footnote"]
        parts.append(
            f'<section class="cb-opinion" id="cb-op-{n}" '
            f'data-type="{_role(kind)}"><h2>'
            f'<span class="cb-chip" title="opinion type">{_role(kind)}</span> '
            f"{_escape(_writing_author(opinion))}</h2>{rows(body)}"
        )
        if notes:
            parts.append('<div class="cb-fns">')
            seen: set[str] = set()
            for note in notes:
                label = note.get("label")
                refs = marks.get(label or "") if label is not None else None
                # A second note of the same label is no target: an id
                # names one element.
                anchor = ""
                if label is not None and label not in seen:
                    anchor = f' id="{_note_id(label, writing)}"'
                    seen.add(label)
                text = _escape(label or "")
                if refs and anchor:
                    text = (
                        f'<a href="#{refs[0]}" title="Back to the text">'
                        f"{text}</a>"
                    )
                    text += "".join(
                        f' <a class="cb-back" href="#{ref}" '
                        f'title="Back to mark {k}">&#8617;{k}</a>'
                        for k, ref in enumerate(refs[1:], start=2)
                    )
                parts.append(
                    f'<div class="cb-fn"{anchor}><span class="cb-lbl">'
                    f"{text}</span><div>{rows(list(note))}</div></div>"
                )
            parts.append("</div>")
        parts.append("</section>")
    parts.append("</div>")
    return "".join(parts)


#: One token of the XML text, read before the escape. Every part of a
#: tag is a character class its neighbours cannot match (a value is
#: ``"[^"]*"``, and :func:`build` escapes ``"`` in every value), so no
#: input makes the pattern backtrack.
_SOURCE_TOKEN = re.compile(
    r"(?P<comment><!--.*?--!?>)"
    r"|(?P<decl><\?[^?]*\?>)"
    r"|<(?P<close>/?)(?P<name>[\w-]+)"
    r'(?P<attrs>(?:\s+[\w-]+="[^"]*")*)(?P<end>\s*/?)>',
    re.S,
)
_SOURCE_ATTR = re.compile(r'(\s+)([\w-]+)="([^"]*)"')


def source_html(xml: str) -> str:
    """Return the XML text escaped, with its tags coloured.

    :param xml: From :func:`build`.
    :returns: The HTML fragment for a ``<pre>``.
    :rtype: str
    """

    def escape(text: str) -> str:
        return _html.escape(text, quote=True)

    def token(match: re.Match) -> str:
        for group in ("comment", "decl"):
            if match.group(group):
                return (
                    f'<span class="x-comment">{escape(match.group(group))}'
                    "</span>"
                )
        name = match.group("name")
        attrs = _SOURCE_ATTR.sub(
            lambda attr: (
                f'{attr.group(1)}<span class="x-attr">{escape(attr.group(2))}'
                f'</span>=<span class="x-value">&quot;{escape(attr.group(3))}'
                "&quot;</span>"
            ),
            match.group("attrs"),
        )
        role = "" if name in STRUCTURE else f' data-role="{escape(name)}"'
        return (
            f'<span class="x-tag"{role}>&lt;{match.group("close")}'
            f"{escape(name)}{attrs}{escape(match.group('end'))}&gt;</span>"
        )

    parts = []
    at = 0
    for match in _SOURCE_TOKEN.finditer(xml):
        parts.append(escape(xml[at : match.start()]))
        parts.append(token(match))
        at = match.end()
    parts.append(escape(xml[at:]))
    return "".join(parts)


def label_counts(tags: dict) -> list[tuple[str, str, int]]:
    """Return ``(label, element, count)`` of every label of the spans,
    in the order of :data:`ELEMENTS`, then the unknown labels."""
    counts: dict[str, int] = {}
    for span in tags.get("spans") or []:
        counts[span.get("label")] = counts.get(span.get("label"), 0) + 1
    order = [label for label in ELEMENTS if label in counts] + sorted(
        label for label in counts if label not in ELEMENTS
    )
    return [(label, element_of(label), counts[label]) for label in order]
