"""List the blocks of an approved text that a redaction of its page overlaps (#723).

The checks of the text review read the boxes of a page while the
opinion is built, and nothing builds an approved opinion again: its
ensemble document stays in the bucket as the curator approved it. A
redaction drawn, moved or restored on its pages afterwards changes the
PDF of the next build and not that text, so the two can disagree with
no card to say so. This command compares them: for every approved
opinion it reads the stamped ensemble document, measures each block of
the text against the redactions its page holds now, and lists the
blocks a redaction reaches into.

**The box of a group is not the box of its text.** The ensemble keeps
the union of every unit the engines read at that place, the ones the
verdict excluded included (``ensemble._merge``), so a redaction over
an excluded unit alone would read as one over the text of the group.
The group box only finds the candidates. An opinion with a
candidate has its engine documents read too, and the block is measured
at the units its text was read from: the units of the reading engine
(``source``, or ``base`` under a person's edit) that the verdict kept.

**A unit the verdict took can still hold text of the block.** The
ensemble keeps what a box did not hide of a unit it covers in part
(``ensemble._merge``, ``_uncover``), and the engine document goes on
saying the unit is excluded. Where the group says the reading engine
was uncovered, such a unit is measured too, against every box of the
page, and listed only when its share is now above the share the glue
stored for it: the box that covered part of it at the build is no
news, a share that grew is.

``measure`` says what a line was measured at: ``units``; ``recovered``
for a unit of the second kind; or ``group`` when the engine documents
did not load and the group box is all there is.

The measure is the one the OCR glue uses (``opinion_ocr.covered_share``),
and the line of a block is that of its most covered unit. ``effect``
says what the verdict of the next build would do with that unit:
``small`` under ``EXCLUDE_SHARE`` (it stays whole), ``partial`` up to
``FULL_SHARE`` and ``full`` from there on (it leaves the text). A block
of several units can lose one and keep the others.

Left out, because the glue does not measure them either:

- a ``HEADNOTE_BRACKET`` box: it deletes a token and never takes a
  block;
- a ``manual`` box that is the bracket token a unit lost
  (``opinion_ocr.token_boxes``, over the unit's ``removed``), by the
  glue's own rule. The rule reads the unit's text as it is now, without
  the token, so its width limit is a little wider than the glue's. The
  group box knows no token, so a ``group`` line measures every
  ``manual`` box;
- a white box, unless ``--white`` is passed: a margin strip or the
  whiteout of a running head reaches a little into the block beside it
  on many pages.

A block with no text (a picture) is no block of the text. An opinion
is skipped when its rows sit in another run's page space than the
corrected volume, or when its document was built in another run's
(the creation moves an approved row to the new run and keeps its
document): its boxes and the redactions do not share a page.

A line names the block by its page and its number and holds none of
its text. ``--text`` adds the start of the block as a last column, to
find it on the page.

It reads the rows and one JSON object per opinion, the engine
documents of an opinion with a candidate besides, and writes nothing
but the ``--csv`` file.

Examples:

    # The approved opinions of two volumes.
    docker exec scanning-daemon python manage.py \\
        list_approved_redaction_overlaps 2845 2702

    # One volume, with the start of each block.
    docker exec scanning-daemon python manage.py \\
        list_approved_redaction_overlaps 2845 --text

    # Every volume, only the blocks the next build would cut or drop,
    # into a file.
    docker exec scanning-daemon python manage.py \\
        list_approved_redaction_overlaps --all --min-share 0.1 \\
        --csv /tmp/overlaps.csv
"""

import csv
from collections.abc import Iterator

from django.core.management.base import BaseCommand, CommandError
from django.db.models import QuerySet

from scanning import (
    brackets,
    ensemble,
    opinion_ocr,
    redactions,
    review_states,
)
from scanning.models import (
    ApplyRun,
    Opinion,
    OpinionReviewStatus,
    Redaction,
    Scan,
)

#: How many opinions the walk holds at once. The command runs in the
#: daemon's pod, so its memory is the daemon's.
CHUNK_SIZE = 100

#: How much of a block's text a line shows under ``--text``.
EXCERPT = 60

#: What the verdict of the next build would do with the block.
SMALL = "small"
PARTIAL = "partial"
FULL = "full"

#: What a block was measured at: a unit its text was read from, a unit
#: the verdict took whose uncovered text the ensemble kept, or the box
#: of the group when the engine documents are not at hand.
UNITS = "units"
RECOVERED = "recovered"
GROUP = "group"

#: How far above the share the glue stored the share of a recovered
#: unit must be to be listed. Both are the same measure over the same
#: box, and the stored one is rounded.
RECOVERED_SLACK = 0.01

