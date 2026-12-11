import io
import logging
import re
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from django.contrib import messages
from django.contrib.auth.decorators import user_passes_test
from django.core.files.base import ContentFile
from django.core.paginator import Paginator
from django.db.models import Sum, Q
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST
from django.shortcuts import redirect, render
from django.urls import reverse

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from .models import Cliente, DocumentoADN, EventoFiscal, NotaFiscal
from .escopo_clientes import clientes_considerados
from .services.adn_service import (
    ADNServiceError,
    sincronizar_cliente_adn,
    sincronizar_historico_cliente_adn,
    reconciliar_cliente_adn,
)
from .xml_parser import extrair_dados_xml


logger = logging.getLogger(__name__)

TAMANHO_MAXIMO_XML = 10 * 1024 * 1024
NOTAS_POR_PAGINA = 50
EVENTOS_NO_DASHBOARD = 100

TIPOS_NOTA = {
    "prestadas": {
        "campo": "cnpj_prestador",
        "titulo": "Notas prestadas",
        "arquivo": "notas_prestadas",
    },
    "tomadas": {
        "campo": "cnpj_tomador",
        "titulo": "Notas tomadas",
        "arquivo": "notas_tomadas",
    },
}


def funcionario_autorizado(user):
    return user.is_authenticated and user.is_active and user.is_staff


exigir_funcionario = user_passes_test(
    funcionario_autorizado,
    login_url="/accounts/login/",
)


def normalizar_documento(valor):
    return re.sub(r"\D", "", str(valor or ""))


def obter_cliente_selecionado(request):
    cliente_id = (
        request.POST.get("cliente")
        or request.GET.get("cliente")
    )

    if not cliente_id:
        return None

    try:
        return clientes_considerados().get(
            pk=cliente_id,
            ativo=True,
        )
    except (Cliente.DoesNotExist, ValueError, TypeError):
        return None


def obter_notas_cliente(cliente):
    return NotaFiscal.objects.filter(cliente=cliente)


def obter_notas_ativas(cliente):
    return obter_notas_cliente(cliente).exclude(
        status=NotaFiscal.Status.CANCELADA
    )


def aplicar_filtro_periodo(queryset, request):
    """
    Filtro legado por data de emissão.
    Mantido para compatibilidade com outras telas.
    """
    inicio_informado = request.GET.get("data_inicio", "").strip()
    fim_informado = request.GET.get("data_fim", "").strip()

    data_inicio = parse_date(inicio_informado)
    data_fim = parse_date(fim_informado)

    if data_inicio:
        queryset = queryset.filter(data_emissao__gte=data_inicio)

    if data_fim:
        queryset = queryset.filter(data_emissao__lte=data_fim)

    return queryset, {
        "data_inicio": data_inicio.isoformat() if data_inicio else "",
        "data_fim": data_fim.isoformat() if data_fim else "",
    }


def obter_competencia_selecionada(request):
    hoje = timezone.localdate()

    try:
        mes = int(request.GET.get("mes", hoje.month))
        if mes < 1 or mes > 12:
            mes = hoje.month
    except (TypeError, ValueError):
        mes = hoje.month

    try:
        ano = int(request.GET.get("ano", hoje.year))
        if ano < 2000 or ano > 2100:
            ano = hoje.year
    except (TypeError, ValueError):
        ano = hoje.year

    return mes, ano


def filtrar_por_competencia(queryset, mes, ano):
    return queryset.filter(
        competencia__year=ano,
        competencia__month=mes,
    )


def calcular_totais(queryset):
    quantidade = queryset.count()

    notas_validas = queryset.exclude(
        status=NotaFiscal.Status.CANCELADA
    )

    valor = notas_validas.aggregate(
        total=Sum("valor_servicos")
    )["total"] or 0

    return quantidade, valor


def formatar_moeda(valor):
    valor_formatado = f"{valor:,.2f}"
    valor_formatado = (
        valor_formatado
        .replace(",", "X")
        .replace(".", ",")
        .replace("X", ".")
    )
    return f"R$ {valor_formatado}"


def obter_filtros_notas(request):
    """Lê os filtros avançados da listagem de NFS-e."""
    data_inicio = parse_date(request.GET.get("data_inicio", "").strip())
    data_fim = parse_date(request.GET.get("data_fim", "").strip())
    return {
        "data_inicio": data_inicio.isoformat() if data_inicio else "",
        "data_fim": data_fim.isoformat() if data_fim else "",
        "tomador": request.GET.get("tomador", "").strip()[:150],
        "prestador": request.GET.get("prestador", "").strip()[:150],
        "documento": normalizar_documento(request.GET.get("documento", ""))[:14],
        "numero": request.GET.get("numero", "").strip()[:50],
        "status": request.GET.get("status", "").strip(),
    }


