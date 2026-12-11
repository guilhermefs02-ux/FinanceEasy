from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    initial = True

    dependencies = [migrations.swappable_dependency(settings.AUTH_USER_MODEL)]

    operations = [
        migrations.CreateModel(
            name="ImportacaoPlanilha",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("nome_arquivo", models.CharField(max_length=255)),
                ("sha256", models.CharField(max_length=64, unique=True)),
                ("arquivo_original_criptografado", models.BinaryField()),
                ("total_abas", models.PositiveIntegerField(default=0)),
                ("status", models.CharField(choices=[("RECEBIDA", "Recebida"), ("PROCESSADA", "Processada"), ("ERRO", "Erro na importação")], default="RECEBIDA", max_length=12)),
                ("data_importacao", models.DateTimeField(auto_now_add=True)),
                ("observacao_interna", models.TextField(blank=True)),
                ("usuario", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="importacoes_planilhas_gestao", to=settings.AUTH_USER_MODEL)),
            ],
            options={"verbose_name": "Importação de planilha", "verbose_name_plural": "Importações de planilhas", "ordering": ["-data_importacao"]},
        ),
        migrations.CreateModel(
            name="AbaPlanilha",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("nome", models.CharField(max_length=255)),
                ("ordem", models.PositiveIntegerField()),
                ("estado", models.CharField(default="visible", max_length=20)),
                ("total_linhas", models.PositiveIntegerField(default=0)),
                ("total_colunas", models.PositiveIntegerField(default=0)),
                ("estrutura_criptografada", models.BinaryField()),
                ("conteudo_criptografado", models.BinaryField()),
                ("importacao", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="abas", to="gestao.importacaoplanilha")),
            ],
            options={"verbose_name": "Aba da planilha", "verbose_name_plural": "Abas da planilha", "ordering": ["ordem"]},
        ),
        migrations.AddConstraint(
            model_name="abaplanilha",
            constraint=models.UniqueConstraint(fields=("importacao", "nome"), name="gestao_aba_nome_por_importacao_uniq"),
        ),
        migrations.AddConstraint(
            model_name="abaplanilha",
            constraint=models.UniqueConstraint(fields=("importacao", "ordem"), name="gestao_aba_ordem_por_importacao_uniq"),
        ),
    ]
