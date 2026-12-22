"""
BEN-3694: links in stored content that name a filer file by its number,
rewritten to name it by its uuid.

Only the URL forms are matched: ``filer-file-download/<n>/``,
``filer-file-location/<n>/`` and ``filer-file-its-location/<n>/`` (also with a
host or prefix in front). Anything else that holds a file's number, such as
``data-img-filer-id="{{12|filer_file_path}}"``, is left alone.
"""
import re


LINK_BY_NUMBER = re.compile(r'(filer-file-(?:download|location|its-location)/)(\d+)(/)')
LINK_BY_UUID = re.compile(
    r'(filer-file-(?:download|location|its-location)/)'
    r'([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})(/)')


def numbers_in(text):
    """The file numbers named by the links of ``text``."""
    return {int(number) for _, number, _ in LINK_BY_NUMBER.findall(text or '')}


def uuids_in(text):
    """The file uuids (as text) named by the links of ``text``."""
    return {found for _, found, _ in LINK_BY_UUID.findall(text or '')}


def rewrite_links(text, uuid_by_number):
    """
    ``text`` with each link by number made a link by uuid. A link to a file
    with no uuid in ``uuid_by_number`` is left as it is.
    """
    if not text:
        return text

    def replace(match):
        found = uuid_by_number.get(int(match.group(2)))
        return f'{match.group(1)}{found}{match.group(3)}' if found else match.group(0)

    return LINK_BY_NUMBER.sub(replace, text)


def remap_uuid_links(text, uuid_map):
    """
    ``text`` with each link by uuid whose uuid is in ``uuid_map`` (source uuid
    text -> new uuid text) pointing at the new uuid, e.g. for a site clone.
    """
    if not text or not uuid_map or 'filer-file-' not in text:
        return text
    return LINK_BY_UUID.sub(
        lambda m: f'{m.group(1)}{uuid_map.get(m.group(2), m.group(2))}{m.group(3)}', text)
