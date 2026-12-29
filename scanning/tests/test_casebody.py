"""Tests for the final XML of an opinion (``scanning/casebody.py``, #432):
the merge of the approved text and the tagger's spans, and the page and
the file that show it.

The merge is pure, so its tests are dicts. The page tests take the S3
stub of ``test_tagger``.
"""

from __future__ import annotations

import ast
import html
import json
import pathlib
import re
import xml.etree.ElementTree as ET
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from eyecite import get_citations

from scanning import casebody, final_xml, markup, tagger
from scanning.models import OpinionReviewStatus, Reporter
from scanning.tests.test_tagger import _S3Case

FIXTURES = pathlib.Path(__file__).parent / "fixtures"


def para(text, *, pages=(0,), marks=(), breaks=(), **fields):
    return {
        "kind": fields.pop("kind", "paragraph"),
        "blockquote": fields.pop("blockquote", False),
        "text": text,
        "marks": [dict(m) for m in marks],
        "pages": list(pages),
        "page_breaks": [
            {"offset": offset, "page_in_opinion": page}
            for offset, page in breaks
        ],
        "joins": [],
        "human": False,
        **fields,
    }


def mark(start, end, kind):
    return {"start": start, "end": end, "kind": kind}


def span(paragraph, start, end, label):
    return {
        "paragraph": paragraph,
        "start": start,
        "end": end,
        "label": label,
    }


def doc(*body, footnotes=()):
    return {
        "opinion": {
            "first_printed_page": 502,
            "index_in_page": 0,
            "last_printed_page": 503,
            "scan": 7,
        },
        "pages": [
            {"page_in_opinion": 0, "printed": "502"},
            {"page_in_opinion": 1, "printed": "503"},
        ],
        "body": list(body),
        "footnotes": list(footnotes),
    }


def build(approved_doc, *spans):
    xml = casebody.build(approved_doc, {"spans": list(spans)})
    return xml, ET.fromstring(xml)


class TestTheElements(TestCase):
    """A whole span is the element; a part is inline."""

    def test_a_span_over_the_whole_paragraph_is_its_element(self):
        _xml, root = build(
            doc(para("Supreme Court of Example."), para("Smith, J.")),
            span(0, 0, 25, "court"),
            span(1, 0, 9, "author"),
        )

        self.assertEqual(root.find("court").text, "Supreme Court of Example.")
        self.assertEqual(root.find("opinion/author").text, "Smith, J.")

    def test_a_span_that_leaves_out_the_full_stop_is_still_whole(self):
        _xml, root = build(
            doc(
                para("Smith, J."), para("Affirmed.", marks=[mark(0, 9, "em")])
            ),
            span(0, 0, 9, "author"),
            span(1, 0, 8, "disposition"),
        )

        node = root.find("opinion/disposition")
        self.assertIsNotNone(node)
        self.assertEqual(node.find("em").text, "Affirmed.")

    def test_a_span_over_a_part_is_inline_in_the_paragraph(self):
        text = "ON MOTION FOR REHEARING"
        xml, root = build(
            doc(para(text, kind="heading"), para("Smith, J.")),
            span(0, 0, 2, "disposition"),
            span(0, 3, len(text), "heading"),
            span(1, 0, 9, "author"),
        )

        heading = root.find("heading")
        self.assertEqual(heading.find("disposition").text, "ON")
        # A span named as its paragraph adds no element of its own.
        self.assertIsNone(heading.find("heading"))
        self.assertIn("<heading><disposition>ON</disposition> MOTION FOR", xml)

    def test_datefiled_is_the_cap_decisiondate(self):
        _xml, root = build(
            doc(para("June 12, 2024")), span(0, 0, 13, "datefiled")
        )

        self.assertEqual(root.find("decisiondate").text, "June 12, 2024")
        self.assertIsNone(root.find("datefiled"))

    def test_an_unknown_label_keeps_its_own_name(self):
        _xml, root = build(doc(para("Syllabus")), span(0, 0, 8, "syllabus"))

        self.assertEqual(root.find("syllabus").text, "Syllabus")

    def test_the_parties_are_one_element(self):
        _xml, root = build(
            doc(para("Jane ROE,"), para("v."), para("STATE.")),
            span(0, 0, 9, "party"),
            span(1, 0, 2, "separator"),
            span(2, 0, 6, "party"),
        )

        parties = root.find("parties")
        self.assertEqual(
            [child.tag for child in parties],
            ["party", "separator", "party"],
        )
        self.assertEqual("".join(parties.itertext()), "Jane ROE, v. STATE.")


class TestCrossedOutWords(TestCase):
    def test_a_strike_mark_is_an_s_element(self):
        """The words a person marked as crossed out (#666) are an
        ``<s>`` in the XML and in the page that shows it."""
        approved = doc(
            para(
                "within five hundred one thousand feet",
                marks=[mark(7, 19, markup.STRIKE)],
            )
        )

        xml, root = build(approved)

        self.assertIn("within <s>five hundred</s> one thousand feet", xml)
        self.assertIn("<s>five hundred</s>", casebody.display_html(xml))


class TestTheHeadMatter(TestCase):
    """The head matter ends at the author."""

    def test_the_opinion_starts_at_an_author_in_the_tagged_run(self):
        _xml, root = build(
            doc(
                para("Supreme Court."),
                para("ON MOTION"),
                para("Smith, J."),
                para("We affirm."),
                para("Jones, J., concurs."),
            ),
            span(0, 0, 14, "court"),
            span(1, 0, 9, "heading"),
            span(2, 0, 9, "author"),
            span(4, 0, 19, "judges"),
        )

        self.assertEqual(
            [c.tag for c in root], ["court", "heading", "opinion"]
        )
        self.assertEqual(
            [c.tag for c in root.find("opinion")],
            ["author", "p", "judges"],
        )

    def test_an_untagged_paragraph_ends_the_head_matter(self):
        _xml, root = build(
            doc(para("Supreme Court."), para("OPINION"), para("Smith, J.")),
            span(0, 0, 14, "court"),
            span(2, 0, 9, "author"),
        )

        self.assertEqual([c.tag for c in root], ["court", "opinion"])
        self.assertEqual(
            [c.tag for c in root.find("opinion")], ["p", "author"]
        )

    def test_a_per_curiam_opinion_is_no_head_matter(self):
        """The first author span is the dissent's: the main opinion has
        none, and its text stays in the opinion."""
        _xml, root = build(
            doc(
                para("Smith v. Jones"),
                para("PER CURIAM."),
                para("We affirm the judgment."),
                para("JONES, J., dissenting."),
                para("I dissent."),
            ),
            span(0, 0, 14, "party"),
            span(3, 0, 22, "author"),
        )

        self.assertEqual(
            [c.tag for c in root], ["parties", "opinion", "opinion"]
        )
        majority, dissent = root.findall("opinion")
        self.assertEqual(majority.get("type"), "majority")
        self.assertEqual([c.tag for c in majority], ["p", "p"])
        self.assertEqual(dissent.get("type"), "dissent")
        self.assertEqual([c.tag for c in dissent], ["author", "p"])

    def test_an_untagged_caption_line_does_not_end_the_head_matter(self):
        """The tagger missed a line of the caption: the caption labels
        after it keep it in the head matter."""
        _xml, root = build(
            doc(
                para("Smith v. Jones"),
                para("ON MOTION FOR REHEARING"),
                para("Supreme Court of Florida."),
                para("Attorneys for appellant."),
                para("JONES, J."),
                para("We affirm."),
            ),
            span(0, 0, 14, "party"),
            span(2, 0, 25, "court"),
            span(3, 0, 24, "attorneys"),
            span(4, 0, 9, "author"),
        )

        self.assertEqual(
            [c.tag for c in root],
            ["parties", "p", "court", "attorneys", "opinion"],
        )
        self.assertEqual(
            [c.tag for c in root.find("opinion")], ["author", "p"]
        )

    def test_a_per_curiam_with_an_untagged_caption_line(self):
        """Both cases at once: the caption's own labels end it, and the
        judges of the main opinion are not caption labels."""
        _xml, root = build(
            doc(
                para("Smith v. Jones"),
                para("Rehearing denied."),
                para("Supreme Court of Florida."),
                para("PER CURIAM."),
                para("We affirm."),
                para("Kuntz and Artau, JJ., concur."),
                para("JONES, J., dissenting."),
                para("I dissent."),
            ),
            span(0, 0, 14, "party"),
            span(2, 0, 25, "court"),
            span(5, 0, 29, "judges"),
            span(6, 0, 22, "author"),
        )

        self.assertEqual(
            [c.tag for c in root],
            ["parties", "p", "court", "opinion", "opinion"],
        )
        majority, dissent = root.findall("opinion")
        self.assertEqual([c.tag for c in majority], ["p", "p", "judges"])
        self.assertEqual([c.tag for c in dissent], ["author", "p"])

    def test_a_caption_label_inside_the_text_is_no_caption_line(self):
        """A per curiam, a date the tagger read in its text, and a
        dissent: the date is a span over some words of a sentence, and
        the main opinion stays in the opinion."""
        text = "The trial court ruled on June 1, 2020, that the claim failed."
        date = text.index("June")
        _xml, root = build(
            doc(
                para("Smith v. Jones"),
                para("PER CURIAM."),
                para("We affirm."),
                para(text),
                para("JONES, J., dissenting."),
                para("I dissent."),
            ),
            span(0, 0, 14, "party"),
            span(3, date, date + len("June 1, 2020"), "otherdate"),
            span(4, 0, 22, "author"),
        )

        self.assertEqual(
            [c.tag for c in root], ["parties", "opinion", "opinion"]
        )
        paragraph = root.find("opinion")[2]
        self.assertEqual(paragraph.find("otherdate").text, "June 1, 2020")

    def test_with_no_author_a_span_deep_in_the_text_is_no_caption_line(self):
        text = "The case came from the circuit court."
        court = text.index("the circuit")
        _xml, root = build(
            doc(
                para("Supreme Court."),
                para("We affirm."),
                para(text),
                para("More text."),
            ),
            span(0, 0, 14, "court"),
            span(2, court, court + len("the circuit court"), "history"),
        )

        self.assertEqual([c.tag for c in root], ["court", "opinion"])
        self.assertEqual(
            [c.tag for c in root.find("opinion")], ["p", "p", "p"]
        )

    def test_with_no_author_the_leading_tagged_run_is_the_head_matter(self):
        _xml, root = build(
            doc(para("Supreme Court."), para("We affirm.")),
            span(0, 0, 14, "court"),
        )

        self.assertEqual([c.tag for c in root], ["court", "opinion"])


