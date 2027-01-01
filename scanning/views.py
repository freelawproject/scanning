"""Auth, scan CRUD, opinion, and queue views."""

import logging
import uuid
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import (
    Count,
    Exists,
    F,
    OuterRef,
    Prefetch,
    Q,
    Subquery,
)
from django.db.models.functions import Coalesce
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.views.decorators.http import require_POST

from scanning import (
    ensemble,
    final_xml,
    opinion_ocr,
    opinion_pdf,
    opinions,
    repairs,
    s3_sync,
    stats,
    tagger,
)
from scanning.forms import (
    OpinionScanUploadForm,
    ProfileForm,
)
from scanning.models import (
    Opinion,
    OpinionFinding,
    OpinionReviewStatus,
    OpinionScan,
    OpinionStatus,
    PageRepairRequest,
    PendingUpload,
    Priority,
    QueueStatus,
    Reporter,
    Scan,
    Source,
    Status,
    UploadAction,
    Volume,
)
from scanning.opinion_review import (
    MIN_DOCUMENT_SCHEMA,
    blocking_filter,
    warning_filter,
)
from scanning.opinion_review import blocks as blocks_approval
from scanning.services import apply_upload_action
from scanning.utils import get_volume, has_s3_credentials

logger = logging.getLogger(__name__)


def login_view(request: HttpRequest) -> HttpResponse:
    """Display the login page using Django's built-in LoginView.

    :param request: The current HTTP request.
    :return: The rendered login page.
    """
    return auth_views.LoginView.as_view(
        template_name="scanning/login.html",
    )(request)


def logout_view(request: HttpRequest) -> HttpResponse:
    """Log the user out and redirect to login.

    :param request: The current HTTP request.
    :return: A redirect to the login page.
    """
    return auth_views.LogoutView.as_view(
        next_page="/login/",
    )(request)


def _whole_number(value: str | None) -> int | None:
    """Return a query-string value as an integer, or ``None``.

    The guard of every integer filter of every list page. ``str.isdigit``
    is not that test: it answers true for ``"\u00b2"``, which ``int``
    refuses, and Django's ``IntegerField.get_prep_value`` re-raises that
    ``ValueError`` rather than a ``ValidationError``. A superscript in
    ``?volume=`` was an unhandled 500.

    :param value: The raw query-string value, or ``None``.
    :returns: The number, or ``None`` when there is none to read.
    :rtype: int | None
    """
    if not value:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


@login_required
def scan_list(request: HttpRequest) -> HttpResponse:
    """List scans with opinion count annotation.

    Each row of the page carries ``waiting_repairs``, the number of
    pages a scanner must still scan (#266). A volume with one cannot
    pass the page completeness review, so the badge keeps a reviewer
    out of it.

    :param request: The current HTTP request.
    :return: The rendered scan list page.
    """
    scans = (
        # ``uploaded_by`` is joined because every row prints the
        # username: without it the page cost one query per scan.
        Scan.objects.select_related("reporter", "uploaded_by")
        # The row's caches and logs stay on disk: the list prints none.
        .defer(*Scan.large_fields())
        # The legacy rows, on purpose: ``opinions`` is the new
        # ``Opinion`` table since #335, and this column counts what the
        # legacy pipeline generated. #334 gives the new rows their own
        # page.
        .annotate(opinion_count=Count("legacy_opinions"))
        .order_by("-date_created")
    )

    # Filtering
    status_filter = request.GET.get("status")
    if status_filter:
        scans = scans.filter(status=status_filter)

    reporter_filter = request.GET.get("reporter")
    if _whole_number(reporter_filter) is not None:
        scans = scans.filter(reporter_id=reporter_filter)
    else:
        reporter_filter = ""

    source_filter = request.GET.get("source")
    if source_filter:
        scans = scans.filter(source=source_filter)

    volume_filter = request.GET.get("volume")
    if volume_filter:
        if _whole_number(volume_filter) is not None:
            scans = scans.filter(volume=volume_filter)
        else:
            messages.error(request, "Volume must be a number.")
            volume_filter = ""

    paginator = Paginator(scans, 25)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    # The repair badge (#266): a volume whose pages a scanner must
    # scan cannot pass the page completeness review, so a reviewer
    # must see that before they open it. The count is stamped after
    # the pagination, so one grouped query answers the 25 rows of
    # this page and the size of the corpus never reaches it.
    waiting = repairs.waiting_counts([scan.pk for scan in page_obj])
    for scan in page_obj:
        scan.waiting_repairs = waiting.get(scan.pk, 0)

    retry_cap_count = Scan.objects.filter(
        status=Status.ERROR_MAX_RETRIES,
    ).count()
    interrupted_count = Scan.objects.filter(
        status=Status.ERROR_INTERRUPTED,
    ).count()

    return render(
        request,
        "scanning/scan_list.html",
        {
            "page_obj": page_obj,
            "status_choices": Status.choices,
            "reporter_choices": [
                (str(r.pk), f"{r.full_name} ({r.short_name})")
                for r in Reporter.objects.all()
            ],
            "source_choices": Source.choices,
            "current_status": status_filter or "",
            "current_reporter": reporter_filter or "",
            "current_source": source_filter or "",
            "current_volume": volume_filter or "",
            "retry_cap_count": retry_cap_count,
            "interrupted_count": interrupted_count,
        },
    )


@login_required
def scan_detail(request: HttpRequest, pk: int) -> HttpResponse:
    """Redirect the legacy scan detail URL to the process view.

    The standalone detail page has been retired in favour of the unified
    process view, which displays the PDF and handles review/approval.
    This redirect keeps old/bookmarked ``/scans/<pk>/`` links working.

    :param request: The current HTTP request.
    :param pk: The primary key of the scan.
    :return: A redirect to the scan process view.
    """
    scan = get_object_or_404(Scan.without_caches(), pk=pk)
    return redirect("scan_process", pk=scan.pk)


def _switch(
    request: HttpRequest, name: str, opposite: str
) -> tuple[bool, bool]:
    """Return one dropdown of the list's filters: the switch and its twin.

    ``?name=1`` keeps the opinions of the switch, ``?name=0`` the others,
    and nothing keeps every one. ``?opposite=1`` is the twin too, the
    address of the checkbox the dropdown replaced, which links and
    bookmarks still carry.

    :param request: The current HTTP request.
    :param name: The switch, as the dropdown names it.
    :param opposite: The old name of its twin.
    :returns: ``(switch on, twin on)``; never both.
    """
    value = request.GET.get(name)
    if value == "1":
        return True, False
    return False, value == "0" or request.GET.get(opposite) == "1"


