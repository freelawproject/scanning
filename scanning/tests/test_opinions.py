"""Tests for the creation of the ``Opinion`` rows (issue #336, part 1).

Four groups:

- the printed span and the key (``opinions.printed_span``,
  ``opinions.keyed``);
- the write (``opinions.create_rows``): the first run, the second run,
  and the two stale cards;
- the worker (``opinions.run``): where it parks the scan;
- the approval and the daemon: the queue and the dispatch;
- the promotion to the text review (#365);
- the deletion of the glues of the old revisions (#452).
"""

from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from scanning import apply, opinions, review_states, s3_sync
from scanning.factories import (
    OpinionBoundaryFactory,
    OpinionFactory,
    OpinionFindingFactory,
    ScanFactory,
)
from scanning.management.commands.process_next_scan import Command
from scanning.models import (
    ApplyRun,
    Issue,
    Opinion,
    OpinionBoundary,
    OpinionCheck,
    OpinionFindingDismissal,
    OpinionReviewStatus,
    QueuedAction,
    Scan,
    Status,
)
from scanning.tests.test_findings import make_detection, make_redaction
from scanning.tests.test_views import ScanningTestCase


def printed_document(*pages) -> dict:
    """Build a printed-page map from ``(printed, type)`` pairs.

    One entry per physical page, in order; ``None`` for a page with no
    number.

    :param pages: The pairs, or None.
    :returns: The document ``apply.load_printed_pages`` returns.
    """
    entries = []
    for index, page in enumerate(pages):
        printed, kind = page if page else (None, None)
        entries.append(
            {"final_page": index + 1, "printed": printed, "type": kind}
        )
    return {"pages": entries}


def make_run(scan, number: int = 1) -> ApplyRun:
    """Create a bare apply run for the rows to point at.

    :param scan: The scan.
    :param number: The run's number.
    :returns: The run.
    """
    return ApplyRun.objects.create(
        scan=scan,
        number=number,
        source_fingerprint=scan.source_fingerprint or "",
    )


def make_boundary(scan, run, start: int, end: int, y: float = 100.0, **kw):
    """Create a computed boundary over the pages ``start`` to ``end``.

    :param scan: The scan.
    :param run: The apply run the boundary is measured in.
    :param start: The 0-based start page.
    :param end: The 0-based end page.
    :param y: The start anchor's y, for the reading order.
    :param kw: Extra factory fields.
    :returns: The row.
    """
    fields = {
        "scan": scan,
        "apply_run": run,
        "start_page_index": start,
        "start_source_page": start + 1,
        "start_y": y,
        "end_page_index": end,
        "end_source_page": end + 1,
        "source_fingerprint": scan.source_fingerprint or "",
    }
    fields.update(kw)
    return OpinionBoundaryFactory(**fields)


class TestPrintedSpan(TestCase):
    """The span the key and the data are read from."""

    def _row(self, start, end):
        return OpinionBoundaryFactory.build(
            start_page_index=start, end_page_index=end
        )

    def test_a_numbered_start_and_end(self):
        lookup = {0: (500, None), 1: (501, None), 2: (502, None)}

        self.assertEqual(
            opinions.printed_span(self._row(0, 2), lookup), (500, 502)
        )

    def test_a_start_page_with_no_number_raises(self):
        lookup = {1: (501, None)}

        with self.assertRaises(opinions.PrintedNumberError) as ctx:
            opinions.printed_span(self._row(0, 1), lookup)
        self.assertIn("Page 1 of the corrected volume", str(ctx.exception))

    def test_a_blank_last_leaf_is_legal(self):
        """The last printed page is read off the last numbered page."""
        lookup = {0: (500, None), 1: (501, None)}

        self.assertEqual(
            opinions.printed_span(self._row(0, 3), lookup), (500, 501)
        )

    def test_a_range_start_page_gives_its_end(self):
        lookup = {0: (677, 685), 1: (686, None)}

        self.assertEqual(
            opinions.printed_span(self._row(0, 1), lookup), (685, 686)
        )

    def test_a_range_end_page_gives_its_start(self):
        lookup = {0: (676, None), 1: (677, 685)}

        self.assertEqual(
            opinions.printed_span(self._row(0, 1), lookup), (676, 677)
        )

    def test_an_opinion_inside_one_range_page_covers_the_range(self):
        lookup = {0: (677, 685)}

        self.assertEqual(
            opinions.printed_span(self._row(0, 0), lookup), (677, 685)
        )

    def test_numbers_that_run_backwards_raise(self):
        lookup = {0: (500, None), 1: (5, None)}

        with self.assertRaises(opinions.PrintedNumberError):
            opinions.printed_span(self._row(0, 1), lookup)


class TestPrintedLookup(TestCase):
    """The lookup, with the one arm the sequence check does not have."""

    def test_a_suffixed_page_maps_to_its_number(self):
        document = printed_document(
            ("2094", "single"), ("2094a", "suffixed"), ("2095", "single")
        )

        self.assertEqual(
            opinions.printed_lookup(document),
            {0: (2094, None), 1: (2094, None), 2: (2095, None)},
        )

    def test_a_page_with_no_number_is_absent(self):
        document = printed_document(("1", "single"), None, ("3", "single"))

        self.assertEqual(
            opinions.printed_lookup(document), {0: (1, None), 2: (3, None)}
        )

    def test_a_range_page_keeps_both_ends(self):
        document = printed_document(("677-685", "range"))

        self.assertEqual(opinions.printed_lookup(document), {0: (677, 685)})


class TestTheKey(TestCase):
    """The rank inside one printed page follows the reading order."""

    def setUp(self):
        self.scan = ScanFactory(page_count=4)
        self.apply_run = make_run(self.scan)

    def test_two_opinions_on_one_printed_page_get_0_and_1(self):
        lower = make_boundary(self.scan, self.apply_run, 0, 1, y=400.0)
        upper = make_boundary(self.scan, self.apply_run, 0, 0, y=100.0)
        lookup = {0: (500, None), 1: (501, None)}

        keys = [
            (row.pk, first, index)
            for row, first, index, _ in opinions.keyed(
                opinions.live_boundaries(self.scan), lookup
            )
        ]

        self.assertEqual(keys, [(upper.pk, 500, 0), (lower.pk, 500, 1)])

    def test_a_suffixed_page_shares_the_bucket(self):
        on_number = make_boundary(self.scan, self.apply_run, 0, 0)
        on_suffix = make_boundary(self.scan, self.apply_run, 1, 1)
        lookup = opinions.printed_lookup(
            printed_document(("2094", "single"), ("2094a", "suffixed"))
        )

        keys = [
            (row.pk, first, index)
            for row, first, index, _ in opinions.keyed(
                opinions.live_boundaries(self.scan), lookup
            )
        ]

        self.assertEqual(
            keys, [(on_number.pk, 2094, 0), (on_suffix.pk, 2094, 1)]
        )

    def test_a_dismissed_boundary_is_not_live(self):
        kept = make_boundary(self.scan, self.apply_run, 0, 0)
        dismissed = make_boundary(self.scan, self.apply_run, 1, 1)
        decision = OpinionBoundaryFactory(
            scan=self.scan,
            origin=OpinionBoundary.Origin.HUMAN,
            kind=OpinionBoundary.Kind.DISMISS,
        )
        OpinionBoundary.objects.filter(pk=dismissed.pk).update(
            decision=decision
        )

        rows = opinions.live_boundaries(self.scan)

        self.assertEqual([r.pk for r in rows], [kept.pk])


