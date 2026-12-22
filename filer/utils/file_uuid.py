"""
BEN-3694: the public uuid of a filer file (``File.uuid``), for download links.

Every helper works on one database: the one given as ``using``, else the one
the given file(s) or queryset came from, else the router's choice. A file
loaded from another database is never looked up, or filled, in the default one
(primary keys can overlap across databases).
"""
import uuid as uuid_module

from django.db.models import QuerySet


def _as_uuids(values):
    found = set()
    for value in values:
        try:
            found.add(value if isinstance(value, uuid_module.UUID) else uuid_module.UUID(str(value)))
        except (ValueError, AttributeError, TypeError):
            continue
    return found


def _files(using):
    from ..models import File

    manager = File._base_manager
    return manager.using(using) if using else manager.all()


def _alias_of(file_obj):
    return getattr(getattr(file_obj, '_state', None), 'db', None)


def _alias_of_many(files):
    """The one database of ``files`` (a queryset, or File objects and ids); None for the router's choice."""
    if isinstance(files, QuerySet):
        return files.db
    aliases = {_alias_of(f) for f in files} - {None}
    if len(aliases) > 1:
        raise ValueError(f'files from several databases ({", ".join(sorted(aliases))}): '
                         'look them up one database at a time')
    return aliases.pop() if aliases else None


def _fill(file_ids, using=None):
    """
    Give the files among ``file_ids`` that have no uuid one, each its own
    (files saved by code older than the field). A uuid made meanwhile by
    another request is kept.
    """
    files = _files(using)
    for file_id in file_ids:
        files.filter(pk=file_id, uuid__isnull=True).update(uuid=uuid_module.uuid4())


def file_uuid(file_obj, using=None):
    """
    The uuid of a file (a ``File`` or its id), or ``None`` for a file that
    doesn't exist. One is made now for a file that has none. A ``File`` is
    looked up in the database it was loaded from.
    """
    from ..models import File

    own = _alias_of(file_obj)
    # the instance's own value only answers for its own database
    same_database = using is None or own is None or using == own
    loaded = getattr(file_obj, '__dict__', {}).get('uuid') if same_database else None
    if loaded:
        return loaded
    using = using or own
    file_id = getattr(file_obj, 'pk', file_obj)
    rows = _files(using).filter(pk=file_id)
    found = rows.values_list('uuid', flat=True).first()
    if found is None:
        _fill([file_id], using)
        found = rows.values_list('uuid', flat=True).first()
    if found and isinstance(file_obj, File) and same_database:
        file_obj.uuid = found
    return found


def file_by_uuid(value, using=None):
    """
    The live (not trashed) filer file with this uuid, or ``None`` for a value
    that is not a uuid or names no such file.
    """
    from ..models import File

    wanted = _as_uuids([value])
    if not wanted:
        return None
    files = File.objects.using(using) if using else File.objects.all()
    return files.filter(uuid=wanted.pop()).first()


def file_uuids_for(files, create_missing=True, using=None):
    """
    ``{file id: uuid}`` for many files in one query, e.g. for a folder
    listing. ``files`` is a queryset, or ``File`` objects and ids (any
    iterable, a generator too), all from one
    database (``ValueError`` otherwise: an id-keyed result can't hold two).
    Files without a uuid (saved by code older than the field) get one, unless
    ``create_missing`` is false.
    """
    if not isinstance(files, QuerySet):
        files = list(files)  # a generator or iterator is read twice below
    using = using or _alias_of_many(files)
    file_ids = {getattr(f, 'pk', f) for f in files} - {None}
    if not file_ids:
        return {}
    rows = list(_files(using).filter(pk__in=file_ids).values_list('pk', 'uuid'))
    found = {pk: value for pk, value in rows if value}
    missing = [pk for pk, value in rows if not value]
    if missing and create_missing:
        _fill(missing, using)
        found.update(_files(using).filter(pk__in=missing).values_list('pk', 'uuid'))
    return found


def file_ids_for_uuids(uuids, using=None):
    """
    ``{uuid text: file id}`` for the uuids that name a file, in one query.
    Values that are not uuids, or name no file, are left out.
    """
    wanted = _as_uuids(uuids)
    if not wanted:
        return {}
    return {str(found_uuid): file_id for found_uuid, file_id
            in _files(using).filter(uuid__in=wanted).values_list('uuid', 'pk')}
