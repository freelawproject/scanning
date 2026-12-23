"""The OCR documents of one opinion (#350).

Every engine reads the whole volume, and its read is glued into one
document per corrected volume (``ApplyRun.ocr_key`` for dots.mocr,
``ApplyRun.extract_key`` for Mistral, ``ApplyRun.surya_key`` for
Surya). The third review (#334) and the
OCR ensemble (#317) work on one opinion at a time, and they must never
see the text under a redaction or the text of the neighbour opinion on
a shared page. This module cuts each engine's document to the pages of
one ``Opinion`` row, computes that exclusion once, and writes the
result under the row's ``glue_prefix``.

**Verdicts, not deletions.** Every unit (a dots.mocr cell, a Mistral
block) of the opinion's pages is in the file, with an ``exclusion``
and a ``share``. The ensemble experiment of #317 showed that a drop
before the alignment harms it: the engines' boxes differ, so a box a
redaction covers in one engine and not in the other leaves one-engine
regions behind. The ensemble aligns first and drops the aligned group
any of whose units carries an exclusion; :func:`kept_units` is the one
reader for a consumer that wants the clean text alone. The excluded
text stays under ``jobs/``, which nothing serves without a login.

**A printed page number is not opinion text either** (#396). It is
approved by review 1 and frozen by the apply in the printed-page map
(``apply.printed_pages``), which holds the value of every final page
and no position: every engine reads the number inside a larger unit,
with the running head. So the glue reads the approved value and finds
it in each engine's own text: a unit in the head or the foot zone --
by its band (``page_numbers.band_of``) or by the engine's own label
(``page_numbers.is_head_or_foot_label``), the two signals review 1
takes a candidate by -- one of whose lines ends in that value
(``page_numbers.carries_number``) carries the exclusion
``page_number``, and the running head goes with it. Both conditions
are required. The zone alone takes every head cell, number or not;
the value alone takes a body line that ends in the same digits, which
is opinion text. Nothing is read off a dots.mocr box, so a page
dots.mocr failed still loses the headers of the other engines. A page
whose approved number the engines did not write keeps every unit: a
header the model misread and a curator corrected, a curator's label
on an inserted page, or no number at all.

**A headnote bracket is the one deletion** (#373). Its box is a glyph
inside a paragraph, so a share over it answers wrong both ways: about
a hundredth of a paragraph, and the text keeps ``[1]``; a tenth of a
short line, and the ensemble drops the words beside it. So a
``HEADNOTE_BRACKET`` box never goes into :func:`verdict`, and a unit
that a bracket box touches (:func:`is_bracket_box`) loses the bracket
at the start of each of its lines (``brackets.strip_line_tokens``), in
every engine and whatever its label. The unit names the tokens it lost
in ``removed``. The redactions decide the text as they decide the PDF:
a bracket the model did not box stays in both until a curator boxes
it, one of the two ways :data:`TOKEN_RECT_TYPES` names.

**The engine's markup becomes marks** (#404). Each engine writes its
formatting in its own dialect, and each unit is parsed once here into
the one shape of :mod:`scanning.markup`: a plain ``text``, standoff
``marks`` over it (``em``, ``strong``, ``sup``) and a block ``kind``
(``paragraph``, ``heading``, ``list_item``, ``table``). The parse is
the engine's own ``EngineSpec.dialect`` over its ``markup_key``, with
the label the engine gave the unit (``kind_types``); the bracket strip
runs on the parsed text and its deletions move the marks. The volume
documents stay as the engines wrote them, so a better parse is a
re-glue (``reglue_opinion_ocr``) and never a corpus re-glue.

**A unit nobody could measure is not clean text.** A unit with no box,
or on a page whose size no detection and no render gives, carries the
third verdict :data:`UNJUDGED`, counts in ``unjudged`` on the page and
in the manifest, and stays out of :func:`kept_units`. It may be under
a redaction, and the rule of the module is that no reader sees the
text under one, so "not judged" never reads as "judged and clean".

**One unit shape for every engine**, so the reader keeps one adapter:
``id``, ``type``, ``text``, ``bbox`` (the engine's render pixels, as
glued), ``box_pt`` (the same box in PDF points, the space every
review-2 row and the viewer use), ``exclusion`` and ``share``. The
page ``md`` is not copied: it is the whole page, redacted text
included, and it cannot carry a verdict.

**The footnote zone is a fact of the page, frozen here (#399).** The
``FOOTNOTES`` detections of the run, in points, go on every engine's
page as ``zones.footnotes``, the twin of ``frame``. The ensemble puts
an aligned group in the footnotes when the zone covers it, and it
reads no ``Detection`` row for that: the zone is written here, beside
the verdicts the redaction rows give, and a box a curator moves after
the glue is answered by ``reglue_opinion_ocr`` like every other late
fact. The engines' own footnote labels (``EngineSpec.footnote_types``)
are exact and rare, so they decide nothing and the ensemble reads them
for one card alone.

**The blockquote zone is the second zone of a page (#411).** The
``BLOCKQUOTE`` detections go on every engine's page as
``zones.blockquotes``, from the same table of zones (:data:`ZONES`)
and the same query. A model box counts only at
``settings.BLOCKQUOTE_MIN_CONFIDENCE`` or more: the model also boxes
lists as blockquotes (#211), and a wrong tag is a wrong input of the
tagger. A box a person drew or approved has confidence 1.0 and always
counts.

**The path is the invariant key.** ``Opinion.glue_prefix`` is
``jobs/opinions/{first_printed_page}.{index_in_page}/r{glue_revision}/``,
so a script that walks the bucket finds an opinion by the printed page
it looks at, with no database. One ``{engine}.json`` per engine of
:data:`ENGINES`, and ``manifest.json`` last: only a complete manifest
reads as "glued", the rule of ``sharding.ensure_shards``.

**The ledger is on the row.** ``Opinion.ocr_glue_revision ==
glue_revision`` is the one rule for "the OCR glue exists"
(:func:`is_written`), a query and never an S3 HEAD. The pass
(:func:`glue_due`) runs on the collect tick. It walks the due scans
newest first and glues the first one whose inputs load, up to
:data:`OPINIONS_PER_TICK` rows of it, so the volume documents are
parsed once per tick and a held volume holds no other. A fact about
the scan (no corrected volume, a stale redaction set, an engine the
run still owes, a document that does not pull) holds that scan and
spends nothing, the rule of ``apply.gates_closed``. A fact about the
row (a lost boundary, a page the document lacks) spends an attempt,
and at
:data:`MAX_ATTEMPTS` the row is ``ERROR``: loud, then quiet, the rule
of ``ApplyRun.attempts``. The way back is the next approval, which
raises the revision (``opinions.create_rows``).

**An engine the run owes holds the scan.** A Mistral batch takes up to
a day, and a curator can approve review 2 while it runs. The ensemble
needs every vote, so the glue waits for a read it knows is coming
(:func:`engines_owed`). An engine nobody asked to read is not owed;
when its read arrives later, ``reglue_opinion_ocr`` raises the
revision, and the pass writes the row again. No pass watches the run
for a late key.
"""

from __future__ import annotations

import functools
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from blackletter.models import Label
from django.conf import settings
from django.db.models import F, Q, QuerySet
from django.utils import timezone

from scanning import (
    apply,
    boundaries,
    brackets,
    dots_mocr,
    markup,
    mistral_ocr,
    page_numbers,
    redactions,
    review_states,
    s3_sync,
    surya,
    yolo,
)
from scanning.models import (
    DEAD_JOB_STATUSES,
    OPINION_OCR_MAX_ATTEMPTS,
    OPINION_OCR_OWED,
    Detection,
    Opinion,
    OpinionReviewStatus,
    Redaction,
    Scan,
    Status,
)

logger = logging.getLogger(__name__)

#: Version of the documents this module writes. 2 puts the footnote
#: zone on every page (#399); 3 deletes the headnote bracket from the
#: unit text (#373); 4 parses the engine's markup into ``marks`` and
#: ``kind`` beside a plain ``text`` (#404); 5 puts the blockquote zone
#: beside the footnote zone (#411); 6 keeps a ``manual`` bracket box
#: out of the verdict of the unit whose bracket token it deleted
#: (#419); 7 takes the bullet of a list item off its text and marks
#: every item with an ``li`` mark (#428); 8 gives a picture unit the
#: ``figure`` kind (#463); 9 puts the syllabus zone beside the footnote
#: and blockquote zones (#518); 10 marks the kept unit under a bracket
#: box that deleted no token, as ``bracket_unread`` (#721).
SCHEMA_VERSION = 10

#: The redaction types whose box can delete the bracket token of the
#: unit it touches (#373). A curator fixes a bracket the model missed
#: in one of two ways, and both count:
#:
#: - a ``HEADNOTE_BRACKET`` detection, then a recompute, which writes a
#:   ``HEADNOTE_BRACKET`` redaction, the type of the model's own box.
#:   It also closes the ``MISSING_HEADNOTE_BRACKET`` card of #328,
#:   which reads the detections;
#: - a plain redaction, which the card does not see. Its type,
#:   ``manual``, is the type of every box a curator draws, over a name
#:   or over anything, so it counts only with the size and the place of
#:   a bracket (:func:`is_bracket_box`). :func:`verdict` still measures
#:   it, except for the box that is the bracket token a unit lost
#:   (:func:`token_boxes`, #419), so a short line under it is not
#:   dropped whole. Every other box stays: a name beside the bracket,
#:   a box over the bracket and a name, a box beside a model bracket.
#:
#: A ``HEADNOTE_BRACKET`` box never excludes a unit, whatever its size.
#: So a bracket box the model draws over a whole paragraph blacks out
#: the PDF, and the text keeps the words; the survey of #373 found
#: none. A guard on the share would bring back the lost paragraph: one
#: engine can read the bracket as a unit alone, and the ensemble drops
#: the whole group when one engine excludes a unit.
TOKEN_RECT_TYPES = frozenset({brackets.BRACKET_LABEL, Redaction.MANUAL_TYPE})

#: The size and the place a plain curator redaction must have to count
#: as a bracket box, in points. The model's 981 bracket boxes of scans
#: 2845, 1828 and 1841 are 13 to 48 wide, 10 to 14 high, and start 0.7
#: to 14.4 from the left edge of their cell, where the bracket opens
#: the line. A curator draws by hand, so each limit is larger than the
#: largest model box. The indent is a distance either way: a box that
#: starts left of the unit also counts.
MANUAL_BRACKET_MAX_WIDTH_PT = 60.0
MANUAL_BRACKET_MAX_HEIGHT_PT = 20.0
MANUAL_BRACKET_MAX_INDENT_PT = 20.0

#: The detection label of the footnote band of a page (#399).
FOOTNOTE_LABEL = Label.FOOTNOTES.name

#: The detection label of a blockquote (#411).
BLOCKQUOTE_LABEL = Label.BLOCKQUOTE.name

#: The detection label of the heading that opens a syllabus (#518).
SYLLABUS_LABEL = Label.SYLLABUS.name


@dataclass(frozen=True)
class Zone:
    """One kind of zone the glue freezes on every page.

    :param label: The detection label whose rows are the zone.
    :param count_key: The key of the manifest counts.
    :param floor_setting: The name of the setting that holds the least
        confidence of a row that counts, or empty for every row.
    :param own: Whether a box the neighbour's outside mask covers
        :data:`EXCLUDE_SHARE` of is left out. A zone of the whole page
        (a footnote band) is a fact of the page; a zone that opens the
        next case's syllabus on a shared page is the neighbour's.
    """

    label: str
    count_key: str
    floor_setting: str = ""
    own: bool = False

    def counts(self, row) -> bool:
        """Return whether one live row of the label is part of the zone."""
        if not self.floor_setting:
            return True
        return row.confidence >= getattr(settings, self.floor_setting)