def aplicar_filtros_avancados(queryset, filtros):
    """Aplica filtros sobre os dados já armazenados, sem consultar o ADN."""
    if filtros["data_inicio"]:
        queryset = queryset.filter(data_emissao__gte=filtros["data_inicio"])
    if filtros["data_fim"]:
        queryset = queryset.filter(data_emissao__lte=filtros["data_fim"])
    if filtros["tomador"]:
        queryset = queryset.filter(tomador__icontains=filtros["tomador"])
    if filtros["prestador"]:
        queryset = queryset.filter(prestador__icontains=filtros["prestador"])
    if filtros["documento"]:
        queryset = queryset.filter(
            Q(cnpj_tomador__icontains=filtros["documento"]) |
            Q(cnpj_prestador__icontains=filtros["documento"])
        )
    if filtros["numero"]:
        queryset = queryset.filter(numero__icontains=filtros["numero"])
    if filtros["status"] in dict(NotaFiscal.Status.choices):
        queryset = queryset.filter(status=filtros["status"])
    return queryset


def obter_notas_por_tipo(cliente, tipo, mes, ano, filtros=None):
    configuracao = TIPOS_NOTA.get(tipo)
    if not configuracao:
        return NotaFiscal.objects.none()

    cnpj_empresa = normalizar_documento(cliente.cnpj)
    notas = obter_notas_cliente(cliente).filter(
        **{configuracao["campo"]: cnpj_empresa}
    )

    filtros = filtros or {
        "data_inicio": "", "data_fim": "", "tomador": "",
        "prestador": "", "documento": "", "numero": "", "status": "",
    }
    if filtros["data_inicio"] or filtros["data_fim"]:
        notas = aplicar_filtros_avancados(notas, filtros)
    else:
        notas = filtrar_por_competencia(notas, mes, ano)
        notas = aplicar_filtros_avancados(notas, filtros)

    return notas.order_by("-data_emissao", "-numero")


def redirecionar_dashboard(cliente=None, mes=None, ano=None):
    url = reverse("dashboard")
    parametros = []

    if cliente:
        parametros.append(f"cliente={cliente.pk}")

    if mes is not None:
        parametros.append(f"mes={mes}")

    if ano is not None:
        parametros.append(f"ano={ano}")

    if parametros:
        url = f"{url}?{'&'.join(parametros)}"

    return redirect(url)


def obter_dados_exportacao(request):
    cliente = obter_cliente_selecionado(request)
    tipo = request.GET.get("tipo", "").strip().lower()
    mes, ano = obter_competencia_selecionada(request)

    if not cliente:
        messages.error(
            request,
            "Selecione uma empresa antes de gerar o arquivo.",
        )
        return None

    if tipo not in TIPOS_NOTA:
        messages.error(
            request,
            "Tipo de relatório inválido. Selecione notas prestadas ou tomadas.",
        )
        return None

    filtros = obter_filtros_notas(request)
    notas = obter_notas_por_tipo(
        cliente,
        tipo,
        mes,
        ano,
        filtros,
    )

    return {
        "cliente": cliente,
        "tipo": tipo,
        "mes": mes,
        "ano": ano,
        "notas": notas,
        "filtros": filtros,
        "configuracao": TIPOS_NOTA[tipo],
    }


