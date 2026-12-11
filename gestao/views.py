from datetime import date
from io import BytesIO
import logging
import re
from django.contrib import messages
from django.conf import settings
from django.core.exceptions import ValidationError
from django.contrib.auth.decorators import user_passes_test
from django.db.models import Q, Count, OuterRef, Subquery
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from notas.models import Cliente
from notas.escopo_clientes import clientes_considerados
from .forms import (
    ClienteMEIForm, ControleMensalForm, ParcelamentoForm, ParcelaControleForm,
    DeclaracaoAnualForm, PerfilTributarioForm, GrupoEmpresaForm,
    MembroGrupoEmpresaForm, CredencialAcessoForm, GerarControlesForm, PlanilhaUploadForm,
)
from .models import (
    ControleMensal, Parcelamento, ParcelaControle, DeclaracaoAnual,
    PerfilTributario, GrupoEmpresa, MembroGrupoEmpresa, CredencialAcesso,
    HistoricoGestao, ImportacaoPlanilha, ContabilidadeOrdem,
)


def autorizado(user):
    return user.is_authenticated and user.is_active and user.is_staff

exigir_funcionario = user_passes_test(autorizado, login_url="/accounts/login/")


def registrar(request, modulo, acao, descricao, cliente=None):
    HistoricoGestao.objects.create(usuario=request.user, modulo=modulo, acao=acao, descricao=descricao, cliente=cliente)


@exigir_funcionario
def painel(request):
    ano = int(request.GET.get("ano", timezone.localdate().year))
    contexto = {
        "ano": ano,
        "total_empresas": clientes_considerados().filter(ativo=True).count(),
        "controles_pendentes": ControleMensal.objects.filter(ano=ano).exclude(status__in=["OK", "ENVIADO", "EMITIDO", "LIQUIDADO", "CONCLUÍDO", "CONCLUIDO"]).count(),
        "controles_total": ControleMensal.objects.filter(ano=ano).count(),
        "parcelamentos_ativos": Parcelamento.objects.filter(ativo=True).count(),
        "declaracoes_pendentes": DeclaracaoAnual.objects.filter(ano=ano).exclude(status__in=["OK", "ENTREGUE", "TRANSMITIDA", "CONCLUÍDO", "CONCLUIDO"]).count(),
        "ultimas_alteracoes": HistoricoGestao.objects.select_related("usuario", "cliente")[:12],
    }
    return render(request, "gestao/painel.html", contexto)


@exigir_funcionario
def controles_mensais(request):
    qs = ControleMensal.objects.select_related("cliente", "atualizado_por")
    modulo = request.GET.get("modulo", "")
    ano = request.GET.get("ano", str(timezone.localdate().year))
    mes = request.GET.get("mes", "")
    status = request.GET.get("status", "")
    q = request.GET.get("q", "").strip()
    if modulo: qs = qs.filter(modulo=modulo)
    if ano.isdigit(): qs = qs.filter(ano=int(ano))
    if mes.isdigit(): qs = qs.filter(mes=int(mes))
    if status: qs = qs.filter(status__icontains=status)
    if q: qs = qs.filter(Q(cliente__razao_social__icontains=q) | Q(cliente__cnpj__icontains=q) | Q(etapa__icontains=q) | Q(observacao__icontains=q))
    return render(request, "gestao/controles.html", {"controles": qs[:500], "modulos": ControleMensal.Modulo.choices, "filtros": {"modulo": modulo, "ano": ano, "mes": mes, "status": status, "q": q}, "total": qs.count()})


@exigir_funcionario
def criar_controle(request):
    form = ControleMensalForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False); obj.atualizado_por = request.user; obj.save()
        registrar(request, "CONTROLES", "CRIADO", f"{obj.get_modulo_display()} — {obj.etapa} — {obj.mes:02d}/{obj.ano}: {obj.status}", obj.cliente)
        messages.success(request, "Controle mensal salvo.")
        return redirect("gestao:controles")
    return render(request, "gestao/form.html", {"form": form, "titulo": "Novo controle mensal", "voltar": "gestao:controles"})


@exigir_funcionario
def gerar_controles(request):
    form = GerarControlesForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        dados = form.cleaned_data
        if dados["mes_inicio"] > dados["mes_fim"]:
            form.add_error("mes_fim", "O mês final precisa ser igual ou posterior ao mês inicial.")
        else:
            modulo = dados["modulo"]
            padroes = {
                "CONTABILIDADE": ["Contabilidade mensal", "Impostos pagos"],
                "DAS": ["Lançamento XML", "DAS/DARF", "MIT e Reinf", "Enviado ao cliente"],
                "EFD_REINF": ["Situação da competência"],
                "MEI": ["Guia MEI", "Envio ao cliente"],
                "ARQUIVOS": ["Recebimento de documentos", "Status", "Imposto"],
            }
            etapas = [x.strip() for x in dados["etapas"].splitlines() if x.strip()] or padroes[modulo]
            empresas = dados["empresas"]
            if not empresas:
                empresas = clientes_considerados().filter(ativo=True)
                if modulo == "MEI":
                    empresas = empresas.filter(regime_tributario=Cliente.RegimeTributario.MEI)
                elif modulo in {"DAS", "EFD_REINF"}:
                    empresas = empresas.exclude(regime_tributario=Cliente.RegimeTributario.MEI)
            criados = 0
            with transaction.atomic():
                for cliente in empresas:
                    for mes in range(dados["mes_inicio"], dados["mes_fim"] + 1):
                        for etapa in etapas:
                            _, created = ControleMensal.objects.get_or_create(
                                cliente=cliente, modulo=modulo, ano=dados["ano"], mes=mes, etapa=etapa,
                                defaults={"status": "PENDENTE", "atualizado_por": request.user},
                            )
                            if created:
                                criados += 1
            registrar(request, "CONTROLES", "GERAÇÃO EM LOTE", f"{criados} controles criados para {len(etapas)} etapa(s), {dados['mes_inicio']:02d}-{dados['mes_fim']:02d}/{dados['ano']} — {modulo}.")
            messages.success(request, f"Geração concluída: {criados} controles novos. Registros já existentes foram preservados.")
            return redirect("gestao:controles")
    return render(request, "gestao/gerar_controles.html", {"form": form})


