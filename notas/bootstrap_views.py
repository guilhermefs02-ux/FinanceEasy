import os
import secrets

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods


User = get_user_model()


@never_cache
@require_http_methods(["GET", "POST"])
def configurar_administrador_inicial(request):
    token_configurado = os.environ.get("DJANGO_BOOTSTRAP_TOKEN", "")

    if not token_configurado:
        return render(
            request,
            "registration/bootstrap_admin.html",
            {
                "indisponivel": True,
                "mensagem": "A configuração inicial não está habilitada.",
            },
            status=503,
        )

    if User.objects.filter(is_superuser=True).exists():
        return render(
            request,
            "registration/bootstrap_admin.html",
            {
                "indisponivel": True,
                "mensagem": "O administrador inicial já foi criado.",
            },
            status=410,
        )

    erros = []

    if request.method == "POST":
        token_recebido = request.POST.get("token", "")

        if not secrets.compare_digest(token_recebido, token_configurado):
            erros.append("Chave de configuração inválida.")

        username = request.POST.get("username", "").strip()
        email = request.POST.get("email", "").strip()
        first_name = request.POST.get("first_name", "").strip()
        last_name = request.POST.get("last_name", "").strip()
        password = request.POST.get("password", "")
        password_confirm = request.POST.get("password_confirm", "")

        if not username:
            erros.append("Informe o nome de usuário.")

        if not email:
            erros.append("Informe o e-mail.")

        if not first_name:
            erros.append("Informe o nome do administrador.")

        if not password:
            erros.append("Informe uma senha.")

        if password != password_confirm:
            erros.append("As senhas não são iguais.")

        if username and User.objects.filter(
            username__iexact=username
        ).exists():
            erros.append("Este nome de usuário já está em uso.")

        if password:
            usuario_teste = User(
                username=username,
                email=email,
                first_name=first_name,
                last_name=last_name,
            )

            try:
                validate_password(password, user=usuario_teste)
            except ValidationError as exc:
                erros.extend(exc.messages)

        if not erros:
            try:
                with transaction.atomic():
                    if User.objects.filter(is_superuser=True).exists():
                        return render(
                            request,
                            "registration/bootstrap_admin.html",
                            {
                                "indisponivel": True,
                                "mensagem": (
                                    "O administrador inicial já foi criado."
                                ),
                            },
                            status=410,
                        )

                    User.objects.create_superuser(
                        username=username,
                        email=email,
                        password=password,
                        first_name=first_name,
                        last_name=last_name,
                    )

                return render(
                    request,
                    "registration/bootstrap_admin.html",
                    {"sucesso": True},
                )

            except Exception:
                erros.append(
                    "Não foi possível criar o administrador. "
                    "Verifique os dados e tente novamente."
                )

    return render(
        request,
        "registration/bootstrap_admin.html",
        {"erros": erros},
    )
