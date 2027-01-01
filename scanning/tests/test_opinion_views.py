"""The pages of the third review (issue #334), stage 1.

Two groups: the opinions list (``views.opinion_list``) and the review
page of one opinion (``views.opinion_review``). The legacy pipeline's
pages keep their tests in ``test_views.py``, under their new names.
"""

from unittest.mock import patch

from blackletter.models import Label
from django.urls import reverse

from scanning import stats, views
from scanning.factories import (
    OpinionBoundaryFactory,
    OpinionFactory,
    OpinionFindingFactory,
    OpinionScanFactory,
    ReporterFactory,
    ScanFactory,
)
from scanning.models import (
    ApplyRun,
    Issue,
    Opinion,
    OpinionCheck,
    OpinionFindingDismissal,
    OpinionReviewStatus,
    Status,
)
from scanning.tests.test_detections import model_row
from scanning.tests.test_views import ScanningTestCase


class TestOpinionList(ScanningTestCase):
    """The list of the opinions of the new pipeline."""

    def setUp(self):
        self.user = self.make_user()
        self.client.force_login(self.user)
        self.reporter = ReporterFactory(short_name="cal", full_name="Cal")
        self.scan = ScanFactory(reporter=self.reporter, volume=237)
        self.opinion = OpinionFactory(
            scan=self.scan,
            first_printed_page=412,
            last_printed_page=415,
            page_count=4,
            status=OpinionReviewStatus.READY_FOR_TEXT_REVIEW,
        )

    def test_the_login_is_required(self):
        self.client.logout()

        response = self.client.get(reverse("opinion_list"))

        self.assertEqual(response.status_code, 302)

    def test_the_page_lists_the_new_rows(self):
        response = self.client.get(reverse("opinion_list"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["page_obj"]), [self.opinion])
        self.assertContains(response, "237 CAL 412")

    def test_the_page_links_the_legacy_page(self):
        response = self.client.get(reverse("opinion_list"))

        self.assertContains(response, reverse("legacy_opinion_list"))

    def test_a_page_holds_twenty_rows(self):
        """A corpus-wide status filter timed out at fifty rows a page
        (#598)."""
        from scanning.views import OPINIONS_PER_PAGE

        self.assertEqual(OPINIONS_PER_PAGE, 20)
        for page in range(500, 500 + 4 * OPINIONS_PER_PAGE, 4):
            OpinionFactory(
                scan=self.scan,
                first_printed_page=page,
                last_printed_page=page + 3,
                page_count=4,
                status=OpinionReviewStatus.READY_FOR_TEXT_REVIEW,
            )
        query = {"status": OpinionReviewStatus.READY_FOR_TEXT_REVIEW}

        first = self.client.get(reverse("opinion_list"), query)
        second = self.client.get(reverse("opinion_list"), {**query, "page": 2})

        self.assertEqual(len(first.context["page_obj"]), OPINIONS_PER_PAGE)
        self.assertEqual(len(second.context["page_obj"]), 1)
        self.assertEqual(first.context["page_obj"].paginator.num_pages, 2)

    def test_the_list_leaves_the_volumes_caches_on_disk(self):
        """The join repeated the scan's OCR cache on each of fifty rows,
        and a page of one volume's opinions took minutes on a starved
        database (#582). No query of the page reads a cache column, so
        no reader loads the deferred field row by row either."""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from scanning.models import Scan
        from scanning.tests.test_views import large_scan_columns

        for page in (420, 430):
            OpinionFactory(
                scan=self.scan,
                first_printed_page=page,
                last_printed_page=page + 3,
                page_count=4,
            )

        for query in ({}, {"scan": self.scan.pk}, {"volume": 237}):
            with self.subTest(query=query):
                with CaptureQueriesContext(connection) as captured:
                    response = self.client.get(reverse("opinion_list"), query)

                self.assertEqual(response.status_code, 200)
                rows = list(response.context["page_obj"])
                self.assertEqual(len(rows), 3)
                for row in rows:
                    self.assertLessEqual(
                        set(Scan.LARGE_FIELDS), row.scan.get_deferred_fields()
                    )
                self.assertEqual(large_scan_columns(captured), [])

    def test_the_blocking_review_leaves_the_volumes_caches_on_disk(self):
        """The blocking review reads the list's query (#582)."""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from scanning.tests.test_views import large_scan_columns

        with CaptureQueriesContext(connection) as captured:
            response = self.client.get(
                reverse("opinion_blocking_review"), {"scan": self.scan.pk}
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(large_scan_columns(captured), [])

    def test_the_scan_filter_narrows_the_list(self):
        other = OpinionFactory()

        response = self.client.get(
            reverse("opinion_list"), {"scan": self.scan.pk}
        )

        rows = list(response.context["page_obj"])
        self.assertIn(self.opinion, rows)
        self.assertNotIn(other, rows)

    def test_the_reporter_filter_narrows_the_list(self):
        other = OpinionFactory()

        response = self.client.get(
            reverse("opinion_list"), {"reporter": self.reporter.pk}
        )

        rows = list(response.context["page_obj"])
        self.assertIn(self.opinion, rows)
        self.assertNotIn(other, rows)

    def test_the_volume_filter_narrows_the_list(self):
        other = OpinionFactory(scan=ScanFactory(volume=238))

        response = self.client.get(reverse("opinion_list"), {"volume": "237"})

        rows = list(response.context["page_obj"])
        self.assertIn(self.opinion, rows)
        self.assertNotIn(other, rows)

    def test_the_page_filter_keeps_the_opinions_that_print_the_page(self):
        """A page inside an opinion finds it, not only its first page."""
        before = OpinionFactory(
            scan=self.scan, first_printed_page=400, last_printed_page=412
        )
        after = OpinionFactory(
            scan=self.scan, first_printed_page=415, last_printed_page=420
        )
        away = OpinionFactory(
            scan=self.scan, first_printed_page=421, last_printed_page=430
        )

        for page, kept in (
            ("412", [before, self.opinion]),
            ("414", [self.opinion]),
            ("415", [self.opinion, after]),
        ):
            with self.subTest(page=page):
                response = self.client.get(
                    reverse("opinion_list"),
                    {"scan": self.scan.pk, "printed_page": page},
                )

                self.assertEqual(list(response.context["page_obj"]), kept)
                self.assertNotIn(away, response.context["page_obj"])
                self.assertEqual(
                    response.context["current_printed_page"], page
                )

    def test_the_page_filter_narrows_a_reporter_and_a_volume_number(self):
        other = OpinionFactory(
            scan=ScanFactory(volume=238),
            first_printed_page=412,
            last_printed_page=415,
        )

        for query in ({"reporter": self.reporter.pk}, {"volume": "237"}):
            with self.subTest(query=query):
                response = self.client.get(
                    reverse("opinion_list"), {**query, "printed_page": "413"}
                )

                rows = list(response.context["page_obj"])
                self.assertEqual(rows, [self.opinion])
                self.assertNotIn(other, rows)

    def test_the_page_filter_alone_reads_every_volume(self):
        other = OpinionFactory(
            scan=ScanFactory(volume=238),
            first_printed_page=410,
            last_printed_page=413,
        )
        away = OpinionFactory(
            scan=self.scan, first_printed_page=416, last_printed_page=420
        )

        response = self.client.get(
            reverse("opinion_list"), {"printed_page": "413"}
        )

        self.assertEqual(
            list(response.context["page_obj"]), [other, self.opinion]
        )
        self.assertNotIn(away, response.context["page_obj"])

    def test_a_page_that_is_not_a_number_is_refused(self):
        for value in ("notanumber", "\u00b2"):
            with self.subTest(value=value):
                response = self.client.get(
                    reverse("opinion_list"),
                    {"scan": self.scan.pk, "printed_page": value},
                )

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["current_printed_page"], "")
                self.assertContains(response, "Page must be a number.")

    def test_the_pagination_links_carry_the_page_filter(self):
        """The pagination's own ``page`` is another parameter."""
        for index in range(1, views.OPINIONS_PER_PAGE + 1):
            OpinionFactory(
                scan=self.scan,
                first_printed_page=412,
                last_printed_page=412,
                index_in_page=index,
            )

        response = self.client.get(
            reverse("opinion_list"),
            {"scan": self.scan.pk, "printed_page": "412"},
        )

        self.assertContains(response, "&printed_page=412")

    def test_the_status_filter_narrows_the_list(self):
        other = OpinionFactory(
            scan=self.scan, status=OpinionReviewStatus.PROCESSING
        )

        response = self.client.get(
            reverse("opinion_list"),
            {"status": OpinionReviewStatus.READY_FOR_TEXT_REVIEW},
        )

        rows = list(response.context["page_obj"])
        self.assertIn(self.opinion, rows)
        self.assertNotIn(other, rows)

    def test_the_pictures_filter_keeps_the_texts_that_hold_one(self):
        with_picture = OpinionFactory(scan=self.scan, figure_digest="abc")

        response = self.client.get(reverse("opinion_list"), {"pictures": "1"})

        rows = list(response.context["page_obj"])
        self.assertIn(with_picture, rows)
        self.assertNotIn(self.opinion, rows)
        self.assertTrue(response.context["current_pictures"])

    def test_the_no_pictures_filter_keeps_the_texts_that_hold_none(self):
        with_picture = OpinionFactory(scan=self.scan, figure_digest="abc")

        response = self.client.get(
            reverse("opinion_list"), {"no_pictures": "1"}
        )

        rows = list(response.context["page_obj"])
        self.assertIn(self.opinion, rows)
        self.assertNotIn(with_picture, rows)
        self.assertTrue(response.context["current_no_pictures"])
        self.assertContains(response, "No pictures")

    def _tagged(self):
        """An approved opinion whose spans are over its approved text."""
        return OpinionFactory(
            scan=self.scan,
            status=OpinionReviewStatus.TEXT_REVIEW_DONE,
            approved_text_key="approved/r1.e0.json",
            tagged_text_key="approved/r1.e0.json",
            tag_key="tag/spans-r1.json",
        )

    def test_the_tagged_filter_keeps_the_texts_tagged_now(self):
        tagged = self._tagged()
        # Approved again since its run: its spans are over an older text.
        stale = OpinionFactory(
            scan=self.scan,
            status=OpinionReviewStatus.TEXT_REVIEW_DONE,
            approved_text_key="approved/r2.e0.json",
            tagged_text_key="approved/r1.e0.json",
            tag_key="tag/spans-r1.json",
        )
        # The text keys agree, and no spans were placed: not written
        # (``tagger.is_written``).
        no_spans = OpinionFactory(
            scan=self.scan,
            status=OpinionReviewStatus.TEXT_REVIEW_DONE,
            approved_text_key="approved/r1.e0.json",
            tagged_text_key="approved/r1.e0.json",
        )

        response = self.client.get(reverse("opinion_list"), {"tagged": "1"})

        rows = list(response.context["page_obj"])
        self.assertIn(tagged, rows)
        self.assertNotIn(stale, rows)
        self.assertNotIn(no_spans, rows)
        self.assertNotIn(self.opinion, rows)
        self.assertTrue(response.context["current_tagged"])

    def test_the_untagged_filter_keeps_every_other_text(self):
        tagged = self._tagged()

        response = self.client.get(reverse("opinion_list"), {"tagged": "0"})

        rows = list(response.context["page_obj"])
        self.assertIn(self.opinion, rows)
        self.assertNotIn(tagged, rows)
        self.assertTrue(response.context["current_untagged"])
        self.assertContains(response, "Not tagged")

    def test_the_pages_keep_the_tagged_filter(self):
        for _ in range(views.OPINIONS_PER_PAGE + 1):
            OpinionFactory(scan=self.scan)

        response = self.client.get(reverse("opinion_list"), {"tagged": "0"})

        self.assertContains(response, "&tagged=0")

    def test_the_old_address_of_a_twin_still_filters(self):
        """A link or a bookmark of the checkbox the dropdown replaced."""
        tagged = self._tagged()

        response = self.client.get(reverse("opinion_list"), {"untagged": "1"})

        self.assertNotIn(tagged, list(response.context["page_obj"]))
        self.assertTrue(response.context["current_untagged"])

    def test_the_dropdowns_offer_each_side(self):
        with_picture = OpinionFactory(scan=self.scan, figure_digest="abc")

        response = self.client.get(reverse("opinion_list"), {"pictures": "0"})

        rows = list(response.context["page_obj"])
        self.assertIn(self.opinion, rows)
        self.assertNotIn(with_picture, rows)
        self.assertTrue(response.context["current_no_pictures"])

    def test_the_non_blocking_filter_drops_an_open_blocking_card(self):
        """A warning or a dismissed error holds no approval back."""
        blocked = OpinionFactory(scan=self.scan)
        OpinionFindingFactory(opinion=blocked, severity=Issue.Severity.ERROR)
        OpinionFindingFactory(
            opinion=self.opinion, severity=Issue.Severity.WARNING
        )

        response = self.client.get(
            reverse("opinion_list"), {"non_blocking": "1"}
        )

        rows = list(response.context["page_obj"])
        self.assertIn(self.opinion, rows)
        self.assertNotIn(blocked, rows)
        self.assertTrue(response.context["current_non_blocking"])
        self.assertContains(response, "Non blocking")

    def test_the_sort_orders_by_the_open_cards(self):
        """The count of the Warnings column, a dismissed card left out."""
        many = OpinionFactory(scan=self.scan, first_printed_page=500)
        for page in (1, 2, 3):
            OpinionFindingFactory(opinion=many, page_in_opinion=page)
        one = OpinionFactory(scan=self.scan, first_printed_page=600)
        OpinionFindingFactory(opinion=one)
        address = reverse("opinion_list")

        most = self.client.get(
            address, {"scan": self.scan.pk, "sort": "-warnings"}
        )
        fewest = self.client.get(
            address, {"scan": self.scan.pk, "sort": "warnings"}
        )

        self.assertEqual(
            list(most.context["page_obj"]), [many, one, self.opinion]
        )
        self.assertEqual(
            list(fewest.context["page_obj"]), [self.opinion, one, many]
        )
        self.assertEqual(most.context["current_sort"], "-warnings")

    def test_the_sort_keeps_the_page_order_of_a_tie(self):
        """Opinions with the same count stay in the list's own order."""
        later = OpinionFactory(scan=self.scan, first_printed_page=900)
        earlier = OpinionFactory(scan=self.scan, first_printed_page=100)

        response = self.client.get(
            reverse("opinion_list"),
            {"scan": self.scan.pk, "sort": "-warnings"},
        )

        self.assertEqual(
            list(response.context["page_obj"]),
            [earlier, self.opinion, later],
        )

    def test_the_sort_takes_a_status_alone(self):
        response = self.client.get(
            reverse("opinion_list"),
            {
                "status": OpinionReviewStatus.READY_FOR_TEXT_REVIEW,
                "sort": "-warnings",
            },
        )

        self.assertEqual(response.context["current_sort"], "-warnings")

    def test_the_sort_is_refused_past_its_cap(self):
        """No index serves the order, so the list it takes is bounded."""
        newer = OpinionFactory(scan=self.scan, first_printed_page=900)
        OpinionFindingFactory(opinion=self.opinion)

        with patch.object(views, "OPINION_SORT_MAX_ROWS", 1):
            response = self.client.get(
                reverse("opinion_list"),
                {"scan": self.scan.pk, "sort": "-warnings"},
            )

        self.assertEqual(
            list(response.context["page_obj"]), [self.opinion, newer]
        )
        self.assertEqual(response.context["current_sort"], "")
        self.assertContains(response, views.OPINION_SORT_SCOPE_MESSAGE)

    def test_a_volume_that_is_not_a_number_is_refused(self):
        response = self.client.get(
            reverse("opinion_list"), {"volume": "notanumber"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["current_volume"], "")
        self.assertContains(response, "Volume must be a number.")

    def test_a_reporter_that_is_not_a_number_is_ignored(self):
        response = self.client.get(
            reverse("opinion_list"), {"reporter": "notanumber"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["page_obj"]), [self.opinion])

    def test_a_digit_that_is_not_a_decimal_is_refused(self):
        """``str.isdigit`` is true for a character ``int`` refuses.

        ``"\u00b2".isdigit()`` is true, ``int("\u00b2")`` raises, and
        Django re-raises that ``ValueError``, so the old guard gave an
        unhandled 500 on each of the three integer filters.
        """
        for name in ("scan", "reporter", "volume"):
            with self.subTest(name=name):
                response = self.client.get(
                    reverse("opinion_list"), {name: "\u00b2"}
                )

                self.assertEqual(response.status_code, 200)

    def test_one_scan_reads_in_page_order_and_the_corpus_newest_first(self):
        """The order never crosses a table: a scan's opinions by page
        and index, a reporter's scan by scan, the whole list by id."""
        later_volume = ScanFactory(reporter=self.reporter, volume=238)
        rows = [
            OpinionFactory(scan=later_volume, first_printed_page=1),
            OpinionFactory(
                scan=self.scan, first_printed_page=412, index_in_page=1
            ),
            OpinionFactory(scan=self.scan, first_printed_page=9),
        ]
        by_scan = self.client.get(
            reverse("opinion_list"), {"scan": self.scan.pk}
        )
        self.assertEqual(
            [row.pk for row in by_scan.context["page_obj"]],
            [rows[2].pk, self.opinion.pk, rows[1].pk],
        )
        by_reporter = self.client.get(
            reverse("opinion_list"), {"reporter": self.reporter.pk}
        )
        self.assertEqual(
            [row.pk for row in by_reporter.context["page_obj"]],
            [rows[2].pk, self.opinion.pk, rows[1].pk, rows[0].pk],
        )
        whole = self.client.get(reverse("opinion_list"))
        self.assertEqual(
            [row.pk for row in whole.context["page_obj"]],
            sorted((r.pk for r in rows + [self.opinion]), reverse=True),
        )

    def test_the_scan_filter_offers_the_scanned_volumes(self):
        """Every scan with an opinion, grouped under its reporter, and no
        scan without one."""
        empty = ScanFactory(reporter=self.reporter, volume=1)
        response = self.client.get(reverse("opinion_list"))
        choices = response.context["scan_choices"]
        name = self.reporter.cite_name
        self.assertEqual(
            choices,
            [
                (
                    name,
                    [(str(self.scan.pk), f"237 {name} · scan {self.scan.pk}")],
                )
            ],
        )
        values = [value for _, volumes in choices for value, _ in volumes]
        self.assertNotIn(str(empty.pk), values)
        self.assertContains(response, f'<optgroup label="{name}">')
        self.assertContains(response, 'name="scan"')
        self.assertContains(response, "All volumes")
        narrowed = self.client.get(
            reverse("opinion_list"), {"scan": self.scan.pk}
        )
        self.assertContains(narrowed, f'value="{self.scan.pk}" selected')

    def test_the_scan_filter_sorts_by_reporter_then_volume(self):
        """A reporter's volumes in number order, the reporters by name."""
        other = ReporterFactory(short_name="aaa", full_name="Aaa Reports")
        for volume in (10, 9):
            OpinionFactory(
                scan=ScanFactory(reporter=self.reporter, volume=volume)
            )
        OpinionFactory(scan=ScanFactory(reporter=other, volume=5))

        choices = self.client.get(reverse("opinion_list")).context[
            "scan_choices"
        ]

        names = [name for name, _ in choices]
        self.assertEqual(names, sorted(names, key=str.lower))
        mine = dict(choices)[self.reporter.cite_name]
        self.assertEqual(
            [label.split()[0] for _, label in mine], ["9", "10", "237"]
        )

    def test_the_ordering_is_total(self):
        """Two scans of one reporter and volume tie on the four keys
        above the pk, so a paginated walk could show one opinion twice
        and another not at all."""
        twin = ScanFactory(reporter=self.reporter, volume=237)
        OpinionFactory(
            scan=twin,
            first_printed_page=412,
            last_printed_page=415,
            page_count=4,
        )

        response = self.client.get(reverse("opinion_list"))

        rows = list(response.context["page_obj"])
        self.assertEqual(
            [row.pk for row in rows],
            sorted((r.pk for r in rows), reverse=True),
        )

    def test_the_row_links_carry_the_filters(self):
        response = self.client.get(
            reverse("opinion_list"), {"scan": self.scan.pk}
        )

        self.assertContains(
            response,
            "{}?scan={}".format(
                reverse("opinion_review", kwargs={"pk": self.opinion.pk}),
                self.scan.pk,
            ),
        )

    def test_the_row_carries_its_warning_count(self):
        OpinionFindingFactory(opinion=self.opinion)
        OpinionFindingFactory(
            opinion=self.opinion,
            page_in_opinion=None,
            check_name=OpinionCheck.ORPHANED_OPINION,
        )

        response = self.client.get(reverse("opinion_list"))

        row = response.context["page_obj"][0]
        self.assertEqual(row.open_findings, 2)
        self.assertEqual(row.stale_findings, 1)

    def test_an_opinion_with_no_finding_reads_zero(self):
        response = self.client.get(reverse("opinion_list"))

        row = response.context["page_obj"][0]
        self.assertEqual((row.open_findings, row.stale_findings), (0, 0))

    def tag(self, status=OpinionReviewStatus.TEXT_REVIEW_DONE):
        """Give the opinion an approved text and its spans."""
        key = "processing/1/jobs/opinions/412.0/approved/r0.e0.j1.t1.json"
        Opinion.objects.filter(pk=self.opinion.pk).update(
            status=status,
            approved_text_key=key,
            tagged_text_key=key,
            tag_key="processing/1/jobs/opinions/412.0/tag/spans.json",
        )

    def xml_url(self):
        return reverse(
            "opinion_final_xml",
            kwargs={"pk": self.scan.pk, "opinion_pk": self.opinion.pk},
        )

    def test_a_tagged_opinion_links_its_final_xml(self):
        self.tag()

        response = self.client.get(
            reverse("opinion_list"),
            {"status": OpinionReviewStatus.TEXT_REVIEW_DONE},
        )

        self.assertContains(response, self.xml_url())

    def test_an_opinion_with_no_spans_links_no_final_xml(self):
        Opinion.objects.filter(pk=self.opinion.pk).update(
            status=OpinionReviewStatus.TEXT_REVIEW_DONE
        )

        response = self.client.get(reverse("opinion_list"))

        self.assertNotContains(response, self.xml_url())

    def test_a_reopened_opinion_links_no_final_xml(self):
        """The rule of the review page's link: the text review is done."""
        self.tag(status=OpinionReviewStatus.READY_FOR_TEXT_REVIEW)

        response = self.client.get(reverse("opinion_list"))

        self.assertNotContains(response, self.xml_url())

    def test_the_badge_costs_no_query_per_row(self):
        """The count is one grouped query, whatever the row count."""
        for index in range(4):
            OpinionFactory(
                scan=self.scan,
                first_printed_page=500 + index,
                index_in_page=0,
            )
        # One more than before: the scan filter's choices, one query
        # over the scans whatever the row count.
        with self.assertNumQueries(8):
            self.client.get(reverse("opinion_list"))

        for index in range(20):
            OpinionFactory(
                scan=self.scan,
                first_printed_page=600 + index,
                index_in_page=0,
            )
        with self.assertNumQueries(8):
            self.client.get(reverse("opinion_list"))

    def pictured(self):
        """A run, and the opinion over its pages 3 to 5 (indexes 2-4)."""
        run = ApplyRun.objects.create(scan=self.scan, number=1)
        Opinion.objects.filter(pk=self.opinion.pk).update(
            apply_run=run, start_page_index=2, end_page_index=4
        )
        return run

    def test_the_pictures_column_counts_review_2s_image_boxes(self):
        run = self.pictured()
        for page in (2, 4):
            model_row(
                self.scan,
                apply_run=run,
                page_index=page,
                label="IMAGE",
                label_id=int(Label.IMAGE),
            )
        # Outside the span, another label, and a box the curator
        # dismissed: none of them is a picture of this opinion.
        model_row(
            self.scan, apply_run=run, page_index=5, label="IMAGE", label_id=8
        )
        model_row(self.scan, apply_run=run, page_index=3)
        model_row(
            self.scan,
            apply_run=run,
            page_index=3,
            label="IMAGE",
            label_id=int(Label.IMAGE),
            active=False,
        )

        response = self.client.get(reverse("opinion_list"))

        row = response.context["page_obj"][0]
        self.assertEqual(row.pictures, 2)
        self.assertContains(response, ">Pictures</th>")

    def test_a_junk_box_is_no_picture(self):
        """The column counts the glue's pictures: a box the junk rule
        drops from every screen is not one."""
        run = self.pictured()
        row = model_row(
            self.scan,
            apply_run=run,
            page_index=3,
            label="IMAGE",
            label_id=int(Label.IMAGE),
        )

        def drop(entries):
            entries[:] = [e for e in entries if e.get("id") != row.pk]
            return {row.pk}, 0

        with patch("scanning.services.drop_junk_entries", side_effect=drop):
            response = self.client.get(reverse("opinion_list"))

        self.assertEqual(response.context["page_obj"][0].pictures, 0)

    def test_an_opinion_with_no_picture_shows_a_dash(self):
        self.pictured()

        response = self.client.get(reverse("opinion_list"))

        self.assertEqual(response.context["page_obj"][0].pictures, 0)

    def test_the_pictures_cost_one_query_per_page(self):
        run = self.pictured()
        for index in range(4):
            OpinionFactory(
                scan=self.scan,
                first_printed_page=500 + index,
                index_in_page=0,
                apply_run=run,
            )
        with self.assertNumQueries(9):
            self.client.get(reverse("opinion_list"))

        for index in range(20):
            OpinionFactory(
                scan=self.scan,
                first_printed_page=600 + index,
                index_in_page=0,
                apply_run=run,
            )
        with self.assertNumQueries(9):
            self.client.get(reverse("opinion_list"))


class TestOpinionReview(ScanningTestCase):
    """The review page of one opinion."""

    def setUp(self):
        self.user = self.make_user()
        self.client.force_login(self.user)
        self.reporter = ReporterFactory(short_name="cal", full_name="Cal")
        self.scan = ScanFactory(reporter=self.reporter, volume=237)
        self.opinion = OpinionFactory(
            scan=self.scan,
            first_printed_page=412,
            last_printed_page=415,
            page_count=4,
            status=OpinionReviewStatus.READY_FOR_TEXT_REVIEW,
        )
        self.url = reverse("opinion_review", kwargs={"pk": self.opinion.pk})

    def test_the_login_is_required(self):
        self.client.logout()

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)

    def test_an_opinion_that_does_not_exist_is_a_404(self):
        response = self.client.get(
            reverse("opinion_review", kwargs={"pk": self.opinion.pk + 1000})
        )

        self.assertEqual(response.status_code, 404)

    def test_the_page_names_the_opinion(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "237 CAL 412")
        self.assertContains(response, "Ready for text review")

    def test_the_page_shows_the_findings(self):
        OpinionFindingFactory(
            opinion=self.opinion,
            page_in_opinion=1,
            message="The engines do not agree.",
        )

        response = self.client.get(self.url)

        self.assertEqual(len(response.context["findings"]), 1)
        self.assertEqual(response.context["open_findings"], 1)
        self.assertContains(response, "The engines do not agree.")
        self.assertContains(response, "page 2 of the opinion")

    def test_a_finding_of_the_whole_opinion_says_so(self):
        OpinionFindingFactory(
            opinion=self.opinion,
            page_in_opinion=None,
            check_name=OpinionCheck.ORPHANED_OPINION,
        )

        response = self.client.get(self.url)

        self.assertContains(response, "the whole opinion")
        self.assertContains(response, "not applied")

    def test_a_dismissed_finding_does_not_count_as_open(self):
        dismissal = OpinionFindingDismissal.objects.create(
            opinion=self.opinion,
            page_in_opinion=0,
            check_name=OpinionCheck.ENGINES_DISAGREE,
        )
        OpinionFindingFactory(opinion=self.opinion, dismissal=dismissal)

        response = self.client.get(self.url)

        self.assertEqual(response.context["open_findings"], 0)
        self.assertContains(response, "dismissed")

    def dismiss_url(self, finding):
        return reverse(
            "dismiss_opinion_finding",
            kwargs={
                "pk": self.scan.pk,
                "opinion_pk": self.opinion.pk,
                "finding_pk": finding.pk,
            },
        )

    def test_an_open_card_offers_the_dismissal(self):
        """The template writes the address the script posts (#419)."""
        finding = OpinionFindingFactory(opinion=self.opinion)

        response = self.client.get(self.url)

        self.assertContains(
            response, f'data-dismiss-url="{self.dismiss_url(finding)}"'
        )
        self.assertNotContains(response, "data-restore-url=")

    def test_a_dismissed_card_offers_the_undo(self):
        dismissal = OpinionFindingDismissal.objects.create(
            opinion=self.opinion,
            page_in_opinion=0,
            check_name=OpinionCheck.ENGINES_DISAGREE,
        )
        finding = OpinionFindingFactory(
            opinion=self.opinion, dismissal=dismissal
        )

        response = self.client.get(self.url)

        restore = reverse(
            "restore_opinion_finding",
            kwargs={
                "pk": self.scan.pk,
                "opinion_pk": self.opinion.pk,
                "finding_pk": finding.pk,
            },
        )
        self.assertContains(response, f'data-restore-url="{restore}"')
        self.assertNotContains(response, "data-dismiss-url=")

    def test_a_stale_card_offers_no_dismissal(self):
        OpinionFindingFactory(
            opinion=self.opinion,
            page_in_opinion=None,
            check_name=OpinionCheck.ORPHANED_OPINION,
        )

        response = self.client.get(self.url)

        self.assertNotContains(response, "data-dismiss-url=")

    def test_an_opinion_not_ready_offers_no_dismissal(self):
        """The endpoint refuses it, so the page offers no button (the
        rule of the step-1 bar, #151)."""
        for status in (
            OpinionReviewStatus.PROCESSING,
            OpinionReviewStatus.TEXT_REVIEW_DONE,
            OpinionReviewStatus.ERROR,
        ):
            with self.subTest(status=status):
                Opinion.objects.filter(pk=self.opinion.pk).update(
                    status=status
                )
                OpinionFindingFactory(opinion=self.opinion)

                response = self.client.get(self.url)

                self.assertNotContains(response, "data-dismiss-url=")

    def test_the_page_offers_no_approval(self):
        """The approval comes with the review that closes an opinion
        (#334)."""
        response = self.client.get(self.url)

        self.assertNotContains(response, "The opinion text is correct")

    def test_the_cards_the_approval_waits_on_come_first(self):
        """Two lists (#419): the ERROR and stale cards, then the
        warnings, and a dismissed card at the end of its list."""
        warning = OpinionFindingFactory(opinion=self.opinion)
        dismissal = OpinionFindingDismissal.objects.create(
            opinion=self.opinion,
            page_in_opinion=0,
            check_name=OpinionCheck.NO_MAJORITY,
        )
        muted = OpinionFindingFactory(
            opinion=self.opinion,
            check_name=OpinionCheck.NO_MAJORITY,
            severity=Issue.Severity.ERROR,
            dismissal=dismissal,
        )
        error = OpinionFindingFactory(
            opinion=self.opinion,
            page_in_opinion=1,
            check_name=OpinionCheck.SINGLE_ENGINE,
            severity=Issue.Severity.ERROR,
        )
        stale = OpinionFindingFactory(
            opinion=self.opinion,
            page_in_opinion=None,
            check_name=OpinionCheck.ORPHANED_OPINION,
        )

        response = self.client.get(self.url)

        to_check = [row.pk for row in response.context["to_check"]]
        self.assertEqual(to_check[-1], muted.pk)
        self.assertEqual(set(to_check), {muted.pk, error.pk, stale.pk})
        self.assertEqual(
            [row.pk for row in response.context["warnings"]], [warning.pk]
        )
        self.assertEqual(response.context["open_to_check"], 2)
        self.assertEqual(response.context["open_warnings"], 1)
        self.assertContains(response, "Check these before the approval")
        # The walk buttons count their cards through the cards
        # endpoint: the numbers above are findings, and a page makes
        # a card per open word or gap.
        self.assertEqual(
            response.context["cards_url"],
            reverse(
                "opinion_blocking_cards",
                kwargs={"pk": self.scan.pk, "opinion_pk": self.opinion.pk},
            ),
        )
        self.assertContains(response, 'data-card-level="blocking"')
        self.assertContains(response, 'data-card-level="warning"')

    def test_the_back_link_keeps_the_filters(self):
        response = self.client.get(self.url, {"scan": self.scan.pk})

        self.assertEqual(
            response.context["list_query"], f"scan={self.scan.pk}"
        )
        self.assertContains(
            response,
            f"{reverse('opinion_list')}?scan={self.scan.pk}",
        )

    def test_an_error_shows_its_reason(self):
        self.opinion.status = OpinionReviewStatus.ERROR
        self.opinion.error_message = "The glue failed."
        self.opinion.save(update_fields=["status", "error_message"])

        response = self.client.get(self.url)

        self.assertContains(response, "The glue failed.")
        # The four alert classes are alert-success, alert-info,
        # alert-warning and alert-danger. There is no alert-error.
        self.assertContains(response, "alert-danger")


