from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("scanning", "0077_page_edit_move_ordinal"),
    ]

    operations = [
        migrations.AlterField(
            model_name="bracketreading",
            name="raw",
            field=models.CharField(
                help_text="The token as dots.mocr wrote it, for the card.",
                max_length=128,
            ),
        ),
    ]
