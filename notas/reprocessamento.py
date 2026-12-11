import base64
import gzip
import logging
from pprint import pformat

from django.contrib import messages
from django.contrib.auth.decorators import user_passes_test
from django.db import transaction
from django.http import HttpResponse, Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from .models import (
    Cliente,
    DocumentoADN,
    EventoFiscal,
    NotaFiscal,
)
from .xml_parser import extrair_dados_xml
from .services.adn_service import (
    consultar_eventos_cliente,
    reprocessar_eventos_cliente_adn,
)


logger = logging.getLogger(__name__)


def _funcionario_autorizado(user):
    return (
        user.is_authenticated
        and user.is_active
        and user.is_staff
    )


exigir_funcionario = user_passes_test(
    _funcionario_autorizado,
    login_url="/accounts/login/",
)


def _redirecionar_dashboard(cliente=None):
    url = reverse("dashboard")

    if cliente:
        url = f"{url}?cliente={cliente.pk}"

    return redirect(url)


def _decodificar_xml_adn(arquivo_xml):
    """
    Decodifica o conteúdo ArquivoXml retornado pelo ADN.
    O conteúdo é normalmente base64 de um arquivo GZIP.
    """
    if not arquivo_xml:
        raise ValueError("O documento não possui o campo ArquivoXml.")

    conteudo = base64.b64decode(arquivo_xml)

    try:
        conteudo = gzip.decompress(conteudo)
    except gzip.BadGzipFile:
        pass

    return conteudo.decode("utf-8", errors="replace")


@exigir_funcionario
@require_GET
def baixar_xml_evento(request, evento_id):
    """
    Baixa o XML do evento fiscal.

    Se o arquivo não existir no armazenamento local do Render,
    tenta recuperá-lo novamente pela distribuição do ADN.
    Essa recuperação pontual não altera os controles de NSU.
    """
    try:
        evento = EventoFiscal.objects.select_related(
            "cliente"
        ).get(pk=evento_id)

    except EventoFiscal.DoesNotExist:
        raise Http404("Evento fiscal não encontrado.")

    if not evento.arquivo_xml:
        logger.warning(
            "Evento %s não possui arquivo XML registrado.",
            evento.pk,
        )
        raise Http404("O XML deste evento não está registrado.")

    try:
        arquivo_disponivel = evento.arquivo_xml.storage.exists(
            evento.arquivo_xml.name
        )

        if not arquivo_disponivel:
            logger.warning(
                "XML do evento %s não encontrado no armazenamento. "
                "Tentando recuperar pelo ADN.",
                evento.pk,
            )

            if not evento.nsu or evento.nsu < 1:
                raise ValueError(
                    "O evento não possui NSU válido para recuperação."
                )

            reprocessar_eventos_cliente_adn(
                cliente=evento.cliente,
                nsu_inicial=max(evento.nsu - 1, 0),
                chave_acesso=evento.chave_acesso,
            )

            evento.refresh_from_db()

            if not evento.arquivo_xml:
                raise FileNotFoundError(
                    "A recuperação pelo ADN não armazenou o XML."
                )

            arquivo_disponivel = evento.arquivo_xml.storage.exists(
                evento.arquivo_xml.name
            )

            if not arquivo_disponivel:
                raise FileNotFoundError(
                    "O XML continua indisponível após a recuperação."
                )

        with evento.arquivo_xml.open("rb") as arquivo:
            conteudo = arquivo.read()

    except Exception:
        logger.exception(
            "Falha ao recuperar ou abrir XML do evento %s.",
            evento.pk,
        )
        raise Http404(
            "Não foi possível recuperar o XML deste evento pelo ADN."
        )

    resposta = HttpResponse(
        conteudo,
        content_type="application/xml; charset=utf-8",
    )

    resposta["Content-Disposition"] = (
        f'attachment; filename="evento-{evento.nsu}.xml"'
    )

    return resposta


