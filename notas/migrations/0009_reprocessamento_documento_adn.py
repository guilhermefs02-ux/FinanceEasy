from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("notas", "0008_controles_concluido"),
    ]

    operations = [
        migrations.AddField(
            model_name="documentoadn",
            name="reprocessado",
            field=models.BooleanField(default=False),
        ),
    ]
