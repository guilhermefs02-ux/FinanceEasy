from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("notas", "0007_controle_nsu_reconciliacao"),
    ]

    operations = [
        migrations.AddField(
            model_name="controlensu",
            name="concluido",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="controlensureconciliacao",
            name="concluido",
            field=models.BooleanField(default=False),
        ),
    ]