@exigir_funcionario
def dashboard(request):
    clientes = clientes_considerados().filter(
        ativo=True
    ).order_by("razao_social")

    cliente = obter_cliente_selecionado(request)

    mes, ano = obter_competencia_selecionada(request)

    prestadas = NotaFiscal.objects.none()
    tomadas = NotaFiscal.objects.none()
    eventos = EventoFiscal.objects.none()

    prestadas_pagina = Paginator(
        prestadas,
        NOTAS_POR_PAGINA,
    ).get_page(1)

    tomadas_pagina = Paginator(
        tomadas,
        NOTAS_POR_PAGINA,
    ).get_page(1)

    total_prestadas = 0
    total_tomadas = 0
    valor_total_prestadas = 0
    valor_total_tomadas = 0

    if cliente:
        filtros = obter_filtros_notas(request)
        notas_competencia = obter_notas_cliente(cliente)
        if filtros["data_inicio"] or filtros["data_fim"]:
            notas_competencia = aplicar_filtros_avancados(
                notas_competencia, filtros
            )
        else:
            notas_competencia = filtrar_por_competencia(
                notas_competencia, mes, ano
            )
            notas_competencia = aplicar_filtros_avancados(
                notas_competencia, filtros
            )

        cnpj_empresa = normalizar_documento(cliente.cnpj)

        prestadas = notas_competencia.filter(
            cnpj_prestador=cnpj_empresa,
        ).order_by(
            "-competencia",
            "-data_emissao",
            "-numero",
        )

        tomadas = notas_competencia.filter(
            cnpj_tomador=cnpj_empresa,
        ).order_by(
            "-competencia",
            "-data_emissao",
            "-numero",
        )

        total_prestadas, valor_total_prestadas = calcular_totais(
            prestadas
        )

        total_tomadas, valor_total_tomadas = calcular_totais(
            tomadas
        )

        prestadas_pagina = Paginator(
            prestadas,
            NOTAS_POR_PAGINA,
        ).get_page(request.GET.get("pagina_prestadas", 1))

        tomadas_pagina = Paginator(
            tomadas,
            NOTAS_POR_PAGINA,
        ).get_page(request.GET.get("pagina_tomadas", 1))

        eventos = (
            EventoFiscal.objects
            .filter(cliente=cliente)
            .select_related("nota_fiscal")
            .order_by("-data_evento", "-nsu")[
                :EVENTOS_NO_DASHBOARD
            ]
        )

    notas_legado = (
        obter_notas_cliente(cliente)
        if cliente
        else NotaFiscal.objects.none()
    )

    filtros = obter_filtros_notas(request)
    if filtros["data_inicio"] or filtros["data_fim"]:
        notas_legado = aplicar_filtros_avancados(notas_legado, filtros)
    else:
        notas_legado = filtrar_por_competencia(notas_legado, mes, ano)
        notas_legado = aplicar_filtros_avancados(notas_legado, filtros)

    periodo = {
        "data_inicio": filtros["data_inicio"],
        "data_fim": filtros["data_fim"],
    }

    notas_legado = notas_legado.order_by(
        "-data_emissao",
        "-numero",
    )

    paginador_legado = Paginator(
        notas_legado,
        NOTAS_POR_PAGINA,
    )

    pagina_legado = paginador_legado.get_page(
        request.GET.get("pagina")
    )

    parametros_filtro = request.GET.copy()
    for chave in ("pagina", "pagina_prestadas", "pagina_tomadas"):
        parametros_filtro.pop(chave, None)
    filtros_querystring = parametros_filtro.urlencode()

    contexto = {
        "clientes": clientes,
        "filtros": filtros,
        "filtros_querystring": filtros_querystring,
        "cliente_selecionado": cliente,

        "prestadas": prestadas_pagina.object_list,
        "tomadas": tomadas_pagina.object_list,
        "pagina_prestadas": prestadas_pagina,
        "pagina_tomadas": tomadas_pagina,

        "total_prestadas": total_prestadas,
        "total_tomadas": total_tomadas,
        "valor_total_prestadas": valor_total_prestadas,
        "valor_total_tomadas": valor_total_tomadas,

        "mes": mes,
        "ano": ano,
        "periodo_competencia": f"{mes:02d}/{ano}",

        "notas": pagina_legado.object_list,
        "pagina": pagina_legado,
        "eventos": eventos,
        "total_notas": total_prestadas + total_tomadas,
        "valor_total": (
            valor_total_prestadas + valor_total_tomadas
        ),
        "data_inicio": periodo["data_inicio"],
        "data_fim": periodo["data_fim"],
        "periodo_filtrado": bool(
            periodo["data_inicio"] or periodo["data_fim"]
        ),
    }

    return render(
        request,
        "notas/dashboard.html",
        contexto,
    )


