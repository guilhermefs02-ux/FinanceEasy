import base64
import gzip
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from datetime import datetime

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from ..models import (
    ControleNSU,
    ControleNSUHistorico,
    ControleNSUReconciliacao,
    CertificadoDigital,
    DocumentoADN,
    EventoFiscal,
    NotaFiscal,
    Sincronizacao,
)
from ..xml_parser import extrair_dados_xml

from .adn_client import (
    criar_sessao_certificado,
    consultar_dfe,
    consultar_eventos,
    CertificadoA1Error,
    ADNAPIError,
)
from .certificado_crypto import (
    descriptografar_certificado,
    ErroCriptografiaCertificado,
)
from .validacao_nfse import validar_nfse_emitida


logger = logging.getLogger(__name__)


class ADNServiceError(Exception):
    """Erro na integração entre o sistema e o ADN."""


def _somente_digitos(valor):
    return "".join(
        caractere for caractere in str(valor or "")
        if caractere.isdigit()
    )


def validar_cliente_adn(cliente):
    """Valida o certificado e a representação do CNPJ consultado."""
    if not cliente:
        raise ADNServiceError("Nenhum cliente foi informado.")

    if not cliente.ativo:
        raise ADNServiceError("O cliente está inativo.")

    cnpj = _somente_digitos(cliente.cnpj)

    if len(cnpj) != 14:
        raise ADNServiceError(
            "O CNPJ do cliente precisa conter 14 dígitos."
        )

    try:
        certificado = cliente.obter_certificado_adn()
    except ValueError as erro:
        raise ADNServiceError(str(erro)) from erro

    documento_titular = _somente_digitos(
        certificado.cnpj_titular
    )

    procuracao = None

    if certificado.tipo_titular == CertificadoDigital.TipoTitular.CONTADOR:
        if len(documento_titular) != 11:
            raise ADNServiceError(
                "O certificado do contador/procurador deve estar identificado "
                "com o CPF de 11 dígitos do titular."
            )

        try:
            procuracao = cliente.obter_procuracao_adn()
        except ValueError as erro:
            raise ADNServiceError(str(erro)) from erro

    elif certificado.tipo_titular == CertificadoDigital.TipoTitular.CLIENTE:
        if len(documento_titular) != 14 or documento_titular != cnpj:
            raise ADNServiceError(
                "O CNPJ informado no certificado do cliente não corresponde "
                "ao CNPJ cadastrado para a empresa selecionada."
            )

    else:
        if len(documento_titular) != 14:
            raise ADNServiceError(
                "O certificado institucional da Rennove precisa conter "
                "um CNPJ de 14 dígitos."
            )

        mesma_raiz = cnpj[:8] == documento_titular[:8]

        if not mesma_raiz:
            try:
                procuracao = cliente.obter_procuracao_adn()
            except ValueError as erro:
                raise ADNServiceError(str(erro)) from erro

    if procuracao and procuracao.certificado_id != certificado.pk:
        raise ADNServiceError(
            "A procuração não está vinculada ao certificado A1 selecionado."
        )

    # O cadastro deste sistema representa empresas (CNPJ). Quando o
    # certificado pertence ao contador/procurador (CPF), a consulta deve
    # continuar identificando a empresa outorgante pelo cnpjConsulta.
    # Enviar o CPF do titular em cpfConsulta consultaria o próprio contador,
    # e não a empresa cliente autorizada.
    cnpj_consulta = cnpj
    cpf_consulta = None

    return certificado, procuracao, cnpj_consulta, cpf_consulta


@contextmanager
def abrir_sessao_adn(cliente):
    """Abre uma sessão mTLS usando o certificado A1 autorizado para o cliente."""
    certificado, procuracao, cnpj_consulta, cpf_consulta = validar_cliente_adn(cliente)

    try:
        pfx_bytes, senha = descriptografar_certificado(certificado)

        with criar_sessao_certificado(
            pfx_bytes=pfx_bytes,
            senha=senha,
        ) as sessao:
            yield {
                "sessao": sessao,
                "cliente": cliente,
                "certificado": certificado,
                "procuracao": procuracao,
                "cnpj_consulta": cnpj_consulta,
                "cpf_consulta": cpf_consulta,
            }

    except ErroCriptografiaCertificado as erro:
        raise ADNServiceError(
            "Não foi possível recuperar o certificado digital armazenado. "
            "Verifique a variável CERTIFICADO_ENCRYPTION_KEY."
        ) from erro

    except CertificadoA1Error as erro:
        raise ADNServiceError(str(erro)) from erro


def consultar_documento_cliente(cliente, nsu):
    try:
        with abrir_sessao_adn(cliente) as conexao:
            return consultar_dfe(
                sessao=conexao["sessao"],
                nsu=nsu,
                cnpj_consulta=conexao["cnpj_consulta"],
                cpf_consulta=conexao["cpf_consulta"],
                lote=False,
            )

    except ADNAPIError as erro:
        raise ADNServiceError(
            f"Falha ao consultar documento no ADN: {erro}"
        ) from erro


