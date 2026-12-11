from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from notas.models import Cliente


class GrupoEmpresa(models.Model):
    nome = models.CharField(max_length=180, unique=True)
    descricao = models.TextField(blank=True)
    empresas = models.ManyToManyField(Cliente, through="MembroGrupoEmpresa", related_name="grupos_gestao", blank=True)
    ativo = models.BooleanField(default=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["nome"]
        verbose_name = "Grupo empresarial"
        verbose_name_plural = "Grupos empresariais"

    def __str__(self):
        return self.nome


class MembroGrupoEmpresa(models.Model):
    grupo = models.ForeignKey(GrupoEmpresa, on_delete=models.CASCADE, related_name="membros")
    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, related_name="vinculos_grupo_gestao")
    identificacao = models.CharField(max_length=80, blank=True, help_text="Ex.: matriz, filial, unidade")
    principal = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["grupo", "cliente"], name="gestao_grupo_cliente_uniq")]
        verbose_name = "Empresa do grupo"
        verbose_name_plural = "Empresas dos grupos"

    def __str__(self):
        return f"{self.grupo} — {self.cliente}"


class ControleMensal(models.Model):
    class Modulo(models.TextChoices):
        CONTABILIDADE = "CONTABILIDADE", "Contabilidade"
        DAS = "DAS", "DAS / MIT / DARF"
        EFD_REINF = "EFD_REINF", "EFD-Reinf"
        MEI = "MEI", "MEI"
        ARQUIVOS = "ARQUIVOS", "Documentos e arquivos"

    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, related_name="controles_gestao")
    modulo = models.CharField(max_length=20, choices=Modulo.choices, db_index=True)
    ano = models.PositiveSmallIntegerField(db_index=True)
    mes = models.PositiveSmallIntegerField(db_index=True)
    etapa = models.CharField(max_length=100, default="GERAL", help_text="Etapa independente, por exemplo: Lançamento XML, DAS/DARF, MIT/Reinf, envio ao cliente")
    status = models.CharField(max_length=80, default="PENDENTE", db_index=True, help_text="Mantém os status usados pelo escritório: OK, SM, ENVIADO, EMITIDO, NÃO OP etc.")
    responsavel = models.CharField(max_length=150, blank=True)
    email_destino = models.EmailField(blank=True)
    imposto = models.CharField(max_length=120, blank=True)
    referencia_externa = models.CharField(max_length=120, blank=True, help_text="Código ou referência legada, quando houver")
    codigo_interno = models.CharField(max_length=40, blank=True, help_text="Código interno utilizado no escritório")
    regime_tributario = models.CharField(max_length=80, blank=True, help_text="Regime no contexto daquela competência")
    origem_documento = models.CharField(max_length=120, blank=True, help_text="Ex.: XML, PMFI, NFE/NFSE")
    arquivo_referencia = models.CharField(max_length=255, blank=True, help_text="Nome ou referência do arquivo/documento")
    prazo = models.DateField(null=True, blank=True)
    concluido_em = models.DateTimeField(null=True, blank=True)
    observacao = models.TextField(blank=True)
    atualizado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="controles_gestao_atualizados")
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-ano", "-mes", "cliente__razao_social", "modulo", "etapa"]
        constraints = [models.UniqueConstraint(fields=["cliente", "modulo", "ano", "mes", "etapa"], name="gestao_controle_mensal_uniq")]
        indexes = [models.Index(fields=["modulo", "ano", "mes", "status"], name="gestao_ctrl_mod_ano_mes_idx")]
        verbose_name = "Controle mensal"
        verbose_name_plural = "Controles mensais"

    def __str__(self):
        return f"{self.cliente.razao_social} — {self.get_modulo_display()} — {self.mes:02d}/{self.ano} — {self.etapa}"

    def save(self, *args, **kwargs):
        if self.status.upper() in {"OK", "ENVIADO", "EMITIDO", "LIQUIDADO", "CONCLUÍDO", "CONCLUIDO"} and not self.concluido_em:
            self.concluido_em = timezone.now()
        elif self.status.upper() not in {"OK", "ENVIADO", "EMITIDO", "LIQUIDADO", "CONCLUÍDO", "CONCLUIDO"}:
            self.concluido_em = None
        super().save(*args, **kwargs)


