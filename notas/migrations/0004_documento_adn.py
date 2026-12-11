from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("notas", "0003_reparar_tabelas_ausentes"),
    ]

    operations = [
        migrations.CreateModel(
            name="DocumentoADN",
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
                ("nsu", models.PositiveBigIntegerField()),
                ("chave_acesso", models.CharField(max_length=100, blank=True)),
                ("tipo_documento", models.CharField(max_length=20, default="NFSE")),
                ("nome_arquivo", models.CharField(max_length=255)),
                ("conteudo_xml", models.BinaryField()),
                ("data_geracao", models.DateTimeField(null=True, blank=True)),
                ("data_importacao", models.DateTimeField(auto_now_add=True)),
                (
                    "cliente",
                    models.ForeignKey(
                        to="notas.cliente",
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="documentos_adn",
                    ),
                ),
            ],
            options={
                "verbose_name": "XML extraído do ADN",
                "verbose_name_plural": "XMLs extraídos do ADN",
                "ordering": ["nsu"],
            },
        ),
        migrations.AddConstraint(
            model_name="documentoadn",
            constraint=models.UniqueConstraint(
                fields=("cliente", "nsu"),
                name="unique_documento_adn_nsu_cliente",
            ),
        ),
    ]
