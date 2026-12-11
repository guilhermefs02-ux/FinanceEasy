import logging

from django import forms
from django.contrib import admin, messages
from django.db.models import Count
from django.http import HttpResponseNotAllowed, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils import timezone

from .models import (
    Cliente,
    CertificadoDigital,
    Procuracao,
    ControleNSU,
    NotaFiscal,
    EventoFiscal,
    Sincronizacao,
    DocumentoADN,
)
from .services.procuracao_adn import (
    ErroConsultaProcuracao,
    ErroInfraestruturaProcuracao,
    obter_certificado_contador,
    verificar_procuracao_cliente,
)
from .services.certificado_crypto import (
    criptografar_certificado,
    obter_fernet,
    ErroCriptografiaCertificado,
)


logger = logging.getLogger(__name__)


class CertificadoDigitalForm(forms.ModelForm):
    cnpj_titular = forms.CharField(
        label="CPF/CNPJ do titular",
        max_length=14,
        help_text="Contador/procurador: CPF com 11 dígitos. Rennove/cliente: CNPJ com 14 dígitos.",
    )
    arquivo_pfx = forms.FileField(
        label="Arquivo do certificado A1 (.pfx/.p12)",
        required=False,
        help_text="O arquivo será criptografado antes de ser armazenado.",
    )
    senha_pfx = forms.CharField(
        label="Senha do certificado A1",
        required=False,
        strip=False,
        widget=forms.PasswordInput(render_value=False),
        help_text="A senha não será exibida novamente nem armazenada em texto puro.",
    )

    class Meta:
        model = CertificadoDigital
        fields = (
            "tipo_titular",
            "cliente",
            "identificacao",
            "cnpj_titular",
            "validade_inicio",
            "validade_fim",
            "ativo",
        )

    def clean(self):
        dados = super().clean()
        arquivo = dados.get("arquivo_pfx")
        senha = dados.get("senha_pfx")

        if not self.instance.pk and not arquivo:
            self.add_error("arquivo_pfx", "Selecione o arquivo PFX do certificado.")

        if arquivo and not senha:
            self.add_error("senha_pfx", "Informe a senha do certificado.")

        if senha and not arquivo and not self.instance.pk:
            self.add_error("arquivo_pfx", "Selecione o arquivo PFX.")

        tipo_titular = dados.get("tipo_titular")
        cliente = dados.get("cliente")
        if tipo_titular in (
            CertificadoDigital.TipoTitular.RENNOVE,
            CertificadoDigital.TipoTitular.CONTADOR,
        ) and cliente:
            self.add_error(
                "cliente",
                "Para certificado central da Rennove/contador, deixe a empresa em branco.",
            )
        if tipo_titular == CertificadoDigital.TipoTitular.CLIENTE and not cliente:
            self.add_error("cliente", "Selecione a empresa titular do certificado.")

        if arquivo and senha:
            try:
                obter_fernet()
            except ErroCriptografiaCertificado as erro:
                self.add_error("arquivo_pfx", str(erro))

        documento = "".join(
            c for c in str(dados.get("cnpj_titular") or "") if c.isdigit()
        )
        if tipo_titular == CertificadoDigital.TipoTitular.CONTADOR:
            if len(documento) != 11:
                self.add_error(
                    "cnpj_titular",
                    "Para contador/procurador, informe o CPF com 11 dígitos.",
                )
        elif len(documento) != 14:
            self.add_error(
                "cnpj_titular",
                "Para Rennove ou cliente, informe o CNPJ com 14 dígitos.",
            )
        else:
            dados["cnpj_titular"] = documento
        if len(documento) in (11, 14):
            dados["cnpj_titular"] = documento

        return dados

    def save(self, commit=True):
        objeto = super().save(commit=False)
        arquivo = self.cleaned_data.get("arquivo_pfx")
        senha = self.cleaned_data.get("senha_pfx")

        if arquivo and senha:
            pfx_bytes = arquivo.read()
            pfx_criptografado, senha_criptografada = criptografar_certificado(
                pfx_bytes,
                senha,
            )
            objeto.arquivo_pfx_criptografado = pfx_criptografado
            objeto.senha_criptografada = senha_criptografada

        if commit:
            objeto.save()
            self.save_m2m()
        return objeto


