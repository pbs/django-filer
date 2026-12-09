"""
PBS authorization behaviour for NON-superusers (review of PR 157).

The upstream ``FolderPermission`` table is empty on PBS deployments, so access
must come from the PBS role/site rules. A stub roles manager stands in for
``cmsroles`` (which cannot run on Django 5.x), so these tests always run.
"""
from unittest import mock

from django.contrib.admin import helpers
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.sites.models import Site
from django.core import files as dj_files
from django.test import RequestFactory, TestCase
from django.urls import reverse

from filer.models.filemodels import File
from filer.models.foldermodels import Folder
from filer.tests.helpers import filer_obj_as_checkox, get_dir_listing_url


class StubRolesManager:
    """Gives the user a role on ``site_ids`` only."""

    site_ids = set()

    def is_site_admin(self, user):
        return False

    def has_perm_on_site(self, user, site_id, perm):
        return site_id in self.site_ids

    def get_accessible_sites(self, user):
        return set(self.site_ids)

    def get_administered_sites(self, user):
        return []


def _file(folder, name='f.bin', **kwargs):
    return File.objects.create(
        original_filename=name, folder=folder,
        file=dj_files.base.ContentFile(b'data-' + name.encode(), name=name), **kwargs)


class PBSNonSuperuserTests(TestCase):
    def setUp(self):
        self.site1 = Site.objects.get(id=1)
        self.site2 = Site.objects.create(domain='other.example.com', name='other')
        StubRolesManager.site_ids = {self.site1.id}
        patcher = mock.patch(
            'filer.utils.cms_roles.get_roles_manager', return_value=StubRolesManager())
        patcher.start()
        self.addCleanup(patcher.stop)

        User = get_user_model()
        self.user = User.objects.create_user('editor', password='secret', is_staff=True)
        self.user.user_permissions.set(Permission.objects.filter(content_type__app_label='filer'))
        self.client.login(username='editor', password='secret')

        self.own = Folder.objects.create(name='own', folder_type=Folder.SITE_FOLDER, site=self.site1)
        self.own_child = Folder.objects.create(
            name='own_child', folder_type=Folder.SITE_FOLDER, site=self.site1, parent=self.own)
        self.foreign = Folder.objects.create(name='foreign', folder_type=Folder.SITE_FOLDER, site=self.site2)
        self.core = Folder.objects.create(name='core', folder_type=Folder.CORE_FOLDER)

    # ---- item 2: no FolderPermission rows must not mean "no access"
    def test_model_permissions_do_not_depend_on_folderpermission_table(self):
        request = RequestFactory().get('/')
        request.user = self.user
        self.assertTrue(self.own.has_read_permission(request))
        # editing a ROOT site folder needs a site-admin role (PBS rule) ...
        self.assertFalse(self.own.has_edit_permission(request))
        # ... a child folder only needs a role on the site
        self.assertTrue(self.own_child.has_edit_permission(request))
        self.assertTrue(self.own.has_add_children_permission(request))
        self.assertFalse(self.foreign.has_edit_permission(request))
        self.assertFalse(self.foreign.has_add_children_permission(request))
        self.assertFalse(self.core.has_add_children_permission(request))

    def test_owner_does_not_bypass_site_rules(self):
        # upstream treated the owner as always allowed; PBS must not
        self.foreign.owner = self.user
        self.foreign.save()
        request = RequestFactory().get('/')
        request.user = self.user
        self.assertFalse(self.foreign.has_edit_permission(request))

    def test_listing_shows_own_site_content_not_foreign(self):
        f = _file(self.own, 'mine.bin')
        _file(self.foreign, 'theirs.bin')
        response = self.client.get(get_dir_listing_url(self.own))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'own_child')
        self.assertContains(response, 'mine.bin')
        self.assertTrue(File.objects.filter(pk=f.pk).exists())

        response = self.client.get(get_dir_listing_url(None))
        self.assertContains(response, 'own')
        self.assertNotContains(response, 'foreign')

    def test_foreign_site_folder_listing_is_denied(self):
        response = self.client.get(get_dir_listing_url(self.foreign))
        self.assertEqual(response.status_code, 403)

    def test_private_file_is_served_to_non_owner(self):
        from filer.server.views import serve_protected_file
        f = _file(self.own, 'secret.bin', is_public=False)
        request = RequestFactory().get('/')
        request.user = self.user
        # must not raise Http404: reads were never restricted on PBS
        response = serve_protected_file(request, f.file.name)
        self.assertEqual(response.status_code, 200)

    # ---- item 3: PBS site/role/readonly checks
    def _upload(self, folder):
        response = self.client.post(
            reverse('admin:filer-ajax_upload', args=(folder.pk,)),
            {'Filename': 'up.txt', 'Filedata': dj_files.base.ContentFile(b'hello', name='up.txt')})
        return response.content.decode()

    def test_upload_allowed_only_in_valid_destinations(self):
        self.assertNotIn('error', self._upload(self.own))
        self.assertTrue(File.objects.filter(folder=self.own, original_filename='up.txt').exists())
        self.assertIn('error', self._upload(self.foreign))
        self.assertIn('error', self._upload(self.core))
        self.assertFalse(File.objects.filter(folder__in=[self.foreign, self.core]).exists())

    def test_upload_denied_in_restricted_folder_without_restriction_perm(self):
        self.own.restricted = True
        self.own.save()
        self.user.user_permissions.remove(
            Permission.objects.get(codename='can_restrict_operations'))
        self.assertIn('error', self._upload(Folder.objects.get(pk=self.own.pk)))

    def _action(self, action, items, **extra):
        data = {'action': action, 'post': 'yes',
                helpers.ACTION_CHECKBOX_NAME: [filer_obj_as_checkox(i) for i in items]}
        data.update(extra)
        return self.client.post(get_dir_listing_url(self.own), data, follow=True)

    def test_move_into_other_site_or_core_is_refused(self):
        f = _file(self.own, 'm.bin')
        for dest in (self.foreign, self.core):
            self._action('move_files_and_folders', [f], destination=dest.pk)
            f.refresh_from_db()
            self.assertEqual(f.folder_id, self.own.pk)

    def test_move_within_own_site_works(self):
        f = _file(self.own, 'm.bin')
        self._action('move_files_and_folders', [f], destination=self.own_child.pk)
        f.refresh_from_db()
        self.assertEqual(f.folder_id, self.own_child.pk)

    def test_cannot_move_files_out_of_core_or_foreign_folder(self):
        f = _file(self.core, 'c.bin')
        self.client.post(get_dir_listing_url(self.core), {
            'action': 'move_files_and_folders', 'post': 'yes',
            'destination': self.own.pk,
            helpers.ACTION_CHECKBOX_NAME: [filer_obj_as_checkox(f)]}, follow=True)
        f.refresh_from_db()
        self.assertEqual(f.folder_id, self.core.pk)

    def test_rename_resize_and_public_actions_are_not_offered(self):
        from filer.admin.folderadmin import FolderAdmin
        from django.contrib import admin
        request = RequestFactory().get('/')
        request.user = self.user
        offered = FolderAdmin(Folder, admin.site).get_actions(request)
        for name in ('rename_files', 'resize_images', 'files_set_public', 'files_set_private'):
            self.assertNotIn(name, offered)

    # ---- item 4: copy must never share a storage object
    def test_copy_creates_distinct_storage_object_and_resets_restricted(self):
        src = _file(self.own, 'dup.bin', restricted=True)
        self._action('copy_files_and_folders', [src], destination=self.own_child.pk, suffix='')
        copies = File.objects.filter(folder=self.own_child)
        self.assertEqual(copies.count(), 1)
        copy = copies.get()
        self.assertNotEqual(copy.pk, src.pk)
        self.assertNotEqual(copy.file.name, File.objects.get(pk=src.pk).file.name)
        self.assertFalse(copy.restricted)
        # source still intact on storage
        self.assertTrue(File.objects.get(pk=src.pk).file.storage.exists(File.objects.get(pk=src.pk).file.name))

    def test_copy_twice_never_collides(self):
        src = _file(self.own, 'dup.bin')
        other = Folder.objects.create(name='other', folder_type=Folder.SITE_FOLDER, site=self.site1)
        # a file with the same name already living at the destination path
        _file(other, 'dup2.bin')
        self._action('copy_files_and_folders', [src], destination=other.pk, suffix='')
        self.assertEqual(File.objects.filter(folder=other, original_filename='dup.bin').count(), 1)
        names = list(File.objects.filter(folder__in=[self.own, other]).values_list('file', flat=True))
        self.assertEqual(len(names), len(set(names)))

    def test_copy_refuses_existing_name_at_destination(self):
        src = _file(self.own, 'same.bin')
        _file(self.own_child, 'same.bin')
        self._action('copy_files_and_folders', [src], destination=self.own_child.pk, suffix='')
        self.assertEqual(File.objects.filter(folder=self.own_child).count(), 1)

    # ---- restriction toggling needs can_restrict_operations
    def test_cannot_enable_restriction_without_permission(self):
        self.user.user_permissions.remove(
            Permission.objects.get(codename='can_restrict_operations'))
        f = _file(self.own, 'r.bin')
        self._action('enable_restriction', [f])
        f.refresh_from_db()
        self.assertFalse(f.restricted)

    def test_can_enable_restriction_with_permission(self):
        f = _file(self.own, 'r.bin')
        self._action('enable_restriction', [f])
        f.refresh_from_db()
        self.assertTrue(f.restricted)

    # ---- review: delete of a missing folder is a 404, not a 500
    def test_folder_delete_view_missing_object_is_404(self):
        response = self.client.get(reverse('admin:filer_folder_delete', args=(999999,)))
        self.assertEqual(response.status_code, 404)


