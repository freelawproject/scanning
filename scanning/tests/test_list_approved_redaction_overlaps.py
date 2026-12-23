"""Tests for ``list_approved_redaction_overlaps`` (#723).

The blocks of an approved text a redaction of its page reaches into:
the measure over a document and the rects alone, and the command over
the rows.
"""

import csv
import tempfile
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from scanning import ensemble, review_states
from scanning.factories import OpinionFactory, ScanFactory
from scanning.management.commands.list_approved_redaction_overlaps import (
    FULL,
    GROUP,
    PARTIAL,
    RECOVERED,
    SMALL,
    UNITS,
    overlapped_blocks,
)
from scanning.models import (
    ApplyRun,
    OpinionReviewStatus,
    Redaction,
)
from scanning.tests.test_views import ScanningTestCase

#: One block of a page, 252 points wide and 92 high.
BOX = [36.0, 108.0, 288.0, 200.0]


def rect(x0, y0, x1, y1, **fields):
    """One redaction in points, in the shape ``visible_by_page`` gives."""
    values = {
        "id": 7,
        "x0": x0,
        "y0": y0,
        "x1": x1,
        "y1": y1,
        "fill": Redaction.Fill.BLACK,
        "rect_type": "headnote",
        "origin": Redaction.Origin.COMPUTED,
    }
    values.update(fields)
    return values


def document(*groups, page_index=0):
    """An ensemble document of one page with these groups."""
    return {
        "apply_run": "a1",
        "pages": [
            {
                "page_in_opinion": 0,
                "page_index": page_index,
                "pdf_page": page_index + 1,
                "groups": list(groups),
            }
        ],
    }


def group(text="The court held.", box=BOX, **fields):
    """One kept group of a page."""
    values = {
        "id": 0,
        "section": "body",
        "box_pt": box,
        "text": text,
        "human": None,
    }
    values.update(fields)
    return values


def engine_document(*units):
    """One engine's document of one page: ``(box, exclusion)`` per unit,
    or ``(box, exclusion, the other fields)``, numbered from 0."""
    return {
        "pages": [
            {
                "page_in_opinion": 0,
                "units": [
                    {
                        "id": index,
                        "box_pt": unit[0],
                        "exclusion": unit[1],
                        "text": "The court held.",
                        **(unit[2] if len(unit) > 2 else {}),
                    }
                    for index, unit in enumerate(units)
                ],
            }
        ]
    }


#: The top and the bottom half of :data:`BOX`, and a box over the top.
TOP = [36.0, 108.0, 288.0, 150.0]
BOTTOM = [36.0, 158.0, 288.0, 200.0]
TAKEN = {"reason": "redaction", "rect_type": "headnote"}


class TestTheUnits(ScanningTestCase):
    """The box of a group holds the units a redaction took too, so a
    block is measured at the units its text was read from."""

    def setUp(self):
        self.over_top = [rect(30, 100, 300, 152)]
        self.doc = document(
            group(
                source="dots_mocr",
                engines={
                    "dots_mocr": {"ids": [0, 1]},
                    "surya": {"ids": [0]},
                },
            )
        )

    def blocks(self, engines, doc=None, rects=None):
        return list(
            overlapped_blocks(
                doc or self.doc, {0: rects or self.over_top}, engines
            )
        )

    def test_the_group_box_alone_lists_the_block(self):
        blocks = list(overlapped_blocks(self.doc, {0: self.over_top}))

        self.assertEqual(blocks[0]["measure"], GROUP)

    def test_a_box_over_a_unit_the_verdict_took_is_not_listed(self):
        engines = {
            "dots_mocr": engine_document((TOP, TAKEN), (BOTTOM, None)),
            "surya": engine_document((BOX, {"reason": "outside"})),
        }

        self.assertEqual(self.blocks(engines), [])

    def test_a_box_over_a_kept_unit_is_listed(self):
        engines = {
            "dots_mocr": engine_document((TOP, None), (BOTTOM, None)),
            "surya": engine_document((BOX, None)),
        }

        blocks = self.blocks(engines)

        self.assertEqual(blocks[0]["measure"], UNITS)
        self.assertEqual(blocks[0]["effect"], FULL)

    def test_the_reading_engine_is_the_one_measured(self):
        # Surya read the place as one unit and kept it; the text is
        # dots.mocr's, whose unit under the box was taken.
        engines = {
            "dots_mocr": engine_document((TOP, TAKEN), (BOTTOM, None)),
            "surya": engine_document((BOX, None)),
        }

        self.assertEqual(self.blocks(engines), [])

    def test_a_persons_text_is_measured_at_its_base_engine(self):
        doc = document(
            group(
                source="human",
                base="surya",
                human={"edit_id": 3},
                engines={
                    "dots_mocr": {"ids": [0, 1]},
                    "surya": {"ids": [0]},
                },
            )
        )
        engines = {
            "dots_mocr": engine_document((TOP, TAKEN), (BOTTOM, None)),
            "surya": engine_document((BOX, None)),
        }

        self.assertEqual(len(self.blocks(engines, doc)), 1)

    def test_a_unit_of_another_group_is_not_measured(self):
        doc = document(
            group(source="dots_mocr", engines={"dots_mocr": {"ids": [1]}})
        )
        engines = {"dots_mocr": engine_document((TOP, None), (BOTTOM, None))}

        self.assertEqual(self.blocks(engines, doc), [])

    def test_a_reading_engine_with_no_document_falls_to_the_others(self):
        engines = {"surya": engine_document((BOX, None))}

        self.assertEqual(len(self.blocks(engines)), 1)