@exigir_funcionario
@require_POST
def consultar_adn_view(request):
    cliente = obter_cliente_selecionado(request)

    requisicao_ajax = (
        request.headers.get("x-requested-with") == "XMLHttpRequest"
    )

    if not cliente:
        mensagem = (
            "Selecione uma empresa ativa antes de consultar o ADN."
        )

        if requisicao_ajax:
            return JsonResponse(
                {
                    "ok": False,
                    "erro": mensagem,
                },
                status=400,
            )

        messages.error(request, mensagem)
        return redirecionar_dashboard()

    try:
        if requisicao_ajax:
            resultado = sincronizar_cliente_adn(
                cliente=cliente,
                usuario=request.user,
                max_lotes=1,
            )

            chegou_ao_fim = resultado.get(
                "chegou_ao_fim",
                False,
            )

            return JsonResponse({
                "ok": True,
                "continuar": not chegou_ao_fim,
                "chegou_ao_fim": chegou_ao_fim,
                "quantidade_documentos": resultado.get(
                    "quantidade_documentos",
                    0,
                ),
                "quantidade_notas": resultado.get(
                    "quantidade_notas",
                    0,
                ),
                "quantidade_eventos": resultado.get(
                    "quantidade_eventos",
                    0,
                ),
                "nsu_inicial": resultado.get(
                    "nsu_inicial",
                    0,
                ),
                "nsu_final": resultado.get(
                    "nsu_final",
                    0,
                ),
                "limite_lotes_atingido": resultado.get(
                    "limite_lotes_atingido",
                    False,
                ),
            })

        # Mantém o comportamento tradicional para chamadas
        # que não sejam feitas pelo JavaScript da tela.
        resultado = sincronizar_cliente_adn(
            cliente=cliente,
            usuario=request.user,
        )

        messages.success(
            request,
            (
                f"Consulta concluída. Foram processados "
                f"{resultado['quantidade_documentos']} documento(s), "
                f"incluindo {resultado['quantidade_notas']} NFS-e. "
                f"Último NSU: {resultado['nsu_final']}."
            ),
        )

        if resultado["limite_lotes_atingido"]:
            messages.warning(
                request,
                (
                    "O limite de páginas desta execução foi atingido. "
                    "Clique novamente em Consultar ADN para continuar de onde parou."
                ),
            )

        elif not resultado["quantidade_documentos"]:
            messages.info(
                request,
                "O ADN não retornou novos documentos para esta empresa.",
            )

    except ADNServiceError as erro:
        logger.exception(
            "Falha na consulta ADN para o cliente %s.",
            cliente.pk,
        )

        if requisicao_ajax:
            return JsonResponse(
                {
                    "ok": False,
                    "erro": str(erro),
                },
                status=500,
            )

        messages.error(request, str(erro))

    except Exception:
        logger.exception(
            "Erro inesperado na consulta ADN para o cliente %s.",
            cliente.pk,
        )

        if requisicao_ajax:
            return JsonResponse(
                {
                    "ok": False,
                    "erro": (
                        "Ocorreu um erro inesperado durante a consulta. "
                        "O cursor salvo será preservado para uma nova tentativa."
                    ),
                },
                status=500,
            )

        messages.error(
            request,
            "Ocorreu um erro inesperado durante a consulta do ADN. "
            "Consulte os registros do sistema.",
        )

    return redirecionar_dashboard(cliente)


@exigir_funcionario
@require_POST
def recuperar_historico_view(request):
    cliente = obter_cliente_selecionado(request)

    if not cliente:
        messages.error(
            request,
            "Selecione uma empresa ativa antes de recuperar o histórico.",
        )
        return redirecionar_dashboard()

    try:
        resultado = sincronizar_historico_cliente_adn(
            cliente=cliente,
        )

        if resultado.get("ja_concluido"):
            messages.info(
                request,
                (
                    "A recuperação histórica desta empresa já foi concluída. "
                    "Os documentos encontrados anteriormente permanecem no sistema."
                ),
            )
            return redirecionar_dashboard(cliente)

        quantidade_documentos = resultado.get(
            "quantidade_documentos",
            0,
        )

        quantidade_notas = resultado.get(
            "quantidade_notas",
            0,
        )

        nsu_inicial = resultado.get("nsu_inicial", 0)
        nsu_final = resultado.get("nsu_final", 0)

        messages.success(
            request,
            (
                f"Recuperação histórica executada. "
                f"Documentos processados: {quantidade_documentos}. "
                f"NFS-e processadas: {quantidade_notas}. "
                f"NSU inicial: {nsu_inicial}. "
                f"NSU final: {nsu_final}."
            ),
        )

        if resultado.get("limite_lotes_atingido"):
            messages.warning(
                request,
                (
                    "O limite de lotes desta execução foi atingido. "
                    "Clique novamente em Recuperar histórico para continuar "
                    "do último NSU histórico processado."
                ),
            )

        elif resultado.get("chegou_ao_fim"):
            messages.success(
                request,
                (
                    "A recuperação histórica chegou ao fim dos documentos "
                    "disponibilizados pelo ADN para esta consulta."
                ),
            )

        elif not quantidade_documentos:
            messages.info(
                request,
                (
                    "Nenhum novo documento foi retornado nesta execução. "
                    "Verifique o histórico e tente novamente se necessário."
                ),
            )

    except ADNServiceError as erro:
        logger.exception(
            "Falha na recuperação histórica do cliente %s.",
            cliente.pk,
        )
        messages.error(request, str(erro))

    except Exception:
        logger.exception(
            "Erro inesperado na recuperação histórica do cliente %s.",
            cliente.pk,
        )
        messages.error(
            request,
            "Ocorreu um erro inesperado durante a recuperação histórica. "
            "Consulte os registros do sistema.",
        )

    return redirecionar_dashboard(cliente)