class TestCheckSpace(TestCase):
    """Every boundary must be measured against the corrected volume."""

    def setUp(self):
        self.scan = ScanFactory(page_count=4, source_fingerprint="fp1")
        self.apply_run = make_run(self.scan)

    def test_rows_of_the_run_pass(self):
        rows = [make_boundary(self.scan, self.apply_run, 0, 1)]

        opinions.check_space(self.scan, self.apply_run, rows)

    def test_a_row_of_another_run_is_refused(self):
        other = make_run(self.scan, number=2)
        rows = [make_boundary(self.scan, other, 0, 1)]

        with self.assertRaises(opinions.BoundaryOutOfSpace):
            opinions.check_space(self.scan, self.apply_run, rows)

    def test_a_row_of_another_original_is_refused(self):
        rows = [make_boundary(self.scan, self.apply_run, 0, 1)]
        OpinionBoundary.objects.filter(pk=rows[0].pk).update(
            source_fingerprint="fp0"
        )
        rows = opinions.live_boundaries(self.scan)

        with self.assertRaises(opinions.BoundaryOutOfSpace):
            opinions.check_space(self.scan, self.apply_run, rows)


class TestCreateRows(TestCase):
    """The one writer of an ``Opinion`` row."""

    def setUp(self):
        self.scan = ScanFactory(page_count=6, source_fingerprint="fp1")
        self.apply_run = make_run(self.scan)
        self.printed = printed_document(
            *[(str(500 + i), "single") for i in range(6)]
        )

    def _create(self):
        rows = opinions.live_boundaries(self.scan)
        return opinions.create_rows(
            self.scan, self.apply_run, rows, self.printed
        )

    def test_the_first_run_writes_one_row_per_boundary(self):
        first = make_boundary(self.scan, self.apply_run, 0, 2)
        second = make_boundary(self.scan, self.apply_run, 3, 5)

        summary = self._create()

        self.assertEqual((summary.created, summary.updated), (2, 0))
        rows = list(Opinion.objects.filter(scan=self.scan))
        self.assertEqual(
            [
                (o.first_printed_page, o.index_in_page, o.last_printed_page)
                for o in rows
            ],
            [(500, 0, 502), (503, 0, 505)],
        )
        one = rows[0]
        self.assertEqual(one.page_count, 3)
        self.assertEqual((one.start_page_index, one.end_page_index), (0, 2))
        self.assertEqual((one.start_source_page, one.end_source_page), (1, 3))
        self.assertIsNone(one.start_source_edit_id)
        self.assertEqual(one.apply_run_id, self.apply_run.pk)
        self.assertEqual(one.source_fingerprint, "fp1")
        self.assertEqual(one.boundary_id, first.pk)
        self.assertEqual(one.status, OpinionReviewStatus.PROCESSING)
        self.assertEqual(rows[1].boundary_id, second.pk)

    def test_the_addresses_of_an_edit_page_are_copied(self):
        from scanning.factories import PageEditFactory

        edit = PageEditFactory(scan=self.scan)
        make_boundary(
            self.scan,
            self.apply_run,
            0,
            1,
            start_source_edit=edit,
            start_source_page=1,
        )

        self._create()

        one = Opinion.objects.get(scan=self.scan)
        self.assertEqual(one.start_source_edit_id, edit.pk)
        self.assertEqual(one.start_source_page, 1)

    def test_a_start_page_with_no_number_writes_nothing(self):
        make_boundary(self.scan, self.apply_run, 0, 1)
        make_boundary(self.scan, self.apply_run, 2, 3)
        self.printed = printed_document(
            ("500", "single"), ("501", "single"), None, ("503", "single")
        )

        with self.assertRaises(opinions.PrintedNumberError):
            self._create()

        self.assertFalse(Opinion.objects.filter(scan=self.scan).exists())

    def test_a_second_run_updates_in_place_and_keeps_the_human_fields(self):
        boundary = make_boundary(self.scan, self.apply_run, 0, 2)
        self._create()
        one = Opinion.objects.get(scan=self.scan)
        user = one.scan.uploaded_by
        Opinion.objects.filter(pk=one.pk).update(
            status=OpinionReviewStatus.TEXT_REVIEW_DONE,
            approved_by=user,
            notes="kept",
            glue_revision=3,
            approved_text_key="jobs/opinions/o1/approved.txt",
        )
        # The compute wrote the boundary again, one page longer.
        boundary.delete()
        longer = make_boundary(self.scan, self.apply_run, 0, 3)

        summary = self._create()

        self.assertEqual((summary.created, summary.updated), (0, 1))
        one.refresh_from_db()
        self.assertEqual(one.last_printed_page, 503)
        self.assertEqual(one.page_count, 4)
        self.assertEqual(one.end_page_index, 3)
        self.assertEqual(one.boundary_id, longer.pk)
        self.assertEqual(one.status, OpinionReviewStatus.TEXT_REVIEW_DONE)
        self.assertEqual(one.approved_by_id, user.pk)
        self.assertEqual(one.notes, "kept")
        self.assertEqual(one.glue_revision, 3)
        self.assertEqual(
            one.approved_text_key, "jobs/opinions/o1/approved.txt"
        )

    def test_a_second_run_under_a_new_apply_run_moves_the_indexes(self):
        make_boundary(self.scan, self.apply_run, 2, 3)
        self._create()
        one = Opinion.objects.get(scan=self.scan)
        OpinionBoundary.objects.filter(scan=self.scan).delete()
        # A page inserted before the opinion: same address, index +1.
        later = make_run(self.scan, number=2)
        make_boundary(
            self.scan, later, 3, 4, start_source_page=3, end_source_page=4
        )
        self.apply_run = later
        self.printed = printed_document(
            ("500", "single"),
            ("501", "single"),
            ("501a", "suffixed"),
            ("502", "single"),
            ("503", "single"),
        )

        summary = self._create()

        self.assertEqual((summary.created, summary.updated), (0, 1))
        # Another run is another page map and another set of documents:
        # the inputs moved, so the revision does.
        self.assertEqual(summary.rebuilt, 1)
        one.refresh_from_db()
        self.assertEqual((one.start_page_index, one.end_page_index), (3, 4))
        self.assertEqual(one.apply_run_id, later.pk)

    def test_an_error_row_goes_back_to_processing(self):
        make_boundary(self.scan, self.apply_run, 0, 2)
        self._create()
        one = Opinion.objects.get(scan=self.scan)
        Opinion.objects.filter(pk=one.pk).update(
            status=OpinionReviewStatus.ERROR, error_message="boom"
        )

        self._create()

        one.refresh_from_db()
        self.assertEqual(one.status, OpinionReviewStatus.PROCESSING)

    def test_the_attempt_counters_of_an_unapproved_row_go_back_to_zero(self):
        """The approval is the documented way back from an ERROR of
        every derived work, so no counter may keep the row out (#365)."""
        make_boundary(self.scan, self.apply_run, 0, 2)
        self._create()
        one = Opinion.objects.get(scan=self.scan)
        Opinion.objects.filter(pk=one.pk).update(
            status=OpinionReviewStatus.ERROR,
            ocr_glue_attempts=3,
            pdf_attempts=3,
            ensemble_attempts=3,
        )

        self._create()

        one.refresh_from_db()
        self.assertEqual(one.status, OpinionReviewStatus.PROCESSING)
        self.assertEqual(one.ocr_glue_attempts, 0)
        self.assertEqual(one.pdf_attempts, 0)
        self.assertEqual(one.ensemble_attempts, 0)

    def test_a_ready_row_is_not_reset(self):
        make_boundary(self.scan, self.apply_run, 0, 2)
        self._create()
        one = Opinion.objects.get(scan=self.scan)
        Opinion.objects.filter(pk=one.pk).update(
            status=OpinionReviewStatus.READY_FOR_TEXT_REVIEW
        )

        self._create()

        one.refresh_from_db()
        self.assertEqual(one.status, OpinionReviewStatus.READY_FOR_TEXT_REVIEW)

    def test_a_boundary_that_is_gone_leaves_an_orphan_card(self):
        make_boundary(self.scan, self.apply_run, 0, 2)
        gone = make_boundary(self.scan, self.apply_run, 3, 5)
        self._create()
        gone.delete()

        summary = self._create()

        self.assertEqual(
            (summary.updated, summary.orphaned, summary.stale), (1, 1, 0)
        )
        orphan = Opinion.objects.get(scan=self.scan, first_printed_page=503)
        cards = list(orphan.findings.all())
        self.assertEqual(
            [(c.check_name, c.page_in_opinion) for c in cards],
            [(OpinionCheck.ORPHANED_OPINION, None)],
        )
        # The row keeps its data.
        self.assertEqual(orphan.last_printed_page, 505)
        self.assertEqual(Opinion.objects.filter(scan=self.scan).count(), 2)

    def test_a_number_that_changed_leaves_a_stale_card_and_a_new_row(self):
        make_boundary(self.scan, self.apply_run, 3, 5)
        self._create()
        old = Opinion.objects.get(scan=self.scan)
        # The reading of page 4 changed from 503 to 530.
        self.printed = printed_document(
            *[(str(500 + i), "single") for i in range(3)],
            ("530", "single"),
            ("531", "single"),
            ("532", "single"),
        )

        summary = self._create()

        self.assertEqual(
            (summary.created, summary.stale, summary.orphaned), (1, 1, 0)
        )
        old.refresh_from_db()
        card = old.findings.get()
        self.assertEqual(card.check_name, OpinionCheck.STALE_PAGE_NUMBER)
        self.assertIn("503", card.message)
        self.assertIn("530", card.message)
        self.assertTrue(
            Opinion.objects.filter(
                scan=self.scan, first_printed_page=530
            ).exists()
        )

    def test_a_row_that_matches_again_loses_its_cards(self):
        boundary = make_boundary(self.scan, self.apply_run, 0, 2)
        self._create()
        one = Opinion.objects.get(scan=self.scan)
        boundary.delete()
        self._create()
        self.assertEqual(one.findings.count(), 1)
        make_boundary(self.scan, self.apply_run, 0, 2)

        summary = self._create()

        self.assertEqual(summary.updated, 1)
        self.assertEqual(one.findings.count(), 0)

    def test_the_page_checks_of_another_rebuild_are_left_alone(self):
        make_boundary(self.scan, self.apply_run, 0, 2)
        self._create()
        one = Opinion.objects.get(scan=self.scan)
        OpinionFindingFactory(
            opinion=one,
            check_name=OpinionCheck.ENGINES_DISAGREE,
            page_in_opinion=1,
        )

        self._create()

        self.assertEqual(
            list(one.findings.values_list("check_name", flat=True)),
            [OpinionCheck.ENGINES_DISAGREE],
        )

    def test_a_row_of_another_scan_is_not_touched(self):
        other = OpinionFactory()
        make_boundary(self.scan, self.apply_run, 0, 2)

        self._create()

        other.refresh_from_db()
        self.assertEqual(other.findings.count(), 0)

    def test_the_summary_message(self):
        summary = opinions.Summary(created=2, updated=1, orphaned=1)

        self.assertEqual(
            summary.message,
            "3 opinion(s): 2 new, 1 updated, 0 rebuilt, 1 without a boundary.",
        )
        self.assertEqual(
            opinions.Summary(created=1).message,
            "1 opinion(s): 1 new, 0 updated, 0 rebuilt.",
        )