class TestTheRedactedPdfPanel(ScanningTestCase):
    """The left column of the review page (#334/#336/#365)."""

    def setUp(self):
        self.user = self.make_user()
        self.client.force_login(self.user)
        self.scan = ScanFactory()
        self.opinion = OpinionFactory(
            scan=self.scan,
            status=OpinionReviewStatus.READY_FOR_TEXT_REVIEW,
        )
        self.url = reverse("opinion_review", kwargs={"pk": self.opinion.pk})
        self.pdf_url = reverse(
            "serve_opinion_pdf",
            kwargs={"pk": self.scan.pk, "opinion_pk": self.opinion.pk},
        )

    def _write_the_pdf(self):
        """Stamp the row as the PDF pass does, and read it back."""
        Opinion.objects.filter(pk=self.opinion.pk).update(
            redacted_pdf_revision=self.opinion.glue_revision
        )

    def test_a_written_pdf_gives_the_column_the_viewer_draws(self):
        """The 302 route stays the download; pdf.js reads the JSON one.

        A browser judges the CORS rules of a redirected request
        differently from a direct one, so the viewer asks
        ``opinion_pdf_url`` for a presigned GET (#365).
        """
        self._write_the_pdf()

        response = self.client.get(self.url)

        self.assertEqual(response.context["redacted_pdf_url"], self.pdf_url)
        self.assertContains(response, 'id="opinion-pages"')
        self.assertContains(response, f'href="{self.pdf_url}"')
        self.assertContains(response, "Download")
        self.assertNotContains(response, "<iframe")

    def test_a_pdf_of_an_older_revision_is_not_shown(self):
        """The stamp must name the live revision, the one rule of #336."""
        Opinion.objects.filter(pk=self.opinion.pk).update(
            redacted_pdf_revision=0, glue_revision=1
        )

        response = self.client.get(self.url)

        self.assertEqual(response.context["redacted_pdf_url"], "")
        self.assertContains(response, "The redacted PDF is not written yet.")

    def test_an_unwritten_pdf_gets_no_column(self):
        response = self.client.get(self.url)

        self.assertEqual(response.context["redacted_pdf_url"], "")
        self.assertNotContains(response, 'id="opinion-pages"')
        self.assertNotContains(response, "<iframe")

    def test_the_page_still_makes_no_s3_call(self):
        """The three ledgers are rows, and the browser reads the bucket."""
        self._write_the_pdf()

        with patch("scanning.s3_sync.s3_active") as active:
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        active.assert_not_called()

    def test_only_a_staff_reader_gets_the_files_link(self):
        files_url = reverse(
            "opinion_file_index",
            kwargs={"pk": self.scan.pk, "opinion_pk": self.opinion.pk},
        )

        response = self.client.get(self.url)
        self.assertNotContains(response, files_url)

        self.client.force_login(self.make_staff_user())
        response = self.client.get(self.url)
        self.assertContains(response, files_url)


