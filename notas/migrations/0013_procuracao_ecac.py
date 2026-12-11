from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("notas", "0012_remover_modulo_nfe_comercio")]

    operations = [
        migrations.CreateModel(
            name="ProcuracaoECAC",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("nome", models.CharField(max_length=255)),
                ("documento", models.CharField(db_index=True, max_length=14, unique=True)),
                ("validade", models.DateField()),
                ("situacao", models.CharField(choices=[("ATIVA", "Ativa"), ("EXPIRADA", "Expirada")], max_length=10)),
                ("origem", models.CharField(default="e-CAC - Recebidas", max_length=30)),
                ("atualizado_em", models.DateTimeField(auto_now=True)),
            ],
            options={
                "verbose_name": "Procuração e-CAC",
                "verbose_name_plural": "Procurações e-CAC",
                "ordering": ["validade", "nome"],
            },
        ),
    ]