class TestTheInputDigest(TestCase):
    """A matched row keeps its revision while its inputs stand still.

    Two opinions on a six-page volume: A over pages 0-2, B over 3-5. A
    change on one page of B moves B's digest and no other, so the
    creation rebuilds B alone; the same rows twice rebuild nothing.
    """

    def setUp(self):
        self.scan = ScanFactory(page_count=6, source_fingerprint="fp1")
        self.apply_run = make_run(self.scan)
        self.printed = printed_document(
            *[(str(500 + i), "single") for i in range(6)]
        )
        make_boundary(self.scan, self.apply_run, 0, 2)
        make_boundary(self.scan, self.apply_run, 3, 5)
        self._create()
        self.a, self.b = Opinion.objects.filter(scan=self.scan).order_by(
            "first_printed_page"
        )
        # The daemon wrote both rows' glues at the first revision.
        for row in (self.a, self.b):
            Opinion.objects.filter(pk=row.pk).update(
                ocr_glue_revision=row.glue_revision,
                ensemble_revision=row.glue_revision,
                redacted_pdf_revision=row.glue_revision,
                status=OpinionReviewStatus.READY_FOR_TEXT_REVIEW,
            )

    def _create(self):
        rows = opinions.live_boundaries(self.scan)
        return opinions.create_rows(
            self.scan, self.apply_run, rows, self.printed
        )

    def revisions(self) -> tuple[int, int]:
        self.a.refresh_from_db()
        self.b.refresh_from_db()
        return self.a.glue_revision, self.b.glue_revision

    def test_the_first_creation_stamps_the_digest(self):
        self.assertTrue(self.a.input_digest)
        self.assertTrue(self.b.input_digest)
        self.assertNotEqual(self.a.input_digest, self.b.input_digest)

    def test_the_same_rows_rebuild_nothing(self):
        before = self.revisions()

        summary = self._create()

        self.assertEqual((summary.updated, summary.rebuilt), (2, 0))
        self.assertEqual(self.revisions(), before)
        self.a.refresh_from_db()
        self.assertEqual(
            self.a.status, OpinionReviewStatus.READY_FOR_TEXT_REVIEW
        )
        self.assertEqual(self.a.redacted_pdf_revision, self.a.glue_revision)

    def test_an_unbuilt_row_stays_due_through_an_unchanged_creation(self):
        """A volume sent back before its opinions were built, and
        approved again with nothing changed: the rows keep their
        revision, and the ones whose stamps were behind are still owed,
        because what is owed is read off the stamps, never off the
        creation."""
        from scanning import opinion_ocr, opinion_pdf

        Opinion.objects.filter(pk=self.b.pk).update(
            status=OpinionReviewStatus.PROCESSING,
            ocr_glue_revision=None,
            ensemble_revision=None,
            redacted_pdf_revision=None,
        )
        self.scan.status = Status.REDACTION_REVIEW_DONE
        self.scan.save(update_fields=["status"])
        before = self.revisions()

        summary = self._create()

        self.assertEqual(summary.rebuilt, 0)
        self.assertEqual(self.revisions(), before)
        self.b.refresh_from_db()
        self.assertEqual(self.b.status, OpinionReviewStatus.PROCESSING)
        self.assertIn(self.b, opinion_ocr.due())
        self.assertIn(self.b, opinion_pdf.owed())
        self.assertNotIn(self.a, opinion_ocr.due())
        self.assertNotIn(self.a, opinion_pdf.owed())

    def test_a_redaction_on_one_page_rebuilds_that_opinion_alone(self):
        a_before, b_before = self.revisions()
        make_redaction(self.scan, page_index=4)

        summary = self._create()

        self.assertEqual(summary.rebuilt, 1)
        self.assertEqual(self.revisions(), (a_before, b_before + 1))
        self.a.refresh_from_db()
        self.assertEqual(
            self.a.status, OpinionReviewStatus.READY_FOR_TEXT_REVIEW
        )

    def test_a_moved_margin_strip_rebuilds_its_page_alone(self):
        strip = make_redaction(
            self.scan, page_index=1, rect_type="margin", fill="white", x1=40.0
        )
        self._create()
        a_before, b_before = self.revisions()
        strip.x1 = 60.0
        strip.save(update_fields=["x1"])

        summary = self._create()

        self.assertEqual(summary.rebuilt, 1)
        self.assertEqual(self.revisions(), (a_before + 1, b_before))

    def test_a_detection_on_one_page_rebuilds_that_opinion_alone(self):
        a_before, b_before = self.revisions()
        make_detection(
            self.scan, "HEADNOTE", page_index=5, apply_run=self.apply_run
        )

        summary = self._create()

        self.assertEqual(summary.rebuilt, 1)
        self.assertEqual(self.revisions(), (a_before, b_before + 1))

    def test_a_moved_anchor_rebuilds(self):
        a_before, b_before = self.revisions()
        boundary = OpinionBoundary.objects.get(
            scan=self.scan, start_page_index=0
        )
        boundary.start_y = boundary.start_y + 50
        boundary.save(update_fields=["start_y"])

        summary = self._create()

        self.assertEqual(summary.rebuilt, 1)
        self.assertEqual(self.revisions(), (a_before + 1, b_before))

    def test_a_row_from_before_the_rule_is_rebuilt_once(self):
        a_before, b_before = self.revisions()
        Opinion.objects.filter(pk=self.a.pk).update(input_digest="")

        first = self._create()
        second = self._create()

        self.assertEqual((first.rebuilt, second.rebuilt), (1, 0))
        self.assertEqual(self.revisions(), (a_before + 1, b_before))

    def test_an_error_row_is_rebuilt_whatever_its_digest(self):
        a_before, b_before = self.revisions()
        Opinion.objects.filter(pk=self.a.pk).update(
            status=OpinionReviewStatus.ERROR
        )

        summary = self._create()

        self.assertEqual(summary.rebuilt, 1)
        self.assertEqual(self.revisions(), (a_before + 1, b_before))
        self.a.refresh_from_db()
        self.assertEqual(self.a.status, OpinionReviewStatus.PROCESSING)

    def approve_b(self):
        """Approve the second opinion, as the text review would."""
        Opinion.objects.filter(pk=self.b.pk).update(
            status=OpinionReviewStatus.TEXT_REVIEW_DONE
        )

    def outdated_cards(self, opinion):
        """Return the ``INPUTS_CHANGED`` cards of one opinion."""
        return opinion.findings.filter(check_name=OpinionCheck.INPUTS_CHANGED)

    def test_a_box_drawn_after_the_approval_leaves_a_card(self):
        """The approved opinion keeps its text and its PDF, so the card
        is what says they are from before the box (#719)."""
        self.approve_b()
        make_redaction(self.scan, page_index=4)

        summary = self._create()

        self.assertEqual(summary.outdated, 1)
        self.assertIn("1 approved before a change", summary.message)
        card = self.outdated_cards(self.b).get()
        self.assertIsNone(card.page_in_opinion)
        self.assertTrue(card.is_stale)
        self.assertTrue(card.is_undismissable)
        self.assertFalse(self.outdated_cards(self.a).exists())

    def test_the_card_stands_alone_at_every_creation(self):
        """The row keeps the digest of its glues, so each creation finds
        the move again: one card, never two."""
        self.approve_b()
        make_redaction(self.scan, page_index=4)
        self._create()

        summary = self._create()

        self.assertEqual(summary.outdated, 1)
        self.assertEqual(self.outdated_cards(self.b).count(), 1)

    def test_an_approved_row_nothing_moved_under_has_no_card(self):
        self.approve_b()
        make_redaction(self.scan, page_index=0)

        summary = self._create()

        self.assertEqual(summary.outdated, 0)
        self.assertNotIn("approved before a change", summary.message)
        self.assertFalse(self.outdated_cards(self.b).exists())

    def test_a_row_that_is_not_approved_is_rebuilt_with_no_card(self):
        make_redaction(self.scan, page_index=4)

        summary = self._create()

        self.assertEqual((summary.rebuilt, summary.outdated), (1, 0))
        self.assertFalse(self.outdated_cards(self.b).exists())

    def test_the_card_is_gone_once_the_reopened_row_is_rebuilt(self):
        self.approve_b()
        make_redaction(self.scan, page_index=4)
        self._create()
        Opinion.objects.filter(pk=self.b.pk).update(
            status=OpinionReviewStatus.READY_FOR_TEXT_REVIEW
        )

        summary = self._create()

        self.assertEqual((summary.rebuilt, summary.outdated), (1, 0))
        self.assertFalse(self.outdated_cards(self.b).exists())

    def test_a_row_reopened_during_the_creation_has_no_card(self):
        """The row is read approved and reopened before its update, so
        the update rebuilds it: a card would block the rebuilt text."""
        self.approve_b()
        make_redaction(self.scan, page_index=4)
        real_digest = opinions.input_digest

        def reopen_then_digest(*args, **kwargs):
            Opinion.objects.filter(pk=self.b.pk).update(
                status=OpinionReviewStatus.READY_FOR_TEXT_REVIEW
            )
            return real_digest(*args, **kwargs)

        with patch.object(
            opinions, "input_digest", side_effect=reopen_then_digest
        ):
            summary = self._create()

        self.assertEqual(summary.outdated, 0)
        self.assertFalse(self.outdated_cards(self.b).exists())

    def test_an_approved_row_from_before_the_digest_has_no_card(self):
        """A blank digest says nothing about what moved."""
        Opinion.objects.filter(pk=self.b.pk).update(
            status=OpinionReviewStatus.TEXT_REVIEW_DONE, input_digest=""
        )
        make_redaction(self.scan, page_index=4)

        summary = self._create()

        self.assertEqual(summary.outdated, 0)
        self.assertFalse(self.outdated_cards(self.b).exists())

    def test_an_approved_row_keeps_its_digest_until_a_text_reopen(self):
        """Boxes move under an approved opinion: it keeps its glues and
        the digest they were built from, so the first creation after
        the text reopen sees the move and rebuilds it then."""
        a_before, b_before = self.revisions()
        built_from = self.b.input_digest
        Opinion.objects.filter(pk=self.b.pk).update(
            status=OpinionReviewStatus.TEXT_REVIEW_DONE
        )
        make_redaction(self.scan, page_index=4)

        summary = self._create()

        self.assertEqual(summary.rebuilt, 0)
        self.assertEqual(self.revisions(), (a_before, b_before))
        self.b.refresh_from_db()
        self.assertEqual(self.b.input_digest, built_from)

        Opinion.objects.filter(pk=self.b.pk).update(
            status=OpinionReviewStatus.READY_FOR_TEXT_REVIEW
        )

        summary = self._create()

        self.assertEqual(summary.rebuilt, 1)
        self.assertEqual(self.revisions(), (a_before, b_before + 1))

    def test_a_live_detection_of_another_run_counts(self):
        """The PDF's masks and picture rects read every live detection
        of the page, whatever its run: one withdrawn moves the PDF."""
        row = make_detection(self.scan, "IMAGE", page_index=1)
        self._create()
        a_before, b_before = self.revisions()
        # The withdrawal's own write: ``active`` is what ``live`` reads.
        row.active = False
        row.withdrawn_at = timezone.now()
        row.save(update_fields=["active", "withdrawn_at"])

        summary = self._create()

        self.assertEqual(summary.rebuilt, 1)
        self.assertEqual(self.revisions(), (a_before + 1, b_before))

    def test_a_neighbours_end_on_the_first_page_counts(self):
        """The masks of an opinion's first page read where the opinion
        before ends on it (a key icon centred across the gutter divides
        the page, #624): that end moved rebuilds the next opinion too."""
        before = OpinionBoundary.objects.filter(
            scan=self.scan, start_page_index=0
        )
        before.update(end_page_index=3, end_x=300.0, end_y=200.0)
        self._create()
        _a, b_before = self.revisions()
        Opinion.objects.filter(pk=self.b.pk).update(
            status=OpinionReviewStatus.READY_FOR_TEXT_REVIEW
        )
        before.update(end_x=120.0, end_y=400.0)

        self._create()

        self.assertEqual(self.revisions()[1], b_before + 1)

    def test_the_backfill_stamps_step_three_alone(self):
        """``stamp_opinion_digests``: a blank digest is written on a
        step-3 volume and no revision moves; a volume sent back to step
        2 is refused, named or not."""
        Opinion.objects.filter(scan=self.scan).update(input_digest="")
        self.scan.status = Status.REDACTION_REVIEW_DONE
        self.scan.save(update_fields=["status"])
        before = self.revisions()
        out, err = StringIO(), StringIO()

        with (
            patch.object(
                apply, "load_printed_pages", return_value=self.printed
            ),
            patch.object(
                review_states, "final_run", return_value=self.apply_run
            ),
        ):
            call_command("stamp_opinion_digests", "--dry-run", stdout=out)
            self.a.refresh_from_db()
            self.assertEqual(self.a.input_digest, "")
            self.assertIn("would stamp 2", out.getvalue())

            call_command("stamp_opinion_digests", stdout=out)
            self.a.refresh_from_db()
            self.assertTrue(self.a.input_digest)
            self.assertEqual(self.revisions(), before)
            self.assertEqual(self._create().rebuilt, 0)

            Opinion.objects.filter(scan=self.scan).update(input_digest="")
            self.scan.status = Status.READY_FOR_REDACTION_REVIEW
            self.scan.save(update_fields=["status"])
            call_command("stamp_opinion_digests", stdout=out, stderr=err)
            call_command(
                "stamp_opinion_digests",
                str(self.scan.pk),
                stdout=out,
                stderr=err,
            )
            self.a.refresh_from_db()
            self.assertEqual(self.a.input_digest, "")
            self.assertIn("not in step 3", err.getvalue())

    def test_the_backfill_leaves_a_digest_of_other_inputs(self):
        """``stamp_opinion_digests`` writes a blank digest alone: a row
        stamped under an older ``DIGEST_RULES`` owes a rebuild, and a
        stamp over it would cancel the rebuild the raise asks for
        (#620)."""
        Opinion.objects.filter(scan=self.scan).update(input_digest="older")
        self.scan.status = Status.REDACTION_REVIEW_DONE
        self.scan.save(update_fields=["status"])
        out = StringIO()

        with (
            patch.object(
                apply, "load_printed_pages", return_value=self.printed
            ),
            patch.object(
                review_states, "final_run", return_value=self.apply_run
            ),
        ):
            call_command("stamp_opinion_digests", stdout=out)

        self.a.refresh_from_db()
        self.assertEqual(self.a.input_digest, "older")
        self.assertIn("stamped 0", out.getvalue())
        self.assertIn("2 left for the next approval", out.getvalue())

    def test_the_digest_does_not_read_the_order_of_the_rows(self):
        boundary = OpinionBoundary.objects.get(
            scan=self.scan, start_page_index=0
        )
        lookup = opinions.printed_lookup(self.printed)
        rows = opinions.ScanRows(
            redactions={
                0: [
                    ("headnote", "black", 1.0, 2.0, 3.0, 4.0),
                    ("margin", "white", 0.0, 0.0, 9.0, 9.0),
                ]
            },
            detections={
                1: [
                    ("HEADNOTE", 1.0, 1.0, 2.0, 2.0, 0.9, 1700, 2200),
                    ("TEXT_COLUMN", 0.0, 0.0, 9.0, 9.0, 0.95, 1700, 2200),
                ]
            },
        )
        shuffled = opinions.ScanRows(
            redactions={0: list(reversed(rows.redactions[0]))},
            detections={1: list(reversed(rows.detections[1]))},
        )
        elsewhere = opinions.ScanRows(
            redactions={5: rows.redactions[0]}, detections={}
        )

        same = opinions.input_digest(boundary, self.apply_run, rows, lookup)

        self.assertEqual(
            same,
            opinions.input_digest(boundary, self.apply_run, shuffled, lookup),
        )
        self.assertNotEqual(
            same,
            opinions.input_digest(boundary, self.apply_run, elsewhere, lookup),
        )

    def test_a_late_engine_moves_no_digest(self):
        """A run that gains a Mistral and a Surya key gives the same
        digest: an engine moves the text and never the PDF, which the
        creation never carries, so it reaches the opinions through
        ``reglue_opinion_ocr`` alone."""
        boundary = OpinionBoundary.objects.get(
            scan=self.scan, start_page_index=0
        )
        rows = opinions.read_rows(self.scan, self.apply_run)
        lookup = opinions.printed_lookup(self.printed)
        before = opinions.input_digest(boundary, self.apply_run, rows, lookup)

        self.apply_run.extract_key = "jobs/apply/a1/extract-volume.json"
        self.apply_run.surya_key = "jobs/apply/a1/surya-volume.json"

        self.assertEqual(
            opinions.input_digest(boundary, self.apply_run, rows, lookup),
            before,
        )