class Parcelamento(models.Model):
    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, related_name="parcelamentos_gestao")
    descricao = models.CharField(max_length=255)
    orgao = models.CharField(max_length=100, blank=True, help_text="Ex.: Receita Federal, PGFN, SISPAR, e-CAC")
    identificador = models.CharField(max_length=120, blank=True)
    quantidade_parcelas = models.PositiveIntegerField(default=0)
    parcela_atual = models.PositiveIntegerField(default=0)
    data_inicio = models.DateField(null=True, blank=True)
    ativo = models.BooleanField(default=True)
    observacao = models.TextField(blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["cliente__razao_social", "descricao"]
        verbose_name = "Parcelamento"
        verbose_name_plural = "Parcelamentos"

    def __str__(self):
        return f"{self.cliente.razao_social} — {self.descricao}"


class ParcelaControle(models.Model):
    class Status(models.TextChoices):
        PENDENTE = "PENDENTE", "Pendente"
        EMITIDO = "EMITIDO", "Emitido"
        ENVIADO = "ENVIADO", "Enviado ao cliente"
        PAGO = "PAGO", "Pago"
        LIQUIDADO = "LIQUIDADO", "Liquidado"
        ATRASADO = "ATRASADO", "Atrasado"
        RESCINDIDO = "RESCINDIDO", "Rescindido"

    parcelamento = models.ForeignKey(Parcelamento, on_delete=models.CASCADE, related_name="parcelas")
    numero = models.PositiveIntegerField(default=1)
    competencia = models.DateField(help_text="Use o primeiro dia do mês de referência")
    vencimento = models.DateField(null=True, blank=True)
    valor = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    status = models.CharField(max_length=80, default="PENDENTE", help_text="Texto livre para preservar os status e observações usados no escritório")
    data_emissao = models.DateField(null=True, blank=True)
    data_envio = models.DateField(null=True, blank=True)
    data_pagamento = models.DateField(null=True, blank=True)
    observacao = models.TextField(blank=True)
    atualizado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["competencia", "numero"]
        constraints = [models.UniqueConstraint(fields=["parcelamento", "numero", "competencia"], name="gestao_parcela_competencia_uniq")]
        verbose_name = "Parcela de parcelamento"
        verbose_name_plural = "Parcelas de parcelamentos"

    def __str__(self):
        return f"{self.parcelamento} — parcela {self.numero}"


class DeclaracaoAnual(models.Model):
    class Tipo(models.TextChoices):
        DIMOB = "DIMOB", "DIMOB"
        DMED = "DMED", "DMED"
        OUTRA = "OUTRA", "Outra declaração"

    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, related_name="declaracoes_gestao")
    tipo = models.CharField(max_length=10, choices=Tipo.choices)
    ano = models.PositiveSmallIntegerField(db_index=True)
    status = models.CharField(max_length=80, default="PENDENTE")
    protocolo = models.CharField(max_length=120, blank=True)
    prazo = models.DateField(null=True, blank=True)
    entregue_em = models.DateField(null=True, blank=True)
    observacao = models.TextField(blank=True)
    atualizado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-ano", "tipo", "cliente__razao_social"]
        constraints = [models.UniqueConstraint(fields=["cliente", "tipo", "ano"], name="gestao_declaracao_ano_uniq")]
        verbose_name = "Declaração anual"
        verbose_name_plural = "Declarações anuais"

    def __str__(self):
        return f"{self.get_tipo_display()} {self.ano} — {self.cliente.razao_social}"


class PerfilTributario(models.Model):
    class Anexo(models.TextChoices):
        III = "III", "Anexo III"
        IV = "IV", "Anexo IV"
        V = "V", "Anexo V"
        NAO_APLICA = "NA", "Não se aplica"

    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, related_name="perfis_tributarios_gestao")
    ano = models.PositiveSmallIntegerField(db_index=True)
    acompanha_fator_r = models.BooleanField(default=False)
    anexo = models.CharField(max_length=3, choices=Anexo.choices, default=Anexo.NAO_APLICA)
    percentual_fator_r = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    observacao = models.TextField(blank=True)
    atualizado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-ano", "cliente__razao_social"]
        constraints = [models.UniqueConstraint(fields=["cliente", "ano"], name="gestao_perfil_tributario_ano_uniq")]
        verbose_name = "Perfil tributário"
        verbose_name_plural = "Perfis tributários"

    def __str__(self):
        return f"{self.cliente.razao_social} — {self.ano} — {self.get_anexo_display()}"