#: The zones of a page, by the name they take under ``zones`` (#399,
#: #411, #518). The ensemble reads them by these names. A hand-drawn
#: row counts like a model row: a curator who drew the box said where
#: the zone is. The syllabus zone is the model's box over the heading
#: line that opens a syllabus, one line high: it marks the start and
#: never the extent, which the final XML reads off the tagger's spans.
ZONES: dict[str, Zone] = {
    "footnotes": Zone(FOOTNOTE_LABEL, "footnote_zones"),
    "blockquotes": Zone(
        BLOCKQUOTE_LABEL, "blockquote_zones", "BLOCKQUOTE_MIN_CONFIDENCE"
    ),
    "syllabus": Zone(SYLLABUS_LABEL, "syllabus_zones", own=True),
}

#: The verdict of a unit on the running head's line: the height of a
#: ``PAGE_HEADER``, ``STATE_ABBREVIATION`` or ``PAGE_NUMBER`` detection
#: of the page holds nothing of the opinion, so a unit at least
#: :data:`HEAD_LINE_SHARE` of whose height lies inside one is taken
#: whole, whatever box covers it and whoever read it. A unit that runs
#: on from the head into the body is mostly below it, and the other
#: rules judge it, so a block an engine merged is never dropped whole.
RUNNING_HEAD = "running_head"
HEAD_LINE_LABELS = frozenset(
    {
        Label.PAGE_HEADER.name,
        Label.STATE_ABBREVIATION.name,
        Label.PAGE_NUMBER.name,
    }
)
HEAD_LINE_SHARE = 0.5
#: A unit that holds a head line whole is the line's too, when it is no
#: taller than this many times the line: an engine draws the page
#: number's box with air above it. A block an engine merged from the
#: head into the body is far taller, and the other rules judge it.
HEAD_LINE_MAX_SCALE = 2.0
#: The share of a head line a unit must hold for that: the whole line,
#: with a little tolerance for the engine's edge. Half of it is not
#: holding it: a body unit that clips the bottom of the head line and
#: runs a line below is the opinion's, and the other rules judge it.
HEAD_LINE_HELD = 0.9

#: The verdict of a unit where the detections drew nothing: the
#: bleed-through of the page behind, which the engines read as words.
#: A page's columns, its footnote band, its head and its pictures are
#: all detections, so a unit that lies in none of them is on no part
#: of the page the print holds. Judged on a page with a text column
#: alone: a page the detections missed whole keeps every unit.
UNDETECTED = "undetected"

#: A unit the detections cover less of than this is :data:`UNDETECTED`.
#: More than :data:`EXCLUDE_SHARE`, because an engine draws one box
#: from the last line of print down through the ghost below it, and
#: that line is a tenth of the box: Mistral read the tail of a footnote
#: and the bleed-through under it as one block on 158 F.4th 502, and
#: the other two engines drew the tail its own box. A column box that
#: ends a line early still covers most of the last cell.
UNDETECTED_SHARE = 0.25

#: The file that says a revision is glued, written last.
MANIFEST = "manifest.json"

#: A unit a covering box takes this share of or more carries an
#: ``exclusion``. The ensemble experiment's ``DROP_FRACTION`` (#317): a
#: region a redaction zone covered by a tenth or more was dropped.
EXCLUDE_SHARE = 0.10

#: Below this share an excluded unit is **partial**: the box covers a
#: part of a cell, which is a box that is too small or too large, and
#: the ``PARTIAL_REDACTION`` card of #334 asks a human to look.
FULL_SHARE = 0.90

#: The verdict of a unit under a curated picture: a live ``IMAGE`` box
#: of the run covers :data:`FIGURE_SHARE` or more of it. The pictures
#: of an opinion's text are those boxes, the ones a person saw and kept
#: in review 2, and never the engines' own picture labels: a table a
#: curator boxed as a picture goes into the text as the picture, and
#: the words the engines read inside it stay out.
PICTURE = "picture"
FIGURE_SHARE = 0.5

#: How far inside each edge of a cell the share is measured, in
#: points. An engine's cell carries air around its letters and a
#: redaction box hugs the ink, so the box starts a few points inside
#: the cell on every headnote key line and every running head of a
#: volume, and the margin strip of a page grazes the last cell of a
#: footnote by two points. Measured over the whole cell, the first
#: reads as a partial cover on 880 blocks of one volume and the second
#: drops a footnote's last word; measured over the core, neither is
#: anything. A cell narrower than four times this on an axis keeps
#: half of itself on that axis.
EDGE_PT = 3.0

#: A gap between two boxes no wider than this hides no line of print,
#: so the share counts it as covered (:func:`bridge_seams`). Review 2
#: draws one black box per headnote, and where one headnote ends and
#: the next begins the two boxes leave a hairline of white paper, two
#: points wide, that runs through the engine's cell for the heading
#: below it; measured as uncovered, that hairline put every heading of
#: a volume a point under :data:`FULL_SHARE` and raised a partial-cover
#: card for a block the boxes cover whole.
SEAM_PT = EDGE_PT

#: How many rows one tick writes, all of one scan. One row is a cut of
#: about four pages, a geometry over about 800 units and 30 boxes and
#: two PUTs, about a third of a second; ten hold the serial scheduler
#: for about three seconds.
OPINIONS_PER_TICK = 10

#: Failed ticks on one row at one revision before the row is ERROR.
MAX_ATTEMPTS = OPINION_OCR_MAX_ATTEMPTS

#: The verdict of a unit nobody could measure: no box, or a page with
#: no size. Not clean text, and not a redaction either.
UNJUDGED = "unjudged"

#: The verdict of the unit that holds the printed page number (#396):
#: in the head or the foot band, and one of its lines ends in the
#: approved number of its page. Taken whole, running head included.
PAGE_NUMBER = "page_number"

#: The start of every ``Opinion.error_message`` this module writes, so
#: a success clears its own message and nobody else's: the field is
#: shared with every work that prepares the review.
MESSAGE_PREFIX = "OCR glue: "

#: Points per inch, for the page size a 200-dpi render implies.
POINTS_PER_INCH = 72.0


class OpinionGlueError(Exception):
    """A fact about one row: the glue of this opinion cannot be written.

    Spends an attempt on the row. The message goes to
    ``Opinion.error_message``.
    """


class ScanHeld(Exception):
    """A fact about the scan: no row of it can be glued this tick.

    Spends nothing. The message is logged once per tick.
    """


# ---------------------------------------------------------------------------
# The engines
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EngineSpec:
    """How one engine's corrected-volume document is read.

    :param name: The ``JobEngine`` value, and the file name. What a
        person calls the engine is that choice's own label
        (``JobEngine(name).label``) and is not copied here (#381).
    :param key_field: The ``ApplyRun`` field that names the document.
    :param units_key: The page field that holds the units.
    :param text_key: The unit field that holds the text.
    :param type_key: The unit field that holds the engine's label.
    :param frame: Returns the render size ``(width, height)`` a page's
        boxes are measured in, or None.
    :param module: The stage's module (``dots_mocr``, ``mistral_ocr``,
        ``surya``), for the two functions all three share:
        ``glued_volume_key(scan)`` and ``run_summary(scan)``. The
        volume document is what the text overlay reads (#381), and the
        corrected volume's is what this module reads.
    :param owed_rows: Returns the rows that say a read of this engine
        is on its way for a scan and run: a live volume run, or the
        rows of the run's own edited pages.
    :param band_labels: The engine's own names for a running head and
        a footer, each mapped to ``"header"`` or ``"footer"``. The
        page-number reader (``page_numbers``, #351) walks every
        engine's document with them, so a label the engine spells
        differently is one entry here and no code.
    :param zone_prefix: What the reader stamps in front of the band on
        the ``zone`` of an ``ocr_results`` entry it read off this
        engine (``dots-header``), so a person sees which engine read
        the number and ``services.has_legacy_ocr`` tells a model read
        from a legacy one.
    :param footnote_types: The values of ``type_key`` this engine
        writes on a footnote (#399), in the engine's own spelling.
        Measured on the corpus, they are exact and rare: a footnote
        label is almost never wrong and misses most footnotes. So they
        never decide a section; the ensemble reads them for the
        ``FOOTNOTE_UNSURE`` card alone.
    :param dialect: The parser of this engine's markup (#404):
        ``markup.parse_markdown`` for the two that write markdown in
        the unit text, ``markup.parse_html`` for Surya.
    :param markup_key: The unit field the dialect reads. Surya's is
        ``html`` and not its ``text_key``: the worker's flattened
        ``text`` has already lost the superscript boundaries
        (``x<sup>1</sup>`` is ``x1`` there).
    :param kind_types: The values of ``type_key`` that name a block
        kind (a ``Section-header`` is a heading whether or not the
        engine wrote ``##``), each mapped to a ``markup.BLOCK_KINDS``
        value. Mistral's ``title`` names the caption's party names
        too; the ensemble's majority answers that, not this table. No
        picture label is here (#463): the pictures of the text are
        review 2's boxes, and a unit an engine labels a picture is
        parsed as the paragraph it reads, bullets and all.
    """

    name: str
    key_field: str
    units_key: str
    text_key: str
    type_key: str
    frame: Callable[[dict, dict], tuple[float, float] | None]
    module: object
    owed_rows: Callable[[Scan, object], list]
    band_labels: dict[str, str]
    zone_prefix: str
    footnote_types: frozenset[str] = frozenset()
    dialect: Callable[..., markup.Parsed] = markup.parse_markdown
    markup_key: str = "text"
    kind_types: dict[str, str] = field(default_factory=dict)

    def document_key(self, run) -> str:
        """The S3 key of this engine's document for ``run``."""
        return getattr(run, self.key_field) or ""

    def parse(self, unit: dict) -> markup.Parsed:
        """Parse one unit's markup into the one shape (#404).

        The source loses its XML-invalid controls first (#538), so the
        marks are offsets into the cleaned text, for every engine.

        :param unit: The unit as the engine's volume document holds it.
        :returns: The plain text, its marks and its kind.
        :rtype: markup.Parsed
        """
        source = unit.get(self.markup_key)
        if not isinstance(source, str):
            source = unit.get(self.text_key)
        label = unit.get(self.type_key) or ""
        return self.dialect(
            markup.strip_controls(source) if isinstance(source, str) else "",
            kind=self.kind_types.get(label),
        )

    @property
    def fields(self) -> dict[str, str]:
        """The field names a reader of this engine's pages needs.

        The three names that differ between the engines, in one dict.
        The text overlay's endpoint answers it beside the presigned URL
        (#381), so the browser reads a document it knows nothing about
        and a fourth engine is one more entry of :data:`ENGINES`.

        :returns: ``{"units", "text", "type"}``.
        :rtype: dict[str, str]
        """
        return {
            "units": self.units_key,
            "text": self.text_key,
            "type": self.type_key,
        }


def _page_frame(page: dict, document: dict) -> tuple[float, float] | None:
    """The render size of one page, off the page itself.

    The rule of the two engines whose worker renders each page and
    reports that render's size: dots.mocr and Surya both write
    ``origin_width`` and ``origin_height``, and every box of the page
    is in that pixel space.
    """
    width, height = page.get("origin_width"), page.get("origin_height")
    if _positive(width) and _positive(height):
        return float(width), float(height)
    return None


def _mistral_frame(page: dict, document: dict) -> tuple[float, float] | None:
    """The render size of a Mistral page: the document's ``render``."""
    render = document.get("render") or {}
    width = render.get("width", mistral_ocr.RENDER_W)
    height = render.get("height", mistral_ocr.RENDER_H)
    if _positive(width) and _positive(height):
        return float(width), float(height)
    return None


