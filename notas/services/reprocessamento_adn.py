import logging

from django.db import transaction

from ..models import DocumentoADN, NotaFiscal
from .adn_service import _processar_dfe


logger = logging.getLogger(__name__)


def reprocessar_documentos_adn_armazenados(cliente, max_documentos=5):
    """
    Reprocessa XMLs de NFS-e já armazenados no banco.

    Não consulta o ADN e não altera os controles de NSU.
    Processa pequenos lotes para permitir retomada automática.
    """

    documentos = list(
        DocumentoADN.objects.filter(
            cliente=cliente,
            tipo_documento="NFSE",
            reprocessado=False,
        )
        .order_by("nsu")
        .values_list("pk", flat=True)[:max_documentos]
    )

    processados = 0
    ignorados = 0

    for documento_id in documentos:
        with transaction.atomic():
            try:
                documento = (
                    DocumentoADN.objects
                    .select_for_update()
                    .get(
                        pk=documento_id,
                        cliente=cliente,
                        reprocessado=False,
                    )
                )
            except DocumentoADN.DoesNotExist:
                continue

            # Não sobrescreve uma nota que tenha sido importada manualmente.
            nota_manual = False

            if documento.chave_acesso:
                nota_manual = NotaFiscal.objects.filter(
                    cliente=cliente,
                    chave_acesso=documento.chave_acesso,
                    origem=NotaFiscal.Origem.MANUAL,
                ).exists()

            if nota_manual:
                documento.reprocessado = True
                documento.save(update_fields=["reprocessado"])
                ignorados += 1
                continue

            item = {
                "NSU": str(documento.nsu),
                "TipoDocumento": "NFSE",
                "ChaveAcesso": documento.chave_acesso,
                "ArquivoXml": bytes(documento.conteudo_xml),
            }

            # Se ocorrer uma falha, a transação é revertida e o documento
            # continua disponível para uma nova tentativa.
            _processar_dfe(cliente, item)

            documento.reprocessado = True
            documento.save(update_fields=["reprocessado"])
            processados += 1

    restantes = DocumentoADN.objects.filter(
        cliente=cliente,
        tipo_documento="NFSE",
        reprocessado=False,
    ).count()

    return {
        "processados": processados,
        "ignorados": ignorados,
        "restantes": restantes,
        "continuar": restantes > 0,
        "chegou_ao_fim": restantes == 0,
    }