def _filtered_opinions(request: HttpRequest):
    """Return the opinions of the list's filters, and the filters.

    The five filters of ``/opinions/`` (scan, reporter, status, volume,
    printed page) and the ``blocking``, ``non_blocking``, ``pictures``,
    ``no_pictures``, ``tagged`` and ``untagged`` switches,
    in the list's order or in the order of ``sort``
    (:func:`_by_open_cards`), for the list and for the blocking review,
    which reads the same query string. The
    ``opinion`` filter is the review page's: its two buttons open the
    blocking and the warnings review of that opinion alone.

    :param request: The current HTTP request.
    :returns: ``(queryset, {"scan", "reporter", "status", "volume",
        "opinion", "printed_page", "blocking", "non_blocking", "pictures", "no_pictures",
        "tagged", "untagged", "sort"})``,
        the current values as the form shows them.
    """
    # The scan's caches stay on disk (#582): the join repeats them on
    # each of a page's rows, and no reader of the list needs one.
    opinions_qs = Opinion.objects.select_related(
        "scan", "scan__reporter"
    ).defer(*Scan.large_fields("scan__"))

    scan_filter = request.GET.get("scan")
    if _whole_number(scan_filter) is not None:
        opinions_qs = opinions_qs.filter(scan_id=scan_filter)
    else:
        scan_filter = ""

    reporter_filter = request.GET.get("reporter")
    if _whole_number(reporter_filter) is not None:
        opinions_qs = opinions_qs.filter(scan__reporter_id=reporter_filter)
    else:
        reporter_filter = ""

    status_filter = request.GET.get("status")
    if status_filter:
        opinions_qs = opinions_qs.filter(status=status_filter)

    volume_filter = request.GET.get("volume")
    if volume_filter:
        if _whole_number(volume_filter) is not None:
            opinions_qs = opinions_qs.filter(scan__volume=volume_filter)
        else:
            messages.error(request, "Volume must be a number.")
            volume_filter = ""
    opinion_filter = request.GET.get("opinion")
    if _whole_number(opinion_filter) is not None:
        opinions_qs = opinions_qs.filter(pk=opinion_filter)
    else:
        opinion_filter = ""
    # The opinions that print a page (#687): the ones whose printed
    # range holds the number, so the page a person reads finds the
    # opinion that started before it. ``page`` is the pagination's, so
    # the filter is ``printed_page``. Inside a scan the unique key
    # (scan, first page, index) serves the range; with no volume named
    # the count reads the table once, as the ``tagged`` switch does.
    page_filter = request.GET.get("printed_page")
    if page_filter:
        if _whole_number(page_filter) is not None:
            opinions_qs = opinions_qs.filter(
                first_printed_page__lte=page_filter,
                last_printed_page__gte=page_filter,
            )
        else:
            messages.error(request, "Page must be a number.")
            page_filter = ""
    blocking_only, non_blocking_only = _switch(
        request, "blocking", "non_blocking"
    )
    if blocking_only:
        opinions_qs = _with_open_blocking_card(opinions_qs)
    # The twin of the switch above: the opinions no open card holds
    # back. Both at once name no opinion, and the form unchecks one.
    if non_blocking_only:
        opinions_qs = _without_open_blocking_card(opinions_qs)
    # The text holds a picture: the stamp of the ensemble (#463), a
    # column of the row, where the Pictures column counts the boxes of
    # the pages with the junk rule, in Python and for one page alone.
    pictures_only, no_pictures_only = _switch(
        request, "pictures", "no_pictures"
    )
    if pictures_only:
        opinions_qs = opinions_qs.exclude(figure_digest="")
    # The twin of the switch above: a text with no picture, which is a
    # text the ensemble has not built yet too, because the stamp is
    # blank until then. Both at once name no opinion, and the form
    # unchecks one.
    if no_pictures_only:
        opinions_qs = opinions_qs.filter(figure_digest="")
    # The tagger's spans are over the text approved now: the rule of
    # ``tagger.is_written`` over three columns of the row (the spans, the
    # approved text, and the text the spans were placed on). Its twin is
    # every other opinion, an approved one whose run is out or never
    # started and one not approved yet; the status filter narrows it.
    tagged = (
        Q(tagged_text_key=F("approved_text_key"))
        & ~Q(approved_text_key="")
        & ~Q(tag_key="")
    )
    tagged_only, untagged_only = _switch(request, "tagged", "untagged")
    if tagged_only:
        opinions_qs = opinions_qs.filter(tagged)
    if untagged_only:
        opinions_qs = opinions_qs.exclude(tagged)
    # The order never crosses a table: ordered by the reporter's name,
    # the scan's volume and the opinion's page at once, no index served
    # the sort, and at a hundred thousand rows Postgres joined and
    # sorted them all for every page. One scan is read in page order
    # (the unique key over scan, page and index is the index); a
    # reporter or a volume number scan by scan in page order; the whole
    # corpus newest first, which is the primary key. The last key makes
    # every order total, so a LIMIT/OFFSET walk shows each opinion once.
    if scan_filter or opinion_filter:
        order = ("first_printed_page", "index_in_page", "pk")
    elif reporter_filter or volume_filter:
        order = ("scan_id", "first_printed_page", "index_in_page", "pk")
    else:
        order = ("-pk",)
    opinions_qs = opinions_qs.order_by(*order)
    sort = request.GET.get("sort") or ""
    if sort not in OPINION_SORTS:
        sort = ""
    elif _over_the_sort_cap(opinions_qs):
        messages.error(request, OPINION_SORT_SCOPE_MESSAGE)
        sort = ""
    else:
        opinions_qs = _by_open_cards(opinions_qs, sort, order)
    return opinions_qs, {
        "scan": scan_filter,
        "reporter": reporter_filter,
        "status": status_filter or "",
        "volume": volume_filter or "",
        "opinion": opinion_filter,
        "printed_page": page_filter or "",
        "blocking": blocking_only,
        "non_blocking": non_blocking_only,
        "pictures": pictures_only,
        "no_pictures": no_pictures_only,
        "tagged": tagged_only,
        "untagged": untagged_only,
        "sort": sort,
    }


def _with_open_card(opinions_qs, open_card: Q):
    """Keep the opinions that hold an open card of ``open_card``."""
    return opinions_qs.filter(
        Exists(
            OpinionFinding.objects.filter(opinion=OuterRef("pk")).filter(
                open_card
            )
        )
    )


def _with_open_blocking_card(opinions_qs):
    """Keep the opinions whose approval waits on an open card.

    ``opinion_review.blocking_filter`` is the rule, the one the badge
    counts by (#375).
    """
    return _with_open_card(opinions_qs, blocking_filter())


def _without_open_blocking_card(opinions_qs):
    """Keep the opinions whose approval waits on no open card.

    The complement of :func:`_with_open_blocking_card`, by the same
    rule: an opinion with warnings alone, or with no card at all.
    """
    return opinions_qs.exclude(
        Exists(
            OpinionFinding.objects.filter(opinion=OuterRef("pk")).filter(
                blocking_filter()
            )
        )
    )


#: The orders of ``/opinions/`` by the count of the Warnings column,
#: as the ``sort`` select offers them.
OPINION_SORTS = {
    "-warnings": "Most warnings first",
    "warnings": "Fewest warnings first",
}

#: The most opinions the sort by warnings counts. No index serves that
#: order, so each kept opinion costs a count of its open cards on every
#: page of the walk; a filter that keeps more is refused, whichever
#: filter it is, because a status alone can keep most of the corpus.
OPINION_SORT_MAX_ROWS = 20_000

OPINION_SORT_SCOPE_MESSAGE = (
    f"The sort by warnings takes at most {OPINION_SORT_MAX_ROWS:,} "
    "opinions: narrow the list with a scan, a volume, a reporter or a "
    "status first."
)


def _over_the_sort_cap(opinions_qs) -> bool:
    """Return whether the filters keep more opinions than the sort takes.

    A probe of one row past :data:`OPINION_SORT_MAX_ROWS`, in no order,
    so it stops at the cap and never counts the corpus.
    """
    return (
        opinions_qs.order_by()
        .values("pk")[OPINION_SORT_MAX_ROWS : OPINION_SORT_MAX_ROWS + 1]
        .exists()
    )


def _by_open_cards(opinions_qs, sort: str, order: tuple):
    """Order the opinions by their count of open cards.

    The count is the number of the Warnings column
    (``opinions.finding_counts``: every card with no dismissal). No
    index serves this order: Postgres counts the open cards of every
    opinion the filters keep, one probe of the finding table's opinion
    index each, and sorts them, so the caller refuses it past
    :data:`OPINION_SORT_MAX_ROWS`. Opinions with the same count keep
    the list's own order, which ends in the pk, so the order is total
    and a LIMIT/OFFSET walk shows each opinion once.

    :param opinions_qs: The filtered opinions.
    :param sort: A key of :data:`OPINION_SORTS`.
    :param order: The list's own order, the tie-break.
    :returns: The queryset, ordered.
    """
    open_cards = (
        OpinionFinding.objects.filter(
            opinion=OuterRef("pk"), dismissal__isnull=True
        )
        .order_by()
        .values("opinion")
        .annotate(n=Count("pk"))
        .values("n")
    )
    count = Coalesce(Subquery(open_cards), 0)
    return opinions_qs.annotate(open_cards=count).order_by(
        "open_cards" if sort == "warnings" else "-open_cards", *order
    )