#: The columns of a line, in order. ``--text`` adds :data:`TEXT` last.
COLUMNS = (
    "scan",
    "opinion",
    "pdf_page",
    "section",
    "block",
    "share",
    "effect",
    "measure",
    "redaction",
    "rect_type",
    "fill",
    "human",
)
TEXT = "text"


def effect_of(share: float) -> str:
    """Return what a redaction of this share does to a unit at a build.

    :param share: The covered share of the unit, above zero.
    :returns: :data:`SMALL`, :data:`PARTIAL` or :data:`FULL`.
    :rtype: str
    """
    if share < opinion_ocr.EXCLUDE_SHARE:
        return SMALL
    if share < opinion_ocr.FULL_SHARE:
        return PARTIAL
    return FULL


def measured_rects(
    rects: list[dict], white: bool, unit: dict | None = None
) -> list[dict]:
    """Return the redactions of a page that are measured against a box.

    The rule of ``opinion_ocr.build_document``: a ``HEADNOTE_BRACKET``
    box is never measured, and neither is the ``manual`` box that is
    the bracket token ``unit`` lost. With no unit there is no token to
    name, and every ``manual`` box is measured.

    :param rects: The redactions of the page, in points
        (``redactions.visible_by_page``).
    :param white: Whether a white box counts.
    :param unit: The unit of an engine document the rects are measured
        against, or None for the box of a group.
    :returns: The rects to measure.
    :rtype: list[dict]
    """
    tokens: list[dict] = []
    if unit is not None and unit.get("removed"):
        tokens = opinion_ocr.token_boxes(
            [
                rect
                for rect in rects
                if rect.get("rect_type") in opinion_ocr.TOKEN_RECT_TYPES
            ],
            unit["box_pt"],
            unit.get("text") or "",
            unit["removed"],
        )
    return [
        rect
        for rect in rects
        if rect.get("rect_type") != brackets.BRACKET_LABEL
        and not any(rect is token for token in tokens)
        and (white or rect.get("fill") == Redaction.Fill.BLACK)
    ]


def text_units(
    group: dict, page_in_opinion: int, engine_documents: dict[str, dict]
) -> list[tuple[dict, bool]]:
    """Return the units the text of a group was read from.

    The units of the reading engine that the verdict kept, and, when
    the group says that engine's reading was uncovered, the units a
    redaction covers in part: the ensemble kept what the box did not
    hide of one of them (``ensemble._merge``), and the document does
    not say which. The reading engine is the group's ``source``, or its
    ``base`` when a person wrote the text; when neither names an engine
    document at hand, every engine of the group.

    :param group: One group of a page of the ensemble document.
    :param page_in_opinion: The 0-based page of the opinion.
    :param engine_documents: ``{engine: the opinion document}``
        (``ensemble.load_documents``).
    :returns: ``(the unit, whether it is a recovered one)`` per unit
        with a box.
    :rtype: list[tuple[dict, bool]]
    """
    members = group.get("engines") or {}
    names = [
        name
        for name in (group.get("source"), group.get("base"))
        if name in members and name in engine_documents
    ][:1] or [name for name in members if name in engine_documents]
    units = []
    for name in names:
        ids = set(members[name].get("ids") or [])
        uncovered = bool(members[name].get("uncovered"))
        for page in engine_documents[name].get("pages") or []:
            if page.get("page_in_opinion") != page_in_opinion:
                continue
            for unit in page.get("units") or []:
                if unit.get("id") not in ids:
                    continue
                if opinion_ocr.as_box(unit.get("box_pt")) is None:
                    continue
                exclusion = unit.get("exclusion")
                if not exclusion:
                    units.append((unit, False))
                elif (
                    uncovered
                    and exclusion.get("reason") == "redaction"
                    and (unit.get("share") or 0.0) < opinion_ocr.FULL_SHARE
                ):
                    units.append((unit, True))
    return units


def most_covered(
    group: dict,
    page_in_opinion: int,
    rects: list[dict],
    engine_documents: dict[str, dict] | None,
    white: bool,
) -> tuple[float, dict | None, str]:
    """Return the largest share a redaction covers of the text of a group.

    :param group: One group of a page of the ensemble document.
    :param page_in_opinion: The 0-based page of the opinion.
    :param rects: The redactions of the page, in points.
    :param engine_documents: ``{engine: the opinion document}``, or
        None to measure the box of the group.
    :param white: Whether a white box counts.
    :returns: ``(the share, the rect that covers most, what was
        measured)``, or ``(0.0, None, "")`` when no redaction reaches
        the text.
    :rtype: tuple[float, dict | None, str]
    """
    if engine_documents is None:
        box = opinion_ocr.as_box(group.get("box_pt"))
        if box is None:
            return 0.0, None, ""
        share, hit = opinion_ocr.covered_share(
            box, measured_rects(rects, white)
        )
        return share, hit, GROUP if hit is not None else ""
    best: tuple[float, dict | None, str] = (0.0, None, "")
    for unit, recovered in text_units(
        group, page_in_opinion, engine_documents
    ):
        # A recovered unit is measured as the glue measured it, white
        # boxes included, so its share compares with the stored one.
        share, hit = opinion_ocr.covered_share(
            unit["box_pt"], measured_rects(rects, white or recovered, unit)
        )
        floor = (
            (unit.get("share") or 0.0) + RECOVERED_SLACK if recovered else 0.0
        )
        if hit is not None and share > floor and share > best[0]:
            best = (share, hit, RECOVERED if recovered else UNITS)
    return best


