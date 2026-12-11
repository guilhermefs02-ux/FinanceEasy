"""Importação idempotente dos dados operacionais da planilha Rennove."""
import re
import unicodedata
from datetime import date

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from notas.models import Cliente
from gestao.models import (
    ControleMensal, Parcelamento, DeclaracaoAnual, PerfilTributario,
    GrupoEmpresa, MembroGrupoEmpresa, CredencialAcesso, ContabilidadeOrdem,
)

# Gravação em lote para evitar milhares de consultas individuais no Render.
_CONTROLES_PENDENTES = {}
_CLIENTES_CACHE = {}

MESES = {
    'JANEIRO': 1, 'JAN': 1, 'FEVEREIRO': 2, 'FEV': 2, 'FEV.': 2,
    'MARÇO': 3, 'MARCO': 3, 'MAR': 3, 'ABRIL': 4, 'ABR': 4,
    'MAIO': 5, 'MAI': 5, 'JUNHO': 6, 'JUN': 6, 'JULHO': 7, 'JUL': 7,
    'AGOSTO': 8, 'AGO': 8, 'SETEMBRO': 9, 'SET': 9, 'OUTUBRO': 10,
    'OUT': 10, 'NOVEMBRO': 11, 'NOV': 11, 'DEZEMBRO': 12, 'DEZ': 12,
}

def _txt(v):
    if v is None:
        return ''
    if isinstance(v, (int, float)) and float(v).is_integer():
        return str(int(v))
    return str(v).strip()

def _digits(v):
    if v is None: return ''
    if isinstance(v, (int, float)):
        s = str(int(v)) if float(v).is_integer() else str(v)
    else: s = str(v).strip()
    d = re.sub(r'\D', '', s)
    return d.zfill(14) if len(d) == 13 else d

def _norm(s):
    return ''.join(c for c in unicodedata.normalize('NFKD', _txt(s).upper()) if not unicodedata.combining(c))

def _regime(v):
    s = _norm(v)
    if 'MEI' in s: return Cliente.RegimeTributario.MEI
    if 'SIMPLES' in s: return Cliente.RegimeTributario.SIMPLES
    if 'PRESUMIDO' in s: return Cliente.RegimeTributario.PRESUMIDO
    if 'REAL' in s: return Cliente.RegimeTributario.LUCRO_REAL
    if 'IMUNE' in s or 'ISENTA' in s: return Cliente.RegimeTributario.IMUNE
    return ''

def _cliente(nome, cnpj, regime='', codigo=''):
    nome = _txt(nome); cnpj = _digits(cnpj)
    if not nome or len(cnpj) != 14:
        return None
    if cnpj not in _CLIENTES_CACHE:
        # A planilha só pode apontar para clientes que já existem.
        # Não criar, excluir, renomear ou atualizar cadastros nesta rotina.
        _CLIENTES_CACHE[cnpj] = Cliente.objects.filter(cnpj=cnpj).first()
    return _CLIENTES_CACHE[cnpj]


def _controle(cliente, modulo, ano, mes, etapa, status, responsavel='', email='', imposto='', codigo='', regime='', origem='', obs=''):
    if not cliente or not mes or not (1 <= mes <= 12):
        return
    chave = (cliente.pk, modulo, int(ano), int(mes), str(etapa)[:100])
    if chave in _CONTROLES_PENDENTES:
        return
    texto_status = (_txt(status) or 'NÃO INFORMADO')[:80]
    concluido = texto_status.upper() in {
        'OK', 'ENVIADO', 'EMITIDO', 'LIQUIDADO', 'CONCLUÍDO', 'CONCLUIDO'
    }
    _CONTROLES_PENDENTES[chave] = ControleMensal(
        cliente=cliente, modulo=modulo, ano=ano, mes=mes, etapa=str(etapa)[:100],
        status=texto_status,
        responsavel=_txt(responsavel)[:150],
        email_destino=_txt(email)[:254],
        imposto=_txt(imposto)[:120],
        codigo_interno=_txt(codigo)[:40],
        regime_tributario=_txt(regime)[:80],
        origem_documento=_txt(origem)[:120],
        observacao=_txt(obs),
        concluido_em=timezone.now() if concluido else None,
    )


