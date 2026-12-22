"""
BEN-3694: a random, unique public identifier for each filer file, for download links.

``File.uuid``, a column of ``filer_file``. Made so a rolling deploy can run it
(the migration runs before the new containers start, and the old ones keep
inserting files without a uuid):

* The column is added nullable and with no default, so adding it doesn't
  rewrite the table. NOT NULL waits for a later deploy: a file saved by older
  code has no uuid until ``File.save`` or ``filer.utils.file_uuid`` makes it one.
* The existing files are filled in batches of ids, each in its own transaction,
  so ``filer_file`` is never locked for the whole backfill. Uuids already
  handed out are kept: those of bento's ``django_filer_rest_fileuuid`` and of
  ``filer_fileuuid`` (this PR's first version, a table of its own), where an
  environment ran them.
* On PostgreSQL the unique index is built ``CONCURRENTLY`` (writes go on
  meanwhile), then attached as the column's unique constraint. That is why the
  migration is not atomic. It can run again after a failure part of the way:
  the column is added only if missing, the backfill only fills empty uuids, and
  an index left invalid by a failed build is dropped and built again.
"""
import uuid

from django.db import migrations, models


FILE_TABLE = 'filer_file'
# uuids already handed out in environments that ran these: bento3's table, and this PR's first version
KEPT_UUID_TABLES = ('django_filer_rest_fileuuid', 'filer_fileuuid')
INDEX = 'filer_file_uuid_key'
BATCH = 10000


def _uuid_field(model, unique=False):
    field = models.UUIDField(null=True, blank=True, unique=unique, editable=False)
    field.set_attributes_from_name('uuid')
    field.model = model
    return field


def add_uuid_column(apps, schema_editor):
    """The column of ``File.uuid``: nullable and without a default, so no rewrite of the table."""
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(f'ALTER TABLE {FILE_TABLE} ADD COLUMN IF NOT EXISTS uuid uuid NULL')
        return
    File = apps.get_model('filer', 'File')
    schema_editor.add_field(File, _uuid_field(File))


def remove_uuid_column(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(f'ALTER TABLE {FILE_TABLE} DROP COLUMN IF EXISTS uuid')
        return
    File = apps.get_model('filer', 'File')
    schema_editor.remove_field(File, _uuid_field(File))


def fill_uuids(apps, schema_editor):
    connection = schema_editor.connection
    tables = connection.introspection.table_names()
    kept = [table for table in KEPT_UUID_TABLES if table in tables]

    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            for table in kept:
                cursor.execute(
                    f'UPDATE {FILE_TABLE} f SET uuid = kept.uuid FROM {table} kept '
                    f'WHERE kept.file_id = f.id AND f.uuid IS NULL')
            cursor.execute(f'SELECT min(id), max(id) FROM {FILE_TABLE}')
            first, last = cursor.fetchone()
            if first is None:
                return
            for start in range(first, last + 1, BATCH):
                cursor.execute(
                    f'UPDATE {FILE_TABLE} SET uuid = gen_random_uuid() '
                    f'WHERE id >= %s AND id < %s AND uuid IS NULL', [start, start + BATCH])
        return

    File = apps.get_model('filer', 'File')
    files = File._base_manager.using(connection.alias)
    for table in kept:
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT file_id, uuid FROM {table}')
            rows = cursor.fetchall()
        for file_id, value in rows:
            files.filter(pk=file_id, uuid__isnull=True).update(uuid=uuid.UUID(str(value)))
    batch = []
    for pk in files.filter(uuid__isnull=True).values_list('pk', flat=True).iterator():
        batch.append(File(pk=pk, uuid=uuid.uuid4()))
        if len(batch) >= BATCH:
            files.bulk_update(batch, ['uuid'])
            batch = []
    files.bulk_update(batch, ['uuid'])


def make_uuid_unique(apps, schema_editor):
    """The unique constraint of ``File.uuid`` (the state's ``unique=True``)."""
    connection = schema_editor.connection
    File = apps.get_model('filer', 'File')
    if connection.vendor != 'postgresql':
        schema_editor.alter_field(File, File._meta.get_field('uuid'), _uuid_field(File, unique=True))
        return
    with connection.cursor() as cursor:
        # a build that failed (e.g. a deadlock) leaves an invalid index behind
        cursor.execute(
            'SELECT NOT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid '
            'WHERE c.relname = %s', [INDEX])
        row = cursor.fetchone()
        if row and row[0]:
            cursor.execute(f'DROP INDEX CONCURRENTLY {INDEX}')
        cursor.execute(f'CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS {INDEX} ON {FILE_TABLE} (uuid)')
        # attaching the index built above takes no scan, only a brief lock
        cursor.execute(
            'SELECT 1 FROM pg_constraint WHERE conname = %s AND conrelid = %s::regclass', [INDEX, FILE_TABLE])
        if not cursor.fetchone():
            cursor.execute(f'ALTER TABLE {FILE_TABLE} ADD CONSTRAINT {INDEX} UNIQUE USING INDEX {INDEX}')


def drop_uuid_unique(apps, schema_editor):
    """
    Reverse of ``make_uuid_unique``: the column must lose its uniqueness before
    ``remove_uuid_column`` drops it (SQLite refuses to drop a UNIQUE column).
    """
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(f'ALTER TABLE {FILE_TABLE} DROP CONSTRAINT IF EXISTS {INDEX}')
        return
    File = apps.get_model('filer', 'File')
    schema_editor.alter_field(File, _uuid_field(File, unique=True), _uuid_field(File))


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('filer', '0008_thumbnailoption_alter_image_options_and_more'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunPython(add_uuid_column, remove_uuid_column)],
            state_operations=[
                migrations.AddField(
                    model_name='file',
                    name='uuid',
                    field=models.UUIDField(blank=True, editable=False, null=True, verbose_name='uuid'),
                ),
            ],
        ),
        migrations.RunPython(fill_uuids, migrations.RunPython.noop),
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunPython(make_uuid_unique, drop_uuid_unique)],
            state_operations=[
                migrations.AlterField(
                    model_name='file',
                    name='uuid',
                    field=models.UUIDField(blank=True, editable=False, null=True, unique=True, verbose_name='uuid'),
                ),
            ],
        ),
    ]