def _extract_owed_rows(stage, scan: Scan, run) -> list:
    """The rows that say one ``EXTRACT`` read is on its way, last step
    first.

    The rule of both engines a person starts (#245, #368), which read
    in two steps: the volume rows, then the rows of the pages a curator
    changed, which the tick creates once the volume is glued. **The
    later step decides**, because the earlier one is already done when
    it exists: a consumed volume run with a dead apply row is a read
    nothing will finish, and asking the volume first would call it owed
    for good. A scan with no apply row yet falls back to the volume
    rows, which is the window before the tick creates them.

    :param stage: The engine's module (``mistral_ocr`` or ``surya``).
    :param scan: The scan.
    :param run: The final apply run.
    :returns: The rows of the last step that exists.
    :rtype: list
    """
    return stage.apply_jobs(scan, run) or stage.live_extract_jobs(scan)


#: The engines, in the order the ensemble votes (#365). Surya is last
#: (#368): nobody has measured it against the other two on this
#: corpus, so it takes the rank that moves neither of them. A
#: measurement is what moves it.
#:
#: A third engine is one entry here and no other code. Every reader
#: walks this table: the glue, the files index, the file route,
#: ``engines_owed``, and the text overlay of the viewer (#381).
#:
#: What a person calls an engine is not here: ``JobEngine`` carries
#: that already, as the label of its own choice.
ENGINES: dict[str, EngineSpec] = {
    "dots_mocr": EngineSpec(
        name="dots_mocr",
        key_field="ocr_key",
        units_key="cells",
        text_key="text",
        type_key="category",
        frame=_page_frame,
        module=dots_mocr,
        owed_rows=lambda scan, run: dots_mocr.live_analyze_jobs(scan),
        band_labels={"Page-header": "header", "Page-footer": "footer"},
        zone_prefix="dots-",
        footnote_types=frozenset({"Footnote"}),
        # ``Title`` is not here: dots writes it on two cells of a
        # 1,293-page volume, and both are the caption's party names.
        kind_types={
            "Section-header": markup.HEADING,
            "List-item": markup.LIST_ITEM,
            "Table": markup.TABLE,
        },
    ),
    "mistral_ocr": EngineSpec(
        name="mistral_ocr",
        key_field="extract_key",
        units_key="blocks",
        text_key=mistral_ocr.BLOCK_TEXT_KEY,
        type_key="type",
        frame=_mistral_frame,
        module=mistral_ocr,
        owed_rows=functools.partial(_extract_owed_rows, mistral_ocr),
        # ``footer`` is not a band label: it holds footnote text on the
        # pages measured (#399), so a block at the foot of a Mistral
        # page is judged by its band alone (#351).
        band_labels={"header": "header"},
        zone_prefix="mistral-",
        # Lowercase, as the harvest stores them. ``footer`` holds
        # footnote text on these pages; the running foot is ``header``.
        footnote_types=frozenset({"references", "footer", "aside_text"}),
        markup_key=mistral_ocr.BLOCK_TEXT_KEY,
        kind_types={
            "title": markup.HEADING,
            "list": markup.LIST_ITEM,
            "table": markup.TABLE,
        },
    ),
    "surya": EngineSpec(
        name="surya",
        key_field="surya_key",
        units_key="blocks",
        # The block's flattened text is what the overlay reads
        # (``fields``); the glue parses the ``html`` (``markup_key``).
        text_key="text",
        type_key="label",
        frame=_page_frame,
        module=surya,
        owed_rows=functools.partial(_extract_owed_rows, surya),
        band_labels={"PageHeader": "header", "PageFooter": "footer"},
        zone_prefix="surya-",
        # ``ListGroup`` is not here: it names a real list as often.
        footnote_types=frozenset({"Footnote", "Bibliography"}),
        # The markup is in ``html``: the worker's flattened ``text``
        # has already lost the superscript boundaries (#404).
        dialect=markup.parse_html,
        markup_key="html",
        kind_types={
            "SectionHeader": markup.HEADING,
            "ListGroup": markup.LIST_ITEM,
            "Table": markup.TABLE,
        },
    ),
}

#: The engine a reader gets when nobody named one (#381): the first
#: entry of :data:`ENGINES`. dots.mocr is the read the pipeline pays
#: for on every volume, so it is the one that is there.
DEFAULT_ENGINE = next(iter(ENGINES))


# ---------------------------------------------------------------------------
# The keys and the ledger
# ---------------------------------------------------------------------------


def engine_key(opinion: Opinion, engine: str) -> str:
    """Return the S3 key of one engine's document for ``opinion``.

    :param opinion: The row.
    :param engine: A name of :data:`ENGINES`, or ``"manifest"``.
    :returns: The key.
    :rtype: str
    """
    prefix = s3_sync.s3_processing_prefix(opinion.scan)
    name = MANIFEST if engine == "manifest" else f"{engine}.json"
    return f"{prefix}{opinion.glue_prefix}{name}"


def is_written(opinion: Opinion) -> bool:
    """Return whether the OCR glue of the live revision exists.

    **The one rule** for "the OCR glue exists", read off the row and
    never off the bucket.

    :param opinion: The row.
    :returns: Whether the stamp names the live revision.
    :rtype: bool
    """
    return (
        opinion.ocr_glue_revision is not None
        and opinion.ocr_glue_revision == opinion.glue_revision
    )


def due():
    """Return the rows that owe their OCR glue, as a queryset.

    A row whose stamp is not the live revision, that is not ``ERROR``,
    that has attempts left, and whose scan is in
    ``REDACTION_REVIEW_DONE``: a volume an admin sent back writes no
    glue while it is back.

    :returns: The queryset, unordered.
    """
    return Opinion.objects.filter(
        OPINION_OCR_OWED, scan__status=Status.REDACTION_REVIEW_DONE
    )


def engines_owed(scan: Scan, run) -> list[str]:
    """Return the engines ``run`` does not have yet but will get.

    An engine whose key on the run is blank while a read of it is on
    its way: a live volume run, or the rows of the run's edited pages,
    with at least one row that is not dead (``DEAD_JOB_STATUSES``). A
    dead run brings no read, and only a person restarts it, so it does
    not hold the glue. An engine nobody asked to read is not owed.

    :param scan: The scan.
    :param run: The final apply run.
    :returns: Engine names, in :data:`ENGINES` order.
    :rtype: list[str]
    """
    owed = []
    for spec in ENGINES.values():
        if spec.document_key(run):
            continue
        rows = spec.owed_rows(scan, run)
        if any(row.status not in DEAD_JOB_STATUSES for row in rows):
            owed.append(spec.name)
    return owed


# ---------------------------------------------------------------------------
# The inputs of one scan
# ---------------------------------------------------------------------------


@dataclass
class ScanInputs:
    """What every row of one scan is cut from, read once per tick.

    :param run: The final apply run.
    :param documents: ``{engine: document}`` for the engines the run
        has.
    :param redactions: ``{page_index: [rect]}`` in points, the boxes a
        reader paints.
    :param renders: ``{page_index: (img_width, img_height)}`` of the
        live detections, for the page size in points.
    :param printed: ``{page_index: value}``, the approved page number
        of every final page that has one, off the run's printed-page
        map (#396).
    :param zones: ``{zone name: {page_index: [Detection]}}``, the live
        rows of every :data:`ZONES` label in the run (#399, #411), in
        render pixels. They become the page's zones in points once the
        page size is known.
    """

    run: object
    documents: dict[str, dict] = field(default_factory=dict)
    redactions: dict[int, list[dict]] = field(default_factory=dict)
    renders: dict[int, tuple[int, int]] = field(default_factory=dict)
    #: ``{page_index: [row]}``, every live detection of the run, for
    #: the frame of the page (:data:`UNDETECTED`).
    detected: dict[int, list] = field(default_factory=dict)
    printed: dict[int, str] = field(default_factory=dict)
    zones: dict[str, dict[int, list]] = field(default_factory=dict)
    #: ``{page_index: [picture]}``, the curated pictures in render
    #: pixels (:func:`curated_pictures`), each with its own render size;
    #: :func:`pictures_pt` puts them in points once the page size is
    #: known, the rule of the zones.
    pictures: dict[int, list[dict]] = field(default_factory=dict)


def load_inputs(scan: Scan) -> ScanInputs:
    """Read what one scan's rows are cut from, or say why not.

    Every check here is a fact about the scan, so a refusal is
    :class:`ScanHeld` and spends nothing. The documents come through
    ``apply.local_copy``, so a second tick over the same scan reads
    the mirror and pulls nothing.

    :param scan: The scan.
    :returns: The inputs.
    :rtype: ScanInputs
    :raises ScanHeld: When the corrected volume is not built, the
        redactions are not measured against it, an engine is owed, or
        a document does not pull, the printed-page map included.
    """
    run = review_states.final_run(scan)
    if run is None:
        raise ScanHeld("the corrected volume is not built")
    if not yolo.redactions_current(yolo.live_detect_jobs(scan), run):
        raise ScanHeld(f"the redactions are not measured against {run.label}")
    owed = engines_owed(scan, run)
    if owed:
        raise ScanHeld(f"the run owes a read from {', '.join(owed)}")

    documents: dict[str, dict] = {}
    for spec in ENGINES.values():
        key = spec.document_key(run)
        if not key:
            continue
        try:
            path = apply.local_copy(scan, key)
            document = json.loads(path.read_text())
        except (apply.ApplyError, OSError, ValueError) as exc:
            raise ScanHeld(f"the {spec.name} document did not load: {exc}")
        if not isinstance(document, dict) or "pages" not in document:
            raise ScanHeld(f"the object at {key} is not a volume document")
        documents[spec.name] = document
    if not documents:
        raise ScanHeld("the run has no engine document")

    inputs = ScanInputs(run=run, documents=documents)
    inputs.printed = _printed_numbers(scan, run)
    for entry in redactions.visible_by_page(scan):
        inputs.redactions[entry["page_index"]] = entry["rects"]
    # The run's space alone: a human row ``detections.relocate_rows``
    # could not place keeps its old index and its old run.
    for page_index, width, height in (
        Detection.objects.live()
        .filter(scan=scan, apply_run=run, img_width__gt=0, img_height__gt=0)
        .values_list("page_index", "img_width", "img_height")
        .distinct()
    ):
        inputs.renders.setdefault(page_index, (width, height))
    # The zones of every page, the run's space alone again (#399,
    # #411), and the frame of every page, every live detection of the
    # run whatever its label: one query, and the zones are read out of
    # it by the labels of the table.
    by_label = {zone.label: name for name, zone in ZONES.items()}
    inputs.zones = {name: {} for name in ZONES}
    for row in (
        Detection.objects.live()
        .filter(scan=scan, apply_run=run)
        .only(
            "page_index",
            "label",
            "confidence",
            "x0",
            "y0",
            "x1",
            "y1",
            "img_width",
            "img_height",
            # The junk rule of :func:`curated_pictures` reads these
            # three: loaded here, or Django loads each with a query
            # per row.
            "model_name",
            "found_by",
            "label_id",
        )
        .order_by("page_index", "y0", "x0")
    ):
        inputs.detected.setdefault(row.page_index, []).append(row)
        name = by_label.get(row.label)
        if name is not None and ZONES[name].counts(row):
            inputs.zones[name].setdefault(row.page_index, []).append(row)
    inputs.pictures = curated_pictures(inputs)
    return inputs


#: The fields of a detection row the junk rule of :func:`kept_pictures`
#: reads, loaded with the row so the rule costs no query per row.
PICTURE_FIELDS = (
    "id",
    "page_index",
    "label",
    "label_id",
    "confidence",
    "x0",
    "y0",
    "x1",
    "y1",
    "img_width",
    "img_height",
    "model_name",
    "found_by",
)


