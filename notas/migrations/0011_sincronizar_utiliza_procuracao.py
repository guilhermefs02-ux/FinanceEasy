from django.db import migrations


def sincronizar_utiliza_procuracao(apps, schema_editor):
    Cliente = apps.get_model("notas", "Cliente")

    # Procurações confirmadas como ativas
    Cliente.objects.filter(
        status_procuracao="ATIVA"
    ).update(
        utiliza_procuracao=True
    )

    # Empresas sem procuração ativa confirmada
    Cliente.objects.filter(
        status_procuracao="SEM_ATIVA"
    ).update(
        utiliza_procuracao=False
    )


class Migration(migrations.Migration):

    dependencies = [
        ("notas", "0010_importar_clientes_escritorio"),
    ]

    operations = [
        migrations.RunPython(
            sincronizar_utiliza_procuracao,
            migrations.RunPython.noop,
        ),
    ]
