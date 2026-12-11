from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("gestao", "0003_alter_perfiltributario_anexo"),
        ("notas", "0011_sincronizar_utiliza_procuracao"),
    ]

    operations = [
        migrations.CreateModel(
            name="ContabilidadeOrdem",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("grupo_planilha", models.CharField(blank=True, max_length=180)),
                ("ordem", models.PositiveIntegerField(db_index=True, default=0)),
                ("atualizado_em", models.DateTimeField(auto_now=True)),
                ("cliente", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="ordem_contabilidade_gestao", to="notas.cliente")),
            ],
            options={"ordering": ["ordem", "cliente__razao_social"], "verbose_name": "Ordem da contabilidade", "verbose_name_plural": "Ordem da contabilidade"},
        ),
    ]