def kept_pictures(rows_by_page: dict[int, list]) -> dict[int, list[dict]]:
    """Return the curated pictures of some pages, in render pixels.

    **The one rule of a picture of the text (#463).** The live ``IMAGE``
    detections of the run, the boxes review 2 kept (the model's, a
    curator's own, none a curator dismissed), less the junk the viewer
    and the compute drop too (``services.drop_junk_entries``): the glue
    sees the boxes the curator saw and decided on, and a twin the model
    drew over a caption, which no screen shows, is no picture. The glue
    (:func:`curated_pictures`), the re-glue's filter
    (:func:`picture_rows`) and the opinions list
    (``opinions.picture_counts``) all read it.

    :param rows_by_page: ``{page_index: [Detection]}``, every live row
        of each page, whatever its label: the junk rule judges an image
        box against the text boxes beside it. The rows of one run.
    :returns: ``{page_index: [{"id", "bbox", "img_width",
        "img_height"}]}``, the box as the junk rule left it.
    :rtype: dict[int, list[dict]]
    """
    from scanning.services import drop_junk_entries

    entries = []
    for page_index, rows in rows_by_page.items():
        for row in rows:
            manual = (
                getattr(row, "model_name", "") == Detection.ModelName.MANUAL
            )
            entries.append(
                {
                    "id": getattr(row, "pk", None),
                    "page_index": page_index,
                    "label": row.label,
                    "label_id": getattr(row, "label_id", None),
                    "confidence": row.confidence,
                    "bbox": [row.x0, row.y0, row.x1, row.y1],
                    "img_width": row.img_width,
                    "img_height": row.img_height,
                    "found_by": "" if manual else getattr(row, "found_by", ""),
                }
            )
    if not any(e["label"] == Label.IMAGE.name for e in entries):
        return {}
    drop_junk_entries(entries)
    pictures: dict[int, list[dict]] = {}
    for entry in entries:
        if entry["label"] != Label.IMAGE.name:
            continue
        pictures.setdefault(entry["page_index"], []).append(
            {
                "id": entry["id"],
                "bbox": entry["bbox"],
                "img_width": entry["img_width"],
                "img_height": entry["img_height"],
            }
        )
    return pictures


def curated_pictures(inputs: ScanInputs) -> dict[int, list[dict]]:
    """Return the pictures of every page of the inputs, in render pixels.

    :func:`kept_pictures` over every live detection of the run.

    :param inputs: The inputs, with ``detected`` read.
    :returns: ``{page_index: [picture]}``.
    :rtype: dict[int, list[dict]]
    """
    return kept_pictures(inputs.detected)


def pictures_pt(pictures: list[dict], size: tuple[float, float]) -> list[dict]:
    """Return one page's pictures in points, as :func:`covered_share`
    measures them.

    One box per picture, off the row's own render size against the page
    size, the rule of :func:`zones_pt` and of the frame, so the glue,
    the frame and the cut read one box: a zero render size falls back
    to the render density.

    :param pictures: The page's entries of :func:`kept_pictures`.
    :param size: The page size in points.
    :returns: ``[{"x0", "y0", "x1", "y1", "id"}]``.
    :rtype: list[dict]
    """
    rects = []
    for picture in pictures:
        bbox = picture["bbox"]
        width, height = picture["img_width"], picture["img_height"]
        x0, y0 = boundaries.to_points(bbox[0], bbox[1], width, height, *size)
        x1, y1 = boundaries.to_points(bbox[2], bbox[3], width, height, *size)
        box = as_box([x0, y0, x1, y1])
        if box is None:
            continue
        rects.append(
            {
                "x0": round(box[0], 2),
                "y0": round(box[1], 2),
                "x1": round(box[2], 2),
                "y1": round(box[3], 2),
                "id": picture["id"],
            }
        )
    return rects


def picture_pages(run_ids) -> dict[int, list[int]]:
    """Return the page of every curated picture of some runs.

    :func:`kept_pictures` over the pages that hold a live ``IMAGE`` box:
    two queries whatever the number of runs, the image boxes and then
    every live row of their pages, which the junk rule judges them
    against.

    :param run_ids: The ``ApplyRun`` ids.
    :returns: ``{run id: [page_index, ...]}``, one entry per picture;
        a run with none is absent.
    :rtype: dict[int, list[int]]
    """
    pairs = set(
        Detection.objects.live()
        .filter(apply_run_id__in=set(run_ids), label=Label.IMAGE.name)
        .order_by()
        .values_list("apply_run_id", "page_index")
    )
    if not pairs:
        return {}
    # One query for every run, never one per run (#599): a page of the
    # opinions list spans many volumes. Each run's own pages, an exact
    # lookup on ``idx_det_live_run_page``.
    of_their_pages = Q()
    for run_id, pages in _pages_by_run(pairs).items():
        of_their_pages |= Q(apply_run_id=run_id, page_index__in=pages)
    by_run: dict[int, dict[int, list]] = {}
    for row in (
        Detection.objects.live()
        .filter(of_their_pages)
        .only("apply_run_id", *PICTURE_FIELDS)
    ):
        by_run.setdefault(row.apply_run_id, {}).setdefault(
            row.page_index, []
        ).append(row)
    out: dict[int, list[int]] = {}
    for run_id, rows_by_page in by_run.items():
        for page_index, pictures in kept_pictures(rows_by_page).items():
            out.setdefault(run_id, []).extend([page_index] * len(pictures))
    return out


def _pages_by_run(pairs) -> dict[int, list[int]]:
    """Group ``(run id, page_index)`` pairs by run."""
    pages: dict[int, list[int]] = {}
    for run_id, page_index in sorted(pairs):
        pages.setdefault(run_id, []).append(page_index)
    return pages


def _printed_numbers(scan: Scan, run) -> dict[int, str]:
    """Read the approved page number of every final page (#396).

    The run's printed-page map, through ``apply.local_copy`` like the
    engine documents, so a second tick over the scan pulls nothing.
    The map is the one review 1 approved: the model's reading with the
    curator's own numbers over it (``apply.printed_pages``). A page
    with no number is absent, so a reader's ``get`` answers None.

    :param scan: The scan.
    :param run: The final apply run.
    :returns: ``{page_index: value}``.
    :rtype: dict[int, str]
    :raises ScanHeld: When the map does not load, a fact about the
        scan.
    """
    key = run.printed_pages_key
    try:
        document = json.loads(apply.local_copy(scan, key).read_text())
    except (apply.ApplyError, OSError, ValueError) as exc:
        raise ScanHeld(f"the printed-page map did not load: {exc}")
    if not isinstance(document, dict) or "pages" not in document:
        raise ScanHeld(f"the object at {key} is not a printed-page map")
    return apply.printed_numbers(document)


# ---------------------------------------------------------------------------
# The geometry
# ---------------------------------------------------------------------------


def page_size_pt(
    inputs: ScanInputs, page_index: int, dots_page: dict | None
) -> tuple[float, float] | None:
    """Return one page's size in points, or None.

    One rule, two sources. First the live ``Detection`` rows of the
    page, at ``yolo.DPI``: the rule ``boundaries.outside_rects`` uses,
    and every page with a redaction box has a detection. Else the
    dots.mocr render of the page, at ``dots_mocr.DPI``, or at 72 on a
    ``render_fallback`` page (``text_fit.PageCells``).

    :param inputs: The scan's inputs.
    :param page_index: The final page.
    :param dots_page: The dots.mocr page dict, when the run has one.
    :returns: ``(width, height)`` in points.
    :rtype: tuple[float, float] | None
    """
    render = inputs.renders.get(page_index)
    if render:
        width, height = render
        return boundaries.to_points(width, height, width, height)
    frame = _page_frame(dots_page or {}, {})
    if frame is None:
        return None
    dpi = 72.0 if (dots_page or {}).get("render_fallback") else dots_mocr.DPI
    scale = POINTS_PER_INCH / dpi
    return frame[0] * scale, frame[1] * scale


def zones_pt(rows: list, size: tuple[float, float]) -> list[list[float]]:
    """Return one zone of one page, in points (#399, #411).

    One box per row, off the row's own render size, the rule of
    ``opinion_pdf._image_rects``: the fields as they are, so a zero
    render size falls back to the render density.

    :param rows: The page's detections of one :data:`ZONES` label.
    :param size: The page size in points.
    :returns: ``[[x0, y0, x1, y1], ...]``, rounded like every box.
    :rtype: list[list[float]]
    """
    zones = []
    for row in rows:
        x0, y0 = boundaries.to_points(
            row.x0, row.y0, row.img_width, row.img_height, *size
        )
        x1, y1 = boundaries.to_points(
            row.x1, row.y1, row.img_width, row.img_height, *size
        )
        box = as_box([x0, y0, x1, y1])
        if box is not None:
            zones.append([round(v, 2) for v in box])
    return zones


#: The region boxes of a page: the columns, the footnote block and the
#: pictures, with the running head's line and the two marks between the
#: columns, the key icon and the case sequence. Every other label names
#: what a piece of text is (a caption, a headnote, a syllabus, an
#: editor's note, the judges, a heading, a blockquote) and sits inside
#: one of these. The text card of review 2 measures against the region
#: boxes alone (``undetected.uncovered``), so a column with no
#: ``TEXT_COLUMN`` box is asked for even when a model ``BLOCKQUOTE`` box
#: lies over it (659 S.W.3d 243, 2026-11-06: the viewer draws no model
#: box of that label, so the column looked bare and no card said so).
#: The glue's verdict keeps every box as cover: a line a caption box
#: alone holds goes into the text, and the card only asks for the box.
REGION_LABELS = HEAD_LINE_LABELS | frozenset(
    {
        Label.TEXT_COLUMN.name,
        Label.FOOTNOTES.name,
        Label.IMAGE.name,
        Label.KEY_ICON.name,
        Label.CASE_SEQUENCE.name,
    }
)


def page_frame(
    rows: list, size: tuple[float, float], labels: frozenset | None = None
) -> list[dict] | None:
    """Return the frame of one page, in points, or None.

    The union of every detection of the page, in the shape
    :func:`covered_share` measures: a unit that lies in none of them
    is :data:`UNDETECTED`. None on a page with no ``TEXT_COLUMN``
    detection, because the rule needs the detections to have read the
    page: a page they missed whole keeps every unit, and the vote
    says what it says. With ``labels``, the detections of those labels
    alone: the text card passes :data:`REGION_LABELS`; the glue passes
    nothing.

    :param rows: The page's live detections.
    :param size: The page size in points.
    :param labels: The labels to keep, or None for every label.
    :returns: The rects, or None.
    :rtype: list[dict] | None
    """
    if not any(row.label == Label.TEXT_COLUMN.name for row in rows):
        return None
    if labels is not None:
        rows = [row for row in rows if row.label in labels]
    return [
        {"x0": box[0], "y0": box[1], "x1": box[2], "y1": box[3]}
        for box in zones_pt(rows, size)
    ]


def as_box(value) -> list[float] | None:
    """Return a four-number box with area, or None.

    Public, because the ensemble (#365) reads the same boxes out of
    the documents this module writes. One copy of the box rules.
    """
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    if not all(_number(v) for v in value):
        return None
    x0, y0, x1, y1 = (float(v) for v in value)
    if x1 <= x0 or y1 <= y0:
        return None
    return [x0, y0, x1, y1]


def clamp_box(
    box: list[float] | None, width: float, height: float
) -> list[float] | None:
    """Hold a box inside its page, or return None when nothing is left.

    No cell is ever past the page. A reader writes the odd box past
    the edge (a footnote cell of 452 P.3d ten pages wide, x to 11,387
    on a 1,700-pixel render), and a box judged as drawn is covered by
    a sliver of itself, so the unit is dropped and the card flashes a
    box wider than the page. A box with nothing on the page is no
    box: its unit is unjudged, left out of the text and counted in
    the manifest. :func:`fit_overrun` is the rule the readers call,
    which cuts an overrun at the detection box that holds the cell
    first and comes here for the rest.

    :param box: ``[x0, y0, x1, y1]`` with area, or None.
    :param width: The page's width in the box's space.
    :param height: The page's height in the box's space.
    :returns: The box held inside ``[0, width]`` and ``[0, height]``,
        or None when the box is None or lies wholly outside the page.
    :rtype: list[float] | None
    """
    if box is None:
        return None
    x0 = min(max(box[0], 0.0), width)
    y0 = min(max(box[1], 0.0), height)
    x1 = min(max(box[2], 0.0), width)
    y1 = min(max(box[3], 0.0), height)
    if x1 <= x0 or y1 <= y0:
        return None
    return [x0, y0, x1, y1]


