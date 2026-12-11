from django.contrib import admin
from .models import (
    GrupoEmpresa, MembroGrupoEmpresa, ControleMensal, Parcelamento,
    ParcelaControle, DeclaracaoAnual, PerfilTributario, CredencialAcesso,
    HistoricoGestao, ContabilidadeOrdem,
)


class MembroGrupoInline(admin.TabularInline):
    model = MembroGrupoEmpresa
    extra = 0


@admin.register(GrupoEmpresa)
class GrupoEmpresaAdmin(admin.ModelAdmin):
    list_display = ("nome", "ativo")
    search_fields = ("nome",)
    inlines = [MembroGrupoInline]


@admin.register(ControleMensal)
class ControleMensalAdmin(admin.ModelAdmin):
    list_display = ("cliente", "modulo", "ano", "mes", "etapa", "status", "responsavel", "atualizado_em")
    list_filter = ("modulo", "ano", "mes", "status")
    search_fields = ("cliente__razao_social", "cliente__cnpj", "etapa", "observacao")
    readonly_fields = ("criado_em", "atualizado_em", "concluido_em")


class ParcelaInline(admin.TabularInline):
    model = ParcelaControle
    extra = 0


@admin.register(Parcelamento)
class ParcelamentoAdmin(admin.ModelAdmin):
    list_display = ("cliente", "descricao", "orgao", "identificador", "parcela_atual", "quantidade_parcelas", "ativo")
    search_fields = ("cliente__razao_social", "cliente__cnpj", "descricao", "identificador")
    inlines = [ParcelaInline]


@admin.register(DeclaracaoAnual)
class DeclaracaoAnualAdmin(admin.ModelAdmin):
    list_display = ("cliente", "tipo", "ano", "status", "prazo", "entregue_em")
    list_filter = ("tipo", "ano", "status")
    search_fields = ("cliente__razao_social", "cliente__cnpj")


@admin.register(PerfilTributario)
class PerfilTributarioAdmin(admin.ModelAdmin):
    list_display = ("cliente", "ano", "acompanha_fator_r", "anexo", "percentual_fator_r")
    list_filter = ("ano", "anexo", "acompanha_fator_r")
    search_fields = ("cliente__razao_social", "cliente__cnpj")


@admin.register(CredencialAcesso)
class CredencialAcessoAdmin(admin.ModelAdmin):
    list_display = ("sistema", "identificacao", "usuario_login", "cliente", "ativo", "atualizado_em")
    list_filter = ("ativo", "sistema")
    search_fields = ("sistema", "identificacao", "usuario_login", "cliente__razao_social")
    exclude = ("senha_cifrada",)
    readonly_fields = ("atualizado_em",)


@admin.register(HistoricoGestao)
class HistoricoGestaoAdmin(admin.ModelAdmin):
    list_display = ("criado_em", "usuario", "cliente", "modulo", "acao")
    list_filter = ("modulo", "acao")
    search_fields = ("descricao", "cliente__razao_social", "usuario__username")
    readonly_fields = ("criado_em",)


@admin.register(ContabilidadeOrdem)
class ContabilidadeOrdemAdmin(admin.ModelAdmin):
    list_display = ("ordem", "grupo_planilha", "cliente")
    list_filter = ("grupo_planilha",)
    search_fields = ("cliente__razao_social", "cliente__cnpj", "grupo_planilha")
    ordering = ("ordem",)
