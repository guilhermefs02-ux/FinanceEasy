import re
import xml.etree.ElementTree as ET

from datetime import datetime
from decimal import Decimal, InvalidOperation


def _texto(elemento, caminhos, padrao=""):
    """
    Procura elementos XML com ou sem namespace.
    """
    if elemento is None:
        return padrao

    if isinstance(caminhos, str):
        caminhos = [caminhos]

    for caminho in caminhos:
        encontrado = elemento.find(caminho)

        if encontrado is None and not caminho.startswith(".") and "{" not in caminho:
            encontrado = elemento.find(f"{{*}}{caminho}")

        if encontrado is not None and encontrado.text:
            return encontrado.text.strip()

    return padrao


def _somente_digitos(valor):
    return re.sub(r"\D", "", str(valor or ""))


def _decimal(valor):
    if valor in (None, ""):
        return Decimal("0.00")

    try:
        return Decimal(str(valor).replace(",", "."))
    except (InvalidOperation, ValueError):
        return Decimal("0.00")


def _data(valor):
    if not valor:
        return None

    valor = str(valor).strip()

    formatos = (
        "%Y-%m-%d",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M:%S.%f",
        "%d/%m/%Y",
    )

    for formato in formatos:
        try:
            return datetime.strptime(valor[:26], formato).date()
        except ValueError:
            continue

    try:
        return datetime.fromisoformat(
            valor.replace("Z", "+00:00")
        ).date()
    except ValueError:
        return None


def _documento(elemento):
    if elemento is None:
        return ""

    cnpj = _texto(elemento, "CNPJ")
    cpf = _texto(elemento, "CPF")

    return _somente_digitos(cnpj or cpf)


def _nome_pessoa(elemento):
    if elemento is None:
        return ""

    return _texto(
        elemento,
        [
            "xNome",
            "nome",
            "razaoSocial",
            "Nome",
        ],
    )


def _localizar_raiz_nfse(raiz):
    inf_nfse = raiz.find(".//{*}infNFSe")

    if inf_nfse is None:
        inf_nfse = raiz.find(".//infNFSe")

    if inf_nfse is None:
        inf_nfse = raiz

    inf_dps = inf_nfse.find(".//{*}infDPS")

    if inf_dps is None:
        inf_dps = raiz.find(".//{*}infDPS")

    prestador = inf_nfse.find(".//{*}emit")

    if prestador is None and inf_dps is not None:
        prestador = inf_dps.find(".//{*}prest")

    tomador = inf_nfse.find(".//{*}toma")

    if tomador is None and inf_dps is not None:
        tomador = inf_dps.find(".//{*}toma")

    return inf_nfse, inf_dps, prestador, tomador


def extrair_dados_xml(conteudo_xml):
    """
    Extrai os dados principais de uma NFS-e Nacional.
    Aceita bytes ou texto XML.
    """

    if not conteudo_xml:
        raise ValueError("O XML está vazio.")

    if isinstance(conteudo_xml, str):
        conteudo_xml = conteudo_xml.encode("utf-8")

    try:
        raiz = ET.fromstring(conteudo_xml)
    except ET.ParseError as erro:
        raise ValueError(f"XML inválido: {erro}") from erro

    inf_nfse, inf_dps, prestador, tomador = (
        _localizar_raiz_nfse(raiz)
    )

    chave_acesso = (
        inf_nfse.attrib.get("Id", "")
        or raiz.attrib.get("Id", "")
    )

    chave_acesso = chave_acesso.replace("NFS", "").strip()

    if not chave_acesso:
        chave_acesso = _texto(
            raiz,
            [
                ".//{*}chNFSe",
                ".//{*}ChaveAcesso",
                ".//{*}chaveAcesso",
            ],
        )

    numero = _texto(
        inf_nfse,
        [
            ".//{*}nNFSe",
            ".//{*}nNF",
            ".//{*}numero",
        ],
    )

    if not numero:
        numero = _texto(
            inf_dps,
            [
                ".//{*}nDPS",
                ".//{*}nNFSe",
            ],
        )

    # Prestador
    cnpj_prestador = _documento(prestador)
    nome_prestador = _nome_pessoa(prestador)

    if not cnpj_prestador:
        cnpj_prestador = _somente_digitos(
            _texto(
                inf_nfse,
                [
                    ".//{*}prest/{*}CNPJ",
                    ".//{*}emit/{*}CNPJ",
                ],
            )
        )

    # Tomador
    cnpj_tomador = _documento(tomador)
    nome_tomador = _nome_pessoa(tomador)

    if not cnpj_tomador:
        cnpj_tomador = _somente_digitos(
            _texto(
                inf_nfse,
                [
                    ".//{*}toma/{*}CNPJ",
                    ".//{*}dest/{*}CNPJ",
                ],
            )
        )

    # Emissão
    emissao_texto = _texto(
        inf_nfse,
        [
            ".//{*}dhEmi",
            ".//{*}dEmi",
        ],
    )

    if not emissao_texto:
        emissao_texto = _texto(
            inf_dps,
            [
                ".//{*}dhEmi",
                ".//{*}dEmi",
            ],
        )

    data_emissao = _data(emissao_texto)

    # Competência
    competencia_texto = _texto(
        inf_dps,
        [".//{*}dCompet"],
    )

    if not competencia_texto:
        competencia_texto = _texto(
            inf_nfse,
            [".//{*}dCompet"],
        )

    competencia = _data(competencia_texto)

    # Valor dos serviços
    valor_texto = _texto(
        inf_nfse,
        [
            ".//{*}valores/{*}vServPrest/{*}vServ",
            ".//{*}valores/{*}vServPrest",
            ".//{*}vServ",
        ],
    )

    if not valor_texto:
        valor_texto = _texto(
            inf_dps,
            [
                ".//{*}valores/{*}vServPrest/{*}vServ",
                ".//{*}vServ",
            ],
        )

    valor_servicos = _decimal(valor_texto)

    # Situação informada pelo XML
    status = _texto(
        inf_nfse,
        [
            ".//{*}cStat",
            ".//{*}xStatus",
        ],
        padrao="Normal",
    )

    return {
        "numero": numero,
        "chave_acesso": chave_acesso,
        "prestador": nome_prestador,
        "tomador": nome_tomador,
        "cnpj_prestador": cnpj_prestador,
        "cnpj_tomador": cnpj_tomador,
        "data_emissao": data_emissao,
        "competencia": competencia,
        "valor_servicos": valor_servicos,
        "status": status,
    }
