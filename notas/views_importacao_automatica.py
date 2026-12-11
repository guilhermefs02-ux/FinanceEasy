import logging

from django.contrib.auth.decorators import user_passes_test
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_POST

from .models import Cliente, Sincronizacao
from .services.importacao_automatica import trazer_arquivos_etapa


logger = logging.getLogger(__name__)


def _preparar_resposta_json(valor):
    """
    Converte objetos Sincronizacao em dados compatíveis com JSON.
    Preserva os resultados e contagens do processamento.
    """

    if isinstance(valor, Sincronizacao):
        return {
            "id": valor.pk,
            "status": valor.status,
            "nsu_inicial": valor.nsu_inicial,
            "nsu_final": valor.nsu_final,
            "quantidade_documentos": valor.quantidade_documentos,
            "quantidade_notas": valor.quantidade_notas,
            "quantidade_eventos": valor.quantidade_eventos,
            "quantidade_erros": valor.quantidade_erros,
        }

    if isinstance(valor, dict):
        return {
            chave: _preparar_resposta_json(item)
            for chave, item in valor.items()
        }

    if isinstance(valor, (list, tuple)):
        return [
            _preparar_resposta_json(item)
            for item in valor
        ]

    return valor


@require_POST
@user_passes_test(
    lambda usuario: usuario.is_authenticated and usuario.is_staff
)
def trazer_arquivos_view(request):
    cliente_id = request.POST.get("cliente_id")

    try:
        cliente_id = int(cliente_id)
    except (TypeError, ValueError):
        return JsonResponse(
            {
                "ok": False,
                "continuar": False,
                "mensagem": "Selecione uma empresa válida.",
            },
            status=400,
        )

    cliente = get_object_or_404(Cliente, pk=cliente_id)

    try:
        resultado = trazer_arquivos_etapa(
            cliente=cliente,
            usuario=request.user,
            iniciar_novo_ciclo=(
                request.POST.get("iniciar_novo_ciclo") == "1"
            ),
        )

        resultado = _preparar_resposta_json(resultado)

        return JsonResponse(resultado)

    except Exception:
        logger.exception(
            "Erro na view de importação automática. Cliente: %s",
            cliente.pk,
        )

        return JsonResponse(
            {
                "ok": False,
                "continuar": False,
                "mensagem": (
                    "Não foi possível concluir esta etapa. "
                    "A equipe responsável poderá verificar o ocorrido."
                ),
            },
            status=500,
        )