def overlapped_blocks(
    document: dict,
    rects_by_page: dict[int, list[dict]],
    engine_documents: dict[str, dict] | None = None,
    min_share: float = 0.0,
    white: bool = False,
    with_text: bool = False,
) -> Iterator[dict]:
    """Yield the blocks of an ensemble document a redaction reaches into.

    Reads the documents and the rects alone, so it can be asked about
    any opinion, approved or not.

    :param document: The ensemble document (``ensemble.read_document``).
    :param rects_by_page: ``{page_index: [rect]}`` in points, the
        redactions the pages hold now.
    :param engine_documents: ``{engine: the opinion document}``
        (``ensemble.load_documents``), to measure a block at the units
        its text was read from (:func:`text_units`). None measures the
        box of the group, which also holds the units a redaction took:
        enough to say that no redaction reaches a block, not that one
        does.
    :param min_share: The least covered share to list; a block is
        listed only when its share is above zero and at least this.
    :param white: Whether a white box counts.
    :param with_text: Whether a block carries the start of its text,
        as :data:`TEXT`.
    :returns: One dict per block, with the keys of :data:`COLUMNS` but
        ``scan`` and ``opinion``.
    :rtype: Iterator[dict]
    """
    for page in document.get("pages") or []:
        rects = rects_by_page.get(page.get("page_index")) or []
        if not rects:
            continue
        for group in page.get("groups") or []:
            text = group.get("text") or ""
            if not text.strip():
                continue
            share, hit, measure = most_covered(
                group,
                page.get("page_in_opinion"),
                rects,
                engine_documents,
                white,
            )
            if hit is None or share < min_share:
                continue
            block = {
                "pdf_page": page.get("pdf_page"),
                "section": group.get("section") or "",
                "block": group.get("id"),
                "share": round(share, 4),
                "effect": effect_of(share),
                "measure": measure,
                "redaction": hit.get("id"),
                "rect_type": hit.get("rect_type") or "",
                "fill": hit.get("fill") or "",
                "human": bool(group.get("human")),
            }
            if with_text:
                block[TEXT] = " ".join(text.split())[:EXCERPT]
            yield block


def approved_rows() -> QuerySet:
    """Return the approved opinions, with the caches of the joins left.

    :returns: The queryset.
    :rtype: QuerySet
    """
    return (
        Opinion.objects.filter(status=OpinionReviewStatus.TEXT_REVIEW_DONE)
        .select_related("scan", "apply_run")
        .defer(
            *Scan.large_fields("scan__"),
            *(f"apply_run__{name}" for name in ApplyRun.LARGE_FIELDS),
        )
    )