class TestTheTextColumn(ScanningTestCase):
    """The text of the OCR ensemble on the review page (#365)."""

    def setUp(self):
        self.user = self.make_user()
        self.client.force_login(self.user)
        self.scan = ScanFactory()
        self.opinion = OpinionFactory(
            scan=self.scan,
            page_count=3,
            status=OpinionReviewStatus.READY_FOR_TEXT_REVIEW,
        )
        self.url = reverse("opinion_review", kwargs={"pk": self.opinion.pk})

    def _stamp(self, **fields):
        """Write one ledger of the row, as a pass does."""
        Opinion.objects.filter(pk=self.opinion.pk).update(**fields)

    def _glue_the_documents(self):
        self._stamp(ocr_glue_revision=self.opinion.glue_revision)

    def _write_the_text(self):
        self._glue_the_documents()
        self._stamp(ensemble_revision=self.opinion.glue_revision)

    def test_the_page_carries_the_three_addresses(self):
        response = self.client.get(self.url)

        context = response.context
        for name, key in (
            ("opinion_pdf_url", "pdf_url_endpoint"),
            ("opinion_ensemble_url", "ensemble_url_endpoint"),
            ("rerun_opinion_ensemble", "rerun_url"),
        ):
            address = reverse(
                name,
                kwargs={
                    "pk": self.scan.pk,
                    "opinion_pk": self.opinion.pk,
                },
            )
            self.assertEqual(context[key], address)
            self.assertContains(response, address)

    def test_the_viewer_is_loaded(self):
        response = self.client.get(self.url)

        self.assertContains(response, "viewer_step3.js")
        self.assertContains(response, 'id="opinion-review"')

    def test_a_written_ensemble_gives_the_column(self):
        self._write_the_text()

        response = self.client.get(self.url)

        self.assertTrue(response.context["ensemble_written"])
        self.assertContains(response, 'id="opinion-text"')

    def test_an_unwritten_ensemble_says_the_daemon_writes_it(self):
        self._glue_the_documents()

        response = self.client.get(self.url)

        self.assertFalse(response.context["ensemble_written"])
        self.assertNotContains(response, 'id="opinion-text"')
        self.assertContains(
            response, "The text of this opinion is not written yet."
        )

    def test_an_ensemble_of_an_older_revision_is_not_the_text(self):
        """Both stamps must name the live revision, the one rule."""
        self._write_the_text()
        self._stamp(glue_revision=1)

        response = self.client.get(self.url)

        self.assertFalse(response.context["ensemble_written"])

    def test_no_ocr_document_says_so_instead(self):
        response = self.client.get(self.url)

        self.assertFalse(response.context["ocr_written"])
        self.assertContains(
            response,
            "The OCR documents of this opinion are not written yet.",
        )

    def test_the_button_appears_once_the_documents_are_glued(self):
        self._glue_the_documents()

        response = self.client.get(self.url)

        self.assertTrue(response.context["can_rerun"])
        self.assertContains(response, 'id="rerun-ensemble"')

    def test_the_button_waits_for_the_documents(self):
        """A control the endpoint would refuse never appears (#151)."""
        response = self.client.get(self.url)

        self.assertFalse(response.context["can_rerun"])
        self.assertNotContains(response, 'id="rerun-ensemble"')

    def test_an_approved_opinion_gets_no_button(self):
        self._glue_the_documents()
        self._stamp(status=OpinionReviewStatus.TEXT_REVIEW_DONE)

        response = self.client.get(self.url)

        self.assertFalse(response.context["can_rerun"])
        self.assertNotContains(response, 'id="rerun-ensemble"')

    def test_a_finding_card_names_its_page(self):
        OpinionFindingFactory(
            opinion=self.opinion,
            page_in_opinion=2,
            check_name=OpinionCheck.ENGINES_DISAGREE,
        )

        response = self.client.get(self.url)

        self.assertContains(response, 'data-page="2"')

    def test_a_finding_of_the_whole_opinion_names_no_page(self):
        OpinionFindingFactory(
            opinion=self.opinion,
            page_in_opinion=None,
            check_name=OpinionCheck.ORPHANED_OPINION,
        )

        response = self.client.get(self.url)

        self.assertNotContains(response, "data-page=")

    def test_the_page_makes_no_s3_call(self):
        """The three ledgers are rows; the browser reads the bucket."""
        self._write_the_text()

        with patch("scanning.s3_sync.s3_active") as active:
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        active.assert_not_called()


