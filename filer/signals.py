"""BEN-3694: every filer file gets its FileUuid when it is made."""
from django.db.models.signals import post_save


def make_file_uuid(sender, instance, created, raw=False, using=None, **kwargs):
    from .models import File, FileUuid

    if created and not raw and isinstance(instance, File):
        # in the database the file was saved to (``file.save(using=...)``), not the router's
        FileUuid.objects.using(using).get_or_create(file_id=instance.pk)


def connect():
    # No sender: File's subclasses (Image, Archive, a custom image model)
    # send their own post_save.
    post_save.connect(make_file_uuid, dispatch_uid='filer.make_file_uuid')
