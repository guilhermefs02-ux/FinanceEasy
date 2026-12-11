import logging
import time
from contextlib import contextmanager

import requests

from django.db.models import Q
from django.utils import timezone

from ..models import CertificadoDigital, Cliente, DocumentoADN
from .adn_client import (
    CertificadoA1Error,
    obter_url_adn,
    criar_sessao_certificado,
)
from .certificado_crypto import (
    descriptografar_certificado,
    ErroCriptografiaCertificado,
)

logger = logging.getLogger(__name__)


class ErroConsultaProcuracao(Exception):
    """Falha que impede a confirmação da autorização no ADN."""


class ErroInfraestruturaProcuracao(ErroConsultaProcuracao):
    """Falha geral de certificado ou comunicação que deve interromper o lote."""


def somente_digitos(valor):
    return "".join(caractere for caractere in str(valor or "") if caractere.isdigit())


def obter_certificado_contador():
    """Obtém o único certificado A1 ativo e válido cadastrado para o contador."""
    hoje = timezone.localdate()

    certificados = CertificadoDigital.objects.filter(
        tipo_titular=CertificadoDigital.TipoTitular.CONTADOR,
        cliente__isnull=True,
        ativo=True,
    ).filter(
        Q(validade_inicio__isnull=True) | Q(validade_inicio__lte=hoje)
    ).filter(
        Q(validade_fim__isnull=True) | Q(validade_fim__gte=hoje)
    )

    quantidade = certificados.count()

    if quantidade == 0:
        raise ErroConsultaProcuracao(
            "Não há certificado A1 ativo e válido do contador cadastrado no sistema."
        )

    if quantidade > 1:
        raise ErroConsultaProcuracao(
            "Há mais de um certificado A1 ativo e válido do contador. "
            "Deixe somente o certificado correto ativo para realizar a consulta."
        )

    certificado = certificados.first()

    if len(somente_digitos(certificado.cnpj_titular)) != 11:
        raise ErroConsultaProcuracao(
            "O certificado do contador precisa estar cadastrado com o CPF de 11 dígitos."
        )

    return certificado


@contextmanager
def abrir_sessao_contador(certificado):
    try:
        pfx_bytes, senha = descriptografar_certificado(certificado)

        with criar_sessao_certificado(
            pfx_bytes=pfx_bytes,
            senha=senha,
        ) as sessao:
            yield sessao

    except ErroCriptografiaCertificado as erro:
        raise ErroInfraestruturaProcuracao(
            "Não foi possível abrir o certificado A1 armazenado. "
            "Verifique a configuração de segurança do sistema."
        ) from erro

    except CertificadoA1Error as erro:
        raise ErroInfraestruturaProcuracao(
            "O certificado A1 não foi aceito. Confira o arquivo, a senha e a validade."
        ) from erro


def extrair_erros(resposta_json):
    if not isinstance(resposta_json, dict):
        return []

    erros = resposta_json.get("Erros") or resposta_json.get("erros") or []

    if isinstance(erros, dict):
        erros = [erros]

    if not isinstance(erros, list):
        return []

    return [item for item in erros if isinstance(item, dict)]


def registrar_diagnostico_resposta(cliente, cnpj, nsu, resposta, corpo):
    """Registra dados técnicos da resposta sem expor certificado ou XML."""
    erros = extrair_erros(corpo)

    codigos = [
        str(item.get("Codigo") or item.get("codigo") or "").strip()
        for item in erros
    ]

    descricoes = [
        str(item.get("Descricao") or item.get("descricao") or "").strip()
        for item in erros
    ]

    tipo_consulta = ""
    status_processamento = ""

    if isinstance(corpo, dict):
        tipo_consulta = (
            corpo.get("TipoConsulta")
            or corpo.get("tipoConsulta")
            or ""
        )

        status_processamento = (
            corpo.get("StatusProcessamento")
            or corpo.get("statusProcessamento")
            or ""
        )

    logger.warning(
        "Diagnóstico da resposta ADN: cliente_id=%s cnpj=%s nsu=%s "
        "http_status=%s content_type=%s tipo_consulta=%s "
        "status_processamento=%s codigos_erro=%s descricoes_erro=%s",
        cliente.pk,
        cnpj,
        nsu,
        resposta.status_code,
        resposta.headers.get("Content-Type", ""),
        tipo_consulta,
        status_processamento,
        codigos,
        descricoes,
    )