class TestOpinionFileIndex(ScanningTestCase):
    """The ``files`` index of one opinion (#334)."""

    def setUp(self):
        self.client.force_login(self.make_user())
        self.scan = ScanFactory()
        # A run that was read with dots.mocr and not with Mistral, the
        # shape of every volume today: the stage is switched off (#191).
        self.run = ApplyRun.objects.create(
            scan=self.scan, number=1, ocr_key="processing/1/a1/ocr.json"
        )
        self.opinion = OpinionFactory(
            scan=self.scan, first_printed_page=11, apply_run=self.run
        )
        self.url = reverse(
            "opinion_file_index",
            kwargs={"pk": self.scan.pk, "opinion_pk": self.opinion.pk},
        )

    def test_the_login_is_required(self):
        self.client.logout()

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)

    def test_an_opinion_of_another_scan_is_a_404(self):
        other = OpinionFactory()

        response = self.client.get(
            reverse(
                "opinion_file_index",
                kwargs={"pk": self.scan.pk, "opinion_pk": other.pk},
            )
        )

        self.assertEqual(response.status_code, 404)

    def test_it_lists_every_glue_of_the_live_revision(self):
        response = self.client.get(self.url)

        body = response.json()
        self.assertEqual(body["opinion"], self.opinion.pk)
        self.assertEqual(body["glue_revision"], 0)
        self.assertEqual(body["prefix"], "jobs/opinions/11.0/r0/")
        self.assertEqual(
            [entry["name"] for entry in body["files"]],
            [
                "redacted.pdf",
                "dots_mocr.json",
                "mistral_ocr.json",
                "surya.json",
                "manifest.json",
                "ensemble.json",
                "approved.json",
                "tags.json",
                "final.xml",
                "exported.xml",
            ],
        )
        # The approved text and the tagger's spans over it are outside
        # the glue prefix (#272, #431), and blank before they exist; the
        # final XML (#432) is built at each request and has no key, and
        # its export (#408) is at a key of the two ids.
        for entry in body["files"][:-4]:
            self.assertTrue(
                entry["key"].endswith(
                    f"{self.opinion.glue_prefix}{entry['name']}"
                )
            )

    def test_an_object_that_is_not_glued_carries_no_url(self):
        response = self.client.get(self.url)

        for entry in response.json()["files"]:
            self.assertFalse(entry["written"])
            self.assertNotIn("url", entry)

    def test_an_engine_the_run_never_read_is_not_written(self):
        """The stamp is one over every file, the glue writes what it has.

        ``opinion_ocr.write`` writes one document per engine the run
        carries, so a stamped row of a volume nobody read with Mistral
        has no ``mistral_ocr.json`` in the bucket (#191).
        """
        Opinion.objects.filter(pk=self.opinion.pk).update(ocr_glue_revision=0)

        response = self.client.get(self.url)

        files = {entry["name"]: entry for entry in response.json()["files"]}
        self.assertTrue(files["dots_mocr.json"]["written"])
        self.assertTrue(files["manifest.json"]["written"])
        self.assertFalse(files["mistral_ocr.json"]["written"])
        self.assertNotIn("url", files["mistral_ocr.json"])
        self.assertFalse(files["surya.json"]["written"])

    def test_an_engine_the_run_read_is_written(self):
        ApplyRun.objects.filter(pk=self.run.pk).update(
            extract_key="processing/1/a1/extract.json"
        )
        Opinion.objects.filter(pk=self.opinion.pk).update(ocr_glue_revision=0)

        response = self.client.get(self.url)

        files = {entry["name"]: entry for entry in response.json()["files"]}
        self.assertTrue(files["mistral_ocr.json"]["written"])
        self.assertIn("url", files["mistral_ocr.json"])

    def test_a_row_in_the_original_space_writes_no_engine_document(self):
        """No run, no key, so no engine document can be in the bucket."""
        Opinion.objects.filter(pk=self.opinion.pk).update(
            apply_run=None, ocr_glue_revision=0
        )

        response = self.client.get(self.url)

        files = {entry["name"]: entry for entry in response.json()["files"]}
        self.assertFalse(files["dots_mocr.json"]["written"])
        self.assertTrue(files["manifest.json"]["written"])

    def test_a_written_object_carries_its_route(self):
        Opinion.objects.filter(pk=self.opinion.pk).update(
            redacted_pdf_revision=0, ocr_glue_revision=0
        )

        response = self.client.get(self.url)

        files = {entry["name"]: entry for entry in response.json()["files"]}
        self.assertEqual(
            files["redacted.pdf"]["url"],
            reverse(
                "serve_opinion_pdf",
                kwargs={"pk": self.scan.pk, "opinion_pk": self.opinion.pk},
            ),
        )
        self.assertEqual(
            files["manifest.json"]["url"],
            reverse(
                "serve_opinion_ocr",
                kwargs={
                    "pk": self.scan.pk,
                    "opinion_pk": self.opinion.pk,
                    "engine": "manifest",
                },
            ),
        )

    def test_the_approved_text_is_listed_once_approved(self):
        key = "processing/1/jobs/opinions/11.0/approved/r0.e0.j1.t1.json"
        Opinion.objects.filter(pk=self.opinion.pk).update(
            approved_text_key=key
        )

        response = self.client.get(self.url)

        files = {entry["name"]: entry for entry in response.json()["files"]}
        self.assertTrue(files["approved.json"]["written"])
        self.assertEqual(files["approved.json"]["key"], key)
        self.assertEqual(
            files["approved.json"]["url"],
            reverse(
                "serve_opinion_approved_text",
                kwargs={"pk": self.scan.pk, "opinion_pk": self.opinion.pk},
            ),
        )

    def test_an_opinion_never_approved_lists_no_approved_url(self):
        response = self.client.get(self.url)

        files = {entry["name"]: entry for entry in response.json()["files"]}
        self.assertFalse(files["approved.json"]["written"])
        self.assertNotIn("url", files["approved.json"])

    def test_it_makes_no_s3_call(self):
        """Every fact is on the row, so the index answers anywhere."""
        with patch("scanning.s3_sync.object_exists") as exists:
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        exists.assert_not_called()


