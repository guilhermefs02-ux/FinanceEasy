import os
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone as datetime_timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import requests

from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PrivateFormat,
    NoEncryption,
    pkcs12,
)


class CertificadoA1Error(Exception):
    """Erro relacionado ao certificado digital A1."""


class ADNAPIError(Exception):
    """Erro durante a comunicação com a API do ADN."""


# GET é uma operação segura para repetição. As tentativas são limitadas
# para evitar que uma indisponibilidade do ADN prolongue indefinidamente
# uma etapa da importação.
MAX_TENTATIVAS_ADN = 5
INTERVALO_RETENTATIVA_SEGUNDOS = 3
TEMPO_MAXIMO_RETRY_AFTER_SEGUNDOS = 30

STATUS_RETENTAVEIS = {
    408,  # Request Timeout
    425,  # Too Early
    429,  # Too Many Requests
    500,
    502,
    503,
    504,
}


def obter_url_adn():
    # Produção é o padrão. Para homologação, configure ADN_BASE_URL
    # como https://adn.producaorestrita.nfse.gov.br/contribuintes
    return os.environ.get(
        "ADN_BASE_URL",
        "https://adn.nfse.gov.br/contribuintes",
    ).rstrip("/")


@contextmanager
def criar_sessao_certificado(pfx_bytes, senha, timeout=30):
    if not pfx_bytes:
        raise CertificadoA1Error("O arquivo do certificado está vazio.")
    if not senha:
        raise CertificadoA1Error("A senha do certificado não foi informada.")

    try:
        chave_privada, certificado, cadeia = pkcs12.load_key_and_certificates(
            pfx_bytes,
            senha.encode("utf-8"),
        )
    except Exception as erro:
        raise CertificadoA1Error(
            "Não foi possível abrir o certificado. Verifique o arquivo PFX e a senha."
        ) from erro

    if chave_privada is None or certificado is None:
        raise CertificadoA1Error(
            "O PFX não contém uma chave privada e um certificado válidos."
        )

    with tempfile.TemporaryDirectory(prefix="rennove_a1_") as pasta:
        caminho_certificado = os.path.join(pasta, "certificado.pem")
        caminho_chave = os.path.join(pasta, "chave.pem")

        try:
            certificado_pem = certificado.public_bytes(Encoding.PEM)
            if cadeia:
                for certificado_cadeia in cadeia:
                    certificado_pem += certificado_cadeia.public_bytes(Encoding.PEM)

            chave_pem = chave_privada.private_bytes(
                encoding=Encoding.PEM,
                format=PrivateFormat.PKCS8,
                encryption_algorithm=NoEncryption(),
            )

            with open(caminho_certificado, "wb") as arquivo:
                arquivo.write(certificado_pem)
            with open(caminho_chave, "wb") as arquivo:
                arquivo.write(chave_pem)

            os.chmod(caminho_certificado, 0o600)
            os.chmod(caminho_chave, 0o600)
        except Exception as erro:
            raise CertificadoA1Error(
                "Falha ao preparar os arquivos do certificado A1."
            ) from erro

        with requests.Session() as sessao:
            sessao.cert = (caminho_certificado, caminho_chave)
            sessao.verify = True
            sessao.headers.update({
                "Accept": "application/json",
                "User-Agent": "Rennove-NFS-Manager",
            })
            sessao.request_timeout = timeout
            yield sessao


def _preparar_cnpj(cnpj):
    if not cnpj:
        return None
    return "".join(caractere for caractere in str(cnpj) if caractere.isdigit())


def _obter_tempo_retry_after(resposta, tentativa):
    """Interpreta Retry-After em segundos ou como data HTTP."""
    valor = resposta.headers.get("Retry-After")
    if valor:
        try:
            segundos = float(valor)
        except (TypeError, ValueError):
            try:
                data_retry = parsedate_to_datetime(valor)
                if data_retry.tzinfo is None:
                    data_retry = data_retry.replace(tzinfo=datetime_timezone.utc)
                agora = datetime.now(datetime_timezone.utc)
                segundos = (data_retry - agora).total_seconds()
            except (TypeError, ValueError, OverflowError):
                segundos = None

        if segundos is not None:
            return max(
                0,
                min(int(segundos), TEMPO_MAXIMO_RETRY_AFTER_SEGUNDOS),
            )

    return INTERVALO_RETENTATIVA_SEGUNDOS * (2 ** (tentativa - 1))


