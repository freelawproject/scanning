"""Tests for the OCR ensemble over one opinion (issue #365).

Eight groups:

- the alignment (``ensemble.align_page``): the N to M merge, the
  page-scale guard, the weak group;
- the reading order (``ensemble.place``): the bands, the column
  boundary, the full-width box;
- the vote (``ensemble.resolve``): the four ways a group resolves, and
  the word vote;
- the document (``ensemble.build_document``): the text, the offsets,
  the drop of an excluded group, a page nobody read;
- the rows (``ensemble.write_rows``): the address, the cache, the
  human text;
- the findings (``ensemble.rebuild_findings``): the three checks, the
  dismissal, the stale cards of the creation;
- the ledger and the pass: the stamp, the gate, the attempts;
- the button, the command and the two routes the review page reads.
"""

import json
from io import StringIO
from unittest.mock import patch

from blackletter.models import Label
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse

from scanning import (
    ensemble,
    markup,
    opinion_ocr,
    opinion_pdf,
    views_process,
)
from scanning import paragraphs as approved_text
from scanning.factories import ScanFactory
from scanning.models import (
    DISMISSABLE_OPINION_CHECKS,
    ApplyRun,
    Issue,
    Opinion,
    OpinionCheck,
    OpinionFinding,
    OpinionFindingDismissal,
    OpinionReviewStatus,
    OpinionText,
    PageEdit,
    Scan,
    Status,
)
from scanning.tests.test_detections import model_row
from scanning.tests.test_opinion_ocr import (
    BODY_A,
    BODY_B,
    IMG_H,
    IMG_W,
    OpinionOcrTestCase,
    block,
    footnote_band,
    mistral_document,
    to_pt,
)
from scanning.tests.test_views import ScanningTestCase

#: The page of the fixture, in points: 1700 by 2200 at 200 dpi.
WIDTH, HEIGHT = 612.0, 792.0

#: The three units of every fixture page, in points.
HEADER_PT = [36.0, 18.0, 288.0, 43.2]
BODY_A_PT = [36.0, 108.0, 288.0, 324.0]
BODY_B_PT = [36.0, 360.0, 288.0, 504.0]


def unit(
    engine: str,
    index: int,
    box,
    text: str,
    exclusion=None,
    share: float = 0.0,
    label: str = "Text",
    marks=(),
    kind: str = "paragraph",
    table=None,
) -> dict:
    """One engine's unit of a page, in the shape the alignment reads.

    ``label`` is the engine's own label of the unit (``Text``,
    ``Footnote``); ``kind`` and ``marks`` are the parse of #404.
    """
    return {
        "engine": engine,
        "id": index,
        "box_pt": [float(v) for v in box],
        "text": text,
        "type": label,
        "exclusion": exclusion,
        "share": share,
        "marks": [dict(mark) for mark in marks],
        "kind": kind,
        "table": table,
    }


def em(start, end) -> dict:
    return {"start": start, "end": end, "kind": "em"}


def strong(start, end) -> dict:
    return {"start": start, "end": end, "kind": "strong"}


def sup(start, end) -> dict:
    return {"start": start, "end": end, "kind": "sup"}


def group_of(*units) -> dict:
    """One aligned group over the given units, for the vote alone."""
    engines = {}
    for member in units:
        engines[member["engine"]] = {
            "ids": [member["id"]],
            "types": [member["type"]],
            "box_pt": member["box_pt"],
            "text": member["text"],
            "marks": list(member.get("marks") or []),
            "kind": member.get("kind") or "paragraph",
            "table": member.get("table"),
            "excluded": False,
            "reason": "",
            "partial": False,
        }
    return {"engines": engines}


def counts(**values) -> dict:
    """The counts of one page of a document, with the rest at zero."""
    base = ensemble._counts()
    base.update(values)
    return base


def page_of(page_in_opinion=0, text="the text", groups=(), **values) -> dict:
    """One page of a document, for the readers that take one."""
    entry = {
        "page_in_opinion": page_in_opinion,
        "page_index": page_in_opinion + 1,
        "pdf_page": page_in_opinion + 2,
        "source": {"kind": "original", "pdf_page": page_in_opinion + 2},
        "frame": {"width_pt": WIDTH, "height_pt": HEIGHT},
        "text": text,
        "engines": ["dots_mocr", "mistral_ocr"],
        "missing": [],
        "groups": list(groups),
        "dropped": [],
        "counts": counts(**values),
    }
    return entry


def document_of(*pages) -> dict:
    """A document over the given pages, for the readers that take one."""
    return {
        "schema_version": ensemble.SCHEMA_VERSION,
        "engines": ["dots_mocr", "mistral_ocr"],
        "pages": list(pages),
        "counts": counts(),
    }


