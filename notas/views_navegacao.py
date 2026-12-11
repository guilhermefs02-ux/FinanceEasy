from django.contrib.auth.decorators import user_passes_test
from django.db.models import Q
from django.shortcuts import get_object_or_404, render

from .escopo_clientes import clientes_considerados
from .models import (
    Cliente,
    DocumentoADN,
    EventoFiscal,
    NotaFiscal,
)


def funcionario_autorizado(user):
    return (
        user.is_authenticated
        and user.is_active
        and user.is_staff
    )


exigir_funcionario = user_passes_test(
    funcionario_autorizado,
    login_url="/accounts/login/",
)


@exigir_funcionario
def inicio(request):
    clientes = clientes_considerados().filter(ativo=True)

    contexto = {
        "total_empresas": clientes.count(),
        "total_notas": NotaFiscal.objects.filter(
            cliente__in=clientes
        ).count(),
        "total_documentos": DocumentoADN.objects.filter(
            cliente__in=clientes
        ).count(),
        "total_eventos": EventoFiscal.objects.filter(
            cliente__in=clientes
        ).count(),
        "empresas_recentes": clientes.order_by(
            "-data_cadastro"
        )[:6],
    }

    return render(
        request,
        "notas/inicio.html",
        contexto,
    )


@exigir_funcionario
def lista_empresas(request):
    pesquisa = request.GET.get("q", "").strip()
    status_cliente = request.GET.get("cliente", "todos").strip()
    status_procuracao = request.GET.get("procuracao", "todas").strip()

    empresas = clientes_considerados()

    if pesquisa:
        empresas = empresas.filter(
            Q(razao_social__icontains=pesquisa)
            | Q(nome_fantasia__icontains=pesquisa)
            | Q(cnpj__icontains=pesquisa)
        )

    if status_cliente == "ativo":
        empresas = empresas.filter(ativo=True)
    elif status_cliente == "inativo":
        empresas = empresas.filter(ativo=False)

    if status_procuracao == "ativa":
        empresas = empresas.filter(status_procuracao=Cliente.StatusProcuracao.ATIVA)
    elif status_procuracao == "nao_ativa":
        empresas = empresas.exclude(status_procuracao=Cliente.StatusProcuracao.ATIVA)

    empresas = empresas.order_by("razao_social", "cnpj")
    contexto = {
        "empresas": empresas,
        "pesquisa": pesquisa,
        "total_empresas": empresas.count(),
        "status_cliente": status_cliente,
        "status_procuracao": status_procuracao,
    }

    return render(request, "notas/empresas.html", contexto)


@exigir_funcionario
def area_empresa(request, cliente_id):
    cliente = get_object_or_404(
        clientes_considerados(),
        pk=cliente_id,
    )

    contexto = {
        "cliente": cliente,
        "total_notas": NotaFiscal.objects.filter(
            cliente=cliente
        ).count(),
        "total_documentos": DocumentoADN.objects.filter(
            cliente=cliente
        ).count(),
        "total_eventos": EventoFiscal.objects.filter(
            cliente=cliente
        ).count(),
    }

    return render(
        request,
        "notas/empresa.html",
        contexto,
    )
