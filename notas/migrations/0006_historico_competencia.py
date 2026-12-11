from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("notas", "0005_certificado_contador_pf"),
    ]

    operations = [
        migrations.AddField(
            model_name="notafiscal",
            name="competencia",
            field=models.DateField(
                null=True,
                blank=True,
                db_index=True,
            ),
        ),

        migrations.CreateModel(
            name="ControleNSUHistorico",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "ultimo_nsu_processado",
                    models.PositiveBigIntegerField(default=0),
                ),
                (
                    "concluido",
                    models.BooleanField(default=False),
                ),
                (
                    "ultima_consulta",
                    models.DateTimeField(null=True, blank=True),
                ),
                (
                    "data_atualizacao",
                    models.DateTimeField(auto_now=True),
                ),
                (
                    "cliente",
                    models.OneToOneField(
                        to="notas.cliente",
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="controle_nsu_historico",
                    ),
                ),
            ],
            options={
                "verbose_name": "Controle NSU histórico",
                "verbose_name_plural": "Controles NSU históricos",
            },
        ),
    ]
