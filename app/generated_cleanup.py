"""Conservative preview and removal of unreferenced generated job directories."""
import json
import os
from pathlib import Path
import re
import shutil

from app.storage import song_dir

JOB_FOLDERS = ('separation_jobs', 'fx_jobs', 'style_jobs')
JOB_ID = re.compile(r'^[0-9a-f]{32}$')


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _read_references(path, candidates, root):
    payload = json.loads(path.read_text(encoding='utf-8'))
    result = set()
    for text in _strings(payload):
        normalized = text.replace('\\', '/').casefold()
        for candidate in candidates:
            absolute = str(candidate.resolve()).replace('\\', '/').casefold()
            relative = candidate.relative_to(root).as_posix().casefold()
            if (normalized == absolute or normalized.startswith(absolute + '/') or
                    normalized == relative or normalized.startswith(relative + '/')):
                result.add(candidate)
    return result


def _json_files(root, exclude=()):
    def fail(error):
        raise error
    excluded = set(exclude)
    for folder, dirs, files in os.walk(root, followlinks=False, onerror=fail):
        for name in dirs:
            child = Path(folder) / name
            if child not in excluded and (child.is_symlink() or not child.resolve().is_relative_to(root.resolve())):
                raise ValueError('Song directory contains a link')
        dirs[:] = [name for name in dirs if (Path(folder) / name) not in excluded]
        for name in files:
            path = Path(folder) / name
            if path.suffix.lower() == '.json' and path.is_symlink():
                raise ValueError('Song metadata is a link')
            if path.suffix.lower() == '.json':
                yield path


def _size(root):
    total = 0
    def fail(error):
        raise error
    for folder, dirs, files in os.walk(root, followlinks=False, onerror=fail):
        for name in dirs:
            directory = Path(folder) / name
            if directory.is_symlink() or not directory.resolve().is_relative_to(root.resolve()):
                raise ValueError('Generated job contains a symbolic link')
        for name in files:
            path = Path(folder) / name
            if path.is_symlink():
                raise ValueError('Generated job contains a symbolic link')
            total += path.stat().st_size
    return total


def find_unused_jobs(workspace, identifier):
    root = song_dir(Path(workspace), identifier)
    if not root.is_dir() or root.is_symlink():
        return []
    candidates = []
    for name in JOB_FOLDERS:
        folder = root / name
        if folder.is_dir() and not folder.is_symlink() and folder.resolve().parent == root.resolve():
            for child in folder.iterdir():
                if (child.is_dir() and not child.is_symlink() and JOB_ID.fullmatch(child.name)
                        and child.resolve().parent == folder.resolve()):
                    candidates.append(child)
    referenced = set()
    # Another song's generated metadata can refer to these files too.
    for path in _json_files(root.parent, exclude=candidates):
        referenced.update(_read_references(path, candidates, root))
    # A live style job may refer to a separation job; follow those links.
    pending = list(referenced)
    while pending:
        current = pending.pop()
        for path in _json_files(current):
            for found in _read_references(path, candidates, root) - referenced:
                referenced.add(found)
                pending.append(found)
    return [{'path': path, 'bytes': _size(path)} for path in candidates if path not in referenced]


def remove_unused_jobs(workspace, identifier, selected):
    """Recheck references immediately before removing only reviewed job folders."""
    root = song_dir(Path(workspace), identifier).resolve()
    allowed = {item['path'].resolve() for item in find_unused_jobs(workspace, identifier)}
    targets = []
    for raw in selected:
        path = Path(raw)
        resolved = path.resolve()
        if (path.is_symlink() or resolved not in allowed or not JOB_ID.fullmatch(resolved.name)
                or resolved.parent.parent != root or resolved.parent.name not in JOB_FOLDERS):
            raise ValueError('Generated job changed or is no longer safe to remove')
        # Confirm the final absolute path is still the reviewed directory.
        if not resolved.is_dir() or not resolved.is_relative_to(root):
            raise ValueError('Generated job is outside the song directory')
        targets.append(resolved)
    for target in targets:
        _size(target)
        shutil.rmtree(target)
    return targets