#: The blocking review takes one volume at a time.
BLOCKING_REVIEW_SCOPE_MESSAGE = (
    "Filter the list to one scan or one volume first: the blocking review "
    "takes one volume at a time."
)


def _review_url(current: dict, route: str) -> str | None:
    """Return the blocking or the warnings review of the list's current
    filters, or None when the filters name no volume (the page would
    walk the corpus)."""
    if not (current["scan"] or current["volume"]):
        return None
    query = {
        key: value
        for key, value in current.items()
        if key in ("scan", "reporter", "volume") and value
    }
    address = reverse(route)
    return f"{address}?{urlencode(query)}" if query else address


def _scan_choices() -> list[tuple[str, list[tuple[str, str]]]]:
    """Return the volumes the list's scan filter offers, by reporter.

    Every scan with an opinion row, grouped under its reporter's
    citation name in alphabetical order, the volumes of each in number
    order, each named as a citation (``682 F. Supp. 3d · scan 2337``), so
    a reviewer finds a volume as they would cite it. One query over the
    scans, with the opinions as a semi-join on their scan index, and the
    caches of every one of them left on disk (#582); the reporter's
    citation name is a property, so the sort is in Python.

    :returns: ``(reporter, [(scan pk, label)])`` pairs.
    :rtype: list[tuple[str, list[tuple[str, str]]]]
    """
    scans = (
        Scan.objects.filter(pk__in=Opinion.objects.values("scan_id"))
        .select_related("reporter")
        .defer(*Scan.large_fields())
    )
    groups: dict[str, list[tuple[int, int, str]]] = {}
    for s in scans:
        name = s.reporter.cite_name
        groups.setdefault(name, []).append(
            (s.volume, s.pk, f"{s.volume} {name} · scan {s.pk}")
        )
    return [
        (name, [(str(pk), label) for _, pk, label in sorted(groups[name])])
        for name in sorted(groups, key=str.lower)
    ]


#: The rows of one page of ``/opinions/`` (#598). Each row costs its
#: share of the page's picture and finding counts, and a corpus-wide
#: status filter timed out at fifty.
OPINIONS_PER_PAGE = 20


@login_required
def opinion_list(request: HttpRequest) -> HttpResponse:
    """List the opinions of the third review (#334).

    One flat row per :class:`Opinion`, the rows ``opinions.create_rows``
    writes after the review-2 approval. The four filters are the shape
    of the scan list, and the step-3 tab of a volume sends ``scan``.

    The warning count is stamped after the pagination, so one grouped
    query answers the rows of this page and the size of the corpus
    never reaches it. This is the badge rule of the scan list (#266).

    The opinions of the legacy pipeline are on their own page
    (:func:`legacy_opinion_list`), linked from this one.

    :param request: The current HTTP request.
    :return: The rendered opinion list page.
    """
    opinions_qs, current = _filtered_opinions(request)
    paginator = Paginator(opinions_qs, OPINIONS_PER_PAGE)
    page_obj = paginator.get_page(request.GET.get("page"))

    counts = opinions.finding_counts([row.pk for row in page_obj])
    pictures = opinions.picture_counts(page_obj)
    for row in page_obj:
        (
            row.open_findings,
            row.stale_findings,
            row.blocking_findings,
        ) = counts.get(row.pk, (0, 0, 0))
        row.pictures = pictures.get(row.pk, 0)
        # The rule of the review page's XML link, read off the row.
        row.final_xml_ready = final_xml.exportable(row)

    return render(
        request,
        "scanning/opinion_list.html",
        {
            "page_obj": page_obj,
            "status_choices": OpinionReviewStatus.choices,
            "reporter_choices": [
                (str(r.pk), f"{r.full_name} ({r.short_name})")
                for r in Reporter.objects.all()
            ],
            "scan_choices": _scan_choices(),
            "current_scan": current["scan"],
            "current_reporter": current["reporter"],
            "current_status": current["status"],
            "current_volume": current["volume"],
            "current_printed_page": current["printed_page"],
            "current_blocking": current["blocking"],
            "current_non_blocking": current["non_blocking"],
            "current_pictures": current["pictures"],
            "current_no_pictures": current["no_pictures"],
            "current_tagged": current["tagged"],
            "current_untagged": current["untagged"],
            "current_sort": current["sort"],
            "sort_choices": list(OPINION_SORTS.items()),
            "blocking_review_url": _review_url(
                current, "opinion_blocking_review"
            ),
            "warning_review_url": _review_url(
                current, "opinion_warning_review"
            ),
        },
    )


@login_required
def opinion_blocking_review(
    request: HttpRequest, level: str = "blocking"
) -> HttpResponse:
    """Review every open blocking card of a filter, one after the next.

    With ``level`` ``"warning"`` (``/opinions/warnings/``), every open
    warning card instead, in the same format: the words a majority
    settled over one engine, to bless or to correct, and the cards
    that point at the page, to dismiss. A warning gates nothing, so
    the page lists no opinion as ready, and the approval it offers
    stays behind the gate (``blocking_open`` in the cards' answer).

    The opinions of the list's filters (scan, reporter, volume) that
    are in the text review and hold an open blocking card, in the
    list's order, fifty to a page. **The page writes nothing of its
    own**: the browser asks ``opinion_blocking_cards`` for each
    opinion's cards and answers them through the review page's own
    endpoints, the text edit, the dismissal and the approval, so the
    two pages hold one set of rules (``blocking_review``).

    :param request: The current HTTP request.
    :return: The rendered page.
    """
    opinions_qs, current = _filtered_opinions(request)
    if not (current["scan"] or current["volume"] or current["opinion"]):
        # One volume at a time, or one opinion: the page is for
        # finishing a volume, not for walking the corpus.
        messages.error(request, BLOCKING_REVIEW_SCOPE_MESSAGE)
        return redirect("opinion_list")
    in_review = opinions_qs.filter(
        status=OpinionReviewStatus.READY_FOR_TEXT_REVIEW
    )
    warnings = level == "warning"
    open_card = warning_filter() if warnings else blocking_filter()
    paginator = Paginator(_with_open_card(in_review, open_card), 50)
    page_obj = paginator.get_page(request.GET.get("page"))
    # The opinions of the filter with nothing open: every card answered
    # here or on the review page, waiting on the approval alone. A
    # volume holds a few dozen, so the list is whole and not paged.
    # The warnings review lists none: a warning holds no approval.
    ready = (
        []
        if warnings
        else list(
            in_review.exclude(
                pk__in=_with_open_blocking_card(in_review).values("pk")
            )[:200]
        )
    )
    counts = opinions.finding_counts(
        [row.pk for row in page_obj] + [row.pk for row in ready]
    )
    for row in list(page_obj) + ready:
        row.open_findings, _stale, row.blocking_findings = counts.get(
            row.pk, (0, 0, 0)
        )
        kwargs = {"pk": row.scan_id, "opinion_pk": row.pk}
        row.cards_url = reverse("opinion_blocking_cards", kwargs=kwargs) + (
            "?level=warning" if warnings else ""
        )
        row.pdf_url_endpoint = reverse("opinion_pdf_url", kwargs=kwargs)
        row.edit_text_url = reverse("edit_opinion_text", kwargs=kwargs)
        row.edit_drop_url = reverse("edit_opinion_drop", kwargs=kwargs)
        row.approve_url = reverse("approve_opinion_text", kwargs=kwargs)
        row.withdraw_url = reverse("withdraw_opinion_edit", kwargs=kwargs)
        row.review_url = reverse("opinion_review", kwargs={"pk": row.pk})
    list_query = {
        key: value
        for key, value in current.items()
        if key in ("scan", "reporter", "volume") and value
    }
    # The walk's own pages keep the opinion of the review page's
    # button and the printed page of its address (#687), the two
    # filters that narrowed this walk; the list the walk goes back to
    # is the volume's whole.
    query = urlencode(
        {
            **list_query,
            **{
                key: current[key]
                for key in ("opinion", "printed_page")
                if current[key]
            },
        }
    )
    return render(
        request,
        "scanning/opinion_blocking_review.html",
        {
            "page_obj": page_obj,
            "ready": ready,
            "level": level,
            "review_name": "Warnings review"
            if warnings
            else "Blocking review",
            "card_word": "warning" if warnings else "blocking",
            # The approval sends the text to the tagger (#499): the
            # confirms of the page name the cost where the stage is on.
            "tags_on_approval": tagger.enabled(),
            "current_scan": current["scan"],
            "list_url": reverse("opinion_list")
            + (f"?{urlencode(list_query)}" if list_query else ""),
            "query": query,
        },
    )