class TestTheCitations(TestCase):
    """The citations go first, the case's own before the parallel ones
    (#435), the place CourtListener's importer reads them."""

    def caption(self, *head):
        """A caption whose untagged lines are ``head``, then the parties."""
        body = [
            *(para(text) for text in head),
            para("Ann ROE, Appellant,"),
            para("v."),
            para("STATE, Appellee."),
            para("Supreme Court of Wyoming."),
            para("HIBBEN, District Judge."),
            para("We affirm."),
        ]
        at = len(head)
        spans = [
            span(at, 0, 19, "party"),
            span(at + 1, 0, 2, "separator"),
            span(at + 2, 0, 16, "party"),
            span(at + 3, 0, 25, "court"),
            span(at + 4, 0, 23, "author"),
        ]
        return doc(*body), spans

    def citations(self, root):
        return [c.text for c in root.findall("citation")]

    def test_the_main_citation_is_the_first_element(self):
        approved, spans = self.caption()

        root = ET.fromstring(
            casebody.build(approved, {"spans": spans}, "578 P.3d 30")
        )

        self.assertEqual(root[0].tag, "citation")
        self.assertEqual(self.citations(root), ["578 P.3d 30"])

    def test_a_head_line_that_is_a_citation_is_a_parallel_citation(self):
        approved, spans = self.caption("2025 WY 115")

        root = ET.fromstring(
            casebody.build(approved, {"spans": spans}, "578 P.3d 30")
        )

        self.assertEqual(self.citations(root), ["578 P.3d 30", "2025 WY 115"])
        self.assertEqual(
            [c.tag for c in root],
            ["citation", "citation", "parties", "court", "opinion"],
        )
        self.assertIsNone(root.find("p"))

    def test_the_printed_text_is_kept(self):
        """eyecite judges the line and never rewrites it."""
        approved, spans = self.caption("578 P. 3d 30.", "2025 WY 115")

        root = ET.fromstring(
            casebody.build(approved, {"spans": spans}, "578 P.3d 30")
        )

        self.assertEqual(
            self.citations(root),
            ["578 P.3d 30", "578 P. 3d 30.", "2025 WY 115"],
        )
        self.assertIsNone(root.find("p"))

    def test_a_line_eyecite_does_not_read_stays_a_paragraph(self):
        approved, spans = self.caption("2O25 WY 115")

        root = ET.fromstring(
            casebody.build(approved, {"spans": spans}, "578 P.3d 30")
        )

        self.assertEqual(self.citations(root), ["578 P.3d 30"])
        self.assertEqual(root.find("p").text, "2O25 WY 115")

    def test_a_line_that_starts_a_page_stays_a_paragraph(self):
        """Moved to the top, it would take the star number of its page
        above the text of the page before."""
        approved, spans = self.caption("Ann ROE v. STATE", "2025 WY 115")
        spans.append(span(0, 0, 16, "party"))
        for paragraph in approved["body"][1:]:
            paragraph["pages"] = [1]

        root = ET.fromstring(
            casebody.build(approved, {"spans": spans}, "578 P.3d 30")
        )

        self.assertEqual(self.citations(root), ["578 P.3d 30"])
        cite = next(
            p for p in root.iter("p") if "2025 WY 115" in "".join(p.itertext())
        )
        self.assertEqual(cite.find("page-number").get("label"), "503")

    def test_the_citation_is_the_printed_characters_alone(self):
        approved, spans = self.caption("2025 WY 115")
        approved["body"][0]["marks"] = [mark(0, 11, "strong")]

        root = ET.fromstring(casebody.build(approved, {"spans": spans}))

        self.assertEqual(
            ET.tostring(root.find("citation"), encoding="unicode").strip(),
            "<citation>2025 WY 115</citation>",
        )

    def test_a_line_with_a_footnote_mark_stays_a_paragraph(self):
        """``2025 WY 115`` and a mark ``1`` read as page 1151."""
        approved, spans = self.caption("2025 WY 1151")
        approved["body"][0]["marks"] = [mark(11, 12, "sup")]
        approved["footnotes"] = [
            {"label": "1", "pages": [0], "paragraphs": [para("A note.")]}
        ]

        root = ET.fromstring(casebody.build(approved, {"spans": spans}))

        self.assertEqual(self.citations(root), [])
        self.assertEqual(root.find("p/footnotemark").text, "1")

    def test_a_line_that_crosses_a_page_stays_a_paragraph(self):
        approved, spans = self.caption("2025 WY 115")
        approved["body"][0].update(
            pages=[0, 1],
            page_breaks=[{"offset": 8, "page_in_opinion": 1}],
        )

        root = ET.fromstring(casebody.build(approved, {"spans": spans}))

        self.assertEqual(self.citations(root), [])

    def test_with_no_main_citation_the_parallel_one_is_first(self):
        approved, spans = self.caption("2025 WY 115")

        root = ET.fromstring(casebody.build(approved, {"spans": spans}))

        self.assertEqual(self.citations(root), ["2025 WY 115"])

    def test_a_line_that_holds_a_citation_is_not_one(self):
        approved, spans = self.caption("Rehearing denied, 2025 WY 115.")

        root = ET.fromstring(casebody.build(approved, {"spans": spans}))

        self.assertEqual(self.citations(root), [])
        self.assertEqual(root.find("p").text, "Rehearing denied, 2025 WY 115.")

    def test_a_tagged_line_is_the_taggers(self):
        approved, spans = self.caption("2025 WY 115")
        spans.append(span(0, 0, 11, "history"))

        root = ET.fromstring(casebody.build(approved, {"spans": spans}))

        self.assertEqual(self.citations(root), [])
        self.assertEqual(root.find("history").text, "2025 WY 115")

    def test_a_citation_in_the_opinion_is_text(self):
        approved, spans = self.caption()
        approved["body"].append(para("2025 WY 115"))

        root = ET.fromstring(casebody.build(approved, {"spans": spans}))

        self.assertEqual(self.citations(root), [])
        self.assertEqual(root.find("opinion")[-1].text, "2025 WY 115")

    def test_full_citation_reads_the_shapes_of_a_head_line(self):
        cases = {
            "2025 WY 115": "2025 WY 115",
            "254 N.J. Super. 12": "254 N.J. Super. 12",
            " 578 P. 3d\n30. ": "578 P.3d 30",
            "See 2025 WY 115.": None,
            "2025 WY 115; 578 P.3d 30": None,
            "Supreme Court of Wyoming.": None,
            "": None,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(casebody.full_citation(text), expected)

    def test_the_main_citation_is_volume_reporter_page(self):
        self.assertEqual(
            casebody.main_citation(578, "P.3d", 30), "578 P.3d 30"
        )

    def test_eyecite_reads_the_citation_of_every_seeded_reporter(self):
        """A reporter of the fixture with no name eyecite reads loses its
        citation in CourtListener: ``253 CAL-RPTR-3D 883`` is dropped.

        The name is the one reporters-db keeps for the edition, never a
        variation of it: eyecite corrects a variation, and the citation
        CourtListener stores would not be the one the XML printed."""
        seeded = pathlib.Path(casebody.__file__).parent / "fixtures"
        reporters = json.loads((seeded / "reporters.json").read_text())
        short_names = {row["fields"]["short_name"] for row in reporters}
        for short_name in sorted(short_names | set(Reporter.CITE_MAP)):
            name = Reporter(short_name=short_name).cite_name
            citation = casebody.main_citation(253, name, 883)
            with self.subTest(short_name=short_name):
                self.assertEqual(casebody.full_citation(citation), citation)
                found = get_citations(citation)
                self.assertEqual(
                    [cite.corrected_reporter() for cite in found], [name]
                )


class TestTheMarks(TestCase):
    """The marks of the approved text, and their crossings."""

    def test_a_span_that_crosses_an_italic_is_well_formed(self):
        text = "See Smith v. Jones, 1 U.S. 1."
        xml, root = build(
            doc(para("Smith, J."), para(text, marks=[mark(4, 18, "em")])),
            span(0, 0, 9, "author"),
            span(1, 0, 9, "history"),
        )

        paragraph = root.find("opinion/p")
        self.assertEqual("".join(paragraph.itertext()), text)
        self.assertIn(
            "<history>See <em>Smith</em></history><em> v. Jones</em>", xml
        )

    def test_a_list_writes_one_li_per_item(self):
        text = "(a) one;\n(b) two."
        _xml, root = build(
            doc(
                para(
                    text,
                    kind="list_item",
                    list="ol",
                    marks=[mark(0, 8, "li"), mark(9, 17, "li")],
                )
            )
        )

        items = root.findall("opinion/ol/li")
        self.assertEqual([i.text for i in items], ["(a) one;", "(b) two."])

    def test_a_sup_with_a_footnote_label_is_a_footnotemark(self):
        text = "The rule.1 The star*"
        _xml, root = build(
            doc(
                para(text, marks=[mark(9, 10, "sup"), mark(19, 20, "sup")]),
                footnotes=[
                    {
                        "label": "1",
                        "pages": [0],
                        "paragraphs": [para("A note.")],
                    }
                ],
            )
        )

        paragraph = root.find("opinion/p")
        self.assertEqual(paragraph.find("footnotemark").text, "1")
        self.assertEqual(paragraph.find("sup").text, "*")

    def test_the_footnotes_close_the_opinion(self):
        _xml, root = build(
            doc(
                para("Text."),
                footnotes=[
                    {
                        "label": "1",
                        "pages": [0],
                        "paragraphs": [para("A note."), para("More.")],
                    },
                    {"label": None, "pages": [0], "paragraphs": [para("X")]},
                ],
            )
        )

        notes = root.findall("opinion/footnote")
        self.assertEqual(notes[0].get("label"), "1")
        self.assertEqual([p.text for p in notes[0]], ["A note.", "More."])
        self.assertIsNone(notes[1].get("label"))
        self.assertEqual(root.find("opinion")[-1].tag, "footnote")

    def test_a_quoted_paragraph_is_a_blockquote(self):
        _xml, root = build(doc(para("Quoted.", blockquote=True)))

        self.assertEqual(root.find("opinion/blockquote").text, "Quoted.")

    def test_text_and_attributes_are_escaped(self):
        _xml, root = build(doc(para('A & B <c> "d"')))

        self.assertEqual(root.find("opinion/p").text, 'A & B <c> "d"')


class TestThePages(TestCase):
    """A page the text crosses is a ``page-number``."""

    def test_a_page_break_inside_a_paragraph(self):
        xml, root = build(doc(para("one two", pages=(0, 1), breaks=[(4, 1)])))

        number = root.find("opinion/p/page-number")
        self.assertEqual(number.get("label"), "503")
        self.assertIn(
            'one <page-number label="503">*503</page-number>two', xml
        )

    def test_a_paragraph_that_starts_a_page(self):
        _xml, root = build(doc(para("one"), para("two", pages=(1,))))

        paragraphs = root.findall("opinion/p")
        self.assertIsNone(paragraphs[0].find("page-number"))
        self.assertEqual(paragraphs[1].find("page-number").text, "*503")

    def test_a_page_with_no_printed_number_writes_none(self):
        approved_doc = doc(para("one"), para("two", pages=(1,)))
        approved_doc["pages"][1]["printed"] = None

        _xml, root = build(approved_doc)

        self.assertIsNone(root.find(".//page-number"))


class TestTheTables(TestCase):
    """A table keeps its rows, and the page that starts at it."""

    def table(self, rows, pages=(0,)):
        return para("", kind="table", table=rows, pages=pages)

    def test_the_rows_are_cells(self):
        _xml, root = build(doc(self.table([["a", "b"], ["c", "d"]])))

        self.assertEqual(
            [[td.text for td in tr] for tr in root.find("opinion/table")],
            [["a", "b"], ["c", "d"]],
        )

    def test_a_page_that_starts_at_a_table_is_numbered_in_its_first_cell(self):
        _xml, root = build(
            doc(
                para("one"),
                self.table([["a", "b"]], pages=(1,)),
                para("two", pages=(1,)),
            )
        )

        numbers = list(root.iter("page-number"))
        self.assertEqual([n.get("label") for n in numbers], ["503"])
        cell = root.find("opinion/table/tr/td")
        self.assertEqual("".join(cell.itertext()), "*503a")


class TestTheXmlIsAlwaysWellFormed(TestCase):
    """A character or a label XML does not allow never breaks the file."""

    def test_a_control_character_of_the_ocr_is_dropped(self):
        _xml, root = build(doc(para("a\x0bb\x0cc")))

        self.assertEqual(root.find("opinion/p").text, "abc")

    def test_a_label_that_is_no_xml_name_is_made_one(self):
        _xml, root = build(
            doc(para("June 1."), para("Smith, J.")),
            span(0, 0, 7, "other date"),
            span(1, 0, 9, "author"),
        )

        self.assertEqual(root.find("other-date").text, "June 1.")

    def test_a_label_named_as_a_structure_element_gets_a_prefix(self):
        for label in ("opinion", "footnote", "p", "page-number", "parties"):
            with self.subTest(label=label):
                self.assertEqual(casebody.element_of(label), f"label-{label}")
        # A label of the table keeps its CAP name, heading too.
        self.assertEqual(casebody.element_of("heading"), "heading")

    def test_a_label_that_starts_badly_gets_a_prefix(self):
        self.assertEqual(casebody.element_of("1st"), "label-1st")
        self.assertEqual(casebody.element_of("xmlish"), "label-xmlish")
        self.assertEqual(casebody.element_of(""), "label")

    def test_the_display_draws_both(self):
        xml = casebody.build(
            doc(para("a\x0bb")), {"spans": [span(0, 0, 3, "other date")]}
        )

        self.assertIn('data-role="other-date"', casebody.display_html(xml))


class TestTheText(TestCase):
    """The text is the text the tagger read."""

    def test_a_word_cut_at_a_line_end_is_joined(self):
        text = "the find-\nings of fact"
        _xml, root = build(
            doc(para("Smith, J."), para(text)),
            span(0, 0, 9, "author"),
            span(1, 4, 14, "history"),
        )

        paragraph = root.find("opinion/p")
        self.assertEqual("".join(paragraph.itertext()), "the findings of fact")
        self.assertEqual(paragraph.find("history").text, "findings")

    def test_a_kept_prefix_keeps_its_hyphen(self):
        _xml, root = build(doc(para("a self-\nmade man")))

        self.assertEqual(root.find("opinion/p").text, "a self-made man")


class TestTheRefusals(TestCase):
    """A span that does not address the body is refused."""

    def test_a_span_outside_the_body(self):
        with self.assertRaises(casebody.CasebodyError):
            build(doc(para("one")), span(3, 0, 1, "court"))

    def test_a_span_outside_its_text(self):
        with self.assertRaises(casebody.CasebodyError):
            build(doc(para("one")), span(0, 0, 9, "court"))

    def test_a_span_with_no_label(self):
        with self.assertRaises(casebody.CasebodyError):
            build(doc(para("one")), {"paragraph": 0, "start": 0, "end": 1})


class TestTheSample(TestCase):
    """Scan 3593, opinion 25.0: the pair the issue was built on."""

    def setUp(self):
        self.approved = json.loads(
            (FIXTURES / "approved.so3d.388.25.json").read_text()
        )
        self.tags = json.loads(
            (FIXTURES / "tags.so3d.388.25.json").read_text()
        )
        self.xml = casebody.build(self.approved, self.tags)
        self.root = ET.fromstring(self.xml)

    def test_the_head_matter(self):
        self.assertEqual(
            [c.tag for c in self.root][:7],
            [
                "parties",
                "docketnumber",
                "court",
                "decisiondate",
                "history",
                "attorneys",
                "attorneys",
            ],
        )
        self.assertEqual(
            self.root.find("docketnumber").text, "No. 4D2023-0049"
        )

    def test_the_opinion(self):
        opinion = self.root.find("opinion")
        self.assertEqual(opinion[0].tag, "author")
        self.assertEqual(
            [c.tag for c in opinion if c.tag != "footnote"][-2:],
            ["disposition", "judges"],
        )
        self.assertEqual(len(opinion.findall("footnote")), 2)
        self.assertEqual(
            [m.text for m in opinion.iter("footnotemark")], ["1", "2"]
        )

    def test_every_page_after_the_first_is_numbered_once(self):
        self.assertEqual(
            [n.get("label") for n in self.root.iter("page-number")],
            ["26", "27", "28", "29", "30", "31"],
        )

    def test_the_text_is_every_character_of_the_body(self):
        projection = markup.project(self.approved["body"])
        body = [c for c in self.root if c.tag != "opinion"] + [
            c for c in self.root.find("opinion") if c.tag != "footnote"
        ]
        text = "".join("".join(node.itertext()) for node in body)
        for number in ("*26", "*27", "*28", "*29", "*30", "*31"):
            text = text.replace(number, "", 1)
        sent = html.unescape(
            "".join(
                char
                for char, address in zip(
                    projection.text, projection.offsets, strict=True
                )
                if address is not None
            )
        )
        self.assertEqual(text.replace(" ", ""), sent.replace(" ", ""))

    def test_the_display_and_the_source_escape_the_text(self):
        display = casebody.display_html(self.xml)
        source = casebody.source_html(self.xml)

        self.assertIn('class="cb-row role-start" data-role="court"', display)
        # A run of one role is named once: the second attorneys row is
        # no role start.
        self.assertEqual(
            display.count('class="cb-row role-start" data-role="attorneys"'), 1
        )
        self.assertIn('<span class="cb-tag" data-role="disposition"', display)
        self.assertIn('<sup class="cb-fnmark"', display)
        self.assertIn("Appeals &amp; Trials", display)
        self.assertIn(
            '<span class="x-tag" data-role="court">&lt;court', source
        )
        self.assertIn('<span class="x-tag">&lt;p&gt;</span>', source)
        self.assertNotIn("<court>", source)


class TestTheFootnoteLinks(TestCase):
    """The display links a mark to its note, and the note back."""

    def display(self, text, sups, notes):
        approved_doc = doc(
            para(text, marks=[mark(a, b, "sup") for a, b in sups]),
            footnotes=[
                {"label": label, "pages": [0], "paragraphs": [para("A note.")]}
                for label in notes
            ],
        )
        return casebody.display_html(
            casebody.build(approved_doc, {"spans": []})
        )

    def test_a_mark_links_to_its_note_and_the_note_back(self):
        html_ = self.display("The rule.1", [(9, 10)], ["1"])

        self.assertIn(
            '<sup class="cb-fnmark" id="cb-fn-1-1-ref-1" '
            'title="footnotemark"><a href="#cb-fn-1-1">1</a></sup>',
            html_,
        )
        self.assertIn('<div class="cb-fn" id="cb-fn-1-1">', html_)
        self.assertIn(
            '<a href="#cb-fn-1-1-ref-1" title="Back to the text">1</a>', html_
        )

    def test_a_note_two_marks_cite_links_back_to_each(self):
        html_ = self.display("A.1 B.1", [(2, 3), (6, 7)], ["1"])

        self.assertIn('id="cb-fn-1-1-ref-2"', html_)
        self.assertIn('href="#cb-fn-1-1-ref-2"', html_)

    def test_a_note_no_mark_cites_has_no_back_link(self):
        html_ = self.display("No mark.", [], ["1"])

        self.assertIn(
            '<div class="cb-fn" id="cb-fn-1-1"><span class="cb-lbl">1</span>',
            html_,
        )

    def test_a_symbol_label_gives_an_id(self):
        html_ = self.display("The rule.*", [(9, 10)], ["*"])

        self.assertIn('href="#cb-fn-1-_2a"', html_)
        self.assertIn('id="cb-fn-1-_2a"', html_)

    def test_a_second_note_of_one_label_is_no_target(self):
        html_ = self.display("The rule.1", [(9, 10)], ["1", "1"])

        self.assertEqual(html_.count('id="cb-fn-1-1"'), 1)


def note(label, *, pages=(0,), text="A note."):
    return {"label": label, "pages": list(pages), "paragraphs": [para(text)]}


def sup_para(text, label, **fields):
    """A paragraph that ends in the footnote mark ``label``."""
    return para(
        f"{text}{label}",
        marks=[mark(len(text), len(text) + len(label), "sup")],
        **fields,
    )


class TestTheSubOpinions(TestCase):
    """One ``opinion`` per writing of the cluster, with its type (#442)."""

    def types(self, *body, spans=()):
        _xml, root = build(doc(*body), *spans)
        return [o.get("type") for o in root.findall("opinion")]

    def test_an_author_line_with_its_role_starts_a_writing(self):
        _xml, root = build(
            doc(
                para("Smith, J."),
                para("We affirm."),
                para("Jones, J., dissenting."),
                para("I would reverse."),
            ),
            span(0, 0, 9, "author"),
            span(2, 0, 22, "author"),
        )

        majority, dissent = root.findall("opinion")
        self.assertEqual(majority.get("type"), "majority")
        self.assertEqual([c.tag for c in majority], ["author", "p"])
        self.assertEqual(dissent.get("type"), "dissent")
        self.assertEqual(dissent.find("author").text, "Jones, J., dissenting.")

    def test_the_role_in_the_next_paragraph_is_read(self):
        """The CAP shape of Palsgraf: ``<author>`` then "(dissenting)."."""
        self.assertEqual(
            self.types(
                para("Cardozo, Ch. J."),
                para("We reverse."),
                para("Andrews, J."),
                para("(dissenting). Assisting a passenger to board a train."),
                spans=[span(0, 0, 15, "author"), span(2, 0, 11, "author")],
            ),
            ["majority", "dissent"],
        )

    def test_the_role_in_the_rest_of_the_author_paragraph_is_read(self):
        text = "Andrews, J. (dissenting). Assisting a passenger."
        self.assertEqual(
            self.types(
                para("Cardozo, Ch. J."),
                para("We reverse."),
                para(text),
                spans=[span(0, 0, 15, "author"), span(2, 0, 11, "author")],
            ),
            ["majority", "dissent"],
        )

    def test_a_role_later_in_the_next_sentence_is_text_not_a_role(self):
        """The majority's author line, then a sentence that names a role
        in its middle: one writing."""
        self.assertEqual(
            self.types(
                para("OPINION"),
                para("Smith, J."),
                para("We concur with the trial court that the claim fails."),
                spans=[span(1, 0, 9, "author")],
            ),
            ["majority"],
        )

    def test_the_types_of_a_partial_dissent(self):
        for line in (
            "Ciklin, J., concurring in part and dissenting in part.",
            "Ciklin, J., dissenting in part and concurring in part.",
            "Ciklin, J., concurring in part, dissenting in part.",
            "Ciklin, J., dissenting in part.",
        ):
            with self.subTest(line=line):
                self.assertEqual(
                    self.types(
                        para("Gerber, J."),
                        para("We affirm."),
                        para(line),
                        spans=[
                            span(0, 0, 10, "author"),
                            span(2, 0, len(line), "author"),
                        ],
                    ),
                    ["majority", casebody.IN_PART],
                )

    def test_the_first_role_word_decides(self):
        cases = {
            "Jones, J., dissenting, in which Smith, J., concurs.": "dissent",
            "Jones, J., specially concurring.": "concurrence",
            "Jones, J., concurring in the result.": "concurrence",
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertEqual(
                    self.types(
                        para("Gerber, J."),
                        para("We affirm."),
                        para(line),
                        spans=[
                            span(0, 0, 10, "author"),
                            span(2, 0, len(line), "author"),
                        ],
                    )[1],
                    expected,
                )

    def test_concurrent_is_no_role(self):
        """A closed set of word forms: "Concurrent with ..." after the
        majority's author line is its text, and the author line stays
        the majority's."""
        self.assertEqual(
            self.types(
                para("OPINION"),
                para("Smith, J."),
                para("Concurrent with the appeal, the State moved to strike."),
                spans=[span(1, 0, 9, "author")],
            ),
            ["majority"],
        )
        self.assertIsNone(
            casebody._type_of("concurrently filed", casebody.OPINION_TYPES)
        )

    def test_a_stage_of_the_case_is_read_from_its_heading(self):
        self.assertEqual(
            self.types(
                para("Gerber, J."),
                para("We affirm."),
                para("ON PETITION FOR REHEARING", kind="heading"),
                para("PER CURIAM."),
                para("The petition is denied."),
                spans=[span(0, 0, 10, "author"), span(3, 0, 11, "author")],
            ),
            ["majority", "rehearing"],
        )

    def test_a_vote_line_cut_into_author_spans_starts_nothing(self):
        """Scan 3593, opinion 826.0: the tagger cuts the vote line into
        ``judges`` and ``author`` spans of a word or two."""
        line = "Ciklin, J., concurs in part and dissents in part with opinion."
        self.assertEqual(
            self.types(
                para("Gerber, J."),
                para("We affirm."),
                para(line),
                spans=[
                    span(0, 0, 10, "author"),
                    span(2, 0, 19, "judges"),
                    span(2, 20, 22, "author"),
                    span(2, 28, 31, "author"),
                ],
            ),
            ["majority"],
        )

    def test_a_plurality_says_so(self):
        line = "Smith, J., announced the judgment and delivered a plurality opinion."
        self.assertEqual(
            self.types(
                para(line),
                para("We affirm."),
                spans=[span(0, 0, len(line), "author")],
            ),
            ["plurality"],
        )

    def test_a_plurality_after_an_untagged_line_says_so(self):
        """The type of the first writing is read from its author line,
        not from the "OPINION" line the head matter did not take."""
        line = "Smith, J., announced the judgment and delivered a plurality opinion."
        self.assertEqual(
            self.types(
                para("Supreme Court."),
                para("OPINION"),
                para(line),
                para("We affirm."),
                spans=[
                    span(0, 0, 14, "court"),
                    span(2, 0, len(line), "author"),
                ],
            ),
            ["plurality"],
        )

    def test_a_writing_whose_type_is_not_read_refuses_the_xml(self):
        with self.assertRaises(casebody.OpinionTypeError) as caught:
            build(
                doc(
                    para("Gerber, J."),
                    para("We affirm."),
                    para("Jones, J., dissenting."),
                    para("I would reverse."),
                    para("Brown, J."),
                    para("The majority is right in part."),
                ),
                span(0, 0, 10, "author"),
                span(2, 0, 22, "author"),
                span(4, 0, 9, "author"),
            )

        self.assertIn("brown, j.", str(caught.exception))
        self.assertIsInstance(caught.exception, casebody.CasebodyError)

    def test_every_type_is_a_key_of_the_courtlistener_map(self):
        """The keys of ``harvard_opinions.map_opinion_type``, spelled here
        at courtlistener 58784cac: a value outside them is ``combined``
        in one importer and an error in the other. This repo does not
        import CourtListener and a test fetches nothing, so a change of
        that map is not caught here: compare it by hand at that commit."""
        harvard_keys = {
            "unanimous",
            "majority",
            "plurality",
            "concurrence",
            "concurring-in-part-and-dissenting-in-part",
            "dissent",
            "remittitur",
            "rehearing",
            "on-the-merits",
            "on-motion-to-strike-cost-bill",
        }
        self.assertEqual(casebody.CL_TYPES, harvard_keys)
        tables = casebody.OPINION_TYPES + casebody.FIRST_OPINION_TYPES
        values = {value for _pattern, value in tables if value}
        self.assertLessEqual(
            values | casebody.SEPARATE_TYPES | {casebody.MAJORITY},
            harvard_keys,
        )
        self.assertEqual(set(casebody.TYPE_NAMES), harvard_keys)


class TestTheSubOpinionFootnotes(TestCase):
    """A footnote goes to the writing that holds its mark (#442)."""

    def opinions(self, body, notes, spans):
        _xml, root = build(doc(*body, footnotes=notes), *spans)
        return [
            [n.get("label") for n in o.findall("footnote")]
            for o in root.findall("opinion")
        ]

    def test_a_note_goes_to_the_writing_of_its_mark(self):
        self.assertEqual(
            self.opinions(
                [
                    para("Gerber, J."),
                    sup_para("We affirm.", "1"),
                    para("Jones, J., dissenting."),
                    sup_para("I would reverse.", "2"),
                ],
                [note("1"), note("2")],
                [span(0, 0, 10, "author"), span(2, 0, 22, "author")],
            ),
            [["1"], ["2"]],
        )

    def test_a_dissent_that_numbers_from_one_again_takes_its_own_notes(self):
        self.assertEqual(
            self.opinions(
                [
                    para("Gerber, J."),
                    sup_para("We affirm.", "1"),
                    sup_para("For two reasons.", "2"),
                    para("Jones, J., dissenting."),
                    sup_para("I would reverse.", "1"),
                ],
                [note("1"), note("2"), note("1")],
                [span(0, 0, 10, "author"), span(3, 0, 22, "author")],
            ),
            [["1", "2"], ["1"]],
        )

    def test_a_mark_that_is_no_sup_keeps_the_notes_in_the_majority(self):
        """Mark 2 of the majority is no ``sup``: note 2 must not take the
        dissent's mark 2, and note 3, on a page only the majority holds,
        stays in the majority."""
        body = [
            para("Gerber, J."),
            sup_para("A.", "1"),
            para("B.2"),
            sup_para("C.", "3", pages=(2,)),
            para("Jones, J., dissenting.", pages=(3,)),
            sup_para("D.", "1", pages=(3,)),
            sup_para("E.", "2", pages=(3,)),
        ]
        notes = [
            note("1"),
            note("2"),
            note("3", pages=(2,)),
            note("1", pages=(3,)),
            note("2", pages=(3,)),
        ]

        self.assertEqual(
            casebody.assign_footnotes(body, notes, [0, 4]), [0, 0, 0, 1, 1]
        )

    def test_a_dissent_that_starts_mid_page_takes_its_note_on_that_page(self):
        body = [
            para("Gerber, J.", pages=(0,)),
            sup_para("We affirm.", "1", pages=(0,)),
            para("Jones, J., dissenting.", pages=(0,)),
            sup_para("I would reverse.", "1", pages=(0,)),
        ]

        self.assertEqual(
            casebody.assign_footnotes(body, [note("1"), note("1")], [0, 2]),
            [0, 1],
        )

    def test_a_note_with_no_mark_goes_by_its_page(self):
        self.assertEqual(
            self.opinions(
                [
                    para("Gerber, J."),
                    sup_para("We affirm.", "1"),
                    para("Jones, J., dissenting.", pages=(1,)),
                    para("I would reverse.", pages=(1,)),
                ],
                [note("1"), note("2", pages=(1,))],
                [span(0, 0, 10, "author"), span(2, 0, 22, "author")],
            ),
            [["1"], ["2"]],
        )

    def test_the_display_scopes_the_note_ids_by_writing(self):
        xml, _root = build(
            doc(
                para("Gerber, J."),
                sup_para("We affirm.", "1"),
                para("Jones, J., dissenting."),
                sup_para("I would reverse.", "1"),
                footnotes=[note("1"), note("1", text="The other note.")],
            ),
            span(0, 0, 10, "author"),
            span(2, 0, 22, "author"),
        )

        display = casebody.display_html(xml)

        ids = re.findall(r'id="([^"]+)"', display)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn('href="#cb-fn-2-1"', display)
        self.assertIn('<div class="cb-fn" id="cb-fn-2-1">', display)
        self.assertIn('<nav class="cb-opinions"', display)
        self.assertIn(
            '<a href="#cb-op-2">Dissent — Jones, J., dissenting.</a>', display
        )
        self.assertIn('id="cb-op-1" data-type="majority"', display)

    def test_a_mark_in_the_head_matter_links_to_its_note(self):
        """A "sitting by designation" note marked on the judges line: the
        note is the first writing's, and the mark links to it and back."""
        xml, _root = build(
            doc(
                sup_para("Before SMITH, Judge.", "*"),
                para("Jones, J."),
                para("We affirm."),
                para("Brown, J., dissenting."),
                para("I would reverse."),
                footnotes=[note("*")],
            ),
            span(0, 0, 20, "judges"),
            span(1, 0, 9, "author"),
            span(3, 0, 22, "author"),
        )

        display = casebody.display_html(xml)

        self.assertIn('href="#cb-fn-1-_2a"', display)
        self.assertIn('<div class="cb-fn" id="cb-fn-1-_2a">', display)
        self.assertIn('href="#cb-fn-1-_2a-ref-1"', display)

    def test_one_writing_has_no_nav(self):
        xml, _root = build(
            doc(para("Gerber, J."), para("We affirm.")),
            span(0, 0, 10, "author"),
        )

        self.assertNotIn("cb-opinions", casebody.display_html(xml))


class TestAPerTokenDocument(TestCase):
    """The spans of the per-token weights still export (#573).

    The word-level weights change no stored spans: an opinion keeps the
    spans of the old weights until ``retag_opinions`` places new ones,
    and ``casebody.repair_spans`` keeps answering them.
    """

    def test_the_samples_are_per_token_documents_that_export(self):
        for number in ("25", "826"):
            approved = json.loads(
                (FIXTURES / f"approved.so3d.388.{number}.json").read_text()
            )
            tags = json.loads(
                (FIXTURES / f"tags.so3d.388.{number}.json").read_text()
            )
            with self.subTest(number=number):
                self.assertNotEqual(tags["model"], tagger.MODEL)
                ET.fromstring(casebody.build(approved, tags))

    def test_the_repair_is_a_fixed_point_on_whole_word_spans(self):
        # The word decoder's spans cut no word, so the repair's first
        # step has nothing to do; its output, repaired again, is itself.
        approved = json.loads(
            (FIXTURES / "approved.so3d.388.826.json").read_text()
        )
        tags = json.loads((FIXTURES / "tags.so3d.388.826.json").read_text())
        body, spans = casebody.repair_spans(approved["body"], tags["spans"])

        self.assertEqual(casebody.repair_spans(body, spans), (body, spans))


class TestTheClusterSample(TestCase):
    """Scan 3593, opinion 826.0: the cluster of the issue (#442)."""

    def setUp(self):
        approved = json.loads(
            (FIXTURES / "approved.so3d.388.826.json").read_text()
        )
        tags = json.loads((FIXTURES / "tags.so3d.388.826.json").read_text())
        self.root = ET.fromstring(casebody.build(approved, tags))

    def test_a_majority_and_a_partial_dissent(self):
        majority, partial = self.root.findall("opinion")

        self.assertEqual(majority.get("type"), "majority")
        self.assertEqual(majority.find("author").text, "Gerber, J.")
        self.assertEqual(partial.get("type"), casebody.IN_PART)
        self.assertEqual(
            partial.find("author").text,
            "Ciklin, J., concurring in part and dissenting in part.",
        )

    def test_the_vote_line_stays_in_the_majority(self):
        majority = self.root.findall("opinion")[0]
        last = "".join(majority[-1].itertext())

        self.assertTrue(last.startswith("Ciklin, J., concurs in part"))

    def test_the_notes_are_the_partial_dissents(self):
        majority, partial = self.root.findall("opinion")

        self.assertEqual(majority.findall("footnote"), [])
        self.assertEqual(
            [n.get("label") for n in partial.findall("footnote")], ["1", "2"]
        )


class TestTheSourceView(TestCase):
    """The XML view is the XML, escaped, with its tags coloured."""

    def test_it_is_the_xml_character_for_character(self):
        xml, _root = build(
            doc(para('A & "B" <c>', marks=[mark(0, 1, "em")])),
            span(0, 0, 1, "court"),
        )

        shown = casebody.source_html(xml)

        self.assertEqual(html.unescape(re.sub(r"<[^>]+>", "", shown)), xml)

    def test_an_unclosed_attribute_is_plain_text(self):
        """The shape CodeQL named: no tag matches, and it is escaped."""
        text = "<a" + ' b="c"' * 50 + ' -="' * 50

        self.assertEqual(casebody.source_html(text), html.escape(text))


class TestTheModuleIsPure(TestCase):
    """The merge reads its two dicts alone, like ``paragraphs``."""

    def test_it_imports_no_django(self):
        tree = ast.parse(pathlib.Path("scanning/casebody.py").read_text())
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.add(
                    f"{node.module}.{node.names[0].name}"
                    if node.module == "scanning"
                    else node.module or ""
                )
        self.assertEqual(
            names,
            {
                "__future__",
                "html",
                "re",
                "xml.etree.ElementTree",
                "bisect",
                "dataclasses",
                "scanning.markup",
                "eyecite",
                "eyecite.models",
            },
        )


class TestTheFinalXmlRoutes(_S3Case):
    """The page, the file, and the link of the review page."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.make_user())

    def tagged(self):
        """Glue a finished run, so ``tagger.is_written`` holds."""
        self.finished_row()
        tagger.finish_ready_runs()
        self.opinion.refresh_from_db()
        self.assertTrue(tagger.is_written(self.opinion))

    def url(self, name):
        return reverse(
            name, kwargs={"pk": self.scan.pk, "opinion_pk": self.opinion.pk}
        )

    def test_both_routes_are_404_before_the_spans(self):
        for name in ("opinion_final_xml", "serve_opinion_final_xml"):
            with self.subTest(name=name):
                self.assertEqual(
                    self.client.get(self.url(name)).status_code, 404
                )

    def test_the_file_is_the_xml(self):
        self.tagged()

        response = self.client.get(self.url("serve_opinion_final_xml"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"], "application/xml; charset=utf-8"
        )
        root = ET.fromstring(response.content)
        self.assertEqual(
            root.find("parties/party").text, "Jane ROE, Appellant,"
        )
        self.assertEqual(root[0].tag, "citation")
        self.assertEqual(root[0].text, f"{self.scan.volume} A. 502")
        self.assertNotIn("Content-Disposition", response)

    def test_a_citation_eyecite_does_not_read_is_an_error_log(self):
        """A reporter missing from ``CITE_MAP`` is spelled from its short
        name, which CourtListener drops (#435)."""
        self.tagged()
        reporter = self.scan.reporter
        reporter.short_name = "nj-super"
        reporter.save(update_fields=["short_name"])
        final_xml._UNREAD_REPORTERS.discard("nj-super")

        with self.assertLogs("scanning.final_xml", level="ERROR") as logs:
            response = self.client.get(self.url("serve_opinion_final_xml"))

        self.assertEqual(response.status_code, 200)
        self.assertIn("NJ-SUPER", logs.output[0])

        # Once per reporter: the XML is built at every request.
        with self.assertNoLogs("scanning.final_xml", level="ERROR"):
            self.client.get(self.url("serve_opinion_final_xml"))

    def test_the_download_is_a_file(self):
        self.tagged()

        response = self.client.get(
            self.url("serve_opinion_final_xml") + "?download=1"
        )

        self.assertIn("attachment", response["Content-Disposition"])
        self.assertIn("-final.xml", response["Content-Disposition"])

    def test_another_download_value_is_no_download(self):
        self.tagged()

        response = self.client.get(
            self.url("serve_opinion_final_xml") + "?download=0"
        )

        self.assertNotIn("Content-Disposition", response)

    def test_a_refusal_names_no_exception(self):
        self.tagged()
        self.stored[self.opinion.tag_key]["spans"] = [span(9, 0, 1, "court")]

        message = self.client.get(self.url("serve_opinion_final_xml")).json()[
            "message"
        ]

        self.assertNotIn("paragraph 9", message)
        self.assertIn("The log of the web pod has the reason", message)

    def test_the_page_draws_both_views(self):
        self.tagged()

        response = self.client.get(self.url("opinion_final_xml"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="pane-reading"')
        self.assertContains(response, 'id="pane-xml"')
        self.assertContains(response, 'data-role="parties"')

    def test_a_type_that_is_not_read_is_a_409_and_an_error_log(self):
        """The words go to the error log, so a developer is told, and no
        answer repeats an exception's text (#442)."""
        self.tagged()
        with (
            patch.object(
                casebody,
                "build",
                side_effect=casebody.OpinionTypeError("'brown, j.'"),
            ),
            self.assertLogs("scanning.views_process", level="ERROR") as logs,
        ):
            response = self.client.get(self.url("serve_opinion_final_xml"))

        self.assertEqual(response.status_code, 409)
        self.assertNotIn("brown, j.", response.json()["message"])
        self.assertIn("does not read yet", response.json()["message"])
        self.assertIn("brown, j.", logs.output[0])

    def test_spans_that_do_not_fit_the_text_are_a_409(self):
        self.tagged()
        self.stored[self.opinion.tag_key]["spans"] = [span(9, 0, 1, "court")]

        response = self.client.get(self.url("serve_opinion_final_xml"))

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["status"], "error")

    def test_a_new_approval_takes_the_xml_away(self):
        self.tagged()
        self.approve_again("Another text.")

        self.assertEqual(
            self.client.get(self.url("serve_opinion_final_xml")).status_code,
            404,
        )

    def test_an_opinion_of_another_scan_is_404(self):
        self.tagged()

        response = self.client.get(
            reverse(
                "serve_opinion_final_xml",
                kwargs={
                    "pk": self.scan.pk + 1000,
                    "opinion_pk": self.opinion.pk,
                },
            )
        )

        self.assertEqual(response.status_code, 404)

    def test_the_review_page_links_the_page_once_tagged(self):
        page = reverse("opinion_review", kwargs={"pk": self.opinion.pk})
        self.assertNotContains(self.client.get(page), "Display final XML")

        self.tagged()

        response = self.client.get(page)
        self.assertContains(response, "Display final XML")
        self.assertContains(response, self.url("opinion_final_xml"))

    def test_a_text_in_review_has_no_link(self):
        self.tagged()
        self.opinion.status = OpinionReviewStatus.READY_FOR_TEXT_REVIEW
        self.opinion.save(update_fields=["status"])

        response = self.client.get(
            reverse("opinion_review", kwargs={"pk": self.opinion.pk})
        )

        self.assertNotContains(response, "Display final XML")

    def test_the_file_index_names_the_xml(self):
        response = self.client.get(self.url("opinion_file_index"))
        entry = next(
            f
            for f in response.json()["files"]
            if f["output"] == "opinion-final-xml"
        )
        self.assertFalse(entry["written"])
        self.assertNotIn("url", entry)

        self.tagged()

        response = self.client.get(self.url("opinion_file_index"))
        entry = next(
            f
            for f in response.json()["files"]
            if f["output"] == "opinion-final-xml"
        )
        self.assertTrue(entry["written"])
        self.assertTrue(entry["computed"])
        self.assertEqual(entry["url"], self.url("serve_opinion_final_xml"))


def with_opinion(*head, spans=()):
    """The head-matter paragraphs, then an author line and a sentence.

    :returns: The approved document and its spans, the author's included.
    """
    body = [*head, para("SMITH, J."), para("We affirm.")]
    return doc(*body), [*spans, span(len(head), 0, 9, "author")]


def head_of(root):
    return [child for child in root if child.tag != "opinion"]


class TestTheWordEdges(TestCase):
    """A word a span edge cuts goes to the longest span (#474)."""

    def test_a_span_that_starts_inside_a_word_takes_the_word(self):
        # 3136/598: the tagger left the "TR" of "TRUST" out.
        approved_doc, spans = with_opinion(
            para("TRUST UNDER the TRUST, Appellants"),
            para("v."),
            para("COMMISSIONER"),
            spans=[
                span(0, 2, 33, "party"),
                span(1, 0, 2, "separator"),
                span(2, 0, 12, "party"),
            ],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertEqual(head_of(root)[0].tag, "parties")
        self.assertEqual(
            root.find("parties/party").text,
            "TRUST UNDER the TRUST, Appellants",
        )

    def test_the_longer_span_takes_a_word_two_spans_cut(self):
        # 3578/2808: "Color" was a docketnumber, "ado Court ..." a court.
        approved_doc, spans = with_opinion(
            para("Colorado Court of Appeals, Div. I."),
            spans=[span(0, 0, 5, "docketnumber"), span(0, 5, 34, "court")],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertEqual(
            root.find("court").text, "Colorado Court of Appeals, Div. I."
        )
        self.assertIsNone(root.find(".//docketnumber"))

    def test_a_word_cut_three_times_is_one_span(self):
        # 3136/584: "S|olic|itor", the middle left out.
        text = "Assistant Solicitor General"
        approved_doc, spans = with_opinion(
            para(text),
            spans=[span(0, 0, 11, "attorneys"), span(0, 15, 27, "attorneys")],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertEqual(root.find("attorneys").text, text)

    def test_a_word_cut_at_a_line_end_is_one_word(self):
        # The XML writes "Colorado": the hyphen and the line end go.
        approved_doc, spans = with_opinion(
            para("Color-\nado Court of Appeals"),
            spans=[span(0, 0, 5, "docketnumber"), span(0, 7, 27, "court")],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertEqual(root.find("court").text, "Colorado Court of Appeals")
        self.assertIsNone(root.find(".//docketnumber"))

    def test_a_vote_line_cut_in_a_name_opens_no_writing(self):
        # The longer author span would take "Ciklin" and start its
        # paragraph: opinion_starts reads that as a concurrence.
        approved_doc, spans = with_opinion(
            para("No. 1"), spans=[span(0, 0, 5, "docketnumber")]
        )
        approved_doc["body"].append(para("Ciklin, J., concurs in part."))
        spans += [span(3, 0, 3, "judges"), span(3, 3, 10, "author")]

        _xml, root = build(approved_doc, *spans)

        self.assertEqual(len(root.findall("opinion")), 1)

    def test_a_possessive_is_one_word(self):
        text = "the court's order is REVERSED."
        _body, spans = casebody.repair_spans(
            [para("No. 1"), para(text)],
            [span(0, 0, 5, "docketnumber"), span(1, 9, 30, "disposition")],
        )

        self.assertEqual(spans[-1]["start"], text.index("court"))

    def test_a_span_at_word_edges_is_kept(self):
        body, spans = casebody.repair_spans(
            [para("No. 1 Court.")],
            [span(0, 0, 5, "docketnumber"), span(0, 6, 12, "court")],
        )

        self.assertEqual(
            [(s["start"], s["end"]) for s in spans], [(0, 5), (0, 6)]
        )
        self.assertEqual([p["text"] for p in body], ["No. 1", "Court."])


class TestOneCaptionLabel(TestCase):
    """A head line with one caption label is that element (#474)."""

    def test_a_flickering_line_is_one_history(self):
        # 3136/583: history, heading, history, judges word by word.
        text = "APPEAL FROM THE DISTRICT COURT [Hon. John Doe, Judge]"
        approved_doc, spans = with_opinion(
            para(text),
            spans=[
                span(0, 0, 11, "history"),
                span(0, 12, 15, "heading"),
                span(0, 16, 30, "history"),
                span(0, 31, 36, "history"),
                span(0, 37, 45, "judges"),
                span(0, 45, 53, "history"),
            ],
        )

        _xml, root = build(approved_doc, *spans)

        history = root.find("history")
        self.assertEqual(history.text, text)
        self.assertEqual(len(history), 0)

    def test_a_flicker_inside_one_party_is_that_party(self):
        approved_doc, spans = with_opinion(
            para("Michael R. BARBER, Appellant,"),
            para("v."),
            para("STATE."),
            spans=[
                span(0, 0, 17, "party"),
                span(0, 19, 28, "heading"),
                span(1, 0, 2, "separator"),
                span(2, 0, 6, "party"),
            ],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertEqual(
            [c.tag for c in root.find("parties")],
            ["party", "separator", "party"],
        )
        self.assertEqual(
            root.find("parties/party").text, "Michael R. BARBER, Appellant,"
        )

    def test_a_flicker_joins_only_the_party_it_touches(self):
        approved_doc, spans = with_opinion(
            para("Jane ROE; John DOE SMITH, Appellants,"),
            spans=[
                span(0, 0, 8, "party"),
                span(0, 10, 18, "party"),
                span(0, 19, 24, "heading"),
                span(0, 26, 36, "party"),
            ],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertEqual(
            [p.text for p in root.findall("parties/party")],
            ["Jane ROE;", "John DOE SMITH, Appellants,"],
        )

    def test_a_panel_at_the_end_of_a_line_keeps_its_label(self):
        text = "Jane Roe and John Doe for the appellant. Before A and B, JJ."
        approved_doc, spans = with_opinion(
            para(text),
            spans=[span(0, 0, 40, "attorneys"), span(0, 41, 60, "judges")],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertEqual(root.find(".//judges").text, "Before A and B, JJ.")

    def test_a_judge_between_two_attorneys_spans_keeps_judges(self):
        text = (
            "Jane Roe for the appellant; Before A, J.; John Doe for appellee."
        )
        approved_doc, spans = with_opinion(
            para(text),
            spans=[
                span(0, 0, 27, "attorneys"),
                span(0, 28, 40, "judges"),
                span(0, 42, 64, "attorneys"),
            ],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertEqual(root.find(".//judges").text, "Before A, J.")

    def test_a_line_with_two_caption_labels_keeps_both(self):
        approved_doc, spans = with_opinion(
            para("Appeal from X. Jane Roe for appellant."),
            spans=[span(0, 0, 14, "history"), span(0, 15, 38, "attorneys")],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertEqual(
            [c.tag for c in head_of(root)], ["history", "attorneys"]
        )

    def test_a_short_caption_span_does_not_relabel_a_heading(self):
        approved_doc, spans = with_opinion(
            para("OPINION ON REHEARING", kind="heading"),
            spans=[
                span(0, 0, 7, "heading"),
                span(0, 8, 10, "history"),
                span(0, 11, 20, "heading"),
            ],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertEqual(head_of(root)[0].tag, "heading")
        self.assertEqual(root.find("heading/history").text, "ON")

    def test_a_line_of_the_opinion_keeps_its_labels(self):
        approved_doc, spans = with_opinion(
            para("No. 1"),
            spans=[span(0, 0, 5, "docketnumber")],
        )
        approved_doc["body"].append(para("HISTORY OF THE CASE and more"))
        spans += [span(3, 0, 7, "history"), span(3, 8, 19, "heading")]

        _xml, root = build(approved_doc, *spans)

        paragraph = root.find("opinion")[-1]
        self.assertEqual([c.tag for c in paragraph], ["history", "heading"])


class TestTheJoins(TestCase):
    """Spans of one label that only punctuation separates are one (#474)."""

    def test_a_date_cut_at_its_bracket_is_one_element(self):
        # 3593/2603: "[" and "June 5, 2024]".
        approved_doc, spans = with_opinion(
            para("[June 5, 2024]"),
            spans=[span(0, 0, 1, "datefiled"), span(0, 1, 14, "datefiled")],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertEqual(root.find("decisiondate").text, "[June 5, 2024]")
        self.assertEqual(head_of(root)[0].tag, "decisiondate")

    def test_two_parties_of_one_line_stay_two(self):
        approved_doc, spans = with_opinion(
            para("Jane ROE; John DOE, Appellants,"),
            para("v."),
            para("STATE."),
            spans=[
                span(0, 0, 8, "party"),
                span(0, 10, 31, "party"),
                span(1, 0, 2, "separator"),
                span(2, 0, 6, "party"),
            ],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertEqual(
            [c.tag for c in root.find("parties")],
            ["party", "party", "separator", "party"],
        )

    def test_a_word_between_two_spans_keeps_them_apart(self):
        body, spans = casebody.repair_spans(
            [para("Jane Roe and Texas John Doe")],
            [span(0, 0, 12, "attorneys"), span(0, 19, 27, "attorneys")],
        )

        self.assertEqual(len(spans), 2)
        self.assertEqual(len(body), 1)


class TestTheCaptionCut(TestCase):
    """Caption spans that cover a paragraph cut it (#474)."""

    def test_a_caption_in_one_block_is_the_parties_and_the_docket(self):
        # 3593/2275: the whole caption is one paragraph.
        text = "Michael BARBER, Appellant, v. MANATEE, Appellee. No. 2D22-3459"
        approved_doc, spans = with_opinion(
            para(text),
            spans=[
                span(0, 0, 26, "party"),
                span(0, 27, 29, "separator"),
                span(0, 30, 48, "party"),
                span(0, 49, 62, "docketnumber"),
            ],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertEqual(
            [c.tag for c in head_of(root)], ["parties", "docketnumber"]
        )
        self.assertEqual(
            [c.tag for c in root.find("parties")],
            ["party", "separator", "party"],
        )
        self.assertEqual(
            root.find("parties/party").text, "Michael BARBER, Appellant,"
        )
        self.assertEqual(root.find("docketnumber").text, "No. 2D22-3459")

    def test_a_citation_before_the_caption_is_a_citation(self):
        # 3930/545079: the engines read "38 Cal.App.5th 421" and the
        # first party as one block, and the tagger left the citation out.
        text = "38 Cal.App.5th 421 MISSIONARY GUADALUPANAS, Appellant,"
        approved_doc, spans = with_opinion(
            para(text),
            para("v."),
            para("Michelle ROUILLARD, Respondent."),
            spans=[
                span(0, 19, 54, "party"),
                span(1, 0, 2, "separator"),
                span(2, 0, 31, "party"),
            ],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertEqual(
            [c.text for c in root.findall("citation")], ["38 Cal.App.5th 421"]
        )
        self.assertEqual(
            [c.tag for c in head_of(root)], ["citation", "parties"]
        )
        self.assertEqual(
            [c.tag for c in root.find("parties")],
            ["party", "separator", "party"],
        )
        self.assertEqual(
            root.find("parties/party").text,
            "MISSIONARY GUADALUPANAS, Appellant,",
        )

    def test_a_citation_before_a_caption_in_one_block_comes_out_too(self):
        text = "38 Cal.App.5th 421 ROE, Appellant, v. STATE, Respondent."
        approved_doc, spans = with_opinion(
            para(text),
            spans=[
                span(0, 19, 34, "party"),
                span(0, 35, 37, "separator"),
                span(0, 38, 56, "party"),
            ],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertEqual(
            [c.tag for c in head_of(root)], ["citation", "parties"]
        )

    def test_words_before_the_caption_that_are_no_citation_stay(self):
        approved_doc, spans = with_opinion(
            para("In the Matter of ROE, Appellant,"),
            spans=[span(0, 17, 32, "party")],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertIsNone(root.find("citation"))
        line = head_of(root)[0]
        self.assertEqual(line.tag, "p")
        self.assertEqual(line.find("party").text, "ROE, Appellant,")

    def test_a_citation_with_a_page_break_inside_stays(self):
        # Moved to the top, it would take its star number with it.
        approved_doc, spans = with_opinion(
            para(
                "38 Cal.App.5th 421 ROE, Appellant,",
                pages=(0, 1),
                breaks=[(3, 1)],
            ),
            spans=[span(0, 19, 34, "party")],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertIsNone(root.find("citation"))

    def test_a_citation_with_a_footnote_mark_stays(self):
        approved_doc, spans = with_opinion(
            para(
                "38 Cal.App.5th 4211 ROE, Appellant,",
                marks=[{"start": 18, "end": 19, "kind": "sup"}],
            ),
            spans=[span(0, 20, 35, "party")],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertIsNone(root.find("citation"))

    def test_a_caption_over_two_paragraphs_is_one_parties(self):
        # 3136/579: "UNITED STATES, Appellee v." then the other party.
        approved_doc, spans = with_opinion(
            para("UNITED STATES, Appellee v."),
            para("Jonathan JOHNSON, Appellant"),
            spans=[
                span(0, 0, 23, "party"),
                span(0, 24, 26, "separator"),
                span(1, 0, 27, "party"),
            ],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertEqual(len(root.findall("parties")), 1)
        self.assertEqual(
            [c.tag for c in root.find("parties")],
            ["party", "separator", "party"],
        )

    def test_a_label_of_no_caption_is_not_cut(self):
        # 3593/2188: a disposition span on "ON" of a heading.
        approved_doc, spans = with_opinion(
            para("No. 1"),
            para("ON MOTION FOR REHEARING", kind="heading"),
            spans=[
                span(0, 0, 5, "docketnumber"),
                span(1, 0, 2, "disposition"),
                span(1, 3, 23, "heading"),
            ],
        )

        _xml, root = build(approved_doc, *spans)

        self.assertEqual(
            [c.tag for c in head_of(root)], ["docketnumber", "heading"]
        )

    def test_a_date_in_a_sentence_stays_a_paragraph(self):
        approved_doc, spans = with_opinion(
            para("No. 1"),
            para("The court ruled on June 5, 2024 for the state."),
            spans=[
                span(0, 0, 5, "docketnumber"),
                span(1, 19, 31, "datefiled"),
                span(1, 36, 45, "court"),
            ],
        )

        _xml, root = build(approved_doc, *spans)

        line = head_of(root)[1]
        self.assertEqual(line.tag, "p")
        self.assertEqual(line.find("decisiondate").text, "June 5, 2024")

    def test_a_page_break_goes_with_its_piece_once(self):
        approved_doc, spans = with_opinion(
            para("ROE, Appellant, v. STATE.", pages=(0, 1), breaks=[(19, 1)]),
            spans=[
                span(0, 0, 15, "party"),
                span(0, 16, 18, "separator"),
                span(0, 19, 25, "party"),
            ],
        )
        approved_doc["body"][1]["pages"] = [1]
        approved_doc["body"][2]["pages"] = [1]

        xml, root = build(approved_doc, *spans)

        self.assertEqual(
            [n.get("label") for n in root.iter("page-number")], ["503"]
        )
        self.assertIn(
            '<party><page-number label="503">*503</page-number>STATE.</party>',
            xml,
        )

    def test_a_mark_across_two_pieces_is_cut(self):
        approved_doc, spans = with_opinion(
            para("No. 1 Court.", marks=[mark(0, 12, "em")]),
            spans=[span(0, 0, 5, "docketnumber"), span(0, 6, 12, "court")],
        )

        xml, root = build(approved_doc, *spans)

        self.assertIn("<docketnumber><em>No. 1</em></docketnumber>", xml)
        self.assertIn("<court><em>Court.</em></court>", xml)

    def test_the_text_of_the_cut_is_every_character(self):
        text = "ROE, Appellant, v. STATE. No. 9 [June 5, 2024]"
        approved_doc, spans = with_opinion(
            para(text),
            spans=[
                span(0, 0, 15, "party"),
                span(0, 16, 18, "separator"),
                span(0, 19, 25, "party"),
                span(0, 26, 31, "docketnumber"),
                span(0, 32, 33, "datefiled"),
                span(0, 33, 46, "datefiled"),
            ],
        )

        _xml, root = build(approved_doc, *spans)

        written = "".join("".join(c.itertext()) for c in head_of(root))
        self.assertEqual(written.replace(" ", ""), text.replace(" ", ""))


def labeled(paragraphs, *labels):
    """Return the paragraphs and one span per ``(index, words, label)``.

    The span is over the first place ``words`` stand in the paragraph.
    """
    return (
        [para(text) for text in paragraphs],
        [
            span(index, paragraphs[index].index(words),
                 paragraphs[index].index(words) + len(words), label)
            for index, words, label in labels
        ],
    )  # fmt: skip


class TestThePartyAfterTheSeparator(TestCase):
    """The bare words after a "v." of a caption line are a party (#679).

    The tagger labels the party before the "v." of a one-line entry and
    its docket number, and leaves the party after it with no label.
    """

    def entry(self, paragraphs, *labels):
        """Build an entry with no author line, and return its head."""
        body, spans = labeled([*paragraphs, "The motion is denied."], *labels)
        _xml, root = build(doc(*body), *spans)
        return root

    def test_the_bare_words_before_the_docket_number_are_a_party(self):
        root = self.entry(
            ["STATE v. ROE 2025-0001", "Supreme Court of Example."],
            (0, "STATE", "party"),
            (0, "v.", "separator"),
            (0, "2025-0001", "docketnumber"),
            (1, "Supreme Court of Example.", "court"),
        )

        self.assertEqual(
            [c.tag for c in head_of(root)],
            ["parties", "docketnumber", "court"],
        )
        self.assertEqual(
            [(c.tag, c.text) for c in root.find("parties")],
            [("party", "STATE"), ("separator", "v."), ("party", "ROE")],
        )
        self.assertEqual(root.find("docketnumber").text, "2025-0001")

    def test_the_bare_words_at_the_end_of_the_line_are_a_party(self):
        root = self.entry(
            ["STATE v. ROE.", "2025-0001"],
            (0, "STATE", "party"),
            (0, "v.", "separator"),
            (1, "2025-0001", "docketnumber"),
        )

        self.assertEqual(
            [(c.tag, c.text) for c in root.find("parties")],
            [("party", "STATE"), ("separator", "v."), ("party", "ROE.")],
        )

    def test_printed_citations_before_the_caption_do_not_stop_it(self):
        """The tagger has no label for a citation, and a line can open
        with two of them, which no rule cuts off (#716 cuts one)."""
        text = "177 Ohio St.3d 1457 2025-Ohio-719 STATE v. ROE 2025-0001"
        root = self.entry(
            [text, "Supreme Court of Example."],
            (0, "STATE", "party"),
            (0, "v.", "separator"),
            (0, "2025-0001", "docketnumber"),
            (1, "Supreme Court of Example.", "court"),
        )

        line = head_of(root)[0]
        self.assertEqual(line.tag, "p")
        self.assertEqual(
            [(c.tag, c.text) for c in line],
            [
                ("party", "STATE"),
                ("separator", "v."),
                ("party", "ROE"),
                ("docketnumber", "2025-0001"),
            ],
        )

    def test_a_party_span_takes_the_bare_words_before_it(self):
        """Two ``party`` spans are two parties, so a name the model cut
        is never written as two."""
        root = self.entry(
            ["STATE OF EXAMPLE VS. JOHN Q. ROE", "Court of Appeal."],
            (0, "STATE OF EXAMPLE", "party"),
            (0, "VS.", "separator"),
            (0, "Q. ROE", "party"),
            (1, "Court of Appeal.", "court"),
        )

        self.assertEqual(
            [c.text for c in root.find("parties")],
            ["STATE OF EXAMPLE", "VS.", "JOHN Q. ROE"],
        )

    def test_a_line_that_opens_with_the_separator_takes_it_too(self):
        root = self.entry(
            ["STATE v.", "v. ROE 2025-0001"],
            (0, "STATE", "party"),
            (0, "v.", "separator"),
            (1, "v.", "separator"),
            (1, "2025-0001", "docketnumber"),
        )

        self.assertEqual(
            [c.tag for c in root.find("parties")],
            ["party", "separator", "separator", "party"],
        )

    def test_bare_words_with_a_number_are_left(self):
        """A docket number the model missed too is never part of a name."""
        root = self.entry(
            ["DOE v. ROE, C.A. No. 5:20-01182", "Example Panel."],
            (0, "DOE", "party"),
            (0, "v.", "separator"),
            (1, "Example Panel.", "court"),
        )

        self.assertEqual(len(root.findall(".//party")), 1)

    def test_a_sentence_that_names_a_case_is_left(self):
        text = "The appeal in STATE v. ROE 2025-0001 is dismissed."
        root = self.entry(
            [text, "Supreme Court of Example."],
            (0, "STATE", "party"),
            (0, "v.", "separator"),
            (0, "2025-0001", "docketnumber"),
            (1, "Supreme Court of Example.", "court"),
        )

        self.assertEqual(len(root.findall(".//party")), 1)

    def test_bare_words_after_another_label_are_left(self):
        root = self.entry(
            ["STATE v. ROE 2025-0001 Franklin", "Supreme Court of Example."],
            (0, "STATE", "party"),
            (0, "v.", "separator"),
            (0, "ROE", "party"),
            (0, "2025-0001", "docketnumber"),
            (1, "Supreme Court of Example.", "court"),
        )

        self.assertEqual(
            [c.text for c in root.findall(".//party")], ["STATE", "ROE"]
        )
        self.assertIsNone(root.find("parties"))

    def test_a_line_turned_down_keeps_its_spans(self):
        """The bare "Franklin" turns the line down, so the ``party``
        before it does not take the bare "JOHN" either."""
        root = self.entry(
            [
                "STATE v. JOHN Q. ROE 2025-0001 Franklin",
                "Supreme Court of Example.",
            ],
            (0, "STATE", "party"),
            (0, "v.", "separator"),
            (0, "Q. ROE", "party"),
            (0, "2025-0001", "docketnumber"),
            (1, "Supreme Court of Example.", "court"),
        )

        self.assertEqual(
            [c.text for c in root.findall(".//party")], ["STATE", "Q. ROE"]
        )

    def test_a_sentence_of_the_opinion_that_opens_with_a_case_is_left(self):
        """With no author line every paragraph is before the first
        author, and the sentence must not carry the head matter down."""
        body, spans = labeled(
            [
                "DOE v. ROE",
                "Supreme Court of Example.",
                "The motion is denied.",
                "STATE v. ROE is controlling.",
                "It is so ordered.",
            ],
            (0, "DOE", "party"),
            (0, "v.", "separator"),
            (0, "ROE", "party"),
            (1, "Supreme Court of Example.", "court"),
            (3, "STATE", "party"),
            (3, "v.", "separator"),
        )

        new_body, new_spans = casebody.repair_spans(body, spans)

        # The caption line is cut in three, so the opinion starts at 4
        # and the sentence is paragraph 5.
        self.assertEqual(
            casebody.head_matter_end(
                new_body, casebody._spans_by_paragraph(new_body, new_spans)
            ),
            4,
        )
        self.assertEqual(new_body[5]["text"], "STATE v. ROE is controlling.")
        self.assertEqual(
            [row["label"] for row in new_spans if row["paragraph"] == 5],
            ["party", "separator"],
        )

    def test_the_stored_spans_do_not_change(self):
        body, spans = labeled(
            ["STATE v. ROE 2025-0001"],
            (0, "STATE", "party"),
            (0, "v.", "separator"),
            (0, "2025-0001", "docketnumber"),
        )
        before = [dict(row) for row in spans]

        casebody.repair_spans(body, spans)

        self.assertEqual(spans, before)


class TestACaptionLineOfTwoElements(TestCase):
    """A line several caption spans cover is a caption line (#679).

    An entry with no author line ends its head matter after the last
    caption line. A line that holds two elements has no span that
    covers it whole, and the head matter ended at the "v." above it.
    """

    def test_the_head_matter_runs_past_the_separator(self):
        body, spans = labeled(
            [
                "166 Ohio St.3d 1431 2022-Ohio-871",
                "DOE",
                "v.",
                "ROE 2025-0001",
                "Supreme Court of Example. March 18, 2022",
                "The motion is denied.",
            ],
            (1, "DOE", "party"),
            (2, "v.", "separator"),
            (3, "ROE", "party"),
            (3, "2025-0001", "docketnumber"),
            (4, "Supreme Court of Example.", "court"),
            (4, "March 18, 2022", "datefiled"),
        )

        _xml, root = build(doc(*body), *spans)

        self.assertEqual(
            [c.tag for c in head_of(root)],
            ["p", "parties", "docketnumber", "court", "decisiondate"],
        )
        self.assertEqual(
            [c.text for c in root.find("parties")], ["DOE", "v.", "ROE"]
        )
        self.assertEqual(
            [c.text for c in root.find("opinion")], ["The motion is denied."]
        )

    def test_a_caption_of_such_lines_alone_is_head_matter(self):
        """No line of it has a span that covers it whole."""
        body, spans = labeled(
            ["DOE v.", "ROE 2025-0001", "The motion is denied."],
            (0, "DOE", "party"),
            (0, "v.", "separator"),
            (1, "ROE", "party"),
            (1, "2025-0001", "docketnumber"),
        )

        _xml, root = build(doc(*body), *spans)

        self.assertEqual(
            [c.tag for c in head_of(root)], ["parties", "docketnumber"]
        )
        self.assertEqual(
            [c.tag for c in root.find("parties")],
            ["party", "separator", "party"],
        )

    def test_a_line_with_bare_words_does_not_carry_the_head_matter(self):
        """A date and a court named in a sentence are no caption line.

        The first line has no span, so the leading run of tagged
        paragraphs is empty and the caption lines alone say where the
        head matter ends.
        """
        body, spans = labeled(
            [
                "2022-Ohio-871",
                "DOE v. ROE",
                "The Example Court ruled on March 18, 2022 and we agree.",
            ],
            (1, "DOE", "party"),
            (1, "v.", "separator"),
            (1, "ROE", "party"),
            (2, "Example Court", "court"),
            (2, "March 18, 2022", "datefiled"),
        )

        _xml, root = build(doc(*body), *spans)

        self.assertEqual(
            [c.tag for c in head_of(root)], ["citation", "parties"]
        )
        self.assertEqual(len(root.findall("opinion/p")), 1)


class TestTheHeadMatterHasNoBold(TestCase):
    """The engines read a caption in bold; a CAP head matter has none (#474)."""

    def test_a_bold_party_has_no_strong(self):
        approved_doc, spans = with_opinion(
            para("Jane ROE,", marks=[mark(0, 9, "strong")]),
            para("v."),
            para("STATE.", marks=[mark(0, 6, "strong")]),
            spans=[
                span(0, 0, 9, "party"),
                span(1, 0, 2, "separator"),
                span(2, 0, 6, "party"),
            ],
        )

        xml, root = build(approved_doc, *spans)

        self.assertNotIn("<strong>", xml)
        self.assertEqual(root.find("parties/party").text, "Jane ROE,")

    def test_an_italic_of_the_head_matter_is_kept(self):
        approved_doc, spans = with_opinion(
            para("In re Smith", marks=[mark(6, 11, "em")]),
            spans=[span(0, 0, 11, "party")],
        )

        xml, _root = build(approved_doc, *spans)

        self.assertIn("<em>Smith</em>", xml)

    def test_the_opinion_keeps_its_bold(self):
        approved_doc, spans = with_opinion(
            para("No. 1", marks=[mark(0, 5, "strong")]),
            spans=[span(0, 0, 5, "docketnumber")],
        )
        approved_doc["body"][2]["marks"] = [mark(3, 9, "strong")]

        xml, _root = build(approved_doc, *spans)

        self.assertIn("<docketnumber>No. 1</docketnumber>", xml)
        self.assertIn("We <strong>affirm</strong>.", xml)

    def test_the_approved_object_does_not_change(self):
        approved_doc, spans = with_opinion(
            para("ROE, v.", marks=[mark(0, 7, "strong")]),
            spans=[span(0, 0, 4, "party"), span(0, 5, 7, "separator")],
        )
        before = json.dumps(approved_doc, sort_keys=True)
        spans_before = json.dumps(spans, sort_keys=True)

        build(approved_doc, *spans)

        self.assertEqual(json.dumps(approved_doc, sort_keys=True), before)
        self.assertEqual(json.dumps(spans, sort_keys=True), spans_before)


class TestTheSyllabus(TestCase):
    """``casebody.syllabus_range`` (#518): the untagged run under its
    heading is the syllabus, one element per paragraph."""

    SYLLABUS = "Syllabus *"
    FIRST = "Ford Motor Company is a global auto company."
    HELD = "Held: The connection is close enough. Pp. 1023-1032."
    POINT = "(a) The Due Process Clause limits a state court, No. 19-368."
    DISPOSITION = "No. 19-368, 395 Mont. 478, affirmed."
    VOTE = "KAGAN, J., delivered the opinion of the Court."
    COUNSEL = "Sean Marotta, Washington, DC, for the petitioner."
    AUTHOR = "Justice KAGAN delivered the opinion of the Court."
    BODY = "In each of these two cases, a state court held so."

    COURT = "Supreme Court of the United States."
    DATE = "Decided March 25, 2021"

    def caption(self):
        return [para(self.COURT), para(self.DATE)]

    def caption_spans(self):
        return [
            span(0, 0, len(self.COURT), "court"),
            span(1, 0, len(self.DATE), "datefiled"),
        ]

    def tail(self, at):
        """The disposition line, the vote line, the attorneys and the
        author, from paragraph ``at``."""
        paragraphs = [
            para(self.DISPOSITION),
            para(self.VOTE),
            para(self.COUNSEL),
            para(self.AUTHOR),
            para(self.BODY),
        ]
        spans = [
            span(at, 0, len("No. 19-368"), "docketnumber"),
            span(
                at, len("No. 19-368, "), len(self.DISPOSITION), "disposition"
            ),
            span(at + 1, 0, len(self.VOTE), "judges"),
            span(at + 2, 0, len(self.COUNSEL), "attorneys"),
            span(at + 3, 0, len(self.AUTHOR), "author"),
        ]
        return paragraphs, spans

    def scotus(self, heading=None, **fields):
        heading = heading or para(
            self.SYLLABUS, kind="heading", marks=[mark(9, 10, "sup")], **fields
        )
        tail, tail_spans = self.tail(6)
        document = doc(
            *self.caption(),
            heading,
            para(self.FIRST),
            para(self.HELD, marks=[mark(0, 5, "em")]),
            para(self.POINT),
            *tail,
            footnotes=[
                note(
                    "*",
                    text="The syllabus constitutes no part of the opinion.",
                )
            ],
        )
        spans = [
            *self.caption_spans(),
            # A party at the start of a syllabus paragraph, and a
            # citation the tagger reads as a docket number inside one.
            span(3, 0, len("Ford Motor Company"), "party"),
            span(
                5,
                self.POINT.index("No. 19-368"),
                self.POINT.index("No. 19-368") + len("No. 19-368"),
                "docketnumber",
            ),
            *tail_spans,
        ]
        return document, spans

    def syllabus_texts(self, root):
        return [
            "".join(element.itertext()) for element in root.findall("syllabus")
        ]

    def test_the_run_under_the_heading_is_the_syllabus(self):
        document, spans = self.scotus()

        xml, root = build(document, *spans)

        self.assertEqual(
            self.syllabus_texts(root), [self.FIRST, self.HELD, self.POINT]
        )
        head = [child.tag for child in root if child.tag != "opinion"]
        self.assertEqual(
            head,
            [
                "court",
                "decisiondate",
                "heading",
                "syllabus",
                "syllabus",
                "syllabus",
                "p",
                "judges",
                "attorneys",
            ],
        )
        # The disposition line closes the run and keeps its spans.
        closer = root.findall("p")[0]
        self.assertEqual(
            [child.tag for child in closer], ["docketnumber", "disposition"]
        )

    def test_a_span_inside_the_syllabus_writes_no_element(self):
        document, spans = self.scotus()

        _xml, root = build(document, *spans)

        self.assertEqual(
            [
                [child.tag for child in element]
                for element in root.findall("syllabus")
            ],
            [[], ["em"], []],
        )

    def test_a_party_at_the_start_of_a_paragraph_does_not_close_the_run(self):
        document, spans = self.scotus()
        spans = [s for s in spans if s["label"] != "party"]
        spans.append(span(3, 0, len("Ford Motor Company"), "party"))

        _xml, root = build(document, *spans)

        self.assertEqual(len(root.findall("syllabus")), 3)

    def test_a_caption_line_read_as_heading_then_history_closes_the_run(self):
        """The flicker of #474 on the W. Va. appeal line: ``heading``
        over most of it and ``history`` over its tail."""
        appeal = (
            "Appeal from the Circuit Court of Mercer County, The Honorable "
            "William J. Sadler, Judge, Civil Action No. 15-D-24"
        )
        document = doc(
            *self.caption(),
            para("Syllabus by the Court", kind="heading"),
            para("1. A statute is read as a whole."),
            para(appeal, kind="heading"),
            para(self.COUNSEL),
            para("WORKMAN, JUSTICE:", kind="heading"),
            para(self.BODY),
        )
        cut = appeal.index("Judge, Civil")
        spans = [
            *self.caption_spans(),
            span(4, 0, cut, "heading"),
            span(4, cut, len(appeal), "history"),
            span(5, 0, len(self.COUNSEL), "attorneys"),
            span(6, 0, 17, "author"),
        ]

        _xml, root = build(document, *spans)

        self.assertEqual(
            self.syllabus_texts(root), ["1. A statute is read as a whole."]
        )
        # The line is written as the tagger left it, outside the run,
        # after the syllabus heading, which keeps its place.
        line = root.findall("heading")[1]
        self.assertEqual("".join(line.itertext()), appeal)
        self.assertIsNotNone(line.find("history"))

    def test_a_heading_alone_inside_the_run_closes_nothing(self):
        tail, tail_spans = self.tail(6)
        document = doc(
            *self.caption(),
            para("Syllabus", kind="heading"),
            para(self.FIRST),
            para("Held", kind="heading"),
            para(self.HELD),
            *tail,
        )
        spans = [*self.caption_spans(), span(4, 0, 4, "heading"), *tail_spans]

        _xml, root = build(document, *spans)

        self.assertEqual(
            self.syllabus_texts(root), [self.FIRST, "Held", self.HELD]
        )

    def test_the_stamp_on_the_heading_opens_the_run(self):
        """The ``SYLLABUS`` detection over the heading, carried by the
        ensemble and the approved text; the heading is consumed."""
        document, spans = self.scotus(syllabus_start=True)
        document["body"][2]["text"] = "Syllabus"
        document["body"][2]["marks"] = []

        _xml, root = build(document, *spans)

        self.assertEqual(len(root.findall("syllabus")), 3)
        self.assertEqual(root.find("heading").text, "Syllabus")

    def test_the_heading_keeps_its_page_number_and_its_footnote_mark(self):
        """The star number is a citation anchor and the mark is the
        reference of the syllabus note: neither may go with the run."""
        document, spans = self.scotus()
        # The heading opens page 503, and the run goes on under it.
        for paragraph in document["body"][2:]:
            paragraph["pages"] = [1]

        _xml, root = build(document, *spans)

        heading = root.find("heading")
        self.assertEqual(
            [child.tag for child in heading], ["page-number", "footnotemark"]
        )
        self.assertEqual(heading.find("page-number").get("label"), "503")
        self.assertEqual(root.findall("syllabus")[0].find("page-number"), None)

    def test_a_stamped_caption_line_falls_through_to_the_heading(self):
        """A box drawn a line high stamps the date line, which the
        caption spans close at once; the heading below opens the run."""
        document, spans = self.scotus()
        document["body"][1]["syllabus_start"] = True

        _xml, root = build(document, *spans)

        self.assertEqual(
            self.syllabus_texts(root), [self.FIRST, self.HELD, self.POINT]
        )
        self.assertEqual(root.find("decisiondate").text, self.DATE)

    def test_a_stamp_with_other_words_starts_the_run_at_that_paragraph(self):
        """A curator's box over the first paragraph of the syllabus."""
        tail, tail_spans = self.tail(5)
        document = doc(
            *self.caption(),
            para(self.FIRST, syllabus_start=True),
            para(self.HELD),
            para(self.POINT),
            *tail,
        )

        _xml, root = build(document, *self.caption_spans(), *tail_spans)

        self.assertEqual(
            self.syllabus_texts(root), [self.FIRST, self.HELD, self.POINT]
        )

    def test_syllabus_by_the_court_with_numbered_points(self):
        """The wording of N.W.2d and S.E.2d, with no footnote, and the
        points as list items: one element each, with no item in it."""
        tail, tail_spans = self.tail(5)
        document = doc(
            *self.caption(),
            para("SYLLABUS BY THE COURT", kind="heading"),
            para(
                "1. Statutes. A statute is read as a whole.",
                kind="list_item",
                marks=[mark(0, 42, "li")],
                list="ol",
            ),
            para(
                "2. Appeal and Error. The court reviews de novo.",
                kind="list_item",
                marks=[mark(0, 47, "li")],
                list="ol",
            ),
            *tail,
        )

        xml, root = build(document, *self.caption_spans(), *tail_spans)

        self.assertEqual(
            self.syllabus_texts(root),
            [
                "1. Statutes. A statute is read as a whole.",
                "2. Appeal and Error. The court reviews de novo.",
            ],
        )
        self.assertNotIn("<li>", xml)
        self.assertNotIn("<ol>", xml)

    def test_without_a_closer_the_run_ends_at_the_author_line(self):
        document = doc(
            *self.caption(),
            para(self.SYLLABUS, kind="heading", marks=[mark(9, 10, "sup")]),
            para(self.FIRST),
            para(self.HELD),
            para(self.AUTHOR),
            para(self.BODY),
            footnotes=[note("*")],
        )
        spans = [*self.caption_spans(), span(5, 0, len(self.AUTHOR), "author")]

        _xml, root = build(document, *spans)

        self.assertEqual(self.syllabus_texts(root), [self.FIRST, self.HELD])
        opinion = root.find("opinion")
        self.assertEqual(opinion[0].tag, "author")
        self.assertEqual(opinion.findall("syllabus"), [])

    def test_with_no_closer_and_no_author_nothing_is_written(self):
        """A per curiam whose spans mark off no end: the run would
        swallow the opinion, so the heading stays a heading."""
        document = doc(
            *self.caption(),
            para(self.SYLLABUS, kind="heading", marks=[mark(9, 10, "sup")]),
            para(self.FIRST),
            para(self.BODY),
            footnotes=[note("*")],
        )

        _xml, root = build(document, *self.caption_spans())

        self.assertEqual(root.findall("syllabus"), [])
        self.assertEqual(len(root.findall(".//heading")), 1)

    def test_a_per_curiam_with_a_dissent_keeps_its_text(self):
        """The first author span of a per curiam is the dissent's: a
        stamp or a heading in the per curiam's own text opens nothing,
        and a run with no closer stops at the end of the head matter."""
        document = doc(
            *self.caption(),
            para("The per curiam opens here.", syllabus_start=True),
            para("Syllabus", kind="heading"),
            para("More of the per curiam."),
            para("Justice THOMAS, dissenting."),
            para("I respectfully dissent."),
        )
        spans = [*self.caption_spans(), span(5, 0, 27, "author")]

        _xml, root = build(document, *spans)

        self.assertEqual(root.findall(".//syllabus"), [])
        opinions = root.findall("opinion")
        self.assertEqual(
            [o.get("type") for o in opinions], ["majority", "dissent"]
        )
        self.assertEqual(
            [p.text for p in opinions[0].findall("p")],
            ["The per curiam opens here.", "More of the per curiam."],
        )

    def test_a_per_curiam_with_a_dissent_still_takes_a_closed_syllabus(self):
        document = doc(
            *self.caption(),
            para("Syllabus", kind="heading"),
            para(self.FIRST),
            para(self.COUNSEL),
            para("The per curiam opens here."),
            para("Justice THOMAS, dissenting."),
        )
        spans = [
            *self.caption_spans(),
            span(4, 0, len(self.COUNSEL), "attorneys"),
            span(6, 0, 27, "author"),
        ]

        _xml, root = build(document, *spans)

        self.assertEqual(self.syllabus_texts(root), [self.FIRST])

    def test_no_heading_and_no_stamp_is_no_syllabus(self):
        tail, tail_spans = self.tail(3)
        document = doc(*self.caption(), para(self.FIRST), *tail)

        _xml, root = build(document, *self.caption_spans(), *tail_spans)

        self.assertEqual(root.findall("syllabus"), [])

    def test_a_syllabus_heading_inside_the_opinion_is_no_opener(self):
        document = doc(
            *self.caption(),
            para(self.AUTHOR),
            para(self.BODY),
            para("Syllabus", kind="heading"),
            para(self.FIRST),
        )
        spans = [*self.caption_spans(), span(2, 0, len(self.AUTHOR), "author")]

        _xml, root = build(document, *spans)

        self.assertEqual(root.findall(".//syllabus"), [])

    def test_a_citation_line_of_the_syllabus_stays_in_it(self):
        tail, tail_spans = self.tail(5)
        cite = (
            "Bristol-Myers Squibb Co. v. Superior Court, 582 U.S. 255 (2017)."
        )
        document = doc(
            *self.caption(),
            para("Syllabus", kind="heading"),
            para(self.FIRST),
            para(cite),
            *tail,
        )

        _xml, root = build(document, *self.caption_spans(), *tail_spans)

        self.assertEqual(root.findall("citation"), [])
        self.assertEqual(self.syllabus_texts(root), [self.FIRST, cite])

    def test_the_footnote_of_the_heading_goes_with_the_first_opinion(self):
        document, spans = self.scotus()

        xml, root = build(document, *spans)

        self.assertEqual(
            [n.get("label") for n in root.find("opinion").findall("footnote")],
            ["*"],
        )
        self.assertIn(
            "<footnotemark>*</footnotemark>", xml.split("<opinion")[0]
        )

    def test_the_display_tints_the_syllabus(self):
        document, spans = self.scotus()

        xml, _root = build(document, *spans)

        self.assertIn('data-role="syllabus"', casebody.display_html(xml))

    def test_the_schema_says_so(self):
        document, spans = self.scotus()

        _xml, root = build(document, *spans)

        self.assertEqual(root.get("schema"), "2")