# ── the alignment ────────────────────────────────────────────────────
class TestTheAlignment(TestCase):
    def test_one_box_and_two_boxes_make_one_group(self):
        """Containment, not IoU: two blocks inside one block are the
        same content, and the merge reads them in order."""
        units = [
            unit("dots_mocr", 0, (36, 108, 288, 324), "alpha beta"),
            unit("mistral_ocr", 0, (36, 108, 288, 200), "alpha"),
            unit("mistral_ocr", 1, (36, 210, 288, 324), "beta"),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        self.assertEqual(len(groups), 1)
        merged = groups[0]["engines"]
        self.assertEqual(merged["mistral_ocr"]["text"], "alpha beta")
        self.assertEqual(merged["mistral_ocr"]["ids"], [0, 1])
        self.assertEqual(groups[0]["present"], ["dots_mocr", "mistral_ocr"])

    def test_a_box_that_reads_nothing_swallows_no_paragraph(self):
        """A picture box over the body would chain the page into one
        group and read it across the gutter, so it never links. It is
        still reported: one engine read nothing where the other read
        the text."""
        units = [
            unit("dots_mocr", 0, (40, 100, 570, 620), "", label="Picture"),
            unit("mistral_ocr", 0, (50, 110, 290, 300), "left one"),
            unit("mistral_ocr", 1, (50, 320, 290, 600), "left two"),
            unit("mistral_ocr", 2, (330, 110, 560, 300), "right one"),
            unit("mistral_ocr", 3, (330, 320, 560, 600), "right two"),
        ]

        placed = ensemble.place(
            ensemble.align_page(units, WIDTH, HEIGHT), WIDTH, HEIGHT
        )

        self.assertEqual(
            [ensemble.resolve(g)["text"] for g in placed],
            ["left one", "left two", "right one", "right two"],
        )
        silent = [g for g in placed if ensemble.resolve(g)["silent"]]
        self.assertEqual(len(silent), 1)

    def test_a_whole_page_block_with_text_links(self):
        """One engine reads the page as one block and the other as
        paragraphs. Held apart, the page would hold its text twice and
        no card would say so."""
        units = [
            unit("dots_mocr", 0, (0, 0, WIDTH, HEIGHT), "alpha beta"),
            unit("mistral_ocr", 0, (50, 110, 560, 300), "alpha"),
            unit("mistral_ocr", 1, (50, 320, 560, 600), "beta"),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        self.assertEqual(len(groups), 1)
        self.assertEqual(
            ensemble.resolve(groups[0])["agreement"], ensemble.UNANIMOUS
        )
        self.assertTrue(groups[0]["page_scale"])

    def test_a_footnote_does_not_link_to_a_block_over_the_body(self):
        """One engine reads a column's body and its footnote as one
        block, and no sibling of its own makes it a container. The
        other engine's footnote keeps its own group, or the page has
        none."""
        zone = [40, 600, 570, 720]
        units = [
            unit("surya", 0, (50, 60, 290, 720), "body one body two 1. note"),
            unit("dots_mocr", 0, (50, 60, 290, 300), "body one"),
            unit("dots_mocr", 1, (50, 320, 290, 580), "body two"),
            unit("dots_mocr", 2, (50, 610, 290, 700), "1. note"),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT, zones=[zone])

        self.assertEqual(len(groups), 2)
        note = next(g for g in groups if "surya" not in g["engines"])
        self.assertEqual(note["engines"]["dots_mocr"]["ids"], [2])
        body = next(g for g in groups if "surya" in g["engines"])
        self.assertEqual(body["engines"]["dots_mocr"]["ids"], [0, 1])

    def test_two_readings_of_one_footnote_link_across_the_zone_edge(self):
        """A footnote cell the zone's edge cuts differently still links
        to the other engine's reading of it: the guard is against a
        block that also holds the body, never against a box a few
        points out, or the footnote would be written twice."""
        zone = [40, 600, 570, 720]
        units = [
            unit("dots_mocr", 0, (50, 100, 290, 580), "body"),
            unit("dots_mocr", 1, (50, 610, 290, 700), "1. note"),
            unit("mistral_ocr", 0, (50, 100, 290, 580), "body"),
            # 100 of its 220 points are in the zone: under the share.
            unit("mistral_ocr", 1, (50, 480, 290, 700), "1. note"),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT, zones=[zone])

        self.assertEqual(len(groups), 2)
        note = next(
            g for g in groups if g["engines"]["dots_mocr"]["ids"] == [1]
        )
        self.assertEqual(note["engines"]["mistral_ocr"]["ids"], [1])

    def test_a_box_that_reads_nothing_and_covers_nothing_is_dropped(self):
        units = [
            unit("dots_mocr", 0, (0, 0, 100, 60), "", label="Picture"),
            unit("mistral_ocr", 0, (300, 400, 560, 600), "alpha"),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        self.assertEqual(len(groups), 2)
        self.assertEqual(
            sorted(ensemble.resolve(g)["text"] for g in groups),
            ["", "alpha"],
        )

    def test_two_whole_page_boxes_make_one_group(self):
        """Two engines' reading of the same whole-page box is one
        group: held apart, it would write the page twice."""
        units = [
            unit("dots_mocr", 0, (0, 0, WIDTH, HEIGHT), "alpha"),
            unit("mistral_ocr", 0, (0, 0, WIDTH, HEIGHT), "alpha"),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        self.assertEqual(len(groups), 1)
        self.assertTrue(groups[0]["page_scale"])

    def test_a_big_body_block_links_to_the_paragraphs_inside_it(self):
        """One block over the body of a page is 0.68 of it, and it is
        text. Held out of the graph it would write the body a second
        time beside the other engine's paragraphs."""
        units = [
            unit("dots_mocr", 0, (50, 80, 562, 720), "alpha beta gamma"),
            unit("mistral_ocr", 0, (50, 80, 562, 280), "alpha"),
            unit("mistral_ocr", 1, (50, 300, 562, 500), "beta"),
            unit("mistral_ocr", 2, (50, 520, 562, 720), "gamma"),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        self.assertEqual(len(groups), 1)
        self.assertFalse(groups[0]["page_scale"])
        self.assertEqual(
            ensemble.resolve(groups[0])["agreement"], ensemble.UNANIMOUS
        )

    def test_two_engines_of_one_page_never_link_to_themselves(self):
        units = [
            unit("dots_mocr", 0, (36, 108, 288, 200), "alpha"),
            unit("dots_mocr", 1, (36, 110, 288, 202), "beta"),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        self.assertEqual(len(groups), 2)

    def test_a_block_over_two_columns_reads_by_column(self):
        """One engine reads the page as one block; the other reads the
        paragraphs of both columns. The members of that group must not
        read across the gutter."""
        cells = [
            unit("dots_mocr", 0, (50, 100, 290, 300), "left one"),
            unit("dots_mocr", 1, (50, 320, 290, 700), "left two"),
            unit("dots_mocr", 2, (320, 100, 560, 300), "right one"),
            unit("dots_mocr", 3, (320, 320, 560, 700), "right two"),
        ]
        whole = unit("mistral_ocr", 4, (50, 100, 560, 700), "one block")

        groups = ensemble.align_page([*cells, whole], WIDTH, HEIGHT)

        self.assertEqual(len(groups), 1)
        self.assertEqual(
            groups[0]["engines"]["dots_mocr"]["text"],
            "left one left two right one right two",
        )

    def test_a_box_over_its_own_engines_blocks_chains_nothing(self):
        """Surya draws a list group from its first item to the last
        line of a footnote that runs into the right column, and reads
        that column again as blocks of its own (#451). Linked, the box
        held every block of the page in one group."""
        units = [
            unit("dots_mocr", 0, (99, 91, 300, 518), "the list"),
            unit("dots_mocr", 1, (87, 621, 300, 726), "the footnote"),
            unit("dots_mocr", 2, (312, 63, 531, 600), "the right column"),
            unit("mistral_ocr", 0, (98, 91, 301, 518), "the list"),
            unit("mistral_ocr", 1, (87, 621, 301, 727), "the footnote"),
            unit("mistral_ocr", 2, (310, 62, 532, 600), "the right column"),
            unit(
                "surya",
                0,
                (89, 61, 532, 725),
                "the list the footnote",
                label="ListGroup",
            ),
            unit("surya", 1, (310, 61, 532, 600), "the right column"),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        self.assertEqual(
            sorted(ensemble.resolve(g)["text"] for g in groups),
            ["the footnote", "the list", "the right column"],
        )
        right = next(
            g
            for g in groups
            if g["engines"]["dots_mocr"]["text"] == "the right column"
        )
        self.assertEqual(right["engines"]["surya"]["ids"], [1])
        silent = [g for g in groups if ensemble.resolve(g)["silent"]]
        self.assertEqual(len(silent), 1)
        self.assertEqual(silent[0]["engines"]["surya"]["ids"], [0])

    def test_a_container_no_other_engine_read_keeps_its_text(self):
        """The only reading of its place: held out, it would become an
        empty group and vanish with no card (#451)."""
        units = [
            unit("dots_mocr", 0, (50, 600, 560, 700), "elsewhere"),
            unit("mistral_ocr", 0, (50, 600, 560, 700), "elsewhere"),
            unit("surya", 0, (50, 100, 560, 500), "the list and its head"),
            unit("surya", 1, (50, 100, 560, 140), "its head"),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        self.assertEqual(ensemble._containers(units), [])
        self.assertIn(
            "the list and its head",
            [ensemble.resolve(g)["text"] for g in groups],
        )

    def test_a_container_over_one_group_links(self):
        """A paragraph box over a heading box of its own engine chains
        nothing when the others read only the heading."""
        units = [
            unit("dots_mocr", 0, (50, 100, 560, 500), "heading and body"),
            unit("dots_mocr", 1, (50, 100, 560, 140), "heading"),
            unit("mistral_ocr", 0, (50, 100, 560, 140), "heading"),
            unit("surya", 0, (50, 100, 560, 140), "heading"),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        self.assertEqual(ensemble._containers(units), [])
        self.assertEqual(
            [g["engines"]["dots_mocr"]["ids"] for g in groups], [[0, 1]]
        )

    def test_a_silenced_container_carries_no_verdict(self):
        """A drop counts the exclusion and the bracket flag over every
        member, and a container kept no word to lose."""
        container = unit(
            "surya",
            0,
            (50, 100, 560, 700),
            "every word",
            exclusion={"reason": "redaction"},
            share=0.2,
        )
        container["bracket"] = True

        silenced = ensemble._silenced(container)

        self.assertEqual(silenced["text"], "")
        self.assertIsNone(silenced["exclusion"])
        self.assertEqual(silenced["share"], 0.0)
        self.assertFalse(silenced["bracket"])
        self.assertEqual(silenced["id"], 0)

    def test_a_box_over_another_engines_blocks_still_links(self):
        """The container is a fact of one engine's own blocks: a big
        block over the other engine's paragraphs is their text."""
        units = [
            unit("dots_mocr", 0, (50, 100, 560, 700), "left right"),
            unit("dots_mocr", 1, (50, 720, 560, 760), "footer"),
            unit("mistral_ocr", 0, (50, 100, 290, 700), "left"),
            unit("mistral_ocr", 1, (320, 100, 560, 700), "right"),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        self.assertEqual(len(groups), 2)
        self.assertEqual(ensemble._containers(units), [])

    def test_a_picture_box_links_nothing(self):
        """Mistral writes a picture box as an image placeholder, and
        the parse of the OCR glue leaves it an empty text (#404)."""
        cells = [
            unit("dots_mocr", 0, (50, 100, 290, 300), "left one"),
            unit("dots_mocr", 1, (50, 320, 290, 700), "left two"),
            unit("dots_mocr", 2, (320, 100, 560, 300), "right one"),
            unit("dots_mocr", 3, (320, 320, 560, 700), "right two"),
        ]
        picture = unit("mistral_ocr", 4, (50, 100, 560, 700), "")

        groups = ensemble.align_page([*cells, picture], WIDTH, HEIGHT)

        self.assertEqual(len(groups), 4)
        silent = [g for g in groups if "mistral_ocr" in g["engines"]]
        self.assertEqual(len(silent), 1)
        self.assertEqual(
            ensemble.resolve(silent[0])["silent"], ["mistral_ocr"]
        )

    def test_a_unit_of_whitespace_links_nothing(self):
        """A break is a line break after the parse, and nothing else."""
        cells = [unit("dots_mocr", 0, (50, 100, 290, 300), "left one")]
        tag = unit("mistral_ocr", 1, (50, 100, 560, 700), " \n ")

        groups = ensemble.align_page([*cells, tag], WIDTH, HEIGHT)

        self.assertEqual(groups[0]["engines"]["mistral_ocr"]["text"], "")

    def test_a_unit_of_marks_alone_reads_nothing(self):
        """A lone ``###`` is a heading mark with no heading."""
        groups = ensemble.align_page(
            [unit("dots_mocr", 0, (50, 100, 300, 200), "###")], WIDTH, HEIGHT
        )

        self.assertEqual(ensemble.resolve(groups[0])["text"], "")

    def test_a_group_whose_boxes_barely_match_is_weak(self):
        units = [
            unit("dots_mocr", 0, (0, 0, 300, 300), "alpha"),
            unit("mistral_ocr", 0, (0, 0, 100, 100), "alpha"),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        self.assertEqual(len(groups), 1)
        self.assertTrue(groups[0]["weak"])
        self.assertLess(groups[0]["alignment_iou"], ensemble.WEAK_IOU)

    def test_a_group_is_out_when_no_engine_read_it_clean(self):
        excluded = {"reason": "redaction"}
        units = [
            unit("dots_mocr", 0, (36, 108, 288, 324), "alpha", excluded, 1.0),
            unit(
                "mistral_ocr", 0, (36, 108, 288, 324), "alpha", excluded, 0.5
            ),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        self.assertTrue(groups[0]["excluded"])
        self.assertEqual(groups[0]["reason"], "redaction")
        self.assertTrue(groups[0]["partial"])

    def test_a_reading_the_verdict_took_is_silent_beside_a_clean_one(self):
        """One engine's unit is under a box and the other's is clean.
        The group stays on the clean reading, and the excluded engine
        has no word in it: the vote names it silent."""
        units = [
            unit("dots_mocr", 0, (36, 108, 288, 324), "alpha"),
            unit(
                "mistral_ocr",
                0,
                (36, 108, 288, 324),
                "alpha",
                exclusion={"reason": "redaction"},
                share=0.5,
            ),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        self.assertFalse(groups[0]["excluded"])
        self.assertEqual(groups[0]["reason"], "redaction")
        self.assertTrue(groups[0]["engines"]["mistral_ocr"]["excluded"])
        self.assertEqual(groups[0]["engines"]["mistral_ocr"]["text"], "")
        self.assertEqual(groups[0]["engines"]["dots_mocr"]["text"], "alpha")
        self.assertEqual(
            ensemble.resolve(groups[0])["silent"], ["mistral_ocr"]
        )

    def test_the_clean_members_of_an_engine_are_its_reading(self):
        """Mistral draws the sequence number its own box, covered
        whole, and the caption beside it: its reading is the caption,
        with the number out of it."""
        outside = {"reason": "outside"}
        units = [
            unit("mistral_ocr", 0, (150, 108, 170, 118), "2", outside, 1.0),
            unit("mistral_ocr", 1, (36, 120, 288, 200), "CITY v. COSME"),
            unit("dots_mocr", 0, (36, 120, 288, 200), "CITY v. COSME"),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        # The number's box touches no other, so it is a group of its
        # own, excluded; the caption is the other, read alike.
        self.assertEqual(
            sorted(group["excluded"] for group in groups), [False, True]
        )
        caption = next(group for group in groups if not group["excluded"])
        mistral = caption["engines"]["mistral_ocr"]
        self.assertEqual(mistral["text"], "CITY v. COSME")
        self.assertEqual(mistral["ids"], [1])
        self.assertEqual(
            ensemble.resolve(caption)["agreement"], ensemble.UNANIMOUS
        )

    def test_a_reading_a_box_covers_in_part_keeps_what_it_did_not_hide(self):
        """dots.mocr folds the "2" into the caption block and the mask
        takes the "2". Mistral and Surya drew it its own box, covered
        whole, so the thing under the box is known: it comes out of the
        dots.mocr reading, and the three engines vote on the caption."""
        outside = {"reason": "outside"}
        units = [
            unit(
                "dots_mocr",
                0,
                (36, 108, 288, 200),
                "2\nCITY v. COSME\nNo. 1",
                outside,
                0.14,
            ),
            unit("mistral_ocr", 0, (150, 108, 170, 118), "2", outside, 1.0),
            unit(
                "mistral_ocr", 1, (36, 120, 288, 200), "CITY v. COSME\nNo. 1"
            ),
            unit("surya", 0, (148, 106, 172, 120), "2", outside, 1.0),
            unit("surya", 1, (36, 120, 288, 200), "CITY v. COSME\nNo. 1"),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        self.assertEqual(len(groups), 1)
        dots = groups[0]["engines"]["dots_mocr"]
        self.assertEqual(dots["text"], "CITY v. COSME No. 1")
        self.assertEqual(dots["uncovered"], 1)
        self.assertFalse(dots["excluded"])
        read = ensemble.resolve(groups[0])
        self.assertEqual(read["agreement"], ensemble.UNANIMOUS)
        self.assertEqual(read["silent"], [])

    def test_a_thing_under_the_box_is_found_under_any_reading_of_it(self):
        """Surya read the "2" as "Z": one thing, two readings, and the
        one Mistral gave is in the dots.mocr text."""
        outside = {"reason": "outside"}
        units = [
            unit(
                "dots_mocr",
                0,
                (36, 108, 288, 200),
                "2\nCITY v. COSME",
                outside,
                0.14,
            ),
            unit("mistral_ocr", 0, (150, 108, 170, 118), "2", outside, 1.0),
            unit("mistral_ocr", 1, (36, 120, 288, 200), "CITY v. COSME"),
            unit("surya", 0, (148, 106, 172, 120), "Z", outside, 1.0),
            unit("surya", 1, (36, 120, 288, 200), "CITY v. COSME"),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        dots = groups[0]["engines"]["dots_mocr"]
        self.assertEqual(dots["text"], "CITY v. COSME")
        self.assertEqual(dots["uncovered"], 1)

    def test_a_thing_the_reading_does_not_hold_keeps_it_silent(self):
        """The other engine read "7" under the box and the dots.mocr
        text holds no "7": nothing says what else the box hid, so the
        reading stays out, and the group stays on the clean one."""
        outside = {"reason": "outside"}
        units = [
            unit(
                "dots_mocr",
                0,
                (36, 108, 288, 200),
                "2\nCITY v. COSME",
                outside,
                0.14,
            ),
            unit("mistral_ocr", 0, (150, 108, 170, 118), "7", outside, 1.0),
            unit("mistral_ocr", 1, (36, 120, 288, 200), "CITY v. COSME"),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        dots = groups[0]["engines"]["dots_mocr"]
        self.assertTrue(dots["excluded"])
        self.assertEqual(dots["uncovered"], 0)
        self.assertFalse(groups[0]["excluded"])

    def test_a_block_over_a_covered_cell_keeps_its_other_cells(self):
        """One engine reads two paragraphs as one block, and a
        redaction covers the first whole in the other engine: the
        block's reading loses that paragraph and votes on the second."""
        redaction = {"reason": "redaction"}
        units = [
            unit(
                "mistral_ocr",
                0,
                (36, 108, 288, 324),
                "The first.\nThe second.",
                redaction,
                0.5,
            ),
            unit(
                "dots_mocr",
                0,
                (36, 108, 288, 200),
                "The first.",
                redaction,
                1.0,
            ),
            unit("dots_mocr", 1, (36, 210, 288, 324), "The second."),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        self.assertEqual(len(groups), 1)
        mistral = groups[0]["engines"]["mistral_ocr"]
        self.assertEqual(mistral["text"], "The second.")
        self.assertEqual(mistral["uncovered"], 1)
        read = ensemble.resolve(groups[0])
        self.assertEqual(read["agreement"], ensemble.UNANIMOUS)
        self.assertEqual(read["text"], "The second.")

    def test_a_reading_the_box_hid_whole_stays_out(self):
        outside = {"reason": "outside"}
        units = [
            unit("dots_mocr", 0, (150, 100, 170, 120), "2", outside, 0.5),
            unit("mistral_ocr", 0, (150, 108, 170, 118), "2", outside, 1.0),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        self.assertTrue(groups[0]["excluded"])
        self.assertEqual(groups[0]["engines"]["dots_mocr"]["uncovered"], 0)

    def test_words_another_engine_read_under_part_of_a_box_stay_out(self):
        """One engine read the running head as one block, which the box
        covers just short of whole; the others read the case name as a
        block covered whole and "Conn. 51" as a block covered in part.
        The case name is taken out of the long reading, and what is
        left was read by the others only under a box, so it does not
        ride out as clean text: the group is dropped."""
        red = {"reason": "redaction", "rect_type": "PAGE_HEADER"}
        units = [
            unit(
                "surya",
                0,
                (150, 40, 510, 54),
                "MAYER v. BOARD Conn. 51",
                red,
                0.89,
            ),
            unit(
                "dots_mocr", 0, (150, 41, 438, 52), "MAYER v. BOARD", red, 1.0
            ),
            unit("dots_mocr", 1, (457, 41, 508, 54), "Conn. 51", red, 0.57),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        kept = [g for g in groups if not g["excluded"]]
        self.assertEqual(kept, [])
        self.assertEqual(groups[0]["engines"]["surya"]["uncovered"], 0)

    def test_a_speck_two_engines_read_does_not_outvote_a_partial_cover(self):
        """dots.mocr reads a line a box covers in part; the other two
        read only a speck there, under part of the same box. The specks
        are no partial cover and no whole cover either, so the line
        keeps its card."""
        red = {"reason": "redaction", "rect_type": "EDITORIAL"}
        box = (100, 100, 300, 112)
        units = [
            unit("dots_mocr", 0, box, "the end of the line", red, 0.6),
            unit("mistral_ocr", 0, box, "a.", red, 0.6),
            unit("surya", 0, box, "a.", red, 0.6),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        self.assertTrue(any(g["partial"] for g in groups))

    def test_two_engines_reading_one_block_under_part_of_a_box_both_uncover(
        self,
    ):
        """Two engines read the block as one, a box covering its first
        line; the third read that line as a unit covered whole and the
        rest as clean text. Each long reading is the other's twin, and
        a twin holds the line the uncover takes out, so it is not a
        leftover beside the box: both keep what the box did not hide."""
        red = {"reason": "redaction", "rect_type": "HEADNOTE"}
        block = (100, 100, 300, 130)
        units = [
            unit("mistral_ocr", 0, block, "HIDDEN LINE kept words", red, 0.45),
            unit("surya", 0, block, "HIDDEN LINE kept words", red, 0.45),
            unit(
                "dots_mocr", 0, (100, 100, 300, 112), "HIDDEN LINE", red, 1.0
            ),
            unit("dots_mocr", 1, (100, 116, 300, 130), "kept words"),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        group = next(g for g in groups if not g["excluded"])
        self.assertEqual(group["engines"]["mistral_ocr"]["text"], "kept words")
        self.assertEqual(group["engines"]["surya"]["text"], "kept words")

    def test_without_a_partial_reading_the_rest_is_uncovered(self):
        """The control: no other engine read the rest under a box, so
        the long reading keeps what the box did not hide."""
        red = {"reason": "redaction", "rect_type": "PAGE_HEADER"}
        units = [
            unit(
                "surya",
                0,
                (150, 40, 510, 54),
                "MAYER v. BOARD Conn. 51",
                red,
                0.89,
            ),
            unit(
                "dots_mocr", 0, (150, 41, 438, 52), "MAYER v. BOARD", red, 1.0
            ),
        ]

        groups = ensemble.align_page(units, WIDTH, HEIGHT)

        self.assertEqual(groups[0]["engines"]["surya"]["text"], "Conn. 51")

    def test_uncover_takes_the_run_with_its_whitespace_and_moves_the_marks(
        self,
    ):
        em = {"start": 2, "end": 6, "kind": "em"}

        self.assertEqual(
            ensemble._uncover("2\nCITY v. COSME", [em], [{"readings": ["2"]}]),
            ("CITY v. COSME", [{"start": 0, "end": 4, "kind": "em"}], ["2"]),
        )
        self.assertEqual(
            ensemble._uncover(
                "CITY v. COSME 944", [], [{"readings": ["944"]}]
            ),
            ("CITY v. COSME", [], ["944"]),
        )
        self.assertEqual(
            ensemble._uncover("a b c", [], [{"readings": ["b"]}]),
            ("a c", [], ["b"]),
        )
        self.assertIsNone(
            ensemble._uncover(
                "a b", [], [{"readings": ["b"]}, {"readings": ["c"]}]
            )
        )
        self.assertIsNone(
            ensemble._uncover("a b", [], [{"readings": ["a b"]}])
        )

    def test_a_run_that_occurs_twice_is_taken_by_the_place_of_its_box(self):
        """The sequence number is a word of the caption too: the thing
        at the top of the reading's box takes the first run, one at the
        bottom the last, and with no box the first."""
        box = [0.0, 0.0, 100.0, 100.0]
        top = {"readings": ["2"], "box_pt": [40.0, 2.0, 60.0, 10.0]}
        bottom = {"readings": ["2"], "box_pt": [40.0, 90.0, 60.0, 98.0]}

        self.assertEqual(
            ensemble._uncover("2 STATE v. 2 BROTHERS", [], [top], box)[0],
            "STATE v. 2 BROTHERS",
        )
        self.assertEqual(
            ensemble._uncover("STATE v. 2 BROTHERS 2", [], [bottom], box)[0],
            "STATE v. 2 BROTHERS",
        )
        self.assertEqual(
            ensemble._uncover("2 STATE v. 2 BROTHERS", [], [bottom])[0],
            "STATE v. 2 BROTHERS",
        )


# ── the reading order ────────────────────────────────────────────────
class TestTheReadingOrder(TestCase):
    @staticmethod
    def box(index, box) -> dict:
        return {"box_pt": [float(v) for v in box], "id": index}

    def order(self, *boxes) -> list[int]:
        placed = ensemble.place(list(boxes), WIDTH, HEIGHT)
        return [group["id"] for group in placed]

    def test_a_two_column_page_reads_the_left_column_first(self):
        left_top = self.box(0, (50, 100, 300, 200))
        left_foot = self.box(1, (50, 300, 300, 400))
        right_top = self.box(2, (350, 100, 580, 200))
        right_foot = self.box(3, (350, 300, 580, 400))

        self.assertEqual(
            self.order(right_top, left_foot, right_foot, left_top),
            [0, 1, 2, 3],
        )

    def test_a_full_width_box_restarts_the_order_below_it(self):
        left_top = self.box(0, (50, 100, 300, 200))
        right_top = self.box(1, (350, 100, 580, 200))
        rule = self.box(2, (40, 250, 580, 280))
        left_foot = self.box(3, (50, 300, 300, 400))
        right_foot = self.box(4, (350, 300, 580, 400))

        self.assertEqual(
            self.order(left_top, right_top, rule, left_foot, right_foot),
            [0, 1, 2, 3, 4],
        )

    def test_the_head_and_the_foot_read_across(self):
        left_head = self.box(0, (50, 20, 200, 40))
        right_head = self.box(1, (400, 22, 560, 42))
        body = self.box(2, (50, 100, 560, 400))
        foot = self.box(3, (50, 760, 560, 780))

        self.assertEqual(
            self.order(foot, body, right_head, left_head), [0, 1, 2, 3]
        )

    def test_a_page_with_few_boxes_reads_as_one_column(self):
        first = self.box(0, (50, 100, 300, 200))
        second = self.box(1, (350, 300, 580, 400))

        self.assertIsNone(
            ensemble.column_boundary([first, second], WIDTH, HEIGHT)
        )
        self.assertEqual(self.order(second, first), [0, 1])

    def test_the_boundary_is_the_right_column_edge(self):
        boxes = [
            self.box(0, (50, 100, 300, 200)),
            self.box(1, (50, 300, 300, 400)),
            self.box(2, (350, 100, 580, 200)),
            self.box(3, (350, 300, 580, 400)),
        ]

        boundary = ensemble.column_boundary(boxes, WIDTH, HEIGHT)

        self.assertAlmostEqual(
            boundary, 350 - ensemble.EDGE_PAD * WIDTH, places=2
        )


# ── the vote ─────────────────────────────────────────────────────────
class TestTheVote(TestCase):
    @staticmethod
    def read(*texts) -> dict:
        names = ("dots_mocr", "mistral_ocr", "surya")
        return group_of(
            *[
                unit(names[index], 0, BODY_A_PT, text)
                for index, text in enumerate(texts)
            ]
        )

    def test_a_run_one_engine_alone_read_is_a_warning_gap(self):
        """The star-page number one engine read: the other two read
        nothing between ``a`` and ``included``, a majority on the gap.
        The run stays out, the word after the gap says a gap is there,
        and the block is a warning, not blocking."""
        answer = ensemble.resolve(
            self.read("a included b", "a included c", "a 1490 included b")
        )

        self.assertEqual(answer["agreement"], ensemble.VOTED)
        self.assertEqual(answer["text"], "a included b")
        included = next(t for t in answer["tokens"] if t["text"] == "included")
        self.assertEqual(included.get("gap"), ensemble.WARNING)
        self.assertFalse(included.get("low_confidence"))
        self.assertEqual(answer["n_low_confidence"], 0)

    def test_a_gap_no_two_engines_read_alike_is_blocking(self):
        """``or`` against ``[c]ontract or`` against ``I contract or``:
        three readings of the gap before ``or``, none alike. The text
        keeps the base's, and the gap counts as a place no majority
        settled, so the block blocks."""
        group = self.read(
            "two or more", "two [c]ontract or more", "two I contract or more"
        )
        answer = ensemble.resolve(group)

        self.assertEqual(answer["text"], "two or more")
        word = next(t for t in answer["tokens"] if t["text"] == "or")
        self.assertEqual(word.get("gap"), ensemble.BLOCKING)
        self.assertEqual(answer["n_low_confidence"], 1)
        self.assertEqual(
            ensemble.disagreement_level({**group, **answer}, 3),
            ensemble.BLOCKING,
        )

    def test_a_word_a_majority_dropped_is_a_warning_gap_too(self):
        """The other way round: the base read ``1490`` where the other
        two read nothing. The majority drops it, as before, and now
        the place is a warning gap, so the drop is shown and the word
        can be put back."""
        answer = ensemble.resolve(
            self.read(
                "two 1490 or more alpha",
                "two or more beta",
                "two or more gamma",
            )
        )

        self.assertEqual(answer["text"], "two or more alpha")
        word = next(t for t in answer["tokens"] if t["text"] == "or")
        self.assertEqual(word.get("gap"), ensemble.WARNING)
        # ``alpha`` alone is the no-majority place.
        self.assertEqual(answer["n_low_confidence"], 1)

    def test_a_word_the_vote_joined_keeps_its_flag_beside_an_answer(self):
        """``0001065- 2021`` is one word to the vote (``_pairs``), shown
        with its space. The person answered the card of ``x`` and left
        it as it was. Aligned on the text split on whitespace it was
        two words against one token, read as changed, and its card
        closed unjudged; the carry splits the person's text as the
        vote does, so the flag and the position stay."""
        group = self.read(
            "No. 0001065- 2021 x", "No. 0001065-2O21 y", "No. 0001065, 2021 z"
        )
        answer = ensemble.resolve(group)
        self.assertEqual(answer["text"], "No. 0001065- 2021 x")
        self.assertEqual(answer["n_low_confidence"], 2)

        kept = ensemble._human_read(
            answer,
            {"text": "No. 0001065- 2021 w", "span": [18, 19]},
            group["engines"],
        )

        joined = next(
            t for t in kept["tokens"] if t["text"] == "0001065- 2021"
        )
        self.assertTrue(joined.get("low_confidence"))
        self.assertEqual(joined.get("position"), 1)
        self.assertEqual(kept["n_low_confidence"], 1)

    def test_a_changed_neighbour_leaves_the_gap_open(self):
        """The person answered the word before the gap, ``b`` to ``z``,
        and never looked at the gap: it stays, on the same word, with
        its base position. A replacement is not an insertion."""
        group = self.read("a b c d", "a z c d", "a b W c d")
        answer = ensemble.resolve(group)

        kept = ensemble._human_read(
            answer, {"text": "a z c d", "span": [2, 3]}, group["engines"]
        )

        c = next(t for t in kept["tokens"] if t["text"] == "c")
        self.assertEqual(c.get("gap"), ensemble.WARNING)
        self.assertEqual(c.get("gap_at"), 2)
        self.assertEqual(
            ensemble.disagreement_level(kept, 3), ensemble.WARNING
        )

    def test_the_word_after_the_gap_rewritten_keeps_the_gap(self):
        """The gap is before ``or``; the person wrote ``of`` there. The
        gap is still unjudged, so it lands on ``of`` and still blocks."""
        group = self.read(
            "two or more", "two [c]ontract or more", "two I contract or more"
        )
        answer = ensemble.resolve(group)

        kept = ensemble._human_read(
            answer, {"text": "two of more", "span": [4, 6]}, group["engines"]
        )

        of = next(t for t in kept["tokens"] if t["text"] == "of")
        self.assertEqual(of.get("gap"), ensemble.BLOCKING)
        self.assertEqual(of.get("gap_at"), 1)
        self.assertEqual(kept["n_low_confidence"], 1)

    def test_the_last_word_rewritten_keeps_the_gap_after_it(self):
        group = self.read("a b", "a c", "a b 1490")
        answer = ensemble.resolve(group)

        kept = ensemble._human_read(
            answer, {"text": "a c", "span": [2, 3]}, group["engines"]
        )

        self.assertEqual(kept["tokens"][-1].get("gap_after"), ensemble.WARNING)

    def test_a_word_the_engines_joined_is_no_gap(self):
        """``con tract`` against ``contract`` twice: the head takes the
        joined reading and the tail is dropped as its own, but it is
        in the text inside the joined word, so the place is no gap."""
        tokens, disputed = ensemble.vote_words(
            ensemble._pairs("con tract"),
            [ensemble._pairs("contract"), ensemble._pairs("contract")],
        )

        self.assertEqual([t["text"] for t in tokens], ["contract"])
        self.assertFalse(any("gap" in t or "gap_after" in t for t in tokens))
        self.assertEqual(disputed, 0)

    def test_two_answers_the_second_beside_the_gap_hold_together(self):
        """The gap is filled first, then the word right before it is
        answered: the gap stays filled, because the insertion is in
        the text whatever its neighbour became."""
        group = self.read("a b c d", "a z c d", "a b W c d")
        answer = ensemble.resolve(group)

        first = ensemble._human_read(
            answer, {"text": "a b W c d", "span": [4, 4]}, group["engines"]
        )
        self.assertFalse(any("gap" in t for t in first["tokens"]))
        self.assertEqual(
            [t["text"] for t in first["tokens"] if t.get("majority")], ["b"]
        )

        second = ensemble._human_read(
            answer, {"text": "a z W c d", "span": [2, 3]}, group["engines"]
        )
        self.assertFalse(any("gap" in t for t in second["tokens"]))
        self.assertIsNone(ensemble.disagreement_level(second, 3))

    def test_a_run_that_is_only_a_mark_makes_no_gap(self):
        """A bullet, a section-break line or a rule one engine alone
        read between two words has no key and reads as nothing, so
        the place is no gap and no card; a word beside it still is."""
        for mark in ("\u2022", "* * *", "____"):
            answer = ensemble.resolve(
                self.read("a b c x", "a b c y", f"a {mark} b c z")
            )
            self.assertFalse(
                any("gap" in t or "gap_after" in t for t in answer["tokens"]),
                mark,
            )
            self.assertEqual(answer["n_low_confidence"], 1, mark)
        # Beside a real run the mark still counts as nothing: one engine
        # read ``Z`` and the others nothing, a warning gap.
        answer = ensemble.resolve(
            self.read("a b x", "a Z b y", "a \u2022 b z")
        )
        b = next(t for t in answer["tokens"] if t["text"] == "b")
        self.assertEqual(b.get("gap"), ensemble.WARNING)

    def test_a_typed_fill_holds_when_the_neighbour_is_answered(self):
        """The person typed a word no engine read into the gap, then
        answered the word before it: the rewrite grew by a word, so the
        gap is filled whatever the word is."""
        group = self.read("a b c d", "a z c d", "a b W c d")
        answer = ensemble.resolve(group)

        second = ensemble._human_read(
            answer, {"text": "a z TYPED c d", "span": [2, 3]}, group["engines"]
        )

        self.assertFalse(any("gap" in t for t in second["tokens"]))
        self.assertIsNone(ensemble.disagreement_level(second, 3))

    def test_a_fill_with_the_neighbour_deleted_is_a_fill(self):
        """``W`` in the gap and ``b`` taken out in one stroke read as a
        replacement of the same length: the new word is what an engine
        read in the gap, so the gap is filled."""
        group = self.read("a b c d", "a z c d", "a b W c d")
        answer = ensemble.resolve(group)

        kept = ensemble._human_read(
            answer, {"text": "a W c d", "span": [2, 3]}, group["engines"]
        )

        self.assertFalse(any("gap" in t for t in kept["tokens"]))

    def test_a_word_split_beside_a_gap_fills_nothing(self):
        """``Mayer-Wittmann`` written as ``Mayer- Wittmann`` grew by a
        word that is the same word split: the gap after it stays."""
        group = self.read(
            "a Mayer-Wittmann c d",
            "a Mayer-Wittmann c e",
            "a Mayer-Wittmann W c d",
        )
        answer = ensemble.resolve(group)

        kept = ensemble._human_read(
            answer,
            {"text": "a Mayer- Wittmann c d", "span": [2, 16]},
            group["engines"],
        )

        c = next(t for t in kept["tokens"] if t["text"] == "c")
        self.assertEqual(c.get("gap"), ensemble.WARNING)

    def test_a_run_with_a_stray_mark_is_the_same_run(self):
        """Two engines read ``smith`` where the base read nothing, one
        of them with a bullet beside it: one reading of a majority, so
        the word goes in and the bullet does not, and no gap."""
        tokens, disputed = ensemble.vote_words(
            ensemble._pairs("a b"),
            [
                ensemble._pairs("a smith b"),
                ensemble._pairs("a smith \u2022 b"),
            ],
        )

        self.assertEqual([t["text"] for t in tokens], ["a", "smith", "b"])
        self.assertTrue(tokens[1].get("inserted"))
        self.assertFalse(any("gap" in t or "gap_after" in t for t in tokens))
        # A majority's run is settled (#610), so nothing is counted.
        self.assertEqual(disputed, 0)

    def test_a_run_after_the_last_word_marks_that_word(self):
        tokens, disputed = ensemble.vote_words(
            ensemble._pairs("a b"),
            [ensemble._pairs("a b"), ensemble._pairs("a b 1490")],
        )

        self.assertEqual([t["text"] for t in tokens], ["a", "b"])
        self.assertEqual(tokens[-1].get("gap_after"), ensemble.WARNING)
        self.assertNotIn("gap", tokens[-1])
        self.assertEqual(disputed, 0)

    def test_a_run_a_majority_read_goes_in_and_leaves_no_gap(self):
        tokens, _ = ensemble.vote_words(
            ensemble._pairs("a b"),
            [ensemble._pairs("a x b"), ensemble._pairs("a x b")],
        )

        self.assertEqual([t["text"] for t in tokens], ["a", "x", "b"])
        self.assertTrue(tokens[1].get("inserted"))
        self.assertFalse(any("gap" in t or "gap_after" in t for t in tokens))

    def test_a_gap_a_person_filled_is_answered_on_every_rebuild(self):
        """A person put ``1490`` in the gap, or anything at all: the
        word after it no longer follows the word before it, so the
        gap is gone from their text whatever the vote says, and no
        record of the answer is needed. A gap they left is still a
        gap, and still a warning."""
        group = self.read("a included b", "a included b", "a 1490 included b")
        answer = ensemble.resolve(group)
        self.assertEqual(answer["agreement"], ensemble.MAJORITY)

        filled = ensemble._human_read(
            answer,
            {"text": "a 1490 included b", "span": [2, 2]},
            group["engines"],
        )
        self.assertFalse(
            any("gap" in t or "gap_after" in t for t in filled["tokens"])
        )
        self.assertIsNone(ensemble.disagreement_level(filled, 3))

        kept = ensemble._human_read(
            answer, {"text": "a included b", "span": [2, 2]}, group["engines"]
        )
        included = next(t for t in kept["tokens"] if t["text"] == "included")
        self.assertEqual(included.get("gap"), ensemble.WARNING)
        self.assertEqual(
            ensemble.disagreement_level(kept, 3), ensemble.WARNING
        )

    def test_two_answers_on_one_block_hold_together(self):
        """A block with a blocking gap and a word no majority settled:
        the first answer fills the gap, the second picks the word, and
        the first stays answered after the second, because the gap
        is read off the text and not off a record of the answer."""
        group = self.read(
            "two or more alpha",
            "two [c]ontract or more beta",
            "two I contract or more gamma",
        )
        answer = ensemble.resolve(group)
        self.assertEqual(answer["n_low_confidence"], 2)

        first = ensemble._human_read(
            answer,
            {"text": "two I contract or more alpha", "span": [4, 4]},
            group["engines"],
        )
        self.assertEqual(
            [t["text"] for t in first["tokens"] if t.get("low_confidence")],
            ["alpha"],
        )
        self.assertEqual(first["n_low_confidence"], 1)

        second = ensemble._human_read(
            answer,
            {"text": "two I contract or more beta", "span": [23, 28]},
            group["engines"],
        )
        self.assertEqual(second["n_low_confidence"], 0)
        self.assertFalse(any("gap" in t for t in second["tokens"]))
        self.assertIsNone(ensemble.disagreement_level(second, 3))

    def test_a_majority_read_block_is_voted_from_the_shown_engines_side(self):
        """Two engines read ``the dog sat`` and the first read ``the
        sat``: the shown text is the agreeing pair's, so the carry
        votes from that side and ``dog`` is a word a majority settled
        over one engine, placed where the shown text has it."""
        group = self.read("the sat", "the dog sat", "the dog sat")
        answer = ensemble.resolve(group)
        self.assertEqual(answer["agreement"], ensemble.MAJORITY)
        self.assertEqual(answer["source"], "mistral_ocr")

        kept = ensemble._human_read(
            answer, {"text": "the dog sat", "span": [4, 7]}, group["engines"]
        )
        self.assertEqual(kept["base"], "mistral_ocr")
        dog = next(t for t in kept["tokens"] if t["text"] == "dog")
        self.assertTrue(dog.get("majority"))
        self.assertEqual(dog.get("position"), 1)

    def test_one_engine_alone_is_single(self):
        answer = ensemble.resolve(self.read("the court held"))

        self.assertEqual(answer["agreement"], ensemble.SINGLE)
        self.assertEqual(answer["source"], "dots_mocr")
        self.assertEqual(answer["text"], "the court held")

    def test_every_engine_agreeing_is_unanimous(self):
        answer = ensemble.resolve(
            self.read("the court held", "the court held", "the court held")
        )

        self.assertEqual(answer["agreement"], ensemble.UNANIMOUS)
        self.assertEqual(len(answer["agreeing"]), 3)

    def test_two_of_three_agreeing_is_a_majority(self):
        answer = ensemble.resolve(
            self.read("the court held", "the couit held", "the court held")
        )

        self.assertEqual(answer["agreement"], ensemble.MAJORITY)
        self.assertEqual(answer["text"], "the court held")
        self.assertEqual(answer["agreeing"], ["dots_mocr", "surya"])
        self.assertEqual(answer["tokens"], [])

    def test_three_readings_are_voted_word_by_word(self):
        """Each engine errs in its own place, so the region has no
        majority and the words do."""
        answer = ensemble.resolve(
            self.read(
                "alpha beta gamma delta",
                "alpha xeta gamma delta",
                "alpha beta gamma zelta",
            )
        )

        self.assertEqual(answer["agreement"], ensemble.VOTED)
        self.assertEqual(answer["text"], "alpha beta gamma delta")
        self.assertEqual(answer["n_low_confidence"], 0)
        self.assertEqual(len(answer["tokens"]), 4)

    def test_a_word_no_majority_settles_is_marked(self):
        answer = ensemble.resolve(
            self.read(
                "alpha beta gamma", "alpha xeta gamma", "alpha zeta gamma"
            )
        )

        self.assertEqual(answer["agreement"], ensemble.VOTED)
        self.assertEqual(answer["n_low_confidence"], 1)
        marked = [t for t in answer["tokens"] if t.get("low_confidence")]
        self.assertEqual([t["text"] for t in marked], ["beta"])

    def test_a_word_a_majority_settles_says_so(self):
        """#380: the reader must tell a word every engine read from a
        word two of three read, and the vote is the only rule for
        that."""
        answer = ensemble.resolve(
            self.read(
                "alpha beta gamma delta",
                "alpha xeta gamma delta",
                "alpha beta gamma zelta",
            )
        )

        self.assertEqual(answer["agreement"], ensemble.VOTED)
        marked = [t["text"] for t in answer["tokens"] if t.get("majority")]
        self.assertEqual(marked, ["beta", "delta"])

    def test_a_word_the_base_never_read_says_so(self):
        """#380: a run the engines put in says so (``inserted``), apart
        from a word the base read. A majority's run is settled (#610);
        a tie's is marked, which the two-engine test checks."""
        answer = ensemble.resolve(
            self.read(
                "the court held today",
                "the court plainly held today",
                "the court plainly held todya",
            )
        )

        self.assertEqual(answer["agreement"], ensemble.VOTED)
        put_in = [t["text"] for t in answer["tokens"] if t.get("inserted")]
        self.assertEqual(put_in, ["plainly"])
        for token in answer["tokens"]:
            if token.get("inserted"):
                self.assertTrue(token.get("majority"), token)

    def test_a_word_no_majority_settles_is_not_an_inserted_word(self):
        answer = ensemble.resolve(
            self.read(
                "alpha beta gamma", "alpha xeta gamma", "alpha zeta gamma"
            )
        )

        marked = [t for t in answer["tokens"] if t.get("low_confidence")]
        self.assertEqual([t["text"] for t in marked], ["beta"])
        self.assertIsNone(marked[0].get("inserted"))

    def test_a_word_every_engine_read_carries_no_flag(self):
        answer = ensemble.resolve(
            self.read(
                "alpha beta gamma delta",
                "alpha xeta gamma delta",
                "alpha beta gamma zelta",
            )
        )

        plain = [
            token["text"]
            for token in answer["tokens"]
            if not token.get("majority") and not token.get("low_confidence")
        ]
        self.assertEqual(plain, ["alpha", "gamma"])

    def test_a_word_no_majority_settles_is_not_a_majority_word(self):
        """The two flags never meet on one token."""
        answer = ensemble.resolve(
            self.read(
                "alpha beta gamma", "alpha xeta gamma", "alpha zeta gamma"
            )
        )

        for token in answer["tokens"]:
            self.assertFalse(
                token.get("majority") and token.get("low_confidence"),
                token,
            )
        marked = [t["text"] for t in answer["tokens"] if t.get("majority")]
        self.assertEqual(marked, [])

    def test_a_word_a_folded_difference_leaves_alone_is_unanimous(self):
        """#378, #380: the vote folds the typography, so a curly quote
        never makes a word a majority word. The panel's own marks do
        show it, and they are not this flag."""
        answer = ensemble.resolve(
            self.read(
                "the court's order stands",
                "the court’s order stnads",
                "the court's order stadns",
            )
        )

        self.assertEqual(answer["agreement"], ensemble.VOTED)
        marked = [t["text"] for t in answer["tokens"] if t.get("majority")]
        self.assertEqual(marked, [])

    def test_no_token_carries_markup(self):
        """The prototype stored ``<mark>``; this module stores a flag,
        and the viewer builds the nodes."""
        answer = ensemble.resolve(
            self.read("alpha beta", "alpha xeta", "alpha zeta")
        )

        for token in answer["tokens"]:
            self.assertNotIn("<", token["text"])
            self.assertIn("text", token)
            self.assertLessEqual(
                set(token), {"text", "low_confidence", "position"}
            )

    def test_typography_is_not_a_disagreement(self):
        """The engines differ about the quotes on almost every page of
        a real volume, and about none of the words."""
        answer = ensemble.resolve(
            self.read(
                'the "court" said . . . so',
                "the \u201ccourt\u201d said ... so",
                'the "*court*" said ... so',
            )
        )

        self.assertEqual(answer["agreement"], ensemble.UNANIMOUS)
        self.assertEqual(answer["text"], 'the "court" said . . . so')
        self.assertEqual(answer["n_low_confidence"], 0)

    def test_a_markdown_heading_of_one_engine_is_no_disagreement(self):
        answer = ensemble.resolve(self.read("## FACTS", "### FACTS", "FACTS"))

        self.assertEqual(answer["agreement"], ensemble.UNANIMOUS)
        self.assertEqual(answer["text"], "## FACTS")

    def test_a_word_the_engines_read_alike_survives_a_voted_group(self):
        """Inside a voted group the words vote over the key too, so a
        curly quote is not one of the disputes."""
        answer = ensemble.resolve(
            self.read(
                "the court's word alpha",
                "the court\u2019s word xeta",
                "the court's word zeta",
            )
        )

        self.assertEqual(answer["agreement"], ensemble.VOTED)
        self.assertEqual(answer["n_low_confidence"], 1)
        self.assertEqual(answer["text"], "the court's word alpha")

    def test_the_key_leaves_the_words_alone(self):
        self.assertEqual(
            ensemble.compare_text("the \u201ccourt\u2019s\u201d *word*"),
            'the "court\'s" word',
        )
        self.assertEqual(ensemble.compare_text("appeal. . . ."), "appeal...")
        self.assertEqual(ensemble.compare_word("##"), "")

    def test_the_shown_spelling_of_an_agreed_word_has_no_gap(self):
        """The rank's engine wrote ``CP-1- 2021`` where two others wrote
        ``CP-1-2021``: one reading by key, and the text shows the
        spelling without the stray space, at the word (``vote_words``)
        and for a block read alike (``resolve``), whose ``source``
        names the engine it took it from."""
        tokens, _ = ensemble.vote_words(
            ensemble._pairs("No. CP-1- 2021 x"),
            [
                ensemble._pairs("No. CP-1-2021 y"),
                ensemble._pairs("No. CP-1-2021 z"),
            ],
        )
        self.assertEqual(tokens[1]["text"], "CP-1-2021")
        self.assertFalse(tokens[1].get("low_confidence"))

        answer = ensemble.resolve(
            self.read("No. CP-1- 2021 x", "No. CP-1-2021 x", "No. CP-1-2021 x")
        )
        self.assertEqual(answer["agreement"], ensemble.UNANIMOUS)
        self.assertEqual(answer["text"], "No. CP-1-2021 x")
        self.assertEqual(answer["source"], "mistral_ocr")
        # Alike to the letter, the rank's own spelling stays.
        answer = ensemble.resolve(self.read("a - b", "a - b", "a - b"))
        self.assertEqual(answer["source"], "dots_mocr")
        # A nested quote the same way: the spelling without the space.
        answer = ensemble.resolve(
            self.read(
                "father \u201c \u2018finally",
                "father \"'finally",
                "father \"'finally",
            )
        )
        self.assertEqual(answer["text"], "father \"'finally")
        self.assertEqual(answer["source"], "mistral_ocr")

    def test_a_quote_inside_a_quote_reads_alike_however_it_is_spaced(self):
        """Mistral wrote ``father “ ‘finally`` and ``justice’ ” so``
        where dots.mocr wrote ``father "'finally`` and ``justice'" so``:
        the same marks at the same ends, with a space between them.
        The key folds the space, and the pairing joins a lone mark onto
        its neighbour, an opening one forward and a closing one back,
        so the two engines read one word alike and are the majority
        over Surya, which drops the inner mark; the card is a warning,
        not a block nobody agrees on."""
        self.assertEqual(
            ensemble.compare_text("father \u201c \u2018finally have"),
            ensemble.compare_text("father \"'finally have"),
        )
        self.assertEqual(
            ensemble.compare_text("his justice\u2019 \u201d so"),
            ensemble.compare_text("his justice'\" so"),
        )
        self.assertEqual(
            ensemble._pairs("father \u201c \u2018finally have"),
            [
                ("father", "father"),
                ("\"'finally", "\u201c \u2018finally"),
                ("have", "have"),
            ],
        )
        self.assertEqual(
            ensemble._pairs("his justice\u2019 \u201d so"),
            [
                ("his", "his"),
                ("justice'\"", "justice\u2019 \u201d"),
                ("so", "so"),
            ],
        )
        # A straight mark goes to the neighbour that holds a mark. A
        # lone mark with no marked neighbour stays a word of its own.
        self.assertEqual(
            ensemble._pairs("said ' \"go"),
            [("said", "said"), ("'\"go", "' \"go")],
        )
        self.assertEqual(
            ensemble._pairs("go' \" now"),
            [("go'\"", "go' \""), ("now", "now")],
        )
        self.assertEqual(
            ensemble._pairs('a " b'), [("a", "a"), ('"', '"'), ("b", "b")]
        )
        self.assertEqual(ensemble._pairs("\u201d"), [('"', "\u201d")])

        tokens, disputed = ensemble.vote_words(
            ensemble._pairs("father \"'finally have"),
            [
                ensemble._pairs("father \u201c \u2018finally have"),
                ensemble._pairs("father \u201cfinally have"),
            ],
        )

        self.assertEqual(
            [t["text"] for t in tokens], ["father", "\"'finally", "have"]
        )
        self.assertTrue(tokens[1].get("majority"))
        self.assertFalse(tokens[1].get("low_confidence"))
        self.assertEqual(disputed, 0)

    def test_a_hyphen_with_a_space_after_it_is_the_hyphen(self):
        """Mistral wrote ``CP-23-CR-0001065- 2021`` for the docket
        number dots.mocr wrote as ``CP-23-CR-0001065-2021``: one
        reading with a space in it, not two readings. The key folds
        the space, the pairing reads the two words as one, and the
        two engines are the majority over Surya's comma; the card is
        a warning, not a block nobody agrees on. A dash between
        spaces is a mark of its own and stays."""
        self.assertEqual(
            ensemble.compare_text("No(s): CP-23-CR-0001065- 2021"),
            "No(s): CP-23-CR-0001065-2021",
        )
        # A run of dashes is one dash however it is spaced (#610).
        self.assertEqual(
            ensemble.compare_text("a - b"), ensemble.compare_text("a-b")
        )
        self.assertEqual(ensemble.compare_text("677 -- 679"), "677-679")
        self.assertEqual(
            ensemble.compare_text("677 - 679", hyphen_gaps=False), "677 - 679"
        )
        self.assertEqual(
            ensemble.compare_text("677- 679", hyphen_gaps=False), "677- 679"
        )
        self.assertEqual(
            ensemble._pairs("No(s): CP-23-CR-0001065- 2021"),
            [
                ("No(s):", "No(s):"),
                ("CP-23-CR-0001065-2021", "CP-23-CR-0001065- 2021"),
            ],
        )
        # The dash is a word of its own, and any run of dashes keys
        # as one.
        self.assertEqual(
            ensemble._pairs("a - b"), [("a", "a"), ("-", "-"), ("b", "b")]
        )
        self.assertEqual(
            ensemble._pairs("677 -- 679"),
            [("677", "677"), ("-", "--"), ("679", "679")],
        )

        tokens, disputed = ensemble.vote_words(
            ensemble._pairs("No(s): CP-23-CR-0001065-2021"),
            [
                ensemble._pairs("No(s): CP-23-CR-0001065- 2021"),
                ensemble._pairs("No(s): CP-23-CR-0001065, 2021"),
            ],
        )

        self.assertEqual(
            [t["text"] for t in tokens], ["No(s):", "CP-23-CR-0001065-2021"]
        )
        self.assertTrue(tokens[1].get("majority"))
        self.assertFalse(tokens[1].get("low_confidence"))
        self.assertEqual(disputed, 0)

    def test_an_empty_bracket_reads_alike_however_it_is_spaced(self):
        """#610: the court's alteration ``'express[ ]'`` (2129, p. 79).
        Mistral wrote ``'express[ ]'``, Surya ``'express[]'`` and
        dots.mocr dropped the bracket: three readings, a block nobody
        agrees on. The key folds the space inside the bracket and the
        pairing splits the bracket off the word, so Mistral and Surya
        are the majority over dots.mocr, a warning. The text is the
        engines' own: no spelling is rewritten."""
        self.assertEqual(
            ensemble.compare_text("an 'express[ ]' choice"),
            ensemble.compare_text("an 'express[]' choice"),
        )
        self.assertEqual(ensemble.compare_word("[  ]"), "[]")
        # A filled bracket keeps its spaces, and two words stay two.
        self.assertEqual(ensemble.compare_text("[ a ]"), "[ a ]")
        self.assertEqual(
            ensemble._pairs("an 'express[ ]' choice"),
            [
                ("an", "an"),
                ("'express", "'express"),
                ("[]", "[ ]"),
                ("'", "'"),
                ("choice", "choice"),
            ],
        )
        self.assertEqual(
            ensemble._pairs("use [ ] it"),
            [("use", "use"), ("[]", "[ ]"), ("it", "it")],
        )
        self.assertEqual(
            ensemble._pairs("a [b] c"),
            [("a", "a"), ("[b]", "[b]"), ("c", "c")],
        )

        tokens, disputed = ensemble.vote_words(
            ensemble._pairs("must make an 'express' choice"),
            [
                ensemble._pairs("must make an 'express[ ]' choice"),
                ensemble._pairs("must make an 'express[]' choice"),
            ],
        )

        self.assertEqual(
            [t["text"] for t in tokens],
            ["must", "make", "an", "'express[ ]'", "choice"],
        )
        self.assertTrue(tokens[3].get("majority"))
        self.assertFalse(tokens[3].get("low_confidence"))
        self.assertEqual(disputed, 0)

        # Spaced alike or not, the three agree: no card.
        answer = ensemble.resolve(
            self.read("a 'waive[]' b", "a 'waive[ ]' b", "a 'waive[ ]' b")
        )
        self.assertEqual(answer["agreement"], ensemble.UNANIMOUS)

    def test_a_hyphen_between_letters_reads_as_the_joined_word(self):
        """#610: a name broken at a line end (2129). dots.mocr kept the
        hyphen (``Mohort-er``), Surya joined the halves (``Mohorter``),
        Mistral left a space (``Mohort er``): a block nobody agrees on.
        The key drops a hyphen inside a word, so dots.mocr and Surya are
        the majority, and the shown spelling is the one without it."""
        self.assertEqual(
            ensemble.compare_word("Mohort-er"),
            ensemble.compare_word("Mohorter"),
        )
        self.assertEqual(
            ensemble.compare_text("a Mohort- er b"),
            ensemble.compare_text("a Mohorter b"),
        )

        # Between digits the hyphen counts: two numbers, not one.
        self.assertNotEqual(
            ensemble.compare_word("12-345"), ensemble.compare_word("123-45")
        )
        self.assertNotEqual(
            ensemble.compare_word("1-3"), ensemble.compare_word("13")
        )
        # Two engines' hyphen shows over one engine that lost it.
        self.assertEqual(
            ensemble._tidiest(["self-defense", "selfdefense", "self-defense"]),
            "self-defense",
        )
        self.assertEqual(
            ensemble._tidiest(["selfdefense", "self-defense", "self-defense"]),
            "self-defense",
        )

        tokens, disputed = ensemble.vote_words(
            ensemble._pairs("Diane Mohort-er filed"),
            [
                ensemble._pairs("Diane Mohort er filed"),
                ensemble._pairs("Diane Mohorter filed"),
            ],
        )

        self.assertEqual(
            [t["text"] for t in tokens], ["Diane", "Mohorter", "filed"]
        )
        self.assertTrue(tokens[1].get("majority"))
        self.assertFalse(tokens[1].get("low_confidence"))
        self.assertEqual(disputed, 0)

    def test_the_reporter_join_is_the_longest_window_that_names_one(self):
        """The join grows a run of words one at a time and stops where no
        name can start, and answers what trying every window of two to
        four words answered: the longest run that is a name, with what
        may follow it."""

        def every_window(words):
            out, index = [], 0
            while index < len(words):
                for size in range(
                    min(ensemble._REPORTER_WORDS, len(words) - index), 1, -1
                ):
                    if ensemble._reporter(
                        " ".join(words[index : index + size])
                    ):
                        out.append(" ".join(words[index : index + size]))
                        index += size
                        break
                else:
                    out.append(words[index])
                    index += 1
            return out

        for text in (
            "131 L. Ed. 2d 490",
            "115 S. Ct. 1555, 131 L. Ed. 2d, 490",
            "the court held that N. Y. S. 3d ; here",
            "F. Supp. 3d ) and F. App'x x",
            "L. Ed. 2d , the rest",
            "U.S. , So. 3d So. 2d",
            "Ill. App. 3d is not on the list",
            "the the the",
        ):
            words = text.split()
            self.assertEqual(
                ensemble._join_reporters(words), every_window(words), text
            )

    def test_the_key_of_a_text_is_cached(self):
        """A rebuild keys the same texts again and again: the second
        call of the same text is a hit."""
        ensemble.compare_text.cache_clear()
        ensemble.compare_text("131 L. Ed. 2d 490")
        ensemble.compare_text("131 L. Ed. 2d 490")

        self.assertEqual(ensemble.compare_text.cache_info().hits, 1)
        self.assertEqual(
            ensemble.compare_text("131 L. Ed. 2d 490", hyphen_gaps=False),
            ensemble.compare_text("131 L.Ed.2d 490", hyphen_gaps=False),
        )

    def test_a_reporter_reads_alike_however_it_is_spaced(self):
        """#610: ``131 L. Ed. 2d 490`` (dots.mocr), ``131 L.Ed.2d 490``
        (Mistral), ``181 L.Ed.2d 490`` (Surya, a misread digit). The
        spacing inside a reporter of the allowlist is no difference, so
        dots.mocr and Mistral are the majority over Surya's digit. A
        name off the list, and a word that only looks like one, keep
        their spaces."""
        self.assertEqual(
            ensemble.compare_text("115 S. Ct. 1555, 131 L. Ed. 2d 490"),
            ensemble.compare_text("115 S.Ct. 1555, 131 L.Ed.2d 490"),
        )
        self.assertEqual(
            ensemble.compare_text("N. Y. S. 3d,"),
            ensemble.compare_text("N.Y.S.3d,"),
        )
        self.assertNotEqual(
            ensemble.compare_text("Ill. App. 3d"),
            ensemble.compare_text("Ill.App.3d"),
        )
        self.assertEqual(
            ensemble._pairs("131 L. Ed. 2d 490"),
            [("131", "131"), ("L.Ed.2d", "L. Ed. 2d"), ("490", "490")],
        )

        tokens, disputed = ensemble.vote_words(
            ensemble._pairs("1555, 131 L. Ed. 2d 490"),
            [
                ensemble._pairs("1555, 131 L.Ed.2d 490"),
                ensemble._pairs("1555, 181 L.Ed.2d 490"),
            ],
        )

        self.assertEqual(
            # The spelling two engines wrote shows (``_tidiest``).
            [t["text"] for t in tokens],
            ["1555,", "131", "L.Ed.2d", "490"],
        )
        self.assertTrue(tokens[1].get("majority"))
        self.assertFalse(any(t.get("low_confidence") for t in tokens))
        self.assertEqual(disputed, 0)

    def test_an_ellipsis_is_a_word_of_its_own(self):
        """#610: ``through another... source`` (dots.mocr), ``through
        another . . . source`` (Mistral), ``through another source``
        (Surya, which dropped it). The dots read alike already
        (``_DOT_RUN``); attached or set apart, they are a word of their
        own, so every engine reads ``another`` and dots.mocr and Mistral
        are the majority over Surya on the ellipsis. A lone period
        stays a word of its own."""
        self.assertEqual(
            ensemble.compare_text("through another... source"),
            ensemble.compare_text("through another . . . source"),
        )
        self.assertEqual(
            ensemble._pairs("through another . . . source"),
            [
                ("through", "through"),
                ("another", "another"),
                ("...", ". . ."),
                ("source", "source"),
            ],
        )
        self.assertEqual(
            ensemble._pairs("a . b"), [("a", "a"), (".", "."), ("b", "b")]
        )

        tokens, disputed = ensemble.vote_words(
            ensemble._pairs('through another... source."4'),
            [
                ensemble._pairs('through another . . . source."4'),
                ensemble._pairs('through another source."4'),
            ],
        )

        self.assertEqual(
            [t["text"] for t in tokens],
            ["through", "another", "...", 'source."4'],
        )
        self.assertTrue(tokens[2].get("majority"))
        self.assertEqual(
            ensemble.join_tokens(tokens), 'through another... source."4'
        )
        self.assertFalse(any(t.get("low_confidence") for t in tokens))
        self.assertEqual(disputed, 0)

    def test_an_abbreviation_of_single_letters_reads_alike_spaced(self):
        """#610: ``(S.D.N. Y. 2005)`` (dots.mocr), ``(S.D.N. Y 2005)``
        (Mistral, the period lost), ``(S.D.N.Y. 2005)`` (Surya). The
        space inside the court's abbreviation closes up, so dots.mocr
        and Surya are the majority over Mistral's missing period. A
        name after an initial keeps its space."""
        self.assertEqual(
            ensemble.compare_text("477 (S.D.N. Y. 2005)."),
            ensemble.compare_text("477 (S.D.N.Y. 2005)."),
        )
        self.assertNotEqual(
            ensemble.compare_text("John A. Smith"),
            ensemble.compare_text("John A.Smith"),
        )
        self.assertEqual(
            ensemble._pairs("477 (S.D.N. Y. 2005)."),
            [
                ("477", "477"),
                ("(S.D.N.Y.", "(S.D.N. Y."),
                ("2005).", "2005)."),
            ],
        )

        tokens, disputed = ensemble.vote_words(
            ensemble._pairs("477 (S.D.N. Y. 2005)."),
            [
                ensemble._pairs("477 (S.D.N. Y 2005)."),
                ensemble._pairs("477 (S.D.N.Y. 2005)."),
            ],
        )

        self.assertTrue(tokens[1].get("majority"))
        self.assertFalse(any(t.get("low_confidence") for t in tokens))
        self.assertEqual(disputed, 0)

    def test_a_paragraph_or_section_sign_reads_alike_spaced(self):
        """#610: ``Comp. ¶ 8);`` and ``Comp. ¶8);``, ``§ 1983`` and
        ``§1983``: one reference spaced two ways."""
        self.assertEqual(
            ensemble.compare_text("Comp. ¶ 8);"),
            ensemble.compare_text("Comp. ¶8);"),
        )
        self.assertEqual(
            ensemble.compare_text("42 U.S.C. §§ 1983"),
            ensemble.compare_text("42 U.S.C. §§1983"),
        )
        # The sign is a word of its own, attached or set apart.
        for text in ("Comp. ¶ 8);", "Comp. ¶8);"):
            self.assertEqual(
                ensemble._pairs(text),
                [("Comp.", "Comp."), ("¶", "¶"), ("8);", "8);")],
            )

    def test_words_the_base_missed_that_a_majority_read_are_settled(self):
        """#610: dots.mocr, the base, read nothing of ``the alleged
        conspirators.”``, and Mistral and Surya read it alike: two of
        three, a majority, as on a word the base read otherwise. The
        words go in as ``majority`` (a warning), not marked for a
        person; a tie of two engines still is."""
        tokens, disputed = ensemble.vote_words(
            ensemble._pairs("minds among Lawrence"),
            [
                ensemble._pairs(
                    "minds among the alleged conspirators. Lawrence"
                ),
                ensemble._pairs(
                    "minds among the alleged conspirators. Lawrence"
                ),
            ],
        )

        self.assertEqual(
            [t["text"] for t in tokens],
            ["minds", "among", "the", "alleged", "conspirators.", "Lawrence"],
        )
        put_in = [t for t in tokens if t.get("inserted")]
        self.assertEqual(len(put_in), 3)
        self.assertTrue(all(t.get("majority") for t in put_in))
        self.assertFalse(any(t.get("low_confidence") for t in tokens))
        self.assertEqual(disputed, 0)

        # Two engines: the other's words are a tie, still marked.
        tokens, disputed = ensemble.vote_words(
            ensemble._pairs("minds among Lawrence"),
            [ensemble._pairs("minds among the alleged Lawrence")],
        )
        self.assertTrue(
            all(t.get("low_confidence") for t in tokens if t.get("inserted"))
        )
        self.assertEqual(disputed, 2)

    def test_a_comma_after_an_ellipsis_is_a_word_of_its_own(self):
        """#610: ``face ..., be`` (dots.mocr), ``face . . . , be``
        (Mistral), ``face . . . be`` (Surya, no comma). The ellipsis
        and the comma are split off the word, so every engine reads
        ``face`` and the ellipsis, and the comma is a majority's."""
        self.assertEqual(
            ensemble._pairs("on their face . . . , be"),
            [
                ("on", "on"),
                ("their", "their"),
                ("face", "face"),
                ("...", ". . ."),
                (",", ","),
                ("be", "be"),
            ],
        )
        tokens, disputed = ensemble.vote_words(
            ensemble._pairs("on their face ..., be"),
            [
                ensemble._pairs("on their face . . . , be"),
                ensemble._pairs("on their face . . . be"),
            ],
        )
        self.assertEqual(tokens[4]["text"], ",")
        self.assertTrue(tokens[4].get("majority"))
        self.assertTrue(tokens[4].get("attach"))
        self.assertEqual(disputed, 0)

    def test_a_mark_split_off_its_word_lines_up_the_words(self):
        """#610: the engines set an ellipsis, a dash, a sign or an empty
        bracket against their words each their own way. Joined to a
        neighbour, the mark made every engine's word a different word,
        and the block went to a vote nobody wins; split off, the words
        line up and the mark is a word of its own. Cards of 2677, 2129
        and the corpus sample, each blocking before."""
        cases = [
            # Mistral wrote no space after the ellipsis.
            (
                "no restriction—it would",
                "no restriction—...it would",
                "no restriction—... it would",
            ),
            (
                "they wanted... like, they",
                "they wanted...like, they",
                "they wanted . . like, they",
            ),
            # One dash, spelled three ways.
            (
                "robbery with – – for the",
                "robbery with -- for the",
                "robbery with — for the",
            ),
            (
                "the conversation . . . —have it",
                "the conversation ...—have it",
                "the conversation—have it",
            ),
            ("(§ 13.3).)", "(¶ 13,3).)", "(¶ 13.3).)"),
            (
                "generally accepted",
                "generally[ ]accepted",
                "generally [accepted",
            ),
            ("adverse[ ] to", "adverse[ ]' to", "adverse ['] to"),
            ("said....” He", "said.” He", "said. . . .” He"),
        ]
        for base, *others in cases:
            with self.subTest(base=base):
                tokens, disputed = ensemble.vote_words(
                    ensemble._pairs(base),
                    [ensemble._pairs(other) for other in others],
                )
                self.assertEqual(disputed, 0)
                self.assertFalse(any(t.get("low_confidence") for t in tokens))

    def test_a_split_mark_keeps_the_spacing_of_the_page(self):
        """A piece printed against the word before it is ``attach``, so
        the text of the tokens is the engine's own: no space goes in."""
        for text in (
            "no restriction—it would",
            "they wanted...like, they",
            "the court's alteration 'express[ ]' and ¶8);",
            "said....” He",
        ):
            with self.subTest(text=text):
                tokens, _ = ensemble.vote_words(
                    ensemble._pairs(text), [ensemble._pairs(text)]
                )
                self.assertEqual(ensemble.join_tokens(tokens), text)
        tokens, _ = ensemble.vote_words(
            ensemble._pairs("no restriction—it would"),
            [ensemble._pairs("no restriction—it would")],
        )
        self.assertEqual(
            [(t["text"], bool(t.get("attach"))) for t in tokens],
            [
                ("no", False),
                ("restriction", False),
                ("—", True),
                ("it", True),
                ("would", False),
            ],
        )

    def test_a_dash_inside_a_word_or_a_range_stays(self):
        """A hyphen after a letter or a digit is part of the word
        (``self-defense``, ``CP-23``), and so is one dash between two
        digits (``17–19``): split, a range would read as three words
        against one engine's ``17-19``."""
        for text, words in (
            ("self-defense", ["self-defense"]),
            ("CP-23-CR-0001065-2021", ["CP-23-CR-0001065-2021"]),
            ("pages 17–19, and", ["pages", "17–19,", "and"]),
            ("a 'quote'-that", ["a", "'quote'", "-", "that"]),
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    [shown for _, shown in ensemble._pairs(text)], words
                )
        self.assertEqual(
            ensemble.compare_text("pages 17–19"),
            ensemble.compare_text("pages 17-19"),
        )
        # A block that differs only by how a dash between two words is
        # written reads alike, however it is spelled or spaced.
        keys = {
            ensemble.compare_text(text)
            for text in (
                "restriction—it",
                "restriction-it",
                "restriction - it",
                "restriction — it",
                "restriction--it",
            )
        }
        self.assertEqual(len(keys), 1)

    def test_a_dropped_mark_gives_the_word_after_it_its_space(self):
        """Two engines read ``restriction it`` where dots.mocr read
        ``restriction—it``: the dash loses the vote, and ``it``, glued
        to it in dots.mocr's read, must not run into ``restriction``."""
        tokens, _ = ensemble.vote_words(
            ensemble._pairs("no restriction—it would"),
            [
                ensemble._pairs("no restriction it would"),
                ensemble._pairs("no restriction it would"),
            ],
        )
        self.assertEqual(
            ensemble.join_tokens(tokens), "no restriction it would"
        )

    def test_the_page_number_reader_keeps_the_space_after_leader_dots(self):
        """``carries_number`` reads the last word of a line as written: a
        number after leader dots stays a word of its own."""
        self.assertEqual(
            ensemble.compare_text(". . . 677", hyphen_gaps=False), "... 677"
        )

    def test_a_dash_between_words_reads_alike_spaced(self):
        """#610: ``municipality' - that`` (dots.mocr),
        ``municipality'-that`` (Mistral), ``municipality' that``
        (Surya, no dash)."""
        self.assertEqual(
            ensemble.compare_text("the municipality' - that is,"),
            ensemble.compare_text("the municipality'-that is,"),
        )
        tokens, disputed = ensemble.vote_words(
            ensemble._pairs("the municipality' - that is,"),
            [
                ensemble._pairs("the municipality'-that is,"),
                ensemble._pairs("the municipality' that is,"),
            ],
        )
        # The dash is a word of its own, attached or set apart.
        self.assertEqual(
            [t["text"] for t in tokens],
            ["the", "municipality'", "-", "that", "is,"],
        )
        self.assertTrue(tokens[2].get("majority"))
        self.assertEqual(disputed, 0)
        self.assertEqual(
            ensemble.join_tokens(tokens), "the municipality' - that is,"
        )

    def test_a_word_only_the_other_engine_read_is_marked_and_counted(self):
        """Two engines make every difference a tie, and the same tie on
        a word the base does have is marked. So the word goes in,
        marked, and the count and the mark say the same thing."""
        tokens, disputed = ensemble.vote_words(
            ensemble._pairs("alpha gamma"),
            [ensemble._pairs("alpha beta gamma")],
        )

        self.assertEqual(
            tokens,
            [
                {"text": "alpha", "position": 0},
                {
                    "text": "beta",
                    "low_confidence": True,
                    "inserted": True,
                    # The run went in before the base's second word.
                    "position": 1,
                },
                {"text": "gamma", "position": 1},
            ],
        )
        self.assertEqual(disputed, 1)

    def test_a_join_of_two_words_never_deletes_the_second(self):
        """#391: two engines read the pilcrow and the number as one
        word, and the base read them as two. The span is recorded at
        the first position, so the second holds no reading of theirs.
        That is not a vote to drop the word, and it deleted a citation
        number of a real opinion."""
        tokens, disputed = ensemble.vote_words(
            ensemble._pairs("La.), \u00b6 235-236. No one"),
            [
                ensemble._pairs("La.), \u00b6\u00b6235\u2013236. No one"),
                ensemble._pairs("La.), \u00b61235-236. No one"),
            ],
        )

        self.assertEqual(
            ensemble.join_tokens(tokens), "La.), \u00b6 235-236. No one"
        )
        # The sign is a word of its own (#610), so the number lines up
        # in all three reads and a majority settles both.
        self.assertFalse(any(t.get("low_confidence") for t in tokens))
        self.assertEqual(disputed, 0)

    def test_a_join_two_engines_agree_on_writes_the_tail_once(self):
        """The other side of #391: both engines joined the two base
        words the same way, and their reading won at the head. It
        holds the tail already, so the base's own tail word must not
        go in after it."""
        tokens, _ = ensemble.vote_words(
            ensemble._pairs("the wordone wordtwo end"),
            [
                ensemble._pairs("the wordonewordtwo end"),
                ensemble._pairs("the wordonewordtwo end"),
            ],
        )

        self.assertEqual(
            " ".join(token["text"] for token in tokens),
            "the wordonewordtwo end",
        )

    def test_a_join_one_engine_alone_makes_leaves_the_split(self):
        """One engine cannot carry the head, so the base's two words
        both stand."""
        tokens, _ = ensemble.vote_words(
            ensemble._pairs("the wordone wordtwo end"),
            [
                ensemble._pairs("the wordonewordtwo end"),
                ensemble._pairs("the wordone wordtwo end"),
            ],
        )

        self.assertEqual(
            " ".join(token["text"] for token in tokens),
            "the wordone wordtwo end",
        )

    def test_an_engine_that_abstains_confirms_nothing(self):
        """A word the other engines did not answer for is not a word
        every engine read, so it carries the majority flag (#380)."""
        tokens, _ = ensemble.vote_words(
            ensemble._pairs("alpha beta gamma delta"),
            [
                ensemble._pairs("alpha betagamma delta"),
                ensemble._pairs("alpha beta gamma delta"),
            ],
        )

        by_word = {token["text"]: token for token in tokens}
        self.assertEqual(by_word["gamma"].get("majority"), True)

    def test_an_engine_that_read_nothing_still_votes_to_drop(self):
        """A deletion is a reading, and a majority of them drops the
        word. #391 changed the join alone."""
        tokens, _ = ensemble.vote_words(
            ensemble._pairs("alpha beta gamma"),
            [ensemble._pairs("alpha gamma"), ensemble._pairs("alpha gamma")],
        )

        self.assertEqual(
            [token["text"] for token in tokens], ["alpha", "gamma"]
        )

    def test_a_word_only_a_minority_read_is_dropped(self):
        tokens, disputed = ensemble.vote_words(
            ensemble._pairs("alpha gamma"),
            [
                ensemble._pairs("alpha beta gamma"),
                ensemble._pairs("alpha gamma"),
            ],
        )

        self.assertEqual([t["text"] for t in tokens], ["alpha", "gamma"])
        self.assertEqual(disputed, 0)

    def test_a_word_a_majority_read_goes_in_settled(self):
        """A word the base missed and a majority read goes in, settled
        as a majority's word, not counted for a person (#610)."""
        tokens, disputed = ensemble.vote_words(
            ensemble._pairs("the quick fox"),
            [
                ensemble._pairs("the quick brown fox"),
                ensemble._pairs("the quick brown fox"),
            ],
        )

        self.assertEqual(
            [t["text"] for t in tokens], ["the", "quick", "brown", "fox"]
        )
        self.assertTrue(tokens[2].get("majority"))
        self.assertEqual(disputed, 0)

    def test_an_engine_that_read_nothing_does_not_vote(self):
        """One engine calls a region a picture and reads no word of it
        while the other reads the paragraph. An empty read is not a
        reading of the text, and it must not take it away."""
        answer = ensemble.resolve(self.read("", "the paragraph"))

        self.assertEqual(answer["text"], "the paragraph")
        self.assertEqual(answer["agreement"], ensemble.SINGLE)
        self.assertEqual(answer["source"], "mistral_ocr")
        self.assertEqual(answer["silent"], ["dots_mocr"])
        self.assertEqual(answer["n_low_confidence"], 0)

    def test_a_group_no_engine_read_stays_empty(self):
        answer = ensemble.resolve(self.read("", ""))

        self.assertEqual(answer["text"], "")
        self.assertEqual(answer["silent"], [])

    def test_the_engines_that_read_decide_among_themselves(self):
        answer = ensemble.resolve(
            self.read("", "the court held", "the court held")
        )

        self.assertEqual(answer["agreement"], ensemble.UNANIMOUS)
        self.assertEqual(answer["agreeing"], ["mistral_ocr", "surya"])
        self.assertEqual(answer["silent"], ["dots_mocr"])

    def test_the_first_engine_of_the_table_is_the_base(self):
        answer = ensemble.resolve(
            self.read("alpha beta", "alpha xeta", "alpha zeta")
        )

        self.assertEqual(answer["source"], "dots_mocr")
        self.assertEqual(list(opinion_ocr.ENGINES)[0], "dots_mocr")

    def test_a_spaced_ellipsis_is_one_word(self):
        """Surya writes the ``. . .`` of the page where Mistral writes
        ``...``, and the block key reads them alike; the word vote must
        too, or a block that agrees to the letter goes to a vote. The
        ellipsis is one word of its own (#610)."""
        self.assertEqual(
            ensemble._pairs("sentence . . . must"),
            [("sentence", "sentence"), ("...", ". . ."), ("must", "must")],
        )
        self.assertEqual(
            ensemble._pairs("end ."), [("end", "end"), (".", ".")]
        )

        # Three readings that differ pairwise, so the block is voted
        # word by word; the ellipsis is the one word every engine read.
        answer = ensemble.resolve(
            self.read(
                "sentence ... must be",
                "sentence ... must bee",
                "sentenze . . . must be",
            )
        )

        self.assertEqual(answer["agreement"], ensemble.VOTED)
        self.assertEqual(answer["n_low_confidence"], 0)
        self.assertEqual(
            [token.get("majority", False) for token in answer["tokens"]],
            [True, False, False, True],
        )
        self.assertEqual(answer["text"], "sentence ... must be")


# ── the document ─────────────────────────────────────────────────────
class EnsembleTestCase(OpinionOcrTestCase):
    """The fixture of the OCR glue, plus a reader of the bucket."""

    def setUp(self):
        super().setUp()
        patcher = patch(
            "scanning.s3_sync.download_json_object",
            side_effect=self.read_object,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def read_object(self, key):
        """The bucket's answer to one JSON read."""
        if key not in self.objects:
            raise KeyError(key)
        return json.loads(json.dumps(self.objects[key]))

    def glue(self, opinion=None):
        """Write the OCR documents of one opinion, and reload the row."""
        opinion = opinion or self.opinion
        opinion_ocr.write(opinion, self.inputs())
        opinion.refresh_from_db()
        return opinion

    def run_ensemble(self, opinion=None):
        """Glue the OCR documents, then write the text."""
        opinion = self.glue(opinion)
        return ensemble.rerun(opinion)

    def edit(self):
        """One page edit of the scan, for an address of kind ``edit``."""
        if not hasattr(self, "_edit"):
            self._edit = PageEdit.objects.create(
                scan=self.scan,
                kind=PageEdit.Kind.ROTATE_PAGE,
                pdf_page=2,
                value="90",
                source_fingerprint=self.scan.source_fingerprint,
            )
        return self._edit

    def one_body_block(self):
        """Let Mistral read the body of every page as one block."""
        document = mistral_document()
        for page in document["pages"]:
            page["blocks"] = [
                block(
                    BODY_A[0],
                    BODY_A[1],
                    BODY_B[2],
                    BODY_B[3],
                    text="body A and B",
                )
            ]
        self.objects[self.apply_run.extract_key] = document
        return document

    def stored(self, opinion=None) -> dict:
        """The ensemble document in the bucket."""
        opinion = opinion or self.opinion
        return self.uploads[ensemble.document_key(opinion)]


class TestTheDocument(EnsembleTestCase):
    def test_the_text_of_a_page_is_its_groups_in_order(self):
        document = self.run_ensemble()

        page = document["pages"][1]
        self.assertEqual(page["text"], "body A 2\n\nbody B 2")
        self.assertEqual(
            [group["agreement"] for group in page["groups"]],
            [ensemble.UNANIMOUS] * 2,
        )
        self.assertEqual([g["band"] for g in page["groups"]], ["body", "body"])

    def test_the_page_number_is_left_out(self):
        """The running head carries the approved number of the page,
        and the glue marks it in every engine (#396). The group goes
        whole, with no partial: every engine read the head alike."""
        document = self.run_ensemble()

        page = document["pages"][1]
        self.assertEqual(len(page["dropped"]), 1)
        drop = page["dropped"][0]
        self.assertEqual(drop["reason"], opinion_ocr.PAGE_NUMBER)
        self.assertFalse(drop["partial"])
        self.assertEqual(sorted(drop["engines"]), ["dots_mocr", "mistral_ocr"])
        self.assertEqual(page["counts"]["partial"], 0)

    def test_the_text_of_the_opinion_before_is_left_out(self):
        """The first page is shared, and the running head above the
        caption belongs to the opinion before this one (#293). The
        mask of ``boundaries.outside_rects`` takes it out."""
        document = self.run_ensemble()

        page = document["pages"][0]
        self.assertEqual(page["text"], "body A 1\n\nbody B 1")
        self.assertEqual(page["dropped"][0]["reason"], "outside")

    def test_every_group_names_its_place_in_the_text(self):
        document = self.run_ensemble()

        page = document["pages"][1]
        for group in page["groups"]:
            self.assertEqual(
                page["text"][group["start"] : group["end"]], group["text"]
            )

    def test_a_group_under_a_redaction_is_left_out(self):
        self.redact(2, BODY_A_PT)

        document = self.run_ensemble()

        page = document["pages"][1]
        self.assertEqual(page["text"], "body B 2")
        self.assertEqual(
            sorted(d["reason"] for d in page["dropped"]),
            [opinion_ocr.PAGE_NUMBER, "redaction"],
        )
        self.assertEqual(page["counts"]["dropped"], 2)

    def test_a_part_of_a_block_under_a_box_is_a_partial_drop(self):
        self.redact(2, [36.0, 108.0, 288.0, 200.0])

        document = self.run_ensemble()

        page = document["pages"][1]
        self.assertTrue(self.redaction_drop(page)["partial"])
        self.assertEqual(page["counts"]["partial"], 1)

    @staticmethod
    def redaction_drop(page: dict) -> dict:
        """The one drop of a page a redaction made; the page number
        makes the other (#396)."""
        return next(d for d in page["dropped"] if d["reason"] == "redaction")

    def test_a_box_over_one_cell_of_a_block_keeps_the_other_cells(self):
        """The daily shape of it: one engine reads the body as one
        block, and a redaction covers one cell of the other engine
        whole. The block is out, the covered cell is out, and the clean
        cell is the text, with the block's engine silent in the group.
        Nothing is lost that was not under the box, so no partial drop
        is counted; the one reading left is the card."""
        self.one_body_block()
        self.redact(2, BODY_A_PT)

        built = self.run_ensemble()

        page = built["pages"][1]
        self.assertEqual(page["text"], "body B 2")
        group = page["groups"][0]
        self.assertEqual(group["silent"], ["mistral_ocr"])
        self.assertEqual(
            group["engines"]["mistral_ocr"]["excluded"], "redaction"
        )
        self.assertEqual(group["engines"]["dots_mocr"]["excluded"], None)
        self.assertEqual(group["level"], ensemble.BLOCKING)
        self.assertEqual(
            [d["reason"] for d in page["dropped"]], [opinion_ocr.PAGE_NUMBER]
        )
        self.assertEqual(page["counts"]["partial"], 0)

    def test_a_block_only_one_engine_saw_is_a_disagreement(self):
        """The other engine drew no box there. Nothing votes, and the
        page must still say that they did not read it alike."""
        document = mistral_document()
        for page in document["pages"]:
            page["blocks"] = [
                entry
                for entry in page["blocks"]
                if not entry["content"].startswith("body A")
            ]
        self.objects[self.apply_run.extract_key] = document

        built = self.run_ensemble()

        page = built["pages"][1]
        group = next(g for g in page["groups"] if "body A 2" in g["text"])
        self.assertEqual(group["agreement"], ensemble.SINGLE)
        self.assertEqual(group["silent"], [])
        self.assertEqual(page["counts"]["differing"], 1)

    def test_a_page_one_engine_did_not_read_names_it(self):
        document = mistral_document()
        document["pages"][2]["blocks"] = []
        document["pages"][2]["error"] = "not read"
        self.objects[self.apply_run.extract_key] = document

        built = self.run_ensemble()

        page = built["pages"][1]
        self.assertEqual(page["engines"], ["dots_mocr", "mistral_ocr"])
        self.assertEqual(page["missing"], ["mistral_ocr"])
        self.assertEqual(page["counts"]["differing"], len(page["groups"]))

    def test_the_engines_that_differ_make_one_voted_group(self):
        self.disagree()

        document = self.run_ensemble()

        page = document["pages"][1]
        voted = [g for g in page["groups"] if g["agreement"] == ensemble.VOTED]
        self.assertEqual(len(voted), 1)
        self.assertGreater(voted[0]["n_low_confidence"], 0)
        self.assertEqual(
            sorted(voted[0]["engines"]), ["dots_mocr", "mistral_ocr"]
        )

    def test_a_picture_box_of_one_engine_keeps_the_other_s_text(self):
        """The engines align a paragraph with a box one of them read
        nothing in. The text stays, and the page says they differ."""
        document = mistral_document()
        for page in document["pages"]:
            for entry in page["blocks"]:
                if entry["content"].startswith("body A"):
                    entry["content"] = ""
                    entry["type"] = "picture"
        self.objects[self.apply_run.extract_key] = document

        built = self.run_ensemble()

        page = built["pages"][1]
        self.assertIn("body A 2", page["text"])
        group = next(g for g in page["groups"] if "body A 2" in g["text"])
        self.assertEqual(group["silent"], ["mistral_ocr"])
        self.assertEqual(page["counts"]["differing"], 1)

    def test_a_page_nobody_read_carries_its_reason(self):
        self.objects[self.apply_run.extract_key] = mistral_document()
        from scanning.tests.test_opinion_ocr import dots_document

        self.objects[self.apply_run.ocr_key] = dots_document(failed=(1, 2, 3))
        for page in self.objects[self.apply_run.extract_key]["pages"]:
            page["blocks"] = []
            page["error"] = "not read"

        document = self.run_ensemble()

        page = document["pages"][0]
        self.assertEqual(page["error"], "not read")
        self.assertEqual(page["groups"], [])
        self.assertEqual(page["text"], "")

    def test_a_page_nobody_measured_carries_its_reason(self):
        """No detection and no render measured the page, so no box of
        it is in points. The page has no text, and it says why."""
        page = {
            "page_in_opinion": 0,
            "page_index": 0,
            "pdf_page": 1,
            "source": None,
            "frame": None,
            "units": [],
        }

        entry = ensemble.build_page(
            {"dots_mocr": page, "mistral_ocr": dict(page)}, 0
        )

        self.assertEqual(entry["error"], ensemble.UNMEASURED)
        self.assertEqual(entry["text"], "")
        self.assertEqual(entry["groups"], [])

    def test_the_document_names_the_opinion_and_the_engines(self):
        document = self.run_ensemble()

        self.assertEqual(document["engines"], ["dots_mocr", "mistral_ocr"])
        self.assertEqual(document["opinion"]["first_printed_page"], 502)
        self.assertEqual(document["apply_run"], "a1")
        self.assertEqual(len(document["pages"]), 3)
        # Two body groups a page: every header is out, the first as
        # the opinion before and the others as the page number.
        self.assertEqual(document["counts"]["groups"], 6)

    def test_the_document_lands_beside_the_engine_files(self):
        self.run_ensemble()

        self.assertEqual(
            ensemble.document_key(self.opinion),
            f"{self.prefix}jobs/opinions/502.0/r0/ensemble.json",
        )
        self.assertIn(ensemble.document_key(self.opinion), self.uploads)

    def test_an_engine_document_short_of_a_page_fails_the_row(self):
        self.glue()
        key = opinion_ocr.engine_key(self.opinion, "mistral_ocr")
        self.objects[key]["pages"] = self.objects[key]["pages"][:1]

        with self.assertRaises(ensemble.EnsembleError) as caught:
            ensemble.rerun(self.opinion)

        self.assertIn("has no page 2", str(caught.exception))

    def disagree(self, text="body A one"):
        """Make the Mistral read of one block differ from the dots one."""
        document = mistral_document()
        for page in document["pages"]:
            for entry in page["blocks"]:
                if entry["content"].startswith("body A"):
                    entry["content"] = text
        self.objects[self.apply_run.extract_key] = document


# ── the rows ─────────────────────────────────────────────────────────
class TestTheRows(EnsembleTestCase):
    def test_one_row_per_page_with_its_address(self):
        self.run_ensemble()

        rows = list(OpinionText.objects.filter(opinion=self.opinion))
        self.assertEqual([row.page_in_opinion for row in rows], [0, 1, 2])
        self.assertEqual([row.page_index for row in rows], [1, 2, 3])
        self.assertEqual([row.source_page for row in rows], [2, 3, 4])
        self.assertIsNone(rows[0].source_edit_id)
        self.assertEqual(rows[0].apply_run_id, self.apply_run.pk)
        self.assertTrue(rows[0].text.startswith("body A 1"))
        self.assertTrue(rows[1].text.startswith("body A 2"))

    def test_the_text_is_a_cache_and_the_human_text_is_not(self):
        self.run_ensemble()
        row = OpinionText.objects.get(opinion=self.opinion, page_in_opinion=0)
        row.human_text = "what the curator typed"
        row.save(update_fields=["human_text"])

        self.run_ensemble()

        row.refresh_from_db()
        self.assertEqual(row.human_text, "what the curator typed")
        self.assertEqual(row.current_text, "what the curator typed")
        self.assertTrue(row.text.startswith("body A 1"))

    def test_a_row_of_a_page_the_opinion_lost_is_deleted(self):
        self.run_ensemble()
        OpinionText.objects.create(
            opinion=self.opinion, page_in_opinion=7, page_index=9
        )

        self.run_ensemble()

        self.assertEqual(
            OpinionText.objects.filter(opinion=self.opinion).count(), 3
        )

    def test_the_address_of_an_edited_page_is_one_based(self):
        """``detections.source_of_entry`` is the one rule: the apply
        writes the page of an edit 0-based inside its shard, and a
        rotation writes 0."""
        page = page_of()
        page["source"] = {"kind": "edit", "edit_id": self.edit().pk, "page": 0}

        ensemble.write_rows(self.opinion, document_of(page))

        row = OpinionText.objects.get(opinion=self.opinion, page_in_opinion=0)
        self.assertEqual(row.source_page, 1)
        self.assertEqual(row.source_edit_id, self.edit().pk)

    def test_the_pages_are_written_in_one_statement(self):
        """One upsert for every page under the row lock, and one delete
        of the pages the opinion lost (#603), however long it is."""
        ensemble.write_rows(self.opinion, document_of(page_of(0)))
        pages = [page_of(i, text=f"page {i}") for i in range(4)]

        with self.assertNumQueries(2):
            self.assertEqual(
                ensemble.write_rows(self.opinion, document_of(*pages)), 4
            )

        self.assertEqual(
            list(
                OpinionText.objects.filter(opinion=self.opinion).values_list(
                    "page_in_opinion", "text"
                )
            ),
            [(i, f"page {i}") for i in range(4)],
        )

    def test_a_written_page_keeps_its_human_text_and_its_birth(self):
        ensemble.write_rows(self.opinion, document_of(page_of(0)))
        row = OpinionText.objects.get(opinion=self.opinion, page_in_opinion=0)
        row.human_text = "what the curator typed"
        row.save(update_fields=["human_text"])

        ensemble.write_rows(self.opinion, document_of(page_of(0, text="new")))

        again = OpinionText.objects.get(pk=row.pk)
        self.assertEqual(again.text, "new")
        self.assertEqual(again.human_text, "what the curator typed")
        self.assertEqual(again.date_created, row.date_created)
        self.assertGreater(again.date_modified, row.date_modified)

    def test_a_page_the_opinion_lost_keeps_a_curator_s_text(self):
        """An opinion does grow shorter, and ``human_text`` is never
        discarded (#335)."""
        self.run_ensemble()
        last = OpinionText.objects.get(opinion=self.opinion, page_in_opinion=2)
        last.human_text = "what the curator typed"
        last.save(update_fields=["human_text"])
        empty = OpinionText.objects.create(
            opinion=self.opinion, page_in_opinion=3, page_index=4
        )

        ensemble.write_rows(self.opinion, document_of(page_of(0), page_of(1)))

        last.refresh_from_db()
        self.assertEqual(last.human_text, "what the curator typed")
        self.assertFalse(OpinionText.objects.filter(pk=empty.pk).exists())

    def test_a_disagreement_names_its_place_and_every_reading(self):
        document = document_of(
            page_of(
                text="alpha beta",
                groups=[
                    {
                        "start": 0,
                        "end": 10,
                        "agreement": ensemble.VOTED,
                        # Two engines, one word apart: no two agree on it.
                        "n_low_confidence": 1,
                        "engines": {
                            "dots_mocr": {"text": "alpha beta"},
                            "mistral_ocr": {"text": "alpha peta"},
                        },
                    }
                ],
            )
        )

        ensemble.write_rows(self.opinion, document)

        row = OpinionText.objects.get(opinion=self.opinion, page_in_opinion=0)
        self.assertEqual(
            row.disagreements,
            [
                {
                    "start": 0,
                    "end": 10,
                    "section": ensemble.BODY,
                    "agreement": ensemble.VOTED,
                    "level": ensemble.BLOCKING,
                    "variants": {
                        "dots_mocr": "alpha beta",
                        "mistral_ocr": "alpha peta",
                    },
                }
            ],
        )

    def test_a_group_the_engines_agree_on_is_no_disagreement(self):
        document = document_of(
            page_of(
                groups=[
                    {
                        "start": 0,
                        "end": 8,
                        "agreement": ensemble.UNANIMOUS,
                        "engines": {
                            "dots_mocr": {"text": "the text"},
                            "mistral_ocr": {"text": "the text"},
                        },
                    }
                ]
            )
        )

        ensemble.write_rows(self.opinion, document)

        row = OpinionText.objects.get(opinion=self.opinion, page_in_opinion=0)
        self.assertEqual(row.disagreements, [])


# ── the findings ─────────────────────────────────────────────────────
class TestTheFindings(EnsembleTestCase):
    def rebuild(self, **values) -> list[OpinionFinding]:
        ensemble.rebuild_findings(self.opinion, document_of(page_of(**values)))
        return list(
            OpinionFinding.objects.filter(opinion=self.opinion).order_by(
                "check_name"
            )
        )

    def test_a_majority_group_is_an_engines_disagree_card(self):
        cards = self.rebuild(majority=2, differing=2, warning=2)

        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0].check_name, OpinionCheck.ENGINES_DISAGREE)
        self.assertEqual(cards[0].page_in_opinion, 0)
        self.assertEqual(cards[0].severity, Issue.Severity.WARNING)
        self.assertIn("2 place(s)", cards[0].message)

    def test_a_voted_group_is_a_no_majority_card(self):
        """No reading of the block held a majority, so the approval
        waits for a person (#419). With two engines every split is
        voted."""
        cards = self.rebuild(
            voted=2, differing=2, blocking=2, no_majority=2, low_confidence=2
        )

        self.assertEqual(
            [c.check_name for c in cards], [OpinionCheck.NO_MAJORITY]
        )
        self.assertEqual(cards[0].severity, Issue.Severity.ERROR)
        self.assertIn("2 block(s)", cards[0].message)
        self.assertIn("2 word(s) no two engines agree on", cards[0].message)

    def test_a_voted_group_every_word_settled_is_an_engines_disagree_card(
        self,
    ):
        """No full reading held a majority, and the word vote settled
        every word: a majority read each place, so the block is the
        warning of a majority block, and the approval does not wait."""
        cards = self.rebuild(voted=1, differing=1, warning=1)

        self.assertEqual(
            [c.check_name for c in cards], [OpinionCheck.ENGINES_DISAGREE]
        )
        self.assertEqual(cards[0].severity, Issue.Severity.WARNING)

    def test_the_cards_count_what_the_row_calls_a_disagreement(self):
        cards = self.rebuild(
            majority=1,
            voted=1,
            differing=2,
            warning=1,
            blocking=1,
            no_majority=1,
            low_confidence=1,
        )

        by_check = {c.check_name: c for c in cards}
        self.assertIn("1 place(s)", by_check["engines_disagree"].message)
        self.assertIn("1 block(s)", by_check["no_majority"].message)

    def test_a_silent_engine_is_a_place_the_engines_differ(self):
        cards = self.rebuild(differing=1, silent=1, warning=1)

        self.assertEqual(cards[0].check_name, OpinionCheck.ENGINES_DISAGREE)
        self.assertIn("1 place(s)", cards[0].message)

    def test_the_no_majority_card_counts_the_words(self):
        cards = self.rebuild(
            voted=1, differing=1, blocking=1, no_majority=1, low_confidence=3
        )

        self.assertEqual(cards[0].check_name, OpinionCheck.NO_MAJORITY)
        self.assertEqual(cards[0].severity, Issue.Severity.ERROR)
        self.assertIn("3 word(s)", cards[0].message)

    def test_a_block_one_engine_read_is_its_own_card(self):
        """Nothing confirms the words of one engine, so the card is an
        ERROR the approval waits on until a person dismisses it
        (#419)."""
        page = page_of(
            groups=[
                {
                    "id": 0,
                    "agreement": ensemble.SINGLE,
                    "level": ensemble.BLOCKING,
                    "source": "mistral_ocr",
                }
            ],
            single=1,
            differing=1,
            blocking=1,
            single_engine=1,
        )

        ensemble.rebuild_findings(self.opinion, document_of(page))

        card = OpinionFinding.objects.get(opinion=self.opinion)
        self.assertEqual(card.check_name, OpinionCheck.SINGLE_ENGINE)
        self.assertEqual(card.severity, Issue.Severity.ERROR)
        self.assertIn("1 block(s)", card.message)
        self.assertIn("(mistral_ocr)", card.message)

    def test_a_partial_redaction_is_its_own_card(self):
        cards = self.rebuild(partial=1)

        self.assertEqual(cards[0].check_name, OpinionCheck.PARTIAL_REDACTION)
        # A redaction drawn short leaves words on the page: the approval
        # waits on a person.
        self.assertEqual(cards[0].severity, Issue.Severity.ERROR)

    def test_blocks_where_the_detections_drew_nothing_are_a_card(self):
        cards = self.rebuild(undetected=2)

        self.assertEqual(cards[0].check_name, OpinionCheck.UNDETECTED_TEXT)
        self.assertEqual(cards[0].severity, Issue.Severity.ERROR)
        self.assertIn("2 block(s)", cards[0].message)

    def test_an_undetected_block_the_engines_read_alike_says_so(self):
        """A column the detections missed: the card names it."""
        cards = self.rebuild(undetected=2, undetected_agreed=1)

        self.assertEqual(cards[0].check_name, OpinionCheck.UNDETECTED_TEXT)
        self.assertEqual(cards[0].severity, Issue.Severity.ERROR)
        self.assertIn("1 of them alike", cards[0].message)

    def test_a_page_the_engines_agree_on_makes_no_card(self):
        self.assertEqual(self.rebuild(unanimous=4), [])

    def test_the_card_names_the_engine_that_did_not_read(self):
        document = mistral_document()
        document["pages"][2]["blocks"] = []
        document["pages"][2]["error"] = "not read"
        self.objects[self.apply_run.extract_key] = document

        self.run_ensemble()

        card = OpinionFinding.objects.get(
            opinion=self.opinion,
            page_in_opinion=1,
            check_name=OpinionCheck.ENGINES_DISAGREE,
        )
        self.assertIn("mistral_ocr did not read this page", card.message)

    def test_a_page_with_no_text_is_one_card_of_its_own(self):
        page = page_of(text="")
        page["error"] = ensemble.UNMEASURED

        ensemble.rebuild_findings(self.opinion, document_of(page))

        card = OpinionFinding.objects.get(opinion=self.opinion)
        self.assertEqual(card.check_name, OpinionCheck.PAGE_NOT_READ)
        self.assertEqual(card.severity, Issue.Severity.ERROR)
        self.assertIn("No engine measured", card.message)

    def test_a_page_no_engine_read_says_so(self):
        page = page_of(text="")
        page["error"] = "not read"

        ensemble.rebuild_findings(self.opinion, document_of(page))

        card = OpinionFinding.objects.get(opinion=self.opinion)
        self.assertEqual(card.check_name, OpinionCheck.PAGE_NOT_READ)
        self.assertIn("No engine read this page", card.message)

    def test_the_partial_card_names_what_covered_the_block(self):
        """``opinion_ocr`` masks the opinion before this one, and that
        is not a redaction."""
        page = page_of(partial=1)
        page["dropped"] = [
            {
                "engines": {},
                "box_pt": None,
                "reason": "outside",
                "partial": True,
            }
        ]

        ensemble.rebuild_findings(self.opinion, document_of(page))

        card = OpinionFinding.objects.get(
            opinion=self.opinion, check_name=OpinionCheck.PARTIAL_REDACTION
        )
        self.assertIn("The mask of the opinion before", card.message)
        self.assertNotIn("redaction covers", card.message)

    def test_the_partial_card_names_no_reason_of_a_bracket_drop(self):
        """The count leaves the bracket drops out, and so do the
        reasons (#419)."""
        page = page_of(partial=1, partial_bracket=1)
        page["dropped"] = [
            {
                "engines": {},
                "box_pt": None,
                "reason": "redaction",
                "partial": True,
                "bracket": False,
            },
            {
                "engines": {},
                "box_pt": None,
                "reason": opinion_ocr.PAGE_NUMBER,
                "partial": True,
                "bracket": True,
            },
        ]

        ensemble.rebuild_findings(self.opinion, document_of(page))

        card = OpinionFinding.objects.get(
            opinion=self.opinion, check_name=OpinionCheck.PARTIAL_REDACTION
        )
        self.assertIn("A redaction covers part of 1 block(s)", card.message)
        self.assertNotIn("page number", card.message)

    def test_the_partial_card_names_the_page_number(self):
        """One engine glued the head to the first paragraph, and the
        group went whole (#396). The card must not call that a
        redaction."""
        page = page_of(partial=1)
        page["dropped"] = [
            {
                "engines": {},
                "box_pt": None,
                "reason": opinion_ocr.PAGE_NUMBER,
                "partial": True,
            }
        ]

        ensemble.rebuild_findings(self.opinion, document_of(page))

        card = OpinionFinding.objects.get(
            opinion=self.opinion, check_name=OpinionCheck.PARTIAL_REDACTION
        )
        self.assertIn("The page number covers part of", card.message)

    def test_a_standing_dismissal_mutes_the_new_card(self):
        dismissal = OpinionFindingDismissal.objects.create(
            opinion=self.opinion,
            page_in_opinion=0,
            check_name=OpinionCheck.ENGINES_DISAGREE,
        )

        cards = self.rebuild(majority=1, differing=1, warning=1)

        self.assertEqual(cards[0].dismissal_id, dismissal.pk)

    def test_a_withdrawn_dismissal_mutes_nothing(self):
        from django.utils import timezone

        OpinionFindingDismissal.objects.create(
            opinion=self.opinion,
            page_in_opinion=0,
            check_name=OpinionCheck.ENGINES_DISAGREE,
            withdrawn_at=timezone.now(),
        )

        cards = self.rebuild(majority=1, differing=1, warning=1)

        self.assertIsNone(cards[0].dismissal_id)

    def test_the_rebuild_keeps_the_cards_of_the_creation(self):
        """``opinions.create_rows`` owns the two stale checks, and one
        rebuild writes the three of the ensemble."""
        stale = OpinionFinding.objects.create(
            opinion=self.opinion,
            check_name=OpinionCheck.ORPHANED_OPINION,
            message="no boundary",
        )

        self.rebuild(majority=1, differing=1, warning=1)

        self.assertTrue(OpinionFinding.objects.filter(pk=stale.pk).exists())

    def test_a_second_rebuild_writes_one_card(self):
        self.rebuild(majority=1, differing=1, warning=1)
        cards = self.rebuild(majority=1, differing=1, warning=1)

        self.assertEqual(len(cards), 1)

    def test_the_write_leaves_the_cards_of_the_document(self):
        self.redact(2, [36.0, 108.0, 288.0, 200.0])

        self.run_ensemble()

        cards = OpinionFinding.objects.filter(
            opinion=self.opinion, check_name=OpinionCheck.PARTIAL_REDACTION
        )
        self.assertEqual([card.page_in_opinion for card in cards], [1])


# ── the ledger and the pass ──────────────────────────────────────────
class TestTheLedger(EnsembleTestCase):
    def test_the_stamp_says_the_text_is_current(self):
        self.glue()
        self.assertFalse(ensemble.is_written(self.opinion))

        ensemble.rerun(self.opinion)

        self.opinion.refresh_from_db()
        self.assertTrue(ensemble.is_written(self.opinion))
        self.assertEqual(self.opinion.ensemble_revision, 0)
        self.assertEqual(self.opinion.ensemble_attempts, 0)

    def test_a_new_glue_revision_makes_the_text_stale(self):
        self.run_ensemble()
        opinion_ocr.reglue(self.scan)

        self.opinion.refresh_from_db()
        self.assertFalse(ensemble.is_written(self.opinion))

    def test_the_glue_stamps_how_many_engines_it_wrote(self):
        self.glue()

        self.assertEqual(self.opinion.ocr_engine_count, 2)

    @override_settings(OPINION_ENSEMBLE_MIN_ENGINES=3)
    def test_a_two_engine_row_is_not_due(self):
        self.glue()

        self.assertEqual(list(ensemble.due()), [])
        self.assertEqual(ensemble.run_tick(), 0)

    @override_settings(OPINION_ENSEMBLE_MIN_ENGINES=2)
    def test_the_pass_writes_a_row_that_holds_enough_engines(self):
        self.glue()

        self.assertEqual(ensemble.run_tick(), 1)

        self.opinion.refresh_from_db()
        self.assertTrue(ensemble.is_written(self.opinion))
        self.assertTrue(
            OpinionText.objects.filter(opinion=self.opinion).exists()
        )

    @override_settings(OPINION_ENSEMBLE_MIN_ENGINES=2)
    def test_the_pass_writes_nothing_twice(self):
        self.glue()
        ensemble.run_tick()

        self.assertEqual(ensemble.run_tick(), 0)

    @override_settings(OPINION_ENSEMBLE_MIN_ENGINES=2)
    def test_a_scan_that_left_the_done_status_is_not_due(self):
        self.glue()
        Scan_ = type(self.scan)
        Scan_.objects.filter(pk=self.scan.pk).update(
            status=Status.READY_FOR_REDACTION_REVIEW
        )

        self.assertEqual(ensemble.run_tick(), 0)

    @override_settings(OPINION_ENSEMBLE_MIN_ENGINES=2)
    def test_a_row_without_its_ocr_glue_is_not_due(self):
        self.assertEqual(ensemble.run_tick(), 0)

    @override_settings(OPINION_ENSEMBLE_MIN_ENGINES=2)
    def test_a_failing_row_spends_its_attempts_and_ends(self):
        self.glue()
        del self.objects[opinion_ocr.engine_key(self.opinion, "manifest")]

        for _ in range(ensemble.MAX_ATTEMPTS):
            ensemble.run_tick()

        self.opinion.refresh_from_db()
        self.assertEqual(self.opinion.ensemble_attempts, ensemble.MAX_ATTEMPTS)
        self.assertEqual(self.opinion.status, OpinionReviewStatus.ERROR)
        self.assertTrue(
            self.opinion.error_message.startswith(ensemble.MESSAGE_PREFIX)
        )
        self.assertEqual(ensemble.run_tick(), 0)

    @override_settings(OPINION_ENSEMBLE_MIN_ENGINES=2)
    def test_a_bucket_that_is_away_spends_no_attempt(self):
        """The tick runs every fifteen seconds, so a fault that passes
        would otherwise end every due row in a minute."""
        self.glue()
        with patch(
            "scanning.s3_sync.download_json_object",
            side_effect=OSError("connection reset"),
        ):
            self.assertEqual(ensemble.run_tick(), 0)

        self.opinion.refresh_from_db()
        self.assertEqual(self.opinion.ensemble_attempts, 0)
        self.assertEqual(self.opinion.status, OpinionReviewStatus.PROCESSING)

    @override_settings(OPINION_ENSEMBLE_MIN_ENGINES=2)
    def test_an_upload_that_fails_spends_no_attempt(self):
        self.glue()
        with patch("scanning.s3_sync.upload_json_object", return_value=False):
            self.assertEqual(ensemble.run_tick(), 0)

        self.opinion.refresh_from_db()
        self.assertEqual(self.opinion.ensemble_attempts, 0)

    @override_settings(OPINION_ENSEMBLE_MIN_ENGINES=2)
    def test_a_document_that_is_not_json_spends_an_attempt(self):
        """It fails the same way at every retry, so it is a fact about
        the row and not a fault that passes."""
        self.glue()
        with patch(
            "scanning.s3_sync.download_json_object",
            side_effect=ValueError("Expecting value: line 1 column 1"),
        ):
            self.assertEqual(ensemble.run_tick(), 0)

        self.opinion.refresh_from_db()
        self.assertEqual(self.opinion.ensemble_attempts, 1)

    @override_settings(OPINION_ENSEMBLE_MIN_ENGINES=2)
    def test_a_missing_document_spends_an_attempt(self):
        """The row says its OCR documents are written, so an object
        that is not in the bucket is a fact about the row."""
        self.glue()
        del self.objects[opinion_ocr.engine_key(self.opinion, "dots_mocr")]

        self.assertEqual(ensemble.run_tick(), 0)

        self.opinion.refresh_from_db()
        self.assertEqual(self.opinion.ensemble_attempts, 1)

    @override_settings(OPINION_ENSEMBLE_MIN_ENGINES=2)
    def test_a_glue_that_moved_takes_the_rows_back(self):
        """The OCR glue wrote again while the text was written, so the
        rows and the cards describe documents that are gone."""
        opinion = self.glue()
        documents = ensemble.load_documents(opinion)

        def move(*args, **kwargs):
            Opinion.objects.filter(pk=opinion.pk).update(
                ocr_glue_revision=opinion.ocr_glue_revision + 1
            )
            return 0

        with patch("scanning.ensemble.rebuild_findings", side_effect=move):
            with self.assertRaises(ensemble.RevisionMoved):
                ensemble.write(opinion, documents)

        self.assertFalse(OpinionText.objects.filter(opinion=opinion).exists())
        opinion.refresh_from_db()
        self.assertIsNone(opinion.ensemble_revision)
        self.assertEqual(opinion.ensemble_attempts, 0)

    def test_an_approved_row_is_not_due(self):
        """A person read its text and said it is right, the rule
        ``opinion_ocr.reglue`` and ``opinions.create_rows`` follow."""
        self.glue()
        Opinion.objects.filter(pk=self.opinion.pk).update(
            status=OpinionReviewStatus.TEXT_REVIEW_DONE
        )

        self.assertEqual(list(ensemble.due()), [])
        self.assertEqual(ensemble.run_tick(), 0)

    @override_settings(OPINION_ENSEMBLE_MIN_ENGINES=2)
    def test_another_work_s_error_message_survives_a_failure(self):
        """``error_message`` is shared, and a row the PDF pass ended
        must keep the reason it ended."""
        self.glue()
        Opinion.objects.filter(pk=self.opinion.pk).update(
            status=OpinionReviewStatus.ERROR,
            error_message="The PDF source did not pull.",
        )
        self.opinion.refresh_from_db()

        ensemble.record_failure(self.opinion, "the document failed")

        self.opinion.refresh_from_db()
        self.assertEqual(
            self.opinion.error_message, "The PDF source did not pull."
        )
        self.assertEqual(self.opinion.ensemble_attempts, 1)

    def test_a_run_that_works_takes_back_this_module_s_error(self):
        self.glue()
        Opinion.objects.filter(pk=self.opinion.pk).update(
            status=OpinionReviewStatus.ERROR,
            error_message=f"{ensemble.MESSAGE_PREFIX}the document failed",
        )
        self.opinion.refresh_from_db()

        ensemble.rerun(self.opinion)

        self.opinion.refresh_from_db()
        self.assertEqual(self.opinion.status, OpinionReviewStatus.PROCESSING)
        self.assertEqual(self.opinion.error_message, "")

    def test_another_work_s_error_is_left_alone(self):
        self.glue()
        Opinion.objects.filter(pk=self.opinion.pk).update(
            status=OpinionReviewStatus.ERROR,
            error_message="OCR glue: the document did not load",
        )
        self.opinion.refresh_from_db()

        ensemble.rerun(self.opinion)

        self.opinion.refresh_from_db()
        self.assertEqual(self.opinion.status, OpinionReviewStatus.ERROR)
        self.assertEqual(
            self.opinion.error_message,
            "OCR glue: the document did not load",
        )

    def test_the_pass_runs_after_the_glue_and_before_the_promotion(self):
        """The three opinion passes end the tick, in this order.

        The glue writes the documents, the ensemble reads them, and the
        promotion opens the review of a row that now has both of its
        objects (#365).
        """
        calls = []
        with (
            patch(
                "scanning.opinion_ocr.glue_due",
                side_effect=lambda: calls.append("glue") or 0,
            ),
            patch(
                "scanning.ensemble.run_tick",
                side_effect=lambda: calls.append("ensemble") or 0,
            ),
            patch(
                "scanning.opinions.promote_ready_opinions",
                side_effect=lambda: calls.append("promote") or 0,
            ),
            patch("django.db.connections.close_all"),
        ):
            call_command("collect_external_jobs")

        self.assertEqual(calls[-3:], ["glue", "ensemble", "promote"])


# ── the button and the command ───────────────────────────────────────
class TestTheButton(EnsembleTestCase, ScanningTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.make_user())

    def url(self, opinion=None, scan=None) -> str:
        opinion = opinion or self.opinion
        scan = scan or self.scan
        return reverse(
            "rerun_opinion_ensemble",
            kwargs={"pk": scan.pk, "opinion_pk": opinion.pk},
        )

    @override_settings(OPINION_ENSEMBLE_MIN_ENGINES=3)
    def test_the_button_waives_the_engine_gate(self):
        self.glue()

        response = self.client.post(self.url())

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["status"], "ok")
        self.assertIn("dots_mocr, mistral_ocr", body["message"])
        self.assertIn("6 block(s)", body["message"])
        self.opinion.refresh_from_db()
        self.assertTrue(ensemble.is_written(self.opinion))

    def test_409_before_the_ocr_documents_exist(self):
        response = self.client.post(self.url())

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["status"], "error")
        self.assertIn("not written", response.json()["message"])

    def test_409_when_a_document_does_not_load(self):
        self.glue()
        del self.objects[opinion_ocr.engine_key(self.opinion, "dots_mocr")]

        response = self.client.post(self.url())

        self.assertEqual(response.status_code, 409)
        message = response.json()["message"]
        self.assertIn("must be written again", message)
        self.assertNotIn("jobs/opinions", message)

    def test_409_for_an_approved_opinion(self):
        self.glue()
        Opinion.objects.filter(pk=self.opinion.pk).update(
            status=OpinionReviewStatus.TEXT_REVIEW_DONE
        )

        response = self.client.post(self.url())

        self.assertEqual(response.status_code, 409)
        self.assertIn("Reopen it first", response.json()["message"])
        self.assertFalse(
            OpinionText.objects.filter(opinion=self.opinion).exists()
        )

    def test_a_bucket_fault_answers_our_own_line(self):
        """The words of a library never reach the answer."""
        self.glue()

        with patch(
            "scanning.s3_sync.download_json_object",
            side_effect=OSError("connection reset by 10.0.0.1"),
        ):
            response = self.client.post(self.url())

        self.assertEqual(response.status_code, 409)
        self.assertNotIn("10.0.0.1", response.json()["message"])
        self.assertIn("Press the button again", response.json()["message"])

    def test_409_when_the_glue_moved_under_the_write(self):
        """Nothing was kept, so the answer must not say it was."""
        self.glue()

        def move(*args, **kwargs):
            Opinion.objects.filter(pk=self.opinion.pk).update(
                ocr_glue_revision=self.opinion.ocr_glue_revision + 1
            )
            return 0

        with patch("scanning.ensemble.rebuild_findings", side_effect=move):
            response = self.client.post(self.url())

        self.assertEqual(response.status_code, 409)
        self.assertIn("nothing was kept", response.json()["message"])
        self.assertFalse(
            OpinionText.objects.filter(opinion=self.opinion).exists()
        )

    def test_404_across_scans(self):
        other = ScanFactory()

        response = self.client.post(self.url(scan=other))

        self.assertEqual(response.status_code, 404)

    def test_the_button_refuses_a_get(self):
        self.assertEqual(self.client.get(self.url()).status_code, 405)


class TestTheReaderRoutes(EnsembleTestCase, ScanningTestCase):
    """The two routes the review page reads, and the staff redirect.

    The answer is JSON that holds a presigned GET, not a 302: pdf.js
    and ``fetch`` read a direct URL, and a browser judges the CORS
    rules of a redirected request differently (#365).
    """

    def setUp(self):
        super().setUp()
        self.client.force_login(self.make_user())

    def url(self, name, opinion=None, scan=None, **extra) -> str:
        opinion = opinion or self.opinion
        scan = scan or self.scan
        return reverse(
            name,
            kwargs={"pk": scan.pk, "opinion_pk": opinion.pk, **extra},
        )

    def write_the_pdf(self):
        """Stamp the PDF ledger and put the object in the bucket."""
        Opinion.objects.filter(pk=self.opinion.pk).update(
            redacted_pdf_revision=self.opinion.glue_revision
        )
        self.objects[opinion_pdf.key(self.opinion)] = b"%PDF-1.7"
        self.opinion.refresh_from_db()

    # -- the PDF ----------------------------------------------------------

    def test_the_pdf_route_answers_a_presigned_get(self):
        self.write_the_pdf()

        with patch(
            "scanning.s3_sync.presign_get", return_value="https://s3/pdf"
        ) as presign:
            response = self.client.get(self.url("opinion_pdf_url"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["url"], "https://s3/pdf")
        self.assertEqual(response.json()["revision"], 0)
        key, _ttl = presign.call_args.args
        self.assertEqual(key, opinion_pdf.key(self.opinion))

    def test_the_pdf_signature_outlives_the_reading(self):
        """pdf.js asks for another range whenever the reviewer scrolls.

        Ten minutes is the size of one download (#243). A range after
        the signature dies is a 403 on a page that shows no reason, so
        the PDF takes the lifetime of the original's own URL.
        """
        self.write_the_pdf()

        with patch(
            "scanning.s3_sync.presign_get", return_value="https://s3/pdf"
        ) as presign:
            self.client.get(self.url("opinion_pdf_url"))

        _key, ttl = presign.call_args.args
        self.assertEqual(ttl, settings.ORIGINAL_VIEW_PRESIGN_TTL)
        self.assertGreater(ttl, views_process.GLUED_OUTPUT_PRESIGN_TTL)

    def test_the_document_signature_is_one_read_long(self):
        """One ``fetch`` at load, so the short lifetime is the right one."""
        self.run_ensemble()

        with patch(
            "scanning.s3_sync.presign_get", return_value="https://s3/e"
        ) as presign:
            self.client.get(self.url("opinion_ensemble_url"))

        _key, ttl = presign.call_args.args
        self.assertEqual(ttl, views_process.GLUED_OUTPUT_PRESIGN_TTL)

    def test_the_pdf_route_names_no_download(self):
        """A ``Content-Disposition`` makes a browser save the file.

        That header belongs to the routes of #243, and it is the
        opposite of what a reader wants.
        """
        self.write_the_pdf()

        with patch(
            "scanning.s3_sync.presign_get", return_value="https://s3/pdf"
        ) as presign:
            self.client.get(self.url("opinion_pdf_url"))

        self.assertEqual(presign.call_args.kwargs, {})

    def test_404_before_the_pdf_is_written(self):
        response = self.client.get(self.url("opinion_pdf_url"))

        self.assertEqual(response.status_code, 404)
        self.assertIn("not written yet", response.json()["error"])

    def test_404_when_the_pdf_is_stamped_and_gone(self):
        Opinion.objects.filter(pk=self.opinion.pk).update(
            redacted_pdf_revision=self.opinion.glue_revision
        )

        response = self.client.get(self.url("opinion_pdf_url"))

        self.assertEqual(response.status_code, 404)
        self.assertIn("not in the", response.json()["error"])

    # -- the ensemble document --------------------------------------------

    def test_the_ensemble_route_answers_a_presigned_get(self):
        self.run_ensemble()

        with patch(
            "scanning.s3_sync.presign_get", return_value="https://s3/e"
        ) as presign:
            response = self.client.get(self.url("opinion_ensemble_url"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["url"], "https://s3/e")
        key, _ttl = presign.call_args.args
        self.assertEqual(key, ensemble.document_key(self.opinion))

    def test_404_before_the_ensemble_is_written(self):
        self.glue()

        response = self.client.get(self.url("opinion_ensemble_url"))

        self.assertEqual(response.status_code, 404)
        self.assertIn("not written yet", response.json()["error"])

    def test_404_when_the_ocr_glue_moved_on(self):
        """The stamp must name the live revision, the one rule."""
        self.run_ensemble()
        Opinion.objects.filter(pk=self.opinion.pk).update(glue_revision=1)

        response = self.client.get(self.url("opinion_ensemble_url"))

        self.assertEqual(response.status_code, 404)

    def test_404_for_an_opinion_of_another_scan(self):
        other = ScanFactory()

        response = self.client.get(
            self.url("opinion_ensemble_url", scan=other)
        )

        self.assertEqual(response.status_code, 404)

    def test_the_login_is_required(self):
        self.client.logout()

        for name in ("opinion_pdf_url", "opinion_ensemble_url"):
            response = self.client.get(self.url(name))

            self.assertEqual(response.status_code, 302)
            self.assertIn("login", response["Location"])

    # -- the staff redirect ------------------------------------------------

    def test_the_staff_route_serves_the_ensemble(self):
        self.run_ensemble()

        with patch(
            "scanning.s3_sync.presign_get", return_value="https://s3/e"
        ):
            response = self.client.get(
                self.url("serve_opinion_ocr", engine="ensemble")
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "https://s3/e")

    def test_the_staff_route_404s_before_the_ensemble_is_written(self):
        self.glue()

        response = self.client.get(
            self.url("serve_opinion_ocr", engine="ensemble")
        )

        self.assertEqual(response.status_code, 404)
        self.assertIn("not written yet", response.json()["error"])

    def test_the_file_index_lists_the_ensemble(self):
        self.run_ensemble()

        response = self.client.get(self.url("opinion_file_index"))

        files = {entry["name"]: entry for entry in response.json()["files"]}
        self.assertTrue(files["ensemble.json"]["written"])
        self.assertEqual(
            files["ensemble.json"]["url"],
            self.url("serve_opinion_ocr", engine="ensemble"),
        )

    def test_the_file_index_leaves_an_unwritten_ensemble_without_a_url(self):
        self.glue()

        response = self.client.get(self.url("opinion_file_index"))

        files = {entry["name"]: entry for entry in response.json()["files"]}
        self.assertFalse(files["ensemble.json"]["written"])
        self.assertNotIn("url", files["ensemble.json"])


class TestTheCommand(EnsembleTestCase):
    def run_command(self, *args, **options) -> str:
        out = StringIO()
        call_command(
            "rerun_opinion_ensemble", *args, stdout=out, stderr=out, **options
        )
        return out.getvalue()

    def test_the_dry_run_changes_nothing(self):
        self.glue()

        output = self.run_command(self.scan.pk, "--dry-run")

        self.assertIn("would read 1 opinion(s)", output)
        self.assertFalse(
            OpinionText.objects.filter(opinion=self.opinion).exists()
        )

    def test_the_command_writes_the_text(self):
        self.glue()

        output = self.run_command(self.scan.pk)

        self.assertIn("Wrote 1 opinion(s)", output)
        self.assertEqual(
            OpinionText.objects.filter(opinion=self.opinion).count(), 3
        )

    def test_an_opinion_without_its_ocr_documents_is_passed_over(self):
        output = self.run_command(self.scan.pk)

        self.assertIn("Wrote 0 opinion(s)", output)

    def test_an_approved_opinion_is_left_alone(self):
        self.glue()
        Opinion.objects.filter(pk=self.opinion.pk).update(
            status=OpinionReviewStatus.TEXT_REVIEW_DONE
        )

        self.run_command(self.scan.pk)

        self.assertFalse(
            OpinionText.objects.filter(opinion=self.opinion).exists()
        )

    def test_an_unknown_scan_is_an_error(self):
        with self.assertRaises(CommandError):
            self.run_command(99999)

    def test_all_reads_every_volume_with_an_opinion(self):
        """The deploy of a new document schema (#419) reads every
        volume again."""
        self.glue()

        output = self.run_command("--all")

        self.assertIn("Wrote 1 opinion(s)", output)
        self.assertEqual(
            OpinionText.objects.filter(opinion=self.opinion).count(), 3
        )

    def test_all_leaves_out_an_opinion_one_engine_read(self):
        """Every group of a one-engine document holds every engine of
        it, so it would get no level and no card (#419)."""
        self.glue()
        Opinion.objects.filter(pk=self.opinion.pk).update(ocr_engine_count=1)

        output = self.run_command("--all")

        self.assertIn("Wrote 0 opinion(s)", output)
        self.assertFalse(
            OpinionText.objects.filter(opinion=self.opinion).exists()
        )

    def test_a_named_scan_keeps_the_waiver_of_every_count(self):
        self.glue()
        Opinion.objects.filter(pk=self.opinion.pk).update(ocr_engine_count=1)

        output = self.run_command(self.scan.pk)

        self.assertIn("Wrote 1 opinion(s)", output)

    def test_the_dry_run_names_the_engine_counts(self):
        self.glue()

        output = self.run_command("--all", "--dry-run")

        self.assertIn("would read 1 opinion(s), engines 2", output)

    def test_all_and_a_scan_together_is_an_error(self):
        with self.assertRaises(CommandError):
            self.run_command(self.scan.pk, "--all")

    def test_no_scan_and_no_all_is_an_error(self):
        with self.assertRaises(CommandError):
            self.run_command()


class TestTheCommandByOpinion(EnsembleTestCase):
    """``rerun_opinion_ensemble --opinion``: the rows a person names (#465)."""

    def setUp(self):
        super().setUp()
        self.sibling = self.make_opinion(
            self.scan,
            self.apply_run,
            self.make_boundary(self.scan, self.apply_run, 4, 5),
            505,
        )
        self.glue()
        self.glue(self.sibling)

    def run_command(self, *args) -> str:
        out = StringIO()
        call_command("rerun_opinion_ensemble", *args, stdout=out, stderr=out)
        return out.getvalue()

    def written(self) -> list[bool]:
        """Whether each of the two opinions has its text written."""
        return [
            ensemble.is_written(Opinion.objects.get(pk=row.pk))
            for row in (self.opinion, self.sibling)
        ]

    def test_the_rows_read_leave_the_caches_of_the_scan_and_the_run(self):
        """Both selectors read the tick's query (#582, #602)."""
        read = []

        def capture(opinion):
            read.append(opinion)
            return rerun(opinion)

        rerun = ensemble.rerun
        for args in (
            ("--opinion", str(self.opinion.pk)),
            (str(self.scan.pk),),
        ):
            read.clear()
            with (
                self.subTest(args=args),
                patch.object(ensemble, "rerun", side_effect=capture),
            ):
                self.run_command(*args)

                self.assertTrue(read)
                for row in read:
                    self.assertLessEqual(
                        set(Scan.LARGE_FIELDS), row.scan.get_deferred_fields()
                    )
                    self.assertLessEqual(
                        set(ApplyRun.LARGE_FIELDS),
                        row.apply_run.get_deferred_fields(),
                    )

    def test_the_named_opinion_is_read_alone(self):
        output = self.run_command("--opinion", str(self.opinion.pk))

        self.assertEqual(self.written(), [True, False])
        self.assertIn(
            f"opinion {self.opinion.pk} ({self.opinion}) of scan", output
        )
        self.assertIn("Wrote 1 opinion(s), 0 failed", output)

    def test_the_two_spellings_read_the_same_rows_once(self):
        output = self.run_command(
            "--opinion", str(self.opinion.pk), str(self.sibling.pk)
        )
        self.assertIn("Wrote 2 opinion(s)", output)

        output = self.run_command(
            "--opinion",
            str(self.opinion.pk),
            "--opinion",
            str(self.sibling.pk),
            "--opinion",
            str(self.opinion.pk),
        )
        self.assertIn("Wrote 2 opinion(s)", output)
        self.assertEqual(self.written(), [True, True])

    def test_a_dry_run_names_the_opinion_and_reads_nothing(self):
        output = self.run_command(
            "--opinion", str(self.opinion.pk), "--dry-run"
        )

        self.assertIn(
            f"opinion {self.opinion.pk} ({self.opinion}) of scan "
            f"{self.scan.pk}: would read, 2 engine(s)",
            output,
        )
        self.assertIn("Would read 1 opinion(s)", output)
        self.assertEqual(self.written(), [False, False])

    def test_a_refused_opinion_stops_the_call_and_nothing_is_read(self):
        Opinion.objects.filter(pk=self.sibling.pk).update(
            status=OpinionReviewStatus.TEXT_REVIEW_DONE
        )
        unglued = self.make_opinion(
            self.scan,
            self.apply_run,
            self.make_boundary(self.scan, self.apply_run, 0, 0),
            501,
        )
        for named, said in (
            (self.sibling.pk, "approved"),
            (99999, "do not exist"),
            (unglued.pk, "no OCR documents"),
        ):
            with self.assertRaisesMessage(CommandError, said) as refused:
                self.run_command("--opinion", str(self.opinion.pk), str(named))
            self.assertIn(str(named), str(refused.exception))

        self.assertEqual(self.written(), [False, False])

    def test_a_named_opinion_keeps_the_waiver_of_every_count(self):
        Opinion.objects.filter(pk=self.opinion.pk).update(ocr_engine_count=1)

        output = self.run_command("--opinion", str(self.opinion.pk))

        self.assertIn("Wrote 1 opinion(s)", output)

    def test_an_error_opinion_is_read_and_comes_back(self):
        Opinion.objects.filter(pk=self.opinion.pk).update(
            status=OpinionReviewStatus.ERROR,
            error_message=f"{ensemble.MESSAGE_PREFIX}the bucket was gone",
        )

        self.run_command("--opinion", str(self.opinion.pk))

        self.opinion.refresh_from_db()
        self.assertNotEqual(self.opinion.status, OpinionReviewStatus.ERROR)
        self.assertTrue(ensemble.is_written(self.opinion))

    def test_a_glue_that_moved_is_reported_and_not_a_failure(self):
        with patch(
            "scanning.ensemble.rerun",
            side_effect=ensemble.RevisionMoved("the glue wrote again"),
        ):
            output = self.run_command("--opinion", str(self.opinion.pk))

        self.assertIn("the opinion moved during the read", output)
        self.assertIn(
            "Wrote 0 opinion(s), 0 failed, 1 moved during the read", output
        )

    def test_a_scan_read_reports_a_moved_glue_too(self):
        with patch(
            "scanning.ensemble.rerun",
            side_effect=ensemble.RevisionMoved("the glue wrote again"),
        ):
            output = self.run_command(str(self.scan.pk))

        self.assertIn("0 failed, 2 moved during the read", output)

    def test_the_opinions_are_read_in_the_order_of_the_call(self):
        output = self.run_command(
            "--opinion",
            str(self.sibling.pk),
            str(self.opinion.pk),
            str(self.sibling.pk),
        )

        first = output.index(f"opinion {self.sibling.pk} (")
        second = output.index(f"opinion {self.opinion.pk} (")
        self.assertLess(first, second)
        self.assertEqual(output.count(f"opinion {self.sibling.pk} ("), 1)

    def test_a_scan_number_after_opinion_is_read_as_an_opinion(self):
        """``--opinion`` takes every number after it, so a scan written
        after it names an opinion, and a pk that is no opinion stops the
        call before anything is read. The help says so."""
        with self.assertRaisesMessage(CommandError, "do not exist"):
            self.run_command("--opinion", str(self.opinion.pk), "99999")

        self.assertEqual(self.written(), [False, False])

    def test_a_call_with_no_file_store_is_refused_once(self):
        with (
            patch("scanning.s3_sync.s3_active", return_value=False),
            self.assertRaisesMessage(CommandError, "the file store is off"),
        ):
            self.run_command("--opinion", str(self.opinion.pk))

        self.assertEqual(self.written(), [False, False])
        # A dry run reads nothing from the bucket.
        with patch("scanning.s3_sync.s3_active", return_value=False):
            output = self.run_command(
                "--opinion", str(self.opinion.pk), "--dry-run"
            )
        self.assertIn("Would read 1 opinion(s)", output)

    def test_opinion_with_another_selector_is_refused(self):
        for args in (
            (str(self.scan.pk), "--opinion", str(self.opinion.pk)),
            ("--all", "--opinion", str(self.opinion.pk)),
        ):
            with self.assertRaisesMessage(
                CommandError, "pass --opinion alone"
            ):
                self.run_command(*args)
        self.assertEqual(self.written(), [False, False])


# ── the section (#399) ───────────────────────────────────────────────
#: The left and the right column of a test page, and a footnote band
#: across both, in points.
LEFT_X = (50, 300)
RIGHT_X = (350, 580)
FOOT_ZONE = [40.0, 590.0, 580.0, 710.0]


def read_units(*specs) -> list[dict]:
    """Units of two engines that read the same boxes alike.

    Each spec is ``(box, text)`` or ``(box, text, kinds)``, with
    ``kinds`` the ``(dots category, mistral type)`` pair.
    """
    units = []
    for index, spec in enumerate(specs):
        box, text = spec[0], spec[1]
        kinds = spec[2] if len(spec) > 2 else ("Text", "text")
        units.append(unit("dots_mocr", index, box, text, label=kinds[0]))
        units.append(unit("mistral_ocr", index, box, text, label=kinds[1]))
    return units


def engine_page(
    units_of_engine: list[dict], zones=(), quotes=(), starts=()
) -> dict:
    """One engine's page of an opinion document, for ``build_page``.

    ``zones`` are the footnote zones, ``quotes`` the blockquote zones
    and ``starts`` the syllabus zones, in points.
    """
    return {
        "page_in_opinion": 0,
        "page_index": 1,
        "pdf_page": 2,
        "source": {"kind": "original", "pdf_page": 2},
        "frame": {"width_pt": WIDTH, "height_pt": HEIGHT},
        "zones": {
            "footnotes": list(zones),
            "blockquotes": list(quotes),
            "syllabus": list(starts),
        },
        "units": [
            {
                "id": u["id"],
                "type": u["type"],
                "text": u["text"],
                "box_pt": u["box_pt"],
                "exclusion": u["exclusion"],
                "share": u["share"],
                "marks": list(u.get("marks") or []),
                "kind": u.get("kind") or "paragraph",
                "table": u.get("table"),
            }
            for u in units_of_engine
        ],
    }


def build(units, zones=(), quotes=(), starts=()) -> dict:
    """The ensemble of one page read by the two engines of ``units``."""
    pages = {
        engine: engine_page(
            [u for u in units if u["engine"] == engine], zones, quotes, starts
        )
        for engine in ("dots_mocr", "mistral_ocr")
    }
    return ensemble.build_page(pages, 0)


class TestTheSection(TestCase):
    """``ensemble.section``: the zone decides, the labels doubt."""

    def group(self, *units) -> dict:
        groups = ensemble.align_page(list(units), WIDTH, HEIGHT)
        self.assertEqual(len(groups), 1)
        return groups[0]

    def test_a_group_under_the_zone_is_a_footnote(self):
        group = self.group(*read_units(((50, 600, 300, 700), "1. note")))

        self.assertEqual(
            ensemble.section(group, [FOOT_ZONE]), (ensemble.FOOTNOTES, False)
        )

    def test_a_group_outside_the_zone_is_body_text(self):
        group = self.group(*read_units(((50, 100, 300, 200), "the body")))

        self.assertEqual(
            ensemble.section(group, [FOOT_ZONE]), (ensemble.BODY, False)
        )

    def test_a_group_half_under_the_zone_is_judged_by_its_share(self):
        group = self.group(*read_units(((50, 500, 300, 700), "astride")))

        half = [40.0, 600.0, 580.0, 710.0]
        less = [40.0, 620.0, 580.0, 710.0]
        self.assertEqual(
            ensemble.section(group, [half])[0], ensemble.FOOTNOTES
        )
        self.assertEqual(ensemble.section(group, [less])[0], ensemble.BODY)

    def test_a_page_scale_group_over_a_small_zone_stays_body_text(self):
        """The share is of the group's own box, never of the zone."""
        group = self.group(
            *read_units(((20, 20, WIDTH - 20, HEIGHT - 20), "the whole page"))
        )

        self.assertEqual(
            ensemble.section(group, [FOOT_ZONE]), (ensemble.BODY, False)
        )

    def test_the_share_is_the_maximum_over_the_zones(self):
        group = self.group(*read_units(((50, 500, 300, 700), "astride")))
        strips = [[40.0, 600.0, 580.0, 650.0], [40.0, 650.0, 580.0, 710.0]]

        self.assertEqual(ensemble.section(group, strips)[0], ensemble.BODY)

    def test_a_footnote_label_never_moves_a_group(self):
        """Exact and rare (#399): a label outside every zone is a doubt
        and no footnote, whatever every engine says."""
        group = self.group(
            *read_units(
                ((50, 600, 300, 700), "1. note", ("Footnote", "references"))
            )
        )

        self.assertEqual(ensemble.section(group, []), (ensemble.BODY, True))
        self.assertEqual(
            ensemble.section(group, [[40.0, 20.0, 580.0, 60.0]]),
            (ensemble.BODY, True),
        )

    def test_a_body_label_under_the_zone_raises_no_doubt(self):
        """Three zone pages in four carry no footnote label at all."""
        group = self.group(*read_units(((50, 600, 300, 700), "1. note")))

        self.assertEqual(
            ensemble.section(group, [FOOT_ZONE]), (ensemble.FOOTNOTES, False)
        )

    def test_a_footnote_label_under_the_zone_raises_no_doubt(self):
        group = self.group(
            *read_units(
                ((50, 600, 300, 700), "1. note", ("Footnote", "references"))
            )
        )

        self.assertEqual(
            ensemble.section(group, [FOOT_ZONE]), (ensemble.FOOTNOTES, False)
        )

    def test_one_engine_s_label_is_a_doubt(self):
        group = self.group(
            *read_units(((50, 600, 300, 700), "1. note", ("Footnote", "text")))
        )

        self.assertEqual(ensemble.section(group, []), (ensemble.BODY, True))
        self.assertEqual(ensemble._footnote_labellers(group), ["dots_mocr"])

    def test_a_silent_engine_s_label_counts_for_nothing(self):
        group = self.group(
            unit("dots_mocr", 0, (50, 600, 300, 700), "1. note"),
            unit(
                "mistral_ocr", 0, (50, 600, 300, 700), "", label="references"
            ),
        )

        self.assertEqual(ensemble.section(group, []), (ensemble.BODY, False))

    def test_a_merged_unit_of_mixed_labels_is_not_labelled(self):
        """A footnote cell glued to a body cell says nothing."""
        group = self.group(
            unit(
                "dots_mocr",
                0,
                (50, 600, 300, 650),
                "1. note",
                label="Footnote",
            ),
            unit("dots_mocr", 1, (50, 650, 300, 700), "more", label="Text"),
            unit("mistral_ocr", 0, (50, 600, 300, 700), "1. note more"),
        )

        self.assertEqual(ensemble.section(group, []), (ensemble.BODY, False))

    def test_every_engine_s_spelling_is_read(self):
        for engine, spec in opinion_ocr.ENGINES.items():
            for kind in spec.footnote_types:
                group = self.group(
                    unit(engine, 0, (50, 600, 300, 700), "1. note", label=kind)
                )
                self.assertEqual(
                    ensemble.section(group, []),
                    (ensemble.BODY, True),
                    (engine, kind),
                )

    def test_an_unknown_engine_is_not_labelled(self):
        group = self.group(
            unit("other", 0, (50, 600, 300, 700), "1. note", label="Footnote")
        )

        self.assertEqual(ensemble.section(group, []), (ensemble.BODY, False))


class TestTheTwoTexts(TestCase):
    """``build_page`` over a hand-built page: the order and the offsets."""

    #: Two columns of two paragraphs, and one footnote at the foot of
    #: the left column, under the band.
    TWO_COLUMNS = (
        ((LEFT_X[0], 100, LEFT_X[1], 200), "left one"),
        ((LEFT_X[0], 300, LEFT_X[1], 400), "left two"),
        ((RIGHT_X[0], 100, RIGHT_X[1], 200), "right one"),
        ((RIGHT_X[0], 300, RIGHT_X[1], 400), "right two"),
    )
    LEFT_NOTE = ((LEFT_X[0], 600, LEFT_X[1], 700), "1. left note")
    RIGHT_NOTE = ((RIGHT_X[0], 600, RIGHT_X[1], 700), "2. right note")

    def test_the_body_joins_across_a_footnote(self):
        """The order of the whole page put the footnote between the
        two columns (#317). The body is ordered without it."""
        page = build(
            read_units(*self.TWO_COLUMNS, self.LEFT_NOTE), zones=[FOOT_ZONE]
        )

        self.assertEqual(
            page["text"], "left one\n\nleft two\n\nright one\n\nright two"
        )
        self.assertEqual(page["footnotes"], "1. left note")
        self.assertEqual(
            page["zones"],
            {"footnotes": [FOOT_ZONE], "blockquotes": [], "syllabus": []},
        )

    def test_without_a_zone_the_footnote_stays_in_the_body(self):
        page = build(read_units(*self.TWO_COLUMNS, self.LEFT_NOTE))

        self.assertEqual(
            page["text"],
            "left one\n\nleft two\n\n1. left note\n\nright one\n\nright two",
        )
        self.assertEqual(page["footnotes"], "")

    def test_two_footnotes_read_left_then_right(self):
        """The footnotes take the boundary of the whole page: two boxes
        of their own could not find a gutter."""
        page = build(
            read_units(*self.TWO_COLUMNS, self.RIGHT_NOTE, self.LEFT_NOTE),
            zones=[FOOT_ZONE],
        )

        self.assertEqual(page["footnotes"], "1. left note\n\n2. right note")
        notes = [
            g for g in page["groups"] if g["section"] == ensemble.FOOTNOTES
        ]
        self.assertEqual([g["column"] for g in notes], ["L", "R"])

    def test_a_footnote_in_the_foot_band_keeps_its_column(self):
        """A short last footnote sits in the foot band of ``place``,
        which reads with no column (review of #401). The footnotes
        split no band."""
        low_zone = [40.0, 690.0, 580.0, 785.0]
        right = ((RIGHT_X[0], 700, RIGHT_X[1], 780), "2. right note")
        left = ((LEFT_X[0], 760, LEFT_X[1], 780), "1. left note")
        page = build(
            read_units(*self.TWO_COLUMNS, right, left), zones=[low_zone]
        )

        self.assertEqual(page["footnotes"], "1. left note\n\n2. right note")
        notes = [
            g for g in page["groups"] if g["section"] == ensemble.FOOTNOTES
        ]
        self.assertEqual([g["column"] for g in notes], ["L", "R"])
        self.assertEqual({g["band"] for g in notes}, {ensemble.FOOTNOTES})

    def test_every_group_names_its_section_and_its_own_offsets(self):
        page = build(
            read_units(*self.TWO_COLUMNS, self.RIGHT_NOTE, self.LEFT_NOTE),
            zones=[FOOT_ZONE],
        )

        for group in page["groups"]:
            text = page[group["section"]]
            self.assertEqual(
                text[group["start"] : group["end"]], group["text"]
            )
        notes = [
            g for g in page["groups"] if g["section"] == ensemble.FOOTNOTES
        ]
        self.assertEqual(notes[0]["start"], 0)
        self.assertEqual(page["counts"]["footnote_groups"], 2)
        self.assertEqual(page["counts"]["footnote_doubt"], 0)

    def test_a_labelled_footnote_outside_the_zone_is_counted(self):
        note = (self.LEFT_NOTE[0], self.LEFT_NOTE[1], ("Footnote", "text"))
        page = build(read_units(*self.TWO_COLUMNS, note))

        group = next(g for g in page["groups"] if g["footnote_doubt"])
        self.assertEqual(group["section"], ensemble.BODY)
        self.assertEqual(group["footnote_by"], ["dots_mocr"])
        self.assertEqual(page["counts"]["footnote_doubt"], 1)

    def test_a_dropped_group_counts_no_doubt(self):
        units = read_units(*self.TWO_COLUMNS)
        excluded = {"reason": "redaction", "rect_type": "", "fill": ""}
        for engine in ("dots_mocr", "mistral_ocr"):
            units.append(
                unit(
                    engine,
                    9,
                    self.LEFT_NOTE[0],
                    "1. note",
                    exclusion=excluded,
                    share=1.0,
                    label="Footnote" if engine == "dots_mocr" else "footer",
                )
            )
        page = build(units)

        self.assertEqual(page["counts"]["footnote_doubt"], 0)
        self.assertEqual(len(page["dropped"]), 1)

    def test_the_zones_come_off_the_first_engine_page_that_has_them(self):
        units = read_units(*self.TWO_COLUMNS, self.LEFT_NOTE)
        pages = {
            "dots_mocr": engine_page(
                [u for u in units if u["engine"] == "dots_mocr"]
            ),
            "mistral_ocr": engine_page(
                [u for u in units if u["engine"] == "mistral_ocr"], [FOOT_ZONE]
            ),
        }

        page = ensemble.build_page(pages, 0)

        self.assertEqual(page["footnotes"], "1. left note")


class TestTheFootnotesOfAnOpinion(EnsembleTestCase):
    """The fixture of the glue with a footnote band over body B."""

    #: The band over the second body cell of every page, so body A
    #: stays in the text and body B goes to the footnotes.
    BAND_B = (BODY_B[0], BODY_B[1] - 20, BODY_B[2] + 800, BODY_B[3] + 20)

    def band(self, page_index):
        footnote_band(self.scan, self.apply_run, page_index, self.BAND_B)

    def test_the_footnotes_of_a_page_are_their_own_text(self):
        self.band(2)

        document = self.run_ensemble()

        page = document["pages"][1]
        # The header is the printed page number, excluded since #396.
        self.assertEqual(page["text"], "body A 2")
        self.assertEqual(page["footnotes"], "body B 2")
        self.assertEqual(
            page["zones"],
            {
                "footnotes": [to_pt(self.BAND_B)],
                "blockquotes": [],
                "syllabus": [],
            },
        )
        # The first page masks its header, above the caption.
        self.assertEqual(document["pages"][0]["text"], "body A 1\n\nbody B 1")
        self.assertEqual(document["pages"][0]["footnotes"], "")
        self.assertEqual(document["counts"]["footnote_groups"], 1)

    def test_the_row_carries_the_footnotes_apart(self):
        self.band(2)
        self.run_ensemble()

        row = OpinionText.objects.get(opinion=self.opinion, page_in_opinion=1)
        self.assertEqual(row.text, "body A 2")
        self.assertEqual(row.footnotes, "body B 2")
        other = OpinionText.objects.get(
            opinion=self.opinion, page_in_opinion=0
        )
        self.assertEqual(other.footnotes, "")

    def test_a_disagreement_in_the_footnotes_names_its_section(self):
        self.band(2)
        document = mistral_document()
        for entry in document["pages"][2]["blocks"]:
            if entry["content"] == "body B 2":
                entry["content"] = "body B two"
        self.objects[self.apply_run.extract_key] = document

        self.run_ensemble()

        row = OpinionText.objects.get(opinion=self.opinion, page_in_opinion=1)
        self.assertEqual(len(row.disagreements), 1)
        entry = row.disagreements[0]
        self.assertEqual(entry["section"], ensemble.FOOTNOTES)
        self.assertEqual(
            row.footnotes[entry["start"] : entry["end"]], "body B 2"
        )

    def test_a_second_run_leaves_the_curator_s_text_alone(self):
        self.band(2)
        self.run_ensemble()
        row = OpinionText.objects.get(opinion=self.opinion, page_in_opinion=1)
        row.human_text = "typed"
        row.save(update_fields=["human_text"])

        self.run_ensemble()

        row.refresh_from_db()
        self.assertEqual(row.human_text, "typed")
        self.assertEqual(row.footnotes, "body B 2")

    def test_a_footnote_label_outside_the_zone_is_a_card(self):
        document = mistral_document()
        for entry in document["pages"][2]["blocks"]:
            if entry["content"] == "body B 2":
                entry["type"] = "references"
        self.objects[self.apply_run.extract_key] = document

        self.run_ensemble()

        card = OpinionFinding.objects.get(
            opinion=self.opinion, check_name=OpinionCheck.FOOTNOTE_UNSURE
        )
        self.assertEqual(card.page_in_opinion, 1)
        self.assertEqual(card.severity, Issue.Severity.WARNING)
        self.assertIn("mistral_ocr read 1 block(s)", card.message)
        row = OpinionText.objects.get(opinion=self.opinion, page_in_opinion=1)
        self.assertIn("body B 2", row.text)

    def test_a_body_label_under_the_zone_is_no_card(self):
        self.band(2)

        self.run_ensemble()

        self.assertFalse(
            OpinionFinding.objects.filter(
                opinion=self.opinion, check_name=OpinionCheck.FOOTNOTE_UNSURE
            ).exists()
        )


class TestTheForeignFootnotesCard(TestTheFindings):
    """The ``FOREIGN_FOOTNOTES`` card (#457): the page shows the notes
    of the opinion before, and the approved text leaves them out."""

    @staticmethod
    def block(gid, text, section="footnotes", marks=()):
        return {
            "id": gid,
            "text": text,
            "column": "L",
            "band": "body" if section == "text" else "footnotes",
            "section": section,
            "kind": "paragraph",
            "marks": list(marks),
        }

    def shared_page(self, *notes, cited="1"):
        body = self.block(
            0,
            f"We affirm.{cited}",
            section="text",
            marks=[{"start": 10, "end": 10 + len(cited), "kind": "sup"}],
        )
        return page_of(
            groups=[
                body,
                *(self.block(at + 1, text) for at, text in enumerate(notes)),
            ]
        )

    def cards_of(self, page) -> list[OpinionFinding]:
        ensemble.rebuild_findings(self.opinion, document_of(page))
        return list(OpinionFinding.objects.filter(opinion=self.opinion))

    def test_the_notes_of_the_opinion_before_are_a_warning(self):
        (card,) = self.cards_of(
            self.shared_page("25. See id.", "26. The last.", "1. One.")
        )

        self.assertEqual(card.check_name, OpinionCheck.FOREIGN_FOOTNOTES)
        self.assertEqual(card.page_in_opinion, 0)
        self.assertEqual(card.severity, Issue.Severity.WARNING)
        self.assertIn("footnotes 25, 26 belong", card.message)
        self.assertIn("leave them out", card.message)

    def test_the_card_names_the_notes_the_approved_text_leaves_out(self):
        """One rule: the labels of the card are the notes
        ``paragraphs.foreign_footnotes`` takes."""
        page = self.shared_page("of the rule.", "26. The last.", "1. One.")

        (card,) = self.cards_of(page)

        self.assertEqual(
            [
                n["label"]
                for n in approved_text.foreign_footnotes(document_of(page))
            ],
            [None, "26"],
        )
        self.assertIn(
            "the end of a footnote of the page before and footnote 26 belong",
            card.message,
        )

    def test_one_note_is_named_in_the_singular(self):
        (card,) = self.cards_of(self.shared_page("26. The last.", "1. One."))

        self.assertIn("footnote 26 belongs to the opinion", card.message)
        self.assertIn("leave it out", card.message)

    def test_a_page_with_its_own_notes_alone_has_no_card(self):
        self.assertEqual(self.cards_of(self.shared_page("1. One.")), [])

    def test_the_card_is_dismissed_like_any_warning(self):
        dismissal = OpinionFindingDismissal.objects.create(
            opinion=self.opinion,
            page_in_opinion=0,
            check_name=OpinionCheck.FOREIGN_FOOTNOTES,
        )

        (card,) = self.cards_of(self.shared_page("26. The last.", "1. One."))

        self.assertEqual(card.dismissal_id, dismissal.pk)
        self.assertIn(OpinionCheck.FOREIGN_FOOTNOTES, ensemble.ENSEMBLE_CHECKS)
        self.assertIn(
            OpinionCheck.FOREIGN_FOOTNOTES, DISMISSABLE_OPINION_CHECKS
        )


class TestTheFootnoteCard(TestTheFindings):
    def test_a_doubt_is_its_own_card(self):
        cards = self.rebuild(footnote_doubt=1)

        self.assertEqual([c.check_name for c in cards], ["footnote_unsure"])
        self.assertIn("An engine read 1 block(s)", cards[0].message)

    def test_the_card_names_the_engines(self):
        ensemble.rebuild_findings(
            self.opinion,
            document_of(
                page_of(
                    groups=[
                        {
                            "id": 0,
                            "footnote_doubt": True,
                            "footnote_by": ["mistral_ocr", "dots_mocr"],
                        }
                    ],
                    footnote_doubt=1,
                )
            ),
        )

        card = OpinionFinding.objects.get(opinion=self.opinion)
        self.assertIn("dots_mocr, mistral_ocr read 1 block(s)", card.message)

    def test_a_standing_dismissal_mutes_the_card(self):
        dismissal = OpinionFindingDismissal.objects.create(
            opinion=self.opinion,
            page_in_opinion=0,
            check_name=OpinionCheck.FOOTNOTE_UNSURE,
        )

        cards = self.rebuild(footnote_doubt=1)

        self.assertEqual(cards[0].dismissal_id, dismissal.pk)

    def test_the_check_is_the_rebuild_s_own(self):
        self.assertIn(OpinionCheck.FOOTNOTE_UNSURE, ensemble.ENSEMBLE_CHECKS)


class TestTheSyllabusCard(TestTheFindings):
    """The ``SYLLABUS_UNSURE`` card (#518): a warning where the box and
    the heading disagree, and a log line."""

    def doubted(self, *doubts) -> list[OpinionFinding]:
        page = page_of(syllabus_doubt=len(doubts))
        page["syllabus_doubt"] = list(doubts)
        with self.assertLogs("scanning.ensemble", level="ERROR"):
            ensemble.rebuild_findings(self.opinion, document_of(page))
        return list(OpinionFinding.objects.filter(opinion=self.opinion))

    def test_a_heading_with_no_box_is_a_warning(self):
        cards = self.doubted({"doubt": "heading", "text": "Syllabus"})

        self.assertEqual([c.check_name for c in cards], ["syllabus_unsure"])
        self.assertEqual(cards[0].severity, Issue.Severity.WARNING)
        self.assertEqual(cards[0].page_in_opinion, 0)
        self.assertIn(
            'The heading "Syllabus" has no SYLLABUS detection',
            cards[0].message,
        )

    def test_a_box_on_other_words_names_them(self):
        cards = self.doubted({"doubt": "box", "text": "Ford is global ..."})

        self.assertIn(
            'A SYLLABUS detection sits on "Ford is global ..."',
            cards[0].message,
        )

    def test_a_box_over_no_block_says_so(self):
        cards = self.doubted({"doubt": "box", "text": ""})

        self.assertIn("covers no block of text", cards[0].message)

    def test_no_doubt_is_no_card(self):
        cards = self.rebuild()

        self.assertEqual(cards, [])

    def test_a_standing_dismissal_mutes_the_card_and_the_log(self):
        dismissal = OpinionFindingDismissal.objects.create(
            opinion=self.opinion,
            page_in_opinion=0,
            check_name=OpinionCheck.SYLLABUS_UNSURE,
        )
        page = page_of(syllabus_doubt=1)
        page["syllabus_doubt"] = [{"doubt": "heading", "text": "Syllabus"}]

        with self.assertNoLogs("scanning.ensemble", level="ERROR"):
            ensemble.rebuild_findings(self.opinion, document_of(page))

        card = OpinionFinding.objects.get(opinion=self.opinion)
        self.assertEqual(card.dismissal_id, dismissal.pk)

    def test_the_check_is_the_rebuild_s_own_and_dismissable(self):
        self.assertIn(OpinionCheck.SYLLABUS_UNSURE, ensemble.ENSEMBLE_CHECKS)
        self.assertIn(OpinionCheck.SYLLABUS_UNSURE, DISMISSABLE_OPINION_CHECKS)


class TestTheBracketToken(EnsembleTestCase):
    """The bracket a box redacts never reaches the text (#373)."""

    def test_the_text_of_the_page_holds_no_bracket(self):
        for key, units, field in (
            (self.apply_run.ocr_key, "cells", "text"),
            (self.apply_run.extract_key, "blocks", "content"),
        ):
            self.objects[key]["pages"][2][units][1][field] = "[1] body A 2"
        self.redact(
            2, to_pt((105, 305, 140, 330)), rect_type="HEADNOTE_BRACKET"
        )

        document = self.run_ensemble()

        self.assertEqual(document["pages"][1]["text"], "body A 2\n\nbody B 2")
        row = OpinionText.objects.get(opinion=self.opinion, page_in_opinion=1)
        self.assertNotIn("[1]", row.text)


# ── the marks and the kind (#404) ────────────────────────────────────
def three(*specs) -> dict:
    """A group of up to three engines, each ``(text, marks, kind)``."""
    names = ("dots_mocr", "mistral_ocr", "surya")
    units = []
    for index, spec in enumerate(specs):
        text, marks = spec[0], spec[1] if len(spec) > 1 else ()
        kind = spec[2] if len(spec) > 2 else "paragraph"
        units.append(
            unit(names[index], 0, BODY_A_PT, text, marks=marks, kind=kind)
        )
    return group_of(*units)


class TestTheMarks(TestCase):
    """The marks of a group are the union of its readings."""

    def test_a_word_one_engine_marks_is_marked(self):
        answer = ensemble.resolve(
            three(
                ("In Castleman, Justice", [em(3, 12)]),
                ("In Castleman, Justice",),
            )
        )

        self.assertEqual(answer["agreement"], ensemble.UNANIMOUS)
        # The word carries the mark, comma included.
        self.assertEqual(answer["marks"], [em(3, 13)])

    def test_adjacent_marked_words_are_one_span(self):
        answer = ensemble.resolve(
            three(
                ("see Lewis v. Marcotte, at 1", [em(4, 21)]),
                ("see Lewis v. Marcotte, at 1",),
            )
        )

        self.assertEqual(answer["marks"], [em(4, 22)])

    def test_a_superscript_is_the_chars_and_not_the_word(self):
        answer = ensemble.resolve(
            three(('acts."1 The', [sup(6, 7)]), ('acts."1 The',))
        )

        self.assertEqual(answer["marks"], [sup(6, 7)])

    def test_a_superscript_carries_onto_the_same_word(self):
        marks = ensemble.union_marks(
            "of ketoacidosis.1 The",
            [("of ketoacidosis.1 The", [sup(16, 17)])],
        )

        self.assertEqual(marks, [sup(16, 17)])

    def test_a_superscript_does_not_carry_onto_other_characters(self):
        """Surya glued the star page to the word (#423): ``1407This``
        pairs with ``This`` as a replaced word of the same count, and
        its range 0 to 4 would cover the whole of ``This``."""
        marks = ensemble.union_marks(
            "This case is a companion",
            [("1407This case is a companion", [sup(0, 4)])],
        )

        self.assertEqual(marks, [])

    def test_a_misread_footnote_mark_keeps_its_superscript(self):
        """The engines differ inside the superscript alone."""
        marks = ensemble.union_marks(
            'acts."1 The', [('acts."l The', [sup(6, 7)])]
        )

        self.assertEqual(marks, [sup(6, 7)])

    def test_a_star_page_at_the_end_of_a_word_marks_no_letter(self):
        """The range 5 to 9 of ``court1407`` would land on the ``s``."""
        marks = ensemble.union_marks(
            "the courts held", [("the court1407 held", [sup(9, 13)])]
        )

        self.assertEqual(marks, [])

    def test_a_star_page_read_as_its_own_word_marks_no_word(self):
        """The engine missed ``This`` and read the star page there."""
        marks = ensemble.union_marks(
            "This case is", [("1407 case is", [sup(0, 4)])]
        )

        self.assertEqual(marks, [])

    def test_a_misread_footnote_word_of_one_character_carries(self):
        marks = ensemble.union_marks(
            "held. 1 The", [("held. l The", [sup(6, 7)])]
        )

        self.assertEqual(marks, [sup(6, 7)])

    def test_a_footnote_word_of_the_same_key_carries(self):
        marks = ensemble.union_marks(
            "held. 12 The", [("held. 12 The", [sup(6, 8)])]
        )

        self.assertEqual(marks, [sup(6, 8)])

    def test_a_star_page_word_marks_no_word_of_one_character(self):
        marks = ensemble.union_marks(
            "a case is", [("1407 case is", [sup(0, 4)])]
        )

        self.assertEqual(marks, [])

    def test_a_footnote_word_gives_no_half_superscript(self):
        marks = ensemble.union_marks(
            "held. 1 The", [("held. 12 The", [sup(6, 8)])]
        )

        self.assertEqual(marks, [])

    def test_a_footnote_word_of_superscript_digits_carries(self):
        """The key folds ``¹²`` to ``12``."""
        marks = ensemble.union_marks(
            "held. 12 The", [("held. ¹² The", [sup(6, 8)])]
        )

        self.assertEqual(marks, [sup(6, 8)])

    def test_an_italic_carries_onto_a_misread_word(self):
        """A whole-word mark is not a range: the #423 rule is the
        superscript's alone."""
        marks = ensemble.union_marks(
            "see Marcotte here", [("see Marcotle here", [em(4, 12)])]
        )

        self.assertEqual(marks, [em(4, 12)])

    def test_a_star_page_glued_to_the_first_word_marks_nothing(self):
        answer = ensemble.resolve(
            three(
                ("This case is a companion", []),
                ("This case is a companion", []),
                ("1407This case is a companion", [sup(0, 4)]),
            )
        )

        self.assertEqual(answer["text"], "This case is a companion")
        self.assertEqual(answer["marks"], [])

    def test_the_marks_of_every_engine_join(self):
        answer = ensemble.resolve(
            three(
                ("Held: see Id. there", [strong(0, 5)]),
                ("Held: see Id. there", [em(10, 13)]),
            )
        )

        self.assertEqual(answer["marks"], [strong(0, 5), em(10, 13)])

    def test_an_ellipsis_before_the_italic_moves_no_mark(self):
        """Equal keys, different word counts: the alignment is by key."""
        answer = ensemble.resolve(
            three(
                ("said . . . so Held", []), ("said ... so Held", [em(12, 16)])
            )
        )

        self.assertEqual(answer["agreement"], ensemble.UNANIMOUS)
        self.assertEqual(answer["text"], "said . . . so Held")
        self.assertEqual(answer["marks"], [em(14, 18)])

    def test_a_voted_group_keeps_the_marks_of_the_words_that_won(self):
        answer = ensemble.resolve(
            three(
                ("the court held", [em(4, 9)]),
                ("the court hold",),
                ("the court helt",),
            )
        )

        self.assertEqual(answer["agreement"], ensemble.VOTED)
        self.assertEqual(answer["marks"], [em(4, 9)])

    def test_a_word_the_source_did_not_read_carries_its_engine_s_mark(self):
        answer = ensemble.resolve(
            three(
                ("the court", []),
                ("the court held", [em(10, 14)]),
                ("the court held", []),
            )
        )

        self.assertEqual(answer["agreement"], ensemble.MAJORITY)
        self.assertEqual(answer["text"], "the court held")
        self.assertEqual(answer["marks"], [em(10, 14)])

    def test_a_silent_engine_marks_nothing(self):
        answer = ensemble.resolve(three(("the court held", []), ("", [])))

        self.assertEqual(answer["marks"], [])
        self.assertEqual(answer["kind"], "paragraph")

    def test_a_unit_of_the_glue_before_the_marks_reads_plain(self):
        page = engine_page([unit("dots_mocr", 0, BODY_A_PT, "the text")])
        for u in page["units"]:
            del u["marks"], u["kind"], u["table"]
        other = engine_page([unit("mistral_ocr", 0, BODY_A_PT, "the text")])

        entry = ensemble.build_page(
            {"dots_mocr": page, "mistral_ocr": other}, 0
        )

        group = entry["groups"][0]
        self.assertEqual((group["kind"], group["marks"]), ("paragraph", []))
        self.assertNotIn("table", group)

    def test_the_marks_of_two_members_shift_by_the_join(self):
        groups = ensemble.align_page(
            [
                unit(
                    "dots_mocr",
                    0,
                    (50, 600, 300, 650),
                    "left one",
                    marks=[em(0, 4)],
                ),
                unit(
                    "dots_mocr",
                    1,
                    (50, 650, 300, 700),
                    "left two",
                    marks=[em(5, 8)],
                ),
                unit(
                    "mistral_ocr", 0, (50, 600, 300, 700), "left one left two"
                ),
            ],
            WIDTH,
            HEIGHT,
        )

        self.assertEqual(len(groups), 1)
        merged = groups[0]["engines"]["dots_mocr"]
        self.assertEqual(merged["text"], "left one left two")
        self.assertEqual(merged["marks"], [em(0, 4), em(14, 17)])
        self.assertEqual(
            ensemble.resolve(groups[0])["marks"], [em(0, 4), em(14, 17)]
        )

    def test_a_text_plain_shortens_keeps_its_words_and_loses_its_marks(self):
        groups = ensemble.align_page(
            [
                unit("dots_mocr", 0, BODY_A_PT, "a  b", marks=[em(0, 1)]),
                unit("mistral_ocr", 0, BODY_A_PT, "a b"),
            ],
            WIDTH,
            HEIGHT,
        )

        merged = groups[0]["engines"]["dots_mocr"]
        self.assertEqual((merged["text"], merged["marks"]), ("a b", []))


class TestTheKind(TestCase):
    """The kind of a group is a majority, the rank breaking a tie."""

    def test_the_majority_of_the_engines_names_the_kind(self):
        answer = ensemble.resolve(
            three(
                ("FACTS", [], "heading"),
                ("FACTS", [], "heading"),
                ("FACTS", [], "paragraph"),
            )
        )

        self.assertEqual(answer["kind"], "heading")

    def test_a_tie_goes_to_the_first_engine(self):
        answer = ensemble.resolve(
            three(
                ("Amanda JONES", [], "paragraph"),
                ("Amanda JONES", [], "heading"),
            )
        )

        # Mistral labels the caption ``title``; dots says text, and wins.
        self.assertEqual(answer["kind"], "paragraph")

    def test_a_silent_engine_has_no_say(self):
        # Two paragraphs against one heading, were the silent engine
        # counted; a tie the first engine breaks, since it is not.
        answer = ensemble.resolve(
            three(
                ("FACTS", [], "heading"),
                ("", [], "paragraph"),
                ("FACTS", [], "paragraph"),
            )
        )

        self.assertEqual(answer["kind"], "heading")

    def test_mixed_members_of_one_engine_are_a_paragraph(self):
        groups = ensemble.align_page(
            [
                unit(
                    "dots_mocr",
                    0,
                    (50, 600, 300, 650),
                    "FACTS",
                    kind="heading",
                ),
                unit(
                    "dots_mocr",
                    1,
                    (50, 650, 300, 700),
                    "the body",
                    kind="paragraph",
                ),
                unit(
                    "mistral_ocr",
                    0,
                    (50, 600, 300, 700),
                    "FACTS the body",
                    kind="heading",
                ),
            ],
            WIDTH,
            HEIGHT,
        )

        self.assertEqual(
            groups[0]["engines"]["dots_mocr"]["kind"], "paragraph"
        )
        self.assertEqual(ensemble.resolve(groups[0])["kind"], "paragraph")

    def test_the_kind_is_on_the_group_of_the_page(self):
        entry = build(
            [
                unit("dots_mocr", 0, BODY_A_PT, "FACTS", kind="heading"),
                unit("mistral_ocr", 0, BODY_A_PT, "FACTS", kind="heading"),
            ]
        )

        self.assertEqual(entry["groups"][0]["kind"], "heading")


class TestTheTable(TestCase):
    def test_the_rows_are_the_source_s(self):
        rows = [["Property Damage", "$35,000.00"]]
        answer = ensemble.resolve(
            three(
                ("Property Damage $35,000.00", [], "table"),
                ("Property Damage $35,000.00", [], "table"),
            )
        )
        self.assertEqual(answer["table"], None)

        group = three(
            ("Property Damage $35,000.00", [], "table"),
            ("Property Damage $35,000.00", [], "table"),
        )
        group["engines"]["dots_mocr"]["table"] = rows
        group["engines"]["mistral_ocr"]["table"] = [["other"]]
        answer = ensemble.resolve(group)

        self.assertEqual((answer["kind"], answer["table"]), ("table", rows))

    def test_two_table_members_concatenate_their_rows(self):
        groups = ensemble.align_page(
            [
                unit(
                    "dots_mocr",
                    0,
                    (50, 600, 300, 650),
                    "a b",
                    kind="table",
                    table=[["a", "b"]],
                ),
                unit(
                    "dots_mocr",
                    1,
                    (50, 650, 300, 700),
                    "c d",
                    kind="table",
                    table=[["c", "d"]],
                ),
                unit(
                    "mistral_ocr",
                    0,
                    (50, 600, 300, 700),
                    "a b c d",
                    kind="table",
                    table=[["a", "b"], ["c", "d"]],
                ),
            ],
            WIDTH,
            HEIGHT,
        )

        self.assertEqual(
            groups[0]["engines"]["dots_mocr"]["table"],
            [["a", "b"], ["c", "d"]],
        )

    def test_a_paragraph_group_carries_no_rows(self):
        entry = build(
            [
                unit("dots_mocr", 0, BODY_A_PT, "the body"),
                unit("mistral_ocr", 0, BODY_A_PT, "the body"),
            ]
        )

        self.assertNotIn("table", entry["groups"][0])

    def test_a_table_group_carries_its_rows(self):
        rows = [["a", "b"]]
        entry = build(
            [
                unit(
                    "dots_mocr", 0, BODY_A_PT, "a b", kind="table", table=rows
                ),
                unit(
                    "mistral_ocr",
                    0,
                    BODY_A_PT,
                    "a b",
                    kind="table",
                    table=rows,
                ),
            ]
        )

        self.assertEqual(entry["groups"][0]["table"], rows)


class TestTheMarksOfAPage(TestCase):
    """The marks of a row point into the field their section names."""

    def test_the_marks_add_the_group_s_start_in_their_section(self):
        entry = build(
            [
                unit(
                    "dots_mocr",
                    0,
                    (LEFT_X[0], 100, LEFT_X[1], 200),
                    "left one",
                    marks=[em(5, 8)],
                ),
                unit(
                    "mistral_ocr",
                    0,
                    (LEFT_X[0], 100, LEFT_X[1], 200),
                    "left one",
                ),
                unit(
                    "dots_mocr",
                    1,
                    (LEFT_X[0], 300, LEFT_X[1], 400),
                    "left two",
                    marks=[strong(0, 4)],
                ),
                unit(
                    "mistral_ocr",
                    1,
                    (LEFT_X[0], 300, LEFT_X[1], 400),
                    "left two",
                ),
                unit(
                    "dots_mocr",
                    2,
                    (LEFT_X[0], 600, LEFT_X[1], 700),
                    "1. left note",
                    marks=[em(3, 7)],
                ),
                unit(
                    "mistral_ocr",
                    2,
                    (LEFT_X[0], 600, LEFT_X[1], 700),
                    "1. left note",
                ),
            ],
            zones=[FOOT_ZONE],
        )

        self.assertEqual(entry["text"], "left one\n\nleft two")
        self.assertEqual(entry["footnotes"], "1. left note")
        marks = ensemble._marks(entry)
        self.assertEqual(
            marks,
            [
                {"start": 5, "end": 8, "kind": "em", "section": "text"},
                {"start": 10, "end": 14, "kind": "strong", "section": "text"},
                {"start": 3, "end": 7, "kind": "em", "section": "footnotes"},
            ],
        )
        self.assertEqual(entry["text"][10:14], "left")
        self.assertEqual(entry["footnotes"][3:7], "left")


class TestTheMarksOfARow(EnsembleTestCase):
    def test_the_row_holds_the_marks_of_its_text(self):
        cells = self.objects[self.apply_run.ocr_key]["pages"][1]["cells"]
        cells[1]["text"] = "In *Castleman*, Justice"
        blocks = self.objects[self.apply_run.extract_key]["pages"][1]["blocks"]
        blocks[1]["content"] = "In Castleman, Justice"

        self.run_ensemble()

        row = OpinionText.objects.get(opinion=self.opinion, page_in_opinion=0)
        self.assertEqual(len(row.marks), 1)
        mark = row.marks[0]
        self.assertEqual((mark["kind"], mark["section"]), ("em", "text"))
        self.assertEqual(row.text[mark["start"] : mark["end"]], "Castleman,")

    def test_a_row_without_marks_is_empty(self):
        self.run_ensemble()

        row = OpinionText.objects.get(opinion=self.opinion, page_in_opinion=0)
        self.assertEqual(row.marks, [])


class TestTheContentStays(TestCase):
    """The fold changes no character of a parsed unit (#404)."""

    def test_a_literal_angle_bracket_of_the_print_stays_with_its_marks(self):
        # Black's sets an example in angle brackets, and Surya copies it.
        text = '("Untrue <a false statement>"); id., at 721'
        groups = ensemble.align_page(
            [
                unit("dots_mocr", 0, BODY_A_PT, text, marks=[em(32, 35)]),
                unit("mistral_ocr", 0, BODY_A_PT, text),
            ],
            WIDTH,
            HEIGHT,
        )

        merged = groups[0]["engines"]["dots_mocr"]
        self.assertEqual(merged["text"], text)
        self.assertEqual(merged["marks"], [em(32, 35)])
        self.assertEqual(ensemble.resolve(groups[0])["text"], text)

    def test_a_unit_of_the_glue_before_the_parse_loses_its_tags_once(self):
        page = engine_page(
            [unit("dots_mocr", 0, BODY_A_PT, "<b>Held</b> ![img](x) so")]
        )
        for u in page["units"]:
            del u["marks"], u["kind"], u["table"]
        other = engine_page([unit("mistral_ocr", 0, BODY_A_PT, "Held so")])

        entry = ensemble.build_page(
            {"dots_mocr": page, "mistral_ocr": other}, 0
        )

        self.assertEqual(entry["groups"][0]["text"], "Held so")
        self.assertEqual(entry["groups"][0]["agreement"], ensemble.UNANIMOUS)

    def test_plain_folds_the_whitespace_and_nothing_else(self):
        self.assertEqual(ensemble.plain("a  <x>\nb"), "a <x> b")
        self.assertEqual(ensemble.plain("###"), "")

    def test_the_rows_follow_the_source_of_the_text(self):
        """A majority without dots.mocr shows Mistral's rows."""
        group = three(
            ("a b", [], "table"),
            ("a b c", [], "table"),
            ("a b c", [], "table"),
        )
        group["engines"]["dots_mocr"]["table"] = [["a", "b"]]
        group["engines"]["mistral_ocr"]["table"] = [["a", "b", "c"]]
        answer = ensemble.resolve(group)

        self.assertEqual(answer["agreement"], ensemble.MAJORITY)
        self.assertEqual(answer["source"], "mistral_ocr")
        self.assertEqual(answer["table"], [["a", "b", "c"]])


# ── the blockquote (#411) ────────────────────────────────────────────
#: Three paragraphs of the left column, in points, above the foot zone.
QUOTE_A = (LEFT_X[0], 100, LEFT_X[1], 200)
QUOTE_B = (LEFT_X[0], 300, LEFT_X[1], 400)
QUOTE_C = (LEFT_X[0], 450, LEFT_X[1], 550)


def zone_over(*boxes) -> list[float]:
    """A blockquote zone a little wider than the given boxes."""
    return [
        min(b[0] for b in boxes) - 5.0,
        min(b[1] for b in boxes) - 5.0,
        max(b[2] for b in boxes) + 5.0,
        max(b[3] for b in boxes) + 5.0,
    ]


def paragraphs(*specs) -> list[dict]:
    """Units of two engines over the given boxes.

    Each spec is ``(box, text)``, or ``(box, text, (dots kind, mistral
    kind))``, or ``(box, text, kinds, exclusion)``.
    """
    units = []
    for index, spec in enumerate(specs):
        box, text = spec[0], spec[1]
        kinds = spec[2] if len(spec) > 2 else ("paragraph", "paragraph")
        exclusion = spec[3] if len(spec) > 3 else None
        for engine, kind in zip(("dots_mocr", "mistral_ocr"), kinds):
            units.append(
                unit(
                    engine,
                    index,
                    box,
                    text,
                    exclusion=exclusion,
                    share=1.0 if exclusion else 0.0,
                    kind=kind,
                )
            )
    return units


class TestTheSyllabusStart(TestCase):
    """``ensemble.syllabus_start`` (#518): the zone stamps the body
    group under it, and the stamp names the start alone."""

    HEADING = (50, 100, 300, 120)
    FIRST = (50, 125, 300, 300)

    def test_the_group_under_the_zone_is_stamped(self):
        page = build(
            paragraphs(
                (self.HEADING, "Syllabus *", ("heading", "heading")),
                (self.FIRST, "The company is global."),
            ),
            starts=[zone_over(self.HEADING)],
        )

        self.assertEqual(
            [g["syllabus_start"] for g in page["groups"]], [True, False]
        )
        self.assertEqual(page["zones"]["syllabus"], [zone_over(self.HEADING)])

    def test_a_tall_zone_stamps_its_first_group_alone(self):
        """A curator's box over the heading and the paragraphs under
        it opens one run: a stamp on each would part the paragraphs."""
        page = build(
            paragraphs(
                (self.HEADING, "Syllabus *", ("heading", "heading")),
                (self.FIRST, "The company is global."),
            ),
            starts=[zone_over(self.HEADING, self.FIRST)],
        )

        self.assertEqual(
            [g["syllabus_start"] for g in page["groups"]], [True, False]
        )

    def test_a_dropped_opener_passes_the_stamp_to_the_next_kept_group(self):
        """A stray mark a redaction takes, under a box taller than the
        heading: the kept heading under it opens the run."""
        stray = (50, 95, 300, 99)
        page = build(
            paragraphs(
                (
                    stray,
                    "x",
                    ("paragraph", "paragraph"),
                    {"reason": "redaction"},
                ),
                (self.HEADING, "Syllabus *", ("heading", "heading")),
                (self.FIRST, "The company is global."),
            ),
            starts=[zone_over(stray, self.HEADING)],
        )

        self.assertEqual(
            [(g["text"], g["syllabus_start"]) for g in page["groups"]],
            [("Syllabus *", True), ("The company is global.", False)],
        )
        self.assertEqual(page["syllabus_doubt"], [])

    def test_two_zones_are_judged_apart(self):
        """A page two cases share: the zone that stamped nothing is a
        doubt although the other stamped the heading."""
        page = build(
            paragraphs(
                (self.HEADING, "Syllabus *", ("heading", "heading")),
                (self.FIRST, "The company is global."),
            ),
            starts=[zone_over(self.HEADING), [400.0, 600.0, 500.0, 620.0]],
        )

        self.assertEqual(
            [g["syllabus_start"] for g in page["groups"]], [True, False]
        )
        self.assertEqual(
            page["syllabus_doubt"], [{"doubt": "box", "text": ""}]
        )

    def test_a_box_on_the_heading_is_no_doubt(self):
        page = build(
            paragraphs(
                (self.HEADING, "Syllabus *", ("heading", "heading")),
                (self.FIRST, "The company is global."),
            ),
            starts=[zone_over(self.HEADING)],
        )

        self.assertEqual(page["syllabus_doubt"], [])
        self.assertEqual(page["counts"]["syllabus_doubt"], 0)

    def test_a_box_on_other_words_is_a_doubt(self):
        page = build(
            paragraphs(
                (self.HEADING, "Summary", ("heading", "heading")),
                (self.FIRST, "The company is global."),
            ),
            starts=[zone_over(self.FIRST)],
        )

        self.assertEqual(
            page["syllabus_doubt"],
            [{"doubt": "box", "text": "The company is global."}],
        )
        self.assertEqual(page["counts"]["syllabus_doubt"], 1)

    def test_a_syllabus_heading_with_no_box_is_a_doubt(self):
        page = build(
            paragraphs(
                (
                    self.HEADING,
                    "Syllabus by the Court",
                    ("heading", "heading"),
                ),
                (self.FIRST, "The company is global."),
            )
        )

        self.assertEqual(
            page["syllabus_doubt"],
            [{"doubt": "heading", "text": "Syllabus by the Court"}],
        )

    def test_a_box_over_no_block_is_a_doubt(self):
        page = build(
            paragraphs((self.FIRST, "The company is global.")),
            starts=[[400.0, 600.0, 500.0, 620.0]],
        )

        self.assertEqual(
            page["syllabus_doubt"], [{"doubt": "box", "text": ""}]
        )

    def test_without_a_zone_no_group_is_stamped(self):
        page = build(
            paragraphs(
                (self.HEADING, "Syllabus *", ("heading", "heading")),
                (self.FIRST, "The company is global."),
            )
        )

        self.assertEqual(
            [g["syllabus_start"] for g in page["groups"]], [False, False]
        )
        self.assertEqual(page["zones"]["syllabus"], [])

    def test_a_footnote_is_never_a_syllabus(self):
        note = (50, 600, 300, 700)
        page = build(
            read_units((note, "1. a note")),
            zones=[FOOT_ZONE],
            starts=[zone_over(note)],
        )

        self.assertEqual(page["groups"][0]["section"], ensemble.FOOTNOTES)
        self.assertFalse(page["groups"][0]["syllabus_start"])

    def test_the_share_is_of_the_group(self):
        group = ensemble.align_page(
            read_units((self.FIRST, "The company is global.")),
            WIDTH,
            HEIGHT,
        )[0]
        group["section"] = ensemble.BODY
        # A one-line zone over the first line of a long paragraph: the
        # box the model draws over a heading never covers a paragraph.
        thin = [50.0, 125.0, 300.0, 140.0]

        self.assertFalse(ensemble.syllabus_start(group, [thin]))
        self.assertTrue(
            ensemble.syllabus_start(group, [zone_over(self.FIRST)])
        )


class TestTheQuotedRule(TestCase):
    """``ensemble.quoted``: the zone decides, the group goes whole."""

    def group(self, box, section=None) -> dict:
        groups = ensemble.align_page(
            read_units((box, "a quote")), WIDTH, HEIGHT
        )
        self.assertEqual(len(groups), 1)
        group = groups[0]
        group["section"] = section or ensemble.BODY
        return group

    def test_a_group_the_zone_covers_is_quoted(self):
        box = (50, 100, 300, 200)

        self.assertTrue(ensemble.quoted(self.group(box), [list(box)]))

    def test_a_group_the_zone_covers_in_part_is_judged_by_its_share(self):
        box = (50, 100, 300, 200)
        most = [40.0, 140.0, 310.0, 210.0]
        little = [40.0, 170.0, 310.0, 210.0]

        self.assertTrue(ensemble.quoted(self.group(box), [most]))
        self.assertFalse(ensemble.quoted(self.group(box), [little]))

    def test_a_page_with_no_zone_has_no_quote(self):
        self.assertFalse(ensemble.quoted(self.group((50, 100, 300, 200)), []))

    def test_a_footnote_group_is_never_quoted(self):
        """The tagger reads the body text alone (#399)."""
        box = (50, 600, 300, 700)
        group = self.group(box, section=ensemble.FOOTNOTES)

        self.assertFalse(ensemble.quoted(group, [list(box)]))


class TestTheBlockquoteRuns(TestCase):
    """One run of quoted groups is one blockquote of the page."""

    def test_two_quoted_paragraphs_are_one_blockquote(self):
        entry = build(
            paragraphs(
                (QUOTE_A, "the quote one"),
                (QUOTE_B, "the quote two"),
                (QUOTE_C, "the body"),
            ),
            quotes=[zone_over(QUOTE_A, QUOTE_B)],
        )

        self.assertEqual(
            entry["text"], "the quote one\n\nthe quote two\n\nthe body"
        )
        self.assertEqual(
            entry["blockquotes"],
            [{"start": 0, "end": 28, "groups": [0, 1], "list_groups": []}],
        )
        run = entry["blockquotes"][0]
        self.assertEqual(
            entry["text"][run["start"] : run["end"]],
            "the quote one\n\nthe quote two",
        )
        self.assertEqual(
            [g["blockquote"] for g in entry["groups"]], [True, True, False]
        )
        self.assertEqual(entry["counts"]["blockquotes"], 1)

    def test_a_body_paragraph_between_two_quotes_ends_the_run(self):
        entry = build(
            paragraphs(
                (QUOTE_A, "quote one"),
                (QUOTE_B, "the body"),
                (QUOTE_C, "quote two"),
            ),
            quotes=[zone_over(QUOTE_A), zone_over(QUOTE_C)],
        )

        runs = entry["blockquotes"]
        self.assertEqual([run["groups"] for run in runs], [[0], [2]])
        self.assertEqual(
            [entry["text"][r["start"] : r["end"]] for r in runs],
            ["quote one", "quote two"],
        )

    def test_a_dropped_paragraph_inside_the_quote_does_not_end_the_run(
        self,
    ):
        """A redacted name inside a quote leaves one quote."""
        entry = build(
            paragraphs(
                (QUOTE_A, "quote one"),
                (
                    QUOTE_B,
                    "a name",
                    ("paragraph", "paragraph"),
                    {"reason": "redaction"},
                ),
                (QUOTE_C, "quote two"),
            ),
            quotes=[zone_over(QUOTE_A, QUOTE_C)],
        )

        self.assertEqual(entry["text"], "quote one\n\nquote two")
        self.assertEqual(len(entry["blockquotes"]), 1)
        run = entry["blockquotes"][0]
        self.assertEqual((run["start"], run["end"]), (0, len(entry["text"])))

    def test_a_dropped_paragraph_between_two_quotes_ends_the_run(self):
        """A redacted body paragraph is in neither quote, so the two
        quotes stay two, although it is not in the text."""
        entry = build(
            paragraphs(
                (QUOTE_A, "quote one"),
                (
                    QUOTE_B,
                    "a name",
                    ("paragraph", "paragraph"),
                    {"reason": "redaction"},
                ),
                (QUOTE_C, "quote two"),
            ),
            quotes=[zone_over(QUOTE_A), zone_over(QUOTE_C)],
        )

        self.assertEqual(entry["text"], "quote one\n\nquote two")
        runs = entry["blockquotes"]
        self.assertEqual([run["groups"] for run in runs], [[0], [1]])
        self.assertEqual(
            [entry["text"][r["start"] : r["end"]] for r in runs],
            ["quote one", "quote two"],
        )

    def test_a_footnote_under_a_quote_zone_is_no_blockquote(self):
        box = (LEFT_X[0], 600, LEFT_X[1], 700)
        entry = build(
            paragraphs((QUOTE_A, "the body"), (box, "1. a note")),
            zones=[FOOT_ZONE],
            quotes=[zone_over(box)],
        )

        self.assertEqual(entry["footnotes"], "1. a note")
        self.assertEqual(entry["blockquotes"], [])

    def test_a_page_with_no_zone_has_no_blockquote(self):
        entry = build(paragraphs((QUOTE_A, "the body")))

        self.assertEqual(entry["blockquotes"], [])
        self.assertEqual(entry["zones"]["blockquotes"], [])

    def test_the_blockquote_is_a_mark_of_the_body_text(self):
        units = paragraphs((QUOTE_A, "In Lewis v. Marcotte"))
        units[0]["marks"] = [em(3, 8)]
        entry = build(
            units + paragraphs((QUOTE_B, "the body")),
            quotes=[zone_over(QUOTE_A)],
        )

        self.assertEqual(
            ensemble._marks(entry),
            [
                {
                    "start": 0,
                    "end": 20,
                    "kind": "blockquote",
                    "section": "text",
                },
                {"start": 3, "end": 8, "kind": "em", "section": "text"},
            ],
        )

    def test_the_block_mark_goes_before_an_inline_mark_that_starts_with_it(
        self,
    ):
        units = paragraphs((QUOTE_A, "Lewis v. Marcotte"))
        units[0]["marks"] = [em(0, 5)]
        entry = build(units, quotes=[zone_over(QUOTE_A)])

        self.assertEqual(
            [mark["kind"] for mark in ensemble._marks(entry)],
            ["blockquote", "em"],
        )


class TestTheListReaders(TestCase):
    """A blockquote group two engines read as a list is a list group."""

    def test_two_engines_that_read_a_list_make_a_list_group(self):
        entry = build(
            paragraphs((QUOTE_A, "- a bullet", ("list_item", "list_item"))),
            quotes=[zone_over(QUOTE_A)],
        )

        self.assertEqual(
            entry["groups"][0]["list_by"], ["dots_mocr", "mistral_ocr"]
        )
        self.assertEqual(entry["blockquotes"][0]["list_groups"], [0])
        self.assertEqual(entry["counts"]["blockquote_lists"], 1)

    def test_one_engine_is_not_enough(self):
        """dots.mocr labels a quoted statute's ``(1)`` a list item."""
        entry = build(
            paragraphs((QUOTE_A, "(1) a clause", ("list_item", "paragraph"))),
            quotes=[zone_over(QUOTE_A)],
        )

        self.assertEqual(entry["groups"][0]["list_by"], ["dots_mocr"])
        self.assertEqual(entry["blockquotes"][0]["list_groups"], [])
        self.assertEqual(entry["counts"]["blockquote_lists"], 0)

    def test_a_list_outside_every_blockquote_is_no_list_group(self):
        entry = build(
            paragraphs((QUOTE_A, "- a bullet", ("list_item", "list_item")))
        )

        self.assertEqual(entry["blockquotes"], [])
        self.assertEqual(entry["counts"]["blockquote_lists"], 0)

    def test_a_silent_engine_reads_no_list(self):
        group = group_of(
            unit("dots_mocr", 0, QUOTE_A, "- a bullet", kind="list_item"),
            unit("mistral_ocr", 0, QUOTE_A, "", kind="list_item"),
        )

        self.assertEqual(ensemble.list_readers(group), ["dots_mocr"])


class TestTheBlockquoteCard(TestTheFindings):
    def page(self, **values) -> dict:
        page = page_of(
            groups=[
                {
                    "id": 0,
                    "text": "1. The first item of a list that is long",
                    "list_by": ["mistral_ocr", "dots_mocr"],
                },
                {"id": 1, "text": "a quote", "list_by": []},
            ],
            **values,
        )
        page["blockquotes"] = [
            {"start": 0, "end": 49, "groups": [0, 1], "list_groups": [0]}
        ]
        return page

    def rebuild_page(self, page) -> list[OpinionFinding]:
        ensemble.rebuild_findings(self.opinion, document_of(page))
        return list(OpinionFinding.objects.filter(opinion=self.opinion))

    def test_a_list_in_a_blockquote_is_its_own_card(self):
        cards = self.rebuild_page(self.page(blockquotes=1, blockquote_lists=1))

        self.assertEqual([c.check_name for c in cards], ["blockquote_list"])
        self.assertEqual(cards[0].severity, Issue.Severity.WARNING)
        self.assertIn(
            "dots_mocr, mistral_ocr read 1 block(s) of a blockquote",
            cards[0].message,
        )
        self.assertIn(
            '"1. The first item of a list that..."', cards[0].message
        )

    def test_a_blockquote_with_no_list_has_no_card(self):
        cards = self.rebuild(blockquotes=1)

        self.assertEqual(cards, [])

    def test_a_standing_dismissal_mutes_the_card(self):
        dismissal = OpinionFindingDismissal.objects.create(
            opinion=self.opinion,
            page_in_opinion=0,
            check_name=OpinionCheck.BLOCKQUOTE_LIST,
        )

        cards = self.rebuild_page(self.page(blockquotes=1, blockquote_lists=1))

        self.assertEqual(cards[0].dismissal_id, dismissal.pk)

    def test_the_check_is_the_rebuild_s_own(self):
        self.assertIn(OpinionCheck.BLOCKQUOTE_LIST, ensemble.ENSEMBLE_CHECKS)


class TestTheBlockquoteOfAnOpinion(EnsembleTestCase):
    """The fixture of the glue with a ``BLOCKQUOTE`` box over body A."""

    #: A box a little wider than the first body cell of a page.
    QUOTE = (BODY_A[0] - 20, BODY_A[1] - 20, BODY_A[2] + 20, BODY_A[3] + 20)

    def quote(self, page_index, confidence=0.9):
        return model_row(
            self.scan,
            apply_run=self.apply_run,
            label=opinion_ocr.BLOCKQUOTE_LABEL,
            label_id=int(Label.BLOCKQUOTE),
            page_index=page_index,
            source_page=page_index + 1,
            confidence=confidence,
            x0=self.QUOTE[0],
            y0=self.QUOTE[1],
            x1=self.QUOTE[2],
            y1=self.QUOTE[3],
            img_width=IMG_W,
            img_height=IMG_H,
        )

    def test_the_row_holds_the_blockquote_as_a_mark(self):
        self.quote(2)

        self.run_ensemble()

        row = OpinionText.objects.get(opinion=self.opinion, page_in_opinion=1)
        self.assertEqual(row.text, "body A 2\n\nbody B 2")
        self.assertEqual(
            row.marks,
            [{"start": 0, "end": 8, "kind": "blockquote", "section": "text"}],
        )
        self.assertNotIn("<", row.text)

    def test_a_box_under_the_floor_is_no_blockquote(self):
        self.quote(2, confidence=0.5)

        document = self.run_ensemble()

        self.assertEqual(document["pages"][1]["blockquotes"], [])
        row = OpinionText.objects.get(opinion=self.opinion, page_in_opinion=1)
        self.assertEqual(row.marks, [])


# ── the risk of a disagreement (#419) ────────────────────────────────
class TestTheLevel(TestCase):
    """``disagreement_level`` is the one rule of the cards, the
    ``disagreements`` entries and the colours of the review page."""

    def level(self, agreement, engines=("dots_mocr", "mistral_ocr"), **more):
        group = {
            "agreement": agreement,
            "engines": {name: {} for name in engines},
            "silent": [],
        }
        group.update(more)
        return ensemble.disagreement_level(group, 3)

    def test_a_group_every_engine_read_alike_has_no_level(self):
        self.assertIsNone(
            self.level(
                ensemble.UNANIMOUS,
                engines=("dots_mocr", "mistral_ocr", "surya"),
            )
        )

    def test_a_majority_is_a_warning(self):
        self.assertEqual(
            self.level(
                ensemble.MAJORITY,
                engines=("dots_mocr", "mistral_ocr", "surya"),
            ),
            ensemble.WARNING,
        )

    def test_two_readers_alike_beside_a_silent_engine_is_a_warning(self):
        self.assertEqual(
            self.level(
                ensemble.UNANIMOUS,
                engines=("dots_mocr", "mistral_ocr", "surya"),
                silent=["surya"],
            ),
            ensemble.WARNING,
        )

    def test_a_voted_group_with_an_open_word_blocks(self):
        self.assertEqual(
            self.level(
                ensemble.VOTED,
                engines=("dots_mocr", "mistral_ocr", "surya"),
                n_low_confidence=1,
            ),
            ensemble.BLOCKING,
        )

    def test_an_open_word_of_punctuation_or_capitals_alone_warns(self):
        """The letters of the three readings agree; only the mark after
        the word, or its capitals, differ (``blocking_types.MINOR``)."""
        from scanning.tests.test_blocking_review import read

        for texts in (
            (
                "the court held, that x",
                "the court held. that x",
                "the court held; that x",
            ),
            ("a COURT b", "a Court b", "a court b"),
        ):
            group = read(*texts)
            self.assertEqual(group["n_low_confidence"], 1, texts)
            self.assertEqual(
                ensemble.disagreement_level(group, 3), ensemble.WARNING, texts
            )

    def test_a_minor_word_blocks_while_the_text_holds_the_odd_reading(self):
        """dots.mocr, whose reading the text shows, read hold; the other
        two read held: the reason is punctuation, but the text's word is
        the odd one, so a person still picks."""
        from scanning.tests.test_blocking_review import read

        odd = read(
            "the court hold; that x",
            "the court held, that x",
            "the court held. that x",
        )
        shown = read(
            "the court held, that x",
            "the court held. that x",
            "the court hold; that x",
        )

        self.assertEqual(
            ensemble.disagreement_level(odd, 3), ensemble.BLOCKING
        )
        self.assertEqual(
            ensemble.disagreement_level(shown, 3), ensemble.WARNING
        )

    def test_an_open_word_of_other_letters_still_blocks(self):
        from scanning.tests.test_blocking_review import read

        group = read(
            "the court held that", "the court heId that", "the court hold that"
        )

        self.assertEqual(
            ensemble.disagreement_level(group, 3), ensemble.BLOCKING
        )

    def test_a_voted_group_every_word_settled_is_a_warning(self):
        """The full readings split three ways, and two engines agreed
        on every word: the word is the unit, and no word is open."""
        self.assertEqual(
            self.level(
                ensemble.VOTED,
                engines=("dots_mocr", "mistral_ocr", "surya"),
                n_low_confidence=0,
            ),
            ensemble.WARNING,
        )

    def test_a_block_one_engine_read_blocks(self):
        self.assertEqual(
            self.level(ensemble.SINGLE, engines=("mistral_ocr",)),
            ensemble.BLOCKING,
        )

    def test_the_page_writes_the_level_on_each_group(self):
        """One engine drew a box no other engine drew: a single group,
        and the page counts it on the ``SINGLE_ENGINE`` card."""
        page = ensemble.build_page(
            {
                "dots_mocr": engine_page(
                    [unit("dots_mocr", 0, (36, 108, 288, 200), "alpha")]
                ),
                "mistral_ocr": engine_page(
                    [unit("mistral_ocr", 0, (36, 300, 288, 400), "beta")]
                ),
            },
            0,
        )

        self.assertEqual(
            [g["level"] for g in page["groups"]],
            [ensemble.BLOCKING, ensemble.BLOCKING],
        )
        self.assertEqual(page["counts"]["single_engine"], 2)
        self.assertEqual(page["counts"][ensemble.BLOCKING], 2)
        self.assertEqual(page["counts"]["differing"], 2)

    def test_a_voted_block_every_word_settled_counts_a_warning(self):
        """Three readings that each differ in one word hold a majority
        for every word: the block counts with the majority blocks, and
        no card blocks."""
        box = (36, 108, 288, 200)
        page = ensemble.build_page(
            {
                "dots_mocr": engine_page(
                    [unit("dots_mocr", 0, box, "alpha beta gamma")]
                ),
                "mistral_ocr": engine_page(
                    [unit("mistral_ocr", 0, box, "alpha beta gamna")]
                ),
                "surya": engine_page(
                    [unit("surya", 0, box, "alpha bela gamma")]
                ),
            },
            0,
        )

        group = page["groups"][0]
        self.assertEqual(group["agreement"], ensemble.VOTED)
        self.assertEqual(group["n_low_confidence"], 0)
        self.assertEqual(group["level"], ensemble.WARNING)
        self.assertEqual(page["counts"]["no_majority"], 0)
        self.assertEqual(page["counts"][ensemble.BLOCKING], 0)
        self.assertEqual(page["counts"][ensemble.WARNING], 1)

    def test_a_voted_block_with_an_open_word_counts_a_no_majority(self):
        """Three readings of one word: no two engines agree on it, and
        the block blocks."""
        box = (36, 108, 288, 200)
        page = ensemble.build_page(
            {
                "dots_mocr": engine_page(
                    [unit("dots_mocr", 0, box, "alpha beta gamma")]
                ),
                "mistral_ocr": engine_page(
                    [unit("mistral_ocr", 0, box, "alpha beta gamna")]
                ),
                "surya": engine_page(
                    [unit("surya", 0, box, "alpha beta gamme")]
                ),
            },
            0,
        )

        group = page["groups"][0]
        self.assertEqual(group["agreement"], ensemble.VOTED)
        self.assertEqual(group["n_low_confidence"], 1)
        self.assertEqual(group["level"], ensemble.BLOCKING)
        self.assertEqual(page["counts"]["no_majority"], 1)
        self.assertEqual(page["counts"][ensemble.BLOCKING], 1)

    def test_a_page_read_alike_has_no_level(self):
        box = (36, 108, 288, 200)
        page = ensemble.build_page(
            {
                "dots_mocr": engine_page([unit("dots_mocr", 0, box, "alpha")]),
                "mistral_ocr": engine_page(
                    [unit("mistral_ocr", 0, box, "alpha")]
                ),
            },
            0,
        )

        self.assertIsNone(page["groups"][0]["level"])
        self.assertEqual(page["counts"]["differing"], 0)


class TestTheUndetectedDrop(TestCase):
    """A group of units the detections drew nothing under is dropped
    whole, counted apart, and is no partial drop."""

    def test_an_undetected_group_is_dropped_and_counted(self):
        box = (36, 500, 288, 700)
        ghost = {"reason": opinion_ocr.UNDETECTED}
        page = ensemble.build_page(
            {
                "dots_mocr": engine_page(
                    [
                        unit(
                            "dots_mocr", 0, (36, 108, 288, 200), "The court."
                        ),
                        unit(
                            "dots_mocr",
                            1,
                            box,
                            "Section 1921 provides",
                            ghost,
                            1.0,
                        ),
                    ]
                ),
                "mistral_ocr": engine_page(
                    [
                        unit(
                            "mistral_ocr", 0, (36, 108, 288, 200), "The court."
                        ),
                        unit(
                            "mistral_ocr",
                            1,
                            box,
                            "A major business",
                            ghost,
                            1.0,
                        ),
                    ]
                ),
            },
            0,
        )

        self.assertEqual(page["text"], "The court.")
        self.assertEqual(
            [d["reason"] for d in page["dropped"]], [opinion_ocr.UNDETECTED]
        )
        self.assertFalse(page["dropped"][0]["partial"])
        self.assertEqual(page["counts"]["undetected"], 1)
        self.assertEqual(page["counts"]["undetected_agreed"], 0)
        self.assertEqual(page["counts"]["partial"], 0)

    def test_an_undetected_group_the_engines_read_alike_is_counted_apart(
        self,
    ):
        """Two engines reading the same words where the detections drew
        nothing is the shape of a column they missed."""
        box = (36, 500, 288, 700)
        ghost = {"reason": opinion_ocr.UNDETECTED}
        page = ensemble.build_page(
            {
                "dots_mocr": engine_page(
                    [unit("dots_mocr", 0, box, "The court held.", ghost, 1.0)]
                ),
                "mistral_ocr": engine_page(
                    [
                        unit(
                            "mistral_ocr",
                            0,
                            box,
                            "The court held.",
                            ghost,
                            1.0,
                        )
                    ]
                ),
            },
            0,
        )

        self.assertEqual(page["counts"]["undetected"], 1)
        self.assertEqual(page["counts"]["undetected_agreed"], 1)
        self.assertTrue(page["dropped"][0]["agreed"])
        self.assertNotIn("held", json.dumps(page))


class TestTheBracketDrop(TestCase):
    """A partial drop of a group that lost a bracket token writes no
    ``PARTIAL_REDACTION`` card (#419). Both engines are under the box,
    or the group would stay on the clean reading and drop nothing."""

    def page(self, removed):
        box = (36, 108, 288, 200)
        excluded = {"reason": "redaction", "rect_type": "manual"}
        dots = engine_page(
            [unit("dots_mocr", 0, box, "The court held.", excluded, 0.3)]
        )
        if removed:
            dots["units"][0]["removed"] = ["[1]"]
        return ensemble.build_page(
            {
                "dots_mocr": dots,
                "mistral_ocr": engine_page(
                    [
                        unit(
                            "mistral_ocr",
                            0,
                            box,
                            "The court held.",
                            excluded,
                            0.3,
                        )
                    ]
                ),
            },
            0,
        )

    def test_a_bracket_drop_counts_apart(self):
        page = self.page(removed=True)

        self.assertTrue(page["dropped"][0]["partial"])
        self.assertTrue(page["dropped"][0]["bracket"])
        self.assertEqual(page["counts"]["partial"], 0)
        self.assertEqual(page["counts"]["partial_bracket"], 1)

    def test_a_drop_with_no_bracket_is_still_a_partial_card(self):
        page = self.page(removed=False)

        self.assertFalse(page["dropped"][0]["bracket"])
        self.assertEqual(page["counts"]["partial"], 1)
        self.assertEqual(page["counts"]["partial_bracket"], 0)


# ── the lists (#428) ─────────────────────────────────────────────────
#: The list of scan 1843's predicate offenses, as each engine wrote it:
#: the same words, three bullets.
OFFENSES = (
    "A 1996 conviction for possession, a class 3 felony;",
    "a 1997 conviction for possession, a class 4 felony; and",
    "a 1999 conviction for possession, a class 4 felony.",
)


def list_unit(engine, index, box, parsed: markup.Parsed) -> dict:
    """One engine's unit of a page, from the parse of its dialect."""
    return unit(
        engine,
        index,
        box,
        parsed.text,
        marks=[mark.as_dict() for mark in parsed.marks],
        kind=parsed.kind,
    )


def offenses_group() -> dict:
    dots = markup.parse_markdown(
        "\n".join(f"* {line}" for line in OFFENSES), kind=markup.LIST_ITEM
    )
    mistral = markup.parse_markdown("\n".join(f"•{line}" for line in OFFENSES))
    surya = markup.parse_html(
        "<p>" + "<br/>".join(f"• {line}" for line in OFFENSES) + "</p>",
        kind=markup.LIST_ITEM,
    )
    return group_of(
        list_unit("dots_mocr", 0, BODY_A_PT, dots),
        list_unit("mistral_ocr", 0, BODY_A_PT, mistral),
        list_unit("surya", 0, BODY_A_PT, surya),
    )


def items_of(answer: dict) -> list[str]:
    return [
        answer["text"][mark["start"] : mark["end"]]
        for mark in answer["marks"]
        if mark["kind"] == markup.ITEM
    ]


class TestTheList(TestCase):
    """The items of a list are a vote, and the bullet is no word."""

    def test_the_three_engines_read_one_list_alike(self):
        answer = ensemble.resolve(offenses_group())

        # The bullets were the only difference, and the parse took them
        # off: every engine reads the same text.
        self.assertEqual(answer["agreement"], ensemble.UNANIMOUS)
        self.assertEqual(answer["kind"], markup.LIST_ITEM)
        self.assertEqual(answer["list"], markup.BULLET_LIST)
        self.assertEqual(items_of(answer), list(OFFENSES))

    def test_the_fold_reads_a_bullet_as_no_word(self):
        # A document of the glue before #428 still holds the glyphs.
        self.assertEqual(
            ensemble.compare_text("•A 1996 conviction; • a 1997"),
            ensemble.compare_text("* A 1996 conviction; * a 1997"),
        )
        self.assertEqual(
            ensemble.compare_text("a rate of 3·5"), "a rate of 3·5"
        )

    def test_one_engine_alone_starts_no_item(self):
        # dots.mocr labels a headnote a list item; the others read a
        # paragraph, and a union would cut it.
        dots = markup.parse_markdown(
            "(1) the court held that the text", kind=markup.LIST_ITEM
        )
        plain = markup.parse_markdown("(1) the court held that the text")
        answer = ensemble.resolve(
            group_of(
                list_unit("dots_mocr", 0, BODY_A_PT, dots),
                list_unit("mistral_ocr", 0, BODY_A_PT, plain),
                list_unit("surya", 0, BODY_A_PT, plain),
            )
        )

        self.assertEqual(answer["kind"], markup.PARAGRAPH)
        self.assertEqual(items_of(answer), [])
        self.assertIsNone(answer["list"])

    def test_an_item_start_is_a_majority(self):
        # Two engines cut the list in two items, one reads one item.
        two = markup.parse_markdown(
            "- (a) the insured; and\n- (b) any other person",
            kind=markup.LIST_ITEM,
        )
        one = markup.parse_markdown(
            "(a) the insured; and (b) any other person",
            kind=markup.LIST_ITEM,
        )
        answer = ensemble.resolve(
            group_of(
                list_unit("dots_mocr", 0, BODY_A_PT, one),
                list_unit("mistral_ocr", 0, BODY_A_PT, two),
                list_unit("surya", 0, BODY_A_PT, two),
            )
        )

        self.assertEqual(
            items_of(answer), ["(a) the insured; and", "(b) any other person"]
        )
        # The print numbers the items, so the list is a numbered one.
        self.assertEqual(answer["list"], markup.NUMBERED_LIST)

    def test_a_group_that_goes_on_with_an_item_starts_none(self):
        rest = markup.parse_markdown(
            "grams or less of a schedule II substance", kind=markup.LIST_ITEM
        )
        answer = ensemble.resolve(
            group_of(
                list_unit("dots_mocr", 0, BODY_A_PT, rest),
                list_unit("mistral_ocr", 0, BODY_A_PT, rest),
            )
        )

        self.assertEqual(answer["kind"], markup.LIST_ITEM)
        self.assertEqual(items_of(answer), [])
        self.assertIsNone(answer["list"])

    def test_a_curator_s_text_keeps_the_items_of_its_words(self):
        answer = ensemble.resolve(offenses_group())
        text = answer["text"].replace("possession", "the possession")

        read = ensemble._human_read(answer, {"text": text})

        self.assertEqual(read["list"], markup.BULLET_LIST)
        self.assertEqual(
            [text[m["start"] : m["end"]] for m in read["marks"]],
            [
                line.replace("possession", "the possession")
                for line in OFFENSES
            ],
        )


def list_entry(group_id, kind="list_item", list_type=None, **values) -> dict:
    """A group of a page for :func:`ensemble.list_runs`."""
    start = group_id * 10
    return {
        "id": group_id,
        "section": ensemble.BODY,
        "kind": kind,
        "list": list_type,
        "start": start,
        "end": start + 8,
        **values,
    }


class TestTheListRuns(TestCase):
    """One run of list groups of a page is one list."""

    def test_the_groups_that_follow_each_other_are_one_list(self):
        runs = ensemble.list_runs(
            [
                list_entry(0, kind="paragraph"),
                list_entry(1, list_type="ul"),
                # A column cut the second item: it starts no item.
                list_entry(2),
                list_entry(3, list_type="ul"),
                list_entry(4, kind="paragraph"),
                list_entry(5, list_type="ol"),
            ]
        )

        self.assertEqual(
            runs,
            [
                {"start": 10, "end": 38, "type": "ul", "groups": [1, 2, 3]},
                {"start": 50, "end": 58, "type": "ol", "groups": [5]},
            ],
        )

    def test_a_redacted_item_goes_on_and_a_quote_edge_ends(self):
        runs = ensemble.list_runs(
            [
                list_entry(0, list_type="ul"),
                {
                    "dropped": True,
                    "section": ensemble.BODY,
                    "kind": "list_item",
                },
                list_entry(1, list_type="ul"),
                list_entry(2, list_type="ul", blockquote=True),
                list_entry(3, list_type="ol", blockquote=True),
                list_entry(4, section=ensemble.FOOTNOTES, list_type="ul"),
            ]
        )

        self.assertEqual([run["groups"] for run in runs], [[0, 1], [2], [3]])

    def test_the_page_holds_its_list_as_marks(self):
        units = []
        for index, line in enumerate(OFFENSES):
            box = (LEFT_X[0], 100 + 100 * index, LEFT_X[1], 180 + 100 * index)
            parsed = markup.parse_markdown(f"- {line}")
            units.append(list_unit("dots_mocr", index, box, parsed))
            units.append(list_unit("mistral_ocr", index, box, parsed))

        entry = build(units)

        self.assertEqual(
            [group["list"] for group in entry["groups"]], ["ul"] * 3
        )
        self.assertEqual(len(entry["lists"]), 1)
        marks = ensemble._marks(entry)
        self.assertEqual(
            [mark["kind"] for mark in marks], ["ul", "li", "li", "li"]
        )
        self.assertEqual(
            markup.serialize(
                markup.Parsed(
                    text=entry["text"],
                    marks=[
                        markup.Mark(m["start"], m["end"], m["kind"])
                        for m in marks
                    ],
                )
            ),
            "<ul>"
            + "\n\n".join(f"<li>{line}</li>" for line in OFFENSES)
            + "</ul>",
        )


class TestTheListsTheReviewFound(TestCase):
    """A list mark always holds an item, and an item a list (#428)."""

    def test_a_run_that_starts_no_item_is_no_list(self):
        # Two engines tie on a headnote: dots.mocr's label wins the kind
        # and nobody starts an item.
        self.assertEqual(
            ensemble.list_runs([list_entry(0), list_entry(1)]), []
        )

    def test_a_part_quoted_group_ends_the_list(self):
        runs = ensemble.list_runs(
            [
                list_entry(0, list_type="ul"),
                list_entry(1, list_type="ul", quote_span=[0, 4]),
                list_entry(2, list_type="ul"),
            ]
        )

        self.assertEqual([run["groups"] for run in runs], [[0], [2]])

    def test_a_footnote_list_item_loses_its_items(self):
        units = []
        for engine in ("dots_mocr", "mistral_ocr"):
            parsed = markup.parse_markdown(
                "1. Among the posts by Citizens", kind=markup.LIST_ITEM
            )
            units.append(
                list_unit(engine, 0, (LEFT_X[0], 600, LEFT_X[1], 700), parsed)
            )

        entry = build(units, zones=[FOOT_ZONE])

        (group,) = entry["groups"]
        self.assertEqual(group["section"], ensemble.FOOTNOTES)
        self.assertEqual(entry["lists"], [])
        self.assertIsNone(group["list"])
        self.assertNotIn(
            markup.ITEM, [mark["kind"] for mark in group["marks"]]
        )
        self.assertNotIn(
            markup.ITEM, [mark["kind"] for mark in ensemble._marks(entry)]
        )


class TestThePartialCoverVote(TestCase):
    """One engine's box sticking out past a redaction the others read
    it inside is the engine's geometry, not text the reader loses."""

    @staticmethod
    def reading(partial: bool, excluded: bool = True) -> dict:
        return {
            "partial": partial,
            "whole": excluded and not partial,
            "excluded": excluded,
            "reason": "redaction" if excluded else "",
            "hidden_key": "words" if excluded else "",
        }

    def test_an_engine_that_read_a_speck_votes_neither_way(self):
        """A speck under part of the box is no partial cover, and no
        whole cover either: it does not outvote the engines that read
        the place covered in part."""
        speck = {**self.reading(False), "whole": False}
        merged = {
            "dots_mocr": self.reading(True),
            "mistral_ocr": speck,
            "surya": {**speck},
        }

        self.assertTrue(ensemble._partial_cover(merged))

    def test_one_engine_out_of_three_is_no_partial_cover(self):
        merged = {
            "dots_mocr": self.reading(False),
            "mistral_ocr": self.reading(False),
            "surya": self.reading(True),
        }

        self.assertFalse(ensemble._partial_cover(merged))

    def test_two_engines_out_of_three_are_a_partial_cover(self):
        merged = {
            "dots_mocr": self.reading(True),
            "mistral_ocr": self.reading(False),
            "surya": self.reading(True),
        }

        self.assertTrue(ensemble._partial_cover(merged))

    def test_a_tie_is_a_partial_cover(self):
        merged = {
            "dots_mocr": self.reading(False),
            "mistral_ocr": self.reading(True),
        }

        self.assertTrue(ensemble._partial_cover(merged))

    def test_an_engine_that_read_nothing_there_does_not_vote(self):
        merged = {
            "dots_mocr": self.reading(False, excluded=False),
            "mistral_ocr": self.reading(False, excluded=False),
            "surya": self.reading(True),
        }

        self.assertTrue(ensemble._partial_cover(merged))

    def test_no_engine_partly_covered_is_no_partial_cover(self):
        merged = {
            "dots_mocr": self.reading(False),
            "surya": self.reading(False),
        }

        self.assertFalse(ensemble._partial_cover(merged))


# ── a redacted block that runs on (#718) ─────────────────────────────
#: The verdict of a unit under a headnote box.
REDACTED = {
    "reason": "redaction",
    "rect_type": "headnote",
    "redaction_id": 7,
    "fill": "black",
}
#: The two columns of a page of print, in points.
COLUMN_X = {"L": (36, 288), "R": (324, 576)}


def column_block(index, column, top, bottom, text, exclusion=None) -> dict:
    """One unit in one column of a two-column page."""
    x0, x1 = COLUMN_X[column]
    return unit(
        "dots_mocr",
        index,
        (x0, top, x1, bottom),
        text,
        exclusion,
        1.0 if exclusion else 0.0,
    )


class TestTheRunOnWords(TestCase):
    def test_a_block_that_goes_on_starts_in_lower_case(self):
        for text, expected in (
            ("tion without argument.", True),
            ("  store, alleging injury.", True),
            ("The court held.", False),
            ("2. Appeal and Error", False),
            ("(b) the second", False),
            ("", False),
        ):
            with self.subTest(text=text):
                self.assertEqual(ensemble.opens_low(text), expected)

    def test_a_block_that_goes_on_stops_inside_a_sentence(self):
        for text, expected in (
            ("because the zone was related to pub-", True),
            ("against the operator of a retail", True),
            ("the parties, the court, ", True),
            ("in the ordinary course\u2014", True),
            ("The court affirmed.", False),
            ("485 S.W.2d 752, 757 (1972)", False),
            ("See 17 U.S.C.A. § 107", False),
            ('the "plain error"', False),
            ("", False),
        ):
            with self.subTest(text=text):
                self.assertEqual(ensemble.ends_open(text), expected)


class TestTheRunOn(TestCase):
    """A block that runs across a column or a page break with a
    redaction on one side only marks the kept side."""

    def run_ons(self, *pages, zones=()):
        """Build the pages of one opinion and mark their run-ons."""
        entries, flows = [], []
        for number, units_of_page in enumerate(pages):
            flows.append([])
            entries.append(
                ensemble.build_page(
                    {"dots_mocr": engine_page(list(units_of_page), zones)},
                    number,
                    None,
                    flows[-1],
                )
            )
        return entries, ensemble.mark_run_ons(flows)

    def marked(self, entry) -> list[str]:
        return [g["text"] for g in entry["groups"] if g["run_on"]]

    def test_a_redacted_block_that_goes_on_in_the_next_column(self):
        """The headnote box stops at the foot of the left column, and
        the rest of the headnote is in the text."""
        (page,), count = self.run_ons(
            [
                column_block(0, "L", 100, 300, "The caption."),
                column_block(
                    1, "L", 320, 700, "Zone was related to pub-", REDACTED
                ),
                column_block(2, "R", 100, 300, "lic park, the court held."),
                column_block(3, "R", 320, 700, "The opinion begins."),
            ]
        )

        self.assertEqual(count, 1)
        self.assertEqual(self.marked(page), ["lic park, the court held."])
        self.assertNotIn("related", json.dumps(page))

    def test_a_column_of_one_block_is_still_a_column(self):
        """A page with one block in a column gets no column from the
        placing, so the break is read off the boxes."""
        tail = ("Zone was related to pub-", REDACTED)
        head = ("lic park, the court held.",)
        for name, units in (
            (
                "one block each side",
                [
                    column_block(0, "L", 100, 700, *tail),
                    column_block(1, "R", 100, 700, *head),
                ],
            ),
            (
                "one block on the left",
                [
                    column_block(0, "L", 100, 700, *tail),
                    column_block(1, "R", 100, 300, *head),
                    column_block(2, "R", 320, 700, "The opinion begins."),
                ],
            ),
            (
                "one block on the right",
                [
                    column_block(0, "L", 100, 300, "The caption."),
                    column_block(1, "L", 320, 700, *tail),
                    column_block(2, "R", 100, 700, *head),
                ],
            ),
        ):
            with self.subTest(name):
                (page,), count = self.run_ons(units)

                self.assertEqual(count, 1)
                self.assertEqual(self.marked(page), [head[0]])

    def test_a_page_of_one_column_has_no_column_break(self):
        """Two blocks one under the other are one column, whatever
        their widths: the lower one starts under the foot of the upper."""
        (page,), count = self.run_ons(
            [
                column_block(
                    0, "L", 100, 300, "Zone was related to pub-", REDACTED
                ),
                column_block(1, "R", 320, 700, "lic park, the court held."),
            ]
        )

        self.assertEqual(count, 0)
        self.assertEqual(self.marked(page), [])

    def test_the_last_block_of_a_column_page_meets_the_next_page(self):
        """The page break is read from the foot of the right column,
        not from the block lowest in the order of height."""
        pages, count = self.run_ons(
            [
                column_block(0, "L", 100, 720, "The court held."),
                column_block(
                    1, "R", 100, 700, "Zone was related to pub-", REDACTED
                ),
            ],
            [
                column_block(0, "L", 100, 300, "lic park, the court held."),
                column_block(1, "L", 320, 700, "The opinion goes on."),
                column_block(2, "R", 100, 300, "It goes on here."),
                column_block(3, "R", 320, 700, "And here."),
            ],
        )

        self.assertEqual(count, 1)
        self.assertEqual(self.marked(pages[1]), ["lic park, the court held."])

    def test_a_redacted_block_that_started_in_the_column_before(self):
        """The other direction: the box starts at the top of the right
        column, and the start of the block is in the text."""
        (page,), count = self.run_ons(
            [
                column_block(0, "L", 100, 300, "The caption."),
                column_block(1, "L", 320, 700, "Customer brought action"),
                column_block(
                    2, "R", 100, 300, "against the store. Affirmed.", REDACTED
                ),
                column_block(3, "R", 320, 700, "The opinion begins."),
            ]
        )

        self.assertEqual(count, 1)
        self.assertEqual(self.marked(page), ["Customer brought action"])

    def test_a_redacted_block_that_goes_on_on_the_next_page(self):
        first, second = (
            [
                column_block(0, "L", 100, 700, "The caption."),
                column_block(
                    1, "R", 100, 700, "Statute in effect at the", REDACTED
                ),
            ],
            [
                column_block(0, "L", 100, 300, "time of the offense."),
                column_block(1, "L", 320, 700, "The opinion begins."),
                column_block(2, "R", 100, 700, "It goes on here."),
            ],
        )

        (one, two), count = self.run_ons(first, second)

        self.assertEqual(count, 1)
        self.assertEqual(self.marked(one), [])
        self.assertEqual(self.marked(two), ["time of the offense."])

    def test_a_headnote_that_ends_with_its_column_marks_nothing(self):
        """The daily shape: the last headnote ends in a full stop at
        the foot of the column, and the court's text starts the next."""
        (page,), count = self.run_ons(
            [
                column_block(0, "L", 100, 300, "The caption."),
                column_block(
                    1, "L", 320, 700, "The court affirmed.", REDACTED
                ),
                column_block(2, "R", 100, 300, "appeal from the circuit."),
                column_block(3, "R", 320, 700, "The opinion begins."),
            ]
        )

        self.assertEqual(count, 0)
        self.assertEqual(self.marked(page), [])

    def test_a_block_that_starts_with_a_capital_marks_nothing(self):
        (page,), count = self.run_ons(
            [
                column_block(0, "L", 100, 300, "The caption."),
                column_block(
                    1, "L", 320, 700, "Original Proceeding", REDACTED
                ),
                column_block(2, "R", 100, 300, "Judge Smith, for the court."),
                column_block(3, "R", 320, 700, "The opinion begins."),
            ]
        )

        self.assertEqual(count, 0)

    def test_two_parts_under_a_redaction_mark_nothing(self):
        (page,), count = self.run_ons(
            [
                column_block(0, "L", 100, 300, "The caption."),
                column_block(
                    1, "L", 320, 700, "Zone was related to pub-", REDACTED
                ),
                column_block(2, "R", 100, 300, "lic park.", REDACTED),
                column_block(3, "R", 320, 700, "The opinion begins."),
            ]
        )

        self.assertEqual(count, 0)

    def test_the_court_s_own_text_across_a_column_marks_nothing(self):
        (page,), count = self.run_ons(
            [
                column_block(0, "L", 100, 300, "The caption."),
                column_block(1, "L", 320, 700, "The court held that the"),
                column_block(2, "R", 100, 300, "statute applies."),
                column_block(3, "R", 320, 700, "It goes on here."),
            ]
        )

        self.assertEqual(count, 0)

    def test_a_footnote_under_the_block_does_not_part_the_two(self):
        """The footnote at the foot of the column is another flow: the
        redacted block is still the last of the body there, and the
        footnote is never the block that goes on."""
        zone = [30, 600, 300, 720]
        (page,), count = self.run_ons(
            [
                column_block(0, "L", 100, 300, "The caption."),
                column_block(
                    1, "L", 320, 580, "Zone was related to pub-", REDACTED
                ),
                column_block(4, "L", 610, 700, "1. We heard argument by"),
                column_block(2, "R", 100, 300, "lic park, the court held."),
                column_block(3, "R", 320, 700, "The opinion begins."),
            ],
            zones=[zone],
        )

        self.assertEqual(count, 1)
        self.assertEqual(self.marked(page), ["lic park, the court held."])

    def test_the_neighbour_s_headnote_is_not_this_opinion_s(self):
        """The last page of an opinion has balanced columns: the next
        opinion's headnote is at the foot of the left one, under its
        box and the mask, and this opinion's text goes on at the top of
        the right one."""
        theirs = {**REDACTED, "outside": True}
        (page,), count = self.run_ons(
            [
                column_block(0, "L", 100, 300, "The court finds that the"),
                column_block(
                    1, "L", 320, 700, "Background: owners brought", theirs
                ),
                column_block(2, "R", 100, 300, "identifications were good."),
                column_block(3, "R", 320, 700, "All concur."),
            ]
        )

        self.assertEqual(count, 0)
        self.assertEqual(self.marked(page), [])

    def test_the_running_head_of_the_next_page_is_stepped_over(self):
        head = {**REDACTED, "rect_type": "PAGE_HEADER"}
        first, second = (
            [
                column_block(0, "L", 100, 700, "The caption."),
                column_block(
                    1, "R", 100, 700, "Statute in effect at the", REDACTED
                ),
            ],
            [
                unit(
                    "dots_mocr", 0, (200, 20, 400, 45), "SMITH v. JONES", head
                ),
                column_block(1, "L", 100, 300, "time of the offense."),
                column_block(2, "L", 320, 700, "The opinion begins."),
                column_block(3, "R", 100, 700, "It goes on here."),
            ],
        )

        (_, two), count = self.run_ons(first, second)

        self.assertEqual(count, 1)
        self.assertEqual(self.marked(two), ["time of the offense."])

    def test_a_redaction_over_no_word_is_stepped_over(self):
        """A key symbol under its box holds no sentence."""
        (page,), count = self.run_ons(
            [
                column_block(0, "L", 100, 300, "The caption."),
                column_block(1, "L", 320, 600, "The court held that the"),
                column_block(4, "L", 620, 700, "", REDACTED),
                column_block(2, "R", 100, 300, "statute applies."),
                column_block(3, "R", 320, 700, "It goes on here."),
            ]
        )

        self.assertEqual(count, 0)

    def test_the_words_under_a_margin_box_are_no_block(self):
        """A margin box whites out the paper beside the print. An
        engine that reads words in an empty half column under one has
        read no block of the text."""
        margin = {**REDACTED, "rect_type": "margin", "fill": "white"}
        (page,), count = self.run_ons(
            [
                column_block(0, "L", 100, 300, "The court finds that the"),
                column_block(1, "L", 320, 700, "totality of the", margin),
                column_block(2, "R", 100, 300, "circumstances are clear."),
                column_block(3, "R", 320, 700, "All concur."),
            ]
        )

        self.assertEqual(count, 0)

    def test_every_group_says_whether_it_runs_on(self):
        page = ensemble.build_page(
            {
                "dots_mocr": engine_page(
                    [column_block(0, "L", 100, 300, "The caption.")]
                )
            },
            0,
        )

        self.assertEqual([g["run_on"] for g in page["groups"]], [False])
        self.assertEqual(page["counts"]["run_on"], 0)


class TestTheRunOnOfAnOpinion(EnsembleTestCase):
    def documents_of(self, version) -> dict:
        """The engine documents of the fixture, with a headnote box
        that stops at the foot of the first page."""
        self.redact(1, BODY_B_PT)
        opinion = self.glue()
        documents = ensemble.load_documents(opinion)
        for document in documents.values():
            document["schema_version"] = version
            for unit_of_page in document["pages"][0]["units"]:
                if unit_of_page["text"].startswith("body B"):
                    unit_of_page["text"] = "the statute in effect at the"
            for unit_of_page in document["pages"][1]["units"]:
                if unit_of_page["text"].startswith("body A"):
                    unit_of_page["text"] = "time of the offense."
        return documents

    def test_the_document_counts_the_run_on_on_its_page(self):
        documents = self.documents_of(opinion_ocr.SCHEMA_VERSION)

        document = ensemble.build_document(self.opinion, documents)

        self.assertEqual(
            [page["counts"]["run_on"] for page in document["pages"]][:2],
            [0, 1],
        )
        self.assertEqual(document["counts"]["run_on"], 1)
        marked = [g for g in document["pages"][1]["groups"] if g["run_on"]]
        self.assertEqual([g["text"] for g in marked], ["time of the offense."])

    def test_a_document_of_the_glue_before_is_not_read(self):
        """It cannot tell the neighbour's headnote from this opinion's,
        so it waits for the glue."""
        documents = self.documents_of(ensemble.RUN_ON_GLUE - 1)

        document = ensemble.build_document(self.opinion, documents)

        self.assertEqual(document["counts"]["run_on"], 0)


class TestTheRunOnCard(TestTheFindings):
    def test_a_run_on_is_its_own_card(self):
        cards = self.rebuild(run_on=2)

        self.assertEqual(
            [c.check_name for c in cards], [OpinionCheck.REDACTION_RUN_ON]
        )
        self.assertEqual(cards[0].severity, Issue.Severity.WARNING)
        self.assertIn("2 block(s)", cards[0].message)
        self.assertIn(
            OpinionCheck.REDACTION_RUN_ON, DISMISSABLE_OPINION_CHECKS
        )

    def test_no_run_on_is_no_card(self):
        self.assertEqual(self.rebuild(run_on=0), [])