@exigir_funcionario
@require_POST
def reconciliar_adn_view(request):
    """
    Reprocessa a distribuição do ADN com cursor independente,
    sem modificar os cursores da consulta normal ou do histórico.

    Quando chamada por AJAX, executa apenas uma etapa e retorna
    os dados necessários para o JavaScript continuar automaticamente.
    """
    cliente = obter_cliente_selecionado(request)

    requisicao_ajax = (
        request.headers.get("x-requested-with") == "XMLHttpRequest"
    )

    if not cliente:
        mensagem = (
            "Selecione uma empresa ativa antes de reconciliar os eventos do ADN."
        )

        if requisicao_ajax:
            return JsonResponse(
                {
                    "ok": False,
                    "erro": mensagem,
                },
                status=400,
            )

        messages.error(request, mensagem)
        return redirecionar_dashboard()

    try:
        resultado = reconciliar_cliente_adn(
            cliente=cliente,
        )

        if requisicao_ajax:
            return JsonResponse({
                "ok": True,
                "continuar": resultado.get(
                    "continuar",
                    False,
                ),
                "chegou_ao_fim": resultado.get(
                    "chegou_ao_fim",
                    False,
                ),
                "quantidade_documentos": resultado.get(
                    "quantidade_documentos",
                    0,
                ),
                "quantidade_notas": resultado.get(
                    "quantidade_notas",
                    0,
                ),
                "quantidade_eventos": resultado.get(
                    "quantidade_eventos",
                    0,
                ),
                "nsu_inicial": resultado.get(
                    "nsu_inicial",
                    0,
                ),
                "nsu_final": resultado.get(
                    "nsu_final",
                    0,
                ),
                "limite_documentos_atingido": resultado.get(
                    "limite_documentos_atingido",
                    False,
                ),
                "documentos_pendentes_no_lote": resultado.get(
                    "documentos_pendentes_no_lote",
                    0,
                ),
            })

        messages.success(
            request,
            (
                "Reconciliação executada. "
                f"Documentos processados: {resultado['quantidade_documentos']}. "
                f"NFS-e processadas: {resultado['quantidade_notas']}. "
                f"Eventos processados: {resultado['quantidade_eventos']}. "
                f"NSU percorrido: {resultado['nsu_inicial']} até "
                f"{resultado['nsu_final']}."
            ),
        )

        if resultado.get("continuar"):
            messages.warning(
                request,
                (
                    "Esta etapa foi concluída, mas ainda existem documentos "
                    "para reconciliar. Execute novamente para continuar "
                    "do último NSU processado."
                ),
            )

        elif resultado.get("chegou_ao_fim"):
            messages.info(
                request,
                (
                    "A reconciliação chegou ao fim dos documentos "
                    "disponibilizados pelo ADN nesta consulta."
                ),
            )

        elif not resultado["quantidade_documentos"]:
            messages.info(
                request,
                "Nenhum novo documento foi retornado nesta execução.",
            )

    except ADNServiceError as erro:
        logger.exception(
            "Falha na reconciliação ADN para o cliente %s.",
            cliente.pk,
        )

        if requisicao_ajax:
            return JsonResponse(
                {
                    "ok": False,
                    "erro": str(erro),
                },
                status=500,
            )

        messages.error(request, str(erro))

    except Exception:
        logger.exception(
            "Erro inesperado na reconciliação ADN do cliente %s.",
            cliente.pk,
        )

        if requisicao_ajax:
            return JsonResponse(
                {
                    "ok": False,
                    "erro": (
                        "Ocorreu um erro inesperado durante a reconciliação. "
                        "O cursor salvo será preservado para uma nova tentativa."
                    ),
                },
                status=500,
            )

        messages.error(
            request,
            "Ocorreu um erro inesperado durante a reconciliação. "
            "Consulte os registros do sistema.",
        )

    return redirecionar_dashboard(cliente)