class TestTheWorker(TestCase):
    """Where ``opinions.run`` parks the scan.

    The daemon claims the scan before the work, so every test puts it
    in PROCESSING first: the park writes over the busy statuses alone.
    """

    def setUp(self):
        self.scan = ScanFactory(page_count=3, status=Status.PROCESSING)
        self.apply_run = make_run(self.scan)
        self.printed = printed_document(
            ("500", "single"), ("501", "single"), ("502", "single")
        )

    def _run(self, run="default", printed=None):
        final = self.apply_run if run == "default" else run
        with (
            patch.object(review_states, "final_run", return_value=final),
            patch.object(
                apply,
                "load_printed_pages",
                return_value=printed or self.printed,
            ),
        ):
            opinions.run(self.scan.pk)
        self.scan.refresh_from_db()

    def test_a_success_parks_in_review_two_done(self):
        make_boundary(self.scan, self.apply_run, 0, 2)

        self._run()

        self.assertEqual(self.scan.status, Status.REDACTION_REVIEW_DONE)
        self.assertIn("1 opinion(s): 1 new", self.scan.progress_message)
        self.assertEqual(Opinion.objects.filter(scan=self.scan).count(), 1)

    def test_no_corrected_volume_parks_back_in_review_two(self):
        make_boundary(self.scan, self.apply_run, 0, 2)

        self._run(run=None)

        self.assertEqual(self.scan.status, Status.READY_FOR_REDACTION_REVIEW)
        self.assertIn("not built", self.scan.progress_message)
        self.assertFalse(Opinion.objects.filter(scan=self.scan).exists())

    def test_a_missing_number_parks_back_with_the_page_named(self):
        make_boundary(self.scan, self.apply_run, 1, 2)

        self._run(
            printed=printed_document(
                ("500", "single"), None, ("502", "single")
            )
        )

        self.assertEqual(self.scan.status, Status.READY_FOR_REDACTION_REVIEW)
        self.assertIn(
            "Page 2 of the corrected volume", self.scan.progress_message
        )

    def test_a_boundary_of_another_run_parks_back(self):
        other = make_run(self.scan, number=2)
        make_boundary(self.scan, other, 0, 2)

        self._run()

        self.assertEqual(self.scan.status, Status.READY_FOR_REDACTION_REVIEW)
        self.assertIn("Recompute the redactions", self.scan.progress_message)

    def test_an_unreadable_document_parks_back(self):
        make_boundary(self.scan, self.apply_run, 0, 2)
        with (
            patch.object(
                review_states, "final_run", return_value=self.apply_run
            ),
            patch.object(
                apply,
                "load_printed_pages",
                side_effect=apply.ApplyError("the printed pages did not load"),
            ),
        ):
            opinions.run(self.scan.pk)

        self.scan.refresh_from_db()
        self.assertEqual(self.scan.status, Status.READY_FOR_REDACTION_REVIEW)
        self.assertIn("did not load", self.scan.progress_message)

    def test_an_unexpected_failure_parks_back_and_raises_nothing(self):
        make_boundary(self.scan, self.apply_run, 0, 2)
        with (
            patch.object(
                review_states, "final_run", return_value=self.apply_run
            ),
            patch.object(
                apply, "load_printed_pages", return_value=self.printed
            ),
            patch.object(
                opinions, "create_rows", side_effect=RuntimeError("boom")
            ),
            self.assertLogs("scanning.opinions", level="ERROR"),
        ):
            opinions.run(self.scan.pk)

        self.scan.refresh_from_db()
        self.assertEqual(self.scan.status, Status.READY_FOR_REDACTION_REVIEW)
        self.assertIn("Approve again", self.scan.progress_message)

    def test_an_admin_who_moved_the_scan_keeps_their_decision(self):
        """The park is guarded on the busy statuses."""
        make_boundary(self.scan, self.apply_run, 0, 2)
        Scan.objects.filter(pk=self.scan.pk).update(status=Status.ERROR)

        self._run()

        self.assertEqual(self.scan.status, Status.ERROR)

    def test_a_volume_with_no_boundary_writes_no_row_and_closes(self):
        self._run()

        self.assertEqual(self.scan.status, Status.REDACTION_REVIEW_DONE)
        self.assertFalse(Opinion.objects.filter(scan=self.scan).exists())