class Command(BaseCommand):
    help = (
        "List the blocks of the approved text of the named volumes, or "
        "of every volume with --all, that a redaction of their page "
        "overlaps now. Writes nothing but the --csv file."
    )

    def add_arguments(self, parser):
        """Register the CLI arguments.

        :param parser: The argparse parser to configure.
        :return: None.
        """
        parser.add_argument(
            "scan_pks",
            nargs="*",
            type=int,
            help="Scan numbers whose approved opinions are read.",
        )
        parser.add_argument(
            "--all",
            action="store_true",
            help="Read the approved opinions of every volume.",
        )
        parser.add_argument(
            "--min-share",
            type=float,
            default=0.0,
            help=(
                "The least covered share of a block to list, from 0 to 1. "
                "The default lists every block a redaction reaches into; "
                f"{opinion_ocr.EXCLUDE_SHARE} lists the blocks the next "
                "build would cut or drop."
            ),
        )
        parser.add_argument(
            "--white",
            action="store_true",
            help="Count the white boxes too (margin strips, running heads).",
        )
        parser.add_argument(
            "--text",
            action="store_true",
            help=(
                f"Add the first {EXCERPT} characters of each block as a "
                "last column. A line holds no text of the opinion "
                "otherwise."
            ),
        )
        parser.add_argument(
            "--csv",
            dest="csv_path",
            help="Write the lines to this file as CSV, and only the "
            "totals to the output.",
        )

    def handle(self, *args, **options):
        """List the overlapped blocks, one opinion at a time.

        :param args: Unused positional arguments.
        :param options: Parsed CLI options.
        :return: None.
        :raises CommandError: If a named scan does not exist, if the
            call names scans and passes ``--all`` or does neither, or
            if ``--min-share`` is not a share.
        """
        pks = options["scan_pks"]
        if options["all"] and pks:
            raise CommandError("name the scans or pass --all, not both")
        if not options["all"] and not pks:
            raise CommandError("name the scans, or pass --all")
        if not 0 <= options["min_share"] <= 1:
            raise CommandError("--min-share is a share, from 0 to 1")
        for pk in pks:
            if not Scan.objects.filter(pk=pk).exists():
                raise CommandError(f"scan {pk} does not exist")
        rows = approved_rows()
        if pks:
            rows = rows.filter(scan_id__in=pks)

        columns = COLUMNS + ((TEXT,) if options["text"] else ())
        if not options["csv_path"]:
            self.walk(rows, options, columns, None)
            return
        with open(options["csv_path"], "w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns)
            writer.writeheader()
            self.walk(rows, options, columns, writer)

    def walk(
        self, rows: QuerySet, options: dict, columns: tuple, writer
    ) -> None:
        """Read every opinion of ``rows`` and write its lines and the totals.

        :param rows: The approved opinions to read.
        :param options: Parsed CLI options.
        :param columns: The columns of a line, in order.
        :param writer: The ``csv.DictWriter`` of the ``--csv`` file, or
            None to write the lines to the output.
        :return: None.
        """
        read = skipped = failed = blocks = 0
        with_blocks: set[int] = set()
        # The redactions of one scan, kept while the walk is on it: the
        # rows come in the order of their scan.
        scan_id, rects_by_page, run = None, {}, None
        ordered = rows.order_by(
            "scan_id", "first_printed_page", "index_in_page"
        )
        for opinion in ordered.iterator(chunk_size=CHUNK_SIZE):
            if opinion.scan_id != scan_id:
                scan_id = opinion.scan_id
                run = review_states.final_run(opinion.scan)
                rects_by_page = {
                    entry["page_index"]: entry["rects"]
                    for entry in redactions.visible_by_page(opinion.scan)
                }
            if run is None or opinion.apply_run_id != run.pk:
                skipped += 1
                continue
            try:
                document = ensemble.read_document(opinion)
            except (ensemble.EnsembleError, ensemble.TransientFault) as exc:
                failed += 1
                self.stderr.write(
                    f"{opinion} of scan {opinion.scan_id}: {exc}"
                )
                continue
            if (document.get("apply_run") or "") != run.label:
                # The creation moved the row to this run and kept the
                # document of the run before it: its pages are that
                # run's, and the redactions are this one's.
                skipped += 1
                continue
            read += 1
            for block in self.blocks_of(
                opinion, document, rects_by_page, options
            ):
                blocks += 1
                with_blocks.add(opinion.pk)
                line = {
                    "scan": opinion.scan_id,
                    "opinion": opinion.pk,
                    **block,
                }
                if writer is not None:
                    writer.writerow(line)
                    continue
                self.stdout.write(
                    "\t".join(str(line[name]) for name in columns)
                )
        self.stdout.write(
            f"{blocks} block(s) in {len(with_blocks)} of {read} approved "
            f"opinion(s) read; {skipped} skipped (another run's page "
            f"space, or no corrected volume), {failed} not read"
        )

    def blocks_of(
        self,
        opinion: Opinion,
        document: dict,
        rects_by_page: dict[int, list[dict]],
        options: dict,
    ) -> list[dict]:
        """Return the overlapped blocks of one opinion.

        The group boxes say whether any redaction reaches the opinion at
        all, at the cost of the one document already read: a white box
        counts there whatever ``--white`` says, because a recovered
        unit is measured against it. Only then are the engine documents
        read, and the blocks measured at the units of their text. When
        they do not load, the blocks of the group boxes are returned,
        and the fault is reported.

        :param opinion: The row.
        :param document: Its ensemble document.
        :param rects_by_page: ``{page_index: [rect]}`` in points.
        :param options: Parsed CLI options.
        :returns: The blocks, in the shape of :func:`overlapped_blocks`.
        :rtype: list[dict]
        """
        white, least = options["white"], options["min_share"]
        with_text = options["text"]
        if not any(overlapped_blocks(document, rects_by_page, white=True)):
            return []
        try:
            engine_documents = ensemble.load_documents(opinion)
        except (ensemble.EnsembleError, ensemble.TransientFault) as exc:
            self.stderr.write(
                f"{opinion} of scan {opinion.scan_id}: measured at the "
                f"group boxes, the engine documents did not load: {exc}"
            )
            return list(
                overlapped_blocks(
                    document, rects_by_page, None, least, white, with_text
                )
            )
        return list(
            overlapped_blocks(
                document,
                rects_by_page,
                engine_documents,
                least,
                white,
                with_text,
            )
        )