@exigir_funcionario
def baixar_xmls_zip(request):
    dados = obter_dados_exportacao(request)

    if not dados:
        return redirecionar_dashboard()

    cliente = dados["cliente"]
    tipo = dados["tipo"]
    mes = dados["mes"]
    ano = dados["ano"]
    notas = dados["notas"]
    configuracao = dados["configuracao"]

    chaves = notas.values_list(
        "chave_acesso",
        flat=True,
    )

    documentos = DocumentoADN.objects.filter(
        cliente=cliente,
        tipo_documento="NFSE",
        chave_acesso__in=chaves,
    ).order_by("nsu")

    eventos = EventoFiscal.objects.filter(
        cliente=cliente,
        chave_acesso__in=chaves,
    ).exclude(arquivo_xml="").order_by("nsu")

    if not documentos.exists() and not eventos.exists():
        messages.warning(
            request,
            (
                f"Não foram encontrados XMLs do ADN para "
                f"{configuracao['titulo'].lower()} na competência "
                f"{mes:02d}/{ano}."
            ),
        )
        return redirecionar_dashboard(cliente, mes, ano)

    memoria = io.BytesIO()

    with zipfile.ZipFile(
        memoria,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=6,
    ) as arquivo_zip:

        for documento in documentos.iterator():
            nome = (
                documento.nome_arquivo
                or f"NFSE_NSU_{documento.nsu}.xml"
            )
            nome = Path(nome).name

            chave = normalizar_documento(
                documento.chave_acesso
            )

            if chave:
                nome = (
                    f"NFSE_{chave}_NSU_{documento.nsu}.xml"
                )

            arquivo_zip.writestr(
                nome,
                bytes(documento.conteudo_xml),
            )

        for evento in eventos.iterator():
            if not evento.arquivo_xml:
                continue
            try:
                if not evento.arquivo_xml.storage.exists(evento.arquivo_xml.name):
                    continue
                with evento.arquivo_xml.open("rb") as arquivo_evento:
                    conteudo_evento = arquivo_evento.read()
            except OSError:
                logger.exception(
                    "Não foi possível ler o XML do evento fiscal %s.",
                    evento.pk,
                )
                continue

            chave_evento = normalizar_documento(evento.chave_acesso)
            nome_evento = (
                f"EVENTO_{chave_evento}_NSU_{evento.nsu}.xml"
                if chave_evento
                else f"EVENTO_NSU_{evento.nsu}.xml"
            )
            arquivo_zip.writestr(nome_evento, conteudo_evento)

    memoria.seek(0)

    resposta = HttpResponse(
        memoria.getvalue(),
        content_type="application/zip",
    )

    cnpj = normalizar_documento(cliente.cnpj)

    resposta["Content-Disposition"] = (
        f'attachment; filename="'
        f'{configuracao["arquivo"]}_{cnpj}_{mes:02d}-{ano}_XML.zip"'
    )

    resposta["Cache-Control"] = "private, no-store"

    return resposta


@exigir_funcionario
def importar_xml(request):
    cliente = obter_cliente_selecionado(request)

    if not cliente:
        messages.error(
            request,
            "Selecione uma empresa ativa antes de importar os XMLs.",
        )
        return redirecionar_dashboard()

    if request.method == "POST":
        arquivos = request.FILES.getlist("arquivos_xml")

        importadas = 0
        duplicadas = 0
        erros = 0

        if not arquivos:
            messages.error(
                request,
                "Selecione pelo menos um arquivo XML.",
            )
            return redirecionar_dashboard(cliente)

        cnpj_cliente = normalizar_documento(cliente.cnpj)

        for arquivo in arquivos:
            try:
                if arquivo.size > TAMANHO_MAXIMO_XML:
                    erros += 1
                    messages.error(
                        request,
                        f"O arquivo {Path(arquivo.name).name} "
                        "ultrapassa o limite de 10 MB.",
                    )
                    continue

                if not arquivo.name.lower().endswith(".xml"):
                    erros += 1
                    messages.error(
                        request,
                        f"O arquivo {Path(arquivo.name).name} "
                        "não possui extensão XML.",
                    )
                    continue

                conteudo = arquivo.read()

                dados = extrair_dados_xml(
                    ContentFile(conteudo)
                )

                cnpj_prestador = normalizar_documento(
                    dados.get("cnpj_prestador")
                )

                cnpj_tomador = normalizar_documento(
                    dados.get("cnpj_tomador")
                )

                if cnpj_cliente not in (
                    cnpj_prestador,
                    cnpj_tomador,
                ):
                    erros += 1
                    messages.error(
                        request,
                        f"O arquivo {Path(arquivo.name).name} "
                        "não pertence à empresa selecionada.",
                    )
                    continue

                nota, criada = NotaFiscal.objects.get_or_create(
                    cliente=cliente,
                    chave_acesso=dados["chave_acesso"],
                    defaults={
                        "numero": dados["numero"],
                        "prestador": dados["prestador"],
                        "tomador": dados["tomador"],
                        "cnpj_prestador": dados["cnpj_prestador"],
                        "cnpj_tomador": dados["cnpj_tomador"],
                        "data_emissao": dados["data_emissao"],
                        "competencia": dados.get("competencia"),
                        "valor_servicos": dados["valor_servicos"],
                        "origem": NotaFiscal.Origem.MANUAL,
                        "status": NotaFiscal.Status.PENDENTE,
                    },
                )

                if criada:
                    nome_seguro = Path(arquivo.name).name

                    nota.arquivo_xml.save(
                        nome_seguro,
                        ContentFile(conteudo),
                        save=True,
                    )

                    importadas += 1

                else:
                    duplicadas += 1

            except Exception:
                logger.exception(
                    "Erro ao importar XML para o cliente %s.",
                    cliente.pk,
                )
                erros += 1

        if importadas:
            messages.success(
                request,
                f"{importadas} nota(s) importada(s) com sucesso.",
            )

        if duplicadas:
            messages.warning(
                request,
                f"{duplicadas} nota(s) já estavam cadastradas.",
            )

        if erros:
            messages.error(
                request,
                f"{erros} arquivo(s) não puderam ser importados. "
                "Confira os arquivos selecionados.",
            )

        return redirecionar_dashboard(cliente)

    return render(
        request,
        "notas/importar.html",
        {
            "cliente": cliente,
            "clientes": clientes_considerados().filter(ativo=True),
        },
    )