class TestTheQueue(TestCase):
    """The approval's write, and the daemon's claim."""

    def test_a_ready_scan_is_queued(self):
        scan = ScanFactory(status=Status.READY_FOR_REDACTION_REVIEW)

        self.assertTrue(opinions.queue_create_opinions(scan))

        scan.refresh_from_db()
        self.assertEqual(scan.status, Status.QUEUED)
        self.assertEqual(scan.queued_action, QueuedAction.CREATE_OPINIONS)

    def test_any_other_status_is_refused(self):
        for status in (
            Status.REDACTION_REVIEW_DONE,
            Status.PAGE_COMPLETENESS_REVIEW_DONE,
            Status.PENDING_REVIEW,
            Status.QUEUED,
        ):
            with self.subTest(status=status):
                scan = ScanFactory(status=status)

                self.assertFalse(opinions.queue_create_opinions(scan))

                scan.refresh_from_db()
                self.assertEqual(scan.status, status)

    def test_the_daemon_dispatches_the_worker(self):
        scan = ScanFactory(
            status=Status.QUEUED, queued_action=QueuedAction.CREATE_OPINIONS
        )

        with (
            patch("django.db.connections.close_all"),
            patch("scanning.services.run_create_opinions") as worker,
        ):
            Command().handle()

        worker.assert_called_once_with(scan.pk)
        scan.refresh_from_db()
        self.assertEqual(scan.status, Status.PROCESSING)

    def test_the_service_calls_the_body(self):
        from scanning import services

        with (
            patch("django.db.connections.close_all"),
            patch.object(opinions, "run") as body,
        ):
            services.run_create_opinions(7)

        body.assert_called_once_with(7)


