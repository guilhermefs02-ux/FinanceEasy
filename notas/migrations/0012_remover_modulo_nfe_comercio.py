from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("notas", "0011_sincronizar_utiliza_procuracao")]

    operations = [
        migrations.RunSQL(
            sql=[
                "DROP TABLE IF EXISTS nfe_comercio_consultadistribuicaonfe CASCADE;",
                "DROP TABLE IF EXISTS nfe_comercio_documentonfe CASCADE;",
                "DROP TABLE IF EXISTS nfe_comercio_controledistribuicaonfe CASCADE;",
                "DELETE FROM django_migrations WHERE app = 'nfe_comercio';",
            ],
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]
