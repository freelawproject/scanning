"""The OCR ensemble over one opinion's engine documents (#365).

Every engine reads the whole volume, and ``opinion_ocr`` (#350) cuts
each read to one opinion and marks the text under a redaction or
outside the boundary. This module is the next step: it puts the
engines' units on the same pieces of the page, puts those pieces in
reading order, resolves each one to the read the engines agree on, and
writes the result to the ``OpinionText`` rows and to one document on
S3.

**The input is the opinion documents alone.** No volume document, no
PDF, no render and no row of review 2. So the work is a few small
reads and a geometry over about four pages, which is why it runs both
on the collect tick and in the request of the "Re run OCR ensemble"
button.

**One space.** Every unit of an opinion document carries ``box_pt``,
its box in the points of the volume page. The alignment, the order and
the boxes the viewer draws all use that space, and the redacted PDF of
the opinion is cut with ``insert_pdf``, which keeps the page size. So a
box of this document addresses the same place on the page of that PDF.

**Four steps, from the prototype** (the ``ai-research`` repository,
branch ``extraction_align``, ``pipeline/core/{align,order,consensus}``):

1. **Align.** Two units of different engines link when the
   intersection covers :data:`OVERLAP` of the smaller box:
   containment, not IoU, because a small box inside a big one is the
   same content and scores badly on IoU. A group is a connected
   component of those links, so one engine's three boxes and another's
   one box resolve in one pass. **A unit that reads nothing does not
   link**: a picture box over the body of a page would otherwise take
   every paragraph of the other engine into one group and read them
   across the gutter. Such a unit is attached to the group it covers
   most, as a silent engine, so a reader still learns that one engine
   read nothing there. The size of a unit decides nothing: a block
   over the whole body **is** the text of that body, and held apart it
   would write the page a second time. **A unit that holds a unit of
   its own engine and bridges groups of the others does not link
   either** (#451): an engine's blocks tile the page, so a box over
   the engine's own blocks is not the place of its text. Surya draws
   a list group from its first item to the last line of a footnote
   that runs into the next column, and that box held every block of
   the page in one group. It is attached as a silent engine, the rule
   of a box that reads nothing.
2. **Order.** Three bands: the running heads, the body, the foot. The
   body splits at a column boundary taken from the **left edges** of
   the body boxes, which survives what a hunt for the gutter does not.
   A box that crosses the boundary is full width and restarts the
   order below it. One rule (:func:`reading_order`) orders the groups
   of a page **and** the members of one engine inside a group: a group
   can span the gutter, and members ordered by line alone read left
   one, right one, left two, right two.
3. **Resolve.** The engines' texts vote. A group they all read the
   same way is ``unanimous``; a group a majority reads the same way is
   ``majority``; a group with no majority is voted word by word; a
   group one engine saw is ``single``.
4. **Exclude.** A unit that carries an ``exclusion`` says nothing: it
   is out of its engine's reading of the group, **after** the
   alignment and never before it. The ensemble experiment of #317
   measured that: the engines' boxes differ, so a drop before the
   alignment leaves one-engine regions behind. A group is dropped
   when no engine read a clean word in it. **A reading a box covers
   in part keeps what the box did not hide** when the other engines
   say what it hid: dots.mocr folds the sequence number above a
   caption into the caption's block, and the mask of the opinion
   before, which ends at the caption's top edge, takes a seventh of
   that block; Mistral and Surya draw the number its own box, covered
   whole, so the "2" is known, comes out of the dots.mocr reading
   (:func:`_uncover`), and the three engines vote on the caption. An
   engine whose covered reading nobody can uncover is silent in the
   group, and the vote names it. A dropped group a box covered in
   part is text the reader loses, and that is what the
   ``PARTIAL_REDACTION`` card counts.

**A fifth step, the section (#399).** The ``FOOTNOTES`` detection of a
page is one band across both columns, and the engines read one cell
per footnote per column. The OCR glue freezes that band on every
page as ``zones.footnotes``, in points, and :func:`section` puts an
aligned group in the footnotes when the zone covers
:data:`FOOTNOTE_SHARE` of its box. The group goes whole, the rule of
the exclusion, and the zone alone decides: the engines' own footnote
labels are exact and rare (one unit in seven under a zone carries one,
one in 188 outside), so a label that decided would lose most footnotes
to the body. A label outside every zone is the ``FOOTNOTE_UNSURE``
card, and nothing more. The two sections are ordered apart, by the
same rule and the same column boundary, so the body joins across a
footnote at the foot of the left column, and the page carries two
texts, ``text`` and ``footnotes``, each with its own offsets.

**A sixth step, the blockquote (#411).** The OCR glue freezes the
``BLOCKQUOTE`` detections as ``zones.blockquotes``, and :func:`quoted`
flags a body group the zone covers :data:`BLOCKQUOTE_SHARE` of, whole,
the rule of the section. The flag is ``blockquote`` on the group and
never a ``kind``: ``kind`` is what the engines read (a paragraph, a
list item), and a quote holds either. One run of consecutive quoted
groups is one ``blockquote`` mark over the page's ``text``
(:func:`blockquote_runs`), so a quote of two paragraphs, or one that
goes on at the top of the right column, is one element. The model also
boxes lists as blockquotes (#211), so a run that
:data:`LIST_READERS` engines read as a list is the ``BLOCKQUOTE_LIST``
card, which warns and changes nothing.

**The syllabus (#518).** The OCR glue freezes the ``SYLLABUS``
detection, the model's box over the heading line that opens a
syllabus, as ``zones.syllabus``, and :func:`syllabus_start` stamps the
body group the zone covers :data:`SYLLABUS_SHARE` of. The stamp names
the start alone: the extent of the syllabus is read off the tagger's
spans in ``casebody``, which the approved text carries the stamp to.
The heading's words are the second signal (``casebody.is_syllabus_heading``),
and :func:`syllabus_doubts` names each place the two disagree: a box
on a block that is no syllabus heading, or on no block, and a syllabus
heading with no box. Each is the ``SYLLABUS_UNSURE`` card, a warning
that gates nothing; a page where both agree raises none.

**A seventh step, the list (#428).** The OCR glue takes the bullet off
every list item and writes one ``li`` mark per item, because the
engines agree on the words and not on the glyph (``*``, ``•``, a
``<li>``). The items of a group are a vote (:func:`list_items`): a word
starts an item when a majority of the engines that read the group
start one there, and never a union, because dots.mocr labels a
headnote and a footnote a list item. The list type is the markers
(:func:`list_type`), and one run of consecutive list groups of a page
is one ``ul`` or ``ol`` mark over its ``text`` (:func:`list_runs`), the
rule of the blockquote.

**Three deviations from the prototype.**

- Its constants are pixels of a 1700 by 2200 render. Here they are
  fractions of the page frame, because a page of a volume is measured
  in points and no two volumes share a render.
- It stores HTML with ``<mark>`` elements. This module stores no
  markup: a voted group stores its words as tokens with a
  ``low_confidence`` flag, and the viewer builds the nodes. The portal
  escapes every label it draws, and stored markup would break that.
- It ranks the engines with a ``PRIORITY`` tuple. Here the order of
  ``opinion_ocr.ENGINES`` is that rank, so there is no second list.
- It compares the engines' text as they wrote it. Here the vote
  compares a key (:func:`compare_text`) and shows the winner's own
  text. Over one real opinion of seven pages, the quotes, the dashes,
  the ellipsis and the markdown marks alone made 16 of 77 groups vote
  word by word and marked 26 words low; with the key, 4 groups vote
  and 5 words are marked, and every one of those is a difference of
  reading.

**The ledger is on the row.** ``ensemble_revision ==
ocr_glue_revision`` is the one rule for "the ensemble describes the
documents that exist now" (:func:`is_written`), a query and never an S3
read. A fault of the row spends ``ensemble_attempts``, and at
:data:`MAX_ATTEMPTS` the row is ``ERROR``: loud, then quiet. The way
back is a run that works: the button, the command, or the next
approval, which raises the revision.

**The gate is the engine count.** ``settings.
OPINION_ENSEMBLE_MIN_ENGINES`` (3) is how many engine documents a row
must hold before the pass takes it, and ``Opinion.ocr_engine_count``
is that number, stamped by the OCR glue. A vote of two engines settles
nothing: every place they differ has no majority. Surya (#368) is the
third engine, so a volume whose run carries all three keys opens the
pass by itself. A volume read by two engines waits, and the command
``rerun_opinion_ensemble``, the endpoint ``ensemble/rerun/`` and the
button of the review page waive the gate for it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from itertools import combinations

from django.conf import settings
from django.db import transaction
from django.db.models import Case, DateTimeField, F, Q, Value, When
from django.utils import timezone

from scanning import (
    casebody,
    detections,
    markup,
    opinion_ocr,
    paragraphs,
    s3_sync,
)
from scanning.models import (
    OPINION_ENSEMBLE_MAX_ATTEMPTS,
    OPINION_ENSEMBLE_OWED,
    OPINION_PASS_ORDER,
    ApplyRun,
    Issue,
    Opinion,
    OpinionCheck,
    OpinionEdit,
    OpinionFinding,
    OpinionFindingDismissal,
    OpinionReviewStatus,
    OpinionText,
    Redaction,
    Scan,
    Status,
)

logger = logging.getLogger(__name__)

#: Version of the document this module writes. 2 marks a voted word
#: that a majority settled (#380). 3 puts every group in a section and
#: gives the page a second text, the footnotes (#399). 4 gives every
#: group its ``kind`` and its ``marks``, the formatting the engines
#: read (#404). 5 flags the quoted groups and writes the blockquote
#: runs of a page (#411). 6 gives every group its ``level``, and
#: every drop its ``bracket`` (#419). 7 applies the human edits of the
#: text (#376): a ``human`` group, a ``section_edit``, the
#: ``order_edits`` and the ``unresolved_edits`` of a page, and the
#: ``edit_revision`` of the document. 8 gives every body group the
#: blocks ``below`` it, which a push of "Put in the footnotes" takes
#: too (#419). 9 gives every drop its place in the reading order
#: (``after``, ``section``, ``band``, ``column``), so the approval can
#: tell a redaction between two blocks from a column break (#375). 10
#: applies the blockquote edits: ``quote_edit`` and ``quote_span`` on
#: a group (#419).
#: 11 gives a list item group its ``li`` marks and its ``list`` type,
#: and the page its list runs (``lists``, #428). 12 writes a picture
#: as a ``figure`` group with no text, its size under ``figure`` (#463).
#: 13 counts the positions of a person's kept tokens over the words as
#: ``_pairs`` joins them (a hyphen gap, a lone quotation mark), the
#: split the cards align the engines with (``blocking_review.open_words``).
#: 14 joins the halves of an empty bracket the same way (``express[ ]``,
#: #610), which moves those positions again.
#: 15 splits a mark off its word where 14 joined it (an ellipsis, a run
#: of dashes, a paragraph or section sign, an empty bracket), and a
#: voted token printed against the one before it carries ``attach``
#: (:func:`_pairs`), which moves the positions once more.
#: 16 puts a picture in the footnotes by the zone or a section edit,
#: like a block of text (#486).
#: 17 stamps ``syllabus_start`` on the body group under the syllabus
#: zone, writes that zone beside the other two, and gives the page its
#: ``syllabus_doubt`` entries (#518).
SCHEMA_VERSION = 17
SCHEMA_VERSION = 16

#: The file, beside the ``{engine}.json`` files of the OCR glue. A
#: build over human edits writes ``ensemble.e{n}.json`` instead, with
#: ``n`` its edit revision (#376), so no two builds write one key.
DOCUMENT = "ensemble.json"

#: The least share of the smaller box two units must share to link.
OVERLAP = 0.5

#: A group of this share of the page or more is reported as
#: ``page_scale``. It is a report and not a rule: the prototype holds
#: a unit of half the page out of the link graph, and half a page is a
#: size real text reaches (one Mistral block over the body of a
#: single-column page is about 0.68 of it). What must not link is a
#: unit that reads nothing, whatever its size.
MAX_AREA = 0.9

#: Below this worst pair IoU of the merged boxes a group is weak: the
#: link rule is permissive, and a text difference of a weak group may
#: be the alignment and not the engines.
WEAK_IOU = 0.3

#: The bands, as fractions of the page height. A box wholly above the
#: first is a running head; a box that starts below the second is a
#: footer.
TOP_BAND = 0.085
BOTTOM_BAND = 0.95

#: The least gap between two left edges, as a fraction of the page
#: width, that says a second column starts.
COLUMN_GAP = 0.1176

#: The boundary sits this fraction of the width left of the right
#: column's first edge.
EDGE_PAD = 0.0118

#: How far past the boundary a box must reach on both sides to be full
#: width rather than a column member that overshoots.
STRADDLE_L = 0.0235
STRADDLE_R = 0.0353

#: Boxes within this fraction of the height of each other are on one
#: line and read left to right: two running heads sit level, and a
#: point of noise must not decide which comes first.
LINE_BAND = 0.0091

#: The column boundary must lie between these fractions of the width.
MIN_BOUNDARY = 0.25
MAX_BOUNDARY = 0.85

#: A page with fewer body boxes reads as one column.
MIN_BODY_BOXES = 4

#: The least width, as a fraction of the page width, of a body box that
#: marks the extent of the text block, whose middle no column box
#: crosses (#463). A column of a two-column page is about two fifths of
#: the page; a box in the margin is far narrower.
EXTENT_WIDTH = 0.15

#: What joins two groups in a page's text.
PARAGRAPH_GAP = "\n\n"

#: The two sections of a page (#399), named after the ``OpinionText``
#: fields they fill.
BODY = "text"
FOOTNOTES = "footnotes"

#: The share of a group's box a footnote zone must cover for the group
#: to be a footnote. A footnote group sits inside the band almost
#: whole and a body group outside it whole, so the value moves little.
FOOTNOTE_SHARE = 0.5

#: The name of the blockquote zone of a page, the key the OCR glue
#: writes it under (``opinion_ocr.ZONES``, #411).
BLOCKQUOTES = "blockquotes"

#: The name of the syllabus zone of a page, the key the OCR glue
#: writes it under (``opinion_ocr.ZONES``, #518): the detection over
#: the heading line that opens a syllabus.
SYLLABUS = "syllabus"

#: The share of a group's box the syllabus zone must cover for the
#: group to open the syllabus (#518). The value of the footnote zone:
#: the zone is the model's box over one heading line, and the group
#: under it is that line, so the two boxes are nearly one.
SYLLABUS_SHARE = 0.5

#: The share of a group's box the blockquote zone must cover for the
#: group to be in the quote (#411). The value of the footnote zone: an
#: engine that joins a quote and the next paragraph into one block
#: makes a group the zone covers in part, and the group goes whole to
#: the side that holds more of it.
BLOCKQUOTE_SHARE = 0.5

#: How many engines must read a group of a blockquote as a list item
#: before the ``BLOCKQUOTE_LIST`` card warns (#411). One engine is not
#: enough: dots.mocr labels a ``(1)`` subsection of a quoted statute
#: ``List-item``, and a quote of a statute is a real blockquote.
LIST_READERS = 2

#: How the engines agreed on one group.
UNANIMOUS = "unanimous"
MAJORITY = "majority"
VOTED = "voted"
SINGLE = "single"
#: A group whose text a person wrote (#376). The engines' readings stay
#: on the group, and it is no place the engines differ: a person read
#: it against the page.
HUMAN = "human"

#: Why a human edit is not in the text (#376). ``opinion_edits`` owns
#: the edits; these are the answers of the build.
EDIT_NO_PAGE = "no_page"
EDIT_NO_GROUP = "no_group"
EDIT_DROPPED = "dropped"
EDIT_EMPTY = "empty"
EDIT_BASE_CHANGED = "base_changed"
EDIT_IN_FOOTNOTES = "in_footnotes"

#: The risk of a group the engines did not read alike (#419). A
#: ``BLOCKING`` group holds a word no two engines agree on, or was
#: read by one engine alone: its card is an ERROR, and the approval
#: waits for a person. A ``WARNING`` group is a place a majority read,
#: word for word at the least. A group every engine read alike has no
#: level.
BLOCKING = "blocking"
WARNING = "warning"

#: Why a group is not in the text.
DROP_EXCLUDED = "excluded"
DROP_EMPTY = "empty"
#: The reason of a block a person took out of the text (``DROP``).
DROP_HUMAN = "human"

#: The ``error`` of a page no engine measured. A page nobody read
#: carries the engine's own reason instead, and both write the one
#: ``PAGE_NOT_READ`` card: the page has no text at all.
UNMEASURED = "no engine measured this page"

#: The checks this module writes. One rebuild is their only writer,
#: and ``opinions.create_rows`` keeps the two stale ones.
ENSEMBLE_CHECKS = frozenset(
    {
        OpinionCheck.ENGINES_DISAGREE,
        OpinionCheck.NO_MAJORITY,
        OpinionCheck.SINGLE_ENGINE,
        OpinionCheck.PARTIAL_REDACTION,
        OpinionCheck.UNDETECTED_TEXT,
        OpinionCheck.PAGE_NOT_READ,
        OpinionCheck.FOOTNOTE_UNSURE,
        OpinionCheck.BLOCKQUOTE_LIST,
        OpinionCheck.SYLLABUS_UNSURE,
        OpinionCheck.UNRESOLVED_EDIT,
        # No writer since the pictures are review 2's boxes: here so
        # the rebuild deletes the rows written before.
        OpinionCheck.FIGURE_ONE_ENGINE,
        OpinionCheck.FIGURE_TO_CHECK,
        OpinionCheck.FOREIGN_FOOTNOTES,
        OpinionCheck.REDACTION_RUN_ON,
    }
)

#: How many rows one tick writes. One row is three small reads and a
#: geometry over about four pages.
ENSEMBLE_PER_TICK = 10

#: Failed ticks on one row at one revision before the row is ERROR.
MAX_ATTEMPTS = OPINION_ENSEMBLE_MAX_ATTEMPTS

#: The start of every ``Opinion.error_message`` this module writes, so
#: a success clears its own message and nobody else's.
MESSAGE_PREFIX = "OCR ensemble: "

#: What the comparison reads as the same character. The two engines
#: differ here on almost every page of a real volume, and none of it is
#: a difference of reading: Mistral writes the curly quotes of the
#: page, dots.mocr writes the straight ones.
_SAME_CHARACTER = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201a": "'",
        "\u201b": "'",
        "\u2032": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u201e": '"',
        "\u2033": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2212": "-",
        "\u00a0": " ",
    }
)

#: The markdown marks a comparison drops: a heading, an emphasis, a
#: code span. One engine writes ``## FACTS`` where the other writes
#: ``### FACTS``, and both read the same words. A bullet glyph too
#: (#428): dots.mocr writes ``*`` where Mistral and Surya write ``•``.
#: The parse takes the bullet off a list item, and this fold covers a
#: document written before it. The middle dot is not here: an old
#: print sets a decimal point with it.
_MARKUP = re.compile(r"[*_`~#•▪◦●]+")

#: A run of two periods or more, and a run of spaced periods: one
#: engine writes ``....`` where the other writes ``. . . .``.
_DOT_RUN = re.compile(r"\.(?:\s*\.)+")

#: Whitespace before an ellipsis (#610): dots.mocr writes ``another...``
#: where Mistral writes ``another . . .``, the same ellipsis set apart.
#: The key takes the space out, and :func:`_pairs` splits the dots off
#: as a word of their own.
_ELLIPSIS_GAP = re.compile(r"\s+(?=\.\.\.)|(?<=\.\.\.)\s+(?=[,;:])")

#: Whitespace after an ellipsis: Mistral writes ``...it`` where Surya
#: writes ``... it``. Folded in the block key alone, and never for the
#: page-number reader (``hyphen_gaps=False``), whose line ends in the
#: number after a run of leader dots.
_ELLIPSIS_AFTER = re.compile(r"(?<=\.\.\.)\s+")

#: Whitespace around a single dash between two words (#610): dots.mocr
#: writes ``municipality' - that`` where Mistral writes
#: ``municipality'-that``, one dash spaced two ways. A double dash
#: (``677 -- 679``) is a mark of its own and keeps its spaces.
_DASH_GAP = re.compile(r"(?<=[^\s-])\s+-\s+(?=[^\s-])")

#: A run of two dashes or more and the whitespace around it, one mark
#: however it is spelled: ``--``, ``---`` and ``– –`` read as the ``—``
#: of another engine, whose spaces ``_DASH_GAP`` folds the same way.
_DASH_RUN = re.compile(r"\s*-(?:\s*-)+\s*")

#: A key that is dashes alone: one dash, however many an engine wrote.
_DASHES_ONLY = re.compile(r"-[-\s]*")

#: Whitespace inside an abbreviation of single letters (#610): dots.mocr
#: writes ``S.D.N. Y.`` where Surya writes ``S.D.N.Y.``, one court. A
#: space after a capital and its period closes up when a single capital
#: follows (``Y.``, or ``Y`` with the period lost), so ``A. Smith`` and
#: ``Mr. Jones`` keep theirs.
_INITIALS_GAP = re.compile(r"(?<=\b[A-Z]\.)\s+(?=[A-Z](?![A-Za-z]))")
_INITIAL_END = re.compile(r"\b[A-Z]\.$")
_INITIAL_NEXT = re.compile(r"^[A-Z](?![A-Za-z])")

#: Whitespace after a paragraph or section sign (#610): ``¶ 8`` and
#: ``¶8``, ``§ 1983`` and ``§1983``, one reference spaced two ways.
_SIGN_GAP = re.compile(r"(?<=[¶§])\s+")

#: A hyphen between a word character and whitespace, with a word after:
#: Mistral writes ``CP-23-CR-0001065- 2021`` where dots.mocr writes
#: ``CP-23-CR-0001065-2021``, the same docket number, and the two are
#: no two engines agreeing on a word. A dash between spaces, or the
#: second of a double dash (``677 -- 679``), is a mark of its own and
#: stays.
_HYPHEN_GAP = re.compile(r"(?<=\w)-\s+(?=\w)")

#: A word that ends in a hyphen after a word character, the head of a
#: ``_HYPHEN_GAP`` split; ``--`` is not one.
_HYPHEN_END = re.compile(r"\w-$")

#: Whitespace between two quotation marks: a quote inside a quote.
#: Mistral writes ``“ ‘finally`` and ``justice’ ”`` where dots.mocr
#: writes ``"'finally`` and ``justice'"``, the same marks at the same
#: ends. The fold table has made the curly and the straight marks
#: alike already; this takes the space out, so the two read as one.
#: Surya, which drops the inner mark (``“finally``), is then one
#: engine against two, a warning and not a block.
_QUOTE_GAP = re.compile(r"(?<=[\"'])\s+(?=[\"'])")

#: Whitespace inside an empty bracket (#610): Mistral writes the
#: court's alteration ``express[ ]`` where Surya writes ``express[]``,
#: one mark spelled two ways, and with the space it is two words to the
#: vote against one. The key folds the space out, and :func:`_pairs`
#: reads ``express[`` and ``]'`` as one word. Not one of :data:`_GAPS`:
#: those pick the spelling a reader sees, and this rule changes the
#: comparison alone, so the shown text is the winning engine's own.
_BRACKET_GAP = re.compile(r"\[\s+\]")

#: A hyphen between two letters (#610): a word a line end broke. One
#: engine keeps the hyphen (``Mohort-er``) where another joins the
#: halves (``Mohorter``), the same word. The key drops it, so the two
#: agree only where another engine read the joined word. Between digits
#: it stays: ``12-345`` and ``123-45`` are two numbers, ``1-3`` is no
#: ``13``. Of two spellings that agree, :func:`_tidiest` shows the one
#: more engines wrote, and the one with fewer only when they tie.
_WORD_HYPHEN = re.compile(r"(?<=[^\W\d_])-(?=[^\W\d_])")

#: The reporters whose abbreviation the vote reads alike however it is
#: spaced (#610): ``L. Ed. 2d`` and ``L.Ed.2d`` are one reporter, and
#: one engine's spacing against another's was a block nobody agrees on.
#: An allowlist and never all of reporters-db, whose short and old
#: abbreviations (``A.``, ``F.``, ``P.``) are words of the text as
#: well. Written without spaces; a trailing comma or semicolon is no
#: part of the name.
REPORTERS = frozenset(
    {
        "U.S.",
        "S.Ct.",
        "L.Ed.",
        "L.Ed.2d",
        "F.2d",
        "F.3d",
        "F.4th",
        "F.Supp.",
        "F.Supp.2d",
        "F.Supp.3d",
        "F.App'x",
        "A.2d",
        "A.3d",
        "N.E.2d",
        "N.E.3d",
        "N.W.2d",
        "S.E.2d",
        "S.W.2d",
        "S.W.3d",
        "P.2d",
        "P.3d",
        "So.2d",
        "So.3d",
        "N.Y.S.2d",
        "N.Y.S.3d",
        "Cal.Rptr.2d",
        "Cal.Rptr.3d",
    }
)

#: The most words a spaced :data:`REPORTERS` name takes (``N. Y. S. 3d``).
_REPORTER_WORDS = 4

#: What may close a reporter's word and is no part of its name.
_AFTER_REPORTER = ",;:)"


#: Every leading part of every :data:`REPORTERS` name, the name itself
#: included: a run of words whose spaceless join is none of these, and
#: no name followed by :data:`_AFTER_REPORTER`, starts no name, so
#: :func:`_join_reporters` stops there.
_REPORTER_PREFIXES = frozenset(
    name[:end] for name in REPORTERS for end in range(1, len(name) + 1)
)


def _reporter(text: str) -> str | None:
    """Return a reporter name of :data:`REPORTERS` spelled without its
    spaces, with what follows it, or None when ``text`` is none."""
    joined = "".join(text.split()).translate(_SAME_CHARACTER)
    name = joined.rstrip(_AFTER_REPORTER)
    return joined if name in REPORTERS else None


def _join_reporters(words: list[str]) -> list[str]:
    """Join the words of a spaced reporter name into one word, its
    spacing kept: ``131 L. Ed. 2d 490`` is three words, as an engine
    that writes ``L.Ed.2d`` reads it.

    The longest run of two to :data:`_REPORTER_WORDS` words that
    :func:`_reporter` reads as a name wins. The run grows one word at a
    time and stops at the first join that neither starts a name
    (:data:`_REPORTER_PREFIXES`) nor is one with what may follow it,
    because no longer run can then be a name: almost every word of a
    text stops at itself, where trying every window of every word made
    this the cost of a rebuild (half a million joins for one opinion).
    """
    out: list[str] = []
    index = 0
    count = len(words)
    while index < count:
        joined = ""
        best = 0
        for size in range(1, min(_REPORTER_WORDS, count - index) + 1):
            # A word may hold a space (a lone quote joined back onto it):
            # the join is spaceless, as :func:`_reporter` makes it.
            word = words[index + size - 1]
            joined += "".join(word.split()).translate(_SAME_CHARACTER)
            is_name = joined.rstrip(_AFTER_REPORTER) in REPORTERS
            if size >= 2 and is_name:
                best = size
            if not (is_name or joined in _REPORTER_PREFIXES):
                break
        if best:
            out.append(" ".join(words[index : index + best]))
            index += best
        else:
            out.append(words[index])
            index += 1
    return out


#: The gaps the key folds out. Readings that agree by key and differ
#: by one of these are one reading spelled two ways, and the shown one
#: is the spelling with the fewest (:func:`_tidiest`): the rank's
#: engine wrote ``CP-1- 2021`` once where two others wrote
#: ``CP-1-2021``, and the approved text took the stray space.
_GAPS = (_HYPHEN_GAP, _QUOTE_GAP)

#: A word that is quotation marks alone, the half of a nested quote
#: Mistral sets apart with a space; :func:`_join_lone_quotes` puts it
#: back onto the neighbour that holds the other mark.
_LONE_QUOTES = re.compile(
    r"^[\"'\u2018\u2019\u201a\u201b\u201c\u201d\u201e]+$"
)
_CLOSING = frozenset("\u2019\u201d\u201b")
_QUOTE_CHARS = frozenset("\"'\u2018\u2019\u201a\u201b\u201c\u201d\u201e")

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
#: Mistral writes an image placeholder as a block's whole text where
#: another engine emits an empty figure box: a placeholder, not content.
_MD_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")


#: What an :class:`EnsembleError` is about. The message of the error
#: names the object it read, which belongs in the log and on the row;
#: the button answers the line ``views_api`` keeps for the code, so a
#: key of the bucket never reaches a browser.
UNREADABLE = "unreadable"
NO_ENGINE = "no_engine"
SHORT_DOCUMENT = "short_document"


class EnsembleError(Exception):
    """A fact about one row: its text cannot be written.

    Spends an attempt on the row. The message goes to
    ``Opinion.error_message``.

    :param message: What failed, for the log and for the row.
    :param code: Which of :data:`UNREADABLE`, :data:`NO_ENGINE` and
        :data:`SHORT_DOCUMENT` it is, for the line the button shows.
    """

    def __init__(self, message: str, code: str = UNREADABLE) -> None:
        super().__init__(message)
        self.code = code


class TransientFault(Exception):
    """A fault that passes: a read or a write of the bucket failed.

    Spends nothing, the rule of ``opinion_pdf.TransientFault``. The
    collect tick runs every fifteen seconds, so a bucket that is away
    for a minute would otherwise spend every attempt of every due row
    and end them all in ERROR, which only a person can undo.

    A missing object is not this: the row says its OCR documents are
    written, so an object that is not there is a fact about the row.
    The retry costs three small reads and no page, so the row waits no
    cooldown: that is the one place this differs from #336, whose
    retry re-pulls a volume.
    """


class RevisionMoved(TransientFault):
    """The OCR glue wrote again while the text was written (#365).

    A fault that passes, and the caller treats it as one: the rows,
    the cards and the stamp of :func:`write` are taken back inside its
    transaction, the row keeps its old stamp, and the ensemble is due
    again. Nothing was written, so no caller may report a success.
    """


# ---------------------------------------------------------------------------
# The text of one unit
# ---------------------------------------------------------------------------


def _tidiest(spellings: list[str]) -> str:
    """Return the spelling with the fewest gaps of :data:`_GAPS`, then
    the one most engines wrote, then the one with the fewest hyphens
    between letters, the first of them when they tie.

    A hyphen is never a reason on its own: two engines that wrote
    ``self-defense`` show it over one that lost the hyphen
    (``selfdefense``), and only one engine against one, a word a line
    end broke (``Mohort-er``, ``Mohorter``), shows the joined word
    (#610).

    :param spellings: Readings that agree by key, in rank order, one
        per engine.
    :returns: The one to show.
    :rtype: str
    """
    written = Counter(spellings)

    def rank(text: str) -> tuple[int, int, int]:
        # Counted on the text as the key sees it: a curly mark or an
        # en dash is folded before a gap pattern can match beside it.
        folded = unicodedata.normalize("NFKC", text).translate(_SAME_CHARACTER)
        spaced = _HYPHEN_GAP.sub("-", folded)
        return (
            sum(len(gap.findall(folded)) for gap in _GAPS),
            -written[text],
            len(_WORD_HYPHEN.findall(spaced)),
        )

    return min(spellings, key=rank)


def plain(fragment: str | None) -> str:
    """Return one unit's content, its whitespace folded.

    A fragment that carries no reading is empty here, whatever its
    marks: a lone ``###`` is a heading mark with no heading, and a
    group of one such unit would otherwise write it into the page.
    :func:`compare_text` is the one rule for "this fragment reads
    nothing", and :func:`align_page` reads it too.

    **No character of the content goes** (#404). The unit's text is
    the parse of the OCR glue, which took the engine's markup off and
    left every word; a literal ``<…>`` of the print (Black's sets an
    example in angle brackets) is content, and stays. The one text
    that still holds the engine's own tags is a unit of a document
    older than the parse, and :func:`_units_of` strips those once.

    :param fragment: The unit's text.
    :returns: The text with the whitespace collapsed; empty when it
        reads nothing.
    :rtype: str
    """
    if not fragment:
        return ""
    shown = _WS.sub(" ", fragment).strip()
    return shown if compare_text(shown) else ""


def _strip_markup(fragment: str) -> str:
    """Take the engine's own tags and image placeholders off a text of
    a document older than the parse (#404)."""
    return _TAG.sub(" ", _MD_IMAGE.sub(" ", fragment))


@lru_cache(maxsize=8192)
def compare_text(text: str, *, hyphen_gaps: bool = True) -> str:
    """Return the text as the vote compares it, never as it is shown.

    **The comparison is not the text.** The engines agree about the
    words and differ about the typography: the quotes, the dashes, the
    ellipsis and the markdown marks. Over one real opinion of seven
    pages those differences alone made 16 of 77 groups vote word by
    word and marked 26 words low, and not one of them was a difference
    of reading. So the vote compares this key, and the winner's own
    text is what a reader sees.

    :param text: One engine's read.
    :param hyphen_gaps: Fold a hyphen with whitespace after it inside a
        word (``_HYPHEN_GAP``). The page-number reader turns it off
        (``page_numbers.carries_number``): a ``Cite as`` line that
        ends ``677- 679`` ends in the page number as the engine wrote
        it, and folded it would end in a range.
    :returns: The key.
    :rtype: str

    Cached: a pure function of its two arguments, and a rebuild keys
    the same texts again and again (the alignment, the vote and every
    card of a group).
    """
    folded = unicodedata.normalize("NFKC", text).translate(_SAME_CHARACTER)
    folded = _DOT_RUN.sub("...", _MARKUP.sub("", folded))
    folded = _ELLIPSIS_GAP.sub("", folded)
    folded = _SIGN_GAP.sub("", _INITIALS_GAP.sub("", folded))
    if hyphen_gaps:
        # The dash and the hyphen folds read a range out of ``677 - 679``
        # too, so the page-number reader keeps the text as written.
        folded = _ELLIPSIS_AFTER.sub("", folded)
        folded = _DASH_GAP.sub("-", _DASH_RUN.sub("-", folded))
        folded = _WORD_HYPHEN.sub("", _HYPHEN_GAP.sub("-", folded))
    folded = _QUOTE_GAP.sub("", folded)
    folded = _BRACKET_GAP.sub("[]", folded)
    # Every name of :data:`REPORTERS` holds a period, and no fold of
    # ``_SAME_CHARACTER`` makes one, so a word with none is no name.
    folded = " ".join(
        (_reporter(word) if "." in word else None) or word
        for word in _join_reporters(folded.split())
    )
    return _WS.sub(" ", folded).strip()


def compare_word(word: str) -> str:
    """Return one word as the vote compares it.

    The word-by-word twin of :func:`compare_text`. One key per word of
    the read, so the key list and the shown list stay side by side: a
    mark of its own becomes an empty key, and the vote drops it.

    :param word: One word of one engine's read.
    :returns: The key, which may be empty.
    :rtype: str
    """
    folded = unicodedata.normalize("NFKC", word).translate(_SAME_CHARACTER)
    folded = _DOT_RUN.sub("...", _MARKUP.sub("", folded))
    folded = _ELLIPSIS_GAP.sub("", folded)
    folded = _DASH_GAP.sub("-", folded)
    folded = _SIGN_GAP.sub("", _INITIALS_GAP.sub("", folded))
    folded = _WORD_HYPHEN.sub("", _HYPHEN_GAP.sub("-", folded))
    folded = _QUOTE_GAP.sub("", folded)
    folded = _BRACKET_GAP.sub("[]", folded).strip()
    if _DASHES_ONLY.fullmatch(folded):
        return "-"
    return _reporter(folded) or folded


class Glued(str):
    """A word printed against the one before it, with no space between.

    :func:`_pairs` splits a mark off its word (``restriction—it`` is
    ``restriction``, ``—``, ``it``), and the pieces after the first are
    this: the vote reads them as words, and the text keeps the page's
    spacing, because a token of one carries ``attach`` and
    :func:`join_tokens` writes no space before it.
    """

    __slots__ = ()


def join_words(words: list[str]) -> str:
    """Return the words as one text, a :class:`Glued` word with no
    space before it; :class:`Glued` itself when the first one is."""
    out = "".join(
        (word if not index or isinstance(word, Glued) else f" {word}")
        for index, word in enumerate(words)
    )
    return Glued(out) if words and isinstance(words[0], Glued) else out


def join_tokens(tokens: list[dict]) -> str:
    """Return the text of voted tokens: one space between two, and none
    before a token that carries ``attach`` (:class:`Glued`). The first
    token's ``attach`` is no space at the start."""
    shown = [token for token in tokens if token.get("text")]
    return "".join(
        token["text"]
        if not index or token.get("attach")
        else " " + token["text"]
        for index, token in enumerate(shown)
    )


def _attach(tokens: list[dict]) -> list[dict]:
    """Turn the :class:`Glued` text of each token into ``attach``, so
    the document holds plain strings.

    A piece is glued to the word before it in its engine's read, so it
    stays attached only beside that word: the token kept just before it
    stands at the base position before its own, or is a word the vote
    put in at its own position. When the vote dropped what stood
    between (``restriction—it`` against two engines' ``restriction
    it``, the dash dropped), the piece takes its space back, or two
    words would run together.
    """
    previous: dict | None = None
    for token in tokens:
        glued = isinstance(token.get("text"), Glued)
        token["text"] = str(token["text"])
        if glued and previous is not None:
            here, there = token.get("position"), previous.get("position")
            beside = (
                there == here
                if previous.get("inserted")
                else there is not None
                and here is not None
                and there == here - 1
            )
            if beside:
                token["attach"] = True
        previous = token
    return tokens


#: What stands for a space inside one mark while a read is split on
#: whitespace: a spaced ellipsis (``. . .``), a spaced run of dashes
#: (``– –``) and a spaced empty bracket (``[ ]``) are one mark each.
_HELD_SPACE = "\ue001"
_SPACED_MARK = re.compile(
    r"\.(?:[ \t]*\.)+"
    r"|(?<!\S)[-\u2013\u2014\u2212]+(?:\s+[-\u2013\u2014\u2212]+)+(?!\S)"
    r"|\[\s+\]"
)

#: A mark inside a word, split off as a word of its own: an ellipsis
#: (two dots or more, ``…``), a run of dashes, an empty bracket, and a
#: paragraph or section sign at the start.
_MARK = re.compile(
    r"\.(?:\ue001?\.)+|…+"
    r"|[-\u2013\u2014\u2212]+(?:\ue001[-\u2013\u2014\u2212]+)*"
    r"|\[\ue001?\]|^[¶§]+"
)


def _keeps_dash(word: str, match: re.Match) -> bool:
    """Return whether a dash stays inside its word: a hyphen after a
    letter or a digit (``self-defense``, ``CP-23``, the ``0001065-`` of
    a hyphen gap), and one dash between two digits (``17–19``)."""
    mark = match.group()
    before = word[match.start() - 1] if match.start() else ""
    after = word[match.end()] if match.end() < len(word) else ""
    if mark == "-" and before.isalnum():
        return True
    return len(mark) == 1 and before.isdigit() and after.isdigit()


def _pieces(word: str) -> list[str]:
    """Return one word with its marks split off, the pieces after the
    first :class:`Glued`, every held space a space again."""
    cuts = [0]
    for match in _MARK.finditer(word):
        if match.group()[0] in "-\u2013\u2014\u2212" and _keeps_dash(
            word, match
        ):
            continue
        cuts += [match.start(), match.end()]
    cuts.append(len(word))
    parts = [word[a:b] for a, b in zip(cuts, cuts[1:], strict=False) if b > a]
    return [
        Glued(part.replace(_HELD_SPACE, " "))
        if index
        else part.replace(_HELD_SPACE, " ")
        for index, part in enumerate(parts)
    ]


def _pairs(text: str) -> list[tuple[str, str]]:
    """Return ``[(key, the word as it is shown)]`` for one read.

    **A mark is a word of its own** (#610): an ellipsis however it is
    spaced (``another...``, ``another . . .``, ``...it``), a run of
    dashes (``—``, ``--``, ``– –``), an empty bracket (``[ ]``) and a
    paragraph or section sign (``¶8``) are split off the words around
    them. The engines agree about the words and set the marks against
    them each their own way: joined to a neighbour, a mark made every
    engine's word a different word, and a block that agrees to the
    letter went to a vote nobody wins. A piece printed against the one
    before it is :class:`Glued`, so the text keeps its spacing. A
    hyphen inside a word stays (``self-defense``), and so does a dash
    between two digits (``17–19``).

    The words an engine spaces apart are still one word: a word that
    ends in a hyphen and the word after it (``0001065- 2021``,
    ``_HYPHEN_GAP``), the pieces of an abbreviation of single letters
    (``S.D.N. Y.``, ``_INITIALS_GAP``), a word of quotation marks alone
    and its neighbour (``_LONE_QUOTES``, :func:`_join_lone_quotes`) and
    the words of a spaced reporter name of :data:`REPORTERS`
    (``L. Ed. 2d``). The shown word keeps the engine's own spacing.

    :param text: One engine's read.
    :returns: The pairs.
    :rtype: list[tuple[str, str]]
    """
    held = _SPACED_MARK.sub(
        lambda match: re.sub(r"\s+", _HELD_SPACE, match.group()), text
    )
    words = _join_reporters(_join_lone_quotes(held.split()))
    pairs: list[tuple[str, str]] = []
    index = 0
    while index < len(words):
        end = index
        while end + 1 < len(words) and (
            (_HYPHEN_END.search(words[end]) and words[end + 1][:1].isalnum())
            or (
                _INITIAL_END.search(words[end])
                and _INITIAL_NEXT.match(words[end + 1])
            )
        ):
            end += 1
        for piece in _pieces(" ".join(words[index : end + 1])):
            pairs.append((compare_word(piece), piece))
        index = end + 1
    return pairs


def _join_lone_quotes(words: list[str]) -> list[str]:
    """Join each word of quotation marks alone onto the neighbour that
    holds the other mark of the pair.

    The word after it when that word starts with a mark, the word
    before when that one ends with a mark; with both, an opening mark
    (``“``, ``‘``) goes after and a closing one (``”``, ``’``) before,
    and a straight mark, which is either, goes after. A lone mark with
    no marked neighbour is a word of its own, as it was. The joined
    word keeps the space, which the key folds out (``_QUOTE_GAP``).

    :param words: One read, split on whitespace.
    :returns: The words, with the lone marks joined on.
    :rtype: list[str]
    """
    if not any(_LONE_QUOTES.match(word) for word in words):
        return words
    out: list[str] = []
    index = 0
    while index < len(words):
        word = words[index]
        if not _LONE_QUOTES.match(word):
            out.append(word)
            index += 1
            continue
        before = out[-1] if out else None
        after = words[index + 1] if index + 1 < len(words) else None
        can_go_after = (
            after is not None
            and after[:1] in _QUOTE_CHARS
            and not _LONE_QUOTES.match(after)
        )
        can_go_before = before is not None and before[-1:] in _QUOTE_CHARS
        if can_go_after and can_go_before:
            can_go_after = not any(c in _CLOSING for c in word)
        if can_go_after:
            words[index + 1] = f"{word} {after}"
        elif can_go_before:
            out[-1] = f"{before} {word}"
        else:
            out.append(word)
        index += 1
    return out


# ---------------------------------------------------------------------------
# The marks (#404)
# ---------------------------------------------------------------------------

_WORD = re.compile(r"\S+")

#: The order two marks that start together are written in: the outer
#: one first, the one :func:`markup.serialize` nests inside last.
_MARK_ORDER = (markup.STRONG, markup.EM, markup.SUP)


def word_spans(text: str) -> list[tuple[int, int]]:
    """Return ``(start, end)`` of every word of ``text``.

    One span per word of ``text.split()``, in order: both read the
    runs between whitespace.

    :param text: One reading.
    :returns: The spans.
    :rtype: list[tuple[int, int]]
    """
    return [(match.start(), match.end()) for match in _WORD.finditer(text)]


def _no_flags() -> dict:
    return {markup.EM: False, markup.STRONG: False, markup.SUP: None}


def word_flags(text: str, marks: list[dict]) -> list[dict]:
    """Return what the marks say of every word of ``text``.

    A word is ``em`` or ``strong`` when a mark of that kind covers one
    character of it or more: ``*Lewis v. Marcotte*,`` ends its mark
    before the comma, and the comma's word is the italic one. ``sup``
    is the range inside the word a superscript covers, ``(a, b)``
    relative to the word's start, because a footnote mark is the tail
    of its word (``acts."¹``) and never the whole of it; None when no
    superscript touches the word.

    :param text: One reading.
    :param marks: Its marks, ``{start, end, kind}`` over ``text``.
    :returns: One ``{em, strong, sup}`` per word.
    :rtype: list[dict]
    """
    flags = []
    for start, end in word_spans(text):
        entry = _no_flags()
        for mark in marks:
            low, high = max(mark["start"], start), min(mark["end"], end)
            if low >= high:
                continue
            kind = mark["kind"]
            if kind == markup.SUP:
                span = (low - start, high - start)
                held = entry[markup.SUP]
                entry[markup.SUP] = (
                    span
                    if held is None
                    else (min(held[0], span[0]), max(held[1], span[1]))
                )
            elif kind in (markup.EM, markup.STRONG):
                entry[kind] = True
        flags.append(entry)
    return flags


def _aligned(base: list[str], other: list[str]) -> dict[int, int]:
    """Return ``{base word index: other word index}`` where the two
    readings hold the same word, the alignment :func:`_candidates`
    runs: the equal runs and the same-length replaced runs."""
    matcher = SequenceMatcher(None, base, other, autojunk=False)
    out: dict[int, int] = {}
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal" or (tag == "replace" and i2 - i1 == j2 - j1):
            for offset in range(i2 - i1):
                out[i1 + offset] = j1 + offset
    return out


def _same_but_for(word: str, other: str, span: tuple[int, int]) -> bool:
    """Return whether two words differ inside ``span`` of ``other``
    alone: the same length, and the same key before and after it.

    The length keeps a range on the characters it covered. A star page
    number glued to a word (``court1407``) is longer than the word the
    other engines read (``courts``), and its range would land on the
    last letter.

    A range over the whole word leaves nothing before or after it to
    compare, so it carries only onto the same key or between two words
    of one character (``l`` for a footnote ``1``). A star page number
    an engine read as its own word (``1407``) would otherwise land on
    any word the alignment pairs with it, ``a`` and ``I`` included, and
    a footnote ``12`` would give half its superscript to a ``1``.
    """
    low, high = span
    if low == 0 and high >= len(other):
        return (
            compare_word(word) == compare_word(other)
            or len(word) == len(other) == 1
        )
    return (
        len(word) == len(other)
        and compare_word(word[:low]) == compare_word(other[:low])
        and compare_word(word[high:]) == compare_word(other[high:])
    )


def union_marks(
    text: str, readings: list[tuple[str, list[dict]]]
) -> list[dict]:
    """Return the marks of a group's text: the union of its readings.

    **The engines are silent, not wrong** (#404). Over one volume dots
    marks three italics where Mistral marks one, and the print has
    them all; a vote on a mark would delete most of them. So a word
    is ``em`` or ``strong`` when any engine that read it marks it, and
    its ``sup`` is the hull of what every engine marked.

    The readings are aligned to ``text`` by the word keys of
    :func:`compare_word`, not by position: equal keys do not give equal
    word counts (``. . .`` and ``...`` are one key), and a voted text
    holds words of several engines. Each engine's flags land on the
    words of ``text`` that :func:`_aligned` pairs with its own, and the
    rest stay unmarked.

    A ``sup`` carries only onto a word that differs from the engine's
    inside the superscript alone (:func:`_same_but_for`, #423). The
    alignment pairs a replaced word of the same count, and an italic
    over the whole word belongs to it whatever character the engine
    misread. A superscript is a range of characters inside the word:
    Surya's ``1407This`` would put its star-page superscript over all
    of ``This``. A misread footnote mark (``acts."l`` for ``acts."1``)
    still carries, because the misread is inside the range. A lost
    superscript is the smaller error, because a wrong one reads as a
    footnote the print does not have.

    :param text: The group's text, the one the marks are over.
    :param readings: ``[(an engine's text, its marks)]`` for every
        engine that read the group.
    :returns: The marks over ``text``, ``{start, end, kind}``.
    :rtype: list[dict]
    """
    spans = word_spans(text)
    if not spans:
        return []
    words = [text[start:end] for start, end in spans]
    keys = [compare_word(word) for word in words]
    merged = [_no_flags() for _ in spans]
    for other_text, other_marks in readings:
        if not other_marks:
            continue
        flags = word_flags(other_text, other_marks)
        other_words = other_text.split()
        other_keys = [compare_word(word) for word in other_words]
        for here, there in _aligned(keys, other_keys).items():
            found = flags[there]
            merged[here][markup.EM] |= found[markup.EM]
            merged[here][markup.STRONG] |= found[markup.STRONG]
            if found[markup.SUP] is not None and _same_but_for(
                words[here], other_words[there], found[markup.SUP]
            ):
                held = merged[here][markup.SUP]
                merged[here][markup.SUP] = (
                    found[markup.SUP]
                    if held is None
                    else (
                        min(held[0], found[markup.SUP][0]),
                        max(held[1], found[markup.SUP][1]),
                    )
                )
    return _char_marks(text, merged)


def _char_marks(text: str, flags: list[dict]) -> list[dict]:
    """Turn the word flags back into marks over ``text``.

    Adjacent words with the same flag are one mark, the space between
    them inside it, as the print sets an italic phrase. A superscript
    is one mark per word, over its own range.
    """
    spans = word_spans(text)
    marks: list[dict] = []
    for kind in (markup.STRONG, markup.EM):
        opened = None
        closed = 0
        for (start, end), entry in zip(spans, flags, strict=True):
            if entry[kind]:
                if opened is None:
                    opened = start
                closed = end
            elif opened is not None:
                marks.append({"start": opened, "end": closed, "kind": kind})
                opened = None
        if opened is not None:
            marks.append({"start": opened, "end": closed, "kind": kind})
    for (start, end), entry in zip(spans, flags, strict=True):
        if entry[markup.SUP] is not None:
            low, high = entry[markup.SUP]
            high = min(high, end - start)
            if high > low:
                marks.append(
                    {
                        "start": start + low,
                        "end": start + high,
                        "kind": markup.SUP,
                    }
                )
    return sorted(
        marks,
        key=lambda mark: (mark["start"], _MARK_ORDER.index(mark["kind"])),
    )


def _shifted(marks: list[dict], by: int) -> list[dict]:
    return [
        {
            "start": mark["start"] + by,
            "end": mark["end"] + by,
            "kind": mark["kind"],
        }
        for mark in marks
    ]


def _kind_of(members: list[dict]) -> str:
    """Return the kind one engine gives a group: the members' kind when
    every speaking member has it, else a paragraph. The rule
    :func:`_labelled_footnote` applies to the labels: a heading cell
    glued to a body cell is not a heading whole."""
    kinds = {
        member.get("kind") or markup.PARAGRAPH
        for member in members
        if plain(member["text"])
    }
    return kinds.pop() if len(kinds) == 1 else markup.PARAGRAPH


def group_kind(engines: dict[str, dict], present: list[str]) -> str:
    """Return the kind of a group: the majority of the engines that
    read it, the first of ``present`` breaking a tie (#404).

    A majority and not a union, because Mistral labels the caption's
    party names ``title`` and a union would make every caption a
    heading; a silent engine has no say.

    :param engines: The group's merged units, by engine.
    :param present: The engines that read the group, ranked.
    :returns: A ``markup.BLOCK_KINDS`` value.
    :rtype: str
    """
    votes = Counter(
        engines[name].get("kind") or markup.PARAGRAPH for name in present
    )
    if not votes:
        return markup.PARAGRAPH
    top = max(votes.values())
    for name in present:
        kind = engines[name].get("kind") or markup.PARAGRAPH
        if votes[kind] == top:
            return kind
    return markup.PARAGRAPH


def _table_of(engines: dict[str, dict], names: list[str]) -> list | None:
    """Return the rows of the first engine of ``names`` that read the
    group as a table, or None."""
    for name in names:
        rows = engines[name].get("table")
        if rows:
            return rows
    return None


def list_items(
    text: str, readings: list[tuple[str, list[dict]]], quorum: int
) -> list[dict]:
    """Return the ``li`` marks of a group's text: a vote (#428).

    A word of ``text`` starts an item when ``quorum`` of the readings
    start an item at the word :func:`_aligned` pairs with it. A vote
    and not a union: dots.mocr labels a headnote (``[2] An accused``)
    and a footnote (``1. Among the posts``) a list item, and a union
    would cut a paragraph into items no print has. The text before the
    first item is no item: it goes on with an item above it.

    :param text: The group's text, the one the marks are over.
    :param readings: ``[(an engine's text, its marks)]`` for every
        engine that read the group.
    :param quorum: How many readings must start an item at one word.
    :returns: The marks over ``text``, ``{start, end, kind}``.
    :rtype: list[dict]
    """
    spans = word_spans(text)
    if not spans:
        return []
    keys = [compare_word(text[start:end]) for start, end in spans]
    votes: Counter = Counter()
    for other_text, other_marks in readings:
        starts = {
            mark["start"]
            for mark in other_marks or []
            if mark["kind"] == markup.ITEM
        }
        if not starts:
            continue
        other_spans = word_spans(other_text)
        opens = {
            index
            for index, (start, _) in enumerate(other_spans)
            if start in starts
        }
        other_keys = [compare_word(other_text[a:b]) for a, b in other_spans]
        for here, there in _aligned(keys, other_keys).items():
            if there in opens:
                votes[here] += 1
    starts = [spans[i][0] for i in sorted(votes) if votes[i] >= quorum]
    return [mark.as_dict() for mark in markup.item_marks(text, starts)]


def list_type(text: str, items: list[dict]) -> str | None:
    """Return the type of the list a group's items make (#428).

    A numbered list when every item starts with an enumerator
    (``(1)``, ``a.``, ``iv.``), else a bullet list: the parse took the
    bullets off and kept the numbers. None when the group starts no
    item: it goes on with the item of a group above.

    :param text: The group's text.
    :param items: Its ``li`` marks.
    :returns: :data:`markup.NUMBERED_LIST`, :data:`markup.BULLET_LIST`
        or None.
    :rtype: str | None
    """
    if not items:
        return None
    firsts = [
        (text[item["start"] : item["end"]].split() or [""])[0]
        for item in items
    ]
    if all(markup.ENUMERATOR.match(word) for word in firsts):
        return markup.NUMBERED_LIST
    return markup.BULLET_LIST


def _with_items(
    text: str,
    marks: list[dict],
    readings: list[tuple[str, list[dict]]],
    quorum,
) -> tuple[list[dict], str | None]:
    """Return the marks of a list item group with its ``li`` marks in
    them, and its list type."""
    items = list_items(text, readings, quorum)
    ordered = sorted(
        items + marks,
        key=lambda mark: (mark["start"], markup.sort_key(mark["kind"])),
    )
    return ordered, list_type(text, items)


def _formatting(
    text: str, engines: dict[str, dict], present: list[str], source: str
) -> dict:
    """Return the ``marks``, ``kind``, ``list`` and ``table`` of one
    read.

    The rows are the source's when it read a table, else the first
    engine's in rank order that did: the reader sees the rows alone.
    The items of a list item are a majority of the engines that read
    it (:func:`list_items`), the rule of :func:`group_kind`.
    """
    kind = group_kind(engines, present)
    readings = [
        (engines[name]["text"], engines[name].get("marks") or [])
        for name in present
    ]
    marks = union_marks(text, readings)
    kind_of_list = None
    if kind == markup.LIST_ITEM:
        marks, kind_of_list = _with_items(
            text, marks, readings, len(present) // 2 + 1
        )
    return {
        "marks": marks,
        "kind": kind,
        "list": kind_of_list,
        "table": (
            _table_of(engines, [source, *present])
            if kind == markup.TABLE
            else None
        ),
    }


# ---------------------------------------------------------------------------
# The geometry
# ---------------------------------------------------------------------------


def area(box: list[float]) -> float:
    """Return the area of one box.

    :param box: ``[x0, y0, x1, y1]``.
    :returns: The area.
    :rtype: float
    """
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def contained(a: list[float], b: list[float]) -> float:
    """Return the intersection as a share of the smaller box.

    Containment and not IoU: a small box inside a big one is the same
    content, and IoU calls it a stranger.

    :param a: One box.
    :param b: The other box.
    :returns: The share, 0 when either box has no area.
    :rtype: float
    """
    smaller = min(area(a), area(b))
    if smaller <= 0:
        return 0.0
    return opinion_ocr.intersection(a, b) / smaller


def iou(a: list[float], b: list[float]) -> float:
    """Return the plain IoU of two boxes.

    Read on the **merged** boxes alone, to score an alignment.

    :param a: One box.
    :param b: The other box.
    :returns: The IoU, 0 when the union has no area.
    :rtype: float
    """
    shared = opinion_ocr.intersection(a, b)
    union = area(a) + area(b) - shared
    return shared / union if union > 0 else 0.0


def _union_box(boxes: list[list[float]]) -> list[float]:
    """Return the box that holds every box of ``boxes``."""
    return [
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    ]


class _Union:
    """Union-find over the units of one page."""

    def __init__(self, size: int) -> None:
        self.parent = list(range(size))

    def find(self, index: int) -> int:
        """Return the root of ``index``."""
        while self.parent[index] != index:
            self.parent[index] = self.parent[self.parent[index]]
            index = self.parent[index]
        return index

    def join(self, left: int, right: int) -> None:
        """Put two members in one group."""
        a, b = self.find(left), self.find(right)
        if a != b:
            self.parent[a] = b


# ---------------------------------------------------------------------------
# The alignment
# ---------------------------------------------------------------------------


#: The reasons of ``opinion_ocr.verdict`` that are a box over the unit.
_BOX_REASONS = frozenset(
    {
        "redaction",
        "outside",
        opinion_ocr.PAGE_NUMBER,
        opinion_ocr.PICTURE,
        opinion_ocr.RUNNING_HEAD,
    }
)


def _partly_covered(
    engine: str, by_engine: dict[str, list[dict]]
) -> list[dict]:
    """Return the units the other engines read only under part of a box.

    A unit of another engine that a box covers in part (a box verdict
    below :data:`opinion_ocr.FULL_SHARE`) with words in it. Its words
    are not clean: the verdict took them for what the box hid. So a
    reading that holds the place of one (:func:`_merge`) is never
    uncovered by the things that box covered whole, or the words the
    other engines dropped for the cover ride out in the one engine
    that read them inside a larger block: a running head read with its
    state abbreviation, a name beside a redacted headnote. A picture is
    not among them: the words under it are not hidden text.

    :param engine: The engine whose reading asks.
    :param by_engine: ``{engine: its units of this group}``.
    :returns: The units, each with its ``box_pt``.
    :rtype: list[dict]
    """
    return [
        unit
        for other, members in by_engine.items()
        if other != engine
        for unit in members
        if unit["exclusion"]
        and unit["exclusion"].get("reason") in _BOX_REASONS
        and unit["exclusion"].get("reason") != opinion_ocr.PICTURE
        and unit["share"] < opinion_ocr.FULL_SHARE
        and unit.get("box_pt")
        and plain(unit["text"])
    ]


def _covered_things(
    engine: str, by_engine: dict[str, list[dict]]
) -> list[dict]:
    """Return what the other engines read under the boxes of a group.

    One entry per thing under a box: a unit of another engine that a
    box covers whole (``share`` at :data:`opinion_ocr.FULL_SHARE` or
    more), with the units of the other engines over the same place,
    which are readings of the same thing. Each entry carries the texts
    those engines read there, in the order of the engines, without a
    repeat, and the box of the thing, for its place in a reading that
    holds the same words twice.

    :param engine: The engine whose reading asks.
    :param by_engine: ``{engine: its units of this group}``.
    :returns: The things, each ``{"readings", "box_pt"}``.
    :rtype: list[dict]
    """
    # A thing a box hid, and never a unit the detections drew nothing
    # under (``opinion_ocr.UNDETECTED``): that is no box, and its text
    # is what an engine made of the bleed-through.
    units = [
        unit
        for other, members in by_engine.items()
        if other != engine
        for unit in members
        if unit["exclusion"]
        and unit["exclusion"].get("reason") in _BOX_REASONS
        and unit["share"] >= opinion_ocr.FULL_SHARE
        and plain(unit["text"])
    ]
    things: list[list[dict]] = []
    for unit in units:
        for thing in things:
            if any(
                contained(unit["box_pt"], other["box_pt"]) >= OVERLAP
                for other in thing
            ):
                thing.append(unit)
                break
        else:
            things.append([unit])
    return [
        {
            "readings": list(
                dict.fromkeys(plain(unit["text"]) for unit in thing)
            ),
            "box_pt": _union_box([unit["box_pt"] for unit in thing]),
            "reasons": {unit["exclusion"].get("reason") for unit in thing},
        }
        for thing in things
    ]


def _things_under(things: list[dict], member: dict) -> list[dict]:
    """Return the things under the kind of box that covers ``member``.

    A curated picture's words uncover a reading a picture covers in
    part, and never one a redaction or a mask covers (#463): the words
    under a picture are known and harmless, the words under a redaction
    are neither, and a block that spans both must not ride out on the
    picture's words with the redaction's still in it.

    :param things: :func:`_covered_things`.
    :param member: The covered reading, with its ``exclusion``.
    :returns: The things that may uncover it.
    :rtype: list[dict]
    """
    picture = (member["exclusion"] or {}).get("reason") == opinion_ocr.PICTURE
    return [
        thing
        for thing in things
        if (opinion_ocr.PICTURE in thing.get("reasons", ())) == picture
    ]


def _uncover(
    text: str,
    marks: list[dict],
    things: list[dict],
    box: list[float] | None = None,
) -> tuple[str, list[dict], list[str]] | None:
    """Take what a box hid out of a reading the box covers in part.

    Every thing under the box must be found in the text, as a run of
    words under one of its readings (compared by :func:`compare_word`,
    the fold of the vote), and the text must keep a word. Else None,
    and the reading stays silent: a box that hid a thing nobody named
    may hide more, and no reader sees the text under a redaction. A
    run goes with the whitespace after it (before it at the end), and
    the marks move over the deletions (``markup.shift``).

    **A run that occurs twice is taken by place.** A sequence number
    above a caption can be a word of the caption too. The thing's box
    sits at some height of the reading's box, and the run nearest that
    height in the text is the hidden one: at the top, the first; at
    the bottom, the last. With no box the first unclaimed run is taken.

    :param text: The reading, as the engine wrote it.
    :param marks: Its marks.
    :param things: :func:`_covered_things`.
    :param box: The reading's box in points, for the place of a thing.
    :returns: ``(the text, its marks, the readings taken out)``, or
        None.
    :rtype: tuple[str, list[dict], list[str]] | None
    """
    words = [
        (match.start(), match.end(), compare_word(match.group()))
        for match in _WORD.finditer(text)
    ]
    keys = [key for _, _, key in words]
    taken: set[int] = set()
    removed: list[str] = []
    for thing in things:
        at = None
        place = thing.get("box_pt")
        if box and place and box[3] > box[1]:
            centre = (place[1] + place[3]) / 2
            at = min(1.0, max(0.0, (centre - box[1]) / (box[3] - box[1])))
        hit = None
        for reading in thing["readings"]:
            wanted = [key for key in map(compare_word, reading.split()) if key]
            if not wanted:
                continue
            runs = [
                range(start, start + len(wanted))
                for start in range(len(keys) - len(wanted) + 1)
                if keys[start : start + len(wanted)] == wanted
                and not any(
                    index in taken
                    for index in range(start, start + len(wanted))
                )
            ]
            if not runs:
                continue
            if at is None or len(runs) == 1:
                hit = runs[0]
            else:
                hit = min(
                    runs, key=lambda run: abs(run.start / len(keys) - at)
                )
            removed.append(reading)
            break
        if hit is None:
            return None
        taken.update(hit)
    if not taken or all(
        index in taken for index, (_, _, key) in enumerate(words) if key
    ):
        return None
    deleted: list[tuple[int, int]] = []
    for index in sorted(taken):
        start, end, _ = words[index]
        if index + 1 < len(words):
            deleted.append((start, words[index + 1][0]))
        else:
            deleted.append((words[index - 1][1] if index else start, end))
    gone: set[int] = set()
    for start, end in deleted:
        gone.update(range(start, end))
    kept = "".join(char for at, char in enumerate(text) if at not in gone)
    moved: list[dict] = []
    for mark in marks:
        for shifted in markup.shift(
            [markup.Mark(mark["start"], mark["end"], mark["kind"])], deleted
        ):
            moved.append({**mark, "start": shifted.start, "end": shifted.end})
    return kept, moved, removed


def _merge(
    members: list[dict],
    line_band: float,
    boundary: float | None,
    width: float,
    things: list[dict] = (),
    partials: list[dict] = (),
) -> dict:
    """Merge one engine's members of a group into one unit.

    **The members read in the order of the page**, columns included
    (:func:`reading_order`). One engine can read a page as one block
    while the other reads every paragraph of both columns, and those
    paragraphs are then the members of one group: ordered by line
    band alone they read across the gutter, left one, right one, left
    two, right two, and the vote turns that into a text no page has.

    :param members: The engine's units of the group.
    :param line_band: The height of one line band, in points.
    :param boundary: The column boundary of the page, or None.
    :param width: The page width, in points.
    :param things: What the other engines read under the boxes of the
        group (:func:`_covered_things`), for :func:`_uncover`.
    :param partials: What the other engines read only under part of a
        box (:func:`_partly_covered`): a member that holds the place of
        one is never uncovered, unless that one holds a thing the
        uncover takes out. Then it is another engine's reading of the
        same merged block, which uncovers the same way, and not a
        leftover beside the box like "Conn. 51".
    :returns: The merged unit.
    :rtype: dict
    """
    ordered = reading_order(members, line_band, boundary, width)
    # The verdict is per unit (``opinion_ocr.verdict``), so the reading
    # is the clean members alone: a member under a redaction, a mask
    # or the page number says nothing here, and the engine is silent
    # in the group when it has no other. A member a box covers in
    # part keeps what the box did not hide when the other engines say
    # what it hid (``_uncover``); a page-number unit is taken whole.
    kept: list[dict] = []
    out: list[dict] = []
    uncovered = 0
    for member in ordered:
        if not member["exclusion"]:
            kept.append(member)
            continue
        found = None
        under = _things_under(things, member) if things else []
        if (
            under
            and member["share"] < opinion_ocr.FULL_SHARE
            and not any(
                contained(unit["box_pt"], member["box_pt"]) >= OVERLAP
                and not any(
                    contained(thing["box_pt"], unit["box_pt"]) >= OVERLAP
                    for thing in under
                )
                for unit in partials
                if member.get("box_pt")
            )
        ):
            found = _uncover(
                member["text"],
                member.get("marks") or [],
                under,
                member["box_pt"],
            )
        if found is None:
            out.append(member)
            continue
        text, marks, removed = found
        kept.append(
            {**member, "text": text, "marks": marks, "exclusion": None}
        )
        # A count and never the words: a thing under a box is redacted
        # text, and the document goes to every reader's browser.
        uncovered += len(removed)
    texts: list[str] = []
    marks: list[dict] = []
    for member in kept:
        text = plain(member["text"])
        if not text:
            continue
        # The marks follow the text through the join (#404). ``plain``
        # changes no offset of a parsed text (the whitespace contract
        # of ``markup``), and a text it did shorten keeps its words
        # and loses its marks, never moves them.
        if len(text) == len(member["text"]):
            marks.extend(
                _shifted(
                    member.get("marks") or [], sum(len(t) + 1 for t in texts)
                )
            )
        texts.append(text)
    # The kind, the labels and the table are the kept members' too: a
    # silent engine has no say, and an excluded member of a reading
    # that goes on without it is a label of text that is not there.
    judged = kept or ordered
    kind = _kind_of(judged)
    excluded = out
    redacted = [
        m
        for m in excluded
        if (m["exclusion"] or {}).get("reason") == "redaction"
        and plain(m["text"])
    ]
    partial = [
        m
        for m in excluded
        if (m["exclusion"] or {}).get("reason") == "redaction"
        and m["share"] < opinion_ocr.FULL_SHARE
        # A speck an engine read as a character or two under the edge
        # of a box is no text a reader loses (218 A.3d: one mark in the
        # margin under the strip), and no card asks about it.
        and _letters(m["text"]) >= PARTIAL_MIN_LETTERS
    ]
    # The words a redaction of text took, for :func:`mark_run_ons`. A
    # margin box whites out the paper beside the print, and what an
    # engine read under one is no block of the text (a reading of an
    # empty half column, on a real volume).
    hidden = " ".join(
        plain(m["text"])
        for m in redacted
        if m["exclusion"].get("rect_type") != Redaction.MARGIN_TYPE
    )
    # Whether this engine read a word here that no exclusion covers.
    clean = any(plain(m["text"]) for m in kept)
    # A member a curated picture took although the box covers only
    # part of it: the words outside the box may be text (#463).
    picture_partial = any(
        (m["exclusion"] or {}).get("reason") == opinion_ocr.PICTURE
        and m["share"] < opinion_ocr.FULL_SHARE
        for m in excluded
    )
    return {
        "ids": [m["id"] for m in ordered],
        "types": [m["type"] for m in judged],
        # The box is the members' union, excluded ones included: the
        # group is the place the alignment found, and a human edit
        # lands on it by IoU (``land_edits``).
        "box_pt": _round_box(_union_box([m["box_pt"] for m in ordered])),
        "text": " ".join(texts),
        "marks": marks,
        "kind": kind,
        "table": (
            [row for m in judged if m.get("table") for row in m["table"]]
            if kind == markup.TABLE
            else None
        ),
        # The reading is out when the verdict took every word of it.
        "excluded": bool(excluded) and not clean,
        # The fold of the words the verdict took (``compare_text``),
        # for :func:`_dropped_alike`: a key and never the words.
        "hidden_key": compare_text(" ".join(plain(m["text"]) for m in out)),
        # Whether a redaction of text took words here, and how they
        # start and end, for :func:`mark_run_ons` (#718): flags and
        # never the words.
        "hidden_text": bool(hidden),
        "hidden_lower": opens_low(hidden),
        "hidden_open": ends_open(hidden),
        # Whether the neighbour's mask covers a member a redaction took
        # (``opinion_ocr.verdict``): the neighbour's text, not this
        # opinion's.
        "hidden_outside": any(
            (m["exclusion"] or {}).get("outside") for m in redacted
        ),
        "reason": (
            (excluded[0]["exclusion"] or {}).get("reason") if excluded else ""
        ),
        "partial": bool(partial),
        # Whether a box covers every reading of this engine here whole:
        # the vote of ``_partial_cover`` on the other side. A speck the
        # partial filter left out is neither, so it votes neither way.
        "whole": bool(redacted)
        and all(m["share"] >= opinion_ocr.FULL_SHARE for m in redacted),
        "picture_partial": picture_partial,
        # Whether the OCR glue deleted a bracket token of a member
        # (``removed``, #373). A drop of such a group writes no
        # ``PARTIAL_REDACTION`` card (#419).
        "bracket": any(m.get("bracket") for m in ordered),
        "clean": clean,
        # How many things under a box this reading lost (``_uncover``).
        # Never their words: they are the text under a redaction.
        "uncovered": uncovered,
    }


#: The least letters and digits of a reading a box covers in part for
#: the ``PARTIAL_REDACTION`` card to count it: fewer is a speck.
PARTIAL_MIN_LETTERS = 3

#: The least ``opinion_ocr.SCHEMA_VERSION`` of the engine documents
#: for :func:`mark_run_ons` to read an opinion (#718).
RUN_ON_GLUE = 10

#: The marks a block may end with and still run on (#718), beside a
#: letter: a comma, and the hyphen or dash of a word cut at the line.
RUN_ON_MARKS = ",-\u2010\u2011\u2013\u2014"


def opens_low(text: str) -> bool:
    """Return whether a text starts with a lower-case letter.

    The start of a block that goes on from another one (#718): a
    sentence, a heading and a numbered paragraph start otherwise.

    :param text: The text of a block.
    :returns: Whether its first character is a lower-case letter.
    :rtype: bool
    """
    return text.lstrip()[:1].islower()


def ends_open(text: str) -> bool:
    """Return whether a text stops inside a sentence.

    The end of a block that goes on in another one (#718): a letter, a
    comma, or the hyphen of a cut word. A block that ends in a full
    stop, a number, a bracket or a quotation mark is not read as open,
    so a citation or a heading at the foot of a column pairs with
    nothing.

    :param text: The text of a block.
    :returns: Whether its last character leaves the sentence open.
    :rtype: bool
    """
    last = text.rstrip()[-1:]
    return last.isalpha() or (bool(last) and last in RUN_ON_MARKS)


def _letters(text: str) -> int:
    """Return how many letters and digits ``text`` holds."""
    return sum(1 for char in text or "" if char.isalnum())


def _partial_cover(merged: dict[str, dict]) -> bool:
    """Return whether a box covers the group's place only in part.

    An engine whose reading a redaction covers in part says some of
    the place is outside the box; an engine whose reading a redaction
    covers whole says none of it is. The engines draw their boxes
    apart by a few points, so one box that sticks out past a redaction
    the others read inside it is the engine's geometry and not text
    the reader loses. The group is a partial cover when the engines
    that say so are at least as many as the ones that read it covered
    whole. Only the card follows the vote: the drop does not change.

    :param merged: ``{engine: its merged reading of the group}``.
    :returns: Whether the ``PARTIAL_REDACTION`` card counts the group.
    :rtype: bool
    """
    partial = sum(1 for unit in merged.values() if unit["partial"])
    whole = sum(
        1 for unit in merged.values() if unit["excluded"] and unit.get("whole")
    )
    return partial > 0 and partial >= whole


def _round_box(box: list[float]) -> list[float]:
    """Return a box rounded the way the viewer draws it."""
    return [round(value, 2) for value in box]


def _group(
    by_engine: dict[str, list[dict]],
    line_band: float,
    page_area: float,
    boundary: float | None,
    width: float,
) -> dict:
    """Build one group from the units of each engine in it.

    :param by_engine: ``{engine: its units of this group}``.
    :param line_band: The height of one line band, in points.
    :param page_area: The area of the page, in square points.
    :param boundary: The column boundary of the page, or None.
    :param width: The page width, in points.
    :returns: The group.
    :rtype: dict
    """
    merged = {
        engine: _merge(
            members,
            line_band,
            boundary,
            width,
            _covered_things(engine, by_engine),
            _partly_covered(engine, by_engine),
        )
        for engine, members in by_engine.items()
    }
    boxes = [unit["box_pt"] for unit in merged.values()]
    worst = round(
        min((iou(a, b) for a, b in combinations(boxes, 2)), default=1.0), 3
    )
    excluded = [unit for unit in merged.values() if unit["excluded"]]
    clean = [unit for unit in merged.values() if unit["clean"]]
    box = _round_box(_union_box(boxes))
    return {
        "engines": merged,
        "present": _ranked(merged),
        "box_pt": box,
        "page_scale": area(box) >= MAX_AREA * page_area,
        "alignment_iou": worst,
        "weak": len(boxes) > 1 and worst < WEAK_IOU,
        # The group goes when no engine read a clean word in it. The
        # redaction over one cell of a page-wide block is the daily
        # shape of it: the block is out, the cell is out, and the
        # other cells of the engine that drew them are the text, with
        # the block's engine silent in the group, which the vote
        # names. The whole group went before, body and all.
        "excluded": bool(excluded) and not clean,
        "reason": excluded[0]["reason"] if excluded else "",
        # A dropped group a box covered in part is text the reader
        # loses, and the ``PARTIAL_REDACTION`` card says so (#365),
        # unless more engines read the place covered whole.
        "partial": _partial_cover(merged),
        # A dropped group a picture covered in part: the
        # ``FIGURE_TO_CHECK`` card names it (#463).
        "picture_partial": any(
            unit.get("picture_partial") for unit in merged.values()
        ),
    }


def _attach_quiet(
    quiet: list[dict],
    groups: list[dict],
    line_band: float,
    page_area: float,
    boundary: float | None,
    width: float,
) -> None:
    """Put each unit that reads nothing beside the group it covers.

    A unit with no reading never links, so it cannot chain a page. It
    is still a fact: one engine drew a box where another read the
    text, and ``resolve`` reports it in ``silent``. Each such unit goes
    to the one group it covers most, so a picture box over eight
    paragraphs is one mark and not eight. A unit that covers no group
    becomes a group of its own, which carries no text and is dropped.

    :param quiet: The units whose reading is empty.
    :param groups: The groups of the speaking units; changed in place.
    :param line_band: The height of one line band, in points.
    :param page_area: The area of the page, in square points.
    :param boundary: The column boundary of the page, or None.
    :param width: The page width, in points.
    :return: None.
    """
    attached: dict[int, dict[str, list[dict]]] = {}
    for unit in quiet:
        best, share = None, 0.0
        for index, group in enumerate(groups):
            if unit["engine"] in group["engines"]:
                continue
            covered = contained(unit["box_pt"], group["box_pt"])
            if covered > share:
                best, share = index, covered
        if best is None or share < OVERLAP:
            groups.append(
                _group(
                    {unit["engine"]: [unit]},
                    line_band,
                    page_area,
                    boundary,
                    width,
                )
            )
            continue
        attached.setdefault(best, {}).setdefault(unit["engine"], []).append(
            unit
        )
    for index, by_engine in attached.items():
        for engine, members in by_engine.items():
            # The box and the exclusion of the group stay the ones the
            # engines that read gave it: a silent box must not grow the
            # group, and a redaction over an empty box must not take
            # away text another engine read under its own verdict.
            groups[index]["engines"][engine] = _merge(
                members, line_band, boundary, width
            )
        groups[index]["present"] = _ranked(groups[index]["engines"])


def _across_the_zone(
    a: dict, b: dict, units: list[dict], zones: list[list[float]]
) -> bool:
    """Say whether a footnote unit and a block over the body must not
    link.

    :func:`section` puts a group whole on one side of the footnote
    zone, by the share of the group's box inside it, so a block that
    spans a column's body and its footnotes takes the footnotes with
    it into the body, and the page has none; and a footnote merged
    into a block of the body that a mask excludes is dropped with it,
    the first half of a footnote of 178 F.4th 66. The two sides are
    read by :data:`FOOTNOTE_SHARE`, the rule of :func:`section`. The
    guard holds only against a block that also holds a body unit of
    another engine: two readings of one footnote that the zone's edge
    cuts differently still link, or the footnote would be written
    twice.

    :param a: One unit.
    :param b: A unit of another engine that overlaps it.
    :param units: Every speaking unit of the page.
    :param zones: The page's footnote zones, in points.
    :returns: Whether the two must not link.
    :rtype: bool
    """
    if not zones:
        return False
    a_in = zone_share(a["box_pt"], zones) >= FOOTNOTE_SHARE
    b_in = zone_share(b["box_pt"], zones) >= FOOTNOTE_SHARE
    if a_in == b_in:
        return False
    out = b if a_in else a
    out_box = out["box_pt"]
    return any(
        unit is not out
        and unit["engine"] != out["engine"]
        and area(unit["box_pt"]) < area(out_box)
        and zone_share(unit["box_pt"], zones) < FOOTNOTE_SHARE
        and contained(unit["box_pt"], out_box) >= OVERLAP
        for unit in units
    )


def align_page(
    units: list[dict],
    width: float,
    height: float,
    zones: list[list[float]] = (),
) -> list[dict]:
    """Return the aligned groups of one page, unordered.

    **A unit that reads nothing does not link.** The guard exists so
    that a box covering many others cannot chain the page into one
    group, and that is a picture box, which reads nothing. A big unit
    that **does** read is the text of what it covers, and it must link
    or the page is written twice. So the rule reads the presence of a
    reading and never its content: what the engines wrote still
    decides nothing about what merges. :func:`plain` is the one rule
    for "this unit reads nothing": the parse of the OCR glue leaves a
    picture box of Mistral an empty text (#404), and a document older
    than the parse had its placeholder taken off in :func:`_units_of`.

    **A unit that holds a unit of its own engine and bridges groups of
    the other engines does not link** and is silent too
    (:func:`_containers`, #451): it reads, but its box is not where its
    text lies, and it would chain the page.

    **A unit inside the footnote zone does not link to a block over
    the body** that also holds a body unit of another engine
    (:func:`_across_the_zone`): the group would go whole to one
    section, and the footnote with it.

    :param units: Every engine's units of the page, each with
        ``engine``, ``id``, ``box_pt``, ``text``, ``type``,
        ``exclusion`` and ``share``.
    :param width: The page width, in points.
    :param height: The page height, in points.
    :param zones: The page's footnote zones, in points.
    :returns: The groups, each with ``engines``, ``present``,
        ``box_pt``, ``page_scale``, ``alignment_iou``, ``weak`` and the
        exclusion of its members.
    :rtype: list[dict]
    """
    line_band = LINE_BAND * height
    page_area = width * height
    # The columns of the page, off the units and not off the groups: a
    # group can span the gutter, and the members inside it read by
    # column like everything else (:func:`reading_order`).
    boundary = column_boundary(units, width, height)
    speaking, quiet, pictures = [], [], []
    for unit in units:
        if unit.get("kind") == markup.FIGURE:
            # A picture links with the pictures alone (#463), so it
            # never takes the text around it into its group.
            pictures.append(unit)
            continue
        # :func:`plain` and never ``compare_text``: a lone heading
        # mark is text to a comparison and no reading. A box that
        # reads nothing must not link, whatever it wrote in place of
        # the reading.
        (speaking if plain(unit["text"]) else quiet).append(unit)
    containers = {id(unit) for unit in _containers(speaking)}
    quiet.extend(_silenced(u) for u in speaking if id(u) in containers)
    speaking = [u for u in speaking if id(u) not in containers]

    union = _link(speaking, zones)

    buckets: dict[int, list[int]] = {}
    for index in range(len(speaking)):
        buckets.setdefault(union.find(index), []).append(index)

    groups = []
    for indices in buckets.values():
        by_engine: dict[str, list[dict]] = {}
        for index in indices:
            by_engine.setdefault(speaking[index]["engine"], []).append(
                speaking[index]
            )
        groups.append(_group(by_engine, line_band, page_area, boundary, width))
    _attach_quiet(quiet, groups, line_band, page_area, boundary, width)
    return groups + _figure_groups(
        pictures, line_band, page_area, boundary, width
    )


def _figure_groups(
    pictures: list[dict],
    line_band: float,
    page_area: float,
    boundary: float | None,
    width: float,
) -> list[dict]:
    """Return the picture groups of one page (#463).

    The engines' picture boxes link by the rule of the text,
    :data:`OVERLAP` of the smaller box, and never with a text unit: a
    picture reads nothing, and a box that reads nothing must not chain
    the text of a page. The group is flagged ``figure``; its box is the
    union of the engines' boxes, the rule of every group. A box that
    would join two pictures the other engines drew apart is left out
    (:func:`_picture_bridges`), or the union cuts them as one.

    :param pictures: The units of the ``figure`` kind.
    :param line_band: The height of one line band, in points.
    :param page_area: The area of the page, in square points.
    :param boundary: The column boundary of the page, or None.
    :param width: The page width, in points.
    :returns: The groups.
    :rtype: list[dict]
    """
    bridges = {id(unit) for unit in _picture_bridges(pictures)}
    pictures = [unit for unit in pictures if id(unit) not in bridges]
    union = _link_pictures(pictures)
    buckets: dict[int, list[int]] = {}
    for index in range(len(pictures)):
        buckets.setdefault(union.find(index), []).append(index)
    groups = []
    for indices in buckets.values():
        by_engine: dict[str, list[dict]] = {}
        for index in indices:
            by_engine.setdefault(pictures[index]["engine"], []).append(
                pictures[index]
            )
        group = _group(by_engine, line_band, page_area, boundary, width)
        group["figure"] = True
        groups.append(group)
    return groups


def _link_pictures(pictures: list[dict]) -> _Union:
    """Return the links of the picture units of a page (#463).

    Two boxes of different engines link when the intersection covers
    :data:`OVERLAP` of the smaller box, the rule of the text.

    :param pictures: The units of the ``figure`` kind.
    :returns: The union-find over ``pictures``, by index.
    :rtype: _Union
    """
    union = _Union(len(pictures))
    for left, right in combinations(range(len(pictures)), 2):
        if pictures[left]["engine"] == pictures[right]["engine"]:
            continue
        share = contained(pictures[left]["box_pt"], pictures[right]["box_pt"])
        if share >= OVERLAP:
            union.join(left, right)
    return union


def _picture_bridges(pictures: list[dict]) -> list[dict]:
    """Return the picture boxes that join pictures drawn apart (#463).

    One engine draws one box over two photographs side by side where
    the others draw one box each: linked, the four boxes are one
    group, and the union of their boxes is one cut of both. Each box
    is judged with the others in place: it is a bridge when the boxes
    of the other engines it links fall into two groups or more without
    it. So a box is left out only where another engine still draws
    the pictures apart, and two engines that drew one box over both
    keep one picture.

    A bridge reads nothing, so leaving it out loses no text: the
    picture group of each part names the engines that drew it.

    :param pictures: The units of the ``figure`` kind.
    :returns: The bridges, in the order of ``pictures``.
    :rtype: list[dict]
    """
    bridges = []
    for unit in pictures:
        rest = [other for other in pictures if other is not unit]
        union = _link_pictures(rest)
        joined = {
            union.find(index)
            for index, other in enumerate(rest)
            if other["engine"] != unit["engine"]
            and contained(unit["box_pt"], other["box_pt"]) >= OVERLAP
        }
        if len(joined) >= 2:
            bridges.append(unit)
    return bridges


def _link(speaking: list[dict], zones: list[list[float]] = ()) -> _Union:
    """Return the links of the units of a page that read something.

    Two units of different engines link when the intersection covers
    :data:`OVERLAP` of the smaller box, unless the footnote zone holds
    them apart (:func:`_across_the_zone`).

    :param speaking: The units of the page that read something.
    :param zones: The page's footnote zones, in points.
    :returns: The union-find over ``speaking``, by index.
    :rtype: _Union
    """
    union = _Union(len(speaking))
    for left, right in combinations(range(len(speaking)), 2):
        a, b = speaking[left], speaking[right]
        if a["engine"] == b["engine"]:
            continue
        if contained(a["box_pt"], b["box_pt"]) < OVERLAP:
            continue
        if _across_the_zone(a, b, speaking, zones):
            continue
        union.join(left, right)
    return union


def _containers(speaking: list[dict]) -> list[dict]:
    """Return the units whose box would chain the page (#451).

    A container is a unit whose box holds :data:`OVERLAP` of a smaller
    unit of its own engine. An engine's blocks tile the page, so such
    a box is not the place of its text: Surya draws a list group from
    its first item to the last line of a footnote that runs into the
    next column. The bigger box of the pair is the container; two
    boxes of one size are two readings of one block and stay.

    **It is held out only when it bridges**: the units of the other
    engines it would link fall into two groups or more when it is
    left out. A container over one group links as any big block does,
    and a container no other engine read is the only reading of its
    place, which held out would vanish with no card.

    :param speaking: The units of the page that read something.
    :returns: The containers that bridge, in the order of ``speaking``.
    :rtype: list[dict]
    """
    nested = [
        unit
        for unit in speaking
        if any(
            other is not unit
            and other["engine"] == unit["engine"]
            and area(other["box_pt"]) < area(unit["box_pt"])
            and contained(unit["box_pt"], other["box_pt"]) >= OVERLAP
            for other in speaking
        )
    ]
    if not nested:
        return []
    held = {id(unit) for unit in nested}
    rest = [unit for unit in speaking if id(unit) not in held]
    union = _link(rest)
    return [
        unit
        for unit in nested
        if len(
            {
                union.find(index)
                for index, other in enumerate(rest)
                if other["engine"] != unit["engine"]
                and contained(unit["box_pt"], other["box_pt"]) >= OVERLAP
            }
        )
        >= 2
    ]


def _silenced(unit: dict) -> dict:
    """Return a copy of a container that reads nothing.

    Its reading has no place on the page, so it votes in no group: the
    group it covers most names its engine in ``silent``, and the
    groups the others read stay apart. The copy keeps the ``id``, so
    the group still says which block of the engine it was, and drops
    the verdict and the bracket flag of the OCR glue with the text,
    because a drop counts them over every member
    (``PARTIAL_REDACTION``, ``partial_bracket``) and this one kept no
    word.
    """
    return {
        **unit,
        "text": "",
        "marks": [],
        "exclusion": None,
        "share": 0.0,
        "bracket": False,
    }


def _ranked(engines) -> list[str]:
    """Return the engine names in the order the ensemble votes."""
    order = list(opinion_ocr.ENGINES)
    return sorted(engines, key=lambda name: _rank(name, order))


def _rank(name: str, order: list[str]) -> int:
    """Return one engine's place in the vote."""
    return order.index(name) if name in order else len(order)


# ---------------------------------------------------------------------------
# The reading order
# ---------------------------------------------------------------------------


def line_sort(boxes: list[dict], line_band: float) -> list[dict]:
    """Return boxes top to bottom, left to right inside a line band.

    Used for the head and the foot bands, and for the members of one
    group, where there are no columns to reason about.

    :param boxes: Dicts with ``box_pt``.
    :param line_band: The height of one band, in points.
    :returns: The boxes, ordered.
    :rtype: list[dict]
    """
    band = line_band if line_band > 0 else 1.0
    return sorted(
        boxes,
        key=lambda b: (round(b["box_pt"][1] / band), b["box_pt"][0]),
    )


def reading_order(
    boxes: list[dict], line_band: float, boundary: float | None, width: float
) -> list[dict]:
    """Return boxes in the reading order of one page's body.

    **The one rule**, and both levels call it: :func:`place` orders
    the groups of a page, and :func:`_merge` orders the members of one
    engine inside a group. A group can span the gutter, so the members
    inside it need the columns as much as the groups do.

    The left column reads before the right one, and a box that
    straddles the boundary is full width: it reads where it sits and
    the order restarts below it.

    :param boxes: Dicts with ``box_pt``.
    :param line_band: The height of one band, in points.
    :param boundary: The column boundary, or None for one column.
    :param width: The page width, in points.
    :returns: The boxes, ordered.
    :rtype: list[dict]
    """
    if boundary is None:
        return line_sort(boxes, line_band)
    band = line_band if line_band > 0 else 1.0
    separators = sorted(
        (b for b in boxes if _straddles(b["box_pt"], boundary, width)),
        key=lambda b: b["box_pt"][1],
    )
    rest = [b for b in boxes if not _straddles(b["box_pt"], boundary, width)]
    ordered: list[dict] = []
    top = -1.0
    for separator in [*separators, None]:
        cut = separator["box_pt"][1] if separator is not None else float("inf")
        segment = [b for b in rest if top <= b["box_pt"][1] < cut]
        segment.sort(
            key=lambda b: (
                _side(b["box_pt"], boundary),
                round(b["box_pt"][1] / band),
                b["box_pt"][0],
            )
        )
        ordered += segment
        if separator is not None:
            ordered.append(separator)
        top = cut
    return ordered


def _split_bands(
    groups: list[dict], height: float
) -> tuple[list[dict], list[dict], list[dict]]:
    """Return the head, the body and the foot of one page."""
    head, body, foot = [], [], []
    for group in groups:
        if group["box_pt"][3] < TOP_BAND * height:
            head.append(group)
        elif group["box_pt"][1] > BOTTOM_BAND * height:
            foot.append(group)
        else:
            body.append(group)
    return head, body, foot


def column_boundary(
    boxes: list[dict], width: float, height: float
) -> float | None:
    """Return the x that separates the two columns, or None.

    Only the body boxes vote: a running head and a footer straddle the
    gutter and would hide it. A body box across the middle of the text
    block does not vote either (#463): a picture or a centered line is
    on both sides. The boundary is the right cluster's first
    edge less a pad, not the middle of the gap, because the left
    column's text runs up to the gutter.

    The caller decides which boxes it asks about: :func:`align_page`
    asks about the units, which is every edge the page has, and
    :func:`place` about the groups it is placing.

    :param boxes: Dicts with ``box_pt``: the units, or the groups.
    :param width: The page width, in points.
    :param height: The page height, in points.
    :returns: The boundary, or None for one column.
    :rtype: float | None
    """
    _, body, _ = _split_bands(boxes, height)
    # A box across the middle of the text is no column's (#463): a
    # picture or a centered line sits on both sides, and its left edge
    # would split the left column from its own text. The middle of the
    # text and not of the page: a scan of a bound book sets the text
    # off the page's middle, and a column must not cross it there. The
    # text block is the extent of the wide boxes alone: a narrow box in
    # the margin (a stamp, a blot, a library label) would move the
    # middle past the gutter, and the right column would straddle it.
    # A box wholly outside that extent is no column's either: its left
    # edge would open the widest gap of the page.
    wide = [
        b
        for b in body
        if b["box_pt"][2] - b["box_pt"][0] >= EXTENT_WIDTH * width
    ] or body
    if wide:
        left = min(b["box_pt"][0] for b in wide)
        right = max(b["box_pt"][2] for b in wide)
    else:
        left, right = 0.0, width
    middle = (left + right) / 2
    edges = sorted(
        box["box_pt"][0]
        for box in body
        if not _straddles(box["box_pt"], middle, width)
        and box["box_pt"][0] < right
        and box["box_pt"][2] > left
    )
    if len(edges) < MIN_BODY_BOXES:
        return None
    gap, right_edge = 0.0, None
    for left, right in zip(edges, edges[1:]):
        if right - left > gap:
            gap, right_edge = right - left, right
    if right_edge is None or gap < COLUMN_GAP * width:
        return None
    boundary = right_edge - EDGE_PAD * width
    if not MIN_BOUNDARY * width < boundary < MAX_BOUNDARY * width:
        return None
    if sum(1 for edge in edges if edge < boundary) < 2:
        return None
    if sum(1 for edge in edges if edge >= boundary) < 2:
        return None
    return boundary


def _straddles(box: list[float], boundary: float, width: float) -> bool:
    """Return whether a box crosses the boundary on both sides."""
    return (
        box[0] < boundary - STRADDLE_L * width
        and box[2] > boundary + STRADDLE_R * width
    )


def _side(box: list[float], boundary: float) -> str:
    """Return which column a box belongs to."""
    return "L" if (box[0] + box[2]) / 2 < boundary else "R"


#: "No boundary was passed": :func:`place` reads it off the groups.
_PAGE_BOUNDARY = object()


def place(
    groups: list[dict],
    width: float,
    height: float,
    boundary=_PAGE_BOUNDARY,
) -> list[dict]:
    """Return the groups in reading order, each stamped.

    Every group is placed, the dropped ones included, because the
    column boundary is read off the boxes of the page and a page whose
    redacted blocks were taken out first would lose it.

    :param groups: The groups of one page, or of one section of it.
    :param width: The page width, in points.
    :param height: The page height, in points.
    :param boundary: The column boundary of the page, or None for one
        column. Left out, it is read off ``groups``. :func:`build_page`
        passes the boundary of the whole page (#399), read before the
        footnotes were taken out, so the body splits at the gutter the
        whole page shows.
    :returns: New dicts, with ``band`` and ``column``.
    :rtype: list[dict]
    """
    head, body, foot = _split_bands(groups, height)
    if boundary is _PAGE_BOUNDARY:
        boundary = column_boundary(groups, width, height)
    line_band = LINE_BAND * height

    ordered = [
        {
            **group,
            "band": "body",
            "column": (
                None
                if boundary is None
                or _straddles(group["box_pt"], boundary, width)
                else _side(group["box_pt"], boundary)
            ),
        }
        for group in reading_order(body, line_band, boundary, width)
    ]

    return (
        [
            {**group, "band": "head", "column": None}
            for group in line_sort(head, line_band)
        ]
        + ordered
        + [
            {**group, "band": "foot", "column": None}
            for group in line_sort(foot, line_band)
        ]
    )


def place_footnotes(
    groups: list[dict],
    width: float,
    height: float,
    boundary: float | None,
) -> list[dict]:
    """Return the footnote groups in reading order, each stamped.

    No band split (#399): the head and the foot bands of :func:`place`
    are the running head and the running foot, facts of the body, and
    a footnote section has neither. Split by band, the last line of a
    left footnote falls into the foot band and reads after every right
    footnote, with no column. So every footnote group is ordered by
    :func:`reading_order` alone, with the boundary of the whole page,
    because two footnotes cannot find a gutter of their own.

    :param groups: The footnote groups of one page.
    :param width: The page width, in points.
    :param height: The page height, in points.
    :param boundary: The column boundary of the page, or None.
    :returns: New dicts, with ``band`` (always ``footnotes``) and
        ``column``.
    :rtype: list[dict]
    """
    return [
        {
            **group,
            "band": FOOTNOTES,
            "column": (
                None
                if boundary is None
                or _straddles(group["box_pt"], boundary, width)
                else _side(group["box_pt"], boundary)
            ),
        }
        for group in reading_order(groups, LINE_BAND * height, boundary, width)
    ]


# ---------------------------------------------------------------------------
# The section
# ---------------------------------------------------------------------------


def zone_share(box: list[float], zones: list[list[float]]) -> float:
    """Return the largest share of ``box`` one zone covers.

    The maximum over the zones and not the sum, the rule of
    ``opinion_ocr.covered_share``.

    :param box: ``[x0, y0, x1, y1]`` in points.
    :param zones: The zones, in the same space.
    :returns: The share, 0 for a box with no area.
    :rtype: float
    """
    size = area(box)
    if size <= 0:
        return 0.0
    return max(
        (opinion_ocr.intersection(box, zone) / size for zone in zones),
        default=0.0,
    )


def _labelled_footnote(engine: str, unit: dict) -> bool:
    """Return whether one engine called every member of its reading a
    footnote.

    A silent engine's label counts for nothing: it read no word here,
    so it says nothing about what the words are. A merged unit of
    mixed labels (a footnote cell glued to a body cell) is not
    labelled either.

    :param engine: The engine's name.
    :param unit: Its merged unit of the group (:func:`_merge`).
    :returns: Whether it is labelled.
    :rtype: bool
    """
    if not plain(unit.get("text")):
        return False
    spec = opinion_ocr.ENGINES.get(engine)
    types = unit.get("types") or []
    return bool(spec and types) and all(
        kind in spec.footnote_types for kind in types
    )


def section(group: dict, zones: list[list[float]]) -> tuple[str, bool]:
    """Return which section one aligned group takes, and whether an
    engine doubts it.

    **The one rule** (#399), over the aligned group and never a unit:
    a group goes whole to one section, the rule of the exclusion. The
    zone alone decides. The engines' footnote labels are exact and
    rare (``opinion_ocr.EngineSpec.footnote_types``), so they never
    move a group: a body-labelled group under the zone is the daily
    shape, three zone pages in four, and raises nothing. A
    footnote-labelled group outside every zone is a detection the
    model missed, and that is the doubt the ``FOOTNOTE_UNSURE`` card
    counts.

    :param group: One group of :func:`align_page`.
    :param zones: The page's footnote zones, in points.
    :returns: ``(BODY or FOOTNOTES, whether an engine labelled a
        footnote outside the zone)``.
    :rtype: tuple[str, bool]
    """
    in_zone = (
        bool(zones) and zone_share(group["box_pt"], zones) >= FOOTNOTE_SHARE
    )
    labelled = any(
        _labelled_footnote(name, unit)
        for name, unit in group["engines"].items()
    )
    return (FOOTNOTES if in_zone else BODY), (labelled and not in_zone)


def _footnote_labellers(group: dict) -> list[str]:
    """Return the engines that labelled one group a footnote, ranked."""
    return _ranked(
        name
        for name, unit in group["engines"].items()
        if _labelled_footnote(name, unit)
    )


def quoted(group: dict, zones: list[list[float]]) -> bool:
    """Return whether one aligned group is in a blockquote (#411).

    **The one rule**, over the aligned group and never a unit, the rule
    of :func:`section`: the zone alone decides, and a group goes whole.
    A footnote group is never quoted, because the tagger reads the body
    text alone (#399), so :func:`section` decides first.

    :param group: One group of :func:`align_page`, with its
        ``section``.
    :param zones: The page's blockquote zones, in points.
    :returns: Whether it is quoted.
    :rtype: bool
    """
    return (
        group.get("section", BODY) == BODY
        and bool(zones)
        and zone_share(group["box_pt"], zones) >= BLOCKQUOTE_SHARE
    )


def list_readers(group: dict) -> list[str]:
    """Return the engines that read one group as a list item, ranked
    (#411).

    Each engine's own reading, the ``kind`` of its merged unit
    (:func:`_merge`), and never the majority ``kind`` of the group: the
    card asks how many engines saw a list, and with two engines a
    majority is both. A silent engine read no word, so it says nothing.

    :param group: One group of :func:`align_page`.
    :returns: The engine names.
    :rtype: list[str]
    """
    return _ranked(
        name
        for name, unit in group["engines"].items()
        if plain(unit.get("text")) and unit.get("kind") == markup.LIST_ITEM
    )


def syllabus_start(group: dict, zones: list[list[float]]) -> bool:
    """Return whether one aligned group opens a syllabus (#518).

    **The one rule**, the shape of :func:`quoted`: a body group the
    syllabus zone covers :data:`SYLLABUS_SHARE` of. The build stamps
    the first kept group of each zone in the order the page is written
    and no other (:func:`_take_zone`), so a box taller than the heading
    line opens one run, and a dropped block under it takes no stamp.
    The zone is the
    ``SYLLABUS`` detection of the run, the model's box over the
    heading line that opens a syllabus, or a curator's own box in
    review 2, so the stamp says where a syllabus starts and nothing
    about where it ends: the final XML reads the extent off the
    tagger's spans (``casebody.syllabus_range``). A footnote is never
    a syllabus, so a group in the footnotes is not stamped.

    :param group: One group of :func:`align_page`, with its
        ``section`` set.
    :param zones: The page's syllabus zones, in points.
    :rtype: bool
    """
    return (
        group.get("section", BODY) == BODY
        and bool(zones)
        and zone_share(group["box_pt"], zones) >= SYLLABUS_SHARE
    )


def _take_zone(group: dict, open_zones: list[list[float]]) -> bool:
    """Stamp one kept group with the first open syllabus zone it opens,
    and close that zone. The zones are taken in the order the page is
    written, one group each."""
    for zone in open_zones:
        if syllabus_start(group, [zone]):
            open_zones.remove(zone)
            return True
    return False


def syllabus_doubts(
    groups: list[dict], zones: list[list[float]]
) -> list[dict]:
    """Return each place the two syllabus signals disagree (#518).

    **The one rule** of the ``SYLLABUS_UNSURE`` card. A stamped group
    whose words are no syllabus heading (``casebody.is_syllabus_heading``)
    is a ``box`` doubt: the model, or a curator, drew the box on other
    text, and the final XML opens the syllabus there. A zone with no
    stamped group under it is a ``box`` doubt with no text. A body
    heading whose words are a syllabus heading and that carries no
    stamp is a ``heading`` doubt: the model drew no box, and the final
    XML opens the syllabus at the words alone. A box on a heading with
    the words is the clean case and no doubt.

    :param groups: The page's kept groups (the document's entries).
    :param zones: The page's syllabus zones, in points.
    :returns: ``[{"doubt": "box" | "heading", "text": the block's
        first words}, ...]``, in reading order.
    :rtype: list[dict]
    """
    doubts = []
    stamped = [g for g in groups if g.get("syllabus_start")]
    for group in stamped:
        if not casebody.is_syllabus_heading(group.get("text")):
            doubts.append({"doubt": "box", "text": _first_words(group)})
    for zone in zones:
        # Each zone on its own: a page two cases share can hold two.
        if not any(
            zone_share(group["box_pt"], [zone]) >= SYLLABUS_SHARE
            for group in stamped
        ):
            doubts.append({"doubt": "box", "text": ""})
    for group in groups:
        if (
            group.get("section", BODY) == BODY
            and group.get("kind") == markup.HEADING
            and not group.get("syllabus_start")
            and casebody.is_syllabus_heading(group.get("text"))
        ):
            doubts.append({"doubt": "heading", "text": _first_words(group)})
    return doubts


def _first_words(group: dict, limit: int = 8) -> str:
    """Return the first words of a group's text."""
    words = (group.get("text") or "").split()
    return " ".join(words[:limit]) + (" ..." if len(words) > limit else "")


def blockquote_runs(groups: list[dict]) -> list[dict]:
    """Return the blockquotes of one page, one per run of quoted groups
    (#411).

    A run is the quoted groups of the body that follow each other in
    reading order. A body group that is not quoted ends it, and so
    does one that was dropped: a redacted paragraph between two quotes
    is not in the text, but it is not in a quote either, and the two
    quotes stay two. A dropped group that is quoted (a redacted name
    inside a quote) does not end it. So a quote of two paragraphs, or
    one that goes on at the top of the right column, is one
    blockquote. The offsets are those of the page's ``text``: the
    ``start`` of the first group and the ``end`` of the last, so a run
    holds the paragraph gaps between its groups.

    A group with a ``quote_span`` (#419) quotes part of its text: the
    run starts at the span, or goes on from the quote before when the
    span starts the text, and ends at the span, or stays open for the
    next quoted group when the span ends the text.

    :param groups: The groups of one page, in reading order: the
        groups of the document, and a ``{"dropped": True, "section",
        "blockquote"}`` entry in the place of each dropped group.
    :returns: ``[{start, end, groups, list_groups}]``: the ids of the
        groups, and of those :data:`LIST_READERS` engines read as a
        list.
    :rtype: list[dict]
    """
    runs: list[dict] = []
    open_run = None
    for group in groups:
        span = group.get("quote_span")
        if span is not None and not group.get("dropped"):
            first, last = span
            if open_run is None or first > 0:
                open_run = {
                    "start": group["start"] + first,
                    "end": group["start"] + last,
                    "groups": [],
                    "list_groups": [],
                }
                runs.append(open_run)
            open_run["end"] = group["start"] + last
            open_run["groups"].append(group["id"])
            if len(group.get("list_by") or []) >= LIST_READERS:
                open_run["list_groups"].append(group["id"])
            if last < group["end"] - group["start"]:
                open_run = None
            continue
        if (group.get("section") or BODY) != BODY or not group.get(
            "blockquote"
        ):
            open_run = None
            continue
        if group.get("dropped"):
            continue
        if open_run is None:
            open_run = {
                "start": group["start"],
                "end": group["end"],
                "groups": [],
                "list_groups": [],
            }
            runs.append(open_run)
        open_run["end"] = group["end"]
        open_run["groups"].append(group["id"])
        if len(group.get("list_by") or []) >= LIST_READERS:
            open_run["list_groups"].append(group["id"])
    return runs


def list_runs(groups: list[dict]) -> list[dict]:
    """Return the lists of one page, one per run of list groups (#428).

    A run is the list item groups of the body that follow each other in
    reading order, the rule of :func:`blockquote_runs`: a group of
    another kind ends it, and so does a dropped one, unless the drop is
    a list item too (a redacted item). A change of the blockquote flag
    ends it, so a list never crosses the edge of a quote, and so does a
    change of type. A group a curator quoted in part (``quote_span``,
    #419) is in no run and ends the one before it: its quote opens
    inside the group, and a list over it would close inside the quote.
    A group that starts no item (``list`` None) goes on with the run it
    follows, and a run in which no group starts an item is no list:
    with two engines, dots.mocr's ``List-item`` on a headnote wins the
    kind on the tie and starts no item. The footnotes hold no list:
    :func:`build_page` takes the items off every group outside a run.

    :param groups: The groups of one page, in reading order, with a
        ``{"dropped": True, "section", "blockquote", "kind"}`` entry in
        the place of each dropped group.
    :returns: ``[{start, end, type, groups}]``, the offsets of the
        page's ``text``.
    :rtype: list[dict]
    """
    runs: list[dict] = []
    open_run = None
    for group in groups:
        if (
            (group.get("section") or BODY) != BODY
            or group.get("kind") != markup.LIST_ITEM
            or (
                group.get("quote_span") is not None
                and not group.get("dropped")
            )
        ):
            open_run = None
            continue
        quoted_here = bool(group.get("blockquote"))
        if open_run is not None and open_run["quoted"] != quoted_here:
            open_run = None
        if group.get("dropped"):
            continue
        kind = group.get("list")
        if (
            open_run is not None
            and kind
            and open_run["type"]
            not in (
                None,
                kind,
            )
        ):
            open_run = None
        if open_run is None:
            open_run = {
                "start": group["start"],
                "end": group["end"],
                "type": kind,
                "groups": [],
                "quoted": quoted_here,
            }
            runs.append(open_run)
        open_run["end"] = group["end"]
        open_run["groups"].append(group["id"])
        open_run["type"] = open_run["type"] or kind
    kept = []
    for run in runs:
        if run["type"] is None:
            # No group of the run starts an item: no list.
            continue
        del run["quoted"]
        kept.append(run)
    return kept


def _outside_lists(groups: list[dict], runs: list[dict]) -> None:
    """Take the items off every group no list run holds (#428).

    A footnote, a part-quoted group and a group of a run with no item
    would otherwise carry ``li`` marks with no ``ul`` or ``ol`` around
    them, in ``OpinionText.marks`` and in the approved text alike.
    """
    held = {gid for run in runs for gid in run["groups"]}
    for group in groups:
        if group["id"] in held:
            continue
        group["list"] = None
        group["marks"] = [
            mark for mark in group["marks"] if mark["kind"] != markup.ITEM
        ]


def _zones_of(pages: dict[str, dict], name: str) -> list[list[float]]:
    """Return one kind of zone of one page, off the first engine page
    that carries it.

    Every engine's page carries the same zones: the glue writes the
    page's fact on each of them, the rule of ``frame``.

    :param pages: ``{engine: the page}``.
    :param name: The zone, a key of ``opinion_ocr.ZONES``.
    :returns: The zones, in points.
    :rtype: list[list[float]]
    """
    for page in pages.values():
        zones = (page.get("zones") or {}).get(name) or []
        boxes = [box for box in map(opinion_ocr.as_box, zones) if box]
        if boxes:
            return boxes
    return []


# ---------------------------------------------------------------------------
# The vote
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Carried:
    """One engine's reading of this word, held at an earlier position.

    The engines vote word by word over the base engine's reading, and
    one engine's reading of two base words is one word of its own.
    :func:`_candidates` records that reading at the first position of
    the span it covers, and marks the rest of the span with this
    (#391).

    **The vote of this engine here follows what won at the head.** The
    winning reading at the head holds this word already, so this
    engine votes to drop the base's own word: to keep it would write
    the tail of the span twice. The head went another way, so the
    reading of this word is not in the answer at all, and this engine
    does not vote: to count it as an empty reading would let two
    engines that only joined two words delete one of them.

    :param head: The base position that holds this engine's reading.
    :param key: The key of that reading, as the vote compares it.
    """

    head: int
    key: str


def _candidates(
    base: list[tuple[str, str]], other: list[tuple[str, str]]
) -> tuple[dict[int, list[tuple[str, str] | Carried]], dict[int, list[list]]]:
    """Return one engine's reading of each word of the base read.

    Both sides are ``(key, the word as it is shown)`` pairs, and the
    alignment runs over the keys alone (:func:`compare_word`): the
    engines must not vote about a quote mark.

    A substitution maps word for word when the two spans have the same
    length; else the whole span is that engine's reading of the base's
    first position, which keeps a two-against-one word split from
    dropping words in silence.

    **The rest of such a span is carried** (#391). :class:`Carried`
    is "this engine's reading of this word is recorded at another
    position", and ``("", "")`` is "this engine read nothing here".
    The two must never be one value. Two engines that join what the
    base split leave two positions behind, and an empty reading in
    both of them is a majority that deletes the base's word:
    ``¶ 235-236.`` against ``¶¶235–236.`` lost the number and nothing
    said so.

    :param base: The base engine's pairs.
    :param other: The other engine's pairs.
    :returns: ``({position: readings}, {position: inserted runs})``,
        where a reading is a pair, or a :class:`Carried`.
    :rtype: tuple[dict, dict]
    """
    at: dict[int, list[tuple[str, str] | Carried]] = {}
    inserted: dict[int, list[list]] = {}
    base_keys = [key for key, _ in base]
    other_keys = [key for key, _ in other]
    matcher = SequenceMatcher(None, base_keys, other_keys, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            # The engine's own spelling of the word it read as the
            # base's: one key, and the shown word may differ by a gap
            # the key folds (``_tidiest`` picks between them).
            for offset in range(i2 - i1):
                at.setdefault(i1 + offset, []).append(other[j1 + offset])
        elif tag == "replace":
            if i2 - i1 == j2 - j1:
                for offset in range(i2 - i1):
                    at.setdefault(i1 + offset, []).append(other[j1 + offset])
            else:
                span = other[j1:j2]
                joined = (
                    " ".join(key for key, _ in span),
                    join_words([word for _, word in span]),
                )
                at.setdefault(i1, []).append(joined)
                for index in range(i1 + 1, i2):
                    # The span is recorded above, and how this engine
                    # votes here follows what wins there (#391).
                    at.setdefault(index, []).append(
                        Carried(head=i1, key=joined[0])
                    )
        elif tag == "delete":
            # An engine that truly read nothing here. It votes, and a
            # majority of such votes drops the word.
            for index in range(i1, i2):
                at.setdefault(index, []).append(("", ""))
        elif tag == "insert":
            inserted.setdefault(i1, []).append(other[j1:j2])
    return at, inserted


def vote_words(
    base: list[tuple[str, str]], others: list[list[tuple[str, str]]]
) -> tuple[list[dict], int]:
    """Return the winning word at each position, as tokens.

    The vote runs over the keys and the answer carries the word as its
    engine wrote it. No markup: a token is ``{"text": word}``, and the
    viewer builds the nodes from it. Two flags say what the vote did
    with the word, and a token carries at most one of them:

    - ``"majority": True``: a majority settled it, and not every
      engine. The reader must be able to tell that word from one every
      engine read, because the panel above it says the group had no
      majority as a whole (#380).
    - ``"low_confidence": True``: a person must read it. Either no
      majority settled the word, and the base engine's own word is
      kept, or the base never read it and a tie of the engines that
      did put it in.
    - ``"inserted": True``, beside either flag: a word the base never
      read. Beside ``low_confidence`` it is a tie's word, a different
      fault from a word no majority settled, and the viewer must not
      name one of them for both (#380); beside ``majority`` a majority
      read it alike, and it is settled (#610).

    Every token carries ``position``, the base position it answers for,
    or the one an inserted run was put in before: the blocking review
    asks each engine what it read there (``blocking_review.open_words``
    over :func:`_candidates`), and a token answers for one position of
    the base read alone.

    A word the base engine did not read is put in when the engines that
    read it are a majority or a tie. A majority's word is ``majority``,
    settled as a word the base read otherwise is (#610); a tie's is
    marked and counted, a question for a person, and with two engines
    every difference is a tie. A word only a minority read is dropped,
    which is the reading of the majority.

    **A gap is a spot.** Where a run was dropped, what each engine read
    in the gap is a reading like a word's: the base's is nothing, and
    so is that of an engine with no run there. Two alike against one is
    ``"gap": "warning"`` on the word after the gap, the star-page
    number one engine read; no two alike is ``"gap": "blocking"`` and
    counts as a position with no majority (``or`` against
    ``[c]ontract or`` against ``I contract or``). A run after the last
    word puts the level on that word as ``gap_after``. None of the runs
    goes in; the card sits on the gap and shows them
    (``blocking_review.open_words``). The other way round is the same
    gap: a word the base read where a majority read nothing is dropped,
    and the place is a warning gap, so the drop is shown too.

    :param base: The base engine's ``(key, word)`` pairs.
    :param others: The other engines' pairs.
    :returns: ``(tokens, how many positions had no majority)``.
    :rtype: tuple[list[dict], int]
    """
    votes: list[dict[int, list[tuple[str, str]]]] = []
    inserts: list[dict[int, list[list]]] = []
    for other in others:
        at, inserted = _candidates(base, other)
        votes.append(at)
        inserts.append(inserted)

    # A strict majority of every reading, the base's own included, so
    # two engines never settle a word the third disputes.
    total = len(others) + 1
    quorum = (len(others) + 3) // 2
    tokens: list[dict] = []
    disputed = 0
    # The key the answer holds at each base position the vote has
    # passed, which a carried reading of a later position reads (#391).
    chosen: dict[int, str] = {}
    # The level of a gap not yet written on a token: the next token
    # appended carries it as ``gap``, the last one as ``gap_after``.
    pending: str | None = None

    def add(token: dict) -> None:
        nonlocal pending
        if pending:
            token["gap"] = pending
            pending = None
        tokens.append(token)

    for position in range(len(base) + 1):
        runs: list[tuple[tuple[str, ...], tuple[str, ...]]] = [
            (
                tuple(key for key, _ in run),
                tuple(word for _, word in run),
            )
            for inserted in inserts
            for run in inserted.get(position, [])
        ]
        # A run is counted by its keys with the marks left out: a mark
        # (``*``, ``•``, ``___``) has no key and reads as nothing, the
        # rule of a keyless base word, so ``smith`` and ``smith •`` are
        # one reading, and a run that is only marks is no run at all.
        # The gap vote below folds the same way, so both judge one
        # reading.
        counted = Counter(
            tuple(key for key in keys if key) for keys, _ in runs
        )
        dropped = False
        for keys, count in counted.items():
            if not keys:
                continue
            # A run the base does not have: ``count`` engines read it
            # and ``total - count`` did not. A majority of them puts it
            # in; a tie puts it in too, because the same tie on a word
            # the base **does** have is marked rather than dropped, and
            # two engines make every difference a tie. A minority is
            # dropped, the reading of the majority.
            if count < quorum and count * 2 != total:
                dropped = True
                continue
            run_keys, run_words = next(
                (k, w)
                for k, w in runs
                if tuple(key for key in k if key) == keys
            )
            # A majority that read the run alike settles it, as it settles
            # a word the base read otherwise (#610): ``majority``, a
            # warning. A tie is still a question for a person.
            settled = count >= quorum
            for key, word in zip(run_keys, run_words, strict=True):
                if not key:
                    continue
                add(
                    {
                        "text": word,
                        ("majority" if settled else "low_confidence"): True,
                        "inserted": True,
                        "position": position,
                    }
                )
            # A word the base did not read is marked, so it is counted
            # too: the mark the viewer draws and the card the findings
            # write read the same number.
            if not settled:
                disputed += len(keys)
        if dropped:
            # The gap is a spot: each engine's reading of it is the
            # keys of its run here, and nothing for the base and for
            # an engine with no run. A majority alike is a warning on
            # the gap; none is blocking, and counts like a word no
            # majority settled.
            in_gap = [""] + [
                " ".join(
                    key
                    for run in inserted.get(position, [])
                    for key, _ in run
                    if key
                )
                for inserted in inserts
            ]
            alike = Counter(in_gap).most_common(1)[0][1]
            level = WARNING if alike >= quorum else BLOCKING
            if level == BLOCKING:
                disputed += 1
            pending = BLOCKING if BLOCKING in (pending, level) else WARNING
        if position == len(base):
            if pending and tokens:
                tokens[-1]["gap_after"] = pending
            break
        readings = [base[position]]
        # The engines that truly read nothing here, as against the ones
        # whose reading of this word is inside a span the head took
        # (#391): those vote to drop the word too, but the word is in
        # the text, inside the joined reading, and the place is no gap.
        read_nothing = 0
        for vote in votes:
            for reading in vote.get(position, []):
                cast = _vote_of(reading, chosen)
                if cast is not None:
                    readings.append(cast)
                    if cast == ("", "") and not isinstance(reading, Carried):
                        read_nothing += 1
        winner, count = Counter(key for key, _ in readings).most_common(1)[0]
        if count >= quorum:
            chosen[position] = winner
            if not winner and base[position][0] and read_nothing >= quorum:
                # A majority truly read nothing where the base read a
                # word: the word is dropped, and the place is a gap
                # like a run's, the other way round, so the drop is
                # shown. A mark with no key is not a word, and makes
                # no gap.
                pending = pending or WARNING
            if winner:
                # "" is the reading of a majority that dropped the word,
                # and of a mark that carries no reading at all.
                token = {
                    "text": _tidiest(
                        [word for key, word in readings if key == winner]
                    ),
                    "position": position,
                }
                if count < total:
                    # Short of every engine of the group, and not short
                    # of the readings: an engine that carried its
                    # reading elsewhere (#391) confirmed nothing, so
                    # its silence must not read as one more voice.
                    token["majority"] = True
                add(token)
        else:
            chosen[position] = base[position][0]
            disputed += 1
            add(
                {
                    "text": base[position][1],
                    "low_confidence": True,
                    "position": position,
                }
            )
    return _attach(tokens), disputed


def _vote_of(
    reading: tuple[str, str] | Carried, chosen: dict[int, str]
) -> tuple[str, str] | None:
    """Return how one engine votes at one word of the base read.

    A plain reading is its own vote. A :class:`Carried` reading
    follows the head of its span (#391):

    - the head took that engine's own reading, so the answer already
      holds this word and the engine votes to drop the base's: to keep
      it would write the tail of the span twice;
    - the head went another way, so the engine's reading of this word
      is nowhere in the answer, and it does not vote at all: an empty
      reading of two engines that only joined two words would delete
      one of them.

    :param reading: One entry of ``_candidates``'s first answer.
    :param chosen: ``{position: the key the answer holds}``, for every
        position the vote has passed.
    :returns: The vote, or ``None`` for no vote.
    :rtype: tuple[str, str] | None
    """
    if not isinstance(reading, Carried):
        return reading
    return ("", "") if chosen.get(reading.head) == reading.key else None


def resolve(group: dict) -> dict:
    """Return the read of one aligned group.

    The engines vote over :func:`compare_text`, and the winner's own
    text is the answer: the vote must not turn a curly quote into a
    difference, and a reader must see the page as its engine read it.

    **An engine that read nothing does not vote.** One engine calls a
    region a picture and reads no word of it while another reads the
    paragraph under it. An empty read is not a reading of the text, so
    it is not a candidate and it cannot carry the vote; the engines
    that did read decide, and the silent ones are named in ``silent``,
    which makes the group a place the engines differ.

    **The formatting is not voted** (#404). ``marks`` is the union of
    the readings over the text (:func:`union_marks`), ``kind`` the
    majority of the engines that read (:func:`group_kind`), and
    ``table`` the winner's rows when the kind is a table.

    :param group: One group of :func:`align_page`.
    :returns: ``{agreement, source, agreeing, silent, text, tokens,
        n_low_confidence, marks, kind, table}``. ``tokens`` is empty
        unless the group was voted word by word.
    :rtype: dict
    """
    engines = group["engines"]
    every = _ranked(engines)
    keys = {name: compare_text(engines[name]["text"]) for name in every}
    present = [name for name in every if keys[name]]
    silent = [name for name in every if not keys[name]]
    if not present:
        # Nobody read a word here. The group carries no text and
        # ``build_page`` drops it as empty.
        return {
            "agreement": SINGLE,
            "source": every[0],
            "agreeing": every,
            "silent": [],
            "text": engines[every[0]]["text"],
            "tokens": [],
            "n_low_confidence": 0,
            "marks": [],
            "kind": markup.PARAGRAPH,
            "list": None,
            "table": None,
        }

    base = present[0]
    if len(present) == 1:
        answer = {
            "agreement": SINGLE,
            "source": base,
            "agreeing": [base],
            "silent": silent,
            "text": engines[base]["text"],
            "tokens": [],
            "n_low_confidence": 0,
        }
    else:
        winner, votes = Counter(keys[name] for name in present).most_common(1)[
            0
        ]
        quorum = (len(present) + 2) // 2
        if votes >= quorum:
            agreeing = [name for name in present if keys[name] == winner]
            # The spelling shown is the tidiest of the agreeing ones,
            # and ``source`` names its engine, the side the cards vote
            # from (``blocking_review.open_words``).
            shown = _tidiest([engines[name]["text"] for name in agreeing])
            source = next(
                name for name in agreeing if engines[name]["text"] == shown
            )
            answer = {
                "agreement": UNANIMOUS if votes == len(present) else MAJORITY,
                "source": source,
                "agreeing": agreeing,
                "silent": silent,
                "text": shown,
                "tokens": [],
                "n_low_confidence": 0,
            }
        else:
            tokens, disputed = vote_words(
                _pairs(engines[base]["text"]),
                [
                    _pairs(engines[name]["text"])
                    for name in present
                    if name != base
                ],
            )
            answer = {
                "agreement": VOTED,
                "source": base,
                "agreeing": [],
                "silent": silent,
                "text": join_tokens(tokens),
                "tokens": tokens,
                "n_low_confidence": disputed,
            }
    answer.update(
        _formatting(answer["text"], engines, present, answer["source"])
    )
    return answer


# ---------------------------------------------------------------------------
# The document
# ---------------------------------------------------------------------------


def _units_of(page: dict, engine: str) -> tuple[list[dict], list[dict]]:
    """Return one engine's units of one page, placed and unplaced.

    A unit with no ``box_pt`` cannot be aligned. It is ``unjudged``
    already, so it never reaches the text; it is reported as dropped.

    :param page: One page of an opinion document.
    :param engine: The engine's name.
    :returns: ``(the units with a box, the units without one)``.
    :rtype: tuple[list[dict], list[dict]]
    """
    placed, unplaced = [], []
    spec = opinion_ocr.ENGINES.get(engine)
    for unit in page.get("units") or []:
        if not isinstance(unit, dict):
            continue
        box = opinion_ocr.as_box(unit.get("box_pt"))
        text = unit.get("text") or ""
        if "marks" not in unit:
            # A document of the glue before #404: the engine's raw
            # text, with its tags and image placeholders still in it.
            # They go here, once; a parsed unit is content alone, and
            # a literal ``<…>`` of the print stays.
            text = _strip_markup(text)
        entry = {
            "engine": engine,
            "id": unit.get("id"),
            "box_pt": box,
            "text": text,
            "type": unit.get("type") or "",
            "exclusion": unit.get("exclusion"),
            "share": unit.get("share") or 0.0,
            # A document of the glue before #404 has none of these,
            # and reads as plain paragraphs.
            "marks": unit.get("marks") or [],
            "kind": _unit_kind(unit, spec),
            "table": unit.get("table"),
            # The glue deleted a bracket token of this unit (#373).
            "bracket": bool(unit.get("removed")),
        }
        (placed if box else unplaced).append(entry)
    return placed, unplaced


def _unit_kind(unit: dict, spec) -> str:
    """Return the kind of one unit, the glue's and never the label's.

    The pictures of a text are the curated ``IMAGE`` boxes of the run,
    which the OCR glue writes as ``figure`` units of its own
    (``opinion_ocr.PICTURE``); an engine's own picture label is a
    paragraph there, so it is one here too. A document glued before
    that rule keeps the kinds its glue wrote until it is glued again
    (``reglue_opinion_ocr``), the rule of every transform.

    :param unit: One unit of an opinion document.
    :param spec: The engine's ``opinion_ocr.EngineSpec``, or None.
    :returns: A ``markup.BLOCK_KINDS`` value.
    :rtype: str
    """
    return unit.get("kind") or markup.PARAGRAPH


def _frame(pages: dict[str, dict]) -> tuple[float, float] | None:
    """Return the page size in points, off the first engine that has it.

    Every engine's page carries the same size: ``opinion_ocr`` measures
    it from the detections or the dots.mocr render, and the engine only
    decides the render the box came from.

    :param pages: ``{engine: the page}``.
    :returns: ``(width, height)``, or None when no engine measured it.
    :rtype: tuple[float, float] | None
    """
    for page in pages.values():
        frame = page.get("frame") or {}
        width, height = frame.get("width_pt"), frame.get("height_pt")
        if width and height:
            return float(width), float(height)
    return None


def _counts() -> dict:
    """Return an empty count of one page or of one document.

    ``differing`` is one per group the engines did not read alike: a
    group can be voted and hold a silent engine at once, and it is one
    place, not two. It is ``warning`` plus ``blocking`` (#419), the two
    levels of :func:`disagreement_level`; ``warning`` is the count of
    the ``ENGINES_DISAGREE`` card, ``voted`` of ``NO_MAJORITY`` and
    ``single_engine`` of ``SINGLE_ENGINE``. ``partial_bracket`` counts
    the partial drops of a group that lost a bracket token, which no
    card counts.

    :returns: Every count at zero.
    :rtype: dict
    """
    return {
        "groups": 0,
        "dropped": 0,
        UNANIMOUS: 0,
        MAJORITY: 0,
        VOTED: 0,
        SINGLE: 0,
        HUMAN: 0,
        "silent": 0,
        "differing": 0,
        WARNING: 0,
        BLOCKING: 0,
        "single_engine": 0,
        "no_majority": 0,
        "low_confidence": 0,
        "partial": 0,
        "partial_bracket": 0,
        # The groups dropped where the detections drew nothing
        # (``opinion_ocr.UNDETECTED``), the ``UNDETECTED_TEXT`` card.
        "undetected": 0,
        # The undetected drops a majority of the engines read alike:
        # the shape of a column the detections missed, an ERROR card.
        "undetected_agreed": 0,
        "footnote_groups": 0,
        "footnote_doubt": 0,
        # The places the two syllabus signals disagree (#518), the
        # ``SYLLABUS_UNSURE`` card.
        "syllabus_doubt": 0,
        "blockquotes": 0,
        "blockquote_lists": 0,
        "lists": 0,
        "unresolved_edits": 0,
        # The pictures of the page (#463), and the blocks a picture
        # took although it covers only part of them.
        "figures": 0,
        "figure_partial": 0,
        # The kept blocks that go on from, or into, a redacted block
        # across a column or a page break (#718), the
        # ``REDACTION_RUN_ON`` card.
        "run_on": 0,
    }


# ---------------------------------------------------------------------------
# The human edits (#376)
# ---------------------------------------------------------------------------


def edit_entries(opinion: Opinion) -> list[dict]:
    """Return the standing human edits of one opinion, as plain entries.

    The build reads these entries and no row, so :func:`build_document`
    stays a function of its inputs. The order is the order of the
    writes, which breaks a tie of :func:`land_edits`.

    :param opinion: The row.
    :returns: One entry per standing ``OpinionEdit``.
    :rtype: list[dict]
    """
    rows = (
        OpinionEdit.objects.filter(opinion=opinion, withdrawn_at__isnull=True)
        .select_related("created_by")
        .order_by("pk")
    )
    return [
        {
            "id": row.pk,
            "kind": row.kind,
            "source_edit_id": row.source_edit_id,
            "source_page": row.source_page,
            "page_in_opinion": row.page_in_opinion,
            "box_pt": row.box_pt,
            "section": row.section,
            "base_text": row.base_text,
            "text": row.text,
            "order": row.order or [],
            "quoted": row.quoted,
            "span": row.span,
            "by": row.created_by.username if row.created_by else "",
            "at": row.date_created.isoformat() if row.date_created else "",
        }
        for row in rows
    ]


def land_edits(
    boxes: list[list[float] | None], groups: list[dict]
) -> dict[int, int]:
    """Land each box copy on one group, by IoU.

    **The one rule** of where a human edit of the text lands (#376).
    A pair must reach :data:`OVERLAP`, each box takes one group and
    each group one box, and the greatest IoU is taken first; a tie goes
    to the box that comes first, which is the older write. This is the
    rule of review 2's decisions (``detections.resolve``), over the
    boxes of the ensemble.

    :param boxes: The box copies, in points; None lands nowhere.
    :param groups: The groups, each with its ``box_pt``.
    :returns: ``{index into boxes: index into groups}``.
    :rtype: dict[int, int]
    """
    pairs = []
    for here, box in enumerate(boxes):
        if not box:
            continue
        for there, group in enumerate(groups):
            score = iou(box, group["box_pt"])
            if score >= OVERLAP:
                pairs.append((-score, here, there))
    pairs.sort()
    landed: dict[int, int] = {}
    taken: set[int] = set()
    for _score, here, there in pairs:
        if here in landed or there in taken:
            continue
        landed[here] = there
        taken.add(there)
    return landed


def _apply_order(ordered: list[dict], edit: dict) -> int:
    """Put the groups one ``ORDER`` edit lists in the listed order.

    The listed groups fill the slots the listed groups hold, so a group
    the list does not name keeps its slot: a block a later build found
    stays where the geometry put it, and a dropped group still parts
    the blockquote runs where it did. A box that lands on a group of
    the other section is not counted: a ``SECTION`` edit moved it, and
    it is no longer in this list's text.

    :param ordered: The groups of the page in reading order. Changed
        in place.
    :param edit: The entry of the edit.
    :returns: How many listed boxes landed on no group.
    :rtype: int
    """
    boxes = edit.get("order") or []
    landed = land_edits(boxes, ordered)
    ranked = sorted(
        (rank, there)
        for rank, there in landed.items()
        if ordered[there]["section"] == edit["section"]
    )
    slots = sorted(there for _rank, there in ranked)
    moved = [ordered[there] for _rank, there in ranked]
    for slot, group in zip(slots, moved, strict=True):
        ordered[slot] = group
    return len(boxes) - len(landed)


def _kept_open(read_back: dict, text: str, engines: dict) -> list[dict]:
    """Return the tokens of a person's text, the vote's flags kept on
    the words the person left as they were.

    **A word answer fixes words and vouches for no other.** A text
    edit carries the whole block, because that is the one edit there
    is, but a person who answered one card of the blocking review
    read one word (the edit's ``span``). So a word the vote left open
    (``low_confidence``) that stands in the new text as it stood keeps
    its token, its flag and its base position, and the block is still
    a card until each such word is chosen, typed or kept; a word the
    person wrote anew carries nothing, because they judged it. The
    words are aligned by the keys of :func:`compare_word`, equal runs
    alone: a changed word at the same place is a judgement, not a
    carry. A ``majority`` flag carries the same way, for the warnings
    review, and so does the place of an inserted word in its run
    (``run_index``), so the card of a run the base did not read shows
    the engines' word at that place whatever its neighbours became. A
    block a majority read alike has no tokens of its own, so its words
    are voted here as the warnings review votes them
    (``blocking_review.open_words``), or its one answer took its other
    majority words with it. A whole-block judgement never comes here
    (:func:`_human_read`).

    A gap (``gap``, ``gap_after``) carries by its place, onto whatever
    word now stands after it, unless the person put words into it: a
    pure insertion there; a rewrite of a neighbour that grew by any
    word, typed or picked, unless it is the same words split or joined
    another way; or a rewrite of any length that holds a word an
    engine read in that gap, which is a fill with the word before it
    deleted. A rewritten neighbour alone is a replacement, not an
    insertion, so the gap stays open and still a card. So an answer
    to a gap card holds on every rebuild, with no record of the answer
    beyond the text, and an answer beside a gap never closes it
    unseen. The one stroke the text cannot read, a typed fill with
    its neighbour deleted at once, leaves the card open, the safe way.

    :param read_back: :func:`resolve` of the group, the engines' own.
    :param text: The text the person wrote, folded.
    :param engines: The group's ``engines``, for a block the vote left
        no tokens on.
    :returns: One token per word of ``text``.
    :rtype: list[dict]
    """
    voted = [t for t in read_back.get("tokens") or [] if t.get("text")]
    present = (
        [
            name
            for name in _ranked(engines)
            if compare_text(engines[name]["text"])
        ]
        if engines
        else []
    )
    # The engine whose text is shown, the rule of
    # ``blocking_review.open_words``: the vote of a block a majority
    # read alike runs from its side, so the positions the tokens carry
    # count the words of the text a card is placed in.
    first = read_back.get("source")
    if first not in present and present:
        first = present[0]
    if (
        not voted
        and read_back.get("agreement") == MAJORITY
        and len(present) >= 2
    ):
        base = _pairs(engines[first]["text"])
        others = [
            _pairs(engines[name]["text"]) for name in present if name != first
        ]
        # The vote is from the shown engine's side, so a word the
        # majority read and that engine missed comes back
        # ``low_confidence``; the majority settled it, and only the
        # ``majority`` flag is a card of such a block
        # (``blocking_review.open_words``). A block two engines read
        # alike can stay a warning and never become blocking.
        voted = [
            {k: v for k, v in t.items() if k != "low_confidence"}
            for t in vote_words(base, others)[0]
            if t.get("text")
        ]
    if not voted:
        return []
    run_index: int | None = None
    for token in voted:
        if token.get("inserted"):
            run_index = 0 if run_index is None else run_index + 1
            token["run_index"] = run_index
        else:
            run_index = None
    # The person's words, split as the vote splits a read: a run of
    # dots or a hyphen gap the vote joined is one token with a space
    # in it, and split on whitespace it is two words that never match
    # it, so a word the person left as it was read as changed and its
    # card closed unjudged.
    person = _pairs(text)
    words = [shown for _, shown in person]
    matcher = SequenceMatcher(
        None,
        [compare_word(t["text"]) for t in voted],
        [key for key, _ in person],
        autojunk=False,
    )
    # What the engines read in each gap, by the base position the gap
    # stands before: the keys of their runs there, and the base's own
    # words the vote dropped. A person's extra word that is one of
    # them went into that gap.
    in_gaps: dict[int, set[str]] = {}
    base_pairs = _pairs(engines[first]["text"]) if first in present else []
    for name in present:
        if name == first:
            continue
        _at, inserted = _candidates(base_pairs, _pairs(engines[name]["text"]))
        for at, runs in inserted.items():
            in_gaps.setdefault(at, set()).update(
                key for run in runs for key, _ in run if key
            )
    kept_at = sorted(
        {
            t["position"]
            for t in voted
            if "position" in t and not t.get("inserted")
        }
    )
    for at, (key, _) in enumerate(base_pairs):
        if key and at not in kept_at:
            after = next((q for q in kept_at if q > at), len(base_pairs))
            in_gaps.setdefault(after, set()).add(key)

    def gap_at(boundary: int) -> int | None:
        """The base position of the gap before voted token
        ``boundary``; past the last token, the end of the base."""
        if boundary >= len(voted):
            return len(base_pairs) if base_pairs else None
        return voted[boundary].get("position")

    carried: dict[int, dict] = {}
    # Where each voted token stands in the person's text: its own
    # place when the word is unchanged, its replacement's when the
    # person changed it, nowhere when they deleted it. And the voted
    # positions before which the person put words in: a pure
    # insertion, or a replacement that grew by a word an engine read
    # in the gap beside it. A changed neighbour alone is a
    # replacement, not an insertion, and leaves the gap open.
    landed: dict[int, int | None] = {}
    filled: set[int] = set()
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                carried[j1 + offset] = voted[i1 + offset]
                landed[i1 + offset] = j1 + offset
        elif tag == "replace":
            for offset in range(i2 - i1):
                landed[i1 + offset] = j1 + min(offset, j2 - j1 - 1)
            human_keys = [key for key, _ in person[j1:j2]]
            voted_keys = [compare_word(t["text"]) for t in voted[i1:i2]]
            extra = set(human_keys) - set(voted_keys)
            # More words than were replaced, and not the same words
            # split or joined another way: the person put words in,
            # whatever they typed. The gaps the span touches are the
            # one after it, the walk's order, then the one before it.
            grown = j2 - j1 > i2 - i1 and "".join(human_keys) != "".join(
                voted_keys
            )
            touched = [b for b in (i2, i1) if _has_gap(voted, b)]
            # A new word that is what an engine read in the gap fills
            # it whatever the span's length: a fill with the word
            # before it deleted is a replacement of the same length.
            matched = [
                b for b in touched if extra & in_gaps.get(gap_at(b), set())
            ]
            if matched:
                filled.add(matched[0])
            elif grown and touched:
                filled.add(touched[0])
        elif tag == "insert":
            filled.add(i1)
        else:
            for offset in range(i2 - i1):
                landed[i1 + offset] = None
    tokens: list[dict] = []
    for index, word in enumerate(words):
        token: dict = {"text": str(word)}
        if index and isinstance(word, Glued):
            token["attach"] = True
        old = carried.get(index)
        if old:
            for flag in ("low_confidence", "majority", "inserted"):
                if old.get(flag):
                    token[flag] = True
            for key in ("position", "run_index"):
                if key in old:
                    token[key] = old[key]
        tokens.append(token)
    # A gap lands by its place, on whatever word now stands after it,
    # unless the person put words in it; the gap after the last word
    # lands on the person's last word.
    for i, old in enumerate(voted):
        if old.get("gap") and i not in filled and landed.get(i) is not None:
            _land_gap(
                tokens[landed[i]], "gap", old["gap"], old.get("position")
            )
        if old.get("gap_after") and len(voted) not in filled and tokens:
            _land_gap(tokens[-1], "gap_after", old["gap_after"], None)
    return tokens


def _close_struck(tokens: list[dict], text: str, struck: list[dict]) -> None:
    """Take the vote's flags off the words a person crossed out.

    Only a person writes a strike (``markup.strikes``, #666), and only
    in the words of an answer, so a word under one was read by a
    person: its card is answered, whatever its letters. Without this a
    word answered ``~~hundred~~`` stands as the vote read it, keeps its
    flag, and its card comes back on every build. A gap keeps its
    level: it is a place beside the word, and nobody judged it.

    :param tokens: The tokens of the person's text, changed in place.
    :param text: That text, without the tildes.
    :param struck: Its ``s`` marks.
    """
    if not struck:
        return
    at = 0
    for token in tokens:
        start = text.find(token["text"], at)
        if start < 0:
            continue
        at = start + len(token["text"])
        if any(m["start"] < at and start < m["end"] for m in struck):
            for flag in ("low_confidence", "majority"):
                token.pop(flag, None)


def _has_gap(voted: list[dict], boundary: int) -> bool:
    """Return whether the vote flagged the gap before voted token
    ``boundary``, or after the last token when ``boundary`` is past
    it."""
    if boundary < len(voted):
        return bool(voted[boundary].get("gap"))
    return bool(voted) and bool(voted[-1].get("gap_after"))


def _land_gap(token: dict, key: str, level: str, position: int | None) -> None:
    """Put a gap's level on a token of a person's text.

    Blocking over warning when two gaps land on one word. ``gap_at``
    is the base position the gap stands before, which the cards read
    when the word itself is not the vote's (``blocking_review.open_words``).

    :param token: The token of the person's word.
    :param key: ``"gap"`` or ``"gap_after"``.
    :param level: The gap's level.
    :param position: The base position of the word after the gap.
    """
    token[key] = BLOCKING if BLOCKING in (token.get(key), level) else level
    if key == "gap" and position is not None:
        token["gap_at"] = position


def _human_read(
    read_back: dict, edit: dict, engines: dict | None = None
) -> dict:
    """Return the read of a group whose text a person wrote.

    The marks of the engines' text carry to the words of the new text
    that :func:`union_marks` aligns with them, so an italic case name
    the curator did not touch keeps its italic. A table becomes a
    paragraph: its rows are the engines', and the text is not. The
    words the person wrote between ``~~`` are an ``s`` mark, and the
    tildes are not text (``markup.strikes``, #666). An edit
    with a ``span`` answered one card, so the open words of the vote
    the person left as they were carry too (:func:`_kept_open`) and
    the block stays a card for them; an edit with none judged the
    whole block (the block card, the edit box), and nothing is open.

    :param read_back: :func:`resolve` of the group.
    :param edit: The entry of the ``TEXT`` edit.
    :param engines: The group's ``engines``, for the carry of a block
        a majority read alike.
    :returns: The read, in the shape of :func:`resolve`.
    :rtype: dict
    """
    # The edit holds what the person typed, and ``~~words~~`` is the
    # one formatting a person writes (#666): the tildes come out here,
    # before any word of the text is counted or compared.
    text, crossed_out = markup.strikes(edit["text"])
    kind = read_back["kind"]
    readings = [(read_back["text"], read_back.get("marks") or [])]
    marks = union_marks(text, readings)
    kind_of_list = None
    if kind == markup.LIST_ITEM:
        # The items carry like the marks: a word the curator kept
        # still starts its item (#428).
        marks, kind_of_list = _with_items(text, marks, readings, 1)
    marks = sorted(marks + crossed_out, key=lambda mark: mark["start"])
    tokens = (
        _kept_open(read_back, text, engines or {})
        if edit.get("span") is not None
        else []
    )
    _close_struck(tokens, text, crossed_out)
    return {
        **read_back,
        "agreement": HUMAN,
        "source": HUMAN,
        # The engine the tokens' positions count against, for the
        # cards (``blocking_review.open_words``).
        "base": read_back.get("source"),
        "agreeing": [],
        "silent": [],
        "text": text,
        "tokens": tokens,
        "n_low_confidence": sum(
            1
            for token in tokens
            if token.get("low_confidence")
            or BLOCKING in (token.get("gap"), token.get("gap_after"))
        ),
        "marks": marks,
        "kind": markup.PARAGRAPH if kind == markup.TABLE else kind,
        "list": kind_of_list,
        "table": None,
    }


def blocks_below(groups: list[dict], group: dict) -> list[int]:
    """Return the body blocks a push of "Put in the footnotes" takes
    with one block (#419).

    **The one rule** of "the blocks below": the build writes its
    answer on each body group as ``below``, the viewer counts it for
    the confirm, and the endpoint reads it off the stamped document.
    Below is a place on the page and not the reading order: in two
    columns, the blocks after a left-column footnote in reading order
    are the whole right column. A block is below when its top is at or
    under the top of the pushed block and the two share a horizontal
    range, so a full-width block under the footnote goes too and the
    other column does not. A block a person put in the body text keeps
    that section.

    The ``column`` stamp decides first where both blocks carry one: a
    group box is the union of the engines' boxes, and a box of one
    column may cross the gutter by the ``STRADDLE_L`` and
    ``STRADDLE_R`` share of the width, so the x-ranges of a loose left
    box and a loose right box overlap. A full-width block, a head or a
    foot and a page of one column have no stamp, and the x-range
    decides alone.

    :param groups: The kept groups of one page, each with its
        ``box_pt``, ``column``, ``section`` and ``section_edit``.
    :param group: The pushed group, a body group.
    :returns: The ids of the other groups, in the order of the page.
    :rtype: list[int]
    """
    box = group.get("box_pt")
    if not box or (group.get("section") or BODY) != BODY:
        return []
    column = group.get("column")
    return [
        other["id"]
        for other in groups
        if other["id"] != group["id"]
        and (other.get("section") or BODY) == BODY
        and not other.get("section_edit")
        and other.get("box_pt")
        and other["box_pt"][1] >= box[1]
        and other["box_pt"][0] < box[2]
        and box[0] < other["box_pt"][2]
        and (
            column is None
            or other.get("column") is None
            or other["column"] == column
        )
    ]


def _unresolved(edit: dict, reason: str) -> dict:
    """Return the entry of one edit the build did not apply.

    ``said`` is the line the viewer shows beside the Undo of the edit,
    written here so the browser spells no reason of its own.
    """
    entry = {
        "edit_id": edit["id"],
        "kind": edit["kind"],
        "reason": reason,
        "by": edit.get("by", ""),
        "base_text": edit.get("base_text", ""),
    }
    line = _unresolved_line(entry)
    entry["said"] = line[0].upper() + line[1:]
    return entry


def build_page(
    pages: dict[str, dict],
    page_in_opinion: int,
    edits: list[dict] | None = None,
    flow: list[dict] | None = None,
) -> dict:
    """Return the ensemble of one page of one opinion.

    :param pages: ``{engine: the page of that engine's document}``.
    :param page_in_opinion: The 0-based page of the opinion.
    :param edits: The standing human edits of this page's address
        (:func:`edit_entries`, #376).
    :param flow: A list this call fills with the body blocks of the
        page in reading order (:func:`_flow_item`), for
        :func:`mark_run_ons`. Left out, nothing is recorded.
    :returns: The page entry of the document.
    :rtype: dict
    """
    edits = edits or []
    first = next(iter(pages.values()))
    read = {
        engine: page for engine, page in pages.items() if "error" not in page
    }
    entry = {
        "page_in_opinion": page_in_opinion,
        "page_index": first.get("page_index"),
        "pdf_page": first.get("pdf_page"),
        "source": first.get("source"),
        "frame": None,
        "zones": {FOOTNOTES: [], BLOCKQUOTES: [], SYLLABUS: []},
        "text": "",
        "footnotes": "",
        # One entry per blockquote of the body text (#411).
        "blockquotes": [],
        # Every engine of the document, and the ones whose read of
        # this page failed (#238 does fail single pages). A group of
        # fewer engines than this is a place they did not read alike,
        # the rule of :func:`_differs`, so a page one engine did not
        # read says so on every group of it.
        "engines": list(pages),
        "missing": [engine for engine in pages if engine not in read],
        "groups": [],
        "dropped": [],
        # The human edits (#376): the standing ``ORDER`` edit of each
        # section, and the edits this build did not apply.
        "order_edits": {},
        "unresolved_edits": [],
        "counts": _counts(),
    }
    if not read:
        entry["error"] = first.get("error") or "no engine read this page"
        _no_group(entry, edits)
        return entry

    size = _frame(read)
    units: list[dict] = []
    for engine, page in read.items():
        placed, unplaced = _units_of(page, engine)
        units += placed
        for unit in unplaced:
            entry["dropped"].append(
                {
                    "engines": {engine: [unit["id"]]},
                    "box_pt": None,
                    "reason": (unit["exclusion"] or {}).get("reason")
                    or DROP_EXCLUDED,
                    "partial": False,
                    "bracket": unit.get("bracket", False),
                    "edit": None,
                }
            )
    if size is None:
        # No detection and no render measured this page, so no box of
        # it is in points and nothing can be aligned. Every unit is
        # unjudged already, the rule of ``opinion_ocr.verdict``. The
        # page carries a reason like a page nobody read, because a
        # page with no text and no card is a page lost in silence.
        entry["error"] = UNMEASURED
        entry["counts"]["dropped"] = len(entry["dropped"])
        _no_group(entry, edits)
        return entry

    width, height = size
    entry["frame"] = {
        "width_pt": round(width, 2),
        "height_pt": round(height, 2),
    }
    zones = _zones_of(read, FOOTNOTES)
    quotes = _zones_of(read, BLOCKQUOTES)
    starts = _zones_of(read, SYLLABUS)
    entry["zones"] = {FOOTNOTES: zones, BLOCKQUOTES: quotes, SYLLABUS: starts}
    groups = align_page(units, width, height, zones)
    # The columns of the page, off every group of it and before the
    # split into sections (#399): the footnotes are set in two columns
    # too, and a page with two footnotes has too few boxes of its own
    # to find its gutter.
    boundary = column_boundary(groups, width, height)
    # The human edits land on the aligned groups, before any of them is
    # dropped (#376), so an edit whose block a redaction now takes says
    # so and never lands on a neighbour.
    unresolved: list[dict] = []
    # A picture takes no edit of its text, its quote or its drop
    # (#463): it is a box of review 2, the views refuse those edits of
    # it, and a box copy must not land one. So a drop lands on the text
    # groups alone, and an old drop of the words under a picture lands
    # on the words, which the box took already, and never on the
    # picture. It takes a section (#486): a picture can be part of a
    # footnote.
    texts = [group for group in groups if not group.get("figure")]
    for kind, key, targets in (
        (OpinionEdit.Kind.SECTION, "_section_edit", groups),
        (OpinionEdit.Kind.TEXT, "_text_edit", texts),
        (OpinionEdit.Kind.BLOCKQUOTE, "_quote_edit", texts),
        (OpinionEdit.Kind.DROP, "_drop_edit", texts),
    ):
        wanted = [edit for edit in edits if edit["kind"] == kind]
        landed = land_edits([edit["box_pt"] for edit in wanted], targets)
        for here, edit in enumerate(wanted):
            if here in landed:
                targets[landed[here]][key] = edit
            else:
                unresolved.append(_unresolved(edit, EDIT_NO_GROUP))
    by_section: dict[str, list[dict]] = {BODY: [], FOOTNOTES: []}
    for group in groups:
        group["section"], group["footnote_doubt"] = section(group, zones)
        placed = group.get("_section_edit")
        if placed and placed["section"] in by_section:
            # A person put the block in its section, so the zone does
            # not decide and the engines' label raises no doubt.
            group["section"] = placed["section"]
            group["footnote_doubt"] = False
        if group.get("figure"):
            # A picture takes its section like a block of text (#486),
            # because a footnote can hold one, and is never a quote
            # (#463). It reads nothing, so no label raises a doubt.
            group["blockquote"] = group["_zone_blockquote"] = False
            by_section[group["section"]].append(group)
            continue
        group["blockquote"] = quoted(group, quotes)
        # The flag of the zone, for the place of a dropped group in the
        # runs: an edit whose block a redaction takes is not applied,
        # so it parts no quote either (#419).
        group["_zone_blockquote"] = group["blockquote"]
        quote = group.get("_quote_edit")
        if quote and group["section"] != BODY:
            # The footnotes hold no quote (``quoted``). A section edit
            # or the footnote zone of a new glue put the block there.
            unresolved.append(_unresolved(quote, EDIT_IN_FOOTNOTES))
            group["_quote_edit"] = None
        elif quote and quote.get("span") is None:
            # A person said whether the whole block is a quote, so the
            # zone does not decide (#419). A span waits for the text.
            group["blockquote"] = bool(quote.get("quoted"))
        by_section[group["section"]].append(group)
    ordered = place(
        by_section[BODY], width, height, boundary=boundary
    ) + place_footnotes(by_section[FOOTNOTES], width, height, boundary)
    for edit in edits:
        if edit["kind"] != OpinionEdit.Kind.ORDER:
            continue
        entry["order_edits"][edit["section"]] = edit["id"]
        if _apply_order(ordered, edit):
            unresolved.append(_unresolved(edit, EDIT_NO_GROUP))

    parts: dict[str, list[str]] = {BODY: [], FOOTNOTES: []}
    offsets: dict[str, int] = {BODY: 0, FOOTNOTES: 0}
    # The reading order with a place for every dropped group, for the
    # blockquote runs (#411): a dropped paragraph outside every quote
    # still parts two quotes.
    sequence: list[dict] = []
    # One start per syllabus zone (#518): the first kept group under
    # it, in the order the page is written, after the drops and the
    # order edits. A box taller than the heading line covers the
    # paragraphs under it too, and a stamp on each would part a
    # paragraph a column cut (``paragraphs._joins``); a stray mark the
    # box covers first is dropped and must not take the stamp.
    open_zones = list(starts)
    for group in ordered:
        if group.get("figure") and not group["excluded"]:
            entry["groups"].append(
                _figure_entry(
                    group, len(entry["groups"]), offsets[group["section"]]
                )
            )
            sequence.append(entry["groups"][-1])
            entry["counts"]["figures"] += 1
            if group["section"] == FOOTNOTES:
                entry["counts"]["footnote_groups"] += 1
            continue
        read_back = resolve(group)
        # A person said the block is not text: the bleed-through of
        # the page behind, a stray mark. It goes like a block a box
        # took, with the edit on the drop, where the page offers its
        # Undo; the other edits of the block wait on it and are not
        # unresolved, because the Undo brings them back into effect.
        # A block a box took goes for the box, whatever a person said.
        by_hand = None if group["excluded"] else group.get("_drop_edit")
        if group["excluded"] or by_hand or not read_back["text"]:
            # A redaction or a mask took the block, a person did, or no
            # engine reads a word there now: the card names the one.
            gone = EDIT_DROPPED if group["excluded"] else EDIT_EMPTY
            for key in ("_section_edit", "_text_edit", "_quote_edit"):
                if group.get(key) and not by_hand:
                    unresolved.append(_unresolved(group[key], gone))
            sequence.append(
                {
                    "dropped": True,
                    "section": group["section"],
                    "blockquote": group["_zone_blockquote"],
                    "kind": read_back["kind"],
                }
            )
            if flow is not None and (item := _flow_item(group, by_hand)):
                flow.append(item)
            entry["dropped"].append(
                {
                    # The place of the drop in the reading order (#375):
                    # it sits after the kept group of this id, or first
                    # on the page when None. The approval reads it to
                    # keep two blocks apart when text went between them.
                    "after": (
                        entry["groups"][-1]["id"] if entry["groups"] else None
                    ),
                    "section": group["section"],
                    "band": group["band"],
                    "column": group["column"],
                    "engines": {
                        name: unit["ids"]
                        for name, unit in group["engines"].items()
                    },
                    "box_pt": group["box_pt"],
                    "reason": (
                        (group["reason"] or DROP_EXCLUDED)
                        if group["excluded"]
                        else (DROP_HUMAN if by_hand else DROP_EMPTY)
                    ),
                    "partial": group["partial"] and not by_hand,
                    "picture_partial": (
                        group.get("picture_partial", False) and not by_hand
                    ),
                    "bracket": any(
                        unit.get("bracket")
                        for unit in group["engines"].values()
                    ),
                    # Whether a majority of the engines read the words
                    # the verdict took alike (``_dropped_alike``): on a
                    # drop where the detections drew nothing, the sign
                    # of a column they missed rather than bleed-through.
                    "agreed": _dropped_alike(group),
                    # The edit that took the block out, for its Undo.
                    "edit": (
                        {
                            "id": by_hand["id"],
                            "by": by_hand["by"],
                            "at": by_hand["at"],
                        }
                        if by_hand
                        else None
                    ),
                }
            )
            continue
        human = None
        written = group.get("_text_edit")
        if written:
            # The curator judged the text they saw. When the engines
            # now read other words, that judgement is of a text that is
            # not there, and the edit waits for a person.
            if compare_text(written["base_text"]) != compare_text(
                read_back["text"]
            ):
                unresolved.append(_unresolved(written, EDIT_BASE_CHANGED))
            else:
                read_back = _human_read(read_back, written, group["engines"])
                human = {
                    "edit_id": written["id"],
                    "by": written["by"],
                    "at": written["at"],
                    "base_text": written["base_text"],
                }
        quote_span = None
        quote = group.get("_quote_edit")
        if quote and quote.get("span") is not None:
            # The span is offsets into the text the curator saw, so the
            # text must be that text to the character (#419): the key
            # of the vote folds quotes and would move them.
            if quote["base_text"] != read_back["text"]:
                unresolved.append(_unresolved(quote, EDIT_BASE_CHANGED))
                quote = None
            else:
                quote_span = [int(v) for v in quote["span"]]
                group["blockquote"] = False
        name = group["section"]
        stamped = _take_zone(group, open_zones)
        start = offsets[name]
        end = start + len(read_back["text"])
        offsets[name] = end + len(PARAGRAPH_GAP)
        parts[name].append(read_back["text"])
        entry["groups"].append(
            {
                "id": len(entry["groups"]),
                "band": group["band"],
                "column": group["column"],
                "section": name,
                "footnote_doubt": group["footnote_doubt"],
                "footnote_by": _footnote_labellers(group),
                "blockquote": group["blockquote"],
                "quote_span": quote_span,
                "quote_edit": (quote or {}).get("id"),
                "syllabus_start": stamped,
                "list_by": list_readers(group),
                "box_pt": group["box_pt"],
                "start": start,
                "end": end,
                "agreement": read_back["agreement"],
                "source": read_back["source"],
                # A person's block: the engine its tokens' positions
                # count against (``_human_read``), which the cards read.
                "base": read_back.get("base"),
                "agreeing": read_back["agreeing"],
                "alignment_iou": group["alignment_iou"],
                "weak": group["weak"],
                "page_scale": group["page_scale"],
                "silent": read_back["silent"],
                "n_low_confidence": read_back["n_low_confidence"],
                "level": None,
                "human": human,
                "section_edit": (group.get("_section_edit") or {}).get("id"),
                "tokens": read_back["tokens"],
                "text": read_back["text"],
                # The formatting (#404): the marks are offsets into
                # this group's own ``text``, the convention of
                # ``start`` and ``end`` over the page's.
                "kind": read_back["kind"],
                "list": read_back["list"],
                "marks": read_back["marks"],
                # Set by :func:`mark_run_ons` (#718), which reads the
                # pages of the opinion together.
                "run_on": False,
                "engines": {
                    name: {
                        "ids": unit["ids"],
                        "box_pt": unit["box_pt"],
                        "text": unit["text"],
                        # Why a silent engine is silent, when the
                        # verdict took its reading: the viewer's note
                        # tells it from an engine that read nothing.
                        "excluded": (
                            (unit["reason"] or DROP_EXCLUDED)
                            if unit["excluded"]
                            else None
                        ),
                        # How many things a box hid in this reading
                        # were taken out (``_uncover``): a count, never
                        # the words, which are under a redaction.
                        "uncovered": unit.get("uncovered") or 0,
                    }
                    for name, unit in group["engines"].items()
                },
            }
        )
        sequence.append(entry["groups"][-1])
        if flow is not None and (
            item := _flow_item(group, None, entry["groups"][-1])
        ):
            flow.append(item)
        if read_back["kind"] == markup.TABLE:
            entry["groups"][-1]["table"] = read_back["table"] or []
        entry["counts"][read_back["agreement"]] += 1
        entry["counts"]["low_confidence"] += read_back["n_low_confidence"]
        if read_back["silent"]:
            entry["counts"]["silent"] += 1
        level = disagreement_level(entry["groups"][-1], len(pages))
        entry["groups"][-1]["level"] = level
        if level:
            entry["counts"]["differing"] += 1
            entry["counts"][level] += 1
        if level == BLOCKING and read_back["agreement"] == SINGLE:
            entry["counts"]["single_engine"] += 1
        if level == BLOCKING and read_back["agreement"] in (VOTED, HUMAN):
            entry["counts"]["no_majority"] += 1
        if name == FOOTNOTES:
            entry["counts"]["footnote_groups"] += 1
        if group["footnote_doubt"]:
            entry["counts"]["footnote_doubt"] += 1

    # A picture goes to the footnotes like a block (#486), so it is in
    # the ``below`` of a block above it and has one of its own.
    for group in entry["groups"]:
        if group["section"] == BODY:
            group["below"] = blocks_below(entry["groups"], group)
    entry["text"] = PARAGRAPH_GAP.join(parts[BODY])
    entry["footnotes"] = PARAGRAPH_GAP.join(parts[FOOTNOTES])
    entry["syllabus_doubt"] = syllabus_doubts(
        entry["groups"], entry["zones"][SYLLABUS]
    )
    entry["counts"]["syllabus_doubt"] = len(entry["syllabus_doubt"])
    entry["blockquotes"] = blockquote_runs(sequence)
    entry["counts"]["blockquotes"] = len(entry["blockquotes"])
    entry["lists"] = list_runs(sequence)
    _outside_lists(entry["groups"], entry["lists"])
    entry["counts"]["lists"] = len(entry["lists"])
    entry["counts"]["blockquote_lists"] = sum(
        1 for run in entry["blockquotes"] if run["list_groups"]
    )
    entry["counts"]["groups"] = len(entry["groups"])
    entry["counts"]["dropped"] = len(entry["dropped"])
    # A partial drop of a group that lost a bracket token is the
    # bracket, and the card would say nothing new (#419): the PDF shows
    # the box and the count stays here.
    entry["counts"]["partial"] = sum(
        1
        for drop in entry["dropped"]
        if drop["partial"] and not drop["bracket"]
    )
    entry["counts"]["partial_bracket"] = sum(
        1 for drop in entry["dropped"] if drop["partial"] and drop["bracket"]
    )
    entry["counts"]["figure_partial"] = sum(
        1 for drop in entry["dropped"] if drop.get("picture_partial")
    )
    entry["counts"]["undetected"] = sum(
        1
        for drop in entry["dropped"]
        if drop["reason"] == opinion_ocr.UNDETECTED
    )
    entry["counts"]["undetected_agreed"] = sum(
        1
        for drop in entry["dropped"]
        if drop["reason"] == opinion_ocr.UNDETECTED and drop.get("agreed")
    )
    entry["unresolved_edits"] = unresolved
    entry["counts"]["unresolved_edits"] = len(unresolved)
    return entry


def _flow_item(
    group: dict, by_hand: dict | None, kept: dict | None = None
) -> dict | None:
    """Return the entry of one block in the body's flow, or None.

    The flow is what :func:`mark_run_ons` reads across a break: the
    opinion's own text blocks of the body band of the body section, in
    reading order, kept or under a redaction. The running head and the
    foot are other bands, the footnotes are another section with a flow
    of their own, and a picture holds no sentence. A block a person
    took out, the page number, a block the frame took, a redaction
    over no word (a key symbol) and the words under a margin box are
    not text of the flow.

    Nor is the neighbour's text. On a page two opinions share, most of
    the neighbour is under its mask, but a redaction over one of its
    blocks names itself first (``opinion_ocr.verdict``). The columns of
    an opinion's last page are balanced, so the next opinion's headnote
    sits at the foot of the left column and this opinion's text goes on
    at the top of the right one: read as this opinion's, a run-on that
    is none. The verdict says ``outside`` on such a redaction, and the
    block is left out.

    :param group: One placed group of :func:`build_page`.
    :param by_hand: The edit that dropped the group, or None.
    :param kept: The group's entry in the page, or None for a drop.
    :returns: ``{group, box_pt, column, lower, open}``, with the
        page's entry under ``group`` or None for a redacted block; None
        for a block outside the flow.
    :rtype: dict | None
    """
    if (
        group["section"] != BODY
        or group["band"] != "body"
        or group.get("figure")
    ):
        return None
    if kept is not None:
        return {
            "group": kept,
            "box_pt": group["box_pt"],
            "column": group["column"],
            "lower": opens_low(kept["text"]),
            "open": ends_open(kept["text"]),
        }
    if by_hand or not group["excluded"] or group["reason"] != "redaction":
        return None
    units = list(group["engines"].values())
    if any(unit.get("hidden_outside") for unit in units) or not any(
        unit.get("hidden_text") for unit in units
    ):
        return None
    return {
        "group": None,
        "box_pt": group["box_pt"],
        "column": group["column"],
        # One engine is enough: the engines cut a column into blocks
        # at different places, and the cut that shows the run-on is
        # the one to act on.
        "lower": any(unit.get("hidden_lower") for unit in units),
        "open": any(unit.get("hidden_open") for unit in units),
    }


def _in_columns(flow: list[dict]) -> list[dict]:
    """Return a page's flow with its columns told from the blocks.

    :func:`column_boundary` names no column on a page with fewer than
    two blocks on either side, so a column that is one long block (a
    headnote that fills it, a paragraph that fills it) reads as a page
    of one column, in order of height, and its column break is never
    compared. Here the flow's own boxes say it: every block lies wholly
    on one side of the middle of their extent, both sides hold a block,
    and the right side starts above the foot of the left one, which is
    what a second column does and a block lower on the page does not.
    Such a flow is returned in reading order, the left side from the
    top and then the right side, each block with its column.

    :param flow: One page's flow, as :func:`build_page` fills it.
    :returns: The flow as it is when a block has a column or the
        blocks do not make two sides; else copies of its entries in
        reading order, with ``column``. The copies share ``group``.
    :rtype: list[dict]
    """
    if not flow or any(item["column"] for item in flow):
        return flow
    boxes = [item["box_pt"] for item in flow]
    if not all(boxes):
        return flow
    middle = (min(b[0] for b in boxes) + max(b[2] for b in boxes)) / 2
    left = [item for item in flow if item["box_pt"][2] <= middle]
    right = [item for item in flow if item["box_pt"][0] >= middle]
    if not left or not right or len(left) + len(right) != len(flow):
        return flow
    if min(item["box_pt"][1] for item in right) >= max(
        item["box_pt"][3] for item in left
    ):
        return flow
    return [
        {**item, "column": column}
        for column, side in (("L", left), ("R", right))
        for item in sorted(side, key=lambda item: item["box_pt"][1])
    ]


def mark_run_ons(flows: list[list[dict]]) -> int:
    """Mark the kept blocks a redacted block runs on into, or from.

    A block of the print can run past the foot of a column and go on at
    the top of the next column or page (#718). Each part is a block of
    its own here, judged against the boxes of its own place, so a
    redaction drawn over one part alone leaves the other part in the
    text and no other check asks. This one reads every break of the
    body's flow (:func:`_flow_item`): the last block of the left column
    against the first of the right one, and the last block of a page
    against the first of the next. A page whose blocks got no column
    is read by its boxes (:func:`_in_columns`). When exactly one of the two is under
    a redaction and the words run on (the first block stops inside a
    sentence, :func:`ends_open`, and the second starts in lower case,
    :func:`opens_low`), the kept one gets ``run_on``.

    Both directions count: a box that stops at the foot of a column,
    and a box that starts at the top of one. A block that goes on with
    a capital letter or a number is not seen, and a headnote that ends
    where its column does pairs with nothing, because it ends in a full
    stop.

    :param flows: One list per page of the opinion, in page order, as
        :func:`build_page` fills them.
    :returns: How many groups were marked.
    :rtype: int
    """
    count = 0
    flows = [_in_columns(flow) for flow in flows]
    for index, flow in enumerate(flows):
        breaks = [
            (tail, head)
            for tail, head in zip(flow, flow[1:])
            if tail["column"] == "L" and head["column"] == "R"
        ]
        following = flows[index + 1] if index + 1 < len(flows) else []
        if flow and following:
            breaks.append((flow[-1], following[0]))
        for tail, head in breaks:
            if (tail["group"] is None) == (head["group"] is None):
                continue
            kept = tail["group"] or head["group"]
            if kept["run_on"]:
                continue
            if tail["open"] and head["lower"]:
                kept["run_on"] = True
                count += 1
    return count


def _figure_entry(group: dict, group_id: int, offset: int) -> dict:
    """Return the document entry of one picture group (#463).

    The shape of a text group, so every reader of the groups reads it,
    with no text: ``start`` and ``end`` are the place in the text of
    its section the picture sits at, and that text takes no paragraph
    for it. A picture in the footnotes is part of the note it follows
    (#486), the rule of a group with no label.
    ``figure`` holds the box and the size the picture has on the page,
    which the cut and the approved text read. It has no ``level``: the
    engines vote on no text here.

    :param group: The picture group of :func:`align_page`.
    :param group_id: Its id in the page.
    :param offset: The offset it sits at, in the text of its section.
    :returns: The entry.
    :rtype: dict
    """
    box = group["box_pt"]
    engines = _ranked(group["engines"])
    name = group["section"]
    return {
        "id": group_id,
        # In the body, the body band whatever band it sits in: the
        # approved text reads the body band alone, and a picture at the
        # head or the foot of a page is still a picture of the opinion,
        # cut and paid for. The footnotes have one band of their own.
        "band": "body" if name == BODY else group["band"],
        "column": group["column"],
        "section": name,
        "footnote_doubt": False,
        "footnote_by": [],
        "blockquote": False,
        "quote_span": None,
        "quote_edit": None,
        "syllabus_start": False,
        "list_by": [],
        "box_pt": box,
        "start": offset,
        "end": offset,
        "agreement": UNANIMOUS if len(engines) > 1 else SINGLE,
        "source": engines[0],
        "agreeing": engines,
        "alignment_iou": group["alignment_iou"],
        "weak": group["weak"],
        "page_scale": group["page_scale"],
        "silent": [],
        "n_low_confidence": 0,
        "level": None,
        "human": None,
        "section_edit": (group.get("_section_edit") or {}).get("id"),
        "tokens": [],
        "text": "",
        "kind": markup.FIGURE,
        "list": None,
        "marks": [],
        "figure": {
            "width_pt": round(box[2] - box[0], 2),
            "height_pt": round(box[3] - box[1], 2),
        },
        "engines": {
            name: {
                "ids": unit["ids"],
                "box_pt": unit["box_pt"],
                "text": "",
            }
            for name, unit in group["engines"].items()
        },
    }


def _no_group(entry: dict, edits: list[dict]) -> None:
    """Say that no edit of a page with no group landed (#376)."""
    entry["unresolved_edits"] = [
        _unresolved(edit, EDIT_NO_GROUP) for edit in edits
    ]
    entry["counts"]["unresolved_edits"] = len(entry["unresolved_edits"])


def _differs(group: dict, engines: int) -> bool:
    """Return whether the engines did not read one group alike.

    One rule for the card of the findings and for the entry of
    ``OpinionText.disagreements``, which must count the same places.

    A group **no** other engine has a box for counts too: one engine
    read a block and the other drew nothing there, which is a place a
    person must look at, and it is the shape a page one engine did not
    read takes on every group of it.

    :param group: One group of the document.
    :param engines: How many engines the document holds.
    :returns: Whether it is a disagreement.
    :rtype: bool
    """
    if group["agreement"] == HUMAN:
        # A person wrote this text against the page (#376), and
        # vouched for the words they changed: a word the vote left
        # open, or settled over one engine, that they left as it was
        # is still that (``_kept_open``).
        return bool(group.get("n_low_confidence")) or any(
            token.get("majority") or token.get("gap") or token.get("gap_after")
            for token in group.get("tokens") or []
        )
    if group["agreement"] in (MAJORITY, VOTED) or group.get("silent"):
        return True
    return len(group.get("engines") or {}) < engines


def disagreement_level(group: dict, engines: int) -> str | None:
    """Return the risk of one group: ``BLOCKING``, ``WARNING`` or None.

    **The one rule** of the three cards of a disagreement, of the level
    of an ``OpinionText.disagreements`` entry, and of the colour and the
    badge of the review page, which reads ``level`` off the group and
    derives nothing (#419).

    **The word is the unit.** A place one engine alone read
    (``SINGLE``) blocks: nothing confirms its words. A place no full
    reading of which held a majority (``VOTED``) blocks only where the
    word vote left a word no two engines agree on
    (``n_low_confidence``): a block of a hundred words that the engines
    split three ways over one spelling and one quote mark is settled
    word for word, and a block whose every word a majority settled is
    the same fact as a block a majority read whole. A block a person
    wrote (``HUMAN``) blocks for the open words they left as they
    were, warns for the majority words they left, and for nothing
    else. An open word whose readings differ only in spacing,
    punctuation, quote marks or capitals (``blocking_types.MINOR``)
    blocks nothing while the text holds one of the agreeing readings
    (``blocking_types.settles_minor``): a group whose every open word
    is settled so warns.
    Every other place :func:`_differs` answers for is a warning.

    :param group: One group of the document.
    :param engines: How many engines the document holds.
    :returns: The level, or None when the engines read it alike.
    :rtype: str | None
    """
    if not _differs(group, engines):
        return None
    if group["agreement"] == SINGLE:
        return BLOCKING
    if group["agreement"] in (VOTED, HUMAN) and group.get("n_low_confidence"):
        return WARNING if _open_words_minor(group) else BLOCKING
    return WARNING


def _open_words_minor(group: dict) -> bool:
    """Return whether every open word of a voted group is minor.

    The open words are the blocking review's word cards of the group
    (``blocking_review.open_words``), and a block with more of them
    than ``MANY_OPEN_WORDS`` is judged whole, as its one card is. Each
    is minor when ``blocking_types.type_of`` names a reason of
    ``blocking_types.MINOR``: two readings agree in their letters and
    digits. A group with no word card to judge stays blocking.

    :param group: One voted or human group with open words.
    :returns: Whether the group warns instead of blocking.
    :rtype: bool
    """
    # Imported here: ``blocking_review`` reads this module.
    from scanning import blocking_review, blocking_types

    engines = group.get("engines")
    if not isinstance(engines, dict) or not all(
        isinstance(unit, dict) and "text" in unit for unit in engines.values()
    ):
        # No readings to judge: the open count alone blocks.
        return False
    words = blocking_review.open_words(group)
    if not words:
        return False
    # Minor, and the text already holds a reading of the agreeing ones
    # (``blocking_types.settles_minor``): a text that holds the odd
    # engine's word (``hold`` beside two ``held``) still blocks.
    if len(words) > blocking_review.MANY_OPEN_WORDS:
        readings = [
            group["engines"][name]["text"]
            for name in blocking_review._present(group)
        ]
        return blocking_types.settles_minor(readings, group.get("text") or "")
    return all(
        blocking_types.settles_minor(
            [r["word"] for r in word["readings"]],
            "" if word.get("gap") else word.get("token") or "",
        )
        for word in words
    )


def build_document(
    opinion: Opinion,
    documents: dict[str, dict],
    edits: list[dict] | None = None,
    edit_revision: int = 0,
) -> dict:
    """Return the ensemble document of one opinion.

    An edit lands on the page of its address (#376), whatever the page
    of the opinion is now: a moved boundary moves ``page_in_opinion``
    and not the address. An edit whose address is no page of the
    opinion is in the document's own ``unresolved_edits``.

    :param opinion: The row.
    :param documents: ``{engine: the opinion document of that engine}``.
    :param edits: :func:`edit_entries`.
    :param edit_revision: The ``Opinion.edit_revision`` the edits were
        read at.
    :returns: The document.
    :rtype: dict
    :raises EnsembleError: When an engine document lacks a page of the
        opinion.
    """
    engines = [name for name in opinion_ocr.ENGINES if name in documents]
    if not engines:
        raise EnsembleError("this opinion has no engine document", NO_ENGINE)
    by_page: dict[str, dict[int, dict]] = {}
    for engine in engines:
        by_page[engine] = {
            page.get("page_in_opinion"): page
            for page in documents[engine].get("pages") or []
            if isinstance(page, dict)
        }

    by_address: dict[tuple, list[dict]] = {}
    for edit in edits or []:
        address = (edit["source_edit_id"], edit["source_page"])
        by_address.setdefault(address, []).append(edit)

    pages = []
    flows: list[list[dict]] = []
    counts = _counts()
    for page_in_opinion in range(opinion.page_count):
        of_page = {}
        for engine in engines:
            page = by_page[engine].get(page_in_opinion)
            if page is None:
                raise EnsembleError(
                    f"the {engine} document has no page "
                    f"{page_in_opinion + 1} of this opinion",
                    SHORT_DOCUMENT,
                )
            of_page[engine] = page
        address = detections.source_of_entry(of_page[engines[0]])
        flows.append([])
        entry = build_page(
            of_page, page_in_opinion, by_address.pop(address, []), flows[-1]
        )
        pages.append(entry)
    # The run-ons are read across the pages (#718), so they are marked
    # once every page is built, and counted before the document's sums.
    # A document of the glue before the ``outside`` of a redaction
    # cannot tell the neighbour's headnote from this opinion's, so its
    # opinion is not read until it is glued again.
    if all(
        (documents[engine].get("schema_version") or 0) >= RUN_ON_GLUE
        for engine in engines
    ):
        mark_run_ons(flows)
    for entry in pages:
        entry["counts"]["run_on"] = sum(
            1 for group in entry["groups"] if group.get("run_on")
        )
        for key, value in entry["counts"].items():
            counts[key] += value
    homeless = [
        _unresolved(edit, EDIT_NO_PAGE)
        for page_edits in by_address.values()
        for edit in page_edits
    ]
    counts["unresolved_edits"] += len(homeless)

    return {
        "schema_version": SCHEMA_VERSION,
        "scan_pk": opinion.scan_id,
        "opinion": {
            "first_printed_page": opinion.first_printed_page,
            "index_in_page": opinion.index_in_page,
            "last_printed_page": opinion.last_printed_page,
            "page_count": opinion.page_count,
            "glue_revision": opinion.glue_revision,
        },
        "apply_run": (opinion.apply_run.label if opinion.apply_run_id else ""),
        "engines": engines,
        "params": {
            "overlap": OVERLAP,
            "max_area": MAX_AREA,
            "weak_iou": WEAK_IOU,
        },
        "generated_at": timezone.now().isoformat(),
        "edit_revision": edit_revision,
        "unresolved_edits": homeless,
        "pages": pages,
        "counts": counts,
    }


# ---------------------------------------------------------------------------
# The keys and the ledger
# ---------------------------------------------------------------------------


def document_key(opinion: Opinion, edit_revision: int | None = None) -> str:
    """Return the S3 key of one opinion's ensemble document.

    The key carries the edit revision the document was built at (#376):
    two builds a second apart over two edits must not write one key,
    or the last upload and the last stamp can name two documents. A
    reader passes nothing and reads the stamped build.

    :param opinion: The row.
    :param edit_revision: The build's revision; None reads the stamp,
        ``Opinion.ensemble_edit_revision``.
    :returns: The key.
    :rtype: str
    """
    if edit_revision is None:
        edit_revision = opinion.ensemble_edit_revision
    name = DOCUMENT if not edit_revision else f"ensemble.e{edit_revision}.json"
    prefix = s3_sync.s3_processing_prefix(opinion.scan)
    return f"{prefix}{opinion.glue_prefix}{name}"


def is_written(opinion: Opinion) -> bool:
    """Return whether the ensemble describes the documents that exist.

    **The one rule**, read off the row and never off the bucket. Both
    stamps must name the live revision: an ensemble of the documents of
    an older revision is not the text of this opinion.

    :param opinion: The row.
    :returns: Whether the text is current.
    :rtype: bool
    """
    return (
        opinion_ocr.is_written(opinion)
        and opinion.ensemble_revision is not None
        and opinion.ensemble_revision == opinion.ocr_glue_revision
    )


def min_engines() -> int:
    """Return how many engine documents the pass waits for.

    :returns: ``settings.OPINION_ENSEMBLE_MIN_ENGINES``.
    :rtype: int
    """
    return int(getattr(settings, "OPINION_ENSEMBLE_MIN_ENGINES", 3))


def due(limit: int | None = None):
    """Return the rows that owe their ensemble, as a queryset.

    A row whose OCR glue is written at the live revision, that holds
    at least :func:`min_engines` engine documents, that is neither
    ``ERROR`` nor ``TEXT_REVIEW_DONE``, that has attempts left, and
    whose ensemble stamp is not the OCR glue's, or whose edit stamp is
    not the edit revision (#376). The scan must be in
    ``REDACTION_REVIEW_DONE``: a volume an admin sent back writes no
    text while it is back.

    An approved row is out for the reason ``opinion_ocr.reglue`` and
    ``opinions.create_rows`` leave it alone: a person read its text
    and said it is right, and nothing derived writes over that.

    :param limit: How many rows to take, newest scan first.
    :returns: The queryset.
    """
    rows = Opinion.objects.filter(
        OPINION_ENSEMBLE_OWED,
        scan__status=Status.REDACTION_REVIEW_DONE,
        ocr_engine_count__gte=min_engines(),
    ).order_by(*OPINION_PASS_ORDER)
    return rows[:limit] if limit else rows


def record_failure(opinion: Opinion, message: str) -> None:
    """Spend one attempt on the row, and end it at the cap.

    :param opinion: The row.
    :param message: What failed, for ``error_message``.
    :return: None.
    """
    Opinion.objects.filter(pk=opinion.pk).update(
        ensemble_attempts=F("ensemble_attempts") + 1
    )
    # The message is shared with every work that prepares the review,
    # so this one never writes over another work's ERROR: a row the
    # PDF pass ended must keep the reason it ended, which is the only
    # record an operator has.
    Opinion.objects.filter(pk=opinion.pk).exclude(
        Q(status=OpinionReviewStatus.ERROR)
        & ~Q(error_message__startswith=MESSAGE_PREFIX)
    ).update(error_message=f"{MESSAGE_PREFIX}{message}")
    ended = (
        Opinion.objects.filter(
            pk=opinion.pk, ensemble_attempts__gte=MAX_ATTEMPTS
        )
        .exclude(status=OpinionReviewStatus.TEXT_REVIEW_DONE)
        .update(status=OpinionReviewStatus.ERROR)
    )
    if ended:
        logger.error(
            "%s of scan %s: the ensemble failed %d times; the row is ERROR "
            "until the next approval. Last: %s",
            opinion,
            opinion.scan_id,
            MAX_ATTEMPTS,
            message,
        )
    else:
        logger.warning(
            "%s of scan %s: the ensemble failed: %s",
            opinion,
            opinion.scan_id,
            message,
        )


# ---------------------------------------------------------------------------
# The rows
# ---------------------------------------------------------------------------


def _address(page: dict) -> tuple[int | None, int | None]:
    """Return the durable address of one page of the corrected volume.

    ``detections.source_of_entry`` is the one rule for this shape, and
    it is called and never copied: the apply writes the page of an
    edit 0-based inside that edit's shard (a rotation writes 0), and
    every stored address is 1-based. A copy of the rule here would put
    the ``OpinionText`` row one page below the ``Detection``, the
    boundary and the opinion at the same address.

    :param page: One page of the document.
    :returns: ``(the page edit's pk or None, the 1-based page of its
        source)``.
    :rtype: tuple[int | None, int | None]
    """
    return detections.source_of_entry(page)


#: The fields :func:`write_rows` writes over on a page's row: the cache
#: of the documents, never ``human_text`` or its stamps.
WRITTEN_TEXT_FIELDS = (
    "text",
    "footnotes",
    "disagreements",
    "marks",
    "source_edit",
    "source_page",
    "page_index",
    "apply_run",
    "date_modified",
)


def write_rows(opinion: Opinion, document: dict) -> int:
    """Write the ``OpinionText`` rows of one opinion.

    One row per page. ``text``, ``footnotes``, ``disagreements`` and
    ``marks`` are written again at every run, because they are a cache
    of the documents; nothing here reads or writes ``human_text``,
    which is the truth.

    :param opinion: The row.
    :param document: :func:`build_document`.
    :returns: How many rows were written.
    :rtype: int
    """
    rows = []
    for page in document["pages"]:
        source_edit_id, source_page = _address(page)
        rows.append(
            OpinionText(
                opinion=opinion,
                page_in_opinion=page["page_in_opinion"],
                text=page["text"],
                footnotes=page.get("footnotes") or "",
                disagreements=_disagreements(page),
                marks=_marks(page),
                source_edit_id=source_edit_id,
                source_page=source_page,
                page_index=page["page_index"],
                apply_run_id=opinion.apply_run_id,
            )
        )
    # One statement for every page, under the opinion's row lock
    # (#603): a page's row is written over on ``unique_opinion_page``,
    # and the fields a person writes are not among the ones updated.
    OpinionText.objects.bulk_create(
        rows,
        update_conflicts=True,
        unique_fields=["opinion", "page_in_opinion"],
        update_fields=WRITTEN_TEXT_FIELDS,
    )
    written = len(rows)
    # A row of a page the opinion no longer has. An opinion does grow
    # shorter: ``opinions.create_rows`` writes ``page_count`` again on
    # a matched row, so a boundary a curator moves up takes a page off
    # the end. The derived text of that page goes, and a row a curator
    # typed stays: ``human_text`` is the truth and nothing discards it
    # (#335).
    OpinionText.objects.filter(
        opinion=opinion,
        page_in_opinion__gte=len(document["pages"]),
        human_text="",
    ).delete()
    return written


def _marks(page: dict) -> list[dict]:
    """Return the marks of a page in the offsets of its two texts.

    Each group's marks plus the group's ``start``; ``section`` names
    the field the offsets point into, as a ``disagreements`` entry
    does (#399, #404). One ``blockquote`` mark per run of
    :func:`blockquote_runs`, over the body text (#411), and one ``ul``
    or ``ol`` mark per run of :func:`list_runs` (#428). The body marks
    come first, in the order of ``start``, and the block marks that
    start together outermost first and before an inline mark, the
    order :func:`markup.serialize` nests them in.

    :param page: One page of the document.
    :returns: ``[{start, end, kind, section}]``.
    :rtype: list[dict]
    """
    inline = [
        {
            "start": group["start"] + mark["start"],
            "end": group["start"] + mark["end"],
            "kind": mark["kind"],
            "section": group.get("section") or BODY,
        }
        for group in page["groups"]
        for mark in group.get("marks") or []
    ]
    blocks = [
        {
            "start": run["start"],
            "end": run["end"],
            "kind": markup.BLOCKQUOTE,
            "section": BODY,
        }
        for run in page.get("blockquotes") or []
    ] + [
        {
            "start": run["start"],
            "end": run["end"],
            "kind": run["type"],
            "section": BODY,
        }
        for run in page.get("lists") or []
    ]
    # A stable sort: the inline marks that start together keep the
    # order the group wrote them in, and the block marks go outermost
    # first.
    return sorted(
        blocks + inline,
        key=lambda mark: (
            mark["section"] != BODY,
            mark["start"],
            (
                markup.BLOCK_MARKS.index(mark["kind"])
                if mark["kind"] in markup.BLOCK_MARKS
                else len(markup.BLOCK_MARKS)
            ),
        ),
    )


def _disagreements(page: dict) -> list[dict]:
    """Return one entry per place the engines did not all agree.

    ``section`` names the field of the row the offsets point into
    (#399): ``text`` for the body, ``footnotes`` for the footnotes. A
    group of a document older than the sections is body text.

    :param page: One page of the document.
    :returns: ``[{start, end, section, agreement, level, variants}]``.
    :rtype: list[dict]
    """
    engines = len(page.get("engines") or [])
    return [
        {
            "start": group["start"],
            "end": group["end"],
            "section": group.get("section") or BODY,
            "agreement": group["agreement"],
            "level": disagreement_level(group, engines),
            "variants": {
                name: unit["text"] for name, unit in group["engines"].items()
            },
        }
        for group in page["groups"]
        if _differs(group, engines)
    ]


# ---------------------------------------------------------------------------
# The findings
# ---------------------------------------------------------------------------


def rebuild_findings(opinion: Opinion, document: dict) -> int:
    """Write the findings of the ensemble again, from the document.

    **The one writer** of :data:`ENSEMBLE_CHECKS`. It deletes and
    writes those checks alone, so the two stale checks of
    ``opinions.create_rows`` stay where they are. A standing dismissal
    of the same page and check mutes the new card, the rule of
    ``findings.resolve``; nothing deletes a dismissal.

    :param opinion: The row.
    :param document: :func:`build_document`.
    :returns: How many findings were written.
    :rtype: int
    """
    OpinionFinding.objects.filter(
        opinion=opinion, check_name__in=ENSEMBLE_CHECKS
    ).delete()
    standing = {
        (row.page_in_opinion, row.check_name): row
        for row in OpinionFindingDismissal.objects.filter(
            opinion=opinion, withdrawn_at__isnull=True
        )
    }
    cards = []
    if document.get("unresolved_edits"):
        cards.append(
            _card(
                opinion,
                None,
                OpinionCheck.UNRESOLVED_EDIT,
                Issue.Severity.ERROR,
                _unresolved_message(document["unresolved_edits"]),
                standing,
            )
        )
    # The footnotes of the opinion before, on a first page it ends on
    # (#457): the page shows them and the approved text leaves them
    # out, by the rule the approval runs, so the card and the text
    # cannot disagree. It informs alone and no answer keeps a note.
    foreign = paragraphs.foreign_footnotes(document)
    if foreign:
        cards.append(
            _card(
                opinion,
                foreign[0]["pages"][0],
                OpinionCheck.FOREIGN_FOOTNOTES,
                Issue.Severity.WARNING,
                _foreign_footnotes_message(foreign),
                standing,
            )
        )
    for page in document["pages"]:
        page_number = page["page_in_opinion"]
        counts = page["counts"]
        # A human edit the text does not hold (#376). Before the
        # unread page, whose ``continue`` writes no other card: an edit
        # on a page nobody read is still a decision nobody sees.
        if page.get("unresolved_edits"):
            cards.append(
                _card(
                    opinion,
                    page_number,
                    OpinionCheck.UNRESOLVED_EDIT,
                    Issue.Severity.ERROR,
                    _unresolved_message(page["unresolved_edits"]),
                    standing,
                )
            )
        # Every group the engines did not read alike (``_differs``) is
        # on one card of its level (``disagreement_level``, #419): a
        # place a majority read is a warning, a place no majority read
        # or one engine alone read is an ERROR, and those are the cards
        # the approval waits on. The three counts add up to the entries
        # of ``OpinionText.disagreements`` for this page, and a card and
        # an entry must not disagree.
        if page.get("error"):
            # The page has no text at all, so it has no group to
            # count and no other card to write.
            cards.append(
                _card(
                    opinion,
                    page_number,
                    OpinionCheck.PAGE_NOT_READ,
                    Issue.Severity.ERROR,
                    _unread_message(page),
                    standing,
                )
            )
            continue
        warning = counts.get(WARNING, 0)
        missing = page.get("missing") or []
        if warning or missing:
            cards.append(
                _card(
                    opinion,
                    page_number,
                    OpinionCheck.ENGINES_DISAGREE,
                    Issue.Severity.WARNING,
                    _disagree_message(warning, missing),
                    standing,
                )
            )
        if counts.get("no_majority"):
            cards.append(
                _card(
                    opinion,
                    page_number,
                    OpinionCheck.NO_MAJORITY,
                    Issue.Severity.ERROR,
                    _no_majority_message(
                        counts["no_majority"], counts["low_confidence"]
                    ),
                    standing,
                )
            )
        if counts.get("single_engine"):
            cards.append(
                _card(
                    opinion,
                    page_number,
                    OpinionCheck.SINGLE_ENGINE,
                    Issue.Severity.ERROR,
                    _single_message(page),
                    standing,
                )
            )
        if counts["partial"]:
            # A box that covers part of a block is either an engine's
            # box running past it or a redaction drawn short, and the
            # second leaves words on the page: the approval waits until
            # a person has looked at the block and dismissed the card.
            cards.append(
                _card(
                    opinion,
                    page_number,
                    OpinionCheck.PARTIAL_REDACTION,
                    Issue.Severity.ERROR,
                    _partial_message(page),
                    standing,
                )
            )
        if counts.get("undetected"):
            # The glue left text out on the detections' word, and the
            # approval waits until a person has looked at the page and
            # dismissed the card: a column the detections missed would
            # be text lost in silence otherwise. The message says when
            # a majority of the engines read a dropped block alike,
            # the shape of such a column rather than of bleed-through.
            cards.append(
                _card(
                    opinion,
                    page_number,
                    OpinionCheck.UNDETECTED_TEXT,
                    Issue.Severity.ERROR,
                    _undetected_message(page),
                    standing,
                )
            )
        if counts.get("footnote_doubt"):
            cards.append(
                _card(
                    opinion,
                    page_number,
                    OpinionCheck.FOOTNOTE_UNSURE,
                    Issue.Severity.WARNING,
                    _footnote_message(page),
                    standing,
                )
            )
        if counts.get("blockquote_lists"):
            cards.append(
                _card(
                    opinion,
                    page_number,
                    OpinionCheck.BLOCKQUOTE_LIST,
                    Issue.Severity.WARNING,
                    _blockquote_list_message(page),
                    standing,
                )
            )
        if counts.get("syllabus_doubt"):
            # The two signals of the syllabus disagree (#518): a
            # warning the reader dismisses, and a log line so the case
            # is looked at later.
            card = _card(
                opinion,
                page_number,
                OpinionCheck.SYLLABUS_UNSURE,
                Issue.Severity.WARNING,
                _syllabus_message(page),
                standing,
            )
            cards.append(card)
            if card.dismissal is None:
                logger.error(
                    "%s of scan %s, page %s: %s",
                    opinion,
                    opinion.scan_id,
                    page_number + 1,
                    card.message,
                )
        if counts.get("run_on"):
            # One part of a block that runs across a break is under a
            # redaction and the other is in the text (#718). The words
            # decide it, so a person looks: a warning.
            cards.append(
                _card(
                    opinion,
                    page_number,
                    OpinionCheck.REDACTION_RUN_ON,
                    Issue.Severity.WARNING,
                    _run_on_message(counts["run_on"]),
                    standing,
                )
            )
        if counts.get("figures") or counts.get("figure_partial"):
            cards.append(
                _card(
                    opinion,
                    page_number,
                    OpinionCheck.FIGURE_TO_CHECK,
                    Issue.Severity.WARNING,
                    _figure_message(page),
                    standing,
                )
            )
    OpinionFinding.objects.bulk_create(cards)
    return len(cards)


#: What took a block out of the text, in words. ``opinion_ocr``
#: writes the three reasons, and a card must not call the mask of the
#: opinion before, or the page number (#396), a redaction.
_REASON_WORDS = {
    "redaction": "a redaction",
    "outside": "the mask of the opinion before",
    opinion_ocr.PAGE_NUMBER: "the page number",
    opinion_ocr.RUNNING_HEAD: "the running head",
    opinion_ocr.UNDETECTED: "no detection",
    DROP_HUMAN: "a person",
}


def _figure_message(page: dict) -> str:
    """Return the line of one ``FIGURE_TO_CHECK`` card (#463).

    Every page with a picture gets one, because a picture's place is a
    box and the engines' text is a block: a block a picture covers in
    part goes whole, and only the PDF shows whether a caption or a line
    of text went with it.

    :param page: One page of the document.
    :returns: The message.
    :rtype: str
    """
    counts = page["counts"]
    figures = counts.get("figures", 0)
    line = (
        f"{figures} picture(s) on this page. Check each against the PDF: "
        "the final text embeds the cut, and the text around it must all "
        "be in the text."
    )
    partial = counts.get("figure_partial", 0)
    if partial:
        line += (
            f" {partial} block(s) the picture covers only in part went "
            "with it: the words outside the picture box are not in the text."
        )
    return line


def _undetected_message(page: dict) -> str:
    """Return the line of one ``UNDETECTED_TEXT`` card.

    The engines read words where the detections drew no column, no
    footnote band and no picture, and the glue left them out
    (``opinion_ocr.UNDETECTED``): the bleed-through of the page
    behind, most days. The card is an ERROR the approval waits on,
    because a column the detections missed is text lost the same way,
    and only the page tells the two apart; it says when the engines
    read a dropped block alike, the sign of such a column.

    :param page: One page of the document.
    :returns: The message.
    :rtype: str
    """
    count = page["counts"]["undetected"]
    agreed = page["counts"].get("undetected_agreed", 0)
    if agreed:
        return (
            f"{count} block(s) on this page lie where the detections drew "
            f"nothing, and were left out; the engines read {agreed} of "
            "them alike, the shape of a column the detections missed. "
            "Look at the page before approving: text there is lost."
        )
    return (
        f"{count} block(s) on this page lie where the detections drew "
        "nothing, and were left out: the bleed-through of the page "
        "behind, as the engines read it. Check that no column of print "
        "is among them."
    )


def _dropped_alike(group: dict) -> bool:
    """Say whether a majority of the engines read a dropped group alike.

    Over the fold of the words the verdict took from each engine's
    reading (``hidden_key`` of :func:`_merge`), never the words. Two
    engines inventing the same text from bleed-through is rare; three
    reading a column the detections missed alike is the rule.

    :param group: The aligned group.
    :returns: Whether a majority of the readings share one key.
    :rtype: bool
    """
    keys = [
        unit.get("hidden_key")
        for unit in group["engines"].values()
        if unit.get("hidden_key")
    ]
    if len(keys) < 2:
        return False
    best = max(keys.count(key) for key in set(keys))
    return best >= 2 and best * 2 > len(keys)


def _unread_message(page: dict) -> str:
    """Return the line of one ``PAGE_NOT_READ`` card.

    :param page: One page of the document.
    :returns: The message.
    :rtype: str
    """
    if page.get("error") == UNMEASURED:
        return (
            "No engine measured this page, so no box of it is in points "
            "and nothing could be aligned. The page has no text."
        )
    return "No engine read this page, so it has no text."


def _run_on_message(count: int) -> str:
    """Return the line of one ``REDACTION_RUN_ON`` card (#718).

    :param count: The groups of the page :func:`mark_run_ons` marked.
    :returns: The message.
    :rtype: str
    """
    return (
        f"{count} block(s) on this page read as one text with a redacted "
        "block across a column or page break, and no redaction covers "
        "them. Check that the redaction covers the whole block."
    )


def _partial_message(page: dict) -> str:
    """Return the line of one ``PARTIAL_REDACTION`` card.

    The reason is read off the drops the count came from: a group goes
    when no engine read it clean, and what took it is a redaction, the
    mask of the opinion before or the page number
    (``opinion_ocr.verdict`` writes the three).

    :param page: One page of the document.
    :returns: The message.
    :rtype: str
    """
    count = page["counts"]["partial"]
    reasons = sorted(
        {
            _REASON_WORDS.get(drop["reason"], drop["reason"])
            for drop in page["dropped"]
            # The drops the count holds (#419): a bracket drop is in
            # ``partial_bracket``, and its reason is not this card's.
            if drop["partial"] and not drop.get("bracket")
        }
    )
    said = " or ".join(reasons) or "a box"
    return (
        f"{said[0].upper()}{said[1:]} covers part of {count} block(s) on "
        "this page. The whole block is out of the text."
    )


def _foreign_footnotes_message(foreign: list[dict]) -> str:
    """Return the line of the ``FOREIGN_FOOTNOTES`` card (#457).

    It names the notes by their labels, so the reader finds them on the
    page, and says where they do not go: a note the rule took by
    mistake is one the reader can still report.

    :param foreign: ``paragraphs.foreign_footnotes`` of the document.
    :returns: The message.
    :rtype: str
    """
    labels = [note["label"] for note in foreign if note["label"]]
    rest = any(note["label"] is None for note in foreign)
    named = []
    if rest:
        named.append("the end of a footnote of the page before")
    if labels:
        named.append(
            ("footnote " if len(labels) == 1 else "footnotes ")
            + ", ".join(labels)
        )
    what = " and ".join(named)
    if len(labels) + rest == 1:
        return (
            f"At the foot of this page, {what} belongs to the opinion "
            "before. The page shows it, but the approved text and the "
            "final XML leave it out."
        )
    return (
        f"At the foot of this page, {what} belong to the opinion before. "
        "The page shows them, but the approved text and the final XML "
        "leave them out."
    )


def _footnote_message(page: dict) -> str:
    """Return the line of one ``FOOTNOTE_UNSURE`` card (#399).

    It names the engines, because the reader judges the label against
    the page: a footnote the detection missed sits in the body text
    until a person moves it.

    :param page: One page of the document.
    :returns: The message.
    :rtype: str
    """
    doubtful = [g for g in page["groups"] if g.get("footnote_doubt")]
    count = (page.get("counts") or {}).get("footnote_doubt") or len(doubtful)
    engines = _ranked(
        {name for group in doubtful for name in group.get("footnote_by") or []}
    )
    named = ", ".join(engines) or "An engine"
    return (
        f"{named} read {count} block(s) of this page as a footnote, but no "
        "footnote detection covers them. They are in the body text."
    )


def _syllabus_message(page: dict) -> str:
    """Return the line of one ``SYLLABUS_UNSURE`` card (#518)."""
    lines = []
    for doubt in page.get("syllabus_doubt") or []:
        if doubt["doubt"] == "heading":
            lines.append(
                f'The heading "{doubt["text"]}" has no SYLLABUS detection: '
                "the final XML opens the syllabus at its words. Draw the "
                "box in step 2 if the model missed it."
            )
        elif doubt["text"]:
            lines.append(
                f'A SYLLABUS detection sits on "{doubt["text"]}", which is '
                "no syllabus heading: the final XML opens the syllabus "
                "there. Move or dismiss the box in step 2 if it is wrong."
            )
        else:
            lines.append(
                "A SYLLABUS detection covers no block of text. Move or "
                "dismiss the box in step 2."
            )
    return " ".join(lines)


#: How many words of a group the ``BLOCKQUOTE_LIST`` card quotes.
_CARD_WORDS = 8


def _blockquote_list_message(page: dict) -> str:
    """Return the line of one ``BLOCKQUOTE_LIST`` card (#411).

    It names the engines and quotes the first words of each list
    group, because the reader judges the tag against the page: the
    model boxes a bullet list or a numbered list as a blockquote, and
    a quote of a statute is a list inside a real blockquote.

    :param page: One page of the document.
    :returns: The message.
    :rtype: str
    """
    listed = {
        group_id
        for run in page["blockquotes"]
        for group_id in run["list_groups"]
    }
    groups = [g for g in page["groups"] if g["id"] in listed]
    engines = _ranked(
        {name for group in groups for name in group.get("list_by") or []}
    )
    starts = "; ".join(
        f'"{" ".join(group["text"].split()[:_CARD_WORDS])}..."'
        for group in groups
    )
    return (
        f"{', '.join(engines)} read {len(groups)} block(s) of a blockquote "
        f"on this page as a list: {starts}. It may be a list and not a "
        "quote. The <blockquote> tag stays."
    )


def _no_majority_message(blocks: int, words: int) -> str:
    """Return the line of one ``NO_MAJORITY`` card (#419).

    :param blocks: How many groups hold a word no two engines agree on.
    :param words: How many words of the page's voted groups no
        majority settled.
    :returns: The message.
    :rtype: str
    """
    said = f"{blocks} block(s) on this page hold "
    said += f"{words} word(s)" if words else "a word"
    return said + " no two engines agree on. Read them against the PDF."


def _single_message(page: dict) -> str:
    """Return the line of one ``SINGLE_ENGINE`` card (#419).

    It names the engine of each block, because the reader judges the
    words of one engine against the page, and no other engine confirms
    them.

    :param page: One page of the document.
    :returns: The message.
    :rtype: str
    """
    alone = [
        group
        for group in page["groups"]
        if group.get("level") == BLOCKING and group["agreement"] == SINGLE
    ]
    count = page["counts"].get("single_engine") or len(alone)
    engines = _ranked({group["source"] for group in alone})
    named = ", ".join(engines) or "one engine"
    return (
        f"{count} block(s) on this page were read by one engine alone "
        f"({named}). Read them against the PDF."
    )


def _disagree_message(differing: int, missing: list[str]) -> str:
    """Return the line of one ``ENGINES_DISAGREE`` card.

    An engine that did not read the page at all is named: the reader
    must know that the text of the page comes from the others, and the
    count alone does not say it.

    :param differing: How many groups a majority read alike, and not
        every engine (the ``WARNING`` level, #419).
    :param missing: The engines whose read of the page failed.
    :returns: The message.
    :rtype: str
    """
    named = ", ".join(missing)
    if missing and not differing:
        return (
            f"{named} did not read this page. The text comes from the "
            "engine(s) that did."
        )
    count = (
        f"The engines differ in {differing} place(s) on this page. A "
        "majority of the engines that read agree in each."
    )
    if missing:
        return f"{named} did not read this page. {count}"
    return count


#: What stopped a human edit, in words (#376).
_EDIT_REASON_WORDS = {
    EDIT_NO_PAGE: "its page is no longer in this opinion",
    EDIT_NO_GROUP: "no block of the text is where it was",
    EDIT_DROPPED: "a redaction or a mask now takes its block out",
    EDIT_EMPTY: "no engine reads a word in its block now",
    EDIT_BASE_CHANGED: "the engines now read other words there",
    EDIT_IN_FOOTNOTES: "its block is in the footnotes, which hold no quote",
}

#: What an edit is, in words.
_EDIT_KIND_WORDS = {
    OpinionEdit.Kind.TEXT: "the text of a block",
    OpinionEdit.Kind.SECTION: "the section of a block",
    OpinionEdit.Kind.ORDER: "the order of the blocks",
    OpinionEdit.Kind.BLOCKQUOTE: "the blockquote of a block",
    OpinionEdit.Kind.DROP: "a block taken out as not text",
}


def _unresolved_line(entry: dict) -> str:
    """Return what one unresolved edit is and why it is out (#376)."""
    kind = _EDIT_KIND_WORDS.get(entry["kind"], entry["kind"])
    who = f" by {entry['by']}" if entry.get("by") else ""
    why = _EDIT_REASON_WORDS.get(entry["reason"], entry["reason"])
    return f"{kind}{who}: {why}"


def _unresolved_message(entries: list[dict]) -> str:
    """Return the line of one ``UNRESOLVED_EDIT`` card (#376).

    :param entries: The ``unresolved_edits`` of a page or a document.
    :returns: The message.
    :rtype: str
    """
    said = "; ".join(_unresolved_line(entry) for entry in entries)
    return (
        f"{len(entries)} human edit(s) are not in the text ({said}). Press "
        "Undo on this card to take an edit back, or edit the block again."
    )


def _card(
    opinion: Opinion,
    page_in_opinion: int | None,
    check: str,
    severity: str,
    message: str,
    standing: dict,
) -> OpinionFinding:
    """Return one finding, muted when a dismissal names it."""
    return OpinionFinding(
        opinion=opinion,
        page_in_opinion=page_in_opinion,
        check_name=check,
        severity=severity,
        message=message,
        dismissal=standing.get((page_in_opinion, check)),
    )


# ---------------------------------------------------------------------------
# The write
# ---------------------------------------------------------------------------


def _is_row_fault(exc: Exception) -> bool:
    """Return whether a failed read is a fact about the row.

    An object that is not there, and an object that is not JSON: both
    say the row must be glued again, and both fail the same way at
    every retry. Everything else is the bucket, and the bucket comes
    back.

    **Known limit**, the one ``opinion_pdf`` documents: a permission
    fault reads as transient here, so a bucket policy that forbids the
    read holds the rows out of ERROR and logs a warning every tick
    instead. That is the safer way round, and the log says so.

    :param exc: What the read raised.
    :returns: Whether the row must answer for it.
    :rtype: bool
    """
    if isinstance(exc, (KeyError, ValueError)):
        return True
    error = (getattr(exc, "response", None) or {}).get("Error") or {}
    return str(error.get("Code", "")) in {"NoSuchKey", "404"}


def _read(key: str, code: str = UNREADABLE) -> dict:
    """Read one JSON object, and say which kind of fault stopped it.

    :param key: The object key.
    :param code: The code of the error a fault of the row raises.
    :returns: The document.
    :rtype: dict
    :raises EnsembleError: When the object is missing or is not JSON.
    :raises TransientFault: When the read itself failed.
    """
    try:
        return s3_sync.download_json_object(key)
    except Exception as exc:
        if _is_row_fault(exc):
            raise EnsembleError(
                f"the object at {key} is not in the bucket, or is not a "
                "document this module can read",
                code,
            )
        raise TransientFault(f"the read of {key} failed: {exc}") from exc


def figures_of(document: dict) -> list[dict]:
    """Return the pictures of an ensemble document, in reading order (#463).

    **The one reader** of the pictures of a text: the cut, the approval
    and the review page walk the same list.

    :param document: The ensemble document.
    :returns: ``{"page_in_opinion", "page_index", "group", "box_pt",
        "width_pt", "height_pt"}`` per picture.
    :rtype: list[dict]
    """
    figures = []
    for page in document.get("pages") or []:
        for group in page.get("groups") or []:
            if group.get("kind") != markup.FIGURE:
                continue
            figures.append(
                {
                    "page_in_opinion": page.get("page_in_opinion"),
                    "page_index": page.get("page_index"),
                    "group": group.get("id"),
                    "box_pt": list(group["box_pt"]),
                    **(group.get("figure") or {}),
                }
            )
    return figures


def figure_digest(document: dict) -> str:
    """Return the digest of the pictures of a document, or blank (#463).

    Over the run and the place of each picture, and nothing else: a
    rebuild that moves a block, or a glue that reads the same pictures,
    keeps the digest, so the cut is not paid again.

    :param document: The ensemble document.
    :returns: A hex digest, or "" when the text holds no picture.
    :rtype: str
    """
    places = sorted(
        (figure["page_index"], [round(v, 1) for v in figure["box_pt"]])
        for figure in figures_of(document)
    )
    if not places:
        return ""
    raw = json.dumps([document.get("apply_run") or "", places])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def read_document(opinion: Opinion) -> dict:
    """Read the stamped ensemble document of one opinion off S3.

    The document the review page draws, so an edit is judged over the
    text the curator saw (#376).

    :param opinion: The row.
    :returns: The document.
    :rtype: dict
    :raises EnsembleError: When the object is missing or is not JSON.
    :raises TransientFault: When the read failed.
    """
    return _read(document_key(opinion))


def load_documents(opinion: Opinion) -> dict[str, dict]:
    """Read one opinion's engine documents off S3.

    The manifest names the engines the glue wrote, so the read asks for
    no file the glue did not write.

    :param opinion: The row.
    :returns: ``{engine: the document}``.
    :rtype: dict[str, dict]
    :raises EnsembleError: When an object is missing or is not a
        document, or when the manifest names no engine this module
        knows.
    :raises TransientFault: When a read failed.
    """
    manifest_key = opinion_ocr.engine_key(opinion, "manifest")
    manifest = _read(manifest_key)
    names = [
        name
        for name in opinion_ocr.ENGINES
        if name in (manifest.get("engines") or {})
    ]
    if not names:
        raise EnsembleError(
            f"the manifest at {manifest_key} names no engine", NO_ENGINE
        )
    documents = {}
    for name in names:
        key = opinion_ocr.engine_key(opinion, name)
        document = _read(key)
        if not isinstance(document, dict) or "pages" not in document:
            raise EnsembleError(
                f"the object at {key} is not a document", UNREADABLE
            )
        documents[name] = document
    return documents


def write(opinion: Opinion, documents: dict[str, dict]) -> dict:
    """Write one opinion's text, findings and ensemble document.

    The document goes up first, then the rows and the findings and the
    stamp in one transaction, under a lock on the row: a revision that
    moved during the write wins the compare-and-swap, the rows and the
    cards go back, and the ensemble is due again.

    :param opinion: The row.
    :param documents: :func:`load_documents`.
    :returns: The document.
    :rtype: dict
    :raises EnsembleError: On a fact about the row.
    :raises TransientFault: When the upload failed.
    :raises RevisionMoved: When the OCR glue wrote again during this
        write, which keeps nothing.
    """
    # A function-level import: ``opinion_figures`` reads this module.
    from scanning import opinion_figures

    # The revision first and the edits second (#376): an edit written
    # between the two reads is in the build and raises the revision, so
    # the swap below fails and the next build holds both.
    edit_revision = (
        Opinion.objects.filter(pk=opinion.pk)
        .values_list("edit_revision", flat=True)
        .first()
        or 0
    )
    document = build_document(
        opinion, documents, edit_entries(opinion), edit_revision
    )
    key = document_key(opinion, edit_revision)
    if not s3_sync.upload_json_object(key, document):
        raise TransientFault(f"the upload to {key} failed")

    try:
        with transaction.atomic():
            # One writer at a time on this row's text. The tick, the
            # button and the command can all be in this block at once,
            # and ``update_or_create`` between two of them is a lost
            # select and an ``IntegrityError``. The lock is held over
            # row writes alone: no HTTP call is inside it.
            before = (
                Opinion.objects.select_for_update()
                .filter(pk=opinion.pk)
                .values_list("ensemble_revision", "ensemble_edit_revision")
                .first()
            )
            write_rows(opinion, document)
            rebuild_findings(opinion, document)
            # The blocking cards as rows, after the findings they hang
            # on. Imported here: ``opinion_cards`` reads this module.
            from scanning import opinion_cards

            opinion_cards.sync(opinion, document)
            digest = opinion_figures.ledger_digest(opinion, document)
            stamped = Opinion.objects.filter(
                pk=opinion.pk,
                ocr_glue_revision=opinion.ocr_glue_revision,
                edit_revision=edit_revision,
            ).update(
                ensemble_revision=opinion.ocr_glue_revision,
                ensemble_edit_revision=edit_revision,
                ensemble_attempts=0,
                # The pictures the text holds (#463): the ledger the
                # cut of ``opinion_figures`` answers. A new digest is a
                # new cut, with a clean count of its faults and no
                # cooldown of the old one; the same digest keeps both,
                # so a rebuild does not reset a cut that fails.
                figure_digest=digest,
                figure_attempts=Case(
                    When(figure_digest=digest, then=F("figure_attempts")),
                    default=Value(0),
                ),
                figures_attempted_at=Case(
                    When(
                        figure_digest=digest,
                        then=F("figures_attempted_at"),
                    ),
                    default=Value(None, output_field=DateTimeField()),
                ),
            )
            if not stamped:
                # The glue wrote the documents again while this ran, or
                # a person wrote an edit (#376), so the rows and the
                # cards above describe inputs that are gone. Take them
                # back and leave the ensemble due.
                raise RevisionMoved(
                    "the OCR glue or a human edit wrote again while the "
                    "text was written"
                )
            opinion.ensemble_revision = opinion.ocr_glue_revision
            opinion.ensemble_edit_revision = edit_revision
            # An ERROR this module wrote is answered by this success:
            # the row is readable again, and the operator who pressed
            # the button or ran the command is the one who decided
            # that. The message says whose ERROR it is, so no other
            # work's failure is cleared here.
            Opinion.objects.filter(
                pk=opinion.pk,
                status=OpinionReviewStatus.ERROR,
                error_message__startswith=MESSAGE_PREFIX,
            ).update(status=OpinionReviewStatus.PROCESSING)
            Opinion.objects.filter(
                pk=opinion.pk, error_message__startswith=MESSAGE_PREFIX
            ).update(error_message="")
    except RevisionMoved:
        logger.info(
            "%s of scan %s: the OCR glue moved while the text was written; "
            "the rows went back and the ensemble is due again",
            opinion,
            opinion.scan_id,
        )
        _drop_unstamped(opinion, key, edit_revision)
        raise
    _drop_superseded(opinion, before, edit_revision)
    return document


def _drop_superseded(
    opinion: Opinion, before: tuple | None, edit_revision: int
) -> None:
    """Delete the document the new stamp replaced, best effort (#376).

    Each build over a new edit revision writes a key of its own, so the
    document of the stamp before it is read by nothing once the row
    names the new one: the stamps only rise, and no build stamps an old
    revision again. Only a document under the same glue prefix is this
    function's; the folder of an older glue revision goes whole at the
    promotion (``opinions.prune_glues``, #452).

    :param opinion: The row, with the new stamp.
    :param before: ``(ensemble_revision, ensemble_edit_revision)`` read
        under the lock, before the stamp.
    :param edit_revision: The edit revision of the new stamp.
    """
    if not before:
        return
    old_revision, old_edit = before
    if old_revision != opinion.ocr_glue_revision or old_edit == edit_revision:
        return
    s3_sync.delete_objects([document_key(opinion, old_edit)])


def _drop_unstamped(opinion: Opinion, key: str, edit_revision: int) -> None:
    """Delete the document of a build that lost the swap, best effort.

    The stamp the build did not write is behind the row's revisions, and
    they only rise, so no later build stamps that key. The one case to
    spare is a key the row names now: a build of the same revisions that
    won before this one lost, which wrote the same key.

    :param opinion: The row, as the build read it.
    :param key: The key this build uploaded.
    :param edit_revision: The edit revision the build read.
    """
    stamp = (
        Opinion.objects.filter(pk=opinion.pk)
        .values_list("ensemble_revision", "ensemble_edit_revision")
        .first()
    )
    if stamp == (opinion.ocr_glue_revision, edit_revision):
        return
    s3_sync.delete_objects([key])


def rerun(opinion: Opinion) -> dict:
    """Read the documents of one opinion and write its text again.

    The body of the endpoint and of the command. It waives the engine
    gate, which is the only way a two-engine volume is read.

    :param opinion: The row.
    :returns: The document.
    :rtype: dict
    :raises EnsembleError: On a fact about the row.
    :raises TransientFault: When a read or the upload failed.
    """
    return write(opinion, load_documents(opinion))


# ---------------------------------------------------------------------------
# The pass
# ---------------------------------------------------------------------------


def run_tick(limit: int = ENSEMBLE_PER_TICK) -> int:
    """Write the text of up to ``limit`` rows that owe it.

    The eleventh pass of the collect tick. The rows are walked newest
    scan first, the rule of ``opinion_ocr.glue_due``. A fault of one
    row spends that row's attempt and the pass goes on; a
    :class:`TransientFault` spends nothing and the row is due again on
    the next tick.

    :param limit: How many rows to write.
    :returns: How many rows were written.
    :rtype: int
    """
    if not s3_sync.s3_active():
        return 0
    # The scan's caches stay on disk (#582), and the run's page map
    # (#602): the ensemble reads neither.
    rows = list(
        due(limit)
        .select_related("scan", "apply_run")
        .defer(
            *Scan.large_fields("scan__"),
            *(f"apply_run__{name}" for name in ApplyRun.LARGE_FIELDS),
        )
    )
    if not rows:
        return 0
    started = time.monotonic()
    written = 0
    for opinion in rows:
        try:
            document = rerun(opinion)
        except RevisionMoved:
            # Nothing was written and nothing was spent. The row is due
            # at the revision the glue has now.
            continue
        except TransientFault as exc:
            logger.warning(
                "%s of scan %s: the ensemble waits for the bucket: %s",
                opinion,
                opinion.scan_id,
                exc,
            )
            continue
        except EnsembleError as exc:
            record_failure(opinion, str(exc))
            continue
        except Exception:
            logger.exception(
                "%s of scan %s: the ensemble raised",
                opinion,
                opinion.scan_id,
            )
            record_failure(opinion, "the ensemble raised; see the log")
            continue
        written += 1
        logger.info(
            "%s of scan %s: the text was written from %s (%d group(s), "
            "%d dropped, %d low-confidence word(s))",
            opinion,
            opinion.scan_id,
            ", ".join(document["engines"]),
            document["counts"]["groups"],
            document["counts"]["dropped"],
            document["counts"]["low_confidence"],
        )
    logger.info(
        "the ensemble wrote %d of %d due opinion(s) in %.1fs",
        written,
        len(rows),
        time.monotonic() - started,
    )
    return written