def sincronizar_procuracao_confirmada(cliente, certificado, detalhe=""):
    """
    Cria ou reativa o registro de Procuração quando o ADN confirmou
    a autorização. Não inventa datas de validade.
    """
    procuracao = (
        Procuracao.objects
        .filter(cliente=cliente, certificado=certificado)
        .order_by("id")
        .first()
    )

    identificacao = f"Procuração confirmada pelo ADN - {cliente.cnpj}"
    observacoes = (
        "Autorização por procuração confirmada automaticamente pelo ADN. "
        "As datas de validade não foram informadas pela consulta."
    )
    if detalhe:
        observacoes += f" Detalhe da consulta: {detalhe}"

    if procuracao:
        campos = []
        if not procuracao.identificacao:
            procuracao.identificacao = identificacao
            campos.append("identificacao")
        if not procuracao.observacoes:
            procuracao.observacoes = observacoes
            campos.append("observacoes")
        if not procuracao.ativo:
            procuracao.ativo = True
            campos.append("ativo")
        if campos:
            procuracao.save(update_fields=campos)
        return procuracao, False

    procuracao = Procuracao.objects.create(
        cliente=cliente,
        certificado=certificado,
        identificacao=identificacao,
        ativo=True,
        observacoes=observacoes,
    )
    return procuracao, True


