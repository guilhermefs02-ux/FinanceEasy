from django.utils import timezone

def competencia_atual(request):
    hoje = timezone.localdate()
    return {
        "competencia_mes": request.session.get("competencia_mes", hoje.month),
        "competencia_ano": request.session.get("competencia_ano", hoje.year),
    }