def _gravar_controles_pendentes():
    objetos = list(_CONTROLES_PENDENTES.values())
    for inicio in range(0, len(objetos), 500):
        ControleMensal.objects.bulk_create(
            objetos[inicio:inicio + 500], batch_size=500, ignore_conflicts=True
        )
    _CONTROLES_PENDENTES.clear()

def _find_header(ws, tokens, limit=12):
    for ridx, row in enumerate(ws.iter_rows(min_row=1, max_row=min(ws.max_row, limit), values_only=True), 1):
        vals = [_norm(v) for v in row]
        if all(any(t in v for v in vals) for t in tokens): return ridx, vals
    return None, []

def _monthly_rows(ws, ano, modulo, name_col, cnpj_col, regime_col=None, code_col=None, month_start=0, stage='GERAL', extra=None):
    header_row = None
    for i, row in enumerate(ws.iter_rows(min_row=1, max_row=min(ws.max_row, 15), values_only=True), 1):
        vals = [_norm(v) for v in row]
        if any('EMPRESA' in v for v in vals) and any('CNPJ' in v for v in vals):
            header_row = i; break
    if not header_row: return
    headers = list(next(ws.iter_rows(min_row=header_row, max_row=header_row, values_only=True)))
    for row in ws.iter_rows(min_row=header_row+1, values_only=True):
        nome = row[name_col] if name_col < len(row) else None
        cnpj = row[cnpj_col] if cnpj_col < len(row) else None
        if not _txt(nome) or not _digits(cnpj): continue
        regime = row[regime_col] if regime_col is not None and regime_col < len(row) else ''
        code = row[code_col] if code_col is not None and code_col < len(row) else ''
        cliente = _cliente(nome, cnpj, regime, code)
        if not cliente: continue
        for col in range(month_start, min(len(row), len(headers))):
            h = _norm(headers[col])
            mes = next((m for k,m in MESES.items() if k in h), None)
            if not mes: continue
            value = row[col]
            if value is None or not _txt(value): continue
            _controle(cliente, modulo, ano, mes, stage, value, codigo=code, regime=regime,
                      origem=(extra or {}).get('origem',''), imposto=(extra or {}).get('imposto',''))

