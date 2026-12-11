import re
import csv
import io
import unicodedata
from dataclasses import dataclass
from datetime import datetime

from django.db import transaction
from django.utils import timezone

from ..models import Cliente, Procuracao
from .procuracao_adn import ErroConsultaProcuracao, obter_certificado_contador, somente_digitos


DOCUMENTO_RE = re.compile(r'(?<!\d)(?:\d{3}\.\d{3}\.\d{3}-\d{2}|\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}|\d{11}|\d{14})(?!\d)')
DATA_RE = re.compile(r'(?<!\d)(\d{2}/\d{2}/\d{4})(?!\d)')
STATUS_RE = re.compile(r'\b(ativa|expirada)\b', re.I)
CABECALHOS = {
    'concedidas', 'recebidas', 'de quem', 'para quem', 'cpf/cnpj',
    'validade', 'situação', 'situacao', 'ações', 'acoes', 'aviso',
}


@dataclass
class RegistroECAC:
    nome: str
    documento: str
    validade: object
    situacao: str


def _limpar_linha(valor):
    return re.sub(r'\s+', ' ', str(valor or '')).strip()


def _data(valor):
    try:
        return datetime.strptime(valor, '%d/%m/%Y').date()
    except ValueError:
        return None


def _normalizar_cabecalho(valor):
    valor = unicodedata.normalize("NFKD", str(valor or ""))
    valor = "".join(c for c in valor if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]", "", valor.casefold())


def _interpretar_csv_ecac(texto):
    """Lê o CSV exportado/preparado para a central (nome;documento;validade;situacao)."""
    amostra = (texto or "").lstrip("\ufeff")
    primeira = next((linha for linha in amostra.splitlines() if linha.strip()), "")
    delimitador = ";" if primeira.count(";") >= primeira.count("\t") else "\t"
    leitor = csv.DictReader(io.StringIO(amostra), delimiter=delimitador)
    if not leitor.fieldnames:
        return []
    campos = {_normalizar_cabecalho(campo): campo for campo in leitor.fieldnames}
    campo_nome = campos.get("nome") or campos.get("dequem") or campos.get("titular")
    campo_doc = campos.get("documento") or campos.get("cpfcnpj") or campos.get("cpf") or campos.get("cnpj")
    campo_data = campos.get("validade") or campos.get("validadefim")
    campo_status = campos.get("situacao") or campos.get("status")
    if not all((campo_nome, campo_doc, campo_data, campo_status)):
        return []

    registros = []
    for linha in leitor:
        nome = _limpar_linha(linha.get(campo_nome, ""))
        documento = somente_digitos(linha.get(campo_doc, ""))
        validade = _data(_limpar_linha(linha.get(campo_data, "")))
        situacao = _limpar_linha(linha.get(campo_status, "")).upper()
        if len(documento) not in (11, 14) or not validade or situacao not in {"ATIVA", "EXPIRADA"}:
            continue
        registros.append(RegistroECAC(nome, documento, validade, situacao))

    unicos = {}
    for registro in registros:
        anterior = unicos.get(registro.documento)
        if anterior is None or registro.validade >= anterior.validade:
            unicos[registro.documento] = registro
    return list(unicos.values())


