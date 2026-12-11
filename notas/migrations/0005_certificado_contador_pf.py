from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("notas", "0004_documento_adn"),
    ]

    operations = [
        migrations.AlterField(
            model_name="certificadodigital",
            name="tipo_titular",
            field=models.CharField(
                choices=[
                    ("RENNOVE", "Rennove"),
                    ("CLIENTE", "Cliente"),
                    ("CONTADOR", "Contador / Procurador (Pessoa Física)"),
                ],
                max_length=10,
            ),
        ),
    ]
