import os

from cryptography.fernet import Fernet, InvalidToken


class ErroCriptografiaPlanilha(Exception):
    """Erro de proteção dos arquivos e dados da planilha do escritório."""


def obter_fernet_planilha():
    chave = os.environ.get("PLANILHA_ENCRYPTION_KEY")
    if not chave:
        raise ErroCriptografiaPlanilha(
            "A variável PLANILHA_ENCRYPTION_KEY não está configurada."
        )
    try:
        return Fernet(chave.encode("ascii"))
    except (ValueError, TypeError, UnicodeEncodeError) as erro:
        raise ErroCriptografiaPlanilha(
            "A chave de criptografia da planilha é inválida."
        ) from erro


def criptografar_planilha(conteudo):
    if isinstance(conteudo, str):
        conteudo = conteudo.encode("utf-8")
    if not isinstance(conteudo, bytes) or not conteudo:
        raise ErroCriptografiaPlanilha(
            "O conteúdo a proteger precisa ser um conjunto de bytes não vazio."
        )
    return obter_fernet_planilha().encrypt(conteudo)


def descriptografar_planilha(conteudo_criptografado):
    if not conteudo_criptografado:
        raise ErroCriptografiaPlanilha("Não há conteúdo criptografado para recuperar.")
    try:
        return obter_fernet_planilha().decrypt(bytes(conteudo_criptografado))
    except InvalidToken as erro:
        raise ErroCriptografiaPlanilha(
            "Não foi possível recuperar os dados. Verifique a chave de criptografia."
        ) from erro