@login_required
def legacy_opinion_list(request: HttpRequest) -> HttpResponse:
    """List the opinions of the legacy pipeline (#334).

    ``OpinionScan`` is frozen (#173, #206): nothing writes it. The new
    pipeline writes ``Opinion`` rows, which :func:`opinion_list` lists
    at ``/opinions/``. This page keeps what the legacy pipeline made.

    :param request: The current HTTP request.
    :return: The rendered legacy opinion list page.
    """
    # Not ``opinions``: that name holds the module this view's twin
    # calls for its warning badge, and a local would hide it.
    opinions_qs = (
        OpinionScan.objects.select_related("reporter", "scan")
        # The scan's caches stay on disk (#582): the list prints none.
        .defer(*Scan.large_fields("scan__"))
        .order_by("reporter__short_name", "volume", "page_start", "pk")
    )

    # Filtering
    scan_filter = request.GET.get("scan")
    if _whole_number(scan_filter) is not None:
        opinions_qs = opinions_qs.filter(scan_id=scan_filter)
    else:
        scan_filter = ""

    reporter_filter = request.GET.get("reporter")
    if _whole_number(reporter_filter) is not None:
        opinions_qs = opinions_qs.filter(reporter_id=reporter_filter)
    else:
        reporter_filter = ""

    status_filter = request.GET.get("status")
    if status_filter:
        opinions_qs = opinions_qs.filter(status=status_filter)

    volume_filter = request.GET.get("volume")
    if volume_filter:
        if _whole_number(volume_filter) is not None:
            opinions_qs = opinions_qs.filter(volume=volume_filter)
        else:
            messages.error(request, "Volume must be a number.")
            volume_filter = ""

    paginator = Paginator(opinions_qs, 50)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    return render(
        request,
        "scanning/legacy_opinion_list.html",
        {
            "page_obj": page_obj,
            "status_choices": OpinionStatus.choices,
            "reporter_choices": [
                (str(r.pk), f"{r.full_name} ({r.short_name})")
                for r in Reporter.objects.all()
            ],
            # The scan filter is kept, as on the new page: without it
            # one page turn widened the list to the whole corpus.
            "current_scan": scan_filter,
            "current_reporter": reporter_filter,
            "current_status": status_filter or "",
            "current_volume": volume_filter or "",
        },
    )