def consultar_eventos_cliente(cliente, chave_acesso):
    try:
        with abrir_sessao_adn(cliente) as conexao:
            return consultar_eventos(
                sessao=conexao["sessao"],
                chave_acesso=chave_acesso,
                cnpj_consulta=conexao["cnpj_consulta"],
                cpf_consulta=conexao["cpf_consulta"],
            )

    except ADNAPIError as erro:
        raise ADNServiceError(
            f"Falha ao consultar eventos no ADN: {erro}"
        ) from erro


def _decodificar_arquivo_xml(valor):
    """Converte ArquivoXml do ADN (GZIP + Base64) para bytes XML."""
    if not valor:
        raise ADNServiceError(
            "O documento retornado pelo ADN não contém ArquivoXml."
        )

    if isinstance(valor, bytes):
        bruto = valor
    else:
        texto = str(valor).strip()

        if texto.startswith("<") or texto.startswith("<?xml"):
            return texto.encode("utf-8")

        try:
            bruto = base64.b64decode(texto, validate=False)
        except Exception as erro:
            raise ADNServiceError(
                "Não foi possível decodificar o XML recebido do ADN."
            ) from erro

    if bruto.startswith(b"\x1f\x8b"):
        try:
            bruto = gzip.decompress(bruto)
        except OSError as erro:
            raise ADNServiceError(
                "O XML compactado recebido do ADN está inválido."
            ) from erro

    if not bruto.lstrip().startswith(b"<"):
        try:
            segundo_nivel = base64.b64decode(
                bruto,
                validate=False,
            )

            if segundo_nivel.startswith(b"\x1f\x8b"):
                segundo_nivel = gzip.decompress(segundo_nivel)

            if segundo_nivel.lstrip().startswith(b"<"):
                bruto = segundo_nivel

        except Exception:
            pass

    if not bruto.lstrip().startswith(b"<"):
        raise ADNServiceError(
            "O conteúdo recebido do ADN não resultou em um XML válido."
        )

    return bruto


def _data_hora(valor):
    if not valor:
        return None

    try:
        data = datetime.fromisoformat(
            str(valor).replace("Z", "+00:00")
        )

        if timezone.is_naive(data):
            data = timezone.make_aware(
                data,
                timezone.get_current_timezone(),
            )

        return data

    except (TypeError, ValueError):
        return None


def _nome_xml(chave, nsu):
    identificador = _somente_digitos(chave) or str(nsu)
    return f"NFSE_{identificador}.xml"


def _nome_xml_evento(chave, nsu):
    identificador = _somente_digitos(chave) or str(nsu)
    return f"EVENTO_{identificador}_{nsu}.xml"


def _localizar_texto_xml(elemento, nome):
    """Localiza uma tag XML pelo nome, independentemente do namespace."""
    if elemento is None:
        return ""

    for filho in elemento.iter():
        nome_local = filho.tag.rsplit("}", 1)[-1]

        if nome_local == nome and filho.text:
            return filho.text.strip()

    return ""


def _status_resposta(resposta):
    if not isinstance(resposta, dict):
        raise ADNServiceError(
            "O ADN retornou uma resposta em formato inesperado."
        )

    return re.sub(
        r"[^A-Z]",
        "",
        str(resposta.get("StatusProcessamento", "")).upper(),
    )


def _obter_lote(resposta):
    status = _status_resposta(resposta)

    if status == "REJEICAO":
        erros = resposta.get("Erros") or []

        descricoes = [
            str(item.get("Descricao") or item.get("Codigo") or "")
            for item in erros
            if isinstance(item, dict)
        ]

        detalhe = "; ".join(
            item for item in descricoes if item
        )

        raise ADNServiceError(
            "O ADN rejeitou a consulta."
            + (
                f" Detalhes: {detalhe}"
                if detalhe
                else " O serviço não informou detalhes da rejeição."
            )
        )

    if "NENHUMDOCUMENTOLOCALIZADO" in status:
        return []

    lote = resposta.get("LoteDFe") or []

    if isinstance(lote, dict):
        lote = [lote]

    if not isinstance(lote, list):
        raise ADNServiceError(
            "O ADN retornou uma lista de documentos inválida."
        )

    if not status and not lote:
        raise ADNServiceError(
            "O ADN retornou uma resposta sem StatusProcessamento "
            "e sem documentos."
        )

    if status and status not in (
        "DOCUMENTOSLOCALIZADOS",
        "NENHUMDOCUMENTOLOCALIZADO",
    ) and not lote:
        raise ADNServiceError(
            f"Status de processamento inesperado retornado pelo ADN: {status}."
        )

    return lote


