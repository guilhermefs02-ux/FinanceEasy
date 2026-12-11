from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("notas", "0006_historico_competencia"),
    ]

    operations = [
        migrations.CreateModel(
            name="ControleNSUReconciliacao",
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
                        related_name="controle_nsu_reconciliacao",
                    ),
                ),
            ],
            options={
                "verbose_name": "Controle NSU de reconciliação",
                "verbose_name_plural": "Controles NSU de reconciliação",
            },
        ),
    ]
