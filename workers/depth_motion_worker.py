"""Generate one cached depth-motion mask in a separate model process."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from runtime_config import worker_env
from app.depth_settings import DEFAULTS, mask_cache_suffix, mask_options
os.environ.update(worker_env())


def digest_file(path, digest):
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            digest.update(block)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--image', type=Path, required=True)
    parser.add_argument('--model', type=Path, required=True)
    parser.add_argument('--cache', type=Path, required=True)
    parser.add_argument('--minimum', type=int, default=2)
    parser.add_argument('--maximum', type=int, default=70)
    parser.add_argument('--person-expand', type=int, default=DEFAULTS['person_expand'])
    parser.add_argument('--landscape-expand', type=int, default=DEFAULTS['landscape_expand'])
    parser.add_argument('--soft-mask', action='store_true')
    parser.add_argument('--character-model', type=Path)
    parser.add_argument('--depth-only-cache', action='store_true')
    args = parser.parse_args()
    args.image, args.model, args.cache = args.image.resolve(), args.model.resolve(), args.cache.resolve()
    from app.depth_cache import remember
    settings = {'depth_minimum': args.minimum, 'depth_maximum': args.maximum,
                'depth_person_expand': args.person_expand, 'depth_landscape_expand': args.landscape_expand,
                'depth_solid': not args.soft_mask,
                'background_character_motion': bool(args.character_model)}
    if args.depth_only_cache:
        settings['_animation_cache_depth'] = True
    options = mask_options(settings)
    image_stat = args.image.stat()
    required = ('config.json', 'preprocessor_config.json', 'model.safetensors')
    model_stats = [(args.model / name).stat() for name in required]
    character_required = ()
    character_stats = []
    if args.character_model:
        from app.character_motion import FILES
        character_required = FILES
        character_stats = [(args.character_model / name).stat() for name in FILES]
    def sources_unchanged():
        current = args.image.stat()
        if (current.st_size, current.st_mtime_ns) != (image_stat.st_size, image_stat.st_mtime_ns):
            return False
        return (all((now.st_size, now.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
                    for before, now in zip(model_stats, ((args.model / name).stat() for name in required))) and
                all((now.st_size, now.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
                    for before, now in zip(character_stats, ((args.character_model / name).stat() for name in character_required))))
    digest = hashlib.sha256(b'karamorph-depth-motion-v1')
    digest_file(args.image, digest)
    for filename in required:
        digest_file(args.model / filename, digest)
    digest.update(mask_cache_suffix(options))
    character_error = None
    character_unavailable = False
    if args.character_model:
        from app.character_motion import FILES
        digest.update(b'karamorph-character-motion-v2')
        for filename in FILES:
            digest_file(args.character_model / filename, digest)
    key = digest.hexdigest()
    args.cache.mkdir(parents=True, exist_ok=True)
    result_file = args.cache / f'{key}.json'
    mask_file = args.cache / f'{key}.png'
    if result_file.is_file() and mask_file.is_file():
        metadata = json.loads(result_file.read_text(encoding='utf-8'))
        pose_names = ['pose_background', 'pose_foreground']
        if metadata.get('pose_fallback_mask'):
            pose_names.append('pose_fallback_mask')
        pose_valid = (metadata.get('method') != 'character_pose' or
                      all(Path(metadata.get(name, '')).is_file() for name in pose_names))
        if metadata.get('mask') == str(mask_file) and pose_valid:
            if sources_unchanged():
                remember(args.cache, args.image, args.model, settings, metadata)
            print(json.dumps(metadata), flush=True)
            return

    import numpy as np
    from PIL import Image, ImageOps
    from app.depth_motion import select_mask

    image = ImageOps.exif_transpose(Image.open(args.image)).convert('RGB')
    if args.character_model:
        try:
            from app.character_motion import prepare
            metadata = prepare(image, args.character_model, args.cache, key, options)
            if metadata:
                temporary = args.cache / f'{key}.{os.getpid()}.tmp.json'
                try:
                    temporary.write_text(json.dumps(metadata), encoding='utf-8')
                    temporary.replace(result_file)
                finally:
                    temporary.unlink(missing_ok=True)
                if sources_unchanged():
                    remember(args.cache, args.image, args.model, settings, metadata)
                print(json.dumps(metadata), flush=True)
                return
            character_unavailable = True
        except Exception as error:
            character_error = str(error)
            print('Character processing failed; using depth: ' + str(error), file=sys.stderr, flush=True)
    import torch
    from transformers import AutoImageProcessor, AutoModelForDepthEstimation
    device = 'cuda' if torch.cuda.is_available() else 'cpu'
    processor = AutoImageProcessor.from_pretrained(args.model, local_files_only=True)
    model = AutoModelForDepthEstimation.from_pretrained(args.model, local_files_only=True).to(device).eval()
    inputs = {key: value.to(device) for key, value in processor(images=image, return_tensors='pt').items()}
    with torch.inference_mode():
        predicted = model(**inputs).predicted_depth
        predicted = torch.nn.functional.interpolate(predicted.unsqueeze(1), size=(270, 480),
                                                     mode='bicubic', align_corners=False).squeeze()
    depth = predicted.cpu().numpy()
    depth = (depth - depth.min()) / max(float(np.ptp(depth)), 1e-8)
    mask, info = select_mask(depth, minimum=options['minimum'] / 100, maximum=options['maximum'] / 100,
                             person_expand=options['person_expand'], landscape_expand=options['landscape_expand'],
                             solid=options['solid'])
    tmp_mask = args.cache / f'{key}.{os.getpid()}.tmp.png'
    tmp_result = args.cache / f'{key}.{os.getpid()}.tmp.json'
    try:
        Image.fromarray((mask * 255).astype(np.uint8)).save(tmp_mask)
        tmp_mask.replace(mask_file)
        metadata = {'mask': str(mask_file), **info}
        if character_unavailable:
            metadata['character_status'] = 'no_usable_person'
        if character_error:
            metadata['character_error'] = character_error
            metadata['source_unchanged'] = sources_unchanged()
        else:
            tmp_result.write_text(json.dumps(metadata), encoding='utf-8')
            tmp_result.replace(result_file)
            if sources_unchanged():
                remember(args.cache, args.image, args.model, settings, metadata)
    finally:
        tmp_mask.unlink(missing_ok=True)
        tmp_result.unlink(missing_ok=True)
    print(json.dumps(metadata), flush=True)


if __name__ == '__main__':
    main()
