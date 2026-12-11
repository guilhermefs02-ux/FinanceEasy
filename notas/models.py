from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class Cliente(models.Model):
    razao_social = models.CharField(max_length=255)
    nome_fantasia = models.CharField(max_length=255, blank=True)
    cnpj = models.CharField(max_length=14, unique=True)
    ativo = models.BooleanField(default=True)
    utiliza_procuracao = models.BooleanField(default=False)

    class StatusProcuracao(models.TextChoices):
        NAO_CONSULTADA = "NAO_CONSULTADA", "Ainda não consultada"
        ATIVA = "ATIVA", "Procuração ativa confirmada"
        SEM_ATIVA = "SEM_ATIVA", "Sem procuração ativa"
        ERRO = "ERRO", "Consulta não concluída"

    class RegimeTributario(models.TextChoices):
        SIMPLES = "SIMPLES", "Simples Nacional"
        MEI = "MEI", "MEI"
        PRESUMIDO = "PRESUMIDO", "Lucro Presumido"
        LUCRO_REAL = "LUCROREAL", "Lucro Real"
        IMUNE = "IMUNE", "Imune/Isenta"

    regime_tributario = models.CharField(
        max_length=20,
        choices=RegimeTributario.choices,
        blank=True,
    )
    status_procuracao = models.CharField(
        max_length=20,
        choices=StatusProcuracao.choices,
        default=StatusProcuracao.NAO_CONSULTADA,
    )
    data_consulta_procuracao = models.DateTimeField(null=True, blank=True)
    detalhe_consulta_procuracao = models.TextField(blank=True)
    data_cadastro = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["razao_social"]
        verbose_name = "Cliente"
        verbose_name_plural = "Clientes"

    def __str__(self):
        return f"{self.razao_social} - {self.cnpj}"

    def obter_certificado_adn(self):
        hoje = timezone.localdate()

        def certificados_validos(**filtros):
            return CertificadoDigital.objects.filter(
                ativo=True,
                **filtros,
            ).filter(
                Q(validade_inicio__isnull=True) |
                Q(validade_inicio__lte=hoje)
            ).filter(
                Q(validade_fim__isnull=True) |
                Q(validade_fim__gte=hoje)
            )

        candidatos = [
            certificados_validos(
                tipo_titular=CertificadoDigital.TipoTitular.CLIENTE,
                cliente=self,
            ),
            certificados_validos(
                tipo_titular=CertificadoDigital.TipoTitular.CONTADOR,
                cliente__isnull=True,
            ),
            certificados_validos(
                tipo_titular=CertificadoDigital.TipoTitular.RENNOVE,
                cliente__isnull=True,
            ),
        ]

        for certificados in candidatos:
            quantidade = certificados.count()
            if quantidade > 1:
                raise ValueError(
                    "Existe mais de um certificado ativo e válido na mesma "
                    "categoria. Mantenha apenas um certificado válido."
                )
            if quantidade == 1:
                return certificados.first()

        raise ValueError(
            "Não existe certificado A1 ativo e válido para este cliente. "
            "Cadastre o certificado do contador/procurador ou da empresa."
        )

    def obter_procuracao_adn(self):
        if not self.utiliza_procuracao:
            raise ValueError(
                "A empresa não está configurada para utilizar procuração."
            )

        certificado = self.obter_certificado_adn()
        hoje = timezone.localdate()

        procuracoes = Procuracao.objects.filter(
            cliente=self,
            certificado=certificado,
            ativo=True,
        ).filter(
            Q(validade_inicio__isnull=True) |
            Q(validade_inicio__lte=hoje)
        ).filter(
            Q(validade_fim__isnull=True) |
            Q(validade_fim__gte=hoje)
        )

        quantidade = procuracoes.count()
        if quantidade == 0:
            raise ValueError(
                f"Não existe procuração válida vinculada ao certificado "
                f"para {self.razao_social}."
            )
        if quantidade > 1:
            raise ValueError(
                f"Existe mais de uma procuração ativa para {self.razao_social}. "
                "Verifique o cadastro."
            )
        return procuracoes.first()


class CertificadoDigital(models.Model):

    class TipoTitular(models.TextChoices):
        RENNOVE = "RENNOVE", "Rennove"
        CLIENTE = "CLIENTE", "Cliente"
        CONTADOR = "CONTADOR", "Contador / Procurador (Pessoa Física)"

    tipo_titular = models.CharField(
        max_length=10,
        choices=TipoTitular.choices,
    )

    cliente = models.ForeignKey(
        Cliente,
        on_delete=models.PROTECT,
        related_name="certificados",
        null=True,
        blank=True,
    )

    identificacao = models.CharField(max_length=255)
    cnpj_titular = models.CharField(
        max_length=14,
        help_text="Informe o CPF (11 dígitos) para contador/procurador "
                  "ou o CNPJ (14 dígitos) para empresa."
    )

    validade_inicio = models.DateField(null=True, blank=True)
    validade_fim = models.DateField(null=True, blank=True)

    arquivo_pfx_criptografado = models.BinaryField()
    senha_criptografada = models.BinaryField()

    ativo = models.BooleanField(default=True)
    data_cadastro = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["identificacao"]
        verbose_name = "Certificado digital"
        verbose_name_plural = "Certificados digitais"

    def __str__(self):
        return self.identificacao


