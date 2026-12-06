import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from app.animation_choices import (choose_result, image_mode, image_settings_for,
                                   load_choices, save_choices)
from app.depth_cache import lookup, remember


class AnimationChoicesTests(unittest.TestCase):
    def test_choices_are_per_song_and_preserve_image_settings(self):
        from app.song_images import image_settings, save_image_sources
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image = root / 'picture.png'
            image.touch()
            save_image_sources(root, 'song', {'local': True})
            save_choices(root, 'song', {str(image): 'mask'})
            self.assertEqual(image_mode(load_choices(root, 'song'), image), 'mask')
            self.assertEqual(image_mode(load_choices(root, 'other'), image), 'auto')
            self.assertTrue(image_settings(root, 'song')['sources']['local'])
            save_choices(root, 'song', {str(image): 'auto'})
            self.assertEqual(image_mode(load_choices(root, 'song'), image), 'auto')

    def test_mask_reuses_character_result_without_pose(self):
        result = {'method': 'character_pose', 'mask': 'mask.png', 'pose_points': [[.5, .5, 1, 0]]}
        self.assertEqual(choose_result(result, 'mask')['method'], 'character')
        self.assertEqual(result['method'], 'character_pose')
        self.assertEqual(choose_result(result, 'auto')['method'], 'character_pose')

    def test_depth_only_and_auto_keep_independent_indexes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            model, cache = root / 'model', root / 'cache'
            model.mkdir(); cache.mkdir()
            for name in ('config.json', 'preprocessor_config.json', 'model.safetensors'):
                (model / name).write_bytes(b'model')
            image, mask = root / 'image.png', cache / 'mask.png'
            image.write_bytes(b'image'); mask.write_bytes(b'mask')
            auto = {'mask': str(mask), 'method': 'character'}
            depth = {'mask': str(mask), 'method': 'local'}
            with patch('app.depth_cache.character_directory', return_value=None):
                remember(cache, image, model, {}, auto)
                settings = image_settings_for({}, 'depth')
                remember(cache, image, model, settings, depth)
                self.assertEqual(lookup(cache, image, model, {}), auto)
                self.assertEqual(lookup(cache, image, model, settings), depth)