@exigir_funcionario
def editar_controle(request, pk):
    obj = get_object_or_404(ControleMensal, pk=pk)
    form = ControleMensalForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False); obj.atualizado_por = request.user; obj.save()
        registrar(request, "CONTROLES", "ATUALIZADO", f"{obj.get_modulo_display()} — {obj.etapa} — {obj.mes:02d}/{obj.ano}: {obj.status}", obj.cliente)
        messages.success(request, "Controle atualizado.")
        return redirect("gestao:controles")
    return render(request, "gestao/form.html", {"form": form, "titulo": "Editar controle mensal", "voltar": "gestao:controles"})


@exigir_funcionario
def lista_parcelamentos(request):
    qs = Parcelamento.objects.select_related("cliente").annotate(total_parcelas_registradas=Count("parcelas"))
    q = request.GET.get("q", "").strip()
    if q: qs = qs.filter(Q(cliente__razao_social__icontains=q) | Q(descricao__icontains=q) | Q(identificador__icontains=q))
    return render(request, "gestao/parcelamentos.html", {"itens": qs, "q": q})


@exigir_funcionario
def criar_parcelamento(request):
    form = ParcelamentoForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        obj = form.save(); registrar(request, "PARCELAMENTOS", "CRIADO", obj.descricao, obj.cliente)
        messages.success(request, "Parcelamento cadastrado.")
        return redirect("gestao:parcelamentos")
    return render(request, "gestao/form.html", {"form": form, "titulo": "Novo parcelamento", "voltar": "gestao:parcelamentos"})


@exigir_funcionario
def detalhe_parcelamento(request, pk):
    obj = get_object_or_404(Parcelamento.objects.select_related("cliente"), pk=pk)
    form = ParcelaControleForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        parcela = form.save(commit=False); parcela.parcelamento = obj; parcela.atualizado_por = request.user; parcela.save()
        registrar(request, "PARCELAMENTOS", "PARCELA REGISTRADA", f"Parcela {parcela.numero} — {parcela.status}", obj.cliente)
        messages.success(request, "Parcela registrada.")
        return redirect("gestao:parcelamento_detalhe", pk=obj.pk)
    return render(request, "gestao/parcelamento_detalhe.html", {"item": obj, "parcelas": obj.parcelas.all(), "form": form})


@exigir_funcionario
def lista_declaracoes(request):
    qs = DeclaracaoAnual.objects.select_related("cliente")
    ano = request.GET.get("ano", "")
    tipo = request.GET.get("tipo", "")
    if ano.isdigit(): qs = qs.filter(ano=int(ano))
    if tipo: qs = qs.filter(tipo=tipo)
    return render(request, "gestao/declaracoes.html", {"itens": qs, "ano": ano, "tipo": tipo, "tipos": DeclaracaoAnual.Tipo.choices})


@exigir_funcionario
def criar_declaracao(request):
    form = DeclaracaoAnualForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False); obj.atualizado_por = request.user; obj.save()
        registrar(request, "DECLARACOES", "CRIADA", f"{obj.get_tipo_display()} {obj.ano}: {obj.status}", obj.cliente)
        messages.success(request, "Declaração cadastrada.")
        return redirect("gestao:declaracoes")
    return render(request, "gestao/form.html", {"form": form, "titulo": "Nova declaração anual", "voltar": "gestao:declaracoes"})


@exigir_funcionario
def lista_tributacao(request):
    qs = PerfilTributario.objects.select_related("cliente")
    ano = request.GET.get("ano", "")
    if ano.isdigit(): qs = qs.filter(ano=int(ano))
    return render(request, "gestao/tributacao.html", {"itens": qs, "ano": ano})


@exigir_funcionario
def criar_tributacao(request):
    form = PerfilTributarioForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False); obj.atualizado_por = request.user; obj.save()
        registrar(request, "TRIBUTACAO", "CRIADO", f"{obj.get_anexo_display()} — Fator R: {obj.percentual_fator_r or 'não informado'}", obj.cliente)
        messages.success(request, "Perfil tributário salvo.")
        return redirect("gestao:tributacao")
    return render(request, "gestao/form.html", {"form": form, "titulo": "Novo perfil tributário", "voltar": "gestao:tributacao"})


@exigir_funcionario
def lista_grupos(request):
    return render(request, "gestao/grupos.html", {"grupos": GrupoEmpresa.objects.prefetch_related("membros__cliente")})


@exigir_funcionario
def criar_grupo(request):
    form = GrupoEmpresaForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        obj = form.save(); registrar(request, "GRUPOS", "CRIADO", obj.nome)
        messages.success(request, "Grupo empresarial criado. Agora adicione as empresas.")
        return redirect("gestao:grupo_detalhe", pk=obj.pk)
    return render(request, "gestao/form.html", {"form": form, "titulo": "Novo grupo empresarial", "voltar": "gestao:grupos"})