@admin.register(Cliente)
class ClienteAdmin(admin.ModelAdmin):
    change_list_template = "admin/notas/cliente/change_list.html"
    list_display = (
        "razao_social",
        "nome_fantasia",
        "cnpj",
        "ativo",
        "regime_tributario",
        "status_procuracao",
        "utiliza_procuracao",
        "data_consulta_procuracao",
        "data_cadastro",
    )
    search_fields = ("razao_social", "nome_fantasia", "cnpj")
    list_filter = ("ativo", "regime_tributario", "status_procuracao", "utiliza_procuracao")
    ordering = ("razao_social",)

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                "verificar-procuracoes/",
                self.admin_site.admin_view(self.verificar_procuracoes_view),
                name="notas_cliente_verificar_procuracoes",
            ),
            path(
                "verificar-procuracoes/proximo/",
                self.admin_site.admin_view(self.verificar_procuracoes_proximo),
                name="notas_cliente_verificar_procuracoes_proximo",
            ),
            path(
                "verificar-procuracoes/reiniciar/",
                self.admin_site.admin_view(self.verificar_procuracoes_reiniciar),
                name="notas_cliente_verificar_procuracoes_reiniciar",
            ),
            path(
                "<int:object_id>/verificar-procuracao/",
                self.admin_site.admin_view(self.verificar_procuracao_individual),
                name="notas_cliente_verificar_procuracao_individual",
            ),
        ]
        return custom_urls + urls

    def verificar_procuracao_individual(self, request, object_id):
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])

        cliente = get_object_or_404(Cliente, pk=object_id)

        if not cliente.ativo:
            self.message_user(
                request,
                "Não é possível consultar uma empresa inativa.",
                level=messages.ERROR,
            )
            return redirect(
                reverse("admin:notas_cliente_change", args=[cliente.pk])
            )

        try:
            certificado = obter_certificado_contador()
            status, detalhe = verificar_procuracao_cliente(
                cliente,
                certificado=certificado,
            )

        except ErroInfraestruturaProcuracao as erro:
            logger.warning(
                "Falha de infraestrutura ao verificar procuração individual do cliente %s: %s",
                cliente.pk,
                erro,
            )
            cliente.status_procuracao = Cliente.StatusProcuracao.ERRO
            cliente.data_consulta_procuracao = timezone.now()
            cliente.detalhe_consulta_procuracao = str(erro)
            cliente.save(update_fields=[
                "status_procuracao",
                "data_consulta_procuracao",
                "detalhe_consulta_procuracao",
            ])
            self.message_user(
                request,
                "A consulta foi interrompida por uma falha de certificado ou comunicação. "
                "O valor de utiliza procuração foi preservado.",
                level=messages.WARNING,
            )

        except ErroConsultaProcuracao as erro:
            logger.info(
                "Consulta individual inconclusiva para o cliente %s: %s",
                cliente.pk,
                erro,
            )
            cliente.status_procuracao = Cliente.StatusProcuracao.ERRO
            cliente.data_consulta_procuracao = timezone.now()
            cliente.detalhe_consulta_procuracao = str(erro)
            cliente.save(update_fields=[
                "status_procuracao",
                "data_consulta_procuracao",
                "detalhe_consulta_procuracao",
            ])
            self.message_user(
                request,
                "O ADN não permitiu concluir a verificação. "
                "O valor de utiliza procuração foi preservado.",
                level=messages.WARNING,
            )

        except Exception:
            logger.exception(
                "Falha inesperada na consulta individual do cliente %s.",
                cliente.pk,
            )
            cliente.status_procuracao = Cliente.StatusProcuracao.ERRO
            cliente.data_consulta_procuracao = timezone.now()
            cliente.detalhe_consulta_procuracao = (
                "A consulta não pôde ser concluída devido a uma falha inesperada. "
                "O resultado precisa ser verificado pela equipe."
            )
            cliente.save(update_fields=[
                "status_procuracao",
                "data_consulta_procuracao",
                "detalhe_consulta_procuracao",
            ])
            self.message_user(
                request,
                "Ocorreu uma falha inesperada. O valor de utiliza procuração foi preservado.",
                level=messages.ERROR,
            )

        else:
            cliente.status_procuracao = status
            cliente.data_consulta_procuracao = timezone.now()
            cliente.detalhe_consulta_procuracao = detalhe

            campos_atualizados = [
                "status_procuracao",
                "data_consulta_procuracao",
                "detalhe_consulta_procuracao",
            ]

            if status == Cliente.StatusProcuracao.ATIVA:
                cliente.utiliza_procuracao = True
                campos_atualizados.append("utiliza_procuracao")
                mensagem = "O ADN confirmou a autorização por procuração."
                nivel = messages.SUCCESS

            elif status == Cliente.StatusProcuracao.SEM_ATIVA:
                cliente.utiliza_procuracao = False
                campos_atualizados.append("utiliza_procuracao")
                mensagem = "O ADN não identificou autorização por procuração."
                nivel = messages.WARNING

            else:
                mensagem = "A consulta não foi conclusiva. O valor anterior foi preservado."
                nivel = messages.WARNING

            cliente.save(update_fields=campos_atualizados)

            if status == Cliente.StatusProcuracao.ATIVA:
                _, criada = sincronizar_procuracao_confirmada(
                    cliente,
                    certificado,
                    detalhe,
                )
                mensagem += (
                    " O registro foi incluído em Procurações."
                    if criada
                    else " O registro em Procurações já existia e foi sincronizado."
                )

            self.message_user(request, mensagem, level=nivel)

        return redirect(
            reverse("admin:notas_cliente_change", args=[cliente.pk])
        )

    def verificar_procuracoes_view(self, request):
        clientes_ativos = Cliente.objects.filter(ativo=True)
        totais = clientes_ativos.aggregate(
            total=Count("id"),
        )
        contexto = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": "Verificação de procurações no ADN",
            "total_clientes": totais["total"] or 0,
            "pendentes": clientes_ativos.filter(
                status_procuracao=Cliente.StatusProcuracao.NAO_CONSULTADA
            ).count(),
            "url_proximo": reverse("admin:notas_cliente_verificar_procuracoes_proximo"),
            "url_reiniciar": reverse("admin:notas_cliente_verificar_procuracoes_reiniciar"),
            "url_clientes": reverse("admin:notas_cliente_changelist"),
        }
        return render(
            request,
            "admin/notas/cliente/verificar_procuracoes.html",
            contexto,
        )

    def verificar_procuracoes_proximo(self, request):
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])

        try:
            certificado = obter_certificado_contador()
        except ErroConsultaProcuracao as erro:
            return JsonResponse({"erro_geral": str(erro)}, status=400)

        cliente = Cliente.objects.filter(
            ativo=True,
            status_procuracao=Cliente.StatusProcuracao.NAO_CONSULTADA,
        ).order_by("id").first()

        if not cliente:
            return JsonResponse({"concluido": True})

        try:
            status, detalhe = verificar_procuracao_cliente(
                cliente,
                certificado=certificado,
            )
        except ErroInfraestruturaProcuracao as erro:
            return JsonResponse({"erro_geral": str(erro)}, status=503)
        except ErroConsultaProcuracao as erro:
            status = Cliente.StatusProcuracao.ERRO
            detalhe = str(erro)
        except Exception:
            logger.exception(
                "Falha inesperada na verificação de procuração do cliente %s.",
                cliente.pk,
            )
            status = Cliente.StatusProcuracao.ERRO
            detalhe = (
                "A consulta não pôde ser concluída devido a uma falha inesperada. "
                "O resultado precisa ser verificado pela equipe."
            )

        cliente.status_procuracao = status
        cliente.data_consulta_procuracao = timezone.now()
        cliente.detalhe_consulta_procuracao = detalhe

        campos_atualizados = [
            "status_procuracao",
            "data_consulta_procuracao",
            "detalhe_consulta_procuracao",
        ]

        if status == Cliente.StatusProcuracao.ATIVA:
            cliente.utiliza_procuracao = True
            campos_atualizados.append("utiliza_procuracao")

        elif status == Cliente.StatusProcuracao.SEM_ATIVA:
            cliente.utiliza_procuracao = False
            campos_atualizados.append("utiliza_procuracao")

        cliente.save(update_fields=campos_atualizados)

        procuracao_criada = False
        if status == Cliente.StatusProcuracao.ATIVA:
            _, procuracao_criada = sincronizar_procuracao_confirmada(
                cliente,
                certificado,
                detalhe,
            )

        pendentes = Cliente.objects.filter(
            ativo=True,
            status_procuracao=Cliente.StatusProcuracao.NAO_CONSULTADA,
        ).count()

        return JsonResponse({
            "concluido": pendentes == 0,
            "cliente": cliente.razao_social,
            "cnpj": cliente.cnpj,
            "status": cliente.get_status_procuracao_display(),
            "codigo_status": status,
            "detalhe": detalhe,
            "utiliza_procuracao": cliente.utiliza_procuracao,
            "procuracao_sincronizada": status == Cliente.StatusProcuracao.ATIVA,
            "procuracao_criada": procuracao_criada,
            "pendentes": pendentes,
        })

    def verificar_procuracoes_reiniciar(self, request):
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])

        atualizados = Cliente.objects.filter(ativo=True).update(
            status_procuracao=Cliente.StatusProcuracao.NAO_CONSULTADA,
            data_consulta_procuracao=None,
            detalhe_consulta_procuracao="",
        )
        return JsonResponse({"reiniciados": atualizados})


