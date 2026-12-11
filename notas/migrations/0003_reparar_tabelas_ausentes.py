from django.db import migrations


def reparar_tabelas(apps, schema_editor):
    connection = schema_editor.connection

    # Ordem respeita as dependências entre as tabelas.
    modelos = [
        "Cliente",
        "NotaFiscal",
        "CertificadoDigital",
        "Procuracao",
        "ControleNSU",
        "EventoFiscal",
        "Sincronizacao",
    ]

    tabelas_existentes = set(
        connection.introspection.table_names()
    )

    # Cria somente as tabelas que não existem.
    for nome in modelos:
        modelo = apps.get_model("notas", nome)
        tabela = modelo._meta.db_table

        if tabela not in tabelas_existentes:
            schema_editor.create_model(modelo)
            tabelas_existentes.add(tabela)

    # Verifica a restrição de unicidade das notas.
    NotaFiscal = apps.get_model("notas", "NotaFiscal")
    tabela_notas = NotaFiscal._meta.db_table

    with connection.cursor() as cursor:
        restricoes = connection.introspection.get_constraints(
            cursor,
            tabela_notas,
        )

    nome_restricao = "unique_nota_por_cliente"

    if nome_restricao not in restricoes:
        restricao = next(
            item
            for item in NotaFiscal._meta.constraints
            if item.name == nome_restricao
        )

        schema_editor.add_constraint(
            NotaFiscal,
            restricao,
        )


class Migration(migrations.Migration):

    dependencies = [
        ("notas", "0002_reparar_estrutura"),
    ]

    operations = [
        migrations.RunPython(
            reparar_tabelas,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