@exigir_funcionario
def detalhe_grupo(request, pk):
    grupo = get_object_or_404(GrupoEmpresa, pk=pk)
    form = MembroGrupoEmpresaForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        membro = form.save(commit=False); membro.grupo = grupo; membro.save()
        registrar(request, "GRUPOS", "EMPRESA VINCULADA", f"{membro.cliente.razao_social} vinculada a {grupo.nome}", membro.cliente)
        messages.success(request, "Empresa vinculada ao grupo.")
        return redirect("gestao:grupo_detalhe", pk=grupo.pk)
    return render(request, "gestao/grupo_detalhe.html", {"grupo": grupo, "membros": grupo.membros.select_related("cliente"), "form": form})


def _recuperar_credenciais_arquivo():
    """Importa os dois blocos de senhas da planilha diretamente para o cofre cifrado."""
    marcador = "[SENHAS_PLANILHA_IMPORTADAS_V1]"
    registro = ImportacaoPlanilha.objects.order_by("-data_importacao").first()
    if not registro or marcador in (registro.observacao_interna or ""):
        return
    try:
        from openpyxl import load_workbook
        from .services.criptografia import descriptografar_planilha
        arquivo = descriptografar_planilha(registro.arquivo_original_criptografado)
        workbook = load_workbook(BytesIO(arquivo), read_only=True, data_only=True)
        try:
            sheet = next((ws for ws in workbook.worksheets if ws.title.strip().upper() == "SENHA PREFEITURA"), None)
            if sheet is None:
                return
            chave_disponivel = bool(getattr(settings, "GESTAO_CREDENTIALS_KEY", ""))
            for row in sheet.iter_rows(min_row=2, values_only=True):
                blocos = [
                    ("Prefeitura", row[0] if len(row)>0 else "", row[1] if len(row)>1 else "", row[2] if len(row)>2 else ""),
                    ("Gov.br", row[5] if len(row)>5 else "", row[6] if len(row)>6 else "", row[7] if len(row)>7 else ""),
                ]
                for sistema, identificacao, login, senha in blocos:
                    def normalizar(valor):
                        if valor is None:
                            return ""
                        if isinstance(valor, (int, float)) and float(valor).is_integer():
                            return str(int(valor))
                        return str(valor).strip()
                    identificacao, login, senha = normalizar(identificacao), normalizar(login), normalizar(senha)
                    if login.isdigit() and len(login) <= 11:
                        login = login.zfill(11)
                    if not identificacao or not senha:
                        continue
                    credencial = CredencialAcesso.objects.filter(sistema=sistema, identificacao=identificacao, usuario_login=login).first()
                    if credencial and credencial.senha_cifrada:
                        continue
                    if not credencial:
                        credencial = CredencialAcesso(sistema=sistema, identificacao=identificacao, usuario_login=login, ativo=True)
                    if chave_disponivel:
                        credencial.definir_senha(senha)
                        credencial.observacao = "Importado da aba SENHA PREFEITURA; senha armazenada criptografada."
                        credencial.save()
                    elif not credencial.pk:
                        credencial.observacao = "Importado da planilha. Configure GESTAO_CREDENTIALS_KEY para proteger a senha antes de utilizá-la."
                        credencial.save()
            if chave_disponivel:
                registro.observacao_interna = (registro.observacao_interna or "") + "\n" + marcador
                registro.save(update_fields=["observacao_interna"])
        finally:
            workbook.close()
    except Exception:
        logging.getLogger(__name__).exception("Falha ao importar as credenciais da planilha para o cofre")


@exigir_funcionario
def lista_credenciais(request):
    _recuperar_credenciais_arquivo()
    itens = CredencialAcesso.objects.select_related("cliente")
    return render(request, "gestao/credenciais.html", {"itens": itens, "cofre_configurado": bool(getattr(settings, 'GESTAO_CREDENTIALS_KEY', ''))})


@exigir_funcionario
def criar_credencial(request):
    form = CredencialAcessoForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            obj = form.save(usuario=request.user)
        except Exception as exc:
            form.add_error(None, str(exc))
        else:
            registrar(request, "CREDENCIAIS", "CREDENCIAL CADASTRADA", f"Acesso cadastrado para {obj.sistema}", obj.cliente)
            messages.success(request, "Credencial cadastrada com senha criptografada.")
            return redirect("gestao:credenciais")
    return render(request, "gestao/form.html", {"form": form, "titulo": "Nova credencial protegida", "voltar": "gestao:credenciais", "aviso": "A senha é criptografada antes de ser gravada. A chave deve permanecer privada no Render."})


@exigir_funcionario
def revelar_credencial(request, pk):
    if request.method != "POST":
        return redirect("gestao:credenciais")
    item = get_object_or_404(CredencialAcesso, pk=pk, ativo=True)
    try:
        senha = item.revelar_senha()
    except Exception as exc:
        messages.error(request, str(exc))
        return redirect("gestao:credenciais")
    registrar(request, "CREDENCIAIS", "SENHA REVELADA", f"A senha da credencial {item.sistema} foi visualizada.", item.cliente)
    return render(request, "gestao/credencial_revelada.html", {"item": item, "senha": senha})


@exigir_funcionario
def historico(request):
    qs = HistoricoGestao.objects.select_related("usuario", "cliente")
    return render(request, "gestao/historico.html", {"itens": qs[:300]})