@exigir_funcionario
@require_POST
def reprocessar_xmls_adn(request):
    cliente_id = request.POST.get("cliente")

    try:
        cliente = Cliente.objects.get(
            pk=cliente_id,
            ativo=True,
        )
    except (Cliente.DoesNotExist, ValueError, TypeError):
        messages.error(
            request,
            "Selecione uma empresa ativa para reprocessar os XMLs.",
        )
        return _redirecionar_dashboard()

    documentos = DocumentoADN.objects.filter(
        cliente=cliente,
        tipo_documento="NFSE",
    ).order_by("nsu")

    if not documentos.exists():
        messages.warning(
            request,
            "Não existem XMLs de NFS-e armazenados para esta empresa.",
        )
        return _redirecionar_dashboard(cliente)

    atualizadas = 0
    criadas = 0
    sem_alteracao = 0
    erros = 0

    for documento in documentos.iterator():
        try:
            conteudo = bytes(documento.conteudo_xml or b"")

            if not conteudo:
                erros += 1
                continue

            dados = extrair_dados_xml(conteudo)

            chave = str(
                dados.get("chave_acesso") or ""
            ).strip()

            if not chave:
                erros += 1
                logger.warning(
                    "XML do cliente %s, NSU %s, sem chave de acesso.",
                    cliente.pk,
                    documento.nsu,
                )
                continue

            with transaction.atomic():
                nota = NotaFiscal.objects.filter(
                    cliente=cliente,
                    chave_acesso=chave,
                ).first()

                if nota is None:
                    nota = NotaFiscal.objects.filter(
                        cliente=cliente,
                        nsu=documento.nsu,
                    ).first()

                foi_criada = False

                if nota is None:
                    nota = NotaFiscal(
                        cliente=cliente,
                        chave_acesso=chave,
                        numero=dados.get("numero") or str(documento.nsu),
                        valor_servicos=dados.get("valor_servicos") or 0,
                        origem=NotaFiscal.Origem.ADN,
                        nsu=documento.nsu,
                    )
                    foi_criada = True

                campos_atualizados = []

                for campo in (
                    "numero",
                    "prestador",
                    "tomador",
                    "cnpj_prestador",
                    "cnpj_tomador",
                ):
                    valor = dados.get(campo)

                    if valor and getattr(nota, campo) != valor:
                        setattr(nota, campo, valor)
                        campos_atualizados.append(campo)

                for campo in ("data_emissao", "competencia"):
                    valor = dados.get(campo)

                    if valor is not None and getattr(nota, campo) != valor:
                        setattr(nota, campo, valor)
                        campos_atualizados.append(campo)

                valor_servicos = dados.get("valor_servicos")

                if valor_servicos is not None and valor_servicos > 0:
                    if nota.valor_servicos != valor_servicos:
                        nota.valor_servicos = valor_servicos
                        campos_atualizados.append("valor_servicos")

                if nota.origem != NotaFiscal.Origem.ADN:
                    nota.origem = NotaFiscal.Origem.ADN
                    campos_atualizados.append("origem")

                if nota.nsu != documento.nsu:
                    nota.nsu = documento.nsu
                    campos_atualizados.append("nsu")

                if foi_criada:
                    nota.save()
                    criadas += 1

                elif campos_atualizados:
                    nota.save(
                        update_fields=campos_atualizados + [
                            "data_atualizacao",
                        ]
                    )
                    atualizadas += 1

                else:
                    sem_alteracao += 1

        except Exception:
            erros += 1
            logger.exception(
                "Erro ao reprocessar XML do cliente %s, NSU %s.",
                cliente.pk,
                documento.nsu,
            )

    if atualizadas or criadas:
        messages.success(
            request,
            (
                f"Reprocessamento concluído. "
                f"Notas atualizadas: {atualizadas}. "
                f"Novas notas recuperadas: {criadas}."
            ),
        )

    if sem_alteracao:
        messages.info(
            request,
            f"{sem_alteracao} XML(s) já estavam atualizados.",
        )

    if erros:
        messages.warning(
            request,
            f"{erros} XML(s) não puderam ser reprocessados. "
            "Consulte os registros do sistema.",
        )

    return _redirecionar_dashboard(cliente)


