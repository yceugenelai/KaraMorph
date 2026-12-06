"""Readable song folders with conservative, recoverable legacy migration."""
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import uuid

_titles = {}
_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _key(workspace, identifier):
    return str(Path(workspace).resolve()), identifier


def _safe_identifier(identifier):
    return isinstance(identifier, str) and bool(identifier) and identifier not in ('.', '..') and not any(c in identifier for c in '/\\:')


def _title(value):
    text = _INVALID.sub('_', str(value or '')).strip(' .')
    # Keep enough headroom for nested worker paths on Windows.
    text = text[:40].rstrip(' .')
    return text or 'song'


def register_songs(workspace, songs):
    for song in songs:
        identifier = song.get('id')
        if _safe_identifier(identifier) and re.fullmatch(r'[0-9a-f]{20}', identifier):
            _titles[_key(workspace, identifier)] = _title(song.get('title'))


def _journal(root, identifier):
    return root / ('.karamorph-migrate-' + identifier + '.json')


def _remap(value, old, new):
    if isinstance(value, dict):
        return {k: _remap(v, old, new) for k, v in value.items()}
    if isinstance(value, list):
        return [_remap(v, old, new) for v in value]
    if isinstance(value, str):
        normalized = value.replace('/', '\\').casefold()
        prefix = old.replace('/', '\\').casefold()
        if normalized == prefix or normalized.startswith(prefix + '\\'):
            return new + value[len(old):]
    return value


def _inside(root, relative):
    path = Path(relative)
    if path.is_absolute() or '..' in path.parts or not path.parts:
        raise ValueError('Unsafe song migration path')
    candidate = root / path
    if not candidate.resolve().is_relative_to(root.resolve()):
        raise ValueError('Song migration path escapes its directory')
    return candidate


def _has_external_references(root, old):
    """Do not move a song referenced by metadata outside its own folder."""
    old_text = str(old.resolve())
    markers = {json.dumps(old_text, ensure_ascii=ascii_only)[1:-1].casefold()
               for ascii_only in (True, False)}
    markers.add(old_text.replace('\\', '/').casefold())
    def fail(error):
        raise error
    for child in root.iterdir():
        if child == old or not child.is_dir():
            continue
        if child.is_symlink() or child.resolve().parent != root.resolve():
            raise ValueError('Other song directory contains a link')
        for folder, dirs, files in os.walk(child, followlinks=False, onerror=fail):
            for name in dirs:
                directory = Path(folder) / name
                if directory.is_symlink() or not directory.resolve().is_relative_to(child.resolve()):
                    raise ValueError('Other song directory contains a link')
            for name in files:
                path = Path(folder) / name
                if path.suffix.lower() != '.json':
                    continue
                if path.is_symlink():
                    raise ValueError('Other song metadata is a link')
                contents = path.read_text(encoding='utf-8').casefold()
                if any(marker in contents for marker in markers):
                    return True
    return False


def external_reference_ids(workspace):
    """Read metadata once before a batch migration to protect cross-song paths."""
    root = Path(workspace) / 'songs'
    if not root.is_dir():
        return set()
    if root.is_symlink() or root.resolve().parent != Path(workspace).resolve():
        raise ValueError('Unsafe songs directory')
    referenced = set()
    pattern = re.compile(r'(?:^|/)songs/([0-9a-f]{20})(?=/|["\']|$)', re.IGNORECASE)
    def fail(error):
        raise error
    for child in root.iterdir():
        if not child.is_dir():
            continue
        if child.is_symlink() or child.resolve().parent != root.resolve():
            raise ValueError('Song directory contains a link')
        owner = child.name[:20].casefold()
        for folder, dirs, files in os.walk(child, followlinks=False, onerror=fail):
            for name in dirs:
                directory = Path(folder) / name
                if directory.is_symlink() or not directory.resolve().is_relative_to(child.resolve()):
                    raise ValueError('Song directory contains a link')
            for name in files:
                path = Path(folder) / name
                if path.suffix.lower() != '.json':
                    continue
                if path.is_symlink():
                    raise ValueError('Song metadata is a link')
                text = path.read_text(encoding='utf-8').replace('\\\\', '/').replace('\\/', '/').replace('\\', '/')
                referenced.update(match.group(1).casefold() for match in pattern.finditer(text)
                                  if match.group(1).casefold() != owner)
    return referenced


