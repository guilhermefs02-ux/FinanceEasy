import logging

from django.db import transaction
from django.db.models import Q

from ..models import (
    ControleNSU,
    ControleNSUHistorico,
    ControleNSUReconciliacao,
    DocumentoADN,
    NotaFiscal,
)
from .adn_service import (
    sincronizar_cliente_adn,
    sincronizar_historico_cliente_adn,
    reconciliar_cliente_adn,
)
from .reprocessamento_adn import (
    reprocessar_documentos_adn_armazenados,
)


logger = logging.getLogger(__name__)


def trazer_arquivos_etapa(cliente, usuario=None, iniciar_novo_ciclo=False):
    """
    Executa uma etapa da importação automática do ADN.

    Ordem:
    1. Recuperação histórica.
    2. Consulta normal de documentos novos.
    3. Reconciliação de documentos e eventos.
    4. Reprocessamento dos XMLs já armazenados.

    Cada chamada executa apenas uma etapa pequena, permitindo retomada.
    """

    try:
        with transaction.atomic():
            historico, _ = ControleNSUHistorico.objects.get_or_create(
                cliente=cliente
            )
            controle, _ = ControleNSU.objects.get_or_create(
                cliente=cliente
            )
            reconciliacao, _ = (
                ControleNSUReconciliacao.objects.get_or_create(
                    cliente=cliente
                )
            )

            if iniciar_novo_ciclo:
                # Libera novamente os XMLs ligados a notas ADN que ainda
                # estão pendentes. Isso permite uma nova validação a cada
                # novo ciclo, mesmo que uma tentativa anterior tenha marcado
                # DocumentoADN.reprocessado=True sem ativar a nota.
                notas_pendentes = NotaFiscal.objects.filter(
                    cliente=cliente,
                    origem=NotaFiscal.Origem.ADN,
                    status=NotaFiscal.Status.PENDENTE,
                )

                nsus_pendentes = notas_pendentes.filter(
                    nsu__isnull=False
                ).values_list("nsu", flat=True)

                chaves_pendentes = notas_pendentes.exclude(
                    chave_acesso=""
                ).values_list("chave_acesso", flat=True)

                DocumentoADN.objects.filter(
                    cliente=cliente,
                    tipo_documento="NFSE",
                ).filter(
                    Q(nsu__in=nsus_pendentes)
                    | Q(chave_acesso__in=chaves_pendentes)
                ).update(reprocessado=False)

                if controle.concluido and reconciliacao.concluido:
                    controle.concluido = False
                    reconciliacao.concluido = False

                    controle.save(
                        update_fields=["concluido", "data_atualizacao"]
                    )
                    reconciliacao.save(
                        update_fields=["concluido", "data_atualizacao"]
                    )

        # ETAPA 1 — Recuperação histórica
        historico.refresh_from_db()

        if not historico.concluido:
            resultado = sincronizar_historico_cliente_adn(
                cliente=cliente,
                max_lotes=1,
            )

            historico.refresh_from_db()

            return {
                "ok": True,
                "fase": "historico",
                "continuar": not historico.concluido,
                "concluido": historico.concluido,
                "mensagem": (
                    "Recuperação do histórico concluída."
                    if historico.concluido
                    else "Recuperando documentos fiscais anteriores..."
                ),
                "resultado": resultado,
            }

        # ETAPA 2 — Consulta normal de documentos novos
        controle.refresh_from_db()

        if not controle.concluido:
            resultado = sincronizar_cliente_adn(
                cliente=cliente,
                usuario=usuario,
                max_lotes=1,
            )

            if resultado.get("chegou_ao_fim"):
                controle.refresh_from_db()
                controle.concluido = True
                controle.save(
                    update_fields=["concluido", "data_atualizacao"]
                )

            controle.refresh_from_db()

            return {
                "ok": True,
                "fase": "consulta",
                "continuar": not controle.concluido,
                "concluido": controle.concluido,
                "mensagem": (
                    "Consulta de novos documentos concluída."
                    if controle.concluido
                    else "Buscando novos documentos fiscais..."
                ),
                "resultado": resultado,
            }

        # ETAPA 3 — Reconciliação automática
        reconciliacao.refresh_from_db()

        if not reconciliacao.concluido:
            resultado = reconciliar_cliente_adn(
                cliente=cliente,
                max_documentos=5,
            )

            if resultado.get("chegou_ao_fim"):
                reconciliacao.refresh_from_db()
                reconciliacao.concluido = True
                reconciliacao.save(
                    update_fields=["concluido", "data_atualizacao"]
                )

            reconciliacao.refresh_from_db()

            return {
                "ok": True,
                "fase": "reconciliacao",
                "continuar": not reconciliacao.concluido,
                "concluido": reconciliacao.concluido,
                "mensagem": (
                    "Reconciliação concluída."
                    if reconciliacao.concluido
                    else "Conferindo documentos e eventos fiscais..."
                ),
                "resultado": resultado,
            }

        # ETAPA 4 — Reprocessamento dos XMLs armazenados
        resultado = reprocessar_documentos_adn_armazenados(
            cliente=cliente,
            max_documentos=5,
        )

        if resultado["continuar"]:
            return {
                "ok": True,
                "fase": "reprocessamento",
                "continuar": True,
                "concluido": False,
                "mensagem": (
                    "Revalidando notas fiscais já recebidas..."
                ),
                "resultado": resultado,
            }

        return {
            "ok": True,
            "fase": "concluido",
            "continuar": False,
            "concluido": True,
            "mensagem": (
                "Importação e conferência dos documentos concluídas."
            ),
            "resultado": resultado,
        }

    except Exception:
        logger.exception(
            "Falha na importação automática do ADN para o cliente %s",
            cliente.pk,
        )
        raise