class TestServeOpinionApprovedText(ScanningTestCase):
    """The route of the approved text of one opinion (#431)."""

    KEY = "processing/1/jobs/opinions/11.0/approved/r0.e0.j1.t1.json"

    def setUp(self):
        self.client.force_login(self.make_user())
        self.scan = ScanFactory()
        self.opinion = OpinionFactory(scan=self.scan, first_printed_page=11)
        self.enterContext(
            patch("scanning.s3_sync.s3_active", return_value=True)
        )

    def url(self, scan=None):
        return reverse(
            "serve_opinion_approved_text",
            kwargs={
                "pk": (scan or self.scan).pk,
                "opinion_pk": self.opinion.pk,
            },
        )

    def approve(self):
        Opinion.objects.filter(pk=self.opinion.pk).update(
            approved_text_key=self.KEY,
            status=OpinionReviewStatus.TEXT_REVIEW_DONE,
        )

    def test_an_approved_text_redirects_to_a_presigned_get(self):
        self.approve()

        with (
            patch("scanning.s3_sync.object_exists", return_value=True),
            patch(
                "scanning.s3_sync.presign_get", return_value="https://s3/a"
            ) as presign,
        ):
            response = self.client.get(self.url())

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "https://s3/a")
        key, _ttl = presign.call_args.args
        self.assertEqual(key, self.KEY)
        self.assertIn(
            f"scan-{self.scan.pk}-opinion-11.0-approved.json",
            presign.call_args.kwargs["content_disposition"],
        )

    def test_a_reopened_opinion_serves_the_last_approved_text(self):
        # A reopen keeps the key until the next approval (#375).
        self.approve()
        Opinion.objects.filter(pk=self.opinion.pk).update(
            status=OpinionReviewStatus.READY_FOR_TEXT_REVIEW
        )

        with (
            patch("scanning.s3_sync.object_exists", return_value=True),
            patch("scanning.s3_sync.presign_get", return_value="https://s3/a"),
        ):
            response = self.client.get(self.url())

        self.assertEqual(response.status_code, 302)

    def test_an_opinion_never_approved_is_a_404(self):
        response = self.client.get(self.url())

        self.assertEqual(response.status_code, 404)

    def test_a_key_the_bucket_does_not_hold_is_a_404(self):
        self.approve()

        with patch("scanning.s3_sync.object_exists", return_value=False):
            response = self.client.get(self.url())

        self.assertEqual(response.status_code, 404)

    def test_an_opinion_of_another_scan_is_a_404(self):
        self.approve()

        response = self.client.get(self.url(scan=ScanFactory()))

        self.assertEqual(response.status_code, 404)

    def test_the_login_is_required(self):
        self.client.logout()

        response = self.client.get(self.url())

        self.assertEqual(response.status_code, 302)
        self.assertNotIn("s3", response["Location"])


