"""
BEN-3694: a random, unique public identifier for each filer file, for download links.

Moved here from bento3's ``django_filer_rest`` (its migration 0004): the model
belongs with ``filer.File``.

* A table of its own (``filer_fileuuid``): ``filer_file`` is not altered, and
  adding a table is safe during a rolling deploy.
* Rows for the existing files are made here: on PostgreSQL one
  ``INSERT ... SELECT``. Where bento's ``django_filer_rest_fileuuid`` already
  exists (an environment that ran that migration) its uuids are copied first,
  so the links already handed out keep working. New files get their row from
  the ``post_save`` handler (``filer.signals``); a file that has none gets it
  when its link is made (``filer.utils.file_uuid.file_uuid``).
* On PostgreSQL the foreign key cascades in the database itself (see
  ``cascade_in_the_database``).
"""
import uuid

import django.db.models.deletion
from django.db import migrations, models


TABLE = 'filer_fileuuid'
FILE_TABLE = 'filer_file'
LEGACY_TABLE = 'django_filer_rest_fileuuid'  # bento3's table, if that migration ran
FK_NAME = 'filer_fileuuid_file_id_fk_filer_file_id_cascade'


def make_uuids(apps, schema_editor):
    connection = schema_editor.connection
    legacy_exists = LEGACY_TABLE in connection.introspection.table_names()

    if connection.vendor == 'postgresql':
        if legacy_exists:
            schema_editor.execute(
                f'INSERT INTO {TABLE} (file_id, uuid) '
                f'SELECT legacy.file_id, legacy.uuid FROM {LEGACY_TABLE} legacy '
                f'JOIN {FILE_TABLE} f ON f.id = legacy.file_id '
                f'ON CONFLICT DO NOTHING')
        schema_editor.execute(
            f'INSERT INTO {TABLE} (file_id, uuid) SELECT id, gen_random_uuid() '
            f'FROM {FILE_TABLE} ON CONFLICT (file_id) DO NOTHING')
        return

    File = apps.get_model('filer', 'File')
    FileUuid = apps.get_model('filer', 'FileUuid')
    db = connection.alias
    if legacy_exists:
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT file_id, uuid FROM {LEGACY_TABLE}')
            legacy = cursor.fetchall()
        existing_ids = set(File._base_manager.using(db).values_list('pk', flat=True))
        FileUuid.objects.using(db).bulk_create(
            [FileUuid(file_id=file_id, uuid=uuid.UUID(str(value)))
             for file_id, value in legacy if file_id in existing_ids],
            ignore_conflicts=True, batch_size=1000)
    have = set(FileUuid.objects.using(db).values_list('file_id', flat=True))
    batch = []
    for pk in File._base_manager.using(db).values_list('pk', flat=True).iterator():
        if pk in have:
            continue
        batch.append(FileUuid(file_id=pk, uuid=uuid.uuid4()))
        if len(batch) >= 1000:
            FileUuid.objects.using(db).bulk_create(batch, ignore_conflicts=True)
            batch = []
    FileUuid.objects.using(db).bulk_create(batch, ignore_conflicts=True)


def cascade_in_the_database(apps, schema_editor):
    """
    The foreign key to ``filer_file`` deletes its rows with the file's, in
    PostgreSQL itself. Django's ``on_delete=CASCADE`` is done by the process
    that deletes: a process still running code from before this table (the
    migration runs before the new containers start) would otherwise be refused
    by the foreign key when it deletes a file for good (trash cleanup, deleting
    a site).

    Django creates the foreign key from ``deferred_sql`` at the end of the
    migration, so this is appended there too, to run after it. The constraint
    Django made is found by introspection rather than by its generated name.

    Until that foreign key exists, an old process can still delete a file for
    good after the backfill read it, which would leave a row for no file and
    fail the foreign key (rolling the migration back). So, before any of the
    deferred statements, ``filer_file`` is locked against deletes (the lock
    adding the foreign key takes anyway, only taken earlier; it is held to the
    end of the migration) and the rows of files deleted meanwhile are dropped.
    """
    if schema_editor.connection.vendor != 'postgresql':
        return
    schema_editor.deferred_sql[:0] = [
        f'LOCK TABLE {FILE_TABLE} IN SHARE ROW EXCLUSIVE MODE',
        f'DELETE FROM {TABLE} u WHERE NOT EXISTS '
        f'(SELECT 1 FROM {FILE_TABLE} f WHERE f.id = u.file_id)',
    ]
    schema_editor.deferred_sql.append(f"""
DO $$
DECLARE c text;
BEGIN
  FOR c IN SELECT conname FROM pg_constraint
           WHERE conrelid = '{TABLE}'::regclass AND contype = 'f'
             AND confrelid = '{FILE_TABLE}'::regclass
  LOOP
    EXECUTE format('ALTER TABLE {TABLE} DROP CONSTRAINT %I', c);
  END LOOP;
END $$;
""")
    schema_editor.deferred_sql.append(
        f'ALTER TABLE {TABLE} ADD CONSTRAINT "{FK_NAME}" FOREIGN KEY (file_id) '
        f'REFERENCES {FILE_TABLE} (id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED')


class Migration(migrations.Migration):

    dependencies = [
        ('filer', '0008_thumbnailoption_alter_image_options_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='FileUuid',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('uuid', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('file', models.OneToOneField(
                    on_delete=django.db.models.deletion.CASCADE, related_name='download_uuid', to='filer.file')),
            ],
            options={
                'verbose_name': 'file uuid',
                'verbose_name_plural': 'file uuids',
            },
        ),
        migrations.RunPython(cascade_in_the_database, migrations.RunPython.noop),
        migrations.RunPython(make_uuids, migrations.RunPython.noop),
    ]