@transaction.atomic
def importar_dados_operacionais(workbook, usuario=None):
    _CONTROLES_PENDENTES.clear()
    _CLIENTES_CACHE.clear()
    resumo = {'empresas': 0, 'controles': 0, 'parcelamentos': 0, 'declaracoes': 0, 'perfis': 0, 'grupos': 0, 'credenciais': 0}
    antes = Cliente.objects.count(); ctrl_antes = ControleMensal.objects.count()
    for sheet in workbook.worksheets:
        n = _norm(sheet.title)
        if n in ('EFD_2024','EFD_2026'):
            ano = 2024 if '2024' in n else 2026
            # A aba de 2026 contém dois blocos: EFD-Reinf e ISSQN.
            secao = 'EFD_REINF'
            for row in sheet.iter_rows(min_row=3, values_only=True):
                marcador = _norm(row[1] if len(row)>1 else '')
                if marcador == 'ISSQN':
                    secao = 'ISSQN'
                    continue
                if marcador in ('EMPRESA', 'CNPJ') or not _txt(row[1] if len(row)>1 else ''):
                    continue
                cliente = _cliente(row[1] if len(row)>1 else '', row[4] if len(row)>4 else None, row[3] if len(row)>3 else '')
                if cliente:
                    modulo = ControleMensal.Modulo.EFD_REINF if secao == 'EFD_REINF' else ControleMensal.Modulo.DAS
                    etapa = 'Situação da competência' if secao == 'EFD_REINF' else 'ISSQN'
                    for mes in range(1,13):
                        val = row[4+mes] if 4+mes < len(row) else None
                        if _txt(val): _controle(cliente, modulo, ano, mes, etapa, val, regime=row[3] if len(row)>3 else '', codigo=row[0] if row else '', origem=row[2] if len(row)>2 else '')
        elif n == 'DAS_2024':
            for row in sheet.iter_rows(min_row=4, values_only=True):
                if len(row)<4: continue
                cliente=_cliente(row[2],row[1],row[3],row[0])
                if not cliente: continue
                for mes in range(1,12):
                    col=4+mes
                    if col<len(row) and _txt(row[col]): _controle(cliente, ControleMensal.Modulo.DAS, 2024, mes, 'DAS / situação mensal', row[col], codigo=row[0], regime=row[3], origem=row[4] if len(row)>4 else '')
                for mes in range(1,12):
                    col=15+mes
                    if col<len(row) and _txt(row[col]): _controle(cliente, ControleMensal.Modulo.DAS, 2024, mes, 'DAS / situação complementar', row[col], codigo=row[0], regime=row[3])
        elif n == 'DAS_2026':
            # Blocos de competência da planilha: lançamento, guia, MIT/Reinf e envio.
            blocos=[(7,1,3),(11,2,4),(16,3,4),(21,4,4),(26,5,4),(33,7,4),(38,8,4),(43,9,4),(48,10,4),(53,11,4),(58,12,3)]
            for row in sheet.iter_rows(min_row=4, values_only=True):
                if len(row)<5: continue
                cliente=_cliente(row[0],row[2],row[4],row[1])
                if not cliente: continue
                for inicio,mes,quantidade in blocos:
                    etapas=['Lançamento XML','DAS/DARF','MIT e Reinf','Enviado ao cliente']
                    if quantidade == 3:
                        etapas=['Lançamento XML','DAS/DARF','Enviado ao cliente']
                    for desloc,etapa in enumerate(etapas[:quantidade]):
                        col=inicio+desloc
                        if col<len(row) and _txt(row[col]):
                            _controle(cliente, ControleMensal.Modulo.DAS, 2026, mes, etapa, row[col], codigo=row[1], regime=row[4], origem=row[5] if len(row)>5 else '')
        elif n == 'CONTABILIDADE':
            for row in sheet.iter_rows(min_row=2, values_only=True):
                if len(row)<3: continue
                cliente = _cliente(row[2], row[1], row[3] if len(row)>3 else '', row[0])
                if cliente:
                    for mes in range(1,13):
                        val = row[4+mes] if 4+mes<len(row) else None
                        if _txt(val): _controle(cliente, ControleMensal.Modulo.CONTABILIDADE, 2024, mes, 'Contabilidade mensal', val, codigo=row[0], regime=row[3] if len(row)>3 else '', origem=row[4] if len(row)>4 else '')
        elif n == 'CONTABILIDADE 2026':
            # Reproduz a ordem dos grupos e as colunas reais da planilha.
            grupo_pai = _txt(sheet.cell(1, 1).value)[:90]
            grupo_atual = grupo_pai
            ordem_contabilidade = 0
            colunas_mes = {1: 6, 2: 8, 3: 10, 4: 12, 5: 14, 6: 16, 7: 18, 8: 20, 9: 22, 10: 23, 11: 24, 12: 25}
            colunas_impostos = {2: 9, 3: 11, 4: 13, 5: 15, 6: 17, 7: 19, 8: 21}
            for row in sheet.iter_rows(min_row=3, values_only=True):
                nome = row[0] if row else None
                cnpj = row[2] if len(row) > 2 else None
                if _txt(nome) and not _digits(cnpj):
                    titulo_grupo = _txt(nome)[:180]
                    if 'GRUPO' in _norm(titulo_grupo):
                        grupo_pai = titulo_grupo[:90]
                        grupo_atual = titulo_grupo[:180]
                    else:
                        grupo_atual = (f'{grupo_pai} / {titulo_grupo}' if grupo_pai else titulo_grupo)[:180]
                    continue
                if len(row) < 4:
                    continue
                cliente = _cliente(nome, cnpj, row[3], row[1])
                if not cliente:
                    continue
                ordem_contabilidade += 1
                ContabilidadeOrdem.objects.update_or_create(
                    cliente=cliente,
                    defaults={'grupo_planilha': grupo_atual, 'ordem': ordem_contabilidade},
                )
                for mes, col in colunas_mes.items():
                    if col < len(row) and _txt(row[col]):
                        _controle(cliente, ControleMensal.Modulo.CONTABILIDADE, 2026, mes, 'Contabilidade mensal', row[col], codigo=row[1], regime=row[3])
                    col_imposto = colunas_impostos.get(mes)
                    if col_imposto is not None and col_imposto < len(row) and _txt(row[col_imposto]):
                        _controle(cliente, ControleMensal.Modulo.CONTABILIDADE, 2026, mes, 'Impostos pagos', row[col_imposto], codigo=row[1], regime=row[3])
        elif n == 'ARQUIVOS_':
            for row in sheet.iter_rows(min_row=2, values_only=True):
                if len(row)<3: continue
                cliente = _cliente(row[2], row[1], '', row[0])
                if cliente:
                    for mes in range(1,13):
                        col=4+mes
                        if col<len(row) and _txt(row[col]): _controle(cliente, ControleMensal.Modulo.ARQUIVOS, 2026, mes, 'Recebimento de documentos', row[col], responsavel=row[3] if len(row)>3 else '', email=row[4] if len(row)>4 else '', codigo=row[0], imposto=row[18] if len(row)>18 else '', obs='Status geral: '+_txt(row[17] if len(row)>17 else ''))
        elif n in ('MEI_2024','MEI_2026','MEI 2026'):
            ano=2024 if n=='MEI_2024' else 2026
            for row in sheet.iter_rows(min_row=2, values_only=True):
                if n=='MEI_2024': nome=row[2] if len(row)>2 else ''; cnpj=row[1] if len(row)>1 else None; start=3
            
                else: nome=row[0] if row else ''; cnpj=row[2] if len(row)>2 else None; start=4
                cliente=_cliente(nome,cnpj,'MEI',row[0] if n=='MEI_2024' else row[1])
                if cliente:
                    for mes in range(1,13):
                        col=start+mes-1
                        if col<len(row) and _txt(row[col]): _controle(cliente, ControleMensal.Modulo.MEI, ano, mes, 'Guia MEI', row[col], codigo=row[1] if len(row)>1 else '')
        elif n == 'SENHA PREFEITURA':
            # Duas listas paralelas: acessos de prefeitura (A:C) e Gov.br (F:H).
            # Senhas nunca são gravadas em texto puro; sem chave do cofre, ficam apenas no arquivo original criptografado.
            from django.conf import settings
            for row in sheet.iter_rows(min_row=2, values_only=True):
                blocos = [
                    ('Prefeitura', row[0] if len(row)>0 else '', row[1] if len(row)>1 else '', row[2] if len(row)>2 else ''),
                    ('Gov.br', row[5] if len(row)>5 else '', row[6] if len(row)>6 else '', row[7] if len(row)>7 else ''),
                ]
                for sistema, identificacao, login, senha in blocos:
                    def _cred_valor(valor):
                        if isinstance(valor, (int, float)) and float(valor).is_integer():
                            return str(int(valor))
                        return _txt(valor)
                    identificacao, login, senha = _cred_valor(identificacao), _cred_valor(login), _cred_valor(senha)
                    if isinstance(login, str) and login.upper() == 'CPF':
                        pass
                    elif login.isdigit() and len(login) <= 11:
                        login = login.zfill(11)
                    if not identificacao or not senha:
                        continue
                    credencial = CredencialAcesso.objects.filter(
                        sistema=sistema, identificacao=identificacao, usuario_login=login
                    ).first()
                    if credencial:
                        # Não substitui senha já protegida ou alterada pela equipe.
                        if not credencial.senha_cifrada and getattr(settings, 'GESTAO_CREDENTIALS_KEY', ''):
                            credencial.definir_senha(senha)
                            credencial.observacao = 'Importado da aba SENHA PREFEITURA; senha protegida após configuração do cofre.'
                            credencial.save(update_fields=['senha_cifrada', 'observacao', 'atualizado_em'])
                        continue
                    credencial = CredencialAcesso(
                        sistema=sistema, identificacao=identificacao,
                        usuario_login=login, ativo=True,
                        observacao='Importado da aba SENHA PREFEITURA. A senha só é armazenada criptografada.',
                    )
                    if getattr(settings, 'GESTAO_CREDENTIALS_KEY', ''):
                        credencial.definir_senha(senha)
                    else:
                        credencial.observacao += ' Configure GESTAO_CREDENTIALS_KEY e reimporte a planilha para proteger a senha.'
                    credencial.save()
        elif n == 'FATOR R - ANEXO IV':
            for row in sheet.iter_rows(min_row=2, values_only=True):
                if len(row)<5: continue
                cliente=_cliente(row[2],row[1],row[3],row[0])
                if cliente:
                    anexo=_norm(row[4])
                    anexo=anexo if anexo in ('III','IV','V') else 'NA'
                    PerfilTributario.objects.get_or_create(cliente=cliente,ano=2026,defaults={'acompanha_fator_r':True,'anexo':anexo,'observacao':'Importado da aba FATOR R - ANEXO IV.'})
        elif n == 'DIMOB E DMED':
            tipo=''
            for row in sheet.iter_rows(values_only=True):
                first=_norm(row[0] if row else '')
                if first in ('DIMOB','DMED'): tipo=first; continue
                if first=='CNPJ' or not tipo or len(row)<4: continue
                cliente=_cliente(row[1],row[0])
                if cliente:
                    DeclaracaoAnual.objects.get_or_create(cliente=cliente,tipo=tipo,ano=2026,defaults={'status':_txt(row[3]) or 'PENDENTE','protocolo':_txt(row[2])})
        elif n == 'GRUPO DE EMPRESA':
            # A aba mistura títulos, nomes de contato, códigos e CNPJs em colunas
            # paralelas sem uma relação inequívoca. Ela é preservada integralmente
            # no arquivo criptografado; os vínculos são criados no módulo Grupos.
            continue
        elif n.startswith('PARCELAMENTO') or n=='PARC.2024':
            ano=2026 if '2026' in n else 2025 if '2025' in n else 2024
            cliente_atual=None
            for row in sheet.iter_rows(min_row=2, values_only=True):
                if n=='PARCELAMENTO 2026':
                    nome=row[0] if len(row)>0 else ''; cnpj=row[2] if len(row)>2 else None
                    desc_cols=range(4,len(row),3)
                    status_cols=range(3,len(row),3)
                elif n=='PARCELAMENTO_2025':
                    nome=row[2] if len(row)>2 else ''; cnpj=row[1] if len(row)>1 else None
                    desc_cols=[3]; status_cols=[]
                else:
                    nome=row[1] if len(row)>1 else ''; cnpj=row[0] if len(row)>0 else None
                    desc_cols=[2]; status_cols=[]
                if len(_digits(cnpj))==14 and _txt(nome):
                    cliente_atual=_cliente(nome,cnpj)
                elif _txt(nome) and n != 'PARC.2024':
                    cliente_atual=None
                if not cliente_atual:
                    continue
                for col in desc_cols:
                    if col<len(row) and _txt(row[col]):
                        desc=_txt(row[col])
                        acordo,_=Parcelamento.objects.get_or_create(
                            cliente=cliente_atual, descricao=desc[:255],
                            defaults={'orgao':'Importado da planilha','ativo':True,
                                      'observacao':f'Importado da aba {sheet.title} ({ano}).'},
                        )
                        # Nos controles mensais de 2026, registra também a situação da guia
                        # sem presumir número de parcela, valor ou data de vencimento.
                        if n=='PARCELAMENTO 2026':
                            offset=col-1
                            status=_txt(row[offset]) if offset>=0 and offset<len(row) else ''
                            if status:
                                # Os meses são identificados pelo cabeçalho do bloco.
                                header=list(next(sheet.iter_rows(min_row=1,max_row=1,values_only=True)))
                                trecho=_norm(header[offset] if offset<len(header) else '')
                                mes=next((m for k,m in MESES.items() if k in trecho),None)
                                if not mes:
                                    mes=1 + max(0, (offset-3)//4)
                                _controle(cliente_atual, ControleMensal.Modulo.DAS, ano, min(mes,12),
                                          'Parcelamento: '+desc[:75], status, codigo='')
    _gravar_controles_pendentes()
    resumo['empresas']=Cliente.objects.count()-antes
    resumo['controles']=ControleMensal.objects.count()-ctrl_antes
    resumo['parcelamentos']=Parcelamento.objects.count()
    resumo['declaracoes']=DeclaracaoAnual.objects.count()
    resumo['perfis']=PerfilTributario.objects.count()
    resumo['grupos']=GrupoEmpresa.objects.count()
    return resumo
