import os

from cryptography.fernet import Fernet, InvalidToken


class ErroCriptografiaCertificado(Exception):
    """Erro relacionado à criptografia do certificado digital."""


def obter_fernet():
    """
    Recupera a chave de criptografia configurada no ambiente.
    """

    chave = os.environ.get("CERTIFICADO_ENCRYPTION_KEY")

    if not chave:
        raise ErroCriptografiaCertificado(
            "A variável CERTIFICADO_ENCRYPTION_KEY não está configurada."
        )

    try:
        return Fernet(chave.encode("ascii"))

    except (ValueError, TypeError, UnicodeEncodeError) as erro:
        raise ErroCriptografiaCertificado(
            "A chave de criptografia configurada é inválida."
        ) from erro


def criptografar_dado(valor):
    """
    Criptografa dados binários ou textos.
    Retorna bytes para armazenamento no banco.
    """

    if valor is None or valor == b"" or valor == "":
        raise ErroCriptografiaCertificado(
            "Não é possível criptografar um dado vazio."
        )

    if isinstance(valor, str):
        valor = valor.encode("utf-8")

    if not isinstance(valor, bytes):
        raise ErroCriptografiaCertificado(
            "O dado precisa ser texto ou bytes."
        )

    try:
        return obter_fernet().encrypt(valor)

    except ErroCriptografiaCertificado:
        raise

    except Exception as erro:
        raise ErroCriptografiaCertificado(
            "Não foi possível criptografar os dados."
        ) from erro


def descriptografar_dado(valor, como_texto=False):
    """
    Descriptografa dados armazenados no banco.

    como_texto=True retorna uma string.
    como_texto=False retorna bytes.
    """

    if not valor:
        raise ErroCriptografiaCertificado(
            "Não existe dado criptografado para descriptografar."
        )

    try:
        resultado = obter_fernet().decrypt(bytes(valor))

        if como_texto:
            return resultado.decode("utf-8")

        return resultado

    except InvalidToken as erro:
        raise ErroCriptografiaCertificado(
            "Não foi possível descriptografar os dados. "
            "Verifique a chave de criptografia."
        ) from erro

    except UnicodeDecodeError as erro:
        raise ErroCriptografiaCertificado(
            "Os dados descriptografados não são um texto válido."
        ) from erro

    except ErroCriptografiaCertificado:
        raise

    except Exception as erro:
        raise ErroCriptografiaCertificado(
            "Falha ao descriptografar os dados."
        ) from erro


def criptografar_certificado(pfx_bytes, senha):
    """
    Criptografa o arquivo PFX e sua senha.

    Retorna:
        arquivo_pfx_criptografado
        senha_criptografada
    """

    if not pfx_bytes:
        raise ErroCriptografiaCertificado(
            "O arquivo do certificado está vazio."
        )

    if not senha:
        raise ErroCriptografiaCertificado(
            "A senha do certificado não foi informada."
        )

    if isinstance(senha, bytes):
        senha = senha.decode("utf-8")

    arquivo_criptografado = criptografar_dado(pfx_bytes)
    senha_criptografada = criptografar_dado(senha)

    return arquivo_criptografado, senha_criptografada


def descriptografar_certificado(certificado):
    """
    Recupera o PFX e a senha de um registro CertificadoDigital.

    Retorna:
        pfx_bytes
        senha
    """

    if not certificado:
        raise ErroCriptografiaCertificado(
            "Registro de certificado não informado."
        )

    pfx_bytes = descriptografar_dado(
        certificado.arquivo_pfx_criptografado
    )

    senha = descriptografar_dado(
        certificado.senha_criptografada,
        como_texto=True,
    )

    return pfx_bytes, senha
