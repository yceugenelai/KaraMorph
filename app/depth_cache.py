"""Cheap, conservative cache index; the worker's content hash remains authoritative."""
import hashlib
import json
import os
from pathlib import Path

from app.depth_settings import mask_options

INDEX_VERSION = 1


def _signature(image, model, settings):
    image = Path(image).resolve()
    model = Path(model).resolve()
    def stat(path):
        s = path.stat()
        return [s.st_size, s.st_mtime_ns]
    signature = {'version': INDEX_VERSION, 'image': str(image), 'image_stat': stat(image),
            'model': str(model), 'model_stats': {name: stat(model / name) for name in
                ('config.json', 'preprocessor_config.json', 'model.safetensors')},
            'options': mask_options(settings)}
    if settings.get('_animation_cache_depth'):
        signature['depth_only'] = True
    character = character_directory(model, settings)
    if character:
        from app.character_motion import FILES
        signature['character'] = {name: stat(character / name) for name in FILES}
        signature['character_version'] = 2
    return signature


def character_directory(model, settings):
    if not settings.get('background_character_motion', True):
        return None
    try:
        from app.model_store import ModelStore
        root = Path(model).resolve().parents[2]
        store = ModelStore(settings, root=root)
        if store.assets(['character']) and store.ready('character'):
            return root / 'models/character-motion'
    except (OSError, ValueError, KeyError, IndexError):
        pass
    return None


def _index_path(cache, image, settings):
    parts = [str(Path(image).resolve()), mask_options(settings)]
    if settings.get('_animation_cache_depth'):
        parts.append('depth-only')
    key = json.dumps(parts, sort_keys=True).encode('utf-8')
    return Path(cache) / 'index' / (hashlib.sha256(key).hexdigest() + '.json')


def has_index(cache, image, settings):
    return _index_path(cache, image, settings).is_file()


def lookup(cache, image, model, settings):
    try:
        entry = json.loads(_index_path(cache, image, settings).read_text(encoding='utf-8'))
        result = entry['result']
        mask = Path(result['mask']).resolve()
        pose_files_valid = True
        if result.get('method') == 'character_pose':
            names = ['pose_background', 'pose_foreground']
            if result.get('pose_fallback_mask'):
                names.append('pose_fallback_mask')
            for name in names:
                path = Path(result[name]).resolve()
                if path.parent != Path(cache).resolve() or not path.is_file():
                    pose_files_valid = False
        if (entry['signature'] == _signature(image, model, settings) and
                mask.parent == Path(cache).resolve() and mask.is_file() and pose_files_valid):
            return result
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def remember(cache, image, model, settings, result):
    path = _index_path(cache, image, settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    try:
        temp.write_text(json.dumps({'signature': _signature(image, model, settings), 'result': result}), encoding='utf-8')
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def reindex_moved_directory(old, new):
    """Reuse matching image caches after a song folder is renamed."""
    from runtime_config import ROOT
    from app.storage import atomic_json
    cache = ROOT / '.app_data/cache/depth-motion'
    folder = cache / 'index'
    if not folder.is_dir():
        return
    old_text, new_text = str(Path(old).resolve()), str(Path(new).resolve())
    prefix = old_text.replace('/', '\\').casefold() + '\\'
    for entry_path in folder.glob('*.json'):
        try:
            if entry_path.is_symlink():
                continue
            entry = json.loads(entry_path.read_text(encoding='utf-8'))
            signature = entry['signature']
            image = signature['image']
            if not image.replace('/', '\\').casefold().startswith(prefix):
                continue
            moved = Path(new_text + image[len(old_text):])
            if not moved.is_file() or not moved.resolve().is_relative_to(Path(new).resolve()):
                continue
            stat = moved.stat()
            if signature['image_stat'] != [stat.st_size, stat.st_mtime_ns]:
                continue
            options = {'depth_' + key: value for key, value in signature['options'].items()}
            if signature.get('depth_only'):
                options['_animation_cache_depth'] = True
            destination = _index_path(cache, moved, options)
            if not destination.exists():
                signature['image'] = str(moved.resolve())
                atomic_json(destination, entry)
        except (OSError, ValueError, KeyError, TypeError):
            continue