class TestTheStepThreeTab(ScanningTestCase):
    """Where the step chooser of a volume sends a curator (#334)."""

    def setUp(self):
        self.user = self.make_user()
        self.client.force_login(self.user)
        self.scan = ScanFactory(status=Status.REDACTION_REVIEW_DONE)
        self.url = reverse("scan_process", kwargs={"pk": self.scan.pk})

    def test_a_volume_with_opinions_links_the_filtered_list(self):
        OpinionFactory(scan=self.scan)

        response = self.client.get(self.url)

        self.assertEqual(response.context["review3_opinions"], 1)
        self.assertContains(
            response, f"{reverse('opinion_list')}?scan={self.scan.pk}"
        )
        self.assertContains(response, "Opinion text")

    def test_a_volume_with_no_opinion_has_a_dead_tab(self):
        response = self.client.get(self.url)

        self.assertEqual(response.context["review3_opinions"], 0)
        self.assertNotContains(
            response, f"{reverse('opinion_list')}?scan={self.scan.pk}"
        )
        self.assertContains(response, "Opinion text")
        self.assertContains(response, "cursor-not-allowed")

    def test_every_legacy_status_keeps_its_own_step_three(self):
        """A legacy volume also holds APPROVED and EXTRACTED (#334)."""
        for status in stats.LEGACY_STATUSES:
            with self.subTest(status=status):
                self.scan.status = status
                self.scan.save(update_fields=["status"])

                response = self.client.get(self.url)

                self.assertTrue(response.context["legacy_pipeline"])
                self.assertContains(response, 'href="?step=3"')
                self.assertContains(response, "Generate")
                self.assertNotContains(response, "Opinion text")

    def test_the_legacy_cards_carry_their_addresses(self):
        """The viewer reads the address off the card, never builds it."""
        self.scan.status = Status.PENDING_REVIEW
        self.scan.save(update_fields=["status"])
        opinion_scan = OpinionScanFactory(scan=self.scan)

        response = self.client.get(self.url, {"step": 3})

        for variant in ("redacted", "original"):
            self.assertContains(
                response,
                reverse(
                    "serve_opinionscan_pdf",
                    kwargs={"pk": opinion_scan.pk, "variant": variant},
                ),
            )


