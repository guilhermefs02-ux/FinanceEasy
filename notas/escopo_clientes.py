"""Escopo oficial de clientes da operação Rennove.

Os cadastros fora da data-base permanecem preservados no banco, mas não
integram a relação operacional principal.
"""
from datetime import date

from .models import Cliente

DATA_BASE_CLIENTES = date(2026, 11, 19)


def clientes_considerados():
    """Clientes cadastrados até 19/11/2026, inclusive.

    Cadastros posteriores permanecem no banco, mas ficam fora da relação
    operacional usada pelo painel, pelo importador e pela gestão.
    """
    return Cliente.objects.filter(data_cadastro__date__lte=DATA_BASE_CLIENTES)