class TestTheStepTwoNote(ScanningTestCase):
    """The reason of a failed run reaches the reviewer.

    The worker parks the scan in READY_FOR_REDACTION_REVIEW with the
    reason in ``progress_message``, and the poll reloads the page at
    once, so the step-2 bar must print that field there.
    """

    def setUp(self):
        self.client.force_login(self.make_user(username="reviewer"))

    def _bar(self, scan):
        response = self.client.get(
            reverse("process_actions", kwargs={"pk": scan.pk}),
            {"step": 2},
        )
        self.assertEqual(response.status_code, 200)
        return response.json()["html"]

    def test_the_reason_shows_in_review_two(self):
        scan = ScanFactory(
            status=Status.READY_FOR_REDACTION_REVIEW,
            progress_message="Page 2 of the corrected volume has no printed number.",
        )

        bar = self._bar(scan)

        self.assertIn("review2-note", bar)
        self.assertIn("Page 2 of the corrected volume", bar)

    def test_the_note_is_escaped(self):
        scan = ScanFactory(
            status=Status.READY_FOR_REDACTION_REVIEW,
            progress_message="<b>boom</b>",
        )

        bar = self._bar(scan)

        self.assertIn("&lt;b&gt;boom", bar)
        self.assertNotIn("<b>boom", bar)

    def test_no_note_without_a_message(self):
        scan = ScanFactory(
            status=Status.READY_FOR_REDACTION_REVIEW, progress_message=""
        )

        self.assertNotIn("review2-note", self._bar(scan))

    def test_no_note_after_the_approval(self):
        scan = ScanFactory(
            status=Status.REDACTION_REVIEW_DONE,
            progress_message="1 opinion(s): 1 new, 0 updated.",
        )

        self.assertNotIn("review2-note", self._bar(scan))


class TestSuffixedNumber(TestCase):
    """The bucket of a page with a trailing letter."""

    def test_the_letter_is_dropped(self):
        from scanning import page_numbers

        self.assertEqual(page_numbers.suffixed_number("2094a"), 2094)
        self.assertEqual(page_numbers.suffixed_number("12B"), 12)

    def test_another_shape_is_none(self):
        from scanning import page_numbers

        for value in (None, "", "2094", "677-685", "abc"):
            with self.subTest(value=value):
                self.assertIsNone(page_numbers.suffixed_number(value))