@admin.register(CertificadoDigital)
class CertificadoDigitalAdmin(admin.ModelAdmin):
    form = CertificadoDigitalForm
    list_display = (
        "identificacao",
        "tipo_titular",
        "cliente",
        "cnpj_titular",
        "validade_fim",
        "ativo",
    )
    search_fields = ("identificacao", "cnpj_titular", "cliente__razao_social")
    list_filter = ("tipo_titular", "ativo")
    readonly_fields = ("data_cadastro",)
    fields = (
        "tipo_titular",
        "cliente",
        "identificacao",
        "cnpj_titular",
        "validade_inicio",
        "validade_fim",
        "ativo",
        "arquivo_pfx",
        "senha_pfx",
        "data_cadastro",
    )


@admin.register(NotaFiscal)
class NotaFiscalAdmin(admin.ModelAdmin):
    list_display = (
        "numero",
        "cliente",
        "prestador",
        "cnpj_prestador",
        "data_emissao",
        "valor_servicos",
        "status",
        "origem",
    )
    search_fields = (
        "numero",
        "chave_acesso",
        "prestador",
        "tomador",
        "cnpj_prestador",
        "cnpj_tomador",
        "cliente__razao_social",
        "cliente__cnpj",
    )
    list_filter = ("status", "origem", "data_emissao", "cliente")
    ordering = ("-data_emissao",)
    readonly_fields = ("data_importacao", "data_atualizacao")