def fit_overrun(
    box: list[float] | None,
    width: float,
    height: float,
    rects: list[dict] | None,
) -> list[float] | None:
    """Cut the part of a box that runs past the page at the box that holds it.

    A reader's box that starts inside a detection box and runs off the
    page almost always ends where that box ends: the footnote cell of
    452 P.3d written ten pages wide starts inside the footnote box and
    is the rest of its line. So each side that runs past the page is
    cut at the far edge of the detection boxes that overlap the part of
    the cell on the page; a side no box reaches is held at the page
    edge (:func:`clamp_box`), and a box wholly off the page is pinned
    to the margin it ran over. One rule for the glue's verdict and the
    review-2 card, over the same frame.

    :param box: ``[x0, y0, x1, y1]`` with area, or None.
    :param width: The page's width in the box's space.
    :param height: The page's height in the box's space.
    :param rects: The page's frame, ``{"x0", "y0", "x1", "y1"}`` dicts
        in the box's space, or None.
    :returns: The fitted box, or None for None.
    :rtype: list[float] | None
    """
    if box is None:
        return None
    x0, y0, x1, y1 = box
    over = (x0 < 0, y0 < 0, x1 > width, y1 > height)
    if not any(over):
        return list(box)
    inside = clamp_box(box, width, height)
    if inside is None or not rects:
        return inside
    holders = [
        r
        for r in rects
        if min(inside[2], r["x1"]) > max(inside[0], r["x0"])
        and min(inside[3], r["y1"]) > max(inside[1], r["y0"])
    ]
    if not holders:
        return inside
    if over[0]:
        x0 = min(r["x0"] for r in holders)
    if over[1]:
        y0 = min(r["y0"] for r in holders)
    if over[2]:
        x1 = max(r["x1"] for r in holders)
    if over[3]:
        y1 = max(r["y1"] for r in holders)
    fitted = clamp_box([x0, y0, x1, y1], width, height)
    return fitted if fitted is not None else inside


