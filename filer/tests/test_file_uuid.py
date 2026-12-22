"""BEN-3694: every filer file has a random, unique uuid for its download links."""
import importlib
import uuid
from unittest import skipIf

from django.apps import apps
from django.contrib.sites.models import Site
from django.core.files.base import ContentFile
from django.db import connection
from django.test import TestCase

from filer.models import File, FileUuid, Folder
from filer.models.imagemodels import Image
from filer.tests.helpers import create_image
from filer.utils.file_links import numbers_in, remap_uuid_links, rewrite_links, uuids_in
from filer.utils.file_uuid import file_by_uuid, file_ids_for_uuids, file_uuid, file_uuids_for


def _file(name='a.bin', content=b'same content', folder=None):
    return File.objects.create(original_filename=name, folder=folder,
                               file=ContentFile(content, name=name))


class FileUuidTests(TestCase):
    def test_a_new_file_gets_a_uuid(self):
        f = _file()
        self.assertIsInstance(f.download_uuid.uuid, uuid.UUID)

    def test_files_with_the_same_content_get_different_uuids(self):
        a, b = _file('a.bin'), _file('b.bin')
        self.assertEqual(a.sha1, b.sha1)
        self.assertNotEqual(a.download_uuid.uuid, b.download_uuid.uuid)

    def test_the_uuid_is_made_in_the_database_the_file_was_saved_to(self):
        from unittest import mock

        from filer.signals import make_file_uuid
        f = _file()
        with mock.patch.object(FileUuid.objects, 'using') as using:
            make_file_uuid(File, f, created=True, using='secondary')
        using.assert_called_once_with('secondary')
        using.return_value.get_or_create.assert_called_once_with(file_id=f.pk)

    def test_an_image_gets_a_uuid(self):
        import io
        buf = io.BytesIO()
        create_image().save(buf, 'PNG')
        img = Image.objects.create(original_filename='i.png', file=ContentFile(buf.getvalue(), name='i.png'))
        self.assertTrue(FileUuid.objects.filter(file_id=img.pk).exists())

    def test_saving_again_keeps_the_uuid(self):
        f = _file()
        before = f.download_uuid.uuid
        f.name = 'renamed.bin'
        f.save()
        self.assertEqual(FileUuid.objects.get(file_id=f.pk).uuid, before)
        self.assertEqual(FileUuid.objects.filter(file_id=f.pk).count(), 1)

    def test_file_uuid_makes_one_for_a_file_without(self):
        f = _file()
        FileUuid.objects.filter(file_id=f.pk).delete()
        made = file_uuid(f)
        self.assertEqual(FileUuid.objects.get(file_id=f.pk).uuid, made)
        self.assertEqual(file_uuid(f.pk), made)  # by id, and stable

    def test_file_by_uuid(self):
        f = _file()
        self.assertEqual(file_by_uuid(f.download_uuid.uuid), f)
        self.assertEqual(file_by_uuid(str(f.download_uuid.uuid)), f)
        self.assertIsNone(file_by_uuid('not-a-uuid'))
        self.assertIsNone(file_by_uuid(None))
        self.assertIsNone(file_by_uuid(uuid.uuid4()))

    def test_a_trashed_file_is_not_found_by_uuid_and_keeps_its_row(self):
        f = File.objects.get(pk=_file().pk)
        value = f.download_uuid.uuid
        f.delete()  # soft delete
        self.assertIsNone(file_by_uuid(value))
        self.assertTrue(FileUuid.objects.filter(file_id=f.pk).exists())
        File.trash.get(pk=f.pk).restore()
        self.assertEqual(file_by_uuid(value).pk, f.pk)

    def test_a_permanently_deleted_file_loses_its_row(self):
        f = File.objects.get(pk=_file().pk)
        f.delete(to_trash=False)
        self.assertFalse(FileUuid.objects.filter(file_id=f.pk).exists())

    def test_bulk_lookup_is_one_query_and_fills_missing(self):
        files = [_file(f'{i}.bin') for i in range(3)]
        with self.assertNumQueries(1):
            found = file_uuids_for(files)
        self.assertEqual(set(found), {f.pk for f in files})
        FileUuid.objects.filter(file_id=files[0].pk).delete()
        self.assertNotIn(files[0].pk, file_uuids_for(files, create_missing=False))
        self.assertIn(files[0].pk, file_uuids_for(files))
        self.assertEqual(file_uuids_for([]), {})

    def test_ids_for_uuids(self):
        a, b = _file('a.bin'), _file('b.bin')
        found = file_ids_for_uuids([a.download_uuid.uuid, str(b.download_uuid.uuid), 'junk', str(uuid.uuid4())])
        self.assertEqual(found, {str(a.download_uuid.uuid): a.pk, str(b.download_uuid.uuid): b.pk})

    def test_a_copied_file_gets_its_own_uuid(self):
        from django.contrib.auth import get_user_model
        from django.contrib.admin import helpers
        from filer.tests.helpers import filer_obj_as_checkox, get_dir_listing_url

        get_user_model().objects.create_superuser('root', 'r@example.com', 'secret')
        self.client.login(username='root', password='secret')
        site = Site.objects.get(id=1)
        src_folder = Folder.objects.create(name='src', folder_type=Folder.SITE_FOLDER, site=site)
        dst_folder = Folder.objects.create(name='dst', folder_type=Folder.SITE_FOLDER, site=site)
        src = _file('c.bin', folder=src_folder)
        self.client.post(get_dir_listing_url(src_folder), {
            'action': 'copy_files_and_folders', 'post': 'yes', 'destination': dst_folder.pk, 'suffix': '',
            helpers.ACTION_CHECKBOX_NAME: [filer_obj_as_checkox(src)]}, follow=True)
        copy = File.objects.get(folder=dst_folder)
        self.assertNotEqual(copy.download_uuid.uuid, File.objects.get(pk=src.pk).download_uuid.uuid)


