
from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import user_passes_test
from django.db.models import Q
from django.shortcuts import render
from django.utils import timezone

from .models import Procuracao
from .services.importacao_procuracoes_ecac import importar_procuracoes_ecac


def funcionario_autorizado(user):
    return user.is_authenticated and user.is_active and user.is_staff


exigir_funcionario = user_passes_test(funcionario_autorizado, login_url="/accounts/login/")


@exigir_funcionario
def central_vencimentos_procuracoes(request):
    if request.method == "POST":
        texto = request.POST.get("listagem_ecac", "")
        try:
            resultado = importar_procuracoes_ecac(texto)
            if resultado["lidos"] == 0:
                messages.warning(request, "Não identifiquei registros. Copie as linhas da tabela do e-CAC, incluindo nome, CPF/CNPJ, validade e situação.")
            else:
                messages.success(
                    request,
                    f"Importação concluída: {resultado['atualizados']} atualizada(s), "
                    f"{resultado['criados']} criada(s), {len(resultado['nao_encontrados'])} não encontrada(s)."
                )
            request.session["resultado_importacao_ecac"] = resultado
        except Exception:
            messages.error(request, "Não foi possível concluir a importação. Nenhuma alteração parcial foi confirmada; revise o conteúdo e tente novamente.")
        from django.shortcuts import redirect
        return redirect("central_vencimentos_procuracoes")

    resultado_importacao = request.session.pop("resultado_importacao_ecac", None)
    hoje = timezone.localdate()
    pesquisa = request.GET.get("q", "").strip()
    filtro = request.GET.get("filtro", "todas").strip()

    procuracoes = Procuracao.objects.select_related("cliente", "certificado").filter(
        ativo=True, cliente__ativo=True
    )
    if pesquisa:
        procuracoes = procuracoes.filter(
            Q(cliente__razao_social__icontains=pesquisa)
            | Q(cliente__nome_fantasia__icontains=pesquisa)
            | Q(cliente__cnpj__icontains=pesquisa)
            | Q(identificacao__icontains=pesquisa)
        )

    registros = []
    for procuracao in procuracoes:
        fim = procuracao.validade_fim
        if fim is None:
            situacao, descricao, dias = "sem_data", "Vencimento não informado", None
        else:
            dias = (fim - hoje).days
            if dias < 0:
                situacao, descricao = "vencida", "Vencida"
            elif dias <= 7:
                situacao, descricao = "7_dias", "Vence em até 7 dias"
            elif dias <= 15:
                situacao, descricao = "15_dias", "Vence em até 15 dias"
            elif dias <= 30:
                situacao, descricao = "30_dias", "Vence em até 30 dias"
            else:
                situacao, descricao = "vigente", "Dentro da validade"
        registros.append({
            "procuracao": procuracao, "inicio": procuracao.validade_inicio,
             "fim": fim, "dias": dias, "dias_atraso": abs(dias) if dias is not None and dias < 0 else 0,
            "situacao": situacao, "descricao": descricao,
        })

    contagens = {
        "total": len(registros),
        "vencidas": sum(r["situacao"] == "vencida" for r in registros),
         "ate_7_dias": sum(r["dias"] is not None and 0 <= r["dias"] <= 7 for r in registros),
        "ate_15_dias": sum(r["dias"] is not None and 0 <= r["dias"] <= 15 for r in registros),
        "ate_30_dias": sum(r["dias"] is not None and 0 <= r["dias"] <= 30 for r in registros),
        "sem_data": sum(r["situacao"] == "sem_data" for r in registros),
    }
    if filtro == "vencidas":
        registros = [r for r in registros if r["situacao"] == "vencida"]
    elif filtro == "7":
        registros = [r for r in registros if r["situacao"] in {"vencida", "7_dias"}]
    elif filtro == "15":
        registros = [r for r in registros if r["situacao"] in {"vencida", "7_dias", "15_dias"}]
    elif filtro == "30":
        registros = [r for r in registros if r["situacao"] in {"vencida", "7_dias", "15_dias", "30_dias"}]
    elif filtro == "sem_data":
        registros = [r for r in registros if r["situacao"] == "sem_data"]

    ordem = {"vencida": 0, "7_dias": 1, "15_dias": 2, "30_dias": 3, "sem_data": 4, "vigente": 5}
    registros.sort(key=lambda r: (
        ordem[r["situacao"]], r["fim"] or date.max,
        r["procuracao"].cliente.razao_social,
    ))
    return render(request, "notas/avisos_vencimentos.html", {
        "registros": registros, "contagens": contagens, "pesquisa": pesquisa,
        "filtro": filtro, "hoje": hoje,
        "resultado_importacao": resultado_importacao,
    })
