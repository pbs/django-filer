"""BEN-3694: the public uuid of a filer file, for download links."""
import uuid as uuid_module

from django.db import IntegrityError, transaction


def file_uuid(file_obj):
    """
    The uuid of a file (a ``File`` or its id). One is made now for a file that
    has none (files made without the post_save signal, e.g. a bulk insert).
    """
    from ..models import FileUuid

    file_id = getattr(file_obj, 'pk', file_obj)
    existing = FileUuid.objects.filter(file_id=file_id).values_list('uuid', flat=True).first()
    if existing:
        return existing
    try:
        with transaction.atomic():
            return FileUuid.objects.create(file_id=file_id).uuid
    except IntegrityError:  # made meanwhile by another request
        return FileUuid.objects.filter(file_id=file_id).values_list('uuid', flat=True).first()


def file_by_uuid(value):
    """
    The live (not trashed) filer file with this uuid, or ``None`` for a value
    that is not a uuid or names no such file.
    """
    from ..models import File

    try:
        wanted = value if isinstance(value, uuid_module.UUID) else uuid_module.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None
    return File.objects.filter(download_uuid__uuid=wanted).first()


def file_uuids_for(files, create_missing=True):
    """
    ``{file id: uuid}`` for many files (``File`` objects or ids) in one query,
    e.g. for a folder listing. Files without a row (made by a process that did
    not know the table) get one, unless ``create_missing`` is false.
    """
    from ..models import FileUuid

    file_ids = [getattr(f, 'pk', f) for f in files]
    file_ids = [pk for pk in file_ids if pk is not None]
    if not file_ids:
        return {}
    found = dict(FileUuid.objects.filter(file_id__in=file_ids).values_list('file_id', 'uuid'))
    missing = [pk for pk in set(file_ids) if pk not in found]
    if missing and create_missing:
        FileUuid.objects.bulk_create([FileUuid(file_id=pk) for pk in missing], ignore_conflicts=True)
        found.update(FileUuid.objects.filter(file_id__in=missing).values_list('file_id', 'uuid'))
    return found


def file_ids_for_uuids(uuids):
    """
    ``{uuid text: file id}`` for the uuids that name a file, in one query.
    Values that are not uuids, or name no file, are left out.
    """
    from ..models import FileUuid

    wanted = set()
    for value in uuids:
        try:
            wanted.add(value if isinstance(value, uuid_module.UUID) else uuid_module.UUID(str(value)))
        except (ValueError, AttributeError, TypeError):
            continue
    if not wanted:
        return {}
    return {str(found_uuid): file_id for found_uuid, file_id
            in FileUuid.objects.filter(uuid__in=wanted).values_list('uuid', 'file_id')}