class PBSMiscReviewFixesTests(TestCase):
    def test_export_dialog_template_compiles(self):
        from django.template.loader import get_template
        get_template('image_filer/include/export_dialog.html')

    def test_trash_restore_template_compiles_and_has_jquery_base(self):
        from django.template import Context, Template
        out = Template('{% load filer_admin_tags %}{% admin_js_base %}').render(Context())
        self.assertTrue(out.endswith('admin/js/vendor/jquery/'))

    def test_ico_is_an_image(self):
        from filer.models.imagemodels import Image
        self.assertTrue(Image.matches_file_type('favicon.ico', None, 'image/vnd.microsoft.icon'))
        self.assertTrue(Image.matches_file_type('favicon.ico', None, 'image/x-icon'))

    def test_credit_limit_enforced_on_save(self):
        from django.core.exceptions import ValidationError
        from filer.models.imagemodels import Image
        img = Image(original_filename='a.png', default_credit='x' * 31, sha1='a' * 40)
        with self.assertRaises(ValidationError):
            img.save()


class PBSDeleteCountAndStorageTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        self.admin = get_user_model().objects.create_superuser('root', 'r@example.com', 'secret')
        self.client.login(username='root', password='secret')

    def test_delete_message_counts_recursively(self):
        site = Site.objects.get(id=1)
        top = Folder.objects.create(name='top', folder_type=Folder.SITE_FOLDER, site=site)
        sub = Folder.objects.create(name='sub', folder_type=Folder.SITE_FOLDER, site=site, parent=top)
        _file(top, 'a.bin')
        _file(sub, 'b.bin')
        response = self.client.post(get_dir_listing_url(None), {
            'action': 'delete_files_or_folders', 'post': 'yes',
            helpers.ACTION_CHECKBOX_NAME: [filer_obj_as_checkox(top)]}, follow=True)
        messages = [str(m) for m in response.context['messages']]
        # top + sub + 2 files
        self.assertTrue(any('Successfully deleted 4 files' in m for m in messages), messages)

    def test_trashed_file_has_no_url(self):
        f = File.objects.get(pk=_file(None, 'gone.bin').pk)
        f.delete()  # soft delete
        trashed = File.trash.get(pk=f.pk)
        self.assertEqual(trashed.file.url, '')
        self.assertEqual(trashed.file.get_thumbnails(), [])

    def test_filer_check_does_not_treat_trashed_files_as_orphans(self):
        from io import StringIO
        from django.core.management import call_command
        f = File.objects.get(pk=_file(None, 'keep.bin').pk)  # as loaded from the DB
        f.delete()
        trashed = File.trash.get(pk=f.pk)
        storage = trashed.file.storage
        self.assertTrue(storage.exists(trashed.file.name), trashed.file.name)
        call_command('filer_check', '--delete-orphans', '--noinput', stdout=StringIO(), stderr=StringIO())
        self.assertTrue(storage.exists(trashed.file.name))


class LegacyClipboardEndpointTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from filer.models.clipboardmodels import Clipboard
        User = get_user_model()
        self.mine = User.objects.create_user('mine', password='secret', is_staff=True)
        self.other = User.objects.create_user('other', password='secret', is_staff=True)
        self.other_clip = Clipboard.objects.create(user=self.other)
        self.victim = _file(None, 'victim.bin')
        self.other_clip.append_file(self.victim)
        self.client.login(username='mine', password='secret')

    def test_cannot_delete_or_discard_someone_elses_clipboard(self):
        for name in ('filer-delete_clipboard', 'filer-discard_clipboard'):
            response = self.client.post(
                reverse('admin:' + name), {'clipboard_id': self.other_clip.pk})
            self.assertEqual(response.status_code, 403)
        self.assertTrue(File.objects.filter(pk=self.victim.pk).exists())
        self.assertEqual(self.other_clip.files.count(), 1)

    def test_cannot_paste_someone_elses_clipboard(self):
        site = Site.objects.get(id=1)
        dest = Folder.objects.create(name='dest', folder_type=Folder.SITE_FOLDER, site=site)
        response = self.client.post(reverse('admin:filer-paste_clipboard_to_folder'), {
            'clipboard_id': self.other_clip.pk, 'folder_id': dest.pk})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(File.objects.filter(folder=dest).exists())


class FileFloatDimensionsTests(TestCase):
    def test_dimensions_render_without_decimals(self):
        from django.template import Context, Template
        out = Template('{{ w|floatformat }}x{{ h|floatformat }}').render(Context({'w': 640.0, 'h': 480.0}))
        self.assertEqual(out, '640x480')