def _processar_evento(cliente, item):
    """Armazena o evento recebido do ADN e aplica cancelamentos à NFS-e."""
    nsu_texto = str(item.get("NSU") or "").strip()

    if not nsu_texto.isdigit():
        raise ADNServiceError(
            "O ADN retornou um evento sem NSU válido."
        )

    nsu = int(nsu_texto)

    xml_bytes = _decodificar_arquivo_xml(
        item.get("ArquivoXml")
    )

    try:
        raiz = ET.fromstring(xml_bytes)
    except ET.ParseError as erro:
        raise ADNServiceError(
            f"O ADN retornou um XML de evento inválido no NSU {nsu}."
        ) from erro

    chave = str(
        item.get("ChaveAcesso")
        or _localizar_texto_xml(raiz, "chNFSe")
        or ""
    ).strip()

    if not chave:
        raise ADNServiceError(
            f"O evento do NSU {nsu} não contém chave de acesso."
        )

    tipo_evento_informado = str(
        item.get("TipoEvento") or ""
    ).strip().upper()
    codigo_evento = re.sub(r"[^A-Z0-9]", "", tipo_evento_informado)

    # Eventos que efetivamente cancelam a NFS-e no padrão nacional:
    # 101101 = cancelamento; 105102 = cancelamento por substituição;
    # 105104 = cancelamento deferido por análise fiscal;
    # 305101 = cancelamento por ofício.
    codigos_cancelamento = {
        "101101", "E101101",
        "105102", "E105102",
        "105104", "E105104",
        "305101", "E305101",
    }
    tags_cancelamento = {
        "e101101",
        "e105102",
        "e105104",
        "e305101",
    }

    possui_cancelamento = (
        codigo_evento in codigos_cancelamento
        or any(
            elemento.tag.rsplit("}", 1)[-1].lower() in tags_cancelamento
            for elemento in raiz.iter()
        )
    )

    tipo_evento = (
        "CANCELAMENTO"
        if possui_cancelamento
        else tipo_evento_informado
    )

    if not tipo_evento:
        tipo_evento = "EVENTO"

    data_evento = (
        _data_hora(_localizar_texto_xml(raiz, "dhEvento"))
        or _data_hora(_localizar_texto_xml(raiz, "dhProc"))
        or _data_hora(item.get("DataHoraGeracao"))
    )

    nota = NotaFiscal.objects.filter(
        cliente=cliente,
        chave_acesso=chave,
    ).first()

    evento, criado = EventoFiscal.objects.get_or_create(
        cliente=cliente,
        nsu=nsu,
        defaults={
            "nota_fiscal": nota,
            "chave_acesso": chave,
            "tipo_evento": tipo_evento,
            "data_evento": data_evento,
        },
    )

    campos_atualizados = []

    if evento.chave_acesso != chave:
        evento.chave_acesso = chave
        campos_atualizados.append("chave_acesso")

    if evento.tipo_evento != tipo_evento:
        evento.tipo_evento = tipo_evento
        campos_atualizados.append("tipo_evento")

    if data_evento and evento.data_evento != data_evento:
        evento.data_evento = data_evento
        campos_atualizados.append("data_evento")

    if nota and evento.nota_fiscal_id != nota.pk:
        evento.nota_fiscal = nota
        campos_atualizados.append("nota_fiscal")

    arquivo_ausente = (
        not evento.arquivo_xml
        or not evento.arquivo_xml.name
        or not evento.arquivo_xml.storage.exists(
            evento.arquivo_xml.name
        )
    )

    if arquivo_ausente:
        evento.arquivo_xml.save(
            _nome_xml_evento(chave, nsu),
            ContentFile(xml_bytes),
            save=False,
        )
        campos_atualizados.append("arquivo_xml")

    if criado or campos_atualizados:
        evento.save()

    if tipo_evento == "CANCELAMENTO" or possui_cancelamento:
        if nota and nota.status != NotaFiscal.Status.CANCELADA:
            nota.status = NotaFiscal.Status.CANCELADA
            nota.save(
                update_fields=[
                    "status",
                    "data_atualizacao",
                ]
            )

    return "CANCELAMENTO" if possui_cancelamento else "EVENTO"


def _normalizar_resposta_eventos_por_chave(resposta, chave_acesso):
    """Normaliza os formatos possíveis do endpoint de eventos do ADN."""
    if isinstance(resposta, list):
        lote = resposta
    elif isinstance(resposta, dict):
        lote = None
        for nome in (
            "LoteDFe", "loteDFe", "Eventos", "eventos",
            "LoteEventos", "loteEventos", "Documentos", "documentos",
        ):
            valor = resposta.get(nome)
            if valor is not None:
                lote = valor
                break

        if lote is None:
            # Algumas versões retornam um único documento diretamente.
            chaves = {str(k).lower() for k in resposta}
            if chaves.intersection({"arquivoxml", "arquivo_xml", "xml"}):
                lote = [resposta]
            else:
                status = _status_resposta(resposta)
                if "NENHUMDOCUMENTOLOCALIZADO" in status:
                    return []
                erros = resposta.get("Erros") or resposta.get("erros") or []
                detalhe = "; ".join(
                    str(item.get("Descricao") or item.get("Codigo") or "")
                    for item in erros if isinstance(item, dict)
                )
                raise ADNServiceError(
                    "A consulta de eventos por chave não retornou uma lista "
                    "de eventos. " + detalhe
                )
    else:
        raise ADNServiceError(
            "O ADN retornou os eventos por chave em formato inválido."
        )

    if isinstance(lote, dict):
        lote = [lote]
    if not isinstance(lote, list):
        raise ADNServiceError(
            "O ADN retornou uma lista de eventos por chave inválida."
        )

    normalizados = []
    for item in lote:
        if not isinstance(item, dict):
            continue
        campos = {str(k).lower(): v for k, v in item.items()}
        documento = {
            "NSU": campos.get("nsu"),
            "TipoDocumento": campos.get("tipodocumento") or "EVENTO",
            "TipoEvento": campos.get("tipoevento") or campos.get("codigotipoevento"),
            "ChaveAcesso": campos.get("chaveacesso") or chave_acesso,
            "ArquivoXml": (
                campos.get("arquivoxml")
                or campos.get("arquivo_xml")
                or campos.get("xml")
            ),
            "DataHoraGeracao": (
                campos.get("datahorageracao")
                or campos.get("datahoraevento")
                or campos.get("datahoraprocessamento")
            ),
        }
        if documento["ArquivoXml"]:
            normalizados.append(documento)

    return normalizados