class TestTheBracketToken(ScanningTestCase):
    """A drawn box of the size and the place of a bracket is left out
    only when the unit lost a bracket token to it, the glue's rule."""

    def setUp(self):
        self.doc = document(
            group(source="dots_mocr", engines={"dots_mocr": {"ids": [0]}})
        )
        self.drawn = [rect(38, 110, 62, 122, rect_type=Redaction.MANUAL_TYPE)]

    def blocks(self, fields):
        engines = {"dots_mocr": engine_document((BOX, None, fields))}
        return list(overlapped_blocks(self.doc, {0: self.drawn}, engines))

    def test_the_box_of_a_token_the_unit_lost_is_not_measured(self):
        self.assertEqual(self.blocks({"removed": ["[1]"]}), [])

    def test_a_box_over_a_unit_that_lost_no_token_is_measured(self):
        blocks = self.blocks({})

        self.assertEqual(blocks[0]["rect_type"], "manual")
        self.assertEqual(blocks[0]["effect"], SMALL)

    def test_the_group_box_measures_every_drawn_box(self):
        blocks = list(overlapped_blocks(self.doc, {0: self.drawn}))

        self.assertEqual(blocks[0]["measure"], GROUP)

    def test_a_model_bracket_box_is_never_measured(self):
        model = [rect(36, 108, 60, 120, rect_type="HEADNOTE_BRACKET")]

        self.assertEqual(list(overlapped_blocks(self.doc, {0: model})), [])


class TestTheRecoveredUnit(ScanningTestCase):
    """The ensemble keeps what a box did not hide of a unit it covers
    in part, so such a unit is measured when its group was uncovered,
    and listed when its share grew."""

    #: The box at the build: the top 30% of the core of :data:`BOX`.
    AT_BUILD = rect(30, 100, 300, 136.8)

    def blocks(self, rects, uncovered=1, share=0.3):
        doc = document(
            group(
                source="dots_mocr",
                engines={"dots_mocr": {"ids": [0], "uncovered": uncovered}},
            )
        )
        engines = {
            "dots_mocr": engine_document((BOX, TAKEN, {"share": share}))
        }
        return list(overlapped_blocks(doc, {0: rects}, engines))

    def test_the_box_of_the_build_is_no_news(self):
        self.assertEqual(self.blocks([self.AT_BUILD]), [])

    def test_a_share_that_grew_is_listed(self):
        more = rect(30, 150, 300, 180, id=8)

        blocks = self.blocks([self.AT_BUILD, more])

        self.assertEqual(blocks[0]["measure"], RECOVERED)
        self.assertGreater(blocks[0]["share"], 0.3)

    def test_a_group_nothing_was_uncovered_in_leaves_the_unit_out(self):
        more = rect(30, 150, 300, 180, id=8)

        self.assertEqual(self.blocks([self.AT_BUILD, more], uncovered=0), [])

    def test_a_unit_a_box_took_whole_is_left_out(self):
        whole = rect(30, 100, 300, 210)

        self.assertEqual(self.blocks([whole], share=1.0), [])

    def test_a_white_box_counts_as_the_glue_counted_it(self):
        white = rect(30, 150, 300, 180, id=8, fill=Redaction.Fill.WHITE)

        self.assertEqual(len(self.blocks([self.AT_BUILD, white])), 1)