def _recuperar_grupos_contabilidade_arquivo():
    """Alinha uma única vez os controles importados à aba arquivada, preservando edições manuais."""
    marcador = "[CONTABILIDADE_2026_ALINHADA_PLANILHA_V1]"
    registro = ImportacaoPlanilha.objects.order_by("-data_importacao").first()
    if not registro or marcador in (registro.observacao_interna or ""):
        return
    try:
        from openpyxl import load_workbook
        from .services.criptografia import descriptografar_planilha
        arquivo = descriptografar_planilha(registro.arquivo_original_criptografado)
        workbook = load_workbook(BytesIO(arquivo), read_only=True, data_only=True)
        try:
            sheet = next((ws for ws in workbook.worksheets if ws.title.strip().upper() == "CONTABILIDADE 2026"), None)
            if sheet is None:
                return
            def texto_planilha(valor):
                if valor is None:
                    return ""
                if isinstance(valor, (int, float)) and float(valor).is_integer():
                    return str(int(valor))
                return str(valor).strip()
            grupo_pai = texto_planilha(sheet.cell(1, 1).value)[:90]
            grupo_atual = grupo_pai
            ordem = 0
            esperados = {}
            linhas_ordem = []
            colunas_mes = {1: 6, 2: 8, 3: 10, 4: 12, 5: 14, 6: 16, 7: 18, 8: 20, 9: 22, 10: 23, 11: 24, 12: 25}
            colunas_impostos = {2: 9, 3: 11, 4: 13, 5: 15, 6: 17, 7: 19, 8: 21}
            for row in sheet.iter_rows(min_row=3, values_only=True):
                nome = row[0] if row else None
                cnpj_valor = row[2] if len(row) > 2 else None
                if nome and not cnpj_valor:
                    titulo_grupo = str(nome).strip()[:180]
                    if "GRUPO" in titulo_grupo.upper():
                        grupo_pai = titulo_grupo[:90]
                        grupo_atual = titulo_grupo
                    else:
                        grupo_atual = (f"{grupo_pai} / {titulo_grupo}" if grupo_pai else titulo_grupo)[:180]
                    continue
                if not nome or cnpj_valor is None:
                    continue
                if isinstance(cnpj_valor, (int, float)):
                    cnpj = str(int(cnpj_valor)).zfill(14)
                else:
                    cnpj = re.sub(r"\D", "", str(cnpj_valor)).zfill(14)
                if len(cnpj) != 14:
                    continue
                cliente = Cliente.objects.filter(cnpj=cnpj).first()
                if not cliente:
                    continue
                ordem += 1
                linhas_ordem.append((cliente, grupo_atual, ordem))
                for mes, coluna in colunas_mes.items():
                    valor = row[coluna] if coluna < len(row) else None
                    if valor is not None and str(valor).strip():
                        esperados[(cliente.pk, mes, "Contabilidade mensal")] = (texto_planilha(valor)[:80], texto_planilha(row[1])[:40], texto_planilha(row[3])[:80])
                    coluna_imposto = colunas_impostos.get(mes)
                    if coluna_imposto is not None and coluna_imposto < len(row):
                        valor_imposto = row[coluna_imposto]
                        if valor_imposto is not None and str(valor_imposto).strip():
                            esperados[(cliente.pk, mes, "Impostos pagos")] = (texto_planilha(valor_imposto)[:80], texto_planilha(row[1])[:40], texto_planilha(row[3])[:80])
            with transaction.atomic():
                for cliente, grupo, posicao in linhas_ordem:
                    ContabilidadeOrdem.objects.update_or_create(cliente=cliente, defaults={"grupo_planilha": grupo, "ordem": posicao})
                existentes = ControleMensal.objects.filter(
                    modulo=ControleMensal.Modulo.CONTABILIDADE, ano=2026,
                    etapa__in=["Contabilidade mensal", "Impostos pagos"],
                )
                mapa = {(item.cliente_id, item.mes, item.etapa): item for item in existentes}
                novos, atualizar = [], []
                ids_preservar = []
                for chave, dados in esperados.items():
                    cliente_id, mes, etapa = chave
                    status, codigo, regime = dados
                    item = mapa.get(chave)
                    if item is None:
                        novos.append(ControleMensal(
                            cliente_id=cliente_id, modulo=ControleMensal.Modulo.CONTABILIDADE,
                            ano=2026, mes=mes, etapa=etapa, status=status,
                            codigo_interno=codigo, regime_tributario=regime,
                        ))
                    else:
                        ids_preservar.append(item.pk)
                        if item.atualizado_por_id is None:
                            item.status = status
                            item.codigo_interno = codigo
                            item.regime_tributario = regime
                            item.concluido_em = timezone.now() if status.upper() in {"OK", "ENVIADO", "EMITIDO", "LIQUIDADO", "CONCLUÍDO", "CONCLUIDO"} else None
                            item.atualizado_em = timezone.now()
                            atualizar.append(item)
                if novos:
                    ControleMensal.objects.bulk_create(novos, batch_size=500, ignore_conflicts=True)
                if atualizar:
                    ControleMensal.objects.bulk_update(atualizar, ["status", "codigo_interno", "regime_tributario", "concluido_em", "atualizado_em"], batch_size=500)
                ids_obsoletos = [item.pk for chave, item in mapa.items() if chave not in esperados and item.atualizado_por_id is None]
                if ids_obsoletos:
                    ControleMensal.objects.filter(pk__in=ids_obsoletos).delete()
                registro.observacao_interna = (registro.observacao_interna or "") + "\n" + marcador
                registro.save(update_fields=["observacao_interna"])
        finally:
            workbook.close()
    except Exception:
        logging.getLogger(__name__).exception("Falha ao alinhar Contabilidade 2026 com a planilha arquivada")