@login_required
def opinion_review(request: HttpRequest, pk: int) -> HttpResponse:
    """Show one opinion of the third review (#334/#365).

    The text review of an opinion. It shows what the rows hold -- the
    citation, the printed range, the status, the links to the volume
    and the boundary, and the findings -- and the text of the OCR
    ensemble beside the pages it was read from.

    The page reads the redacted PDF of the opinion (#336) beside the
    text of the OCR ensemble (#365), page by page. The browser draws
    both: it asks ``opinion_pdf_url`` and ``opinion_ensemble_url`` for
    a presigned GET of each object and reads them straight from the
    bucket, so **this view makes no S3 call**. Every address is written
    on the container, and the script spells none (#334).

    The three ledgers are read off the row and never off the bucket:
    ``opinion_pdf.is_written``, ``opinion_ocr.is_written`` and
    ``ensemble.is_written``. Each one decides what the page shows in
    place of a column it cannot draw, and the OCR one decides whether
    the button appears: a control an endpoint would refuse is the one
    thing a viewer must never offer. A staff reader gets the ``files``
    link (``opinion_file_index``), the rule of the volume's own glued
    outputs (#243).

    The write controls are "Read the OCR documents again"
    (``rerun_opinion_ensemble``), the dismissal of a card (#419), the
    edits of a locked block (#376), and the approval of the text with
    its staff reopen (#375). The approval is held while a card of
    ``opinion_review.blocking_findings`` is open, and the cards are
    sorted by the same rule (``opinion_review.blocks``, imported as
    ``blocks_approval``: this view is named ``opinion_review``).

    :param request: The current HTTP request.
    :param pk: The primary key of the opinion.
    :return: The rendered opinion review page.
    """
    opinion = get_object_or_404(
        Opinion.objects.select_related(
            "scan", "scan__reporter", "apply_run", "boundary", "approved_by"
        ).defer(*Scan.large_fields("scan__")),
        pk=pk,
    )
    findings = list(
        opinion.findings.select_related("dismissal").order_by(
            "page_in_opinion", "check_name"
        )
    )
    # The label is stamped here, not derived in the template. Page 0 is
    # a real page and a falsy value, and ``None`` is not a name a
    # Django template holds, so the test belongs in Python.
    for row in findings:
        row.page_label = (
            "the whole opinion"
            if row.page_in_opinion is None
            else f"page {row.page_in_opinion + 1} of the opinion"
        )
    open_findings = sum(1 for row in findings if row.dismissal_id is None)
    ocr_written = opinion_ocr.is_written(opinion)
    review2_open = opinion.scan.status not in opinion_pdf.OPINION_PDF_STATUSES
    # The dismissal answers a card while the opinion is ready for the
    # text review alone, the gate of the endpoint (#419). A stale card
    # is a fact about the row and takes none.
    can_dismiss = opinion.status == OpinionReviewStatus.READY_FOR_TEXT_REVIEW
    for row in findings:
        if can_dismiss and not row.is_undismissable:
            kwargs = {
                "pk": opinion.scan_id,
                "opinion_pk": opinion.pk,
                "finding_pk": row.pk,
            }
            row.dismiss_url = reverse("dismiss_opinion_finding", kwargs=kwargs)
            row.restore_url = reverse("restore_opinion_finding", kwargs=kwargs)
    # Two lists (#419): the ERROR cards the approval waits on, with the
    # stale ones, and the warnings. A dismissed card goes to the end of
    # its list; the sort is stable, so the page order stays.
    blocking = [blocks_approval(row) for row in findings]
    to_check = sorted(
        (row for row, block in zip(findings, blocking) if block),
        key=lambda row: row.dismissal_id is not None,
    )
    warnings = sorted(
        (row for row, block in zip(findings, blocking) if not block),
        key=lambda row: row.dismissal_id is not None,
    )

    tag_state = (
        tagger.state(opinion)
        if opinion.status == OpinionReviewStatus.TEXT_REVIEW_DONE
        else None
    )

    def walk_url(route: str) -> str | None:
        """Return a card walk of this opinion alone, or None when the
        opinion is not in the text review."""
        if opinion.status != OpinionReviewStatus.READY_FOR_TEXT_REVIEW:
            return None
        query = urlencode({"scan": opinion.scan_id, "opinion": opinion.pk})
        return f"{reverse(route)}?{query}"

    def address(name: str) -> str:
        """Return one route of this opinion, for a ``data-`` attribute."""
        return reverse(
            name, kwargs={"pk": opinion.scan_id, "opinion_pk": opinion.pk}
        )

    return render(
        request,
        "scanning/opinion_review.html",
        {
            "opinion": opinion,
            "findings": findings,
            "open_findings": open_findings,
            "to_check": to_check,
            "warnings": warnings,
            "open_to_check": sum(
                1 for r in to_check if r.dismissal_id is None
            ),
            "open_warnings": sum(
                1 for r in warnings if r.dismissal_id is None
            ),
            # The blocking and the warnings review of this opinion
            # alone; they walk the opinions of the text review only.
            "blocking_walk_url": walk_url("opinion_blocking_review"),
            "warning_walk_url": walk_url("opinion_warning_review"),
            # The walk buttons count their cards, which the cards
            # endpoint answers: a finding is one row per page, and a
            # page makes a card per open word or gap.
            "cards_url": address("opinion_blocking_cards"),
            # The three addresses the script reads (#365). They are
            # routes and not presigned URLs: each one is minted per
            # request, and a URL signed at render time would die in an
            # open tab.
            "pdf_url_endpoint": address("opinion_pdf_url"),
            "ensemble_url_endpoint": address("opinion_ensemble_url"),
            "figure_url_endpoint": address("opinion_figure_url"),
            "rerun_url": address("rerun_opinion_ensemble"),
            # What the page draws, and what it says instead.
            "ensemble_written": ensemble.is_written(opinion),
            "ocr_written": ocr_written,
            # The button reads the OCR documents, so it appears only
            # where they exist and the text is not approved.
            "can_rerun": (
                ocr_written
                and opinion.status != OpinionReviewStatus.TEXT_REVIEW_DONE
            ),
            # The human edits (#376): the toolbar of a locked block,
            # offered where the endpoints take a write, the gate of
            # ``views_api._edit_context``.
            "can_edit": (
                opinion.status == OpinionReviewStatus.READY_FOR_TEXT_REVIEW
                and ensemble.is_written(opinion)
            ),
            "edit_text_url": address("edit_opinion_text"),
            "edit_section_url": address("edit_opinion_section"),
            "edit_blockquote_url": address("edit_opinion_blockquote"),
            "edit_drop_url": address("edit_opinion_drop"),
            "edit_move_url": address("move_opinion_block"),
            "edit_withdraw_url": address("withdraw_opinion_edit"),
            # The approval (#375): offered where the endpoint takes it,
            # and held while a blocking card is open. The view is the
            # gate; the button follows it.
            "can_approve": (
                opinion.status == OpinionReviewStatus.READY_FOR_TEXT_REVIEW
                and ensemble.is_written(opinion)
                and not review2_open
            ),
            # The approval sends the text to the tagger (#499), a paid
            # job, so the confirm of the button names the cost where
            # the stage is on and promises no run where it is off.
            "tags_on_approval": tagger.enabled(),
            # The redaction review of the volume is open again (#240):
            # the approval refuses, so the page says why it offers none.
            "review2_open": review2_open,
            "blocking_count": sum(
                1
                for row, block in zip(findings, blocking)
                if block and row.dismissal_id is None
            ),
            # The two other refusals a render can know of (#375). An
            # edit the text does not hold yet is a fact of the row, so
            # the button says so here. The schema of the document is a
            # fact of the bucket, which this view never reads: the
            # script holds the button on a document older than this.
            "approve_not_built": (
                opinion.edit_revision != opinion.ensemble_edit_revision
            ),
            "min_document_schema": MIN_DOCUMENT_SCHEMA,
            "approve_url": address("approve_opinion_text"),
            "can_reopen": (
                request.user.is_staff
                and opinion.status == OpinionReviewStatus.TEXT_REVIEW_DONE
            ),
            "reopen_url": address("reopen_opinion_text"),
            # The tagger (#272): the retry since #499, offered on an
            # approved text where a press can move ``tagger.state``,
            # the gate of ``views_api._tag_approved_text``.
            "tag_state": tag_state,
            "can_tag": (
                opinion.status == OpinionReviewStatus.TEXT_REVIEW_DONE
                and bool(opinion.approved_text_key)
                and tagger.enabled()
                and tag_state in (tagger.NONE, tagger.FAILED, tagger.STALE)
            ),
            "tag_url": address("start_caselaw_tagger"),
            # The final XML (#432): built from the spans, so offered
            # where the spans exist and nowhere else.
            "final_xml_url": (
                address("opinion_final_xml")
                if tag_state == tagger.DONE
                else ""
            ),
            # Absent when the PDF pass has not written the file at
            # the live revision: the template shows the reason instead
            # of the two links and the column of the pages.
            "redacted_pdf_url": (
                reverse(
                    "serve_opinion_pdf",
                    kwargs={
                        "pk": opinion.scan_id,
                        "opinion_pk": opinion.pk,
                    },
                )
                if opinion_pdf.is_written(opinion)
                else ""
            ),
            "files_url": reverse(
                "opinion_file_index",
                kwargs={"pk": opinion.scan_id, "opinion_pk": opinion.pk},
            ),
            # The list the reviewer came from, so the back link keeps
            # their filters. Never fed to a redirect: it is a query
            # string on one known route, not a ``next``.
            "list_query": request.GET.urlencode(),
        },
    )


@login_required
def legacy_opinion_detail(request: HttpRequest, pk: int) -> HttpResponse:
    """Show one legacy opinion, with side-by-side PDF frames (#334).

    :param request: The current HTTP request.
    :param pk: The primary key of the opinion scan.
    :return: The rendered legacy opinion detail page.
    """
    opinion = get_object_or_404(
        OpinionScan.objects.select_related(
            "reporter", "scan", "uploaded_by"
        ).defer(*Scan.large_fields("scan__")),
        pk=pk,
    )

    return render(
        request,
        "scanning/legacy_opinion_detail.html",
        {"opinion": opinion},
    )


@login_required
def legacy_opinion_upload(request: HttpRequest) -> HttpResponse:
    """Upload one legacy opinion, for a superuser alone (#334).

    :param request: The current HTTP request.
    :return: The rendered upload form or a redirect on success.
    :raises PermissionDenied: If the user is not a superuser.
    """
    if not request.user.is_superuser:
        raise PermissionDenied

    if request.method == "POST":
        form = OpinionScanUploadForm(request.POST, request.FILES)
        if form.is_valid():
            opinion = form.save(commit=False)
            opinion.uploaded_by = request.user
            opinion.save()
            messages.success(request, "Opinion uploaded successfully.")
            return redirect("legacy_opinion_detail", pk=opinion.pk)
    else:
        form = OpinionScanUploadForm()

    return render(
        request,
        "scanning/legacy_opinion_upload.html",
        {"form": form},
    )


@login_required
def profile(request):
    """Display and handle the user profile edit form.

    :param request: The current HTTP request.
    :type request: django.http.HttpRequest
    :returns: The rendered profile page or a redirect on success.
    :rtype: django.http.HttpResponse
    """
    if request.method == "POST":
        form = ProfileForm(request.POST, instance=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, "Profile updated.")
            return redirect("profile")
    else:
        form = ProfileForm(instance=request.user)

    return render(request, "scanning/profile.html", {"form": form})


@login_required
def password_change(request):
    """Handle password change using Django's PasswordChangeForm.

    :param request: The current HTTP request.
    :type request: django.http.HttpRequest
    :returns: The rendered password change page or a redirect on success.
    :rtype: django.http.HttpResponse
    """
    if request.method == "POST":
        form = PasswordChangeForm(request.user, request.POST)
        if form.is_valid():
            user = form.save()
            update_session_auth_hash(request, user)
            messages.success(request, "Password changed.")
            return redirect("profile")
    else:
        form = PasswordChangeForm(request.user)

    return render(request, "scanning/password_change.html", {"form": form})


# ---------------------------------------------------------------------------
# Queue views
# ---------------------------------------------------------------------------


