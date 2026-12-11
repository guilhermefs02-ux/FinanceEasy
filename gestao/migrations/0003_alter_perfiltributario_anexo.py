from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("gestao", "0002_gestao_operacional"),
    ]

    operations = [
        migrations.AlterField(
            model_name="perfiltributario",
            name="anexo",
            field=models.CharField(
                choices=[
                    ("III", "Anexo III"),
                    ("IV", "Anexo IV"),
                    ("V", "Anexo V"),
                    ("NA", "Não se aplica"),
                ],
                default="NA",
                max_length=3,
            ),
        ),
    ]