@exigir_funcionario
def exportar_excel(request):
    dados = obter_dados_exportacao(request)

    if not dados:
        return redirecionar_dashboard()

    cliente = dados["cliente"]
    tipo = dados["tipo"]
    mes = dados["mes"]
    ano = dados["ano"]
    notas = dados["notas"]
    configuracao = dados["configuracao"]

    planilha = Workbook()
    aba = planilha.active
    aba.title = configuracao["titulo"][:31]

    aba.append([
        "Número",
        "Prestador",
        "CNPJ Prestador",
        "Tomador",
        "CNPJ Tomador",
        "Data de Emissão",
        "Competência",
        "Valor dos Serviços",
        "Status",
    ])

    for celula in aba[1]:
        celula.font = Font(
            bold=True,
            color="FFFFFF",
        )
        celula.fill = PatternFill(
            start_color="17283D",
            end_color="17283D",
            fill_type="solid",
        )
        celula.alignment = Alignment(
            horizontal="center",
            vertical="center",
        )

    for nota in notas:
        aba.append([
            nota.numero,
            nota.prestador,
            nota.cnpj_prestador,
            nota.tomador,
            nota.cnpj_tomador,
            nota.data_emissao.strftime("%d/%m/%Y")
            if nota.data_emissao else "",
            nota.competencia.strftime("%m/%Y")
            if nota.competencia else "",
            float(nota.valor_servicos or 0),
            nota.get_status_display(),
        ])

    quantidade, valor_total = calcular_totais(notas)

    aba.append([])
    aba.append(["EMPRESA", cliente.razao_social])
    aba.append(["CNPJ", cliente.cnpj])
    aba.append(["TIPO", configuracao["titulo"]])
    if dados["filtros"]["data_inicio"] or dados["filtros"]["data_fim"]:
        periodo_relatorio = (
            f'{dados["filtros"]["data_inicio"] or "Início"} até '
            f'{dados["filtros"]["data_fim"] or "hoje"}'
        )
        aba.append(["PERÍODO DE EMISSÃO", periodo_relatorio])
    else:
        aba.append(["COMPETÊNCIA", f"{mes:02d}/{ano}"])
    aba.append(["QUANTIDADE DE NOTAS", quantidade])
    aba.append([
        "VALOR DOS SERVIÇOS NÃO CANCELADOS",
        float(valor_total),
    ])

    for linha in aba.iter_rows():
        for celula in linha:
            celula.alignment = Alignment(
                vertical="center"
            )

    for linha in range(2, aba.max_row + 1):
        aba.cell(
            row=linha,
            column=8,
        ).number_format = '"R$" #,##0.00'

    larguras = [
        15, 30, 20, 30, 20, 18, 15, 24, 24
    ]

    for indice, largura in enumerate(larguras, start=1):
        aba.column_dimensions[
            get_column_letter(indice)
        ].width = largura

    aba.freeze_panes = "A2"
    aba.auto_filter.ref = f"A1:I{max(1, quantidade + 1)}"

    resposta = HttpResponse(
        content_type=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        )
    )

    cnpj = normalizar_documento(cliente.cnpj)

    resposta["Content-Disposition"] = (
        f'attachment; filename="'
        f'{configuracao["arquivo"]}_{cnpj}_{mes:02d}-{ano}.xlsx"'
    )

    planilha.save(resposta)

    return resposta