@login_required
def queue_view(request: HttpRequest) -> HttpResponse:
    """Scanner work queue -- volumes that need scanning, with filters.

    :param request: The current HTTP request.
    :return: The rendered queue page.
    """
    reporters = Reporter.objects.all()
    selected_reporter = request.GET.get("reporter", "")
    status_filter = request.GET.get("status", "")
    priority_filter = request.GET.get("priority", "")

    volumes = (
        Volume.objects.select_related("reporter", "assigned_to")
        # A row per scan under its volume, a badge and a page range: the
        # caches stay on disk, and the uploader comes in the same query
        # instead of one more per scan.
        .prefetch_related(
            Prefetch(
                "scans",
                queryset=Scan.objects.select_related("uploaded_by").defer(
                    *Scan.large_fields()
                ),
            )
        )
        .order_by("reporter__short_name", "volume_number")
    )

    if selected_reporter:
        volumes = volumes.filter(reporter__short_name=selected_reporter)
    if status_filter:
        volumes = volumes.filter(queue_status=status_filter)
    if priority_filter:
        volumes = volumes.filter(priority=priority_filter)

    # Stats are aggregated over all volumes, independent of the page.
    total = Volume.objects.count()
    by_status = dict(
        Volume.objects.values_list("queue_status")
        .annotate(c=Count("id"))
        .values_list("queue_status", "c")
    )

    paginator = Paginator(volumes, 100)
    page_obj = paginator.get_page(request.GET.get("page"))

    return render(
        request,
        "scanning/queue.html",
        {
            "page_obj": page_obj,
            "reporters": reporters,
            "selected_reporter": selected_reporter,
            "status_filter": status_filter,
            "priority_filter": priority_filter,
            "stats": {
                "total": total,
                "needs_scanning": by_status.get("needs_scanning", 0),
                "assigned": by_status.get("assigned", 0),
                "scanning": by_status.get("scanning", 0),
                "scanned": by_status.get("scanned", 0),
                "complete": by_status.get("complete", 0),
                "unavailable": by_status.get("unavailable", 0),
            },
            "queue_statuses": QueueStatus.choices,
            "priorities": Priority.choices,
        },
    )


@login_required
def repair_queue(request: HttpRequest) -> HttpResponse:
    """The queue of pages a scanner must scan again or scan anew (#249).

    Every user sees it. The rows are grouped by scan, so a scanner
    with the book fixes every page of a volume in one trip. Each row
    links to the page in step 1. The ``state`` filter reads
    ``repairs.QUEUE_STATES``; the default shows the requests that
    wait, which is the work.

    :param request: The current HTTP request.
    :return: The rendered repair queue page.
    """
    state = request.GET.get("state", "waiting")
    if state not in repairs.QUEUE_STATES:
        state = "waiting"
    reporter_filter = request.GET.get("reporter", "")

    rows = repairs.queue(state)
    if reporter_filter:
        rows = rows.filter(scan__reporter__short_name=reporter_filter)

    # Paginate the scans, then fetch the rows of the scans on the page.
    # A row is never deleted, so a page that loaded every row first
    # would grow with the history of the corpus.
    paginator = Paginator(repairs.queue_scan_ids(rows), 50)
    page_obj = paginator.get_page(request.GET.get("page"))
    groups = repairs.group_by_scan(rows, list(page_obj.object_list))

    return render(
        request,
        "scanning/repair_queue.html",
        {
            "page_obj": page_obj,
            "groups": groups,
            "state": state,
            "states": repairs.QUEUE_STATES,
            "reporters": Reporter.objects.all(),
            "selected_reporter": reporter_filter,
            # The waiting total is ``waiting_repairs_count``, from the
            # context processor that feeds the header badge: one query.
        },
    )


#: The query keys the queue reads. The dismissal returns the user to
#: the list they pressed the button on, and carries no other key.
REPAIR_QUEUE_KEYS = ("state", "reporter", "page")


@login_required
@require_POST
def dismiss_repair_from_queue(request: HttpRequest, pk: int) -> HttpResponse:
    """Close a repair request from the queue page (#393).

    The same rule as ``dismiss_page_repair``, the button on the page
    card: any logged-in user may dismiss, the row is stamped and never
    deleted, and a second press is a no-op. The card is not always
    there. A missing-page request draws its button on the placeholder
    of its gap, and the placeholder goes when the printed sequence
    stops showing the gap; the request then waits with no button
    anywhere, and holds the review-1 approval (#266). This view is the
    button that never goes.

    The redirect returns to the queue with the same filters. The keys
    are ``REPAIR_QUEUE_KEYS`` and the target is the queue itself, so
    no ``next`` string reaches a template.

    :param request: The HTTP request. Its query string is the queue's.
    :param pk: The request to dismiss.
    :return: A redirect to the queue.
    """
    rows = PageRepairRequest.objects.filter(pk=pk)
    if not rows.exists():
        raise Http404("Unknown request.")
    if repairs.dismiss(rows, request.user):
        messages.success(request, "Request dismissed.")
    else:
        messages.info(request, "This request was already dismissed.")
    query = {
        key: request.GET[key]
        for key in REPAIR_QUEUE_KEYS
        if request.GET.get(key)
    }
    url = reverse("repair_queue")
    if query:
        url += "?" + urlencode(query)
    return redirect(url)


@login_required
def stats_view(request: HttpRequest) -> HttpResponse:
    """How much work is done, and where the rest of it waits (#260).

    Every user sees it, as they see ``/repairs/``: the counts are not
    sensitive, and a scanner reads the same report as a member of the
    staff. The queries live in ``scanning.stats``.

    :param request: The current HTTP request.
    :return: The rendered stats page.
    """
    return render(request, "scanning/stats.html", stats.collect())


@login_required
def queue_detail_view(
    request: HttpRequest, reporter_slug: str, vol: int
) -> HttpResponse:
    """Detail page for a volume in the queue.

    Shows volume info, assignment, and all scans (parts) with
    upload buttons for each.

    :param request: The HTTP request.
    :param reporter_slug: Short-name slug identifying the reporter.
    :param vol: Volume number within the reporter.
    :return: Rendered queue detail page.
    """
    volume = get_object_or_404(
        Volume.objects.select_related("reporter", "assigned_to"),
        reporter__short_name=reporter_slug,
        volume_number=vol,
    )
    scans = (
        volume.scans.select_related("uploaded_by")
        .defer(*Scan.large_fields())
        .order_by("start_page")
    )

    return render(
        request,
        "scanning/queue_detail.html",
        {
            "volume": volume,
            "scans": scans,
            "queue_statuses": QueueStatus.choices,
            "direct_upload_enabled": s3_sync.direct_upload_enabled(),
        },
    )


@login_required
@require_POST
def claim_scan(request, reporter_slug, vol):
    """Claim or unclaim a volume for scanning.

    :param request: The HTTP request.
    :param reporter_slug: Short-name slug identifying the reporter.
    :param vol: Volume number within the reporter.
    :return: Redirect to the queue detail page.
    """
    volume = get_volume(reporter_slug, vol)

    # The two transitions handled here (NEEDS_SCANNING ↔ ASSIGNED) only
    # apply to scan-less volumes, which the filter conditions enforce.
    # In that state the inline values match what
    # ``refresh_volume_queue_status`` would compute, so we set them
    # directly and skip the extra query.
    if request.POST.get("unclaim") == "1":
        unclaimed = Volume.objects.filter(
            pk=volume.pk, assigned_to=request.user
        ).update(
            queue_status=QueueStatus.NEEDS_SCANNING,
            assigned_to=None,
            assigned_at=None,
        )
        if unclaimed:
            messages.info(request, "Volume unclaimed.")
    else:
        claimed = Volume.objects.filter(
            pk=volume.pk, queue_status=QueueStatus.NEEDS_SCANNING
        ).update(
            queue_status=QueueStatus.ASSIGNED,
            assigned_to=request.user,
            assigned_at=timezone.now(),
        )
        if claimed:
            messages.success(request, "Volume claimed.")
        else:
            messages.error(request, "Volume is not available to claim.")

    if request.POST.get("next") == "queue":
        return redirect("queue")
    return redirect(
        "queue_detail",
        reporter_slug=reporter_slug,
        vol=vol,
    )