class FileLinksTests(TestCase):
    def test_rewrite_links_by_number(self):
        u12 = '0b8e6a9c-2f4d-4c1b-9a53-7d1e5f0c3a21'
        html = ('<a href="/bento-api/filer-file-download/12/">a</a>'
                '<img src="https://x.org/bento-api/filer-file-location/12/">'
                '<img data-img-filer-id="{{12|filer_file_path}}">'
                '<a href="/bento-api/filer-file-its-location/99/">gone</a>')
        self.assertEqual(numbers_in(html), {12, 99})
        out = rewrite_links(html, {12: u12})
        self.assertIn(f'filer-file-download/{u12}/', out)
        self.assertIn(f'filer-file-location/{u12}/', out)
        self.assertIn('{{12|filer_file_path}}', out)  # render key untouched
        self.assertIn('filer-file-its-location/99/', out)  # no uuid known: unchanged
        self.assertEqual(rewrite_links(out, {12: u12}), out)  # idempotent
        self.assertEqual(uuids_in(out), {u12})
        self.assertEqual(rewrite_links('', {}), '')

    def test_remap_uuid_links(self):
        old, new, other = (str(uuid.uuid4()) for _ in range(3))
        html = f'/filer-file-download/{old}/ /filer-file-location/{other}/'
        out = remap_uuid_links(html, {old: new})
        self.assertIn(f'filer-file-download/{new}/', out)
        self.assertIn(f'filer-file-location/{other}/', out)
        self.assertEqual(remap_uuid_links(html, {}), html)


@skipIf(connection.vendor == 'postgresql', 'the PostgreSQL path of 0009 is SQL, run by migrate')
class MigrationBackfillTests(TestCase):
    """The non-PostgreSQL path of 0009."""

    def _run(self):
        mod = importlib.import_module('filer.migrations.0009_fileuuid')

        class _Editor:
            pass
        _Editor.connection = connection
        mod.make_uuids(apps, _Editor())

    def test_backfill_gives_every_file_a_row_and_keeps_existing(self):
        a, b = _file('a.bin'), _file('b.bin')
        kept = a.download_uuid.uuid
        FileUuid.objects.filter(file_id=b.pk).delete()
        self._run()
        self.assertEqual(FileUuid.objects.get(file_id=a.pk).uuid, kept)
        self.assertTrue(FileUuid.objects.filter(file_id=b.pk).exists())
        self._run()  # can run again
        self.assertEqual(FileUuid.objects.count(), File._base_manager.count())

    def test_backfill_copies_uuids_from_the_legacy_bento_table(self):
        a = _file('a.bin')
        FileUuid.objects.all().delete()
        legacy_value = uuid.uuid4()
        with connection.cursor() as cursor:
            cursor.execute('CREATE TABLE django_filer_rest_fileuuid '
                           '(id integer PRIMARY KEY, file_id integer UNIQUE, uuid char(32))')
            cursor.execute('INSERT INTO django_filer_rest_fileuuid (id, file_id, uuid) VALUES (1, %s, %s)',
                           [a.pk, legacy_value.hex])
            cursor.execute('INSERT INTO django_filer_rest_fileuuid (id, file_id, uuid) VALUES (2, 999999, %s)',
                           [uuid.uuid4().hex])  # a file that no longer exists
        try:
            self._run()
        finally:
            with connection.cursor() as cursor:
                cursor.execute('DROP TABLE django_filer_rest_fileuuid')
        self.assertEqual(FileUuid.objects.get(file_id=a.pk).uuid, legacy_value)
        self.assertFalse(FileUuid.objects.filter(file_id=999999).exists())


class MigrationForeignKeyTests(TestCase):
    """The PostgreSQL foreign key of 0009, as statements left for the end of the migration."""

    def test_files_are_locked_and_rows_of_deleted_files_dropped_before_the_foreign_key(self):
        mod = importlib.import_module('filer.migrations.0009_fileuuid')

        class _Connection:
            vendor = 'postgresql'

        class _Editor:
            connection = _Connection()
            deferred_sql = ['-- the foreign key Django made']

        editor = _Editor()
        mod.cascade_in_the_database(apps, editor)
        statements = [str(statement) for statement in editor.deferred_sql]
        # an old process deleting a file after the backfill read it must not fail the foreign key
        self.assertEqual(statements[0], 'LOCK TABLE filer_file IN SHARE ROW EXCLUSIVE MODE')
        self.assertTrue(statements[1].startswith('DELETE FROM filer_fileuuid u WHERE NOT EXISTS'))
        self.assertEqual(statements[2], '-- the foreign key Django made')
        self.assertIn('ON DELETE CASCADE', statements[-1])