def interpretar_listagem(texto):
    """Interpreta texto copiado da tabela do e-CAC (TSV ou linhas separadas)."""
    csv_registros = _interpretar_csv_ecac(texto)
    if csv_registros:
        return csv_registros

    linhas = [_limpar_linha(linha) for linha in (texto or '').replace('\r', '\n').split('\n')]
    linhas = [linha for linha in linhas if linha]
    registros = []

    # Primeiro formato: cada registro veio em uma linha/tabulação.
    for linha in linhas:
        documento_match = DOCUMENTO_RE.search(linha)
        data_match = DATA_RE.search(linha)
        status_match = STATUS_RE.search(linha)
        if not (documento_match and data_match and status_match):
            continue
        documento = somente_digitos(documento_match.group(0))
        if len(documento) not in (11, 14):
            continue
        nome = linha[:documento_match.start()].strip(' \t|;-')
        registros.append(RegistroECAC(nome, documento, _data(data_match.group(1)), status_match.group(1).upper()))

    if registros:
        unicos = {}
        for registro in registros:
            unicos[registro.documento] = registro
        return list(unicos.values())

    # Segundo formato: copiar/colar produziu uma coluna por linha.
    i = 0
    while i < len(linhas):
        doc_match = DOCUMENTO_RE.search(linhas[i])
        if not doc_match:
            i += 1
            continue
        documento = somente_digitos(doc_match.group(0))
        if len(documento) not in (11, 14):
            i += 1
            continue
        nome = next((linhas[j] for j in range(i - 1, -1, -1)
                     if linhas[j].casefold() not in CABECALHOS
                     and not DOCUMENTO_RE.search(linhas[j])
                     and not DATA_RE.search(linhas[j])
                     and not STATUS_RE.search(linhas[j])), '')
        validade = None
        situacao = None
        for j in range(i + 1, min(i + 5, len(linhas))):
            data_match = DATA_RE.search(linhas[j])
            status_match = STATUS_RE.search(linhas[j])
            if data_match:
                validade = _data(data_match.group(1))
            if status_match:
                situacao = status_match.group(1).upper()
        if validade and situacao:
            registros.append(RegistroECAC(nome, documento, validade, situacao))
        i += 1

    unicos = {}
    for registro in registros:
        unicos[registro.documento] = registro
    return list(unicos.values())


@transaction.atomic
def importar_procuracoes_ecac(texto):
    registros = interpretar_listagem(texto)
    resultado = {
        'lidos': len(registros), 'atualizados': 0, 'criados': 0,
        'nao_encontrados': [], 'sem_certificado': [], 'ignorados': [],
    }
    if not registros:
        return resultado

    clientes = {
        somente_digitos(cnpj): cliente
        for cnpj, cliente in ((c.cnpj, c) for c in Cliente.objects.select_for_update().filter(ativo=True))
    }
    certificado_contador = None

    for registro in registros:
        cliente = clientes.get(registro.documento)
        if not cliente:
            resultado['nao_encontrados'].append(f'{registro.nome or registro.documento} ({registro.documento})')
            continue

        procuracao = (Procuracao.objects.select_for_update()
                      .filter(cliente=cliente)
                      .order_by('-ativo', '-data_cadastro').first())
        if procuracao:
            certificado = procuracao.certificado
        else:
            if certificado_contador is None:
                try:
                    certificado_contador = obter_certificado_contador()
                except ErroConsultaProcuracao:
                    resultado['sem_certificado'].append(f'{cliente.razao_social} ({cliente.cnpj})')
                    continue
            certificado = certificado_contador

        situacao_ativa = registro.situacao == 'ATIVA' and registro.validade >= timezone.localdate()
        identificacao = f"e-CAC - Recebida - {registro.nome or cliente.razao_social}"[:255]
        observacao = (
            f"Importada da listagem Minhas Autorizações de Acesso do e-CAC em "
            f"{timezone.localdate():%d/%m/%Y}. Situação exibida no portal: {registro.situacao}."
        )
        if procuracao:
            procuracao.identificacao = identificacao
            procuracao.validade_fim = registro.validade
            procuracao.ativo = True
            procuracao.observacoes = observacao
            procuracao.save(update_fields=['identificacao', 'validade_fim', 'ativo', 'observacoes'])
            resultado['atualizados'] += 1
        else:
            Procuracao.objects.create(
                cliente=cliente, certificado=certificado,
                identificacao=identificacao, validade_fim=registro.validade,
                ativo=True, observacoes=observacao,
            )
            resultado['criados'] += 1

        cliente.status_procuracao = (
            Cliente.StatusProcuracao.ATIVA if situacao_ativa
            else Cliente.StatusProcuracao.SEM_ATIVA
        )
        cliente.data_consulta_procuracao = timezone.now()
        cliente.detalhe_consulta_procuracao = (
            f"Importação manual da listagem do e-CAC. Situação: {registro.situacao}; "
            f"validade: {registro.validade:%d/%m/%Y}."
        )
        cliente.save(update_fields=['status_procuracao', 'data_consulta_procuracao', 'detalhe_consulta_procuracao'])

    return resultado