def classificar_resposta_adn(status_http, corpo):
    """Classifica a autorização somente quando há evidência suficiente."""
    if not isinstance(corpo, dict):
        raise ErroConsultaProcuracao(
            "O ADN respondeu em um formato que não permite confirmar a procuração."
        )

    erros = extrair_erros(corpo)

    codigos = {
        str(item.get("Codigo") or item.get("codigo") or "").strip().upper()
        for item in erros
    }

    tipo_consulta = str(
        corpo.get("TipoConsulta") or corpo.get("tipoConsulta") or ""
    ).strip().upper()

    if codigos.intersection({"E2210", "E2211", "E2212", "E2213", "E2214"}):
        raise ErroInfraestruturaProcuracao(
            "O ADN rejeitou o certificado de transmissão. "
            "Verifique se o A1 está válido e regular."
        )

    if status_http == 429:
        raise ErroInfraestruturaProcuracao(
            "O ADN limitou temporariamente as consultas. Aguarde antes de tentar novamente."
        )

    if "E2245" in codigos:
        return (
            Cliente.StatusProcuracao.SEM_ATIVA,
            "O ADN rejeitou o acesso por ausência de procuração válida para o CPF do certificado.",
        )

    # Uma resposta 404 pode informar o tipo de autorização utilizado.
    # Se o ADN identificou PROCURACAO, a autorização está confirmada,
    # mesmo que não existam documentos a partir do NSU consultado.
    if (
        status_http == 404
        and codigos.intersection({"E2220", "E2230"})
        and tipo_consulta == "PROCURACAO"
    ):
        return (
            Cliente.StatusProcuracao.ATIVA,
            "O ADN confirmou autorização por procuração. "
            "Não foram encontrados documentos fiscais a partir do NSU consultado.",
        )

    # Em respostas de rejeição, TipoConsulta pode assumir o valor padrão
    # InscricaoCertificado. Por isso, esse campo só é usado para confirmar
    # outros tipos de autorização em respostas HTTP de sucesso.
    if 200 <= status_http < 300:
        if tipo_consulta == "PROCURACAO":
            return (
                Cliente.StatusProcuracao.ATIVA,
                "O ADN confirmou que o acesso à empresa foi autorizado por procuração.",
            )

        if tipo_consulta in {"CNPJBASE", "INSCRICAOCERTIFICADO"}:
            return (
                Cliente.StatusProcuracao.SEM_ATIVA,
                "O ADN autorizou o acesso por vínculo do certificado/CNPJ, não por procuração.",
            )

        raise ErroConsultaProcuracao(
            "O ADN respondeu à consulta, mas não informou um TipoConsulta reconhecido. "
            "Não é possível confirmar a procuração com segurança."
        )

    if status_http == 404 and codigos.intersection({"E2220", "E2230"}):
        raise ErroConsultaProcuracao(
            "O ADN informou que não há documento no NSU de teste. Como a resposta não "
            "confirma o tipo de autorização, não é possível confirmar nem descartar "
            "a procuração com segurança."
        )

    descricoes = []

    for item in erros:
        descricao = item.get("Descricao") or item.get("descricao")
        codigo = item.get("Codigo") or item.get("codigo")

        if descricao:
            descricoes.append(str(descricao))
        elif codigo:
            descricoes.append(str(codigo))

    detalhe = "; ".join(descricoes) or f"Resposta HTTP {status_http} do ADN."

    raise ErroConsultaProcuracao(
        f"O ADN não permitiu confirmar a procuração: {detalhe}"
    )


def verificar_procuracao_cliente(cliente, certificado=None):
    """Consulta o ADN com o certificado do contador."""
    if not cliente or not cliente.ativo:
        raise ErroConsultaProcuracao(
            "O cliente está inativo ou não foi informado."
        )

    cnpj = somente_digitos(cliente.cnpj)

    if len(cnpj) != 14:
        raise ErroConsultaProcuracao(
            "O CNPJ cadastrado precisa conter 14 dígitos."
        )

    certificado = certificado or obter_certificado_contador()

    nsu_teste = (
        DocumentoADN.objects.filter(
            cliente=cliente,
            tipo_documento="NFSE",
        )
        .order_by("-nsu")
        .values_list("nsu", flat=True)
        .first()
        or 0
    )

    with abrir_sessao_contador(certificado) as sessao:
        url = f"{obter_url_adn()}/DFe/{nsu_teste}"

        resposta = None
        ultima_falha = None
        esperas = (2, 4)

        for tentativa in range(3):
            try:
                resposta = sessao.get(
                    url,
                    params={"cnpjConsulta": cnpj},
                    timeout=getattr(sessao, "request_timeout", 30),
                )

                ultima_falha = None
                break

            except requests.exceptions.ConnectionError as erro:
                ultima_falha = erro

                logger.warning(
                    "Falha transitória de comunicação com o ADN ao verificar "
                    "o cliente %s (tentativa %s de 3): %s",
                    cliente.pk,
                    tentativa + 1,
                    erro,
                )

                if tentativa < len(esperas):
                    time.sleep(esperas[tentativa])

            except Exception as erro:
                logger.exception(
                    "Falha inesperada de comunicação ao verificar "
                    "procuração do cliente %s.",
                    cliente.pk,
                )

                raise ErroInfraestruturaProcuracao(
                    "Ocorreu uma falha na comunicação com o ADN. "
                    "A verificação foi pausada."
                ) from erro

        if ultima_falha is not None:
            logger.exception(
                "O ADN não restabeleceu a conexão após 3 tentativas "
                "para o cliente %s.",
                cliente.pk,
                exc_info=(
                    type(ultima_falha),
                    ultima_falha,
                    ultima_falha.__traceback__,
                ),
            )

            raise ErroInfraestruturaProcuracao(
                "O ADN encerrou a conexão mesmo após 3 tentativas. "
                "A verificação foi pausada e esta empresa continuará aguardando consulta."
            ) from ultima_falha

    try:
        corpo = resposta.json()

    except ValueError as erro:
        registrar_diagnostico_resposta(
            cliente,
            cnpj,
            nsu_teste,
            resposta,
            None,
        )

        raise ErroConsultaProcuracao(
            "O ADN não retornou uma resposta válida para a consulta."
        ) from erro

    registrar_diagnostico_resposta(
        cliente,
        cnpj,
        nsu_teste,
        resposta,
        corpo,
    )

    return classificar_resposta_adn(
        resposta.status_code,
        corpo,
    )
