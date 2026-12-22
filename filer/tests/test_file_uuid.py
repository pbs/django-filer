"""BEN-3694: every filer file has a random, unique uuid (File.uuid) for its download links."""
import importlib
import uuid
from unittest import skipIf

from django.apps import apps
from django.contrib.sites.models import Site
from django.core.files.base import ContentFile
from django.db import IntegrityError, connection, transaction
from django.core.management import call_command
from django.test import TestCase, TransactionTestCase

from filer.models import File, Folder
from filer.models.imagemodels import Image
from filer.tests.helpers import create_image
from filer.utils.file_links import numbers_in, remap_uuid_links, rewrite_links, uuids_in
from filer.utils.file_uuid import file_by_uuid, file_ids_for_uuids, file_uuid, file_uuids_for


def _file(name='a.bin', content=b'same content', folder=None):
    return File.objects.create(original_filename=name, folder=folder,
                               file=ContentFile(content, name=name))


def _as_if_saved_by_older_code(file_obj):
    """No uuid, as for a file a container without the field saved during the deploy."""
    File._base_manager.filter(pk=file_obj.pk).update(uuid=None)


def _uuid_of(file_obj):
    return File._base_manager.filter(pk=file_obj.pk).values_list('uuid', flat=True).get()


class FileUuidTests(TestCase):
    def test_a_new_file_gets_a_uuid(self):
        f = _file()
        self.assertIsInstance(f.uuid, uuid.UUID)
        self.assertEqual(_uuid_of(f), f.uuid)

    def test_files_with_the_same_content_get_different_uuids(self):
        a, b = _file('a.bin'), _file('b.bin')
        self.assertEqual(a.sha1, b.sha1)
        self.assertNotEqual(a.uuid, b.uuid)

    def test_an_image_gets_a_uuid(self):
        import io
        buf = io.BytesIO()
        create_image().save(buf, 'PNG')
        img = Image.objects.create(original_filename='i.png', file=ContentFile(buf.getvalue(), name='i.png'))
        self.assertIsInstance(_uuid_of(img), uuid.UUID)

    def test_saving_again_keeps_the_uuid(self):
        f = _file()
        before = f.uuid
        f.name = 'renamed.bin'
        f.save()
        self.assertEqual(_uuid_of(f), before)

    def test_saving_a_file_without_one_gives_it_a_uuid_even_with_update_fields(self):
        f = _file()
        _as_if_saved_by_older_code(f)
        f = File.objects.get(pk=f.pk)
        self.assertIsNone(f.uuid)
        f.name = 'renamed.bin'
        f.save(update_fields=['name'])
        self.assertIsInstance(_uuid_of(f), uuid.UUID)

    def test_a_uuid_left_out_by_only_is_not_replaced(self):
        f = _file()
        before = f.uuid
        partial = File.objects.only('id', 'name').get(pk=f.pk)
        partial.name = 'renamed.bin'
        partial.save(update_fields=['name'])
        self.assertEqual(_uuid_of(f), before)

    def test_saving_a_stale_instance_keeps_the_uuid_another_request_published(self):
        """Copilot on PR 160: an instance loaded with no uuid must not replace one made since."""
        f = _file()
        _as_if_saved_by_older_code(f)
        stale = File.objects.get(pk=f.pk)
        self.assertIsNone(stale.uuid)
        published = file_uuid(f.pk)  # another request makes it, and a link names it
        stale.name = 'renamed.bin'
        stale.save(update_fields=['name'])
        self.assertEqual(_uuid_of(f), published)
        self.assertEqual(stale.uuid, published)
        stale.save()  # a full save too
        self.assertEqual(_uuid_of(f), published)

    def test_uuids_are_unique(self):
        a, b = _file('a.bin'), _file('b.bin')
        with self.assertRaises(IntegrityError), transaction.atomic():
            File._base_manager.filter(pk=b.pk).update(uuid=a.uuid)

    def test_file_uuid_makes_one_for_a_file_without(self):
        f = _file()
        _as_if_saved_by_older_code(f)
        made = file_uuid(f.pk)
        self.assertEqual(_uuid_of(f), made)
        self.assertEqual(file_uuid(File.objects.get(pk=f.pk)), made)  # stable
        self.assertIsNone(file_uuid(999999))

    def test_file_by_uuid(self):
        f = _file()
        self.assertEqual(file_by_uuid(f.uuid), f)
        self.assertEqual(file_by_uuid(str(f.uuid)), f)
        self.assertIsNone(file_by_uuid('not-a-uuid'))
        self.assertIsNone(file_by_uuid(None))
        self.assertIsNone(file_by_uuid(uuid.uuid4()))

    def test_a_trashed_file_is_not_found_by_uuid_and_keeps_it(self):
        f = File.objects.get(pk=_file().pk)
        value = f.uuid
        f.delete()  # soft delete
        self.assertIsNone(file_by_uuid(value))
        File.trash.get(pk=f.pk).restore()
        self.assertEqual(file_by_uuid(value).pk, f.pk)
        self.assertEqual(_uuid_of(f), value)

    def test_bulk_lookup_is_one_query_and_fills_missing(self):
        files = [_file(f'{i}.bin') for i in range(3)]
        with self.assertNumQueries(1):
            found = file_uuids_for(files)
        self.assertEqual(found, {f.pk: f.uuid for f in files})
        _as_if_saved_by_older_code(files[0])
        self.assertNotIn(files[0].pk, file_uuids_for(files, create_missing=False))
        self.assertIsInstance(file_uuids_for(files)[files[0].pk], uuid.UUID)
        self.assertEqual(file_uuids_for([]), {})

    def test_bulk_lookup_takes_a_generator_or_an_iterator(self):
        """Copilot on PR 160 (2364a5f7): a one-pass iterable is read once, not exhausted."""
        files = [_file(f'{i}.bin') for i in range(2)]
        expected = {f.pk: f.uuid for f in files}
        self.assertEqual(file_uuids_for(f for f in files), expected)
        self.assertEqual(file_uuids_for(iter([f.pk for f in files])), expected)
        self.assertEqual(file_uuids_for(File.objects.filter(pk__in=expected).iterator()), expected)

    def test_ids_for_uuids(self):
        a, b = _file('a.bin'), _file('b.bin')
        found = file_ids_for_uuids([a.uuid, str(b.uuid), 'junk', str(uuid.uuid4())])
        self.assertEqual(found, {str(a.uuid): a.pk, str(b.uuid): b.pk})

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
        self.assertIsNotNone(copy.uuid)
        self.assertNotEqual(copy.uuid, _uuid_of(src))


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
    """The non-PostgreSQL path of 0009's backfill."""

    def _run(self):
        mod = importlib.import_module('filer.migrations.0009_file_uuid')

        class _Editor:
            pass
        _Editor.connection = connection
        mod.fill_uuids(apps, _Editor())

    def test_backfill_gives_every_file_a_uuid_and_keeps_existing(self):
        a, b = _file('a.bin'), _file('b.bin')
        kept = a.uuid
        _as_if_saved_by_older_code(b)
        self._run()
        self.assertEqual(_uuid_of(a), kept)
        self.assertIsInstance(_uuid_of(b), uuid.UUID)
        self._run()  # can run again
        self.assertFalse(File._base_manager.filter(uuid__isnull=True).exists())

    def test_backfill_keeps_the_uuids_already_handed_out(self):
        for table in ('django_filer_rest_fileuuid', 'filer_fileuuid'):
            with self.subTest(table=table):
                a = _file('a.bin')
                _as_if_saved_by_older_code(a)
                handed_out = uuid.uuid4()
                with connection.cursor() as cursor:
                    cursor.execute(f'CREATE TABLE {table} (id integer PRIMARY KEY, file_id integer UNIQUE, uuid char(32))')
                    cursor.execute(f'INSERT INTO {table} (id, file_id, uuid) VALUES (1, %s, %s)',
                                   [a.pk, handed_out.hex])
                    cursor.execute(f'INSERT INTO {table} (id, file_id, uuid) VALUES (2, 999999, %s)',
                                   [uuid.uuid4().hex])  # a file that no longer exists
                try:
                    self._run()
                finally:
                    with connection.cursor() as cursor:
                        cursor.execute(f'DROP TABLE {table}')
                self.assertEqual(_uuid_of(a), handed_out)
                self.assertFalse(File._base_manager.filter(pk=999999).exists())


