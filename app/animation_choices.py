"""Per-song image animation choices and their shared playback semantics."""
from pathlib import Path
from app.song_images import image_settings, settings_path
from app.storage import atomic_json

MODES = ('auto', 'mask', 'depth')


def load_choices(workspace, song_id):
    rows = image_settings(workspace, song_id).get('animation_modes', [])
    if not isinstance(rows, list):
        return {}
    result = {}
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get('image'), str) and row.get('mode') in MODES:
            result[str(Path(row['image']).resolve())] = row['mode']
    return result


def save_choices(workspace, song_id, choices):
    state = image_settings(workspace, song_id)
    state['animation_modes'] = [{'image': str(Path(path).resolve()), 'mode': mode}
                                for path, mode in sorted(choices.items()) if mode in MODES and mode != 'auto']
    atomic_json(settings_path(workspace, song_id), state)


def image_mode(choices, image):
    return choices.get(str(Path(image).resolve()), 'auto')


def image_settings_for(settings, mode):
    result = dict(settings)
    if mode == 'depth':
        result['background_character_motion'] = False
        result['_animation_cache_depth'] = True
    elif mode == 'mask':
        result['background_character_motion'] = True
    return result


def choose_result(result, mode):
    if result and mode == 'mask' and result.get('method') == 'character_pose':
        return dict(result, method='character')
    return result