class TestTheMeasure(ScanningTestCase):
    def blocks(self, rects, doc=None, **options):
        return list(
            overlapped_blocks(doc or document(group()), {0: rects}, **options)
        )

    def test_a_block_no_box_reaches_into_is_not_listed(self):
        self.assertEqual(self.blocks([rect(300, 108, 500, 200)]), [])

    def test_a_box_over_the_whole_block_is_full(self):
        blocks = self.blocks([rect(30, 100, 300, 210)])

        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["effect"], FULL)
        self.assertEqual(blocks[0]["share"], 1.0)
        self.assertEqual(blocks[0]["redaction"], 7)
        self.assertEqual(blocks[0]["rect_type"], "headnote")
        self.assertEqual(blocks[0]["pdf_page"], 1)

    def test_a_block_holds_no_text_unless_asked(self):
        box = [rect(30, 100, 300, 210)]

        self.assertNotIn("text", self.blocks(box)[0])
        self.assertEqual(
            self.blocks(box, with_text=True)[0]["text"], "The court held."
        )

    def test_a_box_over_half_the_block_is_partial(self):
        blocks = self.blocks([rect(30, 100, 300, 154)])

        self.assertEqual(blocks[0]["effect"], PARTIAL)

    def test_a_box_over_a_strip_of_the_block_is_small(self):
        blocks = self.blocks([rect(30, 100, 300, 116)])

        self.assertEqual(blocks[0]["effect"], SMALL)
        self.assertLess(blocks[0]["share"], 0.1)

    def test_the_least_share_leaves_a_smaller_one_out(self):
        strip = [rect(30, 100, 300, 116)]

        self.assertEqual(self.blocks(strip, min_share=0.1), [])
        self.assertEqual(
            len(self.blocks([rect(30, 100, 300, 154)], min_share=0.1)), 1
        )

    def test_a_white_box_counts_only_when_asked(self):
        white = [rect(30, 100, 300, 210, fill=Redaction.Fill.WHITE)]

        self.assertEqual(self.blocks(white), [])
        self.assertEqual(self.blocks(white, white=True)[0]["fill"], "white")

    def test_a_drawn_box_larger_than_a_bracket_is_measured(self):
        drawn = rect(36, 108, 288, 154, rect_type=Redaction.MANUAL_TYPE)

        self.assertEqual(self.blocks([drawn])[0]["rect_type"], "manual")

    def test_a_picture_is_no_block_of_the_text(self):
        doc = document(group(text=""))

        self.assertEqual(self.blocks([rect(30, 100, 300, 210)], doc), [])

    def test_a_block_with_no_box_is_passed_over(self):
        doc = document(group(box=None))

        self.assertEqual(self.blocks([rect(30, 100, 300, 210)], doc), [])

    def test_a_block_a_person_wrote_says_so(self):
        doc = document(group(human={"edit_id": 3}))

        self.assertTrue(
            self.blocks([rect(30, 100, 300, 210)], doc)[0]["human"]
        )

    def test_the_text_is_an_excerpt_on_one_line(self):
        doc = document(group(text="The court\nheld " + "that " * 30))

        text = self.blocks([rect(30, 100, 300, 210)], doc, with_text=True)[0][
            "text"
        ]

        self.assertEqual(len(text), 60)
        self.assertNotIn("\n", text)

    def test_the_rects_of_another_page_are_not_read(self):
        blocks = list(
            overlapped_blocks(
                document(group()), {1: [rect(30, 100, 300, 210)]}
            )
        )

        self.assertEqual(blocks, [])