def _recuperar_eventos_por_chave(
    sessao, cnpj_consulta, cpf_consulta, cliente, nota
):
    """Consulta e grava os XMLs de eventos vinculados a uma NFS-e."""
    resposta = consultar_eventos(
        sessao=sessao,
        chave_acesso=nota.chave_acesso,
        cnpj_consulta=cnpj_consulta,
        cpf_consulta=cpf_consulta,
    )

    documentos = _normalizar_resposta_eventos_por_chave(
        resposta,
        nota.chave_acesso,
    )
    quantidade = 0

    for documento in documentos:
        tipo_documento = str(
            documento.get("TipoDocumento") or "EVENTO"
        ).strip().upper()
        if tipo_documento != "EVENTO":
            continue

        chave_evento = str(
            documento.get("ChaveAcesso") or nota.chave_acesso
        ).strip()
        if chave_evento != nota.chave_acesso:
            continue

        if not str(documento.get("NSU") or "").strip().isdigit():
            raise ADNServiceError(
                "O ADN retornou um XML de evento sem NSU. "
                "O arquivo não foi gravado para evitar associá-lo a um NSU falso."
            )

        _processar_evento(cliente, documento)
        quantidade += 1

    return quantidade


def _aplicar_eventos_ja_salvos(nota):
    """
    Aplica à nota os eventos de cancelamento que já foram armazenados,
    inclusive quando o XML da NFS-e foi processado depois do evento.
    """
    cancelamento = EventoFiscal.objects.filter(
        cliente=nota.cliente,
        chave_acesso=nota.chave_acesso,
        tipo_evento="CANCELAMENTO",
    ).first()

    if cancelamento:
        if cancelamento.nota_fiscal_id != nota.pk:
            cancelamento.nota_fiscal = nota
            cancelamento.save(update_fields=["nota_fiscal"])

        if nota.status != NotaFiscal.Status.CANCELADA:
            nota.status = NotaFiscal.Status.CANCELADA
            nota.save(
                update_fields=[
                    "status",
                    "data_atualizacao",
                ]
            )


def _processar_dfe(cliente, item):
    nsu_texto = str(item.get("NSU") or "").strip()

    if not nsu_texto.isdigit():
        raise ADNServiceError(
            "O ADN retornou um documento sem NSU válido."
        )

    tipo = str(
        item.get("TipoDocumento") or ""
    ).strip().upper()

    if tipo == "EVENTO":
        return "EVENTO" if _processar_evento(cliente, item) else None

    if tipo != "NFSE":
        return None

    nsu = int(nsu_texto)

    xml_bytes = _decodificar_arquivo_xml(
        item.get("ArquivoXml")
    )

    chave = str(
        item.get("ChaveAcesso") or ""
    ).strip()

    nome = _nome_xml(chave, nsu)

    DocumentoADN.objects.update_or_create(
        cliente=cliente,
        nsu=nsu,
        defaults={
            "chave_acesso": chave,
            "tipo_documento": "NFSE",
            "nome_arquivo": nome,
            "conteudo_xml": xml_bytes,
            "data_geracao": _data_hora(
                item.get("DataHoraGeracao")
            ),
        },
    )

    try:
        dados = extrair_dados_xml(xml_bytes)

    except (ValueError, ET.ParseError):
        return "NFSE"

    chave_nota = dados.get("chave_acesso") or chave

    if not chave_nota:
        return "NFSE"

    nota_validada = validar_nfse_emitida(
        xml_bytes=xml_bytes,
        dados=dados,
        chave_adn=chave,
    )

    status_nota = (
        NotaFiscal.Status.ATIVA
        if nota_validada
        else NotaFiscal.Status.PENDENTE
    )

    nota, _ = NotaFiscal.objects.update_or_create(
        cliente=cliente,
        chave_acesso=chave_nota,
        defaults={
            "numero": dados["numero"],
            "prestador": dados.get("prestador", ""),
            "tomador": dados.get("tomador", ""),
            "cnpj_prestador": dados.get("cnpj_prestador", ""),
            "cnpj_tomador": dados.get("cnpj_tomador", ""),
            "data_emissao": dados.get("data_emissao"),
            "competencia": dados.get("competencia"),
            "valor_servicos": dados["valor_servicos"],
            "status": status_nota,
            "origem": NotaFiscal.Origem.ADN,
            "nsu": nsu,
        },
    )

    _aplicar_eventos_ja_salvos(nota)

    return "NFSE"