def _finish(root, journal):
    data = json.loads(journal.read_text(encoding='utf-8'))
    old_name, new_name = data['old'], data['new']
    if (not _safe_identifier(old_name) or not _safe_identifier(new_name) or
            not new_name.startswith(old_name + '_')):
        raise ValueError('Unsafe song migration journal')
    old, new = root / old_name, root / new_name
    if old.exists() and not new.exists():
        if old.is_symlink() or old.resolve().parent != root.resolve():
            raise ValueError('Unsafe song directory')
        for item in data['files']:
            original = _inside(old, item['path'])
            if not original.is_file() or hashlib.sha256(original.read_bytes()).hexdigest() != item['original_sha256']:
                raise ValueError('Song metadata changed during migration')
        old.rename(new)
    if old.exists() or not new.is_dir() or new.is_symlink() or new.resolve().parent != root.resolve():
        raise ValueError('Song migration destination conflict')
    for item in data['files']:
        final = _inside(new, item['path'])
        temporary = _inside(new, item['temp'])
        if temporary.is_file() and not temporary.is_symlink():
            if hashlib.sha256(temporary.read_bytes()).hexdigest() != item['sha256']:
                raise ValueError('Staged song metadata changed during migration')
            temporary.replace(final)
        elif final.is_file():
            original = final.read_bytes()
            current_hash = hashlib.sha256(original).hexdigest()
            if current_hash == item['sha256']:
                continue
            if current_hash != item.get('original_sha256'):
                raise ValueError('Incomplete song metadata migration')
            # A staged file may have been removed after the directory rename.
            # Recreate it only if the untouched original produces exactly the
            # payload recorded in the journal; never overwrite later edits.
            value = json.loads(original.decode('utf-8'))
            updated = _remap(value, str(old.resolve()), str(new.resolve()))
            payload = (json.dumps(updated, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
            if hashlib.sha256(payload).hexdigest() != item['sha256']:
                raise ValueError('Incomplete song metadata migration')
            with temporary.open('xb') as stream:
                stream.write(payload)
            temporary.replace(final)
        else:
            raise ValueError('Incomplete song metadata migration')
    # Cache entries use absolute image paths. Preserve them where possible;
    # a failure only causes ordinary background preprocessing on next use.
    try:
        from app.depth_cache import reindex_moved_directory
        reindex_moved_directory(old, new)
    except (OSError, ValueError, KeyError, TypeError):
        logging.exception('Could not reindex migrated background caches')
    journal.unlink()
    return new


def migrate_song(workspace, identifier, title, external_refs=None):
    if not _safe_identifier(identifier):
        raise ValueError('Invalid song identifier')
    if not re.fullmatch(r'[0-9a-f]{20}', identifier):
        return None
    root = Path(workspace) / 'songs'
    if not root.is_dir():
        return None
    if root.is_symlink() or root.resolve().parent != Path(workspace).resolve():
        raise ValueError('Unsafe songs directory')
    journal = _journal(root, identifier)
    if journal.is_file():
        return _finish(root, journal)
    old = root / identifier
    if not old.is_dir():
        return None
    if old.is_symlink() or old.resolve().parent != root.resolve():
        raise ValueError('Unsafe song directory')
    new = root / (identifier + '_' + _title(title))
    if new.exists():
        raise FileExistsError('Song destination already exists')
    if ((external_refs is None and _has_external_references(root, old)) or
            (external_refs is not None and identifier.casefold() in external_refs)):
        raise ValueError('Another song references this song directory')
    updates = []
    # Read every JSON before writing anything; invalid metadata prevents moving.
    def walk_error(error):
        raise error
    for folder, dirs, files in os.walk(old, followlinks=False, onerror=walk_error):
        for name in dirs:
            child = Path(folder) / name
            if child.is_symlink() or not child.resolve().is_relative_to(old.resolve()):
                raise ValueError('Song directory contains a link')
        for name in files:
            path = Path(folder) / name
            if path.is_symlink():
                raise ValueError('Song directory contains a link')
            if path.suffix.lower() != '.json':
                continue
            original = path.read_bytes()
            value = json.loads(original.decode('utf-8'))
            updated = _remap(value, str(old.resolve()), str(new.resolve()))
            if updated != value:
                payload = (json.dumps(updated, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
                updates.append((path, payload, hashlib.sha256(original).hexdigest()))
    staged = []
    journal_written = False
    try:
        records = []
        nonce = uuid.uuid4().hex
        for path, payload, original_sha in updates:
            temp = path.with_name(path.name + '.karamorph-' + nonce + '.tmp')
            temp.write_bytes(payload)
            staged.append(temp)
            records.append({'path': str(path.relative_to(old)), 'temp': str(temp.relative_to(old)),
                            'sha256': hashlib.sha256(payload).hexdigest(), 'original_sha256': original_sha})
        from app.storage import atomic_json
        atomic_json(journal, {'old': old.name, 'new': new.name, 'files': records})
        journal_written = True
        return _finish(root, journal)
    finally:
        if not journal_written:
            for path in staged:
                path.unlink(missing_ok=True)


def song_folder(workspace, identifier):
    if not _safe_identifier(identifier):
        raise ValueError('Invalid song identifier')
    root = Path(workspace) / 'songs'
    journal = _journal(root, identifier)
    legacy = root / identifier
    if legacy.exists():
        return legacy
    if journal.is_file():
        _finish(root, journal)
    if root.is_dir():
        matches = [p for p in root.iterdir() if p.name.startswith(identifier + '_') and p.is_dir()]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ValueError('Ambiguous song directories for ' + identifier)
    title = _titles.get(_key(workspace, identifier))
    return root / (identifier + '_' + title) if title else legacy