@exigir_funcionario
@require_GET
def diagnostico_eventos_nota_27(request):
    chave = (
        "41076521248346681000170000000000002726097709296090"
    )

    try:
        cliente = Cliente.objects.get(
            cnpj="48346681000170",
            ativo=True,
        )

        resultado = consultar_eventos_cliente(
            cliente=cliente,
            chave_acesso=chave,
        )

        conteudo = (
            "CONSULTA CONCLUÍDA\n\n"
            "Chave: " + chave + "\n\n"
            "RESPOSTA ORIGINAL DO ADN:\n\n"
            + pformat(resultado, width=100)
        )

        return HttpResponse(
            conteudo,
            content_type="text/plain; charset=utf-8",
        )

    except Exception as erro:
        logger.exception(
            "Falha no diagnóstico de eventos da NFS-e 27."
        )

        return HttpResponse(
            "A CONSULTA NÃO FOI CONCLUÍDA.\n\n"
            + str(erro),
            content_type="text/plain; charset=utf-8",
            status=500,
        )


@exigir_funcionario
@require_GET
def diagnostico_dfe_nota_27(request):
    chave = (
        "41076521248346681000170000000000002726097709296090"
    )

    try:
        cliente = Cliente.objects.get(
            cnpj="48346681000170",
            ativo=True,
        )

        nota = NotaFiscal.objects.get(
            cliente=cliente,
            chave_acesso=chave,
        )

        if nota.nsu is None or nota.nsu < 1:
            return HttpResponse(
                "A nota 27 não possui um NSU válido registrado no sistema.",
                content_type="text/plain; charset=utf-8",
                status=400,
            )

        nsu_consultado = nota.nsu - 1

        resultado = reprocessar_eventos_cliente_adn(
            cliente=cliente,
            nsu_inicial=nsu_consultado,
            chave_acesso=chave,
        )

        nota.refresh_from_db()

        eventos = EventoFiscal.objects.filter(
            cliente=cliente,
            chave_acesso=chave,
        ).order_by("nsu")

        partes = [
            "RECUPERAÇÃO DO EVENTO DA NFS-e 27",
            "",
            f"Empresa: {cliente.razao_social}",
            f"CNPJ: {cliente.cnpj}",
            f"Chave de acesso: {chave}",
            f"NSU da nota: {nota.nsu}",
            f"NSU consultado: {nsu_consultado}",
            "",
            "RESULTADO DA RECUPERAÇÃO:",
            pformat(resultado, width=100),
            "",
            f"Situação atual da nota: {nota.get_status_display()}",
            f"Eventos armazenados para esta chave: {eventos.count()}",
            "",
            "EVENTOS:",
            "",
        ]

        for evento in eventos:
            partes.extend([
                f"NSU: {evento.nsu}",
                f"Tipo: {evento.tipo_evento}",
                f"Data do evento: {evento.data_evento}",
                f"XML armazenado: {'Sim' if evento.arquivo_xml else 'Não'}",
                "",
            ])

        partes.extend([
            "CONTROLES DE NSU:",
            "Esta recuperação pontual não altera o cursor normal "
            "nem o cursor histórico.",
        ])

        return HttpResponse(
            "\n".join(partes),
            content_type="text/plain; charset=utf-8",
        )

    except NotaFiscal.DoesNotExist:
        return HttpResponse(
            "A NFS-e 27 não foi encontrada no cadastro do cliente.",
            content_type="text/plain; charset=utf-8",
            status=404,
        )

    except Exception as erro:
        logger.exception(
            "Falha na recuperação do evento da NFS-e 27."
        )

        return HttpResponse(
            "A RECUPERAÇÃO NÃO FOI CONCLUÍDA.\n\n"
            + str(erro),
            content_type="text/plain; charset=utf-8",
            status=500,
        )