class Procuracao(models.Model):

    cliente = models.ForeignKey(
        Cliente,
        on_delete=models.PROTECT,
        related_name="procuracoes",
    )

    certificado = models.ForeignKey(
        CertificadoDigital,
        on_delete=models.PROTECT,
        related_name="procuracoes",
    )

    identificacao = models.CharField(max_length=255, blank=True)
    validade_inicio = models.DateField(null=True, blank=True)
    validade_fim = models.DateField(null=True, blank=True)
    ativo = models.BooleanField(default=True)
    observacoes = models.TextField(blank=True)

    data_cadastro = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-data_cadastro"]
        verbose_name = "Procuração"
        verbose_name_plural = "Procurações"

    def __str__(self):
        return f"Procuração - {self.cliente.razao_social}"


class ControleNSU(models.Model):

    cliente = models.OneToOneField(
        Cliente,
        on_delete=models.PROTECT,
        related_name="controle_nsu",
    )

    ultimo_nsu_processado = models.PositiveBigIntegerField(default=0)
    concluido = models.BooleanField(default=False)
    ultima_consulta = models.DateTimeField(null=True, blank=True)
    data_atualizacao = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Controle NSU"
        verbose_name_plural = "Controles NSU"

    def __str__(self):
        return (
            f"{self.cliente.razao_social} - "
            f"NSU {self.ultimo_nsu_processado}"
        )


class ControleNSUHistorico(models.Model):
    """Controle independente para recuperação histórica do ADN."""

    cliente = models.OneToOneField(
        Cliente,
        on_delete=models.PROTECT,
        related_name="controle_nsu_historico",
    )

    ultimo_nsu_processado = models.PositiveBigIntegerField(default=0)
    concluido = models.BooleanField(default=False)
    ultima_consulta = models.DateTimeField(null=True, blank=True)
    data_atualizacao = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Controle NSU histórico"
        verbose_name_plural = "Controles NSU históricos"

    def __str__(self):
        return (
            f"{self.cliente.razao_social} - "
            f"Histórico NSU {self.ultimo_nsu_processado}"
        )


class ControleNSUReconciliacao(models.Model):
    """Controle independente para reconciliação dos eventos fiscais do ADN."""

    cliente = models.OneToOneField(
        Cliente,
        on_delete=models.PROTECT,
        related_name="controle_nsu_reconciliacao",
    )

    ultimo_nsu_processado = models.PositiveBigIntegerField(default=0)
    concluido = models.BooleanField(default=False)
    ultima_consulta = models.DateTimeField(null=True, blank=True)
    data_atualizacao = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Controle NSU de reconciliação"
        verbose_name_plural = "Controles NSU de reconciliação"

    def __str__(self):
        return (
            f"{self.cliente.razao_social} - "
            f"Reconciliação NSU {self.ultimo_nsu_processado}"
        )


class NotaFiscal(models.Model):

    class Status(models.TextChoices):
        PENDENTE = "PENDENTE", "Pendente de verificação"
        ATIVA = "ATIVA", "Ativa"
        CANCELADA = "CANCELADA", "Cancelada"

    class Origem(models.TextChoices):
        MANUAL = "MANUAL", "Importação manual"
        ADN = "ADN", "Portal Nacional - ADN"

    cliente = models.ForeignKey(
        Cliente,
        on_delete=models.PROTECT,
        related_name="notas",
        null=True,
        blank=True,
    )

    numero = models.CharField(max_length=50)
    chave_acesso = models.CharField(max_length=100)

    prestador = models.CharField(max_length=255, blank=True)
    tomador = models.CharField(max_length=255, blank=True)

    cnpj_prestador = models.CharField(max_length=20, blank=True)
    cnpj_tomador = models.CharField(max_length=20, blank=True)

    data_emissao = models.DateField(null=True, blank=True)

    competencia = models.DateField(
        null=True,
        blank=True,
        db_index=True,
    )

    valor_servicos = models.DecimalField(
        max_digits=15,
        decimal_places=2,
    )

    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.PENDENTE,
    )

    origem = models.CharField(
        max_length=10,
        choices=Origem.choices,
        default=Origem.MANUAL,
    )

    tipo_ambiente = models.CharField(max_length=30, blank=True)
    nsu = models.PositiveBigIntegerField(null=True, blank=True)

    arquivo_xml = models.FileField(
        upload_to="xml_notas/",
        blank=True,
    )

    data_importacao = models.DateTimeField(auto_now_add=True)
    data_atualizacao = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-data_emissao", "-numero"]
        verbose_name = "Nota fiscal"
        verbose_name_plural = "Notas fiscais"

        constraints = [
            models.UniqueConstraint(
                fields=["cliente", "chave_acesso"],
                name="unique_nota_por_cliente",
            )
        ]

    def __str__(self):
        return f"NFS-e {self.numero} - R$ {self.valor_servicos}"