@exigir_funcionario
def contabilidade_planilha(request):
    """Visão em grade da aba CONTABILIDADE 2026, preservando grupos e etapas."""
    ano = 2026
    _recuperar_grupos_contabilidade_arquivo()
    q = request.GET.get("q", "").strip()
    base = ControleMensal.objects.filter(
        modulo=ControleMensal.Modulo.CONTABILIDADE, ano=ano
    ).select_related("cliente")
    if q:
        base = base.filter(
            Q(cliente__razao_social__icontains=q)
            | Q(cliente__cnpj__icontains=q)
            | Q(codigo_interno__icontains=q)
        )
    controles = {}
    referencias = {}
    for item in base:
        controles[(item.cliente_id, item.mes, item.etapa)] = item
        referencias.setdefault(item.cliente_id, item)
    ordenacoes = ContabilidadeOrdem.objects.select_related("cliente").order_by("ordem", "cliente__razao_social")
    if q:
        ordenacoes = ordenacoes.filter(
            Q(cliente__razao_social__icontains=q)
            | Q(cliente__cnpj__icontains=q)
        )
    linhas = []
    ids = set()
    for ordem in ordenacoes:
        cliente = ordem.cliente
        ids.add(cliente.pk)
        meses = []
        for mes in range(1, 13):
            meses.append({
                "numero": mes,
                "nome": ["JAN", "FEV", "MAR", "ABR", "MAI", "JUN", "JUL", "AGO", "SET", "OUT", "NOV", "DEZ"][mes-1],
                "contabilidade": controles.get((cliente.pk, mes, "Contabilidade mensal")),
                "impostos": controles.get((cliente.pk, mes, "Impostos pagos")) if mes in {2,3,4,5,6,7,8} else None,
            })
        referencia = referencias.get(cliente.pk)
        linhas.append({"cliente": cliente, "codigo": referencia.codigo_interno if referencia else "", "regime": referencia.regime_tributario if referencia else "", "grupo": ordem.grupo_planilha or "SEM GRUPO", "ordem": ordem.ordem, "meses": meses})
    # Compatibilidade com registros anteriores à gravação da ordem da planilha.
    sem_ordem = base.exclude(cliente_id__in=ids).values_list("cliente_id", flat=True).distinct()
    for cliente_id in sem_ordem:
        cliente = Cliente.objects.filter(pk=cliente_id).first()
        if not cliente:
            continue
        meses = []
        for mes in range(1, 13):
            meses.append({
                "numero": mes,
                "nome": ["JAN", "FEV", "MAR", "ABR", "MAI", "JUN", "JUL", "AGO", "SET", "OUT", "NOV", "DEZ"][mes-1],
                "contabilidade": controles.get((cliente_id, mes, "Contabilidade mensal")),
                "impostos": controles.get((cliente_id, mes, "Impostos pagos")) if mes in {2,3,4,5,6,7,8} else None,
            })
        referencia = referencias.get(cliente.pk)
        linhas.append({"cliente": cliente, "codigo": referencia.codigo_interno if referencia else "", "regime": referencia.regime_tributario if referencia else "", "grupo": "SEM GRUPO INFORMADO", "ordem": 999999, "meses": meses})
    grupos = []
    for linha in linhas:
        if not grupos or grupos[-1]["nome"] != linha["grupo"]:
            grupos.append({"nome": linha["grupo"], "linhas": []})
        grupos[-1]["linhas"].append(linha)
    return render(request, "gestao/contabilidade_planilha.html", {
        "grupos": grupos, "q": q, "ano": ano,
        "total_empresas": sum(len(g["linhas"]) for g in grupos),
    })


def _recuperar_codigos_mei_arquivo():
    marcador = "[MEI_2026_CODIGOS_ALINHADOS_V1]"
    registro = ImportacaoPlanilha.objects.order_by("-data_importacao").first()
    if not registro or marcador in (registro.observacao_interna or ""):
        return
    try:
        from openpyxl import load_workbook
        from .services.criptografia import descriptografar_planilha
        workbook = load_workbook(BytesIO(descriptografar_planilha(registro.arquivo_original_criptografado)), read_only=True, data_only=True)
        try:
            sheet = next((ws for ws in workbook.worksheets if ws.title.strip().upper() == "MEI 2026"), None)
            if sheet is None:
                return
            codigos = {}
            for row in sheet.iter_rows(min_row=2, values_only=True):
                if len(row) < 3 or row[2] is None:
                    continue
                if isinstance(row[2], (int, float)):
                    cnpj = str(int(row[2])).zfill(14)
                else:
                    cnpj = re.sub(r"\D", "", str(row[2])).zfill(14)
                if len(cnpj) == 14:
                    codigo = row[1]
                    if isinstance(codigo, (int, float)) and float(codigo).is_integer():
                        codigo = str(int(codigo))
                    codigos[cnpj] = str(codigo or "").strip()[:40]
            with transaction.atomic():
                atualizar = []
                for item in ControleMensal.objects.filter(modulo=ControleMensal.Modulo.MEI, ano=2026, etapa="Guia MEI", atualizado_por__isnull=True).select_related("cliente"):
                    codigo = codigos.get(item.cliente.cnpj)
                    if codigo and not item.codigo_interno:
                        item.codigo_interno = codigo
                        atualizar.append(item)
                if atualizar:
                    ControleMensal.objects.bulk_update(atualizar, ["codigo_interno"], batch_size=500)
                registro.observacao_interna = (registro.observacao_interna or "") + "\n" + marcador
                registro.save(update_fields=["observacao_interna"])
        finally:
            workbook.close()
    except Exception:
        logging.getLogger(__name__).exception("Falha ao recuperar os códigos da aba MEI 2026")



