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
    key = json.dumps([str(Path(image).resolve()), mask_options(settings)], sort_keys=True).encode('utf-8')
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
