import re
import xml.etree.ElementTree as ET
from datetime import datetime


def _texto(elemento, nome):
    if elemento is None:
        return ""

    for filho in elemento.iter():
        nome_local = filho.tag.rsplit("}", 1)[-1]

        if nome_local == nome and filho.text:
            return filho.text.strip()

    return ""


def _data_valida(valor):
    if not valor:
        return False

    try:
        datetime.fromisoformat(
            str(valor).replace("Z", "+00:00")
        )
        return True
    except (TypeError, ValueError):
        return False


def validar_nfse_emitida(xml_bytes, dados, chave_adn=""):
    """
    Confere a estrutura mínima de uma NFS-e autorizada pelo ADN.

    Reconhece o layout nacional da NFS-e, incluindo:
    - cStat = 100;
    - identificação pelo atributo Id de infNFSe;
    - número nNFSe;
    - identificação do emitente;
    - data de processamento;
    - data de emissão da DPS.

    Não realiza validação criptográfica da assinatura digital.
    """

    try:
        raiz = ET.fromstring(xml_bytes)

        nome_raiz = raiz.tag.rsplit("}", 1)[-1]

        if nome_raiz != "NFSe":
            return False

        inf_nfse = next(
            (
                elemento
                for elemento in raiz.iter()
                if elemento.tag.rsplit("}", 1)[-1] == "infNFSe"
            ),
            None,
        )

        if inf_nfse is None:
            return False

        # Uma NFS-e somente é considerada emitida quando
        # o processamento nacional informa o código 100.
        codigo_situacao = _texto(inf_nfse, "cStat")

        if codigo_situacao != "100":
            return False

        numero = _texto(inf_nfse, "nNFSe")

        if not numero:
            return False

        # Identificação do prestador/emitente.
        emissor = next(
            (
                elemento
                for elemento in inf_nfse
                if elemento.tag.rsplit("}", 1)[-1] == "emit"
            ),
            None,
        )

        cnpj_emissor = re.sub(
            r"\D",
            "",
            _texto(emissor, "CNPJ"),
        )

        nome_emissor = _texto(emissor, "xNome")

        if len(cnpj_emissor) != 14 or not nome_emissor:
            return False

        # Data em que a NFS-e foi processada pelo sistema nacional.
        data_processamento = _texto(inf_nfse, "dhProc")

        if not _data_valida(data_processamento):
            return False

        # A DPS deve estar presente e possuir data de emissão válida.
        inf_dps = next(
            (
                elemento
                for elemento in inf_nfse.iter()
                if elemento.tag.rsplit("}", 1)[-1] == "infDPS"
            ),
            None,
        )

        if inf_dps is None:
            return False

        data_emissao = _texto(inf_dps, "dhEmi")

        if not _data_valida(data_emissao):
            return False

        # O valor do serviço não é obrigatório para confirmar
        # a autorização: no layout nacional, os valores podem
        # estar em infNFSe/valores, fora de infDPS.
        # A confirmação é baseada no cStat e nos dados estruturais.

        identificador_xml = str(
            inf_nfse.attrib.get("Id", "")
        ).strip()

        if not identificador_xml.startswith("NFS"):
            return False

        chave_xml = identificador_xml[3:]

        if not chave_xml:
            return False

        chave_parser = str(
            dados.get("chave_acesso") or ""
        ).strip()

        chave_adn = str(chave_adn or "").strip()

        if chave_parser and chave_parser != chave_xml:
            return False

        if chave_adn and chave_adn != chave_xml:
            return False

        return True

    except (
        ET.ParseError,
        TypeError,
        ValueError,
    ):
        return False