@exigir_funcionario
def mei_planilha(request):
    # A tela consulta somente uma competência. Não cria registros em massa
    # nem abre/descriptografa a planilha durante a navegação.
    hoje = timezone.localdate()
    try:
        ano = int(request.GET.get("ano", 2026))
        if ano < 2000 or ano > 2100:
            raise ValueError
    except (TypeError, ValueError):
        ano = 2026
    try:
        mes = int(request.GET.get("mes", hoje.month))
        if mes not in range(1, 13):
            raise ValueError
    except (TypeError, ValueError):
        mes = hoje.month

    situacao = request.GET.get("situacao", "ativas").strip().lower()
    if situacao not in {"ativas", "inativas", "todas"}:
        situacao = "ativas"
    q = request.GET.get("q", "").strip()

    codigo_subquery = ControleMensal.objects.filter(
        cliente_id=OuterRef("pk"),
        modulo=ControleMensal.Modulo.MEI,
        etapa="Guia MEI",
    ).exclude(codigo_interno="").order_by("-ano", "-mes").values("codigo_interno")[:1]

    # Inclui MEIs cadastrados como tal e também clientes que possuem histórico
    # importado no módulo MEI, mesmo que hoje constem como "Não optante" ou
    # tenham outro regime cadastrado. O histórico da planilha não é descartado.
    clientes_qs = Cliente.objects.filter(
        Q(regime_tributario=Cliente.RegimeTributario.MEI)
        | Q(controles_gestao__modulo=ControleMensal.Modulo.MEI)
    ).annotate(codigo_mei=Subquery(codigo_subquery)).distinct().order_by("razao_social")
    if situacao == "ativas":
        clientes_qs = clientes_qs.filter(ativo=True)
    elif situacao == "inativas":
        clientes_qs = clientes_qs.filter(ativo=False)
    if q:
        clientes_qs = clientes_qs.filter(
            Q(razao_social__icontains=q) | Q(cnpj__icontains=q)
        )

    clientes = list(clientes_qs)
    cliente_ids = [cliente.pk for cliente in clientes]
    controles = ControleMensal.objects.filter(
        modulo=ControleMensal.Modulo.MEI,
        ano=ano,
        mes=mes,
        etapa="Guia MEI",
        cliente_id__in=cliente_ids,
    ).select_related("cliente") if cliente_ids else ControleMensal.objects.none()
    mapa = {item.cliente_id: item for item in controles}

    nomes_meses = [
        "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
        "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro",
    ]
    linhas = []
    for cliente in clientes:
        controle = mapa.get(cliente.pk)
        status_original = (controle.status or "").strip() if controle else "Não enviado"
        status = status_original.upper()
        linhas.append({
            "cliente": cliente,
            "codigo": cliente.codigo_mei or "",
            "controle": controle,
            "status_atual": status_original,
            "nao_optante": status in {"NÃO OPTANTE", "NAO OPTANTE"},
            "enviado": status in {"ENVIADO", "ENVIADO AO CLIENTE", "SIM", "OK"},
        })

    anos = list(ControleMensal.objects.filter(
        modulo=ControleMensal.Modulo.MEI, etapa="Guia MEI"
    ).values_list("ano", flat=True).distinct())
    anos = sorted(set(anos + [2026, hoje.year, ano]), reverse=True)
    return render(request, "gestao/mei_planilha.html", {
        "linhas": linhas,
        "q": q,
        "total_empresas": len(linhas),
        "ano": ano,
        "mes": mes,
        "nome_mes": nomes_meses[mes - 1],
        "meses_disponiveis": list(enumerate(nomes_meses, 1)),
        "anos_disponiveis": anos,
        "situacao": situacao,
    })


@exigir_funcionario
def criar_cliente_mei(request):
    form = ClienteMEIForm(request.POST or None, initial={"regime_tributario": Cliente.RegimeTributario.MEI})
    if request.method == "POST" and form.is_valid():
        try:
            ano = int(request.POST.get("ano", 2026))
            if ano < 2000 or ano > 2100:
                raise ValueError
        except (TypeError, ValueError):
            ano = 2026
        with transaction.atomic():
            cliente = form.save(commit=False)
            cliente.regime_tributario = Cliente.RegimeTributario.MEI
            cliente.status_procuracao = Cliente.StatusProcuracao.NAO_CONSULTADA
            cliente.save()
            registrar(request, "MEI", "CLIENTE CADASTRADO", "Cliente MEI incluído no controle de envio do DAS.", cliente)
        messages.success(request, "Cliente MEI cadastrado. As competências serão criadas individualmente conforme forem atualizadas. A procuração permanece aguardando verificação.")
        return redirect(f"{reverse('gestao:mei')}?ano={ano}&mes={request.POST.get('mes', request.GET.get('mes', timezone.localdate().month))}&situacao={request.POST.get('situacao', request.GET.get('situacao', 'ativas'))}")
    try:
        ano_atual = int(request.GET.get("ano", 2026))
    except (TypeError, ValueError):
        ano_atual = 2026
    try:
        mes_atual = int(request.GET.get("mes", timezone.localdate().month))
        if mes_atual not in range(1, 13):
            raise ValueError
    except (TypeError, ValueError):
        mes_atual = timezone.localdate().month
    situacao_atual = request.GET.get("situacao", "ativas")
    return render(request, "gestao/form.html", {
        "form": form, "titulo": "Novo cliente MEI", "voltar": "gestao:mei",
        "ano": ano_atual, "mes": mes_atual, "situacao": situacao_atual,
    })