def reprocessar_eventos_cliente_adn(
    cliente,
    nsu_inicial,
    chave_acesso=None,
):
    """
    Recupera eventos de uma consulta pontual do ADN.

    Esta função não altera ControleNSU nem ControleNSUHistorico.
    """
    if not isinstance(nsu_inicial, int) or nsu_inicial < 0:
        raise ADNServiceError("O NSU inicial informado é inválido.")

    chave_filtro = str(chave_acesso or "").strip()

    total_documentos = 0
    total_eventos = 0
    total_notas_canceladas = 0

    try:
        with abrir_sessao_adn(cliente) as conexao:
            resposta = consultar_dfe(
                sessao=conexao["sessao"],
                nsu=nsu_inicial,
                cnpj_consulta=conexao["cnpj_consulta"],
                cpf_consulta=conexao["cpf_consulta"],
                lote=True,
            )

            documentos = _obter_lote(resposta)

            documentos = sorted(
                documentos,
                key=lambda item: int(
                    str(item.get("NSU") or 0)
                ),
            )

            for item in documentos:
                tipo = str(
                    item.get("TipoDocumento") or ""
                ).strip().upper()

                if tipo != "EVENTO":
                    continue

                chave_item = str(
                    item.get("ChaveAcesso") or ""
                ).strip()

                if chave_filtro and chave_item != chave_filtro:
                    continue

                total_documentos += 1

                resultado = _processar_evento(cliente, item)

                if resultado:
                    total_eventos += 1

                    if resultado == "CANCELAMENTO":
                        total_notas_canceladas += 1

        return {
            "nsu_consultado": nsu_inicial,
            "quantidade_documentos": total_documentos,
            "quantidade_eventos": total_eventos,
            "quantidade_cancelamentos": total_notas_canceladas,
        }

    except ADNServiceError:
        raise

    except ADNAPIError as erro:
        raise ADNServiceError(
            f"Falha ao recuperar eventos do ADN: {erro}"
        ) from erro

    except Exception as erro:
        raise ADNServiceError(
            f"Não foi possível recuperar os eventos do ADN: {erro}"
        ) from erro