class EventoFiscal(models.Model):

    cliente = models.ForeignKey(
        Cliente,
        on_delete=models.PROTECT,
        related_name="eventos",
    )

    nota_fiscal = models.ForeignKey(
        NotaFiscal,
        on_delete=models.SET_NULL,
        related_name="eventos",
        null=True,
        blank=True,
    )

    nsu = models.PositiveBigIntegerField()
    chave_acesso = models.CharField(max_length=100)
    tipo_evento = models.CharField(max_length=100)
    data_evento = models.DateTimeField(null=True, blank=True)

    arquivo_xml = models.FileField(
        upload_to="xml_eventos/",
        blank=True,
    )

    data_importacao = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-data_importacao"]
        verbose_name = "Evento fiscal"
        verbose_name_plural = "Eventos fiscais"

        constraints = [
            models.UniqueConstraint(
                fields=["cliente", "nsu"],
                name="unique_evento_nsu_cliente",
            )
        ]

    def __str__(self):
        return f"{self.tipo_evento} - {self.chave_acesso}"


class Sincronizacao(models.Model):

    class Status(models.TextChoices):
        AGUARDANDO = "AGUARDANDO", "Aguardando"
        PROCESSANDO = "PROCESSANDO", "Processando"
        CONCLUIDA = "CONCLUIDA", "Concluída"
        CONCLUIDA_COM_ERROS = "COM_ERROS", "Concluída com erros"
        FALHOU = "FALHOU", "Falhou"

    cliente = models.ForeignKey(
        Cliente,
        on_delete=models.PROTECT,
        related_name="sincronizacoes",
    )

    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sincronizacoes_nfse",
    )

    status = models.CharField(
        max_length=15,
        choices=Status.choices,
        default=Status.AGUARDANDO,
    )

    nsu_inicial = models.PositiveBigIntegerField(default=0)
    nsu_final = models.PositiveBigIntegerField(default=0)

    quantidade_documentos = models.PositiveIntegerField(default=0)
    quantidade_notas = models.PositiveIntegerField(default=0)
    quantidade_eventos = models.PositiveIntegerField(default=0)
    quantidade_erros = models.PositiveIntegerField(default=0)

    mensagem_erro = models.TextField(blank=True)

    data_inicio = models.DateTimeField(auto_now_add=True)
    data_conclusao = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-data_inicio"]
        verbose_name = "Sincronização"
        verbose_name_plural = "Sincronizações"

    def __str__(self):
        return (
            f"{self.cliente.razao_social} - "
            f"{self.data_inicio:%d/%m/%Y %H:%M}"
        )


class DocumentoADN(models.Model):
    """XML bruto de NFS-e recebido diretamente da distribuição do ADN."""

    cliente = models.ForeignKey(
        Cliente,
        on_delete=models.PROTECT,
        related_name="documentos_adn",
    )

    nsu = models.PositiveBigIntegerField()
    chave_acesso = models.CharField(max_length=100, blank=True)
    tipo_documento = models.CharField(max_length=20, default="NFSE")
    nome_arquivo = models.CharField(max_length=255)
    conteudo_xml = models.BinaryField()
    reprocessado = models.BooleanField(default=False)
    data_geracao = models.DateTimeField(null=True, blank=True)
    data_importacao = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["nsu"]
        verbose_name = "XML extraído do ADN"
        verbose_name_plural = "XMLs extraídos do ADN"

        constraints = [
            models.UniqueConstraint(
                fields=["cliente", "nsu"],
                name="unique_documento_adn_nsu_cliente",
            )
        ]

    def __str__(self):
        return f"{self.cliente.razao_social} - NSU {self.nsu}"


class ProcuracaoECAC(models.Model):
    """Procurações importadas da área Recebidas do e-CAC."""

    class Situacao(models.TextChoices):
        ATIVA = "ATIVA", "Ativa"
        EXPIRADA = "EXPIRADA", "Expirada"

    nome = models.CharField(max_length=255)
    documento = models.CharField(max_length=14, unique=True, db_index=True)
    validade = models.DateField()
    situacao = models.CharField(max_length=10, choices=Situacao.choices)
    origem = models.CharField(max_length=30, default="e-CAC - Recebidas")
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Procuração e-CAC"
        verbose_name_plural = "Procurações e-CAC"
        ordering = ["validade", "nome"]

    def __str__(self):
        return f"{self.nome} - {self.documento}"