def _realizar_requisicao(
    sessao,
    endpoint,
    cnpj_consulta=None,
    cpf_consulta=None,
    lote=False,
    timeout=None,
    not_found_empty=False,
):
    url = f"{obter_url_adn()}/{endpoint.lstrip('/')}"
    params = {}

    if cnpj_consulta and cpf_consulta:
        raise ADNAPIError(
            "Informe CNPJ ou CPF para consulta, nunca os dois parâmetros juntos."
        )

    if cnpj_consulta:
        cnpj = _preparar_cnpj(cnpj_consulta)
        if len(cnpj) != 14:
            raise ADNAPIError(
                "O CNPJ informado para consulta deve ter 14 dígitos."
            )
        params["cnpjConsulta"] = cnpj

    if cpf_consulta:
        cpf = _preparar_cnpj(cpf_consulta)
        if len(cpf) != 11:
            raise ADNAPIError(
                "O CPF informado para consulta deve ter 11 dígitos."
            )
        params["cpfConsulta"] = cpf

    if lote:
        params["lote"] = "true"

    tempo_limite = timeout or getattr(sessao, "request_timeout", 30)
    resposta = None
    ultimo_erro_conexao = None

    for tentativa in range(1, MAX_TENTATIVAS_ADN + 1):
        try:
            resposta = sessao.get(
                url,
                params=params,
                timeout=tempo_limite,
            )
            ultimo_erro_conexao = None

        except (
            requests.exceptions.ConnectionError,
            requests.exceptions.Timeout,
        ) as erro:
            ultimo_erro_conexao = erro

            if tentativa >= MAX_TENTATIVAS_ADN:
                raise ADNAPIError(
                    "O ADN encerrou ou não respondeu à conexão após "
                    f"{MAX_TENTATIVAS_ADN} tentativas. "
                    "A importação pode ser executada novamente."
                ) from erro

            # Falhas transitórias de rede do ADN podem encerrar a conexão
            # antes de enviar a resposta. Backoff progressivo, limitado a
            # 20 segundos, evita martelar a API e permite recuperação.
            espera = min(
                INTERVALO_RETENTATIVA_SEGUNDOS * (2 ** (tentativa - 1)),
                20,
            )
            time.sleep(espera)
            continue

        except requests.exceptions.RequestException as erro:
            raise ADNAPIError(
                "Não foi possível realizar a consulta ao ADN."
            ) from erro

        if (
            resposta.status_code in STATUS_RETENTAVEIS
            and tentativa < MAX_TENTATIVAS_ADN
        ):
            espera = _obter_tempo_retry_after(resposta, tentativa)
            resposta.close()
            time.sleep(espera)
            continue

        break

    if resposta is None:
        raise ADNAPIError(
            "Não foi possível estabelecer comunicação com o ADN."
        ) from ultimo_erro_conexao

    # O ADN pode responder HTTP 404 com JSON indicando que a fila terminou.
    try:
        corpo_json = resposta.json()
    except ValueError:
        corpo_json = None

    if resposta.status_code == 404 and not_found_empty:
        if isinstance(corpo_json, dict):
            return corpo_json
        return {
            "StatusProcessamento": "NENHUMDOCUMENTOLOCALIZADO",
            "LoteDFe": [],
        }

    if resposta.status_code == 404 and isinstance(corpo_json, dict):
        status = str(corpo_json.get("StatusProcessamento", "")).upper()
        if "NENHUM_DOCUMENTO_LOCALIZADO" in status or "NENHUMDOCUMENTOLOCALIZADO" in status:
            return corpo_json

    if resposta.status_code >= 400:
        detalhe = ""
        if isinstance(corpo_json, dict):
            erros = corpo_json.get("Erros") or []
            descricoes = []
            for item in erros:
                if isinstance(item, dict):
                    descricao = item.get("Descricao") or item.get("Codigo")
                    if descricao:
                        descricoes.append(str(descricao))
            detalhe = "; ".join(descricoes)

            status_processamento = corpo_json.get("StatusProcessamento")
            if status_processamento:
                detalhe = f"{status_processamento}. {detalhe}".strip()

        if not detalhe:
            detalhe = f"HTTP {resposta.status_code}"

        if resposta.status_code == 429:
            espera = resposta.headers.get("Retry-After")
            if espera:
                detalhe += (
                    f" Aguarde {espera} segundo(s) antes de consultar novamente."
                )

        if resposta.status_code in STATUS_RETENTAVEIS:
            detalhe += (
                f" A API continuou indisponível após "
                f"{MAX_TENTATIVAS_ADN} tentativas."
            )

        raise ADNAPIError(f"O ADN recusou a consulta: {detalhe}")

    if not resposta.content:
        return None

    if isinstance(corpo_json, (dict, list)):
        return corpo_json

    return resposta.content


def consultar_dfe(
    sessao,
    nsu,
    cnpj_consulta=None,
    cpf_consulta=None,
    lote=True,
    timeout=None,
):
    if nsu is None or not str(nsu).strip():
        raise ADNAPIError("O NSU não foi informado.")

    nsu = str(nsu).strip()
    if not nsu.isdigit():
        raise ADNAPIError("O NSU deve conter somente números.")

    endpoint = f"DFe/{quote(nsu, safe='')}"
    return _realizar_requisicao(
        sessao=sessao,
        endpoint=endpoint,
        cnpj_consulta=cnpj_consulta,
        cpf_consulta=cpf_consulta,
        lote=lote,
        timeout=timeout,
    )


def consultar_eventos(
    sessao,
    chave_acesso,
    cnpj_consulta=None,
    cpf_consulta=None,
    timeout=None,
):
    if not chave_acesso:
        raise ADNAPIError("A chave de acesso da NFS-e não foi informada.")

    endpoint = f"NFSe/{quote(str(chave_acesso).strip(), safe='')}/Eventos"
    return _realizar_requisicao(
        sessao=sessao,
        endpoint=endpoint,
        cnpj_consulta=cnpj_consulta,
        cpf_consulta=cpf_consulta,
        timeout=timeout,
        not_found_empty=True,
    )