def sincronizar_cliente_adn(cliente, usuario=None, max_lotes=None):
    """
    Consulta a distribuição do ADN a partir do último NSU salvo.

    Permite limitar a quantidade de lotes por chamada. A consulta normal
    poderá chamar esta função com max_lotes=1 para processar em etapas.
    O cursor só avança depois que todos os documentos do lote forem
    processados e gravados com sucesso.
    """
    if max_lotes is None:
        max_lotes = int(
            os.environ.get(
                "ADN_MAX_LOTES_POR_EXECUCAO",
                "20",
            )
        )

    max_lotes = max(1, min(max_lotes, 100))

    controle, _ = ControleNSU.objects.get_or_create(
        cliente=cliente
    )

    nsu_inicial = controle.ultimo_nsu_processado

    sincronizacao = Sincronizacao.objects.create(
        cliente=cliente,
        usuario=(
            usuario
            if getattr(usuario, "is_authenticated", False)
            else None
        ),
        status=Sincronizacao.Status.PROCESSANDO,
        nsu_inicial=nsu_inicial,
        nsu_final=nsu_inicial,
    )

    total_documentos = 0
    total_notas = 0
    total_eventos = 0
    lotes_processados = 0
    chegou_ao_fim = False

    try:
        with abrir_sessao_adn(cliente) as conexao:
            sessao = conexao["sessao"]
            cnpj = conexao["cnpj_consulta"]
            cpf = conexao["cpf_consulta"]
            cursor_nsu = nsu_inicial

            while lotes_processados < max_lotes:
                resposta = consultar_dfe(
                    sessao=sessao,
                    nsu=cursor_nsu,
                    cnpj_consulta=cnpj,
                    cpf_consulta=cpf,
                    lote=True,
                )

                documentos = _obter_lote(resposta)

                if not documentos:
                    with transaction.atomic():
                        controle_atual = (
                            ControleNSU.objects
                            .select_for_update()
                            .get(pk=controle.pk)
                        )

                        if controle_atual.ultimo_nsu_processado != cursor_nsu:
                            raise ADNServiceError(
                                "O cursor da sincronização foi alterado "
                                "por outra execução. A operação foi "
                                "interrompida para evitar inconsistências."
                            )

                        controle_atual.ultima_consulta = timezone.now()
                        controle_atual.save(
                            update_fields=[
                                "ultima_consulta",
                                "data_atualizacao",
                            ]
                        )

                        controle = controle_atual

                    chegou_ao_fim = True
                    break

                documentos_ordenados = sorted(
                    documentos,
                    key=lambda item: int(
                        str(item.get("NSU") or 0)
                    ),
                )

                maior_nsu_lote = cursor_nsu

                documentos_lote = 0
                notas_lote = 0
                eventos_lote = 0

                with transaction.atomic():
                    controle_atual = (
                        ControleNSU.objects
                        .select_for_update()
                        .get(pk=controle.pk)
                    )

                    if controle_atual.ultimo_nsu_processado != cursor_nsu:
                        raise ADNServiceError(
                            "O cursor da sincronização foi alterado "
                            "por outra execução. A operação foi "
                            "interrompida para evitar inconsistências."
                        )

                    for item in documentos_ordenados:
                        nsu_texto = str(
                            item.get("NSU") or ""
                        ).strip()

                        if not nsu_texto.isdigit():
                            raise ADNServiceError(
                                "O ADN retornou um documento sem NSU válido."
                            )

                        nsu_item = int(nsu_texto)
                        documentos_lote += 1

                        resultado = _processar_dfe(cliente, item)

                        if resultado == "NFSE":
                            notas_lote += 1
                        elif resultado == "EVENTO":
                            eventos_lote += 1

                        maior_nsu_lote = max(
                            maior_nsu_lote,
                            nsu_item,
                        )

                    if maior_nsu_lote <= cursor_nsu:
                        raise ADNServiceError(
                            "O ADN retornou documentos sem avanço do NSU. "
                            "A sincronização foi interrompida para evitar repetição."
                        )

                    controle_atual.ultimo_nsu_processado = maior_nsu_lote
                    controle_atual.ultima_consulta = timezone.now()

                    controle_atual.save(
                        update_fields=[
                            "ultimo_nsu_processado",
                            "ultima_consulta",
                            "data_atualizacao",
                        ]
                    )

                    controle = controle_atual

                total_documentos += documentos_lote
                total_notas += notas_lote
                total_eventos += eventos_lote

                cursor_nsu = maior_nsu_lote
                lotes_processados += 1

                if lotes_processados < max_lotes:
                    time.sleep(0.2)

            # A distribuição por NSU pode não entregar todos os eventos.
            # Para notas já identificadas como canceladas, consultamos também
            # o endpoint específico por chave de acesso e gravamos o XML do evento.
            notas_canceladas = NotaFiscal.objects.filter(
                cliente=cliente,
                status=NotaFiscal.Status.CANCELADA,
            ).exclude(chave_acesso="").only("pk", "chave_acesso")

            for nota_cancelada in notas_canceladas.iterator():
                try:
                    eventos_recuperados = _recuperar_eventos_por_chave(
                        sessao=sessao,
                        cnpj_consulta=cnpj,
                        cpf_consulta=cpf,
                        cliente=cliente,
                        nota=nota_cancelada,
                    )
                    total_eventos += eventos_recuperados
                except Exception as erro_evento:
                    # A falha pontual da consulta por chave não deve desfazer
                    # a distribuição nem alterar o cursor NSU já confirmado.
                    logger.exception(
                        "Não foi possível consultar/gravar eventos da NFS-e %s "
                        "do cliente %s: %s",
                        nota_cancelada.chave_acesso,
                        cliente.pk,
                        erro_evento,
                    )

        limite_lotes_atingido = (
            not chegou_ao_fim
            and lotes_processados >= max_lotes
        )

        sincronizacao.nsu_final = controle.ultimo_nsu_processado
        sincronizacao.quantidade_documentos = total_documentos
        sincronizacao.quantidade_notas = total_notas
        sincronizacao.quantidade_eventos = total_eventos
        sincronizacao.status = Sincronizacao.Status.CONCLUIDA

        sincronizacao.mensagem_erro = (
            "Consulta concluída; ainda podem existir documentos posteriores."
            if limite_lotes_atingido
            else ""
        )

        sincronizacao.data_conclusao = timezone.now()
        sincronizacao.save()

        return {
            "sincronizacao": sincronizacao,
            "quantidade_documentos": total_documentos,
            "quantidade_notas": total_notas,
            "quantidade_eventos": total_eventos,
            "lotes_processados": lotes_processados,
            "nsu_inicial": nsu_inicial,
            "nsu_final": controle.ultimo_nsu_processado,
            "chegou_ao_fim": chegou_ao_fim,
            "limite_lotes_atingido": limite_lotes_atingido,
        }

    except Exception as erro:
        sincronizacao.status = Sincronizacao.Status.FALHOU
        sincronizacao.mensagem_erro = str(erro)[:5000]
        sincronizacao.nsu_final = controle.ultimo_nsu_processado
        sincronizacao.quantidade_documentos = total_documentos
        sincronizacao.quantidade_notas = total_notas
        sincronizacao.quantidade_eventos = total_eventos
        sincronizacao.data_conclusao = timezone.now()
        sincronizacao.save()

        if isinstance(erro, ADNServiceError):
            raise

        if isinstance(erro, ADNAPIError):
            raise ADNServiceError(str(erro)) from erro

        raise ADNServiceError(
            f"Não foi possível concluir a sincronização: {erro}"
        ) from erro