@admin.register(Procuracao)
class ProcuracaoAdmin(admin.ModelAdmin):
    change_list_template = "admin/notas/procuracao/change_list.html"
    list_display = (
        "identificacao",
        "cliente",
        "certificado",
        "validade_inicio",
        "validade_fim",
        "ativo",
    )
    search_fields = ("identificacao", "cliente__razao_social", "cliente__cnpj")
    list_filter = ("ativo", "validade_fim")
    readonly_fields = ("data_cadastro",)

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                "sincronizar-clientes-adn/",
                self.admin_site.admin_view(self.sincronizar_clientes_adn),
                name="notas_procuracao_sincronizar_clientes_adn",
            ),
        ]
        return custom_urls + urls

    def sincronizar_clientes_adn(self, request):
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])

        try:
            certificado = obter_certificado_contador()
        except ErroConsultaProcuracao as erro:
            self.message_user(request, str(erro), level=messages.ERROR)
            return redirect("admin:notas_procuracao_changelist")

        clientes = Cliente.objects.filter(
            ativo=True,
            status_procuracao=Cliente.StatusProcuracao.ATIVA,
        ).order_by("razao_social")

        criadas = 0
        existentes = 0
        for cliente in clientes.iterator():
            _, criada = sincronizar_procuracao_confirmada(
                cliente,
                certificado,
                cliente.detalhe_consulta_procuracao,
            )
            if criada:
                criadas += 1
            else:
                existentes += 1

        self.message_user(
            request,
            (
                f"Sincronização concluída: {criadas} procuração(ões) adicionada(s) "
                f"e {existentes} já existente(s) conferida(s)."
            ),
            level=messages.SUCCESS,
        )
        return redirect("admin:notas_procuracao_changelist")


@admin.register(ControleNSU)
class ControleNSUAdmin(admin.ModelAdmin):
    list_display = (
        "cliente",
        "ultimo_nsu_processado",
        "ultima_consulta",
        "data_atualizacao",
    )
    search_fields = ("cliente__razao_social", "cliente__cnpj")
    readonly_fields = ("data_atualizacao",)


@admin.register(EventoFiscal)
class EventoFiscalAdmin(admin.ModelAdmin):
    list_display = (
        "cliente",
        "nsu",
        "tipo_evento",
        "chave_acesso",
        "data_evento",
        "nota_fiscal",
    )
    search_fields = ("chave_acesso", "tipo_evento", "cliente__razao_social", "cliente__cnpj")
    list_filter = ("tipo_evento", "data_evento", "cliente")
    readonly_fields = ("data_importacao",)


@admin.register(Sincronizacao)
class SincronizacaoAdmin(admin.ModelAdmin):
    list_display = (
        "cliente",
        "status",
        "nsu_inicial",
        "nsu_final",
        "quantidade_documentos",
        "quantidade_notas",
        "quantidade_eventos",
        "quantidade_erros",
        "data_inicio",
        "data_conclusao",
    )
    search_fields = ("cliente__razao_social", "cliente__cnpj", "mensagem_erro")
    list_filter = ("status", "data_inicio", "cliente")
    readonly_fields = ("data_inicio", "data_conclusao")


@admin.register(DocumentoADN)
class DocumentoADNAdmin(admin.ModelAdmin):
    list_display = ("cliente", "nsu", "chave_acesso", "tipo_documento", "data_geracao")
    search_fields = ("cliente__razao_social", "cliente__cnpj", "chave_acesso", "nsu")
    list_filter = ("tipo_documento", "data_geracao", "cliente")
    readonly_fields = (
        "cliente",
        "nsu",
        "chave_acesso",
        "tipo_documento",
        "nome_arquivo",
        "data_geracao",
        "data_importacao",
    )
    fields = readonly_fields