class TestFindingCounts(TestCase):
    """The warning badge of the opinions list (#334)."""

    def setUp(self):
        self.scan = ScanFactory()
        self.opinion = OpinionFactory(scan=self.scan)

    def test_an_opinion_with_no_finding_is_absent(self):
        counts = opinions.finding_counts([self.opinion.pk])

        self.assertEqual(counts, {})

    def test_the_findings_of_two_pages_are_one_count(self):
        OpinionFindingFactory(opinion=self.opinion, page_in_opinion=0)
        OpinionFindingFactory(
            opinion=self.opinion,
            page_in_opinion=1,
            check_name=OpinionCheck.COLUMN_EDGE,
        )

        counts = opinions.finding_counts([self.opinion.pk])

        self.assertEqual(counts, {self.opinion.pk: (2, 0, 0)})

    def test_a_stale_finding_counts_three_times(self):
        """Open, stale, and blocking: no dismissal answers it (#375)."""
        OpinionFindingFactory(
            opinion=self.opinion,
            page_in_opinion=None,
            check_name=OpinionCheck.ORPHANED_OPINION,
        )

        counts = opinions.finding_counts([self.opinion.pk])

        self.assertEqual(counts, {self.opinion.pk: (1, 1, 1)})

    def test_a_dismissed_finding_does_not_count(self):
        dismissal = OpinionFindingDismissal.objects.create(
            opinion=self.opinion,
            page_in_opinion=0,
            check_name=OpinionCheck.ENGINES_DISAGREE,
        )
        OpinionFindingFactory(opinion=self.opinion, dismissal=dismissal)
        OpinionFindingFactory(
            opinion=self.opinion,
            page_in_opinion=1,
            check_name=OpinionCheck.COLUMN_EDGE,
        )

        counts = opinions.finding_counts([self.opinion.pk])

        self.assertEqual(counts, {self.opinion.pk: (1, 0, 0)})

    def test_two_opinions_take_one_query(self):
        other = OpinionFactory(scan=self.scan)
        OpinionFindingFactory(opinion=self.opinion)
        OpinionFindingFactory(opinion=other)

        with self.assertNumQueries(1):
            counts = opinions.finding_counts([self.opinion.pk, other.pk])

        self.assertEqual(counts[self.opinion.pk], (1, 0, 0))
        self.assertEqual(counts[other.pk], (1, 0, 0))

    def test_an_open_error_card_blocks_and_a_dismissed_one_does_not(self):
        """The badge counts the gate of the approval (#375)."""
        OpinionFindingFactory(
            opinion=self.opinion,
            page_in_opinion=0,
            check_name=OpinionCheck.NO_MAJORITY,
            severity=Issue.Severity.ERROR,
        )
        dismissal = OpinionFindingDismissal.objects.create(
            opinion=self.opinion,
            page_in_opinion=1,
            check_name=OpinionCheck.SINGLE_ENGINE,
        )
        OpinionFindingFactory(
            opinion=self.opinion,
            page_in_opinion=1,
            check_name=OpinionCheck.SINGLE_ENGINE,
            severity=Issue.Severity.ERROR,
            dismissal=dismissal,
        )

        counts = opinions.finding_counts([self.opinion.pk])

        self.assertEqual(counts, {self.opinion.pk: (1, 0, 1)})


class TestTheTextReviewPromotion(TestCase):
    """``READY_FOR_TEXT_REVIEW`` and its one writer (#365).

    The rule reads the three stamps of the row and no object, so these
    tests stamp the row the way the two passes do.
    """

    def setUp(self):
        self.scan = ScanFactory(status=Status.REDACTION_REVIEW_DONE)
        self.opinion = OpinionFactory(scan=self.scan)

    def stamp(self, **fields):
        """Write the ledgers of the row, as a pass does, and read back."""
        Opinion.objects.filter(pk=self.opinion.pk).update(**fields)
        self.opinion.refresh_from_db()

    def ready(self):
        """Stamp the PDF and the text at the live revision."""
        self.stamp(
            redacted_pdf_revision=self.opinion.glue_revision,
            ocr_glue_revision=self.opinion.glue_revision,
            ensemble_revision=self.opinion.glue_revision,
        )

    def test_both_objects_open_the_review(self):
        self.ready()

        self.assertTrue(opinions.promote_ready(self.opinion))

        self.opinion.refresh_from_db()
        self.assertEqual(
            self.opinion.status, OpinionReviewStatus.READY_FOR_TEXT_REVIEW
        )

    def test_the_text_alone_is_not_enough(self):
        """The page draws the PDF beside the text, so it waits for both."""
        self.stamp(
            ocr_glue_revision=self.opinion.glue_revision,
            ensemble_revision=self.opinion.glue_revision,
        )

        self.assertFalse(opinions.promote_ready(self.opinion))

        self.opinion.refresh_from_db()
        self.assertEqual(self.opinion.status, OpinionReviewStatus.PROCESSING)

    def test_the_pdf_alone_is_not_enough(self):
        self.stamp(redacted_pdf_revision=self.opinion.glue_revision)

        self.assertFalse(opinions.promote_ready(self.opinion))

    def test_a_text_of_an_older_revision_is_not_the_text(self):
        """Every stamp must name the live revision, the one rule."""
        self.ready()
        self.stamp(glue_revision=1, redacted_pdf_revision=1)

        self.assertFalse(opinions.promote_ready(self.opinion))

    def test_an_approved_opinion_is_left_alone(self):
        self.ready()
        self.stamp(status=OpinionReviewStatus.TEXT_REVIEW_DONE)

        self.assertFalse(opinions.promote_ready(self.opinion))

        self.opinion.refresh_from_db()
        self.assertEqual(
            self.opinion.status, OpinionReviewStatus.TEXT_REVIEW_DONE
        )

    def test_an_error_is_left_alone(self):
        """The way out of ERROR is the work that writes the row again."""
        self.ready()
        self.stamp(status=OpinionReviewStatus.ERROR)

        self.assertFalse(opinions.promote_ready(self.opinion))

        self.opinion.refresh_from_db()
        self.assertEqual(self.opinion.status, OpinionReviewStatus.ERROR)

    def test_a_revision_that_moved_wins_the_swap(self):
        """A re-glue between the read and the write keeps the row back."""
        self.ready()
        stale = Opinion.objects.get(pk=self.opinion.pk)
        Opinion.objects.filter(pk=self.opinion.pk).update(glue_revision=1)

        self.assertFalse(opinions.promote_ready(stale))

        self.opinion.refresh_from_db()
        self.assertEqual(self.opinion.status, OpinionReviewStatus.PROCESSING)

    def test_the_pass_promotes_the_rows_that_qualify(self):
        """The safety net: either pass can be the last one to write."""
        self.ready()
        # A page beside the fixture's own: the factory numbers pages by
        # a sequence over the whole run, and a fixed number collides
        # with it whenever the run has made that many opinions before.
        waiting = OpinionFactory(
            scan=self.scan,
            first_printed_page=self.opinion.first_printed_page + 1,
        )

        self.assertEqual(opinions.promote_ready_opinions(), 1)

        self.opinion.refresh_from_db()
        waiting.refresh_from_db()
        self.assertEqual(
            self.opinion.status, OpinionReviewStatus.READY_FOR_TEXT_REVIEW
        )
        self.assertEqual(waiting.status, OpinionReviewStatus.PROCESSING)

    def test_the_pass_promotes_a_row_one_time(self):
        self.ready()

        self.assertEqual(opinions.promote_ready_opinions(), 1)
        self.assertEqual(opinions.promote_ready_opinions(), 0)

    def test_the_pass_reads_the_scan_status(self):
        """A volume an admin sent back invites nobody new.

        The two glue passes and the PDF pass all gate on the scan, so
        this one does too: the rows of a volume in another status are
        written again when it comes back, and a reviewer sent to one
        now would read a text that is about to go.
        """
        self.ready()
        Scan.objects.filter(pk=self.scan.pk).update(
            status=Status.READY_FOR_REDACTION_REVIEW
        )

        self.assertEqual(opinions.promote_ready_opinions(), 0)

        self.opinion.refresh_from_db()
        self.assertEqual(self.opinion.status, OpinionReviewStatus.PROCESSING)

    def test_the_pass_takes_no_more_than_its_cap(self):
        """The collect tick is serial, the rule of the other passes."""
        self.ready()
        for index in range(3):
            # The page of ``self.opinion`` at another index: a fixed
            # page number can meet the factory's sequence.
            other = OpinionFactory(
                scan=self.scan,
                first_printed_page=self.opinion.first_printed_page,
                index_in_page=self.opinion.index_in_page + 1 + index,
            )
            Opinion.objects.filter(pk=other.pk).update(
                redacted_pdf_revision=other.glue_revision,
                ocr_glue_revision=other.glue_revision,
                ensemble_revision=other.glue_revision,
            )

        self.assertEqual(opinions.promote_ready_opinions(limit=2), 2)
        self.assertEqual(opinions.promote_ready_opinions(limit=2), 2)
        self.assertEqual(opinions.promote_ready_opinions(limit=2), 0)

    # -- the way back --------------------------------------------------

    def test_a_re_glue_takes_the_row_back(self):
        """``create_rows`` raises the revision and keeps the status."""
        self.ready()
        opinions.promote_ready(self.opinion)
        self.stamp(glue_revision=self.opinion.glue_revision + 1)

        self.assertTrue(opinions.demote_stale(self.opinion))

        self.opinion.refresh_from_db()
        self.assertEqual(self.opinion.status, OpinionReviewStatus.PROCESSING)

    def test_a_row_with_both_objects_stays_ready(self):
        self.ready()
        opinions.promote_ready(self.opinion)

        self.assertFalse(opinions.demote_stale(self.opinion))

        self.opinion.refresh_from_db()
        self.assertEqual(
            self.opinion.status, OpinionReviewStatus.READY_FOR_TEXT_REVIEW
        )

    def test_an_approved_row_is_never_taken_back(self):
        """A person read that text; a new revision needs a new approval."""
        self.ready()
        self.stamp(
            status=OpinionReviewStatus.TEXT_REVIEW_DONE,
            glue_revision=self.opinion.glue_revision + 1,
        )

        self.assertFalse(opinions.demote_stale(self.opinion))

        self.opinion.refresh_from_db()
        self.assertEqual(
            self.opinion.status, OpinionReviewStatus.TEXT_REVIEW_DONE
        )

    def test_the_pass_takes_back_the_rows_a_re_glue_left(self):
        self.ready()
        self.assertEqual(opinions.promote_ready_opinions(), 1)
        self.stamp(glue_revision=self.opinion.glue_revision + 1)

        self.assertEqual(opinions.promote_ready_opinions(), 1)

        self.opinion.refresh_from_db()
        self.assertEqual(self.opinion.status, OpinionReviewStatus.PROCESSING)