def sincronizar_historico_cliente_adn(cliente, max_lotes=None):
    """
    Recupera documentos históricos usando um controle de NSU separado.
    """
    if max_lotes is None:
        max_lotes = int(
            os.environ.get(
                "ADN_MAX_LOTES_HISTORICO_POR_EXECUCAO",
                "10",
            )
        )

    max_lotes = max(1, min(max_lotes, 50))

    controle, _ = ControleNSUHistorico.objects.get_or_create(
        cliente=cliente
    )

    if controle.concluido:
        return {
            "ja_concluido": True,
            "quantidade_documentos": 0,
            "quantidade_notas": 0,
            "quantidade_eventos": 0,
            "nsu_inicial": controle.ultimo_nsu_processado,
            "nsu_final": controle.ultimo_nsu_processado,
            "chegou_ao_fim": True,
            "limite_lotes_atingido": False,
        }

    nsu_inicial = controle.ultimo_nsu_processado
    cursor_nsu = nsu_inicial

    total_documentos = 0
    total_notas = 0
    total_eventos = 0
    lotes_processados = 0
    chegou_ao_fim = False

    try:
        with abrir_sessao_adn(cliente) as conexao:
            sessao = conexao["sessao"]
            cnpj = conexao["cnpj_consulta"]
            cpf = conexao["cpf_consulta"]

            while lotes_processados < max_lotes:
                resposta = consultar_dfe(
                    sessao=sessao,
                    nsu=cursor_nsu,
                    cnpj_consulta=cnpj,
                    cpf_consulta=cpf,
                    lote=True,
                )

                documentos = _obter_lote(resposta)

                if not documentos:
                    with transaction.atomic():
                        controle_atual = (
                            ControleNSUHistorico.objects
                            .select_for_update()
                            .get(pk=controle.pk)
                        )

                        controle_atual.concluido = True
                        controle_atual.ultima_consulta = timezone.now()
                        controle_atual.save(
                            update_fields=[
                                "concluido",
                                "ultima_consulta",
                                "data_atualizacao",
                            ]
                        )

                    controle = controle_atual
                    chegou_ao_fim = True
                    break

                maior_nsu_lote = cursor_nsu
                documentos_ordenados = sorted(
                    documentos,
                    key=lambda item: int(
                        str(item.get("NSU") or 0)
                    ),
                )

                with transaction.atomic():
                    controle_atual = (
                        ControleNSUHistorico.objects
                        .select_for_update()
                        .get(pk=controle.pk)
                    )

                    if controle_atual.ultimo_nsu_processado != cursor_nsu:
                        raise ADNServiceError(
                            "O cursor histórico foi alterado por outra execução. "
                            "A operação foi interrompida para evitar inconsistências."
                        )

                    for item in documentos_ordenados:
                        nsu_texto = str(
                            item.get("NSU") or ""
                        ).strip()

                        if not nsu_texto.isdigit():
                            raise ADNServiceError(
                                "O ADN retornou um documento sem NSU válido."
                            )

                        nsu_item = int(nsu_texto)

                        if nsu_item <= cursor_nsu:
                            continue

                        total_documentos += 1

                        resultado = _processar_dfe(cliente, item)

                        if resultado == "NFSE":
                            total_notas += 1
                        elif resultado == "EVENTO":
                            total_eventos += 1

                        maior_nsu_lote = max(
                            maior_nsu_lote,
                            nsu_item,
                        )

                    if maior_nsu_lote <= cursor_nsu:
                        raise ADNServiceError(
                            "O ADN retornou documentos sem avanço do NSU histórico. "
                            "A recuperação foi interrompida para evitar repetição."
                        )

                    controle_atual.ultimo_nsu_processado = maior_nsu_lote
                    controle_atual.ultima_consulta = timezone.now()
                    controle_atual.save(
                        update_fields=[
                            "ultimo_nsu_processado",
                            "ultima_consulta",
                            "data_atualizacao",
                        ]
                    )

                    cursor_nsu = maior_nsu_lote
                    controle = controle_atual

                lotes_processados += 1
                time.sleep(0.2)

        limite_atingido = (
            not chegou_ao_fim
            and lotes_processados >= max_lotes
        )

        return {
            "ja_concluido": False,
            "quantidade_documentos": total_documentos,
            "quantidade_notas": total_notas,
            "quantidade_eventos": total_eventos,
            "nsu_inicial": nsu_inicial,
            "nsu_final": cursor_nsu,
            "chegou_ao_fim": chegou_ao_fim,
            "limite_lotes_atingido": limite_atingido,
        }

    except ADNServiceError:
        raise

    except ADNAPIError as erro:
        raise ADNServiceError(
            f"Falha na recuperação histórica do ADN: {erro}"
        ) from erro

    except Exception as erro:
        raise ADNServiceError(
            f"Não foi possível concluir a recuperação histórica: {erro}"
        ) from erro


