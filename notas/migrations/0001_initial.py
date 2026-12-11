from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Cliente",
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
                ("razao_social", models.CharField(max_length=255)),
                ("nome_fantasia", models.CharField(max_length=255, blank=True)),
                ("cnpj", models.CharField(max_length=14, unique=True)),
                ("ativo", models.BooleanField(default=True)),
                ("utiliza_procuracao", models.BooleanField(default=False)),
                ("data_cadastro", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "verbose_name": "Cliente",
                "verbose_name_plural": "Clientes",
                "ordering": ["razao_social"],
            },
        ),
        migrations.CreateModel(
            name="CertificadoDigital",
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
                    "tipo_titular",
                    models.CharField(
                        max_length=10,
                        choices=[
                            ("RENNOVE", "Rennove"),
                            ("CLIENTE", "Cliente"),
                        ],
                    ),
                ),
                ("identificacao", models.CharField(max_length=255)),
                ("cnpj_titular", models.CharField(max_length=14)),
                ("validade_inicio", models.DateField(null=True, blank=True)),
                ("validade_fim", models.DateField(null=True, blank=True)),
                ("arquivo_pfx_criptografado", models.BinaryField()),
                ("senha_criptografada", models.BinaryField()),
                ("ativo", models.BooleanField(default=True)),
                ("data_cadastro", models.DateTimeField(auto_now_add=True)),
                (
                    "cliente",
                    models.ForeignKey(
                        to="notas.cliente",
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="certificados",
                        null=True,
                        blank=True,
                    ),
                ),
            ],
            options={
                "verbose_name": "Certificado digital",
                "verbose_name_plural": "Certificados digitais",
                "ordering": ["identificacao"],
            },
        ),
        migrations.CreateModel(
            name="Procuracao",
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
                ("identificacao", models.CharField(max_length=255, blank=True)),
                ("validade_inicio", models.DateField(null=True, blank=True)),
                ("validade_fim", models.DateField(null=True, blank=True)),
                ("ativo", models.BooleanField(default=True)),
                ("observacoes", models.TextField(blank=True)),
                ("data_cadastro", models.DateTimeField(auto_now_add=True)),
                (
                    "cliente",
                    models.ForeignKey(
                        to="notas.cliente",
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="procuracoes",
                    ),
                ),
                (
                    "certificado",
                    models.ForeignKey(
                        to="notas.certificadodigital",
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="procuracoes",
                    ),
                ),
            ],
            options={
                "verbose_name": "Procuração",
                "verbose_name_plural": "Procurações",
                "ordering": ["-data_cadastro"],
            },
        ),
        migrations.CreateModel(
            name="ControleNSU",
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
                ("ultimo_nsu_processado", models.PositiveBigIntegerField(default=0)),
                ("ultima_consulta", models.DateTimeField(null=True, blank=True)),
                ("data_atualizacao", models.DateTimeField(auto_now=True)),
                (
                    "cliente",
                    models.OneToOneField(
                        to="notas.cliente",
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="controle_nsu",
                    ),
                ),
            ],
            options={
                "verbose_name": "Controle NSU",
                "verbose_name_plural": "Controles NSU",
            },
        ),
        migrations.CreateModel(
            name="NotaFiscal",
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
                ("numero", models.CharField(max_length=50)),
                ("chave_acesso", models.CharField(max_length=100)),
                ("prestador", models.CharField(max_length=255, blank=True)),
                ("tomador", models.CharField(max_length=255, blank=True)),
                ("cnpj_prestador", models.CharField(max_length=20, blank=True)),
                ("cnpj_tomador", models.CharField(max_length=20, blank=True)),
                ("data_emissao", models.DateField(null=True, blank=True)),
                (
                    "valor_servicos",
                    models.DecimalField(max_digits=15, decimal_places=2),
                ),
                (
                    "status",
                    models.CharField(
                        max_length=10,
                        choices=[
                            ("PENDENTE", "Pendente de verificação"),
                            ("ATIVA", "Ativa"),
                            ("CANCELADA", "Cancelada"),
                        ],
                        default="PENDENTE",
                    ),
                ),
                (
                    "origem",
                    models.CharField(
                        max_length=10,
                        choices=[
                            ("MANUAL", "Importação manual"),
                            ("ADN", "Portal Nacional - ADN"),
                        ],
                        default="MANUAL",
                    ),
                ),
                ("tipo_ambiente", models.CharField(max_length=30, blank=True)),
                ("nsu", models.PositiveBigIntegerField(null=True, blank=True)),
                (
                    "arquivo_xml",
                    models.FileField(upload_to="xml_notas/", blank=True),
                ),
                ("data_importacao", models.DateTimeField(auto_now_add=True)),
                ("data_atualizacao", models.DateTimeField(auto_now=True)),
                (
                    "cliente",
                    models.ForeignKey(
                        to="notas.cliente",
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="notas",
                        null=True,
                        blank=True,
                    ),
                ),
            ],
            options={
                "verbose_name": "Nota fiscal",
                "verbose_name_plural": "Notas fiscais",
                "ordering": ["-data_emissao", "-numero"],
            },
        ),
        migrations.CreateModel(
            name="EventoFiscal",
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
                ("chave_acesso", models.CharField(max_length=100)),
                ("tipo_evento", models.CharField(max_length=100)),
                ("data_evento", models.DateTimeField(null=True, blank=True)),
                (
                    "arquivo_xml",
                    models.FileField(upload_to="xml_eventos/", blank=True),
                ),
                ("data_importacao", models.DateTimeField(auto_now_add=True)),
                (
                    "cliente",
                    models.ForeignKey(
                        to="notas.cliente",
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="eventos",
                    ),
                ),
                (
                    "nota_fiscal",
                    models.ForeignKey(
                        to="notas.notafiscal",
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="eventos",
                        null=True,
                        blank=True,
                    ),
                ),
            ],
            options={
                "verbose_name": "Evento fiscal",
                "verbose_name_plural": "Eventos fiscais",
                "ordering": ["-data_importacao"],
            },
        ),
        migrations.CreateModel(
            name="Sincronizacao",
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
                    "status",
                    models.CharField(
                        max_length=15,
                        choices=[
                            ("AGUARDANDO", "Aguardando"),
                            ("PROCESSANDO", "Processando"),
                            ("CONCLUIDA", "Concluída"),
                            ("COM_ERROS", "Concluída com erros"),
                            ("FALHOU", "Falhou"),
                        ],
                        default="AGUARDANDO",
                    ),
                ),
                ("nsu_inicial", models.PositiveBigIntegerField(default=0)),
                ("nsu_final", models.PositiveBigIntegerField(default=0)),
                ("quantidade_documentos", models.PositiveIntegerField(default=0)),
                ("quantidade_notas", models.PositiveIntegerField(default=0)),
                ("quantidade_eventos", models.PositiveIntegerField(default=0)),
                ("quantidade_erros", models.PositiveIntegerField(default=0)),
                ("mensagem_erro", models.TextField(blank=True)),
                ("data_inicio", models.DateTimeField(auto_now_add=True)),
                ("data_conclusao", models.DateTimeField(null=True, blank=True)),
                (
                    "cliente",
                    models.ForeignKey(
                        to="notas.cliente",
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="sincronizacoes",
                    ),
                ),
                (
                    "usuario",
                    models.ForeignKey(
                        to=settings.AUTH_USER_MODEL,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="sincronizacoes_nfse",
                        null=True,
                        blank=True,
                    ),
                ),
            ],
            options={
                "verbose_name": "Sincronização",
                "verbose_name_plural": "Sincronizações",
                "ordering": ["-data_inicio"],
            },
        ),
        migrations.AddConstraint(
            model_name="notafiscal",
            constraint=models.UniqueConstraint(
                fields=("cliente", "chave_acesso"),
                name="unique_nota_por_cliente",
            ),
        ),
        migrations.AddConstraint(
            model_name="eventofiscal",
            constraint=models.UniqueConstraint(
                fields=("cliente", "nsu"),
                name="unique_evento_nsu_cliente",
            ),
        ),
    ]
