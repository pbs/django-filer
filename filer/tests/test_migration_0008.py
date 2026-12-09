import importlib

from django.apps import apps
from django.db import connection
from django.test import TestCase

from filer.models.filemodels import File


class MimeTypeBackfillTests(TestCase):
    def test_backfill_guesses_mime_type_from_filename(self):
        mod = importlib.import_module(
            'filer.migrations.0008_thumbnailoption_alter_image_options_and_more')
        png = File.objects.create(original_filename='a.PNG', sha1='x' * 40)
        pdf = File.objects.create(original_filename='doc.pdf', sha1='y' * 40)
        unknown = File.objects.create(original_filename='blob.zzzunknown', sha1='z' * 40)
        done = File.objects.create(original_filename='b.png', mime_type='image/jpeg', sha1='w' * 40)
        File.objects.update(mime_type='application/octet-stream')
        File.objects.filter(pk=done.pk).update(mime_type='image/jpeg')

        class _Editor:  # the backfill only needs the connection alias
            connection = connection

        mod.backfill_mime_types(apps, _Editor())

        for obj in (png, pdf, unknown, done):
            obj.refresh_from_db()
        self.assertEqual(png.mime_type, 'image/png')
        self.assertEqual(pdf.mime_type, 'application/pdf')
        self.assertEqual(unknown.mime_type, 'application/octet-stream')
        self.assertEqual(done.mime_type, 'image/jpeg')  # untouched