def reconciliar_cliente_adn(
    cliente,
    max_lotes=None,
    max_documentos=None,
):
    """
    Processa a reconciliação em etapas curtas.

    Cada chamada consulta o ADN uma vez e processa no máximo
    max_documentos. O cursor independente é salvo junto com cada
    documento processado, em uma transação curta.

    A próxima chamada continua a partir do último NSU confirmado.
    Os controles da sincronização normal e da recuperação histórica
    não são modificados.
    """
    if max_documentos is None:
        max_documentos = int(
            os.environ.get(
                "ADN_MAX_DOCUMENTOS_RECONCILIACAO_POR_ETAPA",
                "5",
            )
        )

    max_documentos = max(1, min(max_documentos, 20))

    controle, _ = ControleNSUReconciliacao.objects.get_or_create(
        cliente=cliente
    )

    nsu_inicial = controle.ultimo_nsu_processado
    cursor_nsu = nsu_inicial

    total_documentos = 0
    total_notas = 0
    total_eventos = 0
    chegou_ao_fim = False
    documentos_pendentes = 0

    try:
        with abrir_sessao_adn(cliente) as conexao:
            resposta = consultar_dfe(
                sessao=conexao["sessao"],
                nsu=cursor_nsu,
                cnpj_consulta=conexao["cnpj_consulta"],
                cpf_consulta=conexao["cpf_consulta"],
                lote=True,
            )

            documentos = _obter_lote(resposta)

            if not documentos:
                with transaction.atomic():
                    controle_atual = (
                        ControleNSUReconciliacao.objects
                        .select_for_update()
                        .get(pk=controle.pk)
                    )

                    if controle_atual.ultimo_nsu_processado != cursor_nsu:
                        raise ADNServiceError(
                            "O cursor de reconciliação foi alterado "
                            "por outra execução."
                        )

                    controle_atual.ultima_consulta = timezone.now()
                    controle_atual.save(
                        update_fields=[
                            "ultima_consulta",
                            "data_atualizacao",
                        ]
                    )

                controle = controle_atual
                chegou_ao_fim = True

            else:
                documentos_ordenados = sorted(
                    documentos,
                    key=lambda item: int(
                        str(item.get("NSU") or 0)
                    ),
                )

                documentos_validos = []

                for item in documentos_ordenados:
                    nsu_texto = str(
                        item.get("NSU") or ""
                    ).strip()

                    if not nsu_texto.isdigit():
                        raise ADNServiceError(
                            "O ADN retornou um documento sem NSU válido "
                            "durante a reconciliação."
                        )

                    nsu_item = int(nsu_texto)

                    if nsu_item > cursor_nsu:
                        documentos_validos.append(
                            (nsu_item, item)
                        )

                if not documentos_validos:
                    raise ADNServiceError(
                        "O ADN retornou documentos sem avanço do NSU "
                        "durante a reconciliação. A operação foi interrompida."
                    )

                documentos_da_etapa = documentos_validos[
                    :max_documentos
                ]

                documentos_pendentes = max(
                    0,
                    len(documentos_validos) - len(documentos_da_etapa),
                )

                for nsu_item, item in documentos_da_etapa:
                    with transaction.atomic():
                        controle_atual = (
                            ControleNSUReconciliacao.objects
                            .select_for_update()
                            .get(pk=controle.pk)
                        )

                        if (
                            controle_atual.ultimo_nsu_processado
                            != cursor_nsu
                        ):
                            raise ADNServiceError(
                                "O cursor de reconciliação foi alterado "
                                "por outra execução. A operação foi interrompida."
                            )

                        resultado = _processar_dfe(cliente, item)

                        controle_atual.ultimo_nsu_processado = nsu_item
                        controle_atual.ultima_consulta = timezone.now()
                        controle_atual.save(
                            update_fields=[
                                "ultimo_nsu_processado",
                                "ultima_consulta",
                                "data_atualizacao",
                            ]
                        )

                        controle = controle_atual
                        cursor_nsu = nsu_item

                    total_documentos += 1

                    if resultado == "NFSE":
                        total_notas += 1
                    elif resultado == "EVENTO":
                        total_eventos += 1

        continuar = (
            not chegou_ao_fim
            and total_documentos > 0
        )

        return {
            "quantidade_documentos": total_documentos,
            "quantidade_notas": total_notas,
            "quantidade_eventos": total_eventos,
            "nsu_inicial": nsu_inicial,
            "nsu_final": cursor_nsu,
            "lotes_processados": 1 if total_documentos else 0,
            "chegou_ao_fim": chegou_ao_fim,
            "limite_lotes_atingido": continuar,
            "limite_documentos_atingido": (
                documentos_pendentes > 0
            ),
            "documentos_pendentes_no_lote": documentos_pendentes,
            "continuar": continuar,
        }

    except ADNServiceError:
        raise

    except ADNAPIError as erro:
        raise ADNServiceError(
            f"Falha na reconciliação da distribuição do ADN: {erro}"
        ) from erro

    except Exception as erro:
        raise ADNServiceError(
            f"Não foi possível concluir a reconciliação do ADN: {erro}"
        ) from erro


def reprocessar_documentos_adn_armazenados(
    cliente,
    max_documentos=5,
):
    """
    Reprocessa XMLs de NFS-e já armazenados no banco.

    Não consulta o ADN e não modifica nenhum cursor NSU.
    Cada documento é processado individualmente e marcado
    como reprocessado somente após o processamento.
    """
    max_documentos = max(1, min(int(max_documentos), 20))

    documentos = list(
        DocumentoADN.objects.filter(
            cliente=cliente,
            tipo_documento="NFSE",
            reprocessado=False,
        )
        .order_by("nsu")
        .values_list("pk", flat=True)[:max_documentos]
    )

    total_processados = 0

    for documento_id in documentos:
        with transaction.atomic():
            documento = (
                DocumentoADN.objects
                .select_for_update()
                .filter(
                    pk=documento_id,
                    cliente=cliente,
                    tipo_documento="NFSE",
                    reprocessado=False,
                )
                .first()
            )

            if documento is None:
                continue

            item = {
                "NSU": str(documento.nsu),
                "TipoDocumento": "NFSE",
                "ChaveAcesso": documento.chave_acesso,
                "ArquivoXml": bytes(documento.conteudo_xml),
            }

            _processar_dfe(cliente, item)

            documento.reprocessado = True
            documento.save(update_fields=["reprocessado"])

            total_processados += 1

    ainda_pendentes = DocumentoADN.objects.filter(
        cliente=cliente,
        tipo_documento="NFSE",
        reprocessado=False,
    ).exists()

    return {
        "quantidade_processada": total_processados,
        "continuar": ainda_pendentes,
        "chegou_ao_fim": not ainda_pendentes,
    }