class TestTheCommand(ScanningTestCase):
    def setUp(self):
        self.scan = ScanFactory()
        self.run = ApplyRun.objects.create(
            scan=self.scan,
            number=1,
            page_map={
                "pages": [{"source": {"kind": "original", "pdf_page": 1}}]
            },
        )
        self.opinion = OpinionFactory(
            scan=self.scan,
            apply_run=self.run,
            status=OpinionReviewStatus.TEXT_REVIEW_DONE,
        )
        self.redaction = Redaction.objects.create(
            scan=self.scan,
            origin=Redaction.Origin.COMPUTED,
            rect_type="headnote",
            fill=Redaction.Fill.BLACK,
            x0=30.0,
            y0=100.0,
            x1=300.0,
            y1=210.0,
            source_page=1,
            source_fingerprint=self.scan.source_fingerprint,
            page_index=0,
        )

    def call(self, *args, doc=None, run="standing", engines=None):
        """Run the command over a document of one block under the box.

        :param engines: The engine documents, or None for a read of
            them that fails.
        """
        out, err = StringIO(), StringIO()
        loaded = (
            {"return_value": engines}
            if engines is not None
            else {"side_effect": ensemble.TransientFault("no engine read")}
        )
        with (
            patch.object(ensemble, "load_documents", **loaded) as load,
            patch.object(
                ensemble,
                "read_document",
                return_value=doc or document(group()),
            ) as read,
            patch.object(
                review_states,
                "final_run",
                return_value=self.run if run == "standing" else run,
            ),
        ):
            call_command(
                "list_approved_redaction_overlaps",
                *args,
                stdout=out,
                stderr=err,
            )
        self.read, self.load = read, load
        return out.getvalue(), err.getvalue()

    def test_an_overlapped_block_is_a_line(self):
        out, _err = self.call(str(self.scan.pk))

        line = out.splitlines()[0].split("\t")
        self.assertEqual(line[0], str(self.scan.pk))
        self.assertEqual(line[1], str(self.opinion.pk))
        self.assertIn(FULL, line)
        self.assertIn(str(self.redaction.pk), line)
        self.assertIn("1 block(s) in 1 of 1 approved opinion(s)", out)

    def test_a_block_is_measured_at_the_units_of_its_text(self):
        doc = document(
            group(source="dots_mocr", engines={"dots_mocr": {"ids": [0, 1]}})
        )
        Redaction.objects.filter(pk=self.redaction.pk).update(y1=152.0)
        taken = {"dots_mocr": engine_document((TOP, TAKEN), (BOTTOM, None))}
        kept = {"dots_mocr": engine_document((TOP, None), (BOTTOM, None))}

        out, _err = self.call("--all", doc=doc, engines=taken)
        self.assertIn("0 block(s)", out)

        out, _err = self.call("--all", doc=doc, engines=kept)
        self.assertIn("1 block(s)", out)
        self.assertIn(UNITS, out.splitlines()[0].split("\t"))

    def test_engine_documents_that_do_not_load_leave_the_group_measure(self):
        out, err = self.call("--all")

        self.assertIn(GROUP, out.splitlines()[0].split("\t"))
        self.assertIn("no engine read", err)

    def test_no_engine_document_is_read_when_no_box_reaches_a_block(self):
        Redaction.objects.filter(pk=self.redaction.pk).delete()

        self.call("--all")

        self.assertEqual(self.load.call_count, 0)

    def test_a_line_holds_no_text_unless_asked(self):
        out, _err = self.call("--all")
        self.assertNotIn("The court held.", out)

        out, _err = self.call("--all", "--text")
        self.assertEqual(
            out.splitlines()[0].split("\t")[-1], "The court held."
        )

    def test_the_csv_has_the_text_column_only_when_asked(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "overlaps.csv"

            self.call("--all", "--csv", str(path))
            plain = path.read_text()
            self.call("--all", "--text", "--csv", str(path))
            asked = path.read_text()

        self.assertNotIn("text", plain.splitlines()[0].split(","))
        self.assertNotIn("The court held.", plain)
        self.assertIn("The court held.", asked)

    def test_an_opinion_not_approved_is_not_read(self):
        OpinionFactory(
            scan=self.scan,
            apply_run=self.run,
            status=OpinionReviewStatus.READY_FOR_TEXT_REVIEW,
        )

        out, _err = self.call(str(self.scan.pk))

        self.assertEqual(self.read.call_count, 1)
        self.assertIn("of 1 approved opinion(s)", out)

    def test_a_withdrawn_redaction_is_not_measured(self):
        Redaction.objects.filter(pk=self.redaction.pk).delete()
        Redaction.objects.create(
            scan=self.scan,
            origin=Redaction.Origin.HUMAN,
            kind=Redaction.Kind.ADD,
            rect_type=Redaction.MANUAL_TYPE,
            fill=Redaction.Fill.BLACK,
            x0=30.0,
            y0=100.0,
            x1=300.0,
            y1=210.0,
            source_page=1,
            source_fingerprint=self.scan.source_fingerprint,
            page_index=0,
            withdrawn_at=timezone.now(),
        )

        out, _err = self.call(str(self.scan.pk))

        self.assertIn("0 block(s) in 0 of 1 approved opinion(s)", out)

    def test_an_opinion_of_another_run_is_skipped(self):
        other = ApplyRun.objects.create(
            scan=self.scan,
            number=2,
            page_map={
                "pages": [{"source": {"kind": "original", "pdf_page": 1}}]
            },
        )

        out, _err = self.call(str(self.scan.pk), run=other)

        self.assertEqual(self.read.call_count, 0)
        self.assertIn("1 skipped", out)

    def test_a_document_of_another_run_is_skipped(self):
        """The creation moves an approved row to the new run and keeps
        its document, whose pages are the old run's."""
        old = document(group())
        old["apply_run"] = "a0"

        out, _err = self.call(str(self.scan.pk), doc=old)

        self.assertEqual(self.read.call_count, 1)
        self.assertIn("0 block(s)", out)
        self.assertIn("1 skipped", out)

    def test_the_least_share_holds_for_the_group_measure(self):
        Redaction.objects.filter(pk=self.redaction.pk).update(y1=116.0)

        out, _err = self.call("--all", "--min-share", "0.1")
        self.assertIn("0 block(s)", out)

        out, _err = self.call("--all")
        self.assertIn("1 block(s)", out)

    def test_a_volume_with_no_corrected_volume_is_skipped(self):
        out, _err = self.call(str(self.scan.pk), run=None)

        self.assertEqual(self.read.call_count, 0)
        self.assertIn("1 skipped", out)

    def test_a_document_that_does_not_load_is_reported(self):
        out, err = StringIO(), StringIO()
        with (
            patch.object(
                ensemble,
                "read_document",
                side_effect=ensemble.TransientFault("the read failed"),
            ),
            patch.object(review_states, "final_run", return_value=self.run),
        ):
            call_command(
                "list_approved_redaction_overlaps",
                "--all",
                stdout=out,
                stderr=err,
            )

        self.assertIn("the read failed", err.getvalue())
        self.assertIn("1 not read", out.getvalue())

    def test_the_csv_holds_the_lines_and_the_output_the_totals(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "overlaps.csv"

            out, _err = self.call("--all", "--csv", str(path))

            with path.open(newline="") as handle:
                rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["opinion"], str(self.opinion.pk))
        self.assertEqual(rows[0]["effect"], FULL)
        self.assertEqual(len(out.splitlines()), 1)

    def test_it_writes_no_row(self):
        before = self.opinion.date_modified

        self.call("--all")

        self.opinion.refresh_from_db()
        self.assertEqual(self.opinion.date_modified, before)
        self.assertEqual(
            self.opinion.status, OpinionReviewStatus.TEXT_REVIEW_DONE
        )

    def test_the_scans_or_all_and_not_both(self):
        with self.assertRaises(CommandError):
            self.call()
        with self.assertRaises(CommandError):
            self.call(str(self.scan.pk), "--all")

    def test_an_unknown_scan_is_refused(self):
        with self.assertRaises(CommandError):
            self.call("999999")

    def test_a_least_share_that_is_no_share_is_refused(self):
        with self.assertRaises(CommandError):
            self.call("--all", "--min-share", "2")
