from django.urls import path

from . import reprocessamento
from . import views
from . import views_importacao_automatica
from . import views_navegacao
from .views_vencimentos import central_vencimentos_procuracoes


urlpatterns = [
    path(
        "avisos/vencimentos/procuracoes/",
        central_vencimentos_procuracoes,
        name="central_vencimentos_procuracoes",
    ),
    # Navegação principal
    path(
        "",
        views_navegacao.inicio,
        name="inicio",
    ),
    path(
        "empresas/",
        views_navegacao.lista_empresas,
        name="lista_empresas",
    ),
    path(
        "empresa/<int:cliente_id>/",
        views_navegacao.area_empresa,
        name="area_empresa",
    ),

    # Dashboard antigo, mantido para compatibilidade
    path(
        "dashboard/",
        views.dashboard,
        name="dashboard",
    ),

    # Importação automática
    path(
        "adn/trazer-arquivos/",
        views_importacao_automatica.trazer_arquivos_view,
        name="trazer_arquivos",
    ),

    # Operações ADN
    path(
        "adn/consultar/",
        views.consultar_adn_view,
        name="consultar_adn",
    ),
    path(
        "adn/xmls.zip",
        views.baixar_xmls_zip,
        name="baixar_xmls_zip",
    ),
    path(
        "adn/eventos/<int:evento_id>/xml/",
        reprocessamento.baixar_xml_evento,
        name="baixar_xml_evento",
    ),
    path(
        "adn/reprocessar-xmls/",
        reprocessamento.reprocessar_xmls_adn,
        name="reprocessar_xmls",
    ),
    path(
        "adn/recuperar-historico/",
        views.recuperar_historico_view,
        name="recuperar_historico",
    ),
    path(
        "adn/reconciliar/",
        views.reconciliar_adn_view,
        name="reconciliar_adn",
    ),
    path(
        "adn/diagnostico-eventos-nota-27/",
        reprocessamento.diagnostico_eventos_nota_27,
        name="diagnostico_eventos_nota_27",
    ),
    path(
        "adn/diagnostico-dfe-nota-27/",
        reprocessamento.diagnostico_dfe_nota_27,
        name="diagnostico_dfe_nota_27",
    ),

    # Importação manual e relatórios
    path(
        "importar/",
        views.importar_xml,
        name="importar_xml",
    ),
    path(
        "excel/",
        views.exportar_excel,
        name="exportar_excel",
    ),
    path(
        "pdf/",
        views.exportar_pdf,
        name="exportar_pdf",
    ),
]