@exigir_funcionario
def editar_cliente_mei(request, pk):
    cliente = get_object_or_404(Cliente.objects.filter(Q(regime_tributario=Cliente.RegimeTributario.MEI) | Q(controles_gestao__modulo=ControleMensal.Modulo.MEI)).distinct(), pk=pk)
    form = ClienteMEIForm(request.POST or None, instance=cliente)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.save()
        registrar(request, "MEI", "CADASTRO ATUALIZADO", "Dados cadastrais do cliente MEI atualizados.", obj)
        messages.success(request, "Cadastro do cliente MEI atualizado.")
        try:
            ano = int(request.POST.get("ano", 2026))
        except (TypeError, ValueError):
            ano = 2026
        mes_retorno = request.POST.get("mes", request.GET.get("mes", timezone.localdate().month))
        situacao_retorno = request.POST.get("situacao", request.GET.get("situacao", "ativas"))
        return redirect(f"{reverse('gestao:mei')}?ano={ano}&mes={mes_retorno}&situacao={situacao_retorno}")
    try:
        ano_atual = int(request.GET.get("ano", 2026))
    except (TypeError, ValueError):
        ano_atual = 2026
    try:
        mes_atual = int(request.GET.get("mes", timezone.localdate().month))
        if mes_atual not in range(1, 13):
            raise ValueError
    except (TypeError, ValueError):
        mes_atual = timezone.localdate().month
    situacao_atual = request.GET.get("situacao", "ativas")
    return render(request, "gestao/form.html", {
        "form": form, "titulo": "Editar cliente MEI", "voltar": "gestao:mei",
        "ano": ano_atual, "mes": mes_atual, "situacao": situacao_atual,
    })


@exigir_funcionario
def atualizar_mei_celula(request):
    if request.method != "POST":
        return redirect("gestao:mei")
    cliente = get_object_or_404(Cliente.objects.filter(Q(regime_tributario=Cliente.RegimeTributario.MEI) | Q(controles_gestao__modulo=ControleMensal.Modulo.MEI)).distinct(), pk=request.POST.get("cliente_id"))
    try:
        mes = int(request.POST.get("mes", ""))
        ano = int(request.POST.get("ano", "2026"))
    except (TypeError, ValueError):
        mes, ano = 0, 2026
    status = request.POST.get("status", "").strip()
    if mes not in range(1, 13) or ano < 2000 or ano > 2100 or status not in {"Enviado", "Não enviado", "Não optante", "NAO OPTANTE", "NÃO OPTANTE"}:
        messages.error(request, "Competência ou status inválido.")
        return redirect(f"{reverse('gestao:mei')}?ano={ano}&mes={mes}&situacao={request.POST.get('situacao', 'ativas')}")
    item, _ = ControleMensal.objects.get_or_create(
        cliente=cliente, modulo=ControleMensal.Modulo.MEI, ano=ano,
        mes=mes, etapa="Guia MEI", defaults={"status": "Não enviado", "atualizado_por": request.user},
    )
    item.status = status
    item.atualizado_por = request.user
    item.save(update_fields=["status", "concluido_em", "atualizado_por", "atualizado_em"])
    registrar(request, "MEI", "STATUS ALTERADO", f"Guia MEI: {status} — {mes:02d}/{ano}", cliente)
    messages.success(request, "Status do envio atualizado.")
    return redirect(f"{reverse('gestao:mei')}?ano={ano}&mes={mes}&situacao={request.POST.get('situacao', 'ativas')}")


@exigir_funcionario
def atualizar_contabilidade_celula(request):
    if request.method != "POST":
        return redirect("gestao:contabilidade")
    cliente = get_object_or_404(Cliente, pk=request.POST.get("cliente_id"))
    try:
        mes = int(request.POST.get("mes", ""))
    except (TypeError, ValueError):
        mes = 0
    etapa = request.POST.get("etapa", "")
    status = request.POST.get("status", "").strip()[:80]
    if mes not in range(1, 13) or etapa not in {"Contabilidade mensal", "Impostos pagos"}:
        messages.error(request, "Célula inválida.")
        return redirect("gestao:contabilidade")
    if status:
        item, _ = ControleMensal.objects.get_or_create(
            cliente=cliente, modulo=ControleMensal.Modulo.CONTABILIDADE,
            ano=2026, mes=mes, etapa=etapa,
            defaults={"status": status, "atualizado_por": request.user},
        )
        item.status = status
        item.atualizado_por = request.user
        item.save(update_fields=["status", "concluido_em", "atualizado_por", "atualizado_em"])
        registrar(request, "CONTABILIDADE", "STATUS ALTERADO", f"{etapa}: {status} — {mes:02d}/2026", cliente)
        messages.success(request, "Status atualizado.")
    return redirect("gestao:contabilidade")


# Rotinas separadas por função, com competência única e atualização rápida.
ROTINAS = {
    "efd-reinf": (ControleMensal.Modulo.EFD_REINF, "EFD-Reinf", ["Situação da competência"]),
    "issqn": (ControleMensal.Modulo.DAS, "ISSQN", ["ISSQN"]),
    "das-mit-darf": (ControleMensal.Modulo.DAS, "DAS / MIT / DARF", ["Lançamento XML", "DAS/DARF", "MIT e Reinf", "Enviado ao cliente"]),
    "contabilidade": (ControleMensal.Modulo.CONTABILIDADE, "Contabilidade", ["Contabilidade mensal", "Impostos pagos"]),
    "mei": (ControleMensal.Modulo.MEI, "MEI", ["Guia MEI", "Envio ao cliente"]),
    "arquivos": (ControleMensal.Modulo.ARQUIVOS, "Arquivos e documentos", ["Recebimento de documentos"]),
}