def _upload_redirect(request: HttpRequest, url: str) -> HttpResponse:
    """Send the post-upload destination to the client.

    XHR uploads get the URL as JSON so the progress script can navigate
    after the response arrives (a plain redirect would consume any queued
    messages before the browser shows the page). Regular form posts get
    an ordinary redirect.

    :param request: The HTTP request.
    :param url: Destination URL.
    :return: A JSON payload for XHR requests, otherwise a redirect.
    """
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({"redirect": url})
    return redirect(url)


def _prepare_scan_from_request(request, volume):
    """Create or fetch the Scan an upload targets and stamp its metadata.

    Shared by the classic through-Django upload (``queue_upload``) and
    the presigned direct-to-S3 flow (``presign_scan_upload``). A
    ``new_scan`` request builds a fresh row; otherwise ``scan_pk`` must
    name an existing scan in this volume. Page range, state-abbrev flag,
    uploader, and status are applied and the row is saved (so it has a
    PK for building the S3 key).

    :param request: The HTTP request carrying the upload form fields.
    :param volume: The Volume the scan belongs to.
    :returns: ``(scan, error_message)``. On success ``error_message`` is
        None; on a missing ``scan_pk`` the scan is None.
    :rtype: tuple[Scan | None, str | None]
    """
    if request.POST.get("new_scan") == "1":
        # Create a new scan under this volume
        scan = Scan(
            volume_obj=volume,
            reporter=volume.reporter,
            volume=volume.volume_number,
            part_label=request.POST.get("part_label", "").strip(),
            source=Source.FULL,
            has_state_abbrev="has_state_abbrev" in request.POST,
        )
    else:
        scan_pk = request.POST.get("scan_pk")
        if not scan_pk:
            return None, "No scan specified."
        scan = get_object_or_404(Scan, pk=scan_pk, volume_obj=volume)
        # Refuse to re-upload onto a scan that already has a confirmed
        # original. Its S3 key is deterministic on the scan's identity, so a
        # new upload would overwrite the live original in S3 before it's even
        # verified. The UI only ever creates new scans (new_scan=1); this
        # guards the crafted-POST path until re-upload gets a staged key.
        if scan.original_pdf.name:
            return None, "This scan already has an uploaded original."

    # Update page range if provided
    first_page = request.POST.get("first_page", "").strip()
    last_page = request.POST.get("last_page", "").strip()
    if first_page.isdigit():
        scan.start_page = int(first_page)
    if last_page.isdigit():
        scan.end_page = int(last_page)

    scan.has_state_abbrev = "has_state_abbrev" in request.POST
    scan.uploaded_by = request.user
    scan.status = Status.UPLOADED
    scan.save()  # Save first to get a PK
    return scan, None


def _original_pdf_name(scan, volume):
    """Return the canonical ``*.original.pdf`` filename for a scan.

    Used as both the FileField name and the S3 key suffix so the
    daemon's ``download_processing_files`` finds the file at the
    expected key.

    :param scan: The scan the file belongs to.
    :param volume: The scan's volume (source of reporter/volume number).
    :return: e.g. ``a3d.214.1.95.original.pdf``.
    :rtype: str
    """
    return (
        f"{volume.reporter.short_name}.{volume.volume_number}"
        f".{scan.start_page or 1}.{scan.end_page or 0}"
        f".original.pdf"
    )


def _finalize_uploaded_scan(request, scan):
    """Apply the requested post-upload action and return the destination.

    Shared tail of both upload paths, run once the original PDF is
    stored. Both actions queue the pipeline (see
    ``services.apply_upload_action``); what differs is where the user
    lands -- ``upload_validate`` opens the process viewer,
    ``upload_only`` goes back to the queue.

    :param request: The HTTP request (source of the ``action`` field).
    :param scan: The scan whose original PDF is now stored.
    :return: The URL to redirect the browser to.
    :rtype: str
    """
    action = request.POST.get("action", UploadAction.UPLOAD_ONLY)
    apply_upload_action(scan, action)
    if action == UploadAction.UPLOAD_VALIDATE:
        return reverse("scan_process", kwargs={"pk": scan.pk})

    messages.success(request, "PDF uploaded successfully.")
    return reverse(
        "queue_detail",
        kwargs={
            "reporter_slug": scan.reporter.short_name,
            "vol": scan.volume,
        },
    )


@login_required
@require_POST
def queue_upload(request, reporter_slug, vol):
    """Upload a PDF through Django (fallback when direct-to-S3 is off).

    Used when ``s3_sync`` direct upload is disabled (local dev without
    RunPod, or missing credentials). When direct upload is enabled the
    browser talks to ``presign_scan_upload``/``confirm_scan_upload``
    instead and the file never flows through this view.

    :param request: The HTTP request.
    :param reporter_slug: Short-name slug identifying the reporter.
    :param vol: Volume number within the reporter.
    :return: Redirect to queue detail or scan processing page.
    """
    volume = get_volume(reporter_slug, vol)
    queue_url = reverse(
        "queue_detail",
        kwargs={"reporter_slug": reporter_slug, "vol": vol},
    )

    pdf = request.FILES.get("original_pdf")
    if not pdf:
        messages.error(request, "No PDF file provided.")
        return _upload_redirect(request, queue_url)

    if not pdf.name.lower().endswith(".pdf"):
        messages.error(request, "Only PDF files are accepted.")
        return _upload_redirect(request, queue_url)

    header = pdf.read(5)
    pdf.seek(0)
    if header != b"%PDF-":
        messages.error(request, "The uploaded file is not a valid PDF.")
        return _upload_redirect(request, queue_url)

    scan, error = _prepare_scan_from_request(request, volume)
    if error:
        messages.error(request, error)
        return _upload_redirect(request, queue_url)

    output_dir = Path(scan.output_dir)
    original_name = _original_pdf_name(scan, volume)

    if settings.DEVELOPMENT:
        # DEV: keep a local copy in output_dir (under MEDIA_ROOT, shared
        # with the daemon) and store it via the Django FileField.
        output_dir.mkdir(parents=True, exist_ok=True)
        local_path = output_dir / original_name
        with open(local_path, "wb") as f:
            for chunk in pdf.chunks():
                f.write(chunk)
        pdf.seek(0)
        scan.original_pdf.save(original_name, pdf, save=False)
        scan.save(update_fields=["original_pdf"])
    else:
        # PROD: stream the uploaded file straight to S3 under
        # processing/{pk}/... in a single pass so the daemon can pull it
        # (containers don't share /tmp/). No local copy is written here;
        # the daemon recreates one when it downloads from S3.
        if not has_s3_credentials():
            logger.error(
                "Prod upload attempted without AWS credentials for scan %s",
                scan.pk,
            )
            scan.delete()
            messages.error(
                request,
                "Storage is not configured; contact an administrator.",
            )
            return _upload_redirect(request, queue_url)

        try:
            uploaded = s3_sync.upload_fileobj_to_s3(scan, pdf, original_name)
        except Exception:
            logger.exception(
                "Failed to upload original PDF to S3 for scan %s", scan.pk
            )
            uploaded = False
        if not uploaded:
            scan.delete()
            messages.error(
                request,
                "Upload to storage failed. Please try again in a moment.",
            )
            return _upload_redirect(request, queue_url)
        scan.original_pdf.name = original_name
        scan.save(update_fields=["original_pdf"])

    return _upload_redirect(request, _finalize_uploaded_scan(request, scan))