def _number(value) -> bool:
    """Return whether ``value`` is a real number."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _positive(value) -> bool:
    """Return whether ``value`` is a number above zero."""
    return _number(value) and value > 0


def intersection(a: list[float], b: list[float]) -> float:
    """Return the area two boxes share.

    Public, for the ensemble's own geometry (#365).
    """
    width = min(a[2], b[2]) - max(a[0], b[0])
    height = min(a[3], b[3]) - max(a[1], b[1])
    if width <= 0 or height <= 0:
        return 0.0
    return width * height


def core_box(box: list[float]) -> list[float]:
    """Return the core of a cell: the box inset by :data:`EDGE_PT`.

    The inset on an axis is at most a quarter of the extent, so a
    small cell (a page number, a bracket) keeps half of itself.

    :param box: ``[x0, y0, x1, y1]`` in points.
    :returns: The inset box.
    :rtype: list[float]
    """
    dx = min(EDGE_PT, (box[2] - box[0]) / 4)
    dy = min(EDGE_PT, (box[3] - box[1]) / 4)
    return [box[0] + dx, box[1] + dy, box[2] - dx, box[3] - dy]


def union_area(boxes: list[list[float]]) -> float:
    """Return the area the union of ``boxes`` covers.

    Over the grid of every edge: a cell of the grid is in the union
    when its centre is in any box. The boxes over one unit are few.

    :param boxes: ``[x0, y0, x1, y1]`` boxes, in one space.
    :returns: The area.
    :rtype: float
    """
    xs = sorted({b[0] for b in boxes} | {b[2] for b in boxes})
    ys = sorted({b[1] for b in boxes} | {b[3] for b in boxes})
    area = 0.0
    for x0, x1 in zip(xs, xs[1:]):
        cx = (x0 + x1) / 2
        columns = [b for b in boxes if b[0] <= cx <= b[2]]
        if not columns:
            continue
        for y0, y1 in zip(ys, ys[1:]):
            cy = (y0 + y1) / 2
            if any(b[1] <= cy <= b[3] for b in columns):
                area += (x1 - x0) * (y1 - y0)
    return area


def covered_share(
    box: list[float], rects: list[dict]
) -> tuple[float, dict | None]:
    """Return the share of ``box`` that ``rects`` cover together.

    **The core of the cell, under the union of the boxes.** The share
    is measured inside :data:`EDGE_PT` of every edge (:func:`core_box`),
    because the air an engine draws around its letters is no text: a
    box that starts a few points inside the cell covers it, and a strip
    that grazes its edge does not. It is the union of the boxes and not
    the largest one, because a cell that straddles two headnote boxes
    is covered by both, and because two boxes that each take a tenth of
    a line are two redactions in it, not none. The experiment's
    ``covered`` (#317) took the largest box over the whole cell, and on
    a real volume that read every headnote key line as a partial cover.

    :param box: ``[x0, y0, x1, y1]`` in points.
    :param rects: Dicts with ``x0``, ``y0``, ``x1``, ``y1`` in points.
    :returns: ``(share, the rect that covers most)``, or ``(0.0,
        None)``.
    :rtype: tuple[float, dict | None]
    """
    core = core_box(box)
    area = (core[2] - core[0]) * (core[3] - core[1])
    if area <= 0:
        return 0.0, None

    def clip(other: list[float]) -> list[float] | None:
        piece = [
            max(core[0], other[0]),
            max(core[1], other[1]),
            min(core[2], other[2]),
            min(core[3], other[3]),
        ]
        if piece[2] <= piece[0] or piece[3] <= piece[1]:
            return None
        return piece

    best, hit = 0.0, None
    boxes: list[list[float]] = []
    for rect in rects:
        other = as_box([rect["x0"], rect["y0"], rect["x1"], rect["y1"]])
        if other is None:
            continue
        boxes.append(other)
        piece = clip(other)
        if piece is None:
            continue
        share = (piece[2] - piece[0]) * (piece[3] - piece[1]) / area
        if share > best:
            best, hit = share, rect
    if hit is None:
        return 0.0, None
    # The seams are bridged between the whole boxes and only then cut
    # to the core: a seam just past the core's edge leaves the box
    # beyond it outside the core, and a bridge between the cut pieces
    # would find no neighbour to reach (218 A.3d, a headnote line read
    # 85% covered across a 2.2 pt seam). Only the boxes within a seam
    # of the core can bridge into it, so the pairwise pass runs over
    # those few and not over every box of the page.
    near = [
        box
        for box in boxes
        if box[0] < core[2] + SEAM_PT
        and box[2] > core[0] - SEAM_PT
        and box[1] < core[3] + SEAM_PT
        and box[3] > core[1] - SEAM_PT
    ]
    pieces = [piece for piece in map(clip, bridge_seams(near)) if piece]
    return min(1.0, union_area(pieces) / area), hit


def bridge_seams(boxes: list[list[float]]) -> list[list[float]]:
    """Return ``boxes`` with the seams between neighbours filled in.

    Two boxes that overlap in one axis and stand apart in the other by
    :data:`SEAM_PT` or less get a third box over the gap between them,
    so the union reads them as one cover. A gap that narrow cannot hold
    a line of print, and for the question the share answers, "could a
    word be hiding where no box is?", it is no gap at all.

    :param boxes: ``[x0, y0, x1, y1]`` lists, in points.
    :returns: The boxes, plus one bridge per seam.
    :rtype: list[list[float]]
    """
    bridges: list[list[float]] = []
    for i, a in enumerate(boxes):
        for b in boxes[i + 1 :]:
            x0, x1 = max(a[0], b[0]), min(a[2], b[2])
            y0, y1 = max(a[1], b[1]), min(a[3], b[3])
            if x1 > x0 and y1 <= y0 and y0 - y1 <= SEAM_PT:
                # One above the other: fill the strip between them.
                bridges.append([x0, y1, x1, y0])
            elif y1 > y0 and x1 <= x0 and x0 - x1 <= SEAM_PT:
                # Side by side: fill the strip between them.
                bridges.append([x1, y0, x0, y1])
    return boxes + bridges


def is_bracket_box(rect: dict, box: list[float]) -> bool:
    """Return whether ``rect`` is a bracket box of the unit ``box`` (#373).

    A bracket box is a glyph, so the size of its share of the unit says
    nothing: any overlap is the unit it sits in. A ``HEADNOTE_BRACKET``
    rect needs the overlap alone. A ``manual`` rect also needs the size
    and the place of a bracket (``MANUAL_BRACKET_MAX_*``), because a
    curator draws that type over anything; see :data:`TOKEN_RECT_TYPES`.

    :param rect: A dict with ``rect_type``, ``x0``, ``y0``, ``x1`` and
        ``y1``, in points.
    :param box: The unit's ``[x0, y0, x1, y1]`` in points.
    :returns: Whether the rect deletes the unit's bracket tokens.
    :rtype: bool
    """
    kind = rect.get("rect_type")
    if kind not in TOKEN_RECT_TYPES:
        return False
    other = as_box([rect["x0"], rect["y0"], rect["x1"], rect["y1"]])
    if other is None or intersection(box, other) <= 0:
        return False
    if kind == brackets.BRACKET_LABEL:
        return True
    return (
        other[2] - other[0] <= MANUAL_BRACKET_MAX_WIDTH_PT
        and other[3] - other[1] <= MANUAL_BRACKET_MAX_HEIGHT_PT
        and abs(other[0] - box[0]) <= MANUAL_BRACKET_MAX_INDENT_PT
    )


#: How much wider than its share of the line a curator's box may be
#: and still be the bracket token the unit lost (#419). A curator draws
#: loosely; a box over the bracket and the next word is wider than this.
TOKEN_WIDTH_SLACK = 1.5


def token_boxes(
    rects: list[dict], box: list[float], text: str, removed: list[str]
) -> list[dict]:
    """Return the ``manual`` boxes that are the bracket tokens a unit lost.

    :func:`verdict` leaves these out, and measures every other box
    (#419). ``removed`` says that a token went, not which box took it,
    so a box counts only when the geometry names it the token:

    - it is the **leftmost** bracket box of its line, among every rect
      of :data:`TOKEN_RECT_TYPES`: the token starts the line, so a box
      right of another is a word beside the bracket, and a line whose
      leftmost box is a model ``HEADNOTE_BRACKET`` has no ``manual``
      token box at all;
    - it is **no wider** than the widest deleted token, measured as its
      share of the characters of the longest line of the unit, times
      :data:`TOKEN_WIDTH_SLACK`: a box over the bracket and a name is
      the redaction of a name.

    :param rects: The page's rects of :data:`TOKEN_RECT_TYPES`.
    :param box: The unit's ``[x0, y0, x1, y1]`` in points.
    :param text: The unit's text before the deletion.
    :param removed: The tokens the deletion took.
    :returns: The ``manual`` rects to leave out of the verdict, at most
        one per deleted token.
    :rtype: list[dict]
    """
    if not removed:
        return []
    candidates = sorted(
        (r for r in rects if is_bracket_box(r, box)),
        key=lambda r: (r["x0"], r["y0"]),
    )
    leftmost: list[dict] = []
    for rect in candidates:
        if any(
            min(rect["y1"], kept["y1"]) > max(rect["y0"], kept["y0"])
            for kept in leftmost
        ):
            continue
        leftmost.append(rect)
    longest = max((len(line) for line in text.split("\n")), default=0)
    if not longest:
        return []
    char_width = (box[2] - box[0]) / longest
    widest = max(len(token) + 1 for token in removed) * char_width
    limit = widest * TOKEN_WIDTH_SLACK
    tokens = [
        rect
        for rect in leftmost
        if rect.get("rect_type") == Redaction.MANUAL_TYPE
        and rect["x1"] - rect["x0"] <= limit
    ]
    return sorted(tokens, key=lambda r: r["y0"])[: len(removed)]


def touches(box: list[float], rects: list[dict]) -> bool:
    """Return whether one of ``rects`` is a bracket box of ``box``.

    :param box: The unit's ``[x0, y0, x1, y1]`` in points.
    :param rects: The page's rects of :data:`TOKEN_RECT_TYPES`.
    :returns: Whether the unit loses its bracket tokens.
    :rtype: bool
    """
    return any(is_bracket_box(rect, box) for rect in rects)


def mark_unread_brackets(units: list[dict], rects: list[dict]) -> int:
    """Mark the kept units under a bracket box that deleted no token (#721).

    A ``HEADNOTE_BRACKET`` box is never measured: all it does to the
    text is delete the bracket token of the unit it touches
    (:data:`TOKEN_RECT_TYPES`). When no unit it touches lost a token,
    the box did nothing to the text of the page, and the PDF is black
    there. Either the bracket is in the text still, in a form
    ``brackets.LINE_TOKEN`` does not read, or the box is over something
    that is no bracket.

    **The box is judged, not the unit.** A box that reaches into the
    unit above its own is answered by the token its own unit lost, so
    that neighbour is not marked. A box whose units the verdict all
    took marks nothing: none of them is in the text.

    A ``manual`` box is left out. It deletes a token too, but a curator
    draws that type over anything, and one that deletes none is
    measured as a redaction by :func:`verdict`.

    :param units: The units of one engine's page as the document holds
        them, each with ``box_pt``, ``exclusion`` and, when a token was
        deleted, ``removed``. A marked unit gains ``bracket_unread``,
        ``{"redaction_id"}`` of the first such box.
    :param rects: The page's rects of :data:`TOKEN_RECT_TYPES`.
    :returns: How many boxes deleted no token of a unit they touch
        while one of those units is kept.
    :rtype: int
    """
    count = 0
    for rect in rects:
        if rect.get("rect_type") != brackets.BRACKET_LABEL:
            continue
        touched = [
            unit
            for unit in units
            if unit.get("box_pt") and is_bracket_box(rect, unit["box_pt"])
        ]
        if any(unit.get("removed") for unit in touched):
            continue
        kept = [unit for unit in touched if unit.get("exclusion") is None]
        if not kept:
            continue
        count += 1
        for unit in kept:
            unit.setdefault("bracket_unread", {"redaction_id": rect.get("id")})
    return count


def verdict(
    box_pt: list[float] | None,
    rects: list[dict],
    masks: list[dict],
    text: str = "",
    printed: str | None = None,
    height_pt: float | None = None,
    label: str = "",
    frame: list[dict] | None = None,
    head_lines: list[tuple[float, float]] | None = None,
) -> tuple[dict | None, float]:
    """Return one unit's ``(exclusion, share)``.

    A redaction that covers :data:`EXCLUDE_SHARE` or more of the unit
    names itself; else a neighbour's mask that does; else the printed
    page number, when the unit sits in the head or the foot zone and
    one of its lines ends in the approved number of its page (#396).
    A cover below :data:`FULL_SHARE` on the page number's unit is the
    page number's verdict, whole, and never a partial cover: the
    running head's whiteout cuts the number out on purpose;
    else the frame, when the detections of the page cover less than
    :data:`UNDETECTED_SHARE` of the unit (:data:`UNDETECTED`); else
    nothing. The share is the larger of the two boxes' shares, so a
    partial verdict is read off the file as ``share < FULL_SHARE``; a
    page-number unit and an undetected one are taken whole and carry
    1.0.

    A unit with no box, or on a page with no size, cannot be judged.
    It carries the third verdict, :data:`UNJUDGED`, so a reader tells
    "judged and clean" from "not judged" and :func:`kept_units` leaves
    it out: the rule is that no reader sees the text under a
    redaction, and a unit nobody measured may be under one.

    :param box_pt: The unit's box in points, or None for a unit with
        no box or on a page with no size.
    :param rects: The redaction boxes of the page, in points.
    :param masks: The outside masks of the page, in points.
    :param text: The unit's text, as the engine wrote it.
    :param printed: The approved page number of the page, or None for
        a page with none.
    :param height_pt: The page's height in points, the space of
        ``box_pt``; None leaves the band unread.
    :param label: The unit's label, as the engine wrote it.
    :param frame: The page's detections (:func:`page_frame`), or None
        for a page the rule does not judge.
    :param head_lines: The heights of the running head's line
        (:func:`head_lines`), ``(top, bottom)`` in points.
    :returns: The verdict.
    :rtype: tuple[dict | None, float]
    """
    if box_pt is None:
        return {"reason": UNJUDGED}, 0.0
    if on_head_line(box_pt, head_lines):
        return {"reason": RUNNING_HEAD}, 1.0
    red_share, hit = covered_share(box_pt, rects)
    out_share, _ = covered_share(box_pt, masks)
    share = max(red_share, out_share)
    page_number = is_page_number(box_pt, text, printed, height_pt, label)
    if page_number and share < FULL_SHARE:
        # A cover that is only partial on the page number's unit: the
        # running head's whiteout stops at the number on purpose, and
        # an engine that read the abbreviation and the number as one
        # unit has half of it under the box. The unit is furniture
        # whole, never words a reader loses to a box drawn short.
        return {"reason": PAGE_NUMBER, "printed": printed}, 1.0
    if (
        hit is not None
        and red_share >= EXCLUDE_SHARE
        and red_share >= out_share
    ):
        exclusion = {
            "reason": "redaction",
            "rect_type": hit.get("rect_type") or "",
            "redaction_id": hit.get("id"),
            "fill": hit.get("fill") or "",
        }
    elif out_share >= EXCLUDE_SHARE:
        exclusion = {"reason": "outside"}
    elif page_number:
        exclusion = {"reason": PAGE_NUMBER, "printed": printed}
        share = 1.0
    elif undetected(box_pt, frame):
        exclusion = {"reason": UNDETECTED}
        share = 1.0
    else:
        exclusion = None
    return exclusion, round(share, 4)


def head_lines(
    rows: list, size: tuple[float, float]
) -> list[tuple[float, float]]:
    """Return the heights of the running head's line on one page.

    One ``(top, bottom)`` per ``PAGE_HEADER``, ``STATE_ABBREVIATION``
    and ``PAGE_NUMBER`` detection of the page (:data:`HEAD_LINE_LABELS`),
    in points, off each row's own render size (:func:`zones_pt`). The
    page number counts: it sits on the line of the head or the foot,
    and a unit of its height is furniture too. Only a box in the head or
    the foot band (``page_numbers.edge_in_band``): a box of these labels
    the model drew in the body would take every unit at its height.

    :param rows: The page's live detections.
    :param size: The page size in points.
    :returns: The spans, in no order.
    :rtype: list[tuple[float, float]]
    """
    heads = [row for row in rows if row.label in HEAD_LINE_LABELS]
    return [
        (box[1], box[3])
        for box in zones_pt(heads, size)
        if page_numbers.edge_in_band(box, size[1])
    ]


def on_head_line(
    box_pt: list[float], spans: list[tuple[float, float]] | None
) -> bool:
    """Return whether a unit lies on the running head's line.

    :data:`HEAD_LINE_SHARE` of the unit's height or more inside one of
    the spans of :func:`head_lines`; or the span held whole
    (:data:`HEAD_LINE_HELD` of it inside the unit), when the unit is no
    taller than :data:`HEAD_LINE_MAX_SCALE` times the span.

    :param box_pt: The unit's box in points.
    :param spans: The page's head-line spans, or None.
    :returns: Whether the unit is the running head's.
    :rtype: bool
    """
    height = box_pt[3] - box_pt[1]
    if not spans or height <= 0:
        return False
    for top, bottom in spans:
        overlap = min(box_pt[3], bottom) - max(box_pt[1], top)
        if overlap >= HEAD_LINE_SHARE * height:
            return True
        line = bottom - top
        if (
            line > 0
            and overlap >= HEAD_LINE_HELD * line
            and height <= HEAD_LINE_MAX_SCALE * line
        ):
            return True
    return False


def undetected(box_pt: list[float], frame: list[dict] | None) -> bool:
    """Say whether the detections of a page missed a unit.

    **The one rule**, read by :func:`verdict` for the drop and by
    ``undetected.uncovered`` for the review-2 card, so the card and
    the drop agree: the frame (:func:`page_frame`) covers less than
    :data:`UNDETECTED_SHARE` of the unit. A page with no frame is not
    judged.

    :param box_pt: The unit's box in points.
    :param frame: The page's frame, or None.
    :returns: Whether the unit is undetected.
    :rtype: bool
    """
    if frame is None:
        return False
    return covered_share(box_pt, frame)[0] < UNDETECTED_SHARE


def is_page_number(
    box_pt: list[float],
    text: str,
    printed: str | None,
    height_pt: float | None,
    label: str = "",
) -> bool:
    """Say whether a unit is the printed page number of its page (#396).

    Both conditions, and the one rule for them: the unit is in the head
    or the foot zone, by its band (``page_numbers.band_of``) or by the
    engine's label (``page_numbers.is_head_or_foot_label``), the two
    signals review 1 takes a candidate by; and a line of the text ends
    in the approved value (``page_numbers.carries_number``).

    :param box_pt: The unit's box in points.
    :param text: The unit's text.
    :param printed: The approved number of the page, or None.
    :param height_pt: The page's height in points, or None.
    :param label: The unit's label, as the engine wrote it.
    :returns: Whether the unit is the page number.
    :rtype: bool
    """
    if not printed:
        return False
    in_zone = page_numbers.is_head_or_foot_label(label) or (
        bool(height_pt) and page_numbers.band_of(box_pt, height_pt) is not None
    )
    if not in_zone:
        return False
    return page_numbers.carries_number(text, printed)


def kept_units(page: dict) -> list[dict]:
    """Return the units of a glued page that carry no exclusion.

    **The one reader** of the verdict for a consumer that wants the
    clean text alone. The ensemble does not call it: it aligns every
    unit first and drops the aligned group afterwards (#317).

    :param page: One page of a document this module wrote.
    :returns: The units, in the engine's order.
    :rtype: list[dict]
    """
    return [
        unit
        for unit in page.get("units") or []
        if unit.get("exclusion") is None
    ]


# ---------------------------------------------------------------------------
# The document
# ---------------------------------------------------------------------------


def build_document(
    opinion: Opinion,
    inputs: ScanInputs,
    spec: EngineSpec,
    masks: dict[int, list[dict]],
) -> dict:
    """Cut one engine's document to the opinion, with the verdicts.

    :param opinion: The row.
    :param inputs: The scan's inputs.
    :param spec: The engine.
    :param masks: ``{page_index: [mask]}`` in points, the neighbours'
        text on the first and the last page.
    :returns: The document.
    :rtype: dict
    :raises OpinionGlueError: When the volume document lacks a page of
        the opinion.
    """
    document = inputs.documents[spec.name]
    by_index = {
        page.get("page_index"): page
        for page in document.get("pages") or []
        if isinstance(page, dict)
    }
    dots_by_index = {
        page.get("page_index"): page
        for page in (inputs.documents.get("dots_mocr") or {}).get("pages")
        or []
        if isinstance(page, dict)
    }
    pages: list[dict] = []
    failed: list[int] = []
    counts = {
        "units": 0,
        "excluded": 0,
        "partial": 0,
        "unjudged": 0,
        "page_number": 0,
        "undetected": 0,
        **{zone.count_key: 0 for zone in ZONES.values()},
        "brackets_removed": 0,
        "marks": 0,
        "headings": 0,
        "list_items": 0,
        "tables": 0,
        "figures": 0,
        "under_picture": 0,
        "bracket_unread": 0,
    }
    for offset in range(opinion.page_count):
        page_index = opinion.start_page_index + offset
        page = by_index.get(page_index)
        if page is None:
            raise OpinionGlueError(
                f"the {spec.name} document of {inputs.run.label} has no "
                f"page {page_index + 1}"
            )
        size = page_size_pt(inputs, page_index, dots_by_index.get(page_index))
        frame = spec.frame(page, document)
        entry = {
            "page_in_opinion": offset,
            "page_index": page_index,
            "pdf_page": page_index + 1,
            "source": page.get("source"),
            "frame": None,
            # The zones of the page, in points (#399, #411, #518). The
            # same value on every engine's page, because they are a
            # fact of the page and not of the engine. Empty when no
            # detection drew one, or when no size puts it in points.
            "zones": {name: [] for name in ZONES},
            "units": [],
        }
        if size and frame:
            entry["frame"] = {
                "width_pt": round(size[0], 2),
                "height_pt": round(size[1], 2),
                "render_width": frame[0],
                "render_height": frame[1],
            }
        page_masks = masks.get(page_index, [])
        if size:
            for name, zone in ZONES.items():
                boxes = zones_pt(
                    inputs.zones.get(name, {}).get(page_index, []), size
                )
                if zone.own:
                    # The next case's syllabus box on a shared last
                    # page is the neighbour's (#518), the rule a unit
                    # under the mask follows.
                    boxes = [
                        box
                        for box in boxes
                        if covered_share(box, page_masks)[0] < EXCLUDE_SHARE
                    ]
                entry["zones"][name] = boxes
                counts[zone.count_key] += len(boxes)
        if "error" in page:
            entry["error"] = page["error"]
            failed.append(page_index)
            pages.append(entry)
            continue
        rects = inputs.redactions.get(page_index, [])
        # A bracket box deletes its token and is not measured (#373).
        token_rects = [
            r for r in rects if r.get("rect_type") in TOKEN_RECT_TYPES
        ]
        rects = [
            r for r in rects if r.get("rect_type") != brackets.BRACKET_LABEL
        ]
        printed = inputs.printed.get(page_index)
        frame_rects = (
            page_frame(inputs.detected.get(page_index, []), size)
            if size
            else None
        )
        picture_rects = (
            pictures_pt(inputs.pictures.get(page_index, []), size)
            if size
            else []
        )
        head_spans = (
            head_lines(inputs.detected.get(page_index, []), size)
            if size
            else []
        )
        for index, unit in enumerate(page.get(spec.units_key) or []):
            if not isinstance(unit, dict):
                continue
            box = as_box(unit.get("bbox"))
            box_pt = None
            if box and size and frame:
                sx, sy = size[0] / frame[0], size[1] / frame[1]
                box_pt = [
                    round(box[0] * sx, 2),
                    round(box[1] * sy, 2),
                    round(box[2] * sx, 2),
                    round(box[3] * sy, 2),
                ]
                # A box the reader ran past the page is cut at the
                # detection box that holds it (``fit_overrun``), the
                # rule the review-2 card reads too.
                box_pt = fit_overrun(box_pt, size[0], size[1], frame_rects)
            # The engine's markup becomes marks over a plain text
            # (#404), and the bracket strip runs on that text: Surya's
            # markup is in its ``html``, where the token sits behind a
            # ``<p>``. The deletions move the marks.
            parsed = spec.parse(unit)
            text, marks = parsed.text, parsed.marks
            removed: list[str] = []
            before = text
            if box_pt is not None and touches(box_pt, token_rects):
                text, removed, spans = brackets.strip_line_token_spans(text)
                marks = markup.shift(marks, spans)
                counts["brackets_removed"] += len(removed)
            counts["marks"] += len(marks)
            if parsed.kind == markup.HEADING:
                counts["headings"] += 1
            elif parsed.kind == markup.LIST_ITEM:
                counts["list_items"] += 1
            elif parsed.kind == markup.TABLE:
                counts["tables"] += 1
            label = unit.get(spec.type_key) or ""
            # The ``manual`` box that is the bracket token this unit
            # lost does not take the unit (#419); every other box does.
            tokens = token_boxes(token_rects, box_pt, before, removed)
            unit_rects = [r for r in rects if not any(r is t for t in tokens)]
            exclusion, share = verdict(
                box_pt,
                unit_rects,
                page_masks,
                text,
                printed,
                size[1] if size else None,
                label,
                frame_rects,
                head_spans,
            )
            picture_share, picture = (
                covered_share(box_pt, picture_rects)
                if exclusion is None and box_pt is not None and picture_rects
                else (0.0, None)
            )
            if picture is not None and picture_share >= FIGURE_SHARE:
                # Under a curated picture: the picture goes into the
                # text in its place, and the words the engine read
                # inside it stay out (:data:`PICTURE`). Only a unit the
                # verdict kept: a redaction or the neighbour's mask
                # over the unit names itself first and keeps its own
                # rules, partial card included, because a picture's
                # words may uncover a reading (``ensemble._things_under``)
                # and a redacted one must never ride out with them. The
                # share stays the measured one. The box is review 2's
                # decision, and nothing in review 3 frees the words.
                exclusion = {
                    "reason": PICTURE,
                    "detection_id": picture.get("id"),
                }
                share = picture_share
                counts["under_picture"] += 1
            counts["units"] += 1
            if exclusion is not None and exclusion["reason"] == UNJUDGED:
                counts["unjudged"] += 1
            elif exclusion is not None:
                counts["excluded"] += 1
                if exclusion["reason"] == PAGE_NUMBER:
                    counts["page_number"] += 1
                if exclusion["reason"] == UNDETECTED:
                    counts["undetected"] += 1
                if share < FULL_SHARE:
                    counts["partial"] += 1
            out = {
                "id": index,
                "type": label,
                "text": text,
                "marks": [mark.as_dict() for mark in marks],
                "kind": parsed.kind,
                "bbox": unit.get("bbox"),
                "box_pt": box_pt,
                "exclusion": exclusion,
                "share": share,
            }
            if parsed.kind == markup.TABLE:
                out["table"] = parsed.table or []
            if removed:
                out["removed"] = removed
            entry["units"].append(out)
        # Before the pictures, which are no text a bracket opens.
        counts["bracket_unread"] += mark_unread_brackets(
            entry["units"], token_rects
        )
        # The pictures of the page: one ``figure`` unit per curated box,
        # on every engine's page alike, so the ensemble's picture groups
        # are the boxes a person kept and nothing else.
        for picture in picture_rects:
            box_pt = [
                picture["x0"],
                picture["y0"],
                picture["x1"],
                picture["y1"],
            ]
            # Under a redaction or the neighbour's mask the picture goes
            # like a block the box took, and the ensemble drops it: the
            # rules of :func:`verdict`, over the box with no text.
            exclusion, share = verdict(
                box_pt,
                rects,
                page_masks,
                "",
                printed,
                size[1],
                "image",
                frame_rects,
            )
            entry["units"].append(
                {
                    "id": len(entry["units"]),
                    "type": "image",
                    "text": "",
                    "marks": [],
                    "kind": markup.FIGURE,
                    # In the engine's frame like every other unit's box.
                    "bbox": (
                        [
                            round(box_pt[0] * frame[0] / size[0]),
                            round(box_pt[1] * frame[1] / size[1]),
                            round(box_pt[2] * frame[0] / size[0]),
                            round(box_pt[3] * frame[1] / size[1]),
                        ]
                        if frame
                        else None
                    ),
                    "box_pt": box_pt,
                    "exclusion": exclusion,
                    "share": share,
                    "figure": {"detection_id": picture.get("id")},
                }
            )
            counts["figures"] += 1
        pages.append(entry)

    return {
        "schema_version": SCHEMA_VERSION,
        "engine": spec.name,
        "scan_pk": opinion.scan_id,
        "opinion": {
            "first_printed_page": opinion.first_printed_page,
            "index_in_page": opinion.index_in_page,
            "last_printed_page": opinion.last_printed_page,
            "page_count": opinion.page_count,
            "glue_revision": opinion.glue_revision,
        },
        "apply_run": inputs.run.label,
        "source_fingerprint": opinion.source_fingerprint or "",
        "source": {
            "key": spec.document_key(inputs.run),
            "run": document.get("run"),
        },
        "exclude_share": EXCLUDE_SHARE,
        "full_share": FULL_SHARE,
        "generated_at": timezone.now().isoformat(),
        "pages": pages,
        "failed_pages": failed,
        "counts": counts,
    }


def write(opinion: Opinion, inputs: ScanInputs) -> list[str]:
    """Write one opinion's documents and stamp the row.

    One file per engine the run has, then the manifest, then the stamp
    by compare-and-swap on the revision: a revision that moved during
    the write wins, and the glue is due again.

    :param opinion: The row.
    :param inputs: The scan's inputs.
    :returns: The engines written.
    :rtype: list[str]
    :raises OpinionGlueError: On a fact about the row.
    """
    run = inputs.run
    if opinion.apply_run_id != run.pk:
        raise OpinionGlueError(
            f"the opinion is in the space of another run than {run.label}; "
            "approve the redaction review again"
        )
    if (
        opinion.page_count
        != opinion.end_page_index - opinion.start_page_index + 1
    ):
        raise OpinionGlueError("the page count does not match the indexes")
    boundary = opinion.boundary
    if boundary is None:
        raise OpinionGlueError(
            "the boundary of this opinion is gone; approve the redaction "
            "review again"
        )
    masks: dict[int, list[dict]] = {}
    for rect in boundaries.outside_rects(opinion.scan, [boundary]).get(
        boundary.pk, []
    ):
        masks.setdefault(rect["page_index"], []).append(rect)

    written: dict[str, dict] = {}
    for spec in ENGINES.values():
        if spec.name not in inputs.documents:
            continue
        document = build_document(opinion, inputs, spec, masks)
        key = engine_key(opinion, spec.name)
        if not s3_sync.upload_json_object(key, document):
            raise OpinionGlueError(
                f"the document could not be uploaded to {key}"
            )
        written[spec.name] = {
            "key": key,
            "source_key": document["source"]["key"],
            "source_run": document["source"]["run"],
            "counts": document["counts"],
        }
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "scan_pk": opinion.scan_id,
        "opinion": {
            "first_printed_page": opinion.first_printed_page,
            "index_in_page": opinion.index_in_page,
        },
        "glue_revision": opinion.glue_revision,
        "apply_run": run.label,
        "engines": written,
        "generated_at": timezone.now().isoformat(),
    }
    manifest_key = engine_key(opinion, "manifest")
    if not s3_sync.upload_json_object(manifest_key, manifest):
        raise OpinionGlueError(
            f"the manifest could not be uploaded to {manifest_key}"
        )
    stamped = Opinion.objects.filter(
        pk=opinion.pk, glue_revision=opinion.glue_revision
    ).update(
        ocr_glue_revision=opinion.glue_revision,
        ocr_glue_attempts=0,
        # How many engines this revision holds (#365). The ensemble
        # gate is a query over it, so it is written with the stamp it
        # describes and never read back off the manifest.
        ocr_engine_count=len(written),
    )
    if stamped:
        # This module's own message alone: another work's failure on
        # the same row is not answered by this success.
        Opinion.objects.filter(
            pk=opinion.pk, error_message__startswith=MESSAGE_PREFIX
        ).update(error_message="")
    return list(written)


def record_failure(opinion: Opinion, message: str) -> None:
    """Spend one attempt on the row, and end it at the cap.

    :param opinion: The row.
    :param message: What failed, for ``error_message``.
    :return: None.
    """
    Opinion.objects.filter(pk=opinion.pk).update(
        ocr_glue_attempts=F("ocr_glue_attempts") + 1,
        error_message=f"{MESSAGE_PREFIX}{message}",
    )
    ended = (
        Opinion.objects.filter(
            pk=opinion.pk, ocr_glue_attempts__gte=MAX_ATTEMPTS
        )
        .exclude(status=OpinionReviewStatus.TEXT_REVIEW_DONE)
        .update(status=OpinionReviewStatus.ERROR)
    )
    if ended:
        logger.error(
            "%s of scan %s: the OCR glue failed %d times; the row is ERROR "
            "until the next approval. Last: %s",
            opinion,
            opinion.scan_id,
            MAX_ATTEMPTS,
            message,
        )
    else:
        logger.warning(
            "%s of scan %s: the OCR glue failed: %s",
            opinion,
            opinion.scan_id,
            message,
        )


# ---------------------------------------------------------------------------
# The pass
# ---------------------------------------------------------------------------


def glue_due(limit: int = OPINIONS_PER_TICK) -> int:
    """Write the OCR glue of up to ``limit`` rows of one scan.

    The tenth pass of the collect tick. The due scans are walked newest
    first (the rule of ``apply.queue_ready_scans``), and the first one
    whose inputs load is glued, its rows in reading order. A held scan
    is logged and passed over, so a volume that waits for its Mistral
    batch holds no other volume. One scan is glued per tick, so the
    engine documents are parsed once.

    :param limit: The rows to write.
    :returns: How many rows were written.
    :rtype: int
    """
    if not s3_sync.s3_active():
        return 0
    scan_ids = list(
        due().order_by("-scan_id").values_list("scan_id", flat=True).distinct()
    )
    for scan_id in scan_ids:
        # The caches stay on disk (#582): a held scan is read again on
        # every tick, and the glue reads none of them.
        scan = Scan.objects.defer(*Scan.large_fields()).get(pk=scan_id)
        try:
            inputs = load_inputs(scan)
        except ScanHeld as exc:
            logger.info(
                "scan %s: its opinions owe their OCR glue and wait: %s",
                scan.pk,
                exc,
            )
            continue
        return _glue_scan(scan, inputs, limit)
    return 0


def _glue_scan(scan: Scan, inputs: ScanInputs, limit: int) -> int:
    """Write up to ``limit`` due rows of one scan whose inputs loaded.

    :param scan: The scan.
    :param inputs: :func:`load_inputs`.
    :param limit: The rows to write.
    :returns: How many rows were written.
    :rtype: int
    """
    rows = list(
        due()
        .filter(scan=scan)
        .select_related("boundary", "scan")
        .defer(*Scan.large_fields("scan__"))
        .order_by("first_printed_page", "index_in_page")[:limit]
    )
    started = time.monotonic()
    written = 0
    for opinion in rows:
        try:
            engines = write(opinion, inputs)
        except OpinionGlueError as exc:
            record_failure(opinion, str(exc))
            continue
        except Exception:
            logger.exception(
                "%s of scan %s: the OCR glue raised", opinion, scan.pk
            )
            record_failure(opinion, "the OCR glue raised; see the log")
            continue
        written += 1
        logger.info(
            "%s of scan %s: OCR glue written at r%d (%s)",
            opinion,
            scan.pk,
            opinion.glue_revision,
            ", ".join(engines),
        )
    logger.info(
        "scan %s: %d of %d due opinion(s) glued in %.1fs",
        scan.pk,
        written,
        len(rows),
        time.monotonic() - started,
    )
    return written


#: What a re-glue did with one row (#462): the revision rose, the
#: revision rose and the PDF was carried, or another writer had the row
#: first (a revision raised, or a person approved it).
REGLUE_MOVED = "moved"
REGLUE_CARRIED = "carried"
REGLUE_LOST = "lost"


@dataclass
class ReglueSummary:
    """What one re-glue did.

    :param moved: Rows whose revision was raised.
    :param carried: Of those, rows whose redacted PDF was copied to the
        new revision and stamped there.
    :param outcomes: ``{opinion pk: REGLUE_*}`` for every row the call
        moved or lost.
    """

    moved: int = 0
    carried: int = 0
    outcomes: dict[int, str] = field(default_factory=dict)


def reglue_rows(scan: Scan | None = None) -> QuerySet:
    """Return the rows a re-glue moves, in the order it moves them.

    **The one rule** of which rows a re-glue takes (#462): every row
    that is not ``TEXT_REVIEW_DONE``, of one scan or of all of them.
    The dry run of ``reglue_opinion_ocr`` counts these rows, so it can
    never count a row the real run would leave.

    :param scan: The scan, or None for every scan.
    :returns: The rows.
    :rtype: QuerySet
    """
    rows = (
        Opinion.objects.exclude(status=OpinionReviewStatus.TEXT_REVIEW_DONE)
        .select_related("scan", "scan__reporter")
        .defer(*Scan.large_fields("scan__"))
    )
    if scan is not None:
        rows = rows.filter(scan=scan)
    return rows.order_by("scan_id", "first_printed_page", "index_in_page")


def picture_rows(scan: Scan) -> list[Opinion]:
    """Return the rows of ``scan`` a change of the picture rule moves.

    Of :func:`reglue_rows`: an opinion whose page span holds a curated
    picture (:func:`picture_pages`, the glue's own rule), or whose text
    holds a picture already (``figure_digest``), because the rule reads
    the first and wrote the second; one whose glue is written but whose
    ensemble has not read it yet, because that glue carries the
    engines' own picture labels as ``figure`` units, which the ensemble
    trusts as the glue wrote them; and one with a standing ``DROP``
    edit, because under the engines' labels a person took a stamp or a
    blot out with "Not a picture", and that drop lands again only once
    the glue has written the unit as the text it is (a picture takes no
    drop). Every other opinion glues the same, so ``reglue_opinion_ocr
    --with-pictures`` leaves it alone.

    :param scan: The scan.
    :returns: The rows, in the order of :func:`reglue_rows`.
    :rtype: list[Opinion]
    """
    from scanning.models import OpinionEdit

    rows = list(reglue_rows(scan))
    pages = picture_pages({row.apply_run_id for row in rows})
    dropped = set(
        OpinionEdit.objects.filter(
            opinion__in=rows,
            kind=OpinionEdit.Kind.DROP,
            withdrawn_at__isnull=True,
        ).values_list("opinion_id", flat=True)
    )
    picked = []
    for row in rows:
        unread_glue = (
            row.ocr_glue_revision == row.glue_revision
            and row.ensemble_revision != row.ocr_glue_revision
        )
        if (
            row.figure_digest
            or unread_glue
            or row.pk in dropped
            or any(
                row.start_page_index <= page <= row.end_page_index
                for page in pages.get(row.apply_run_id, ())
            )
        ):
            picked.append(row)
    return picked


def reglue(scan: Scan, carry_pdf: bool = True) -> ReglueSummary:
    """Raise the revision of every row of ``scan`` that is not approved.

    The body of ``reglue_opinion_ocr`` for a volume: the pass finds the
    rows due on the next tick. A ``TEXT_REVIEW_DONE`` row keeps its
    glues. :func:`reglue_opinions` over :func:`reglue_rows`.

    :param scan: The scan.
    :param carry_pdf: Whether to copy a written PDF to the new revision.
    :returns: How many rows moved, and how many PDFs were carried.
    :rtype: ReglueSummary
    """
    rows = list(reglue_rows(scan))
    if not rows:
        # A volume with nothing to move still says so, the line every
        # re-glue of a scan writes.
        _log_reglue(scan.pk, 0, 0)
        return ReglueSummary()
    return reglue_opinions(rows, carry_pdf=carry_pdf)


def reglue_opinions(
    opinions: list[Opinion], carry_pdf: bool = True
) -> ReglueSummary:
    """Raise the revision of each row, and carry its PDF.

    **The one writer** of a re-glue: a volume (:func:`reglue`) and the
    rows a person names (``reglue_opinion_ocr --opinion``, #462) both
    come through here, so both keep the same swap.

    **The redacted PDF is carried, not cut again** (#452). The PDF reads
    the bitonal copy, the page map, the boundaries and the redactions,
    and no OCR, so a re-glue moves none of its inputs. A row whose PDF
    is written at revision ``n`` gets a server-side copy of it at
    ``n + 1``, and one compare-and-swap raises the revision and stamps
    the PDF together: a swap first and a copy after would leave a
    moment in which the PDF pass takes the row and cuts it. A row whose
    PDF is not written, or whose copy fails, owes its PDF, as before.
    An object the copy wrote and no swap stamped is harmless: the stamp
    decides, never the bucket, and the next writer of that revision
    writes it again.

    ``carry_pdf=False`` cuts every PDF again, for a change of the
    redaction logic itself (a blackletter upgrade). The review-2
    approval (``opinions.create_rows``) never carries: the redactions
    and the boundaries may have moved under the key.

    A ``TEXT_REVIEW_DONE`` row never moves: the swap excludes it, so a
    row approved after the caller read it is :data:`REGLUE_LOST`.

    :param opinions: The rows, with ``scan`` and ``scan__reporter``
        selected, for the PDF keys.
    :param carry_pdf: Whether to copy a written PDF to the new revision.
    :returns: How many rows moved, how many PDFs were carried, and what
        happened to each row.
    :rtype: ReglueSummary
    """
    summary = ReglueSummary()
    by_scan: dict[int, list[Opinion]] = {}
    for opinion in opinions:
        by_scan.setdefault(opinion.scan_id, []).append(opinion)
    for scan_pk, rows in by_scan.items():
        moved = carried = 0
        # Every row commits on its own swap, so the line of a scan is
        # written when its rows are done, and on the way out of a
        # fault too: a row that moved is never left out of the log.
        try:
            for opinion in rows:
                outcome = _reglue_row(opinion, carry_pdf)
                summary.outcomes[opinion.pk] = outcome
                if outcome != REGLUE_LOST:
                    moved += 1
                    carried += int(outcome == REGLUE_CARRIED)
        finally:
            summary.moved += moved
            summary.carried += carried
            _log_reglue(scan_pk, moved, carried)
    return summary


def _reglue_row(opinion: Opinion, carry_pdf: bool) -> str:
    """Raise the revision of one row, and carry its PDF.

    :param opinion: The row.
    :param carry_pdf: Whether to copy a written PDF to the new revision.
    :returns: :data:`REGLUE_MOVED`, :data:`REGLUE_CARRIED` or
        :data:`REGLUE_LOST`.
    :rtype: str
    """
    from scanning import opinion_pdf

    revision = opinion.glue_revision
    fields = {"glue_revision": revision + 1, "ocr_glue_attempts": 0}
    carry = (
        carry_pdf
        and opinion_pdf.is_written(opinion)
        and s3_sync.copy_object(
            opinion_pdf.key(opinion),
            opinion_pdf.key(opinion, revision + 1),
        )
    )
    if carry:
        fields.update(
            redacted_pdf_revision=revision + 1,
            pdf_attempts=0,
            pdf_attempted_at=None,
        )
    # The status again, beside the revision: an approval that landed
    # during the copy keeps its revision, and an approved row keeps its
    # glues, the rule the bulk update of #350 held in one statement.
    moved = (
        Opinion.objects.filter(pk=opinion.pk, glue_revision=revision)
        .exclude(status=OpinionReviewStatus.TEXT_REVIEW_DONE)
        .update(**fields)
    )
    if not moved:
        # Another writer raised the revision first, or a person approved
        # the row, and it is not this call's any more.
        return REGLUE_LOST
    return REGLUE_CARRIED if carry else REGLUE_MOVED


def _log_reglue(scan_pk: int, moved: int, carried: int) -> None:
    """Write the log line of one scan's re-glue."""
    logger.info(
        "scan %s: %d opinion(s) due again, %d PDF(s) carried",
        scan_pk,
        moved,
        carried,
    )