@exigir_funcionario
def rotina_mensal(request, slug):
    if slug not in ROTINAS:
        return redirect("gestao:painel")
    modulo, titulo, etapas_padrao = ROTINAS[slug]
    hoje = timezone.localdate()
    try:
        ano = max(2000, min(2100, int(request.GET.get("ano", request.session.get("competencia_ano", hoje.year)))))
        mes = max(1, min(12, int(request.GET.get("mes", request.session.get("competencia_mes", hoje.month)))))
    except (TypeError, ValueError):
        ano, mes = hoje.year, hoje.month
    request.session["competencia_ano"] = ano
    request.session["competencia_mes"] = mes
    q = request.GET.get("q", "").strip()
    qs = ControleMensal.objects.filter(modulo=modulo, ano=ano, mes=mes).select_related("cliente").order_by("cliente__razao_social", "etapa")
    if slug == "issqn":
        qs = qs.filter(etapa="ISSQN")
    if q:
        qs = qs.filter(Q(cliente__razao_social__icontains=q) | Q(cliente__cnpj__icontains=q))
    por_cliente = {}
    for item in qs[:3000]:
        por_cliente.setdefault(item.cliente_id, {"cliente": item.cliente, "controles": {}})["controles"][item.etapa] = item
    etapas = list(etapas_padrao)
    for grupo in por_cliente.values():
        for etapa in grupo["controles"]:
            if etapa not in etapas:
                etapas.append(etapa)
    linhas = []
    for grupo in por_cliente.values():
        grupo["cells"] = [(etapa, grupo["controles"].get(etapa)) for etapa in etapas]
        linhas.append(grupo)
    nomes_meses = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"]
    status_opcoes = ["PENDENTE", "OK", "SM", "ENVIADO", "EMITIDO", "NÃO OP", "NÃO PRECISA", "PRECISA/OK", "LIQUIDADO", "ATRASADO", "EM ANDAMENTO"]
    return render(request, "gestao/rotina_mensal.html", {
        "slug": slug, "titulo": titulo, "modulo": modulo, "ano": ano, "mes": mes,
        "q": q, "etapas": etapas, "linhas": linhas,
        "total": qs.count(), "meses": list(enumerate(nomes_meses, 1)), "status_opcoes": status_opcoes,
    })

@exigir_funcionario
def atualizar_status_rapido(request, pk):
    if request.method != "POST":
        return redirect("gestao:painel")
    item = get_object_or_404(ControleMensal, pk=pk)
    status = request.POST.get("status", "").strip()[:80]
    if status:
        item.status = status
        item.atualizado_por = request.user
        item.save(update_fields=["status", "concluido_em", "atualizado_por", "atualizado_em"])
        registrar(request, item.modulo, "STATUS ALTERADO", f"{item.etapa}: {status} — {item.mes:02d}/{item.ano}", item.cliente)
        messages.success(request, "Etapa atualizada.")
    destino = request.POST.get("next", "")
    if not destino.startswith("/gestao/rotina/"):
        destino = "/gestao/"
    return redirect(destino)

@exigir_funcionario
def preparar_competencia(request, slug):
    if request.method != "POST" or slug not in ROTINAS:
        return redirect("gestao:painel")
    modulo, titulo, etapas = ROTINAS[slug]
    try:
        ano = int(request.POST.get("ano")); mes = int(request.POST.get("mes"))
        if not (2000 <= ano <= 2100 and 1 <= mes <= 12):
            raise ValueError
    except (TypeError, ValueError):
        messages.error(request, "Competência inválida.")
        return redirect("gestao:rotina", slug=slug)
    filtro_anterior = {"controles_gestao__modulo": modulo}
    if slug == "issqn":
        filtro_anterior["controles_gestao__etapa"] = "ISSQN"
    anteriores = clientes_considerados().filter(**filtro_anterior).distinct()
    if not anteriores.exists():
        anteriores = clientes_considerados().filter(ativo=True)
    if modulo == ControleMensal.Modulo.MEI:
        anteriores = anteriores.filter(regime_tributario=Cliente.RegimeTributario.MEI)
    existentes = set(ControleMensal.objects.filter(modulo=modulo, ano=ano, mes=mes).values_list("cliente_id", "etapa"))
    novos = []
    for cliente in anteriores.iterator():
        for etapa in etapas:
            if (cliente.pk, etapa) not in existentes:
                novos.append(ControleMensal(cliente=cliente, modulo=modulo, ano=ano, mes=mes, etapa=etapa, status="PENDENTE", atualizado_por=request.user))
    if novos:
        ControleMensal.objects.bulk_create(novos, batch_size=500, ignore_conflicts=True)
    registrar(request, modulo, "COMPETÊNCIA PREPARADA", f"{mes:02d}/{ano}: {len(novos)} etapas iniciadas como pendentes.")
    messages.success(request, f"Competência {mes:02d}/{ano} preparada: {len(novos)} novas etapas pendentes. O histórico anterior foi preservado.")
    return redirect(f"/gestao/rotina/{slug}/?ano={ano}&mes={mes}")


@exigir_funcionario
def importar_planilha_view(request):
    from .services.importador_planilha import importar_planilha, ErroImportacaoPlanilha

    form = PlanilhaUploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        try:
            registro, nova = importar_planilha(form.cleaned_data["arquivo"], request.user)
        except (ErroImportacaoPlanilha, ValidationError) as exc:
            messages.error(request, str(exc))
        except Exception:
            messages.error(request, "Não foi possível concluir a importação. Nenhum dado parcial foi confirmado; verifique a configuração do sistema.")
        else:
            messages.success(request, "Planilha importada e sincronizada. Os cadastros existentes foram preservados; nenhum cliente foi criado, excluído, renomeado ou alterado." if nova else "A planilha já estava arquivada; os dados operacionais foram sincronizados sem duplicar registros. Os cadastros de clientes permaneceram intactos.")
            registrar(request, "IMPORTAÇÃO", "PLANILHA PROCESSADA", f"Arquivo {registro.nome_arquivo}; {registro.total_abas} abas preservadas.")
            return redirect("gestao:importar_planilha")

    importacoes = ImportacaoPlanilha.objects.prefetch_related("abas")[:10]
    return render(request, "gestao/importar_planilha.html", {"form": form, "importacoes": importacoes})
