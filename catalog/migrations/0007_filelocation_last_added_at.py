from django.db import migrations, models


SQL_FORWARD_IDX = """
CREATE INDEX IF NOT EXISTS idx_filelocation_books_effective_added_desc
    ON catalog_filelocation ((COALESCE(last_added_at, file_modified_at)) DESC)
    WHERE file_path LIKE '/books/%';
"""

SQL_REVERSE_IDX = """
DROP INDEX IF EXISTS idx_filelocation_books_effective_added_desc;
"""


def _create_pg_index(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(SQL_FORWARD_IDX, params=None)


def _drop_pg_index(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(SQL_REVERSE_IDX, params=None)


class Migration(migrations.Migration):

    dependencies = [
        ('catalog', '0006_virtual_folder_functions'),
    ]

    operations = [
        migrations.AddField(
            model_name='filelocation',
            name='last_added_at',
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
        migrations.RunPython(_create_pg_index, _drop_pg_index),
    ]