@exigir_funcionario
def exportar_pdf(request):
    dados = obter_dados_exportacao(request)

    if not dados:
        return redirecionar_dashboard()

    cliente = dados["cliente"]
    tipo = dados["tipo"]
    mes = dados["mes"]
    ano = dados["ano"]
    notas = dados["notas"]
    configuracao = dados["configuracao"]

    resposta = HttpResponse(
        content_type="application/pdf"
    )

    cnpj = normalizar_documento(cliente.cnpj)

    resposta["Content-Disposition"] = (
        f'attachment; filename="'
        f'{configuracao["arquivo"]}_{cnpj}_{mes:02d}-{ano}.pdf"'
    )

    documento = SimpleDocTemplate(
        resposta,
        pagesize=landscape(A4),
        rightMargin=10 * mm,
        leftMargin=10 * mm,
        topMargin=12 * mm,
        bottomMargin=12 * mm,
    )

    estilos = getSampleStyleSheet()

    titulo = ParagraphStyle(
        "TituloRennove",
        parent=estilos["Title"],
        textColor=colors.HexColor("#223b56"),
        fontSize=18,
        spaceAfter=8,
    )

    elementos = [
        Paragraph(
            "RENNOVE NFS MANAGER",
            titulo,
        ),
        Paragraph(
            f"<b>Relatório:</b> {escape(configuracao['titulo'])}",
            estilos["Normal"],
        ),
        Paragraph(
            f"<b>Empresa:</b> {escape(cliente.razao_social)}",
            estilos["Normal"],
        ),
        Paragraph(
            f"<b>CNPJ:</b> {escape(cliente.cnpj)}",
            estilos["Normal"],
        ),
        Paragraph(
            (
                f"<b>Período de emissão:</b> "
                f"{escape(dados['filtros']['data_inicio'] or 'Início')} até "
                f"{escape(dados['filtros']['data_fim'] or 'hoje')}"
            ) if (dados["filtros"]["data_inicio"] or dados["filtros"]["data_fim"])
            else f"<b>Competência:</b> {mes:02d}/{ano}",
            estilos["Normal"],
        ),
    ]

    elementos.append(Spacer(1, 6 * mm))

    quantidade, valor_total = calcular_totais(notas)

    elementos.append(
        Paragraph(
            f"<b>Quantidade de notas:</b> {quantidade}",
            estilos["Normal"],
        )
    )

    elementos.append(
        Paragraph(
            (
                "<b>Valor dos serviços não cancelados:</b> "
                f"{formatar_moeda(valor_total)}"
            ),
            estilos["Normal"],
        )
    )

    elementos.append(Spacer(1, 6 * mm))

    dados_tabela = [[
        "Número",
        "Prestador",
        "CNPJ Prestador",
        "Tomador",
        "CNPJ Tomador",
        "Emissão",
        "Competência",
        "Valor",
        "Status",
    ]]

    for nota in notas:
        dados_tabela.append([
            str(nota.numero or ""),
            str(nota.prestador or "Não informado")[:35],
            str(nota.cnpj_prestador or "-"),
            str(nota.tomador or "Não informado")[:35],
            str(nota.cnpj_tomador or "-"),
            nota.data_emissao.strftime("%d/%m/%Y")
            if nota.data_emissao else "-",
            nota.competencia.strftime("%m/%Y")
            if nota.competencia else "-",
            formatar_moeda(nota.valor_servicos or 0),
            nota.get_status_display(),
        ])

    tabela = Table(
        dados_tabela,
        repeatRows=1,
        colWidths=[
            17 * mm,
            37 * mm,
            27 * mm,
            37 * mm,
            27 * mm,
            23 * mm,
            23 * mm,
            27 * mm,
            27 * mm,
        ],
    )

    tabela.setStyle(TableStyle([
        (
            "BACKGROUND",
            (0, 0),
            (-1, 0),
            colors.HexColor("#223b56"),
        ),
        (
            "TEXTCOLOR",
            (0, 0),
            (-1, 0),
            colors.white,
        ),
        (
            "FONTNAME",
            (0, 0),
            (-1, 0),
            "Helvetica-Bold",
        ),
        (
            "FONTSIZE",
            (0, 0),
            (-1, -1),
            7,
        ),
        (
            "GRID",
            (0, 0),
            (-1, -1),
            0.5,
            colors.HexColor("#DDDDDD"),
        ),
        (
            "ROWBACKGROUNDS",
            (0, 1),
            (-1, -1),
            [
                colors.white,
                colors.HexColor("#F4F0F5"),
            ],
        ),
        (
            "VALIGN",
            (0, 0),
            (-1, -1),
            "MIDDLE",
        ),
        (
            "ALIGN",
            (0, 0),
            (-1, -1),
            "LEFT",
        ),
        (
            "TOPPADDING",
            (0, 0),
            (-1, -1),
            6,
        ),
        (
            "BOTTOMPADDING",
            (0, 0),
            (-1, -1),
            6,
        ),
    ]))

    elementos.append(tabela)

    documento.build(elementos)

    return resposta
