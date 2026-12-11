from django.db import migrations


def reparar_estrutura(apps, schema_editor):
    connection = schema_editor.connection

    # Identifica as tabelas existentes.
    tabelas_existentes = set(
        connection.introspection.table_names()
    )

    # Cria somente as tabelas que estiverem ausentes.
    modelos_para_criar = [
        "Cliente",
        "CertificadoDigital",
        "Procuracao",
        "ControleNSU",
        "EventoFiscal",
        "Sincronizacao",
    ]

    for nome_modelo in modelos_para_criar:
        modelo = apps.get_model("notas", nome_modelo)
        nome_tabela = modelo._meta.db_table

        if nome_tabela not in tabelas_existentes:
            schema_editor.create_model(modelo)
            tabelas_existentes.add(nome_tabela)

    # Recupera os campos ausentes da tabela de notas fiscais.
    NotaFiscal = apps.get_model("notas", "NotaFiscal")
    tabela_notas = NotaFiscal._meta.db_table

    with connection.cursor() as cursor:
        colunas_existentes = {
            coluna.name
            for coluna in connection.introspection.get_table_description(
                cursor,
                tabela_notas,
            )
        }

    campos_para_adicionar = [
        "status",
        "origem",
        "tipo_ambiente",
        "nsu",
        "data_atualizacao",
        "cliente",
    ]

    for nome_campo in campos_para_adicionar:
        campo = NotaFiscal._meta.get_field(nome_campo)

        if campo.column not in colunas_existentes:
            schema_editor.add_field(NotaFiscal, campo)
            colunas_existentes.add(campo.column)

    # Garante a restrição de unicidade das notas por cliente.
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
        ("notas", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(
            reparar_estrutura,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