class TestThePruneOfOldGlues(TestCase):
    """The glues of a revision below the live one are deleted (#452).

    The bucket is a list of keys; ``list_keys`` and ``delete_objects``
    are the two calls the prune makes.
    """

    def setUp(self):
        self.scan = ScanFactory(status=Status.REDACTION_REVIEW_DONE)
        self.opinion = OpinionFactory(scan=self.scan)
        Opinion.objects.filter(pk=self.opinion.pk).update(
            glue_revision=2,
            redacted_pdf_revision=2,
            ocr_glue_revision=2,
            ensemble_revision=2,
        )
        self.opinion.refresh_from_db()
        self.root = (
            f"{s3_sync.s3_processing_prefix(self.scan)}"
            f"{self.opinion.object_prefix}"
        )
        self.old = [
            f"{self.root}r0/redacted.pdf",
            f"{self.root}r0/dots_mocr.json",
            f"{self.root}r1/manifest.json",
            f"{self.root}r1/ensemble.e3.json",
        ]
        self.kept = [
            f"{self.root}r2/redacted.pdf",
            f"{self.root}r2/ensemble.json",
            f"{self.root}r10/redacted.pdf",
            f"{self.root}approved/r0.e0.j1.t20261001T000000000000Z.json",
            f"{self.root}tag/input-abc.json",
        ]
        self.listing: list[str] | None = self.old + self.kept
        self.deleted: list[str] = []
        for target, side in (
            ("scanning.s3_sync.list_keys", lambda prefix: self.listing),
            ("scanning.s3_sync.delete_objects", self.delete_objects),
        ):
            patcher = patch(target, side_effect=side)
            patcher.start()
            self.addCleanup(patcher.stop)

    def delete_objects(self, keys):
        self.deleted.extend(keys)
        return len(keys)

    def test_the_older_revisions_go_and_nothing_else(self):
        keys = opinions.prune_glues(self.opinion)

        self.assertEqual(sorted(keys), sorted(self.old))
        self.assertEqual(sorted(self.deleted), sorted(self.old))

    def test_a_dry_run_deletes_nothing(self):
        keys = opinions.prune_glues(self.opinion, dry_run=True)

        self.assertEqual(sorted(keys), sorted(self.old))
        self.assertEqual(self.deleted, [])

    def test_a_failed_listing_deletes_nothing(self):
        self.listing = None

        self.assertIsNone(opinions.prune_glues(self.opinion))
        self.assertEqual(self.deleted, [])

    def test_the_promotion_prunes(self):
        self.assertTrue(opinions.promote_ready(self.opinion))

        self.assertEqual(sorted(self.deleted), sorted(self.old))

    def test_a_first_revision_is_promoted_with_no_listing(self):
        """Nothing is older than revision 0, so the tick lists nothing."""
        Opinion.objects.filter(pk=self.opinion.pk).update(
            glue_revision=0,
            redacted_pdf_revision=0,
            ocr_glue_revision=0,
            ensemble_revision=0,
        )
        self.opinion.refresh_from_db()

        with patch("scanning.s3_sync.list_keys") as list_keys:
            self.assertTrue(opinions.promote_ready(self.opinion))

        list_keys.assert_not_called()

    def test_a_row_that_is_not_promoted_prunes_nothing(self):
        """A live revision that is not complete keeps the last one."""
        Opinion.objects.filter(pk=self.opinion.pk).update(
            redacted_pdf_revision=1
        )
        self.opinion.refresh_from_db()

        self.assertFalse(opinions.promote_ready(self.opinion))
        self.assertEqual(self.deleted, [])

    def run_command(self, *args):
        out = StringIO()
        call_command("prune_opinion_glues", *args, stdout=out, stderr=out)
        return out.getvalue()

    def test_the_command_prunes_a_complete_row_and_an_approved_one(self):
        Opinion.objects.filter(pk=self.opinion.pk).update(
            status=OpinionReviewStatus.TEXT_REVIEW_DONE
        )

        output = self.run_command(str(self.scan.pk))

        self.assertIn("deleted 4 object(s)", output)
        self.assertEqual(sorted(self.deleted), sorted(self.old))

    def test_the_command_skips_a_row_whose_revision_is_not_complete(self):
        Opinion.objects.filter(pk=self.opinion.pk).update(ensemble_revision=1)

        output = self.run_command("--all")

        self.assertIn("Deleted 0 object(s)", output)
        self.assertEqual(self.deleted, [])

    def test_the_command_dry_run_counts(self):
        output = self.run_command(str(self.scan.pk), "--dry-run")

        self.assertIn("would delete 4 object(s)", output)
        self.assertEqual(self.deleted, [])