class OtherDatabaseTests(TestCase):
    """Copilot on PR 160: a file is looked up, and filled, in the database it came from."""
    databases = {'default', 'other'}

    def setUp(self):
        self.here = _file('here.bin')
        self.there = File.objects.using('other').create(
            pk=self.here.pk, original_filename='there.bin', file=ContentFile(b'x', name='there.bin'))
        self.assertNotEqual(self.here.uuid, self.there.uuid)

    def _uuid_in(self, alias, file_obj):
        return File._base_manager.using(alias).filter(pk=file_obj.pk).values_list('uuid', flat=True).get()

    def test_file_uuid_uses_the_files_database(self):
        File._base_manager.using('other').filter(pk=self.there.pk).update(uuid=None)
        loaded = File.objects.using('other').get(pk=self.there.pk)
        made = file_uuid(loaded)
        self.assertEqual(made, self._uuid_in('other', self.there))
        self.assertEqual(self._uuid_in('default', self.here), self.here.uuid)  # untouched
        self.assertNotEqual(made, self.here.uuid)

    def test_bulk_lookup_uses_the_querysets_or_the_objects_database(self):
        there = File.objects.using('other').filter(pk=self.there.pk)
        self.assertEqual(file_uuids_for(there), {self.there.pk: self.there.uuid})
        self.assertEqual(file_uuids_for(list(there)), {self.there.pk: self.there.uuid})
        self.assertEqual(file_uuids_for([self.there.pk], using='other'), {self.there.pk: self.there.uuid})
        self.assertEqual(file_uuids_for([self.here.pk]), {self.here.pk: self.here.uuid})
        with self.assertRaises(ValueError):
            file_uuids_for([self.here, list(there)[0]])

    def test_bulk_fill_happens_in_that_database(self):
        File._base_manager.using('other').filter(pk=self.there.pk).update(uuid=None)
        found = file_uuids_for(File.objects.using('other').filter(pk=self.there.pk))
        self.assertEqual(found[self.there.pk], self._uuid_in('other', self.there))
        self.assertEqual(self._uuid_in('default', self.here), self.here.uuid)

    def test_an_explicit_database_wins_over_the_loaded_value(self):
        """Copilot on PR 160 (2364a5f7): the instance's own uuid only answers for its own database."""
        self.assertEqual(file_uuid(self.here, using='other'), self.there.uuid)
        self.assertEqual(self.here.uuid, _uuid_of(self.here))  # not overwritten with the other database's
        self.assertEqual(file_uuid(self.here, using='default'), self.here.uuid)
        self.assertEqual(file_uuid(self.here), self.here.uuid)

    def test_lookups_by_uuid_take_the_database(self):
        self.assertEqual(file_by_uuid(self.there.uuid, using='other').pk, self.there.pk)
        self.assertIsNone(file_by_uuid(self.there.uuid))
        self.assertEqual(file_ids_for_uuids([self.there.uuid], using='other'), {str(self.there.uuid): self.there.pk})
        self.assertEqual(file_ids_for_uuids([self.there.uuid]), {})

    def test_saving_a_stale_instance_fills_its_own_database(self):
        File._base_manager.using('other').filter(pk=self.there.pk).update(uuid=None)
        stale = File.objects.using('other').get(pk=self.there.pk)
        stale.name = 'renamed.bin'
        stale.save(update_fields=['name'])
        self.assertEqual(stale.uuid, self._uuid_in('other', self.there))
        self.assertEqual(self._uuid_in('default', self.here), self.here.uuid)


@skipIf(connection.vendor == 'postgresql', 'checked on PostgreSQL with migrate separately')
class MigrationRollbackTests(TransactionTestCase):
    """Copilot on PR 160: 0009 can be reversed (SQLite refused to drop the UNIQUE column)."""

    def test_0009_reverses_and_applies_again(self):
        _file('a.bin')
        call_command('migrate', 'filer', '0008', verbosity=0)
        columns = [c.name for c in connection.introspection.get_table_description(connection.cursor(), 'filer_file')]
        self.assertNotIn('uuid', columns)
        call_command('migrate', 'filer', verbosity=0)
        self.assertFalse(File._base_manager.filter(uuid__isnull=True).exists())
        constraints = connection.introspection.get_constraints(connection.cursor(), 'filer_file')
        self.assertTrue(any(c['unique'] and c['columns'] == ['uuid'] for c in constraints.values()))
