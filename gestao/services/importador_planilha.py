import base64
import hashlib
import json
import zipfile
from datetime import date, datetime, time
from decimal import Decimal
from io import BytesIO

from django.db import transaction
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from gestao.models import AbaPlanilha, ImportacaoPlanilha
from gestao.services.criptografia import (
    criptografar_planilha,
    ErroCriptografiaPlanilha,
)


class ErroImportacaoPlanilha(Exception):
    """Erro seguro e compreensível durante a leitura da planilha."""


def _valor_json(valor):
    if valor is None or isinstance(valor, (str, int, float, bool)):
        return valor
    if isinstance(valor, (datetime, date, time)):
        return {"tipo": valor.__class__.__name__, "valor": valor.isoformat()}
    if isinstance(valor, Decimal):
        return {"tipo": "Decimal", "valor": str(valor)}
    if isinstance(valor, bytes):
        return {"tipo": "bytes", "valor_base64": base64.b64encode(valor).decode("ascii")}
    return {"tipo": valor.__class__.__name__, "valor": str(valor)}


def _dimensoes_linhas(worksheet):
    resultado = []
    for indice, dimensao in worksheet.row_dimensions.items():
        if (
            dimensao.hidden
            or dimensao.height is not None
            or dimensao.outlineLevel
            or dimensao.collapsed
        ):
            resultado.append({
                "indice": indice,
                "hidden": bool(dimensao.hidden),
                "height": dimensao.height,
                "outline_level": dimensao.outlineLevel,
                "collapsed": bool(dimensao.collapsed),
            })
    return resultado


def _dimensoes_colunas(worksheet):
    resultado = []
    for chave, dimensao in worksheet.column_dimensions.items():
        if (
            dimensao.hidden
            or dimensao.width is not None
            or dimensao.min is not None
            or dimensao.max is not None
            or dimensao.outlineLevel
            or dimensao.collapsed
        ):
            resultado.append({
                "chave": chave,
                "min": dimensao.min,
                "max": dimensao.max,
                "hidden": bool(dimensao.hidden),
                "width": dimensao.width,
                "outline_level": dimensao.outlineLevel,
                "collapsed": bool(dimensao.collapsed),
            })
    return resultado


def _serializar_aba(worksheet):
    celulas = []
    for celula in worksheet._cells.values():
        comentario = None
        if celula.comment:
            comentario = {
                "texto": celula.comment.text,
                "autor": celula.comment.author,
            }

        hiperlink = None
        if celula.hyperlink:
            hiperlink = {
                "target": celula.hyperlink.target,
                "tooltip": celula.hyperlink.tooltip,
                "display": celula.hyperlink.display,
            }

        if (
            celula.value is not None
            or celula.has_style
            or comentario is not None
            or hiperlink is not None
        ):
            celulas.append({
                "coordenada": celula.coordinate,
                "valor": _valor_json(celula.value),
                "tipo": celula.data_type,
                "estilo_id": celula.style_id,
                "formato_numero": celula.number_format,
                "comentario": comentario,
                "hiperlink": hiperlink,
            })

    tabelas = []
    for nome, tabela in worksheet.tables.items():
        tabelas.append({"nome": nome, "referencia": tabela.ref})

    validacoes = []
    for regra in worksheet.data_validations.dataValidation:
        validacoes.append({
            "tipo": regra.type,
            "formula1": regra.formula1,
            "formula2": regra.formula2,
            "intervalo": str(regra.sqref),
            "permitir_vazio": regra.allow_blank,
        })

    estrutura = {
        "nome": worksheet.title,
        "estado": worksheet.sheet_state,
        "max_linhas": worksheet.max_row,
        "max_colunas": worksheet.max_column,
        "congelamento_paineis": (
            str(worksheet.freeze_panes) if worksheet.freeze_panes else None
        ),
        "filtro_automatico": worksheet.auto_filter.ref,
        "celulas_mescladas": [str(item) for item in worksheet.merged_cells.ranges],
        "linhas_especiais": _dimensoes_linhas(worksheet),
        "colunas_especiais": _dimensoes_colunas(worksheet),
        "tabelas": tabelas,
        "validacoes_dados": validacoes,
        "celulas_registradas": len(celulas),
    }

    conteudo = {
        "nome_aba": worksheet.title,
        "celulas": celulas,
    }

    return estrutura, conteudo


@transaction.atomic
def importar_planilha(arquivo, usuario):
    conteudo_original = arquivo.read()
    if not conteudo_original:
        raise ErroImportacaoPlanilha("O arquivo enviado está vazio.")

    assinatura = hashlib.sha256(conteudo_original).hexdigest()

    try:
        with zipfile.ZipFile(BytesIO(conteudo_original)) as pacote:
            tamanho_descompactado = sum(item.file_size for item in pacote.infolist())
            if tamanho_descompactado > 150 * 1024 * 1024:
                raise ErroImportacaoPlanilha(
                    "A planilha contém conteúdo compactado acima do limite de segurança."
                )
            if "[Content_Types].xml" not in pacote.namelist():
                raise ErroImportacaoPlanilha("O arquivo não parece ser uma planilha Excel válida.")
    except zipfile.BadZipFile as erro:
        raise ErroImportacaoPlanilha("Não foi possível abrir o arquivo Excel enviado.") from erro

    try:
        workbook = load_workbook(
            BytesIO(conteudo_original),
            data_only=False,
            read_only=False,
            keep_links=True,
        )
    except (InvalidFileException, ValueError, KeyError, OSError) as erro:
        raise ErroImportacaoPlanilha(
            "O Excel não pôde ser lido. Verifique se o arquivo não está corrompido ou protegido por senha."
        ) from erro

    try:
        arquivo_criptografado = criptografar_planilha(conteudo_original)
        existente = ImportacaoPlanilha.objects.filter(sha256=assinatura).first()
        registro = existente or ImportacaoPlanilha.objects.create(
            nome_arquivo=arquivo.name[:255],
            sha256=assinatura,
            arquivo_original_criptografado=arquivo_criptografado,
            total_abas=len(workbook.worksheets),
            status=ImportacaoPlanilha.Status.PROCESSADA,
            usuario=usuario,
            observacao_interna=(
                "Arquivo original preservado integralmente em formato criptografado. "
                "Dados operacionais importados para os módulos correspondentes."
            ),
        )

        if not existente:
            for ordem, worksheet in enumerate(workbook.worksheets, start=1):
                estrutura, conteudo_aba = _serializar_aba(worksheet)
                estrutura_bytes = json.dumps(
                    estrutura, ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8")
                conteudo_bytes = json.dumps(
                    conteudo_aba, ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8")

                AbaPlanilha.objects.create(
                    importacao=registro,
                    nome=worksheet.title,
                    ordem=ordem,
                    estado=worksheet.sheet_state,
                    total_linhas=worksheet.max_row,
                    total_colunas=worksheet.max_column,
                    estrutura_criptografada=criptografar_planilha(estrutura_bytes),
                    conteudo_criptografado=criptografar_planilha(conteudo_bytes),
                )

        from gestao.services.importador_operacional import importar_dados_operacionais
        resumo = importar_dados_operacionais(workbook, usuario)
        registro.observacao_interna = (
            "Arquivo original preservado integralmente em formato criptografado. "
            f"Importação operacional concluída: {resumo}."
        )
        registro.save(update_fields=["observacao_interna"])
        return registro, not bool(existente)
    except ErroCriptografiaPlanilha:
        raise
    finally:
        workbook.close()
