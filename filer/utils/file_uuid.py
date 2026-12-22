"""BEN-3694: the public uuid of a filer file (``File.uuid``), for download links."""
import uuid as uuid_module


def _as_uuids(values):
    found = set()
    for value in values:
        try:
            found.add(value if isinstance(value, uuid_module.UUID) else uuid_module.UUID(str(value)))
        except (ValueError, AttributeError, TypeError):
            continue
    return found


def _fill(file_ids):
    """
    Give the files among ``file_ids`` that have no uuid one, as one each
    (files saved by code older than the field). A uuid made meanwhile by
    another request is kept.
    """
    from ..models import File

    for file_id in file_ids:
        File._base_manager.filter(pk=file_id, uuid__isnull=True).update(uuid=uuid_module.uuid4())


def file_uuid(file_obj):
    """
    The uuid of a file (a ``File`` or its id), or ``None`` for a file that
    doesn't exist. One is made now for a file that has none.
    """
    from ..models import File

    loaded = getattr(file_obj, '__dict__', {}).get('uuid')
    if loaded:
        return loaded
    file_id = getattr(file_obj, 'pk', file_obj)
    files = File._base_manager.filter(pk=file_id)
    found = files.values_list('uuid', flat=True).first()
    if found is None:
        _fill([file_id])
        found = files.values_list('uuid', flat=True).first()
    if found and isinstance(file_obj, File):
        file_obj.uuid = found
    return found


def file_by_uuid(value):
    """
    The live (not trashed) filer file with this uuid, or ``None`` for a value
    that is not a uuid or names no such file.
    """
    from ..models import File

    wanted = _as_uuids([value])
    if not wanted:
        return None
    return File.objects.filter(uuid=wanted.pop()).first()


def file_uuids_for(files, create_missing=True):
    """
    ``{file id: uuid}`` for many files (``File`` objects or ids) in one query,
    e.g. for a folder listing. Files without a uuid (saved by code older than
    the field) get one, unless ``create_missing`` is false.
    """
    from ..models import File

    file_ids = {getattr(f, 'pk', f) for f in files} - {None}
    if not file_ids:
        return {}
    rows = list(File._base_manager.filter(pk__in=file_ids).values_list('pk', 'uuid'))
    found = {pk: value for pk, value in rows if value}
    missing = [pk for pk, value in rows if not value]
    if missing and create_missing:
        _fill(missing)
        found.update(File._base_manager.filter(pk__in=missing).values_list('pk', 'uuid'))
    return found


def file_ids_for_uuids(uuids):
    """
    ``{uuid text: file id}`` for the uuids that name a file, in one query.
    Values that are not uuids, or name no file, are left out.
    """
    from ..models import File

    wanted = _as_uuids(uuids)
    if not wanted:
        return {}
    return {str(found_uuid): file_id for found_uuid, file_id
            in File._base_manager.filter(uuid__in=wanted).values_list('uuid', 'pk')}