class TestTheNextButton(ScanningTestCase):
    """Where the step-2 bar sends a curator next (#334)."""

    def setUp(self):
        self.user = self.make_user()
        self.client.force_login(self.user)
        self.scan = ScanFactory(status=Status.REDACTION_REVIEW_DONE)
        self.url = reverse("scan_process", kwargs={"pk": self.scan.pk})

    def _bar(self, **params) -> str:
        """Return the step-2 action bar of the page."""
        response = self.client.get(self.url, {"step": 2, **params})
        return response.content.decode()

    def test_a_volume_with_opinions_is_sent_to_them(self):
        OpinionFactory(scan=self.scan)

        body = self._bar()

        self.assertIn("Next: Opinion text", body)
        self.assertIn(f"{reverse('opinion_list')}?scan={self.scan.pk}", body)
        self.assertNotIn("Next: Generate", body)

    def test_a_new_volume_with_no_opinion_gets_no_button(self):
        OpinionBoundaryFactory(scan=self.scan)

        body = self._bar()

        self.assertNotIn("Next: Opinion text", body)
        self.assertNotIn("Next: Generate", body)

    def test_a_legacy_volume_keeps_the_generate_button(self):
        self.scan.status = Status.PENDING_REVIEW
        self.scan.save(update_fields=["status"])
        OpinionBoundaryFactory(scan=self.scan)

        body = self._bar()

        self.assertIn("Next: Generate", body)
        self.assertNotIn("Next: Opinion text", body)
