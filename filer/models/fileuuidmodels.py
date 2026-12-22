"""
BEN-3694: the public identifier of a filer file in download links.

Random and unique, unlike the numeric id (which anyone can count through) and
the sha1 (a hash of the content: copies, clones and re-uploads share it). It
lives in a table of its own, one row per file, so ``filer_file`` itself is not
altered.

Rows are made for every new file by a ``post_save`` handler
(``filer.signals``) and, for a file that has none, on demand by
``filer.utils.file_uuid.file_uuid``.
"""
import uuid

from django.db import models
from django.utils.translation import gettext_lazy as _


__all__ = ['FileUuid']


class FileUuid(models.Model):
    file = models.OneToOneField(
        'filer.File',
        on_delete=models.CASCADE,
        related_name='download_uuid',
    )
    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    class Meta:
        app_label = 'filer'
        verbose_name = _('file uuid')
        verbose_name_plural = _('file uuids')

    def __str__(self):
        return f'{self.file_id}: {self.uuid}'
