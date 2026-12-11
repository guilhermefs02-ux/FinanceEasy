from django import forms
from notas.models import Cliente
from notas.escopo_clientes import clientes_considerados
from .models import (
    ControleMensal, Parcelamento, ParcelaControle, DeclaracaoAnual,
    PerfilTributario, GrupoEmpresa, MembroGrupoEmpresa, CredencialAcesso,
)


class ClienteMEIForm(forms.ModelForm):
    class Meta:
        model = Cliente
        fields = ["razao_social", "nome_fantasia", "cnpj", "ativo", "regime_tributario", "utiliza_procuracao"]
        labels = {
            "razao_social": "Razão social",
            "nome_fantasia": "Nome fantasia",
            "cnpj": "CNPJ (somente números)",
            "ativo": "Cliente ativo",
            "regime_tributario": "Regime tributário",
            "utiliza_procuracao": "Utiliza procuração",
        }
        widgets = {"cnpj": forms.TextInput(attrs={"inputmode": "numeric", "maxlength": "14"})}

    def clean_cnpj(self):
        cnpj = "".join(c for c in self.cleaned_data["cnpj"] if c.isdigit())
        if len(cnpj) != 14:
            raise forms.ValidationError("Informe um CNPJ válido com 14 números.")
        qs = Cliente.objects.filter(cnpj=cnpj)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("Já existe um cliente cadastrado com este CNPJ.")
        return cnpj

    def clean_regime_tributario(self):
        regime = self.cleaned_data.get("regime_tributario")
        # Em registros históricos importados (inclusive "Não optante"),
        # permitir manter o regime já gravado sem convertê-lo para MEI.
        if self.instance.pk and regime == self.instance.regime_tributario:
            return regime
        if regime != Cliente.RegimeTributario.MEI:
            raise forms.ValidationError("Este cadastro é exclusivo para clientes MEI.")
        return regime


class BaseForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        if "cliente" in self.fields:
            self.fields["cliente"].queryset = clientes_considerados().filter(ativo=True).order_by("razao_social")


class ControleMensalForm(BaseForm):
    class Meta:
        model = ControleMensal
        fields = ["cliente", "modulo", "ano", "mes", "etapa", "status", "responsavel", "email_destino", "imposto", "referencia_externa", "codigo_interno", "regime_tributario", "origem_documento", "arquivo_referencia", "prazo", "observacao"]
        widgets = {"prazo": forms.DateInput(attrs={"type": "date"}), "observacao": forms.Textarea(attrs={"rows": 3})}


class ParcelamentoForm(BaseForm):
    class Meta:
        model = Parcelamento
        fields = ["cliente", "descricao", "orgao", "identificador", "quantidade_parcelas", "parcela_atual", "data_inicio", "ativo", "observacao"]
        widgets = {"data_inicio": forms.DateInput(attrs={"type": "date"}), "observacao": forms.Textarea(attrs={"rows": 3})}


class ParcelaControleForm(BaseForm):
    class Meta:
        model = ParcelaControle
        fields = ["numero", "competencia", "vencimento", "valor", "status", "data_emissao", "data_envio", "data_pagamento", "observacao"]
        widgets = {"competencia": forms.DateInput(attrs={"type": "date"}), "vencimento": forms.DateInput(attrs={"type": "date"}), "data_emissao": forms.DateInput(attrs={"type": "date"}), "data_envio": forms.DateInput(attrs={"type": "date"}), "data_pagamento": forms.DateInput(attrs={"type": "date"}), "observacao": forms.Textarea(attrs={"rows": 3})}


class DeclaracaoAnualForm(BaseForm):
    class Meta:
        model = DeclaracaoAnual
        fields = ["cliente", "tipo", "ano", "status", "protocolo", "prazo", "entregue_em", "observacao"]
        widgets = {"prazo": forms.DateInput(attrs={"type": "date"}), "entregue_em": forms.DateInput(attrs={"type": "date"}), "observacao": forms.Textarea(attrs={"rows": 3})}


class PerfilTributarioForm(BaseForm):
    class Meta:
        model = PerfilTributario
        fields = ["cliente", "ano", "acompanha_fator_r", "anexo", "percentual_fator_r", "observacao"]
        widgets = {"observacao": forms.Textarea(attrs={"rows": 3})}


class GrupoEmpresaForm(BaseForm):
    class Meta:
        model = GrupoEmpresa
        fields = ["nome", "descricao", "ativo"]
        widgets = {"descricao": forms.Textarea(attrs={"rows": 3})}


class MembroGrupoEmpresaForm(BaseForm):
    class Meta:
        model = MembroGrupoEmpresa
        fields = ["cliente", "identificacao", "principal"]


class CredencialAcessoForm(BaseForm):
    senha = forms.CharField(required=False, widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}), label="Senha (armazenada criptografada)")

    class Meta:
        model = CredencialAcesso
        fields = ["cliente", "sistema", "identificacao", "usuario_login", "observacao", "ativo"]
        widgets = {"observacao": forms.Textarea(attrs={"rows": 3})}

    def save(self, commit=True, usuario=None):
        obj = super().save(commit=False)
        senha = self.cleaned_data.get("senha")
        if senha:
            obj.definir_senha(senha)
        if usuario and usuario.is_authenticated:
            obj.atualizado_por = usuario
        if commit:
            obj.save()
        return obj

class GerarControlesForm(forms.Form):
    modulo = forms.ChoiceField(choices=ControleMensal.Modulo.choices, label="Ferramenta")
    ano = forms.IntegerField(min_value=2000, max_value=2100, initial=2026, label="Ano")
    mes_inicio = forms.IntegerField(min_value=1, max_value=12, initial=1, label="Mês inicial")
    mes_fim = forms.IntegerField(min_value=1, max_value=12, initial=12, label="Mês final")
    empresas = forms.ModelMultipleChoiceField(queryset=clientes_considerados().filter(ativo=True).order_by("razao_social"), required=False, label="Empresas específicas (vazio = todas as empresas da relação oficial)", widget=forms.SelectMultiple(attrs={"size": 8}))
    etapas = forms.CharField(required=False, label="Etapas (uma por linha; vazio = etapas sugeridas)", widget=forms.Textarea(attrs={"rows": 5}), help_text="DAS: Lançamento XML, DAS/DARF, MIT e Reinf, Enviado ao cliente. Você pode personalizar.")


class PlanilhaUploadForm(forms.Form):
    arquivo = forms.FileField(label="Planilha Excel (.xlsx)")

    def clean_arquivo(self):
        arquivo = self.cleaned_data["arquivo"]
        if not arquivo.name.lower().endswith(".xlsx"):
            raise forms.ValidationError("Envie um arquivo Excel no formato .xlsx.")
        if arquivo.size > 25 * 1024 * 1024:
            raise forms.ValidationError("O arquivo deve ter no máximo 25 MB.")
        return arquivo
