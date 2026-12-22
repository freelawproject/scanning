from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("scanning", "0077_page_edit_move_ordinal"),
    ]

    operations = [
        migrations.AlterField(
            model_name="opinioncard",
            name="check_name",
            field=models.CharField(
                choices=[
                    ("engines_disagree", "The engines do not all agree"),
                    ("no_majority", "No two engines agree on a block"),
                    ("single_engine", "One engine alone read a block"),
                    ("reading_order", "The reading order needs a check"),
                    ("column_edge", "A column starts or ends here"),
                    ("partial_redaction", "A redaction covers part of a cell"),
                    (
                        "undetected_text",
                        "Text where the detections drew nothing",
                    ),
                    ("page_not_read", "This page has no text"),
                    (
                        "footnote_unsure",
                        "An engine read a footnote no detection covers",
                    ),
                    ("blockquote_list", "A blockquote may be a list"),
                    (
                        "syllabus_unsure",
                        "The syllabus box and the syllabus heading disagree",
                    ),
                    ("page_gap", "A gap in the printed page numbers"),
                    ("stale_page_number", "The printed number changed"),
                    ("orphaned_opinion", "No boundary matches this opinion"),
                    (
                        "unresolved_edit",
                        "A human edit no longer fits the text",
                    ),
                    ("figure_one_engine", "One engine alone drew a picture"),
                    ("figure_to_check", "A picture to check"),
                    (
                        "foreign_footnotes",
                        "Footnotes of the opinion before are left out",
                    ),
                    (
                        "inputs_changed",
                        "The boxes changed after the approval",
                    ),
                ],
                help_text="The finding of the page the card answers.",
                max_length=50,
            ),
        ),
        migrations.AlterField(
            model_name="opinionfinding",
            name="check_name",
            field=models.CharField(
                choices=[
                    ("engines_disagree", "The engines do not all agree"),
                    ("no_majority", "No two engines agree on a block"),
                    ("single_engine", "One engine alone read a block"),
                    ("reading_order", "The reading order needs a check"),
                    ("column_edge", "A column starts or ends here"),
                    ("partial_redaction", "A redaction covers part of a cell"),
                    (
                        "undetected_text",
                        "Text where the detections drew nothing",
                    ),
                    ("page_not_read", "This page has no text"),
                    (
                        "footnote_unsure",
                        "An engine read a footnote no detection covers",
                    ),
                    ("blockquote_list", "A blockquote may be a list"),
                    (
                        "syllabus_unsure",
                        "The syllabus box and the syllabus heading disagree",
                    ),
                    ("page_gap", "A gap in the printed page numbers"),
                    ("stale_page_number", "The printed number changed"),
                    ("orphaned_opinion", "No boundary matches this opinion"),
                    (
                        "unresolved_edit",
                        "A human edit no longer fits the text",
                    ),
                    ("figure_one_engine", "One engine alone drew a picture"),
                    ("figure_to_check", "A picture to check"),
                    (
                        "foreign_footnotes",
                        "Footnotes of the opinion before are left out",
                    ),
                    (
                        "inputs_changed",
                        "The boxes changed after the approval",
                    ),
                ],
                db_index=True,
                max_length=50,
            ),
        ),
        migrations.AlterField(
            model_name="opinionfindingdismissal",
            name="check_name",
            field=models.CharField(
                choices=[
                    ("engines_disagree", "The engines do not all agree"),
                    ("no_majority", "No two engines agree on a block"),
                    ("single_engine", "One engine alone read a block"),
                    ("reading_order", "The reading order needs a check"),
                    ("column_edge", "A column starts or ends here"),
                    ("partial_redaction", "A redaction covers part of a cell"),
                    (
                        "undetected_text",
                        "Text where the detections drew nothing",
                    ),
                    ("page_not_read", "This page has no text"),
                    (
                        "footnote_unsure",
                        "An engine read a footnote no detection covers",
                    ),
                    ("blockquote_list", "A blockquote may be a list"),
                    (
                        "syllabus_unsure",
                        "The syllabus box and the syllabus heading disagree",
                    ),
                    ("page_gap", "A gap in the printed page numbers"),
                    ("figure_one_engine", "One engine alone drew a picture"),
                    ("figure_to_check", "A picture to check"),
                    (
                        "foreign_footnotes",
                        "Footnotes of the opinion before are left out",
                    ),
                    (
                        "inputs_changed",
                        "The boxes changed after the approval",
                    ),
                ],
                max_length=50,
            ),
        ),
    ]