@login_required
@require_POST
def presign_scan_upload(request, reporter_slug, vol):
    """Authorize a direct browser->S3 upload of a scan's original PDF.

    Creates/updates the target scan, then returns a presigned POST the
    browser uses to upload the (up to 3 GB) PDF straight to the scan's
    S3 processing prefix -- keeping those bytes off the Django request
    path. A ``PendingUpload`` row records the authorization until
    ``confirm_scan_upload`` verifies the object landed.

    :param request: The HTTP request with upload metadata (filename,
        content_type, size) plus the usual scan form fields.
    :param reporter_slug: Short-name slug identifying the reporter.
    :param vol: Volume number within the reporter.
    :return: JSON ``{"presigned": ..., "pending_id": ...}`` or an error.
    """
    volume = get_volume(reporter_slug, vol)

    filename = request.POST.get("filename", "")
    # This endpoint is PDF-only (filename must end in .pdf and the object is
    # PDF-verified on confirm), so pin the stored Content-Type rather than
    # trusting the browser -- a client-supplied MIME would otherwise be
    # baked into the S3 policy and stored on the object.
    content_type = "application/pdf"
    # Store the chosen action now so recovery can replay it if the browser
    # never reaches confirm_scan_upload (container died, tab closed, etc.).
    action = request.POST.get("action", UploadAction.UPLOAD_ONLY)
    if action not in UploadAction.values:
        action = UploadAction.UPLOAD_ONLY
    try:
        size = int(request.POST.get("size", "0"))
    except (TypeError, ValueError):
        size = 0

    if not filename.lower().endswith(".pdf"):
        return JsonResponse(
            {"error": "Only PDF files are accepted."}, status=400
        )
    if size <= 0 or size > settings.MAX_ORIGINAL_UPLOAD_SIZE:
        limit_gb = settings.MAX_ORIGINAL_UPLOAD_SIZE // 1024**3
        return JsonResponse(
            {"error": f"File is empty or exceeds the {limit_gb} GB limit."},
            status=400,
        )

    if not has_s3_credentials():
        logger.error(
            "Presign requested without AWS credentials for %s vol %s",
            reporter_slug,
            vol,
        )
        return JsonResponse(
            {"error": "Storage is not configured; contact an administrator."},
            status=503,
        )

    scan, error = _prepare_scan_from_request(request, volume)
    if error:
        return JsonResponse({"error": error}, status=400)

    original_name = _original_pdf_name(scan, volume)
    try:
        presigned = s3_sync.generate_presigned_post(
            scan,
            original_name,
            content_type,
            settings.MAX_ORIGINAL_UPLOAD_SIZE,
        )
        if not presigned:
            # S3 sync disabled despite credentials being present.
            raise RuntimeError("presign unavailable")
        pending = PendingUpload.objects.create(
            scan=scan,
            s3_key=f"{s3_sync.s3_processing_prefix(scan)}{original_name}",
            expected_size=size,
            content_type=content_type,
            action=action,
            created_by=request.user,
        )
    except Exception:
        # Presign disabled/errored, or the pending-row insert failed. Either
        # way the scan is fileless with no PendingUpload row, so the TTL sweep
        # can't reclaim it (it only follows stale pending rows) -- delete it
        # inline.
        logger.exception("Presign setup failed for scan %s", scan.pk)
        if not scan.original_pdf.name:
            scan.delete()
        return JsonResponse(
            {"error": "Could not initialize upload. Please try again."},
            status=503,
        )

    # Marks the start of an upload. The bytes go straight from the browser
    # to S3, so this line is the only record on our side that a transfer
    # began: pair it with the matching "upload finished" line in
    # ``confirm_scan_upload`` to measure a volunteer's real throughput
    # (issue #181). Note the pairing survives a lost confirm only in the
    # log -- the ``PendingUpload`` row is deleted once the upload lands.
    logger.info(
        "Upload started for scan %s: %.1f MB, action=%s, pending %s, key %s",
        scan.pk,
        size / 1024 / 1024,
        action,
        pending.id,
        pending.s3_key,
    )

    return JsonResponse(
        {"presigned": presigned, "pending_id": str(pending.id)}
    )


@login_required
@require_POST
def confirm_scan_upload(request, reporter_slug, vol):
    """Confirm a direct-to-S3 upload and queue the scan.

    Called by the browser once the presigned POST completes. Verifies
    the object actually landed in S3 (and is a real PDF), attaches it to
    the scan, applies the requested action, and deletes the
    ``PendingUpload``. On a failed verification the pending row is
    removed and a freshly-created (fileless) scan is cleaned up.

    :param request: The HTTP request carrying ``pending_id`` and the
        ``action`` field.
    :param reporter_slug: Short-name slug identifying the reporter.
    :param vol: Volume number within the reporter.
    :return: JSON ``{"redirect": ...}`` on success or ``{"error": ...}``.
    """
    volume = get_volume(reporter_slug, vol)  # 404s on a bad reporter/volume
    # Validate the UUID up front: a non-UUID id would make the UUIDField raise
    # ValidationError at query-prep time, which get_object_or_404 doesn't catch
    # (a 500 instead of a clean 400).
    try:
        pending_id = uuid.UUID(str(request.POST.get("pending_id") or ""))
    except ValueError:
        return JsonResponse({"error": "Invalid pending_id."}, status=400)
    # Scope the pending row to the URL's volume as well as its owner, so a
    # pending can only be confirmed through its own volume's endpoint.
    pending = get_object_or_404(
        PendingUpload,
        id=pending_id,
        created_by=request.user,
        scan__volume_obj=volume,
    )
    scan = pending.scan
    original_name = Path(pending.s3_key).name

    if not s3_sync.verify_uploaded_object(scan, original_name):
        if not scan.original_pdf.name:
            # Fresh, fileless scan: reclaim the rejected object (e.g. a
            # non-PDF that still landed via the presigned POST) and the scan.
            # For a re-upload the scan already has a confirmed original at
            # this same key, so don't delete it out from under a live scan.
            s3_sync.delete_uploaded_object(pending.s3_key)
            scan.delete()
        pending.delete()
        return JsonResponse(
            {"error": "Upload could not be verified. Please try again."},
            status=400,
        )

    scan.original_pdf.name = original_name
    scan.save(update_fields=["original_pdf"])

    # Counterpart to the "Upload started" line in ``presign_scan_upload``.
    # Measured from the row's creation, so it includes the seconds between
    # presign and the browser's first byte; the size is the one the browser
    # declared at presign time, which the policy's content-length-range
    # condition caps but does not confirm. Close enough to answer "how fast
    # are our uploaders?" (issue #181) without a HEAD per upload.
    elapsed = (timezone.now() - pending.date_created).total_seconds()
    size_mb = pending.expected_size / 1024 / 1024
    logger.info(
        "Upload finished for scan %s: %.1f MB in %.1fs (%.2f MB/s), "
        "pending %s",
        scan.pk,
        size_mb,
        elapsed,
        size_mb / elapsed if elapsed > 0 else 0.0,
        pending.id,
    )
    pending.delete()

    return JsonResponse({"redirect": _finalize_uploaded_scan(request, scan)})


@login_required
@require_POST
def update_scan_status(request, reporter_slug, vol):
    """Update a volume's queue status.

    :param request: The HTTP request.
    :param reporter_slug: Short-name slug identifying the reporter.
    :param vol: Volume number within the reporter.
    :return: Redirect to the queue detail page.
    """
    volume = get_volume(reporter_slug, vol)
    new_status = request.POST.get("status")

    # Curator manual-override path: intentionally bypasses
    # ``refresh_volume_queue_status`` so a reviewer can force any value
    # (e.g. UNAVAILABLE, or SCANNED before approval) regardless of
    # what the helper would otherwise derive from the scans.
    if new_status and new_status in dict(QueueStatus.choices):
        volume.queue_status = new_status
        if new_status == QueueStatus.NEEDS_SCANNING:
            volume.assigned_to = None
            volume.assigned_at = None
        volume.save()
        messages.success(
            request,
            f"Status updated to {volume.get_queue_status_display()}.",
        )

    return redirect(
        "queue_detail",
        reporter_slug=reporter_slug,
        vol=vol,
    )