class CredencialAcesso(models.Model):
    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, related_name="credenciais_gestao", null=True, blank=True)
    sistema = models.CharField(max_length=150)
    identificacao = models.CharField(max_length=180, blank=True, help_text="Nome da conta ou titular, sem incluir senha")
    usuario_login = models.CharField(max_length=180, blank=True)
    senha_cifrada = models.TextField(blank=True, editable=False)
    observacao = models.TextField(blank=True)
    ativo = models.BooleanField(default=True)
    atualizado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sistema", "identificacao"]
        verbose_name = "Credencial protegida"
        verbose_name_plural = "Credenciais protegidas"

    def __str__(self):
        return f"{self.sistema} — {self.identificacao or self.usuario_login}"

    @staticmethod
    def _fernet():
        key = getattr(settings, "GESTAO_CREDENTIALS_KEY", "")
        if not key:
            raise ValidationError("Cofre desativado: configure GESTAO_CREDENTIALS_KEY no ambiente do servidor.")
        try:
            return Fernet(key.encode() if isinstance(key, str) else key)
        except Exception as exc:
            raise ValidationError("A chave GESTAO_CREDENTIALS_KEY não é uma chave Fernet válida.") from exc

    def definir_senha(self, senha):
        self.senha_cifrada = self._fernet().encrypt(senha.encode("utf-8")).decode("ascii") if senha else ""

    def revelar_senha(self):
        if not self.senha_cifrada:
            return ""
        try:
            return self._fernet().decrypt(self.senha_cifrada.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise ValidationError("Não foi possível descriptografar a credencial. Verifique a chave configurada.") from exc


class ContabilidadeOrdem(models.Model):
    """Ordem e grupo visual da aba CONTABILIDADE 2026 da planilha-fonte."""
    cliente = models.OneToOneField(Cliente, on_delete=models.PROTECT, related_name="ordem_contabilidade_gestao")
    grupo_planilha = models.CharField(max_length=180, blank=True)
    ordem = models.PositiveIntegerField(default=0, db_index=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["ordem", "cliente__razao_social"]
        verbose_name = "Ordem da contabilidade"
        verbose_name_plural = "Ordem da contabilidade"

    def __str__(self):
        return f"{self.grupo_planilha} — {self.cliente.razao_social}"


class HistoricoGestao(models.Model):
    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, related_name="historico_gestao", null=True, blank=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    modulo = models.CharField(max_length=40)
    acao = models.CharField(max_length=80)
    descricao = models.TextField()
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-criado_em"]
        verbose_name = "Histórico da gestão"
        verbose_name_plural = "Históricos da gestão"

    def __str__(self):
        return f"{self.modulo} — {self.acao} — {self.criado_em:%d/%m/%Y %H:%M}"


# Modelos legados mantidos apenas para compatibilidade com a migração inicial.
class ImportacaoPlanilha(models.Model):
    """Registro e cópia criptografada de uma planilha-fonte do escritório."""

    class Status(models.TextChoices):
        RECEBIDA = "RECEBIDA", "Recebida"
        PROCESSADA = "PROCESSADA", "Processada"
        ERRO = "ERRO", "Erro na importação"

    nome_arquivo = models.CharField(max_length=255)
    sha256 = models.CharField(max_length=64, unique=True)
    arquivo_original_criptografado = models.BinaryField()
    total_abas = models.PositiveIntegerField(default=0)
    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.RECEBIDA,
    )
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="importacoes_planilhas_gestao",
    )
    data_importacao = models.DateTimeField(auto_now_add=True)
    observacao_interna = models.TextField(blank=True)

    class Meta:
        ordering = ["-data_importacao"]
        verbose_name = "Importação de planilha"
        verbose_name_plural = "Importações de planilhas"

    def __str__(self):
        return f"{self.nome_arquivo} ({self.data_importacao:%d/%m/%Y %H:%M})"


class AbaPlanilha(models.Model):
    """Snapshot criptografado de uma aba, sem descartar células ou estrutura."""

    importacao = models.ForeignKey(
        ImportacaoPlanilha,
        on_delete=models.CASCADE,
        related_name="abas",
    )
    nome = models.CharField(max_length=255)
    ordem = models.PositiveIntegerField()
    estado = models.CharField(max_length=20, default="visible")
    total_linhas = models.PositiveIntegerField(default=0)
    total_colunas = models.PositiveIntegerField(default=0)
    estrutura_criptografada = models.BinaryField()
    conteudo_criptografado = models.BinaryField()

    class Meta:
        ordering = ["ordem"]
        constraints = [
            models.UniqueConstraint(
                fields=["importacao", "nome"],
                name="gestao_aba_nome_por_importacao_uniq",
            ),
            models.UniqueConstraint(
                fields=["importacao", "ordem"],
                name="gestao_aba_ordem_por_importacao_uniq",
            ),
        ]
        verbose_name = "Aba da planilha"
        verbose_name_plural = "Abas da planilha"

    def __str__(self):
        return f"{self.nome} — {self.importacao.nome_arquivo}"
