import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

import numpy as np

from app.depth_motion import select_mask, strip_offset, pose_control_vectors
from app.depth_cache import lookup, remember
from app.depth_settings import LEGACY_MASK_OPTIONS, depth_settings, mask_cache_suffix, mask_options


class DepthMotionTests(unittest.TestCase):
    def test_centered_subject_and_landscape_choose_different_masks(self):
        subject = np.full((270, 480), .1, dtype=np.float32)
        subject[70:200, 150:330] = .9
        mask, details = select_mask(subject)
        self.assertFalse(details['landscape'])
        self.assertEqual(details['method'], 'near')
        self.assertTrue(mask[100, 200])
        self.assertFalse(mask[100, 30])
        landscape = np.broadcast_to(np.linspace(0, 1, 270, dtype=np.float32)[:, None], (270, 480))
        mask, details = select_mask(landscape)
        self.assertTrue(details['landscape'])
        self.assertNotEqual(details['method'], 'near')
        self.assertEqual(mask.dtype, np.bool_)

    def test_coverage_fallback_and_invalid_data(self):
        mask, info = select_mask(np.zeros((40, 40), dtype=np.float32))
        self.assertFalse(info['in_range'])
        self.assertFalse(mask.any())
        with self.assertRaises(ValueError):
            select_mask(np.full((10, 10), np.nan))
        with self.assertRaises(ValueError):
            select_mask(np.zeros((10, 10)), minimum=.8, maximum=.2)

    def test_motion_is_bounded_and_strength_scales(self):
        for time in range(0, 120000, 197):
            x, y = strip_offset(time, .5)
            self.assertLessEqual(abs(x), 32 * .4)
            self.assertLessEqual(abs(y), 12 * .4)
        self.assertEqual(strip_offset(1000, .5, strength=0), (0, 0))

    def test_pose_motion_obeys_strength_speed_and_depth_bounds(self):
        points = [[.5, .5, 1., 0.], [.4, .6, .65, 1.]]
        self.assertTrue(all(x == 0 and y == 0 for _, _, x, y in
                            pose_control_vectors(1800, points, strength=0)))
        slow = pose_control_vectors(1800, points, strength=.3, speed=.1)
        fast = pose_control_vectors(1800, points, strength=.3, speed=.8)
        self.assertNotEqual(slow, fast)
        double = pose_control_vectors(1800, points, strength=.6, speed=.1)
        for a, b in zip(slow, double):
            self.assertAlmostEqual(b[2], a[2] * 2)
            self.assertAlmostEqual(b[3], a[3] * 2)
        for time in range(0, 120000, 197):
            for _, _, x, y in pose_control_vectors(time, points, strength=.3):
                self.assertLessEqual(abs(x), 32 * .3)
                self.assertLessEqual(abs(y), 12 * .3)

    def test_head_and_hands_can_move_in_different_directions(self):
        points = [[.5, .3, 1., 0.], [.3, .6, .65, 1.], [.7, .6, .65, 2.]]
        previous = pose_control_vectors(2000, points)
        current = pose_control_vectors(3000, points)
        head_dx = current[0][2] - previous[0][2]
        left_dy = current[1][3] - previous[1][3]
        right_dy = current[2][3] - previous[2][3]
        self.assertNotEqual(head_dx, 0)
        self.assertLess(left_dy * right_dy, 0)

    def test_soft_mask_and_expansion_are_configurable(self):
        depth = np.full((270, 480), .1, dtype=np.float32)
        depth[80:190, 150:330] = .7
        solid, _ = select_mask(depth, person_expand=0)
        expanded, _ = select_mask(depth, person_expand=20)
        soft, _ = select_mask(depth, person_expand=0, solid=False)
        self.assertGreater(expanded.sum(), solid.sum())
        self.assertTrue(((soft > 0) & (soft < 1)).any())

    def test_index_invalidates_changed_image_model_or_mask_options(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            model, cache = root / 'model', root / 'cache'
            model.mkdir()
            cache.mkdir()
            for name in ('config.json', 'preprocessor_config.json', 'model.safetensors'):
                (model / name).write_bytes(name.encode())
            image, mask = root / 'photo.png', cache / 'mask.png'
            image.write_bytes(b'image')
            mask.write_bytes(b'mask')
            result = {'mask': str(mask)}
            remember(cache, image, model, {}, result)
            self.assertEqual(lookup(cache, image, model, {}), result)
            self.assertEqual(lookup(cache, image, model, {'depth_strength': 20}), result)
            self.assertIsNone(lookup(cache, image, model, {'depth_person_expand': 20}))
            image.write_bytes(b'changed image')
            self.assertIsNone(lookup(cache, image, model, {}))
            remember(cache, image, model, {}, result)
            (model / 'config.json').write_bytes(b'changed model')
            self.assertIsNone(lookup(cache, image, model, {}))

    def test_song_folder_rename_reindexes_existing_depth_cache(self):
        from app.depth_cache import reindex_moved_directory
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old, new = root / 'songs' / ('a' * 20), root / 'songs' / (('a' * 20) + '_song')
            old.mkdir(parents=True)
            image = old / 'background.png'
            image.write_bytes(b'image')
            model = root / 'models/depth/Depth-Anything-V2-Small-hf'
            model.mkdir(parents=True)
            for name in ('config.json', 'preprocessor_config.json', 'model.safetensors'):
                (model / name).write_bytes(name.encode())
            cache = root / '.app_data/cache/depth-motion'
            cache.mkdir(parents=True)
            mask = cache / 'mask.png'
            mask.write_bytes(b'mask')
            settings = {'background_character_motion': False}
            result = {'mask': str(mask), 'method': 'near'}
            remember(cache, image, model, settings, result)
            old.rename(new)
            with patch('runtime_config.ROOT', root):
                reindex_moved_directory(old, new)
            self.assertEqual(lookup(cache, new / 'background.png', model, settings), result)

    def test_invalid_settings_use_safe_defaults(self):
        self.assertEqual(depth_settings({'depth_minimum': 90, 'depth_maximum': 2})['maximum'], 70)
        self.assertEqual(depth_settings({'depth_strength': 'bad'})['strength'], 30)

    def test_character_cache_invalidates_model_changes_and_missing_pose_assets(self):
        from app.character_motion import FILES
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            model, cache, character = root / 'model', root / 'cache', root / 'character'
            model.mkdir(); cache.mkdir(); character.mkdir()
            for name in ('config.json', 'preprocessor_config.json', 'model.safetensors'):
                (model / name).write_bytes(b'depth')
            for name in FILES:
                (character / name).write_bytes(name.encode())
            image, mask = root / 'photo.png', cache / 'mask.png'
            image.write_bytes(b'image'); mask.write_bytes(b'mask')
            background, foreground = cache / 'bg.png', cache / 'fg.png'
            background.write_bytes(b'bg'); foreground.write_bytes(b'fg')
            result = {'mask': str(mask), 'method': 'character_pose',
                      'pose_background': str(background), 'pose_foreground': str(foreground)}
            with patch('app.depth_cache.character_directory', side_effect=lambda _model, settings:
                       character if settings.get('background_character_motion', True) else None):
                remember(cache, image, model, {}, result)
                self.assertEqual(lookup(cache, image, model, {'depth_strength': 90}), result)
                self.assertIsNone(lookup(cache, image, model, {'background_character_motion': False}))
                foreground.unlink()
                self.assertIsNone(lookup(cache, image, model, {}))
                foreground.write_bytes(b'fg')
                (character / FILES[0]).write_bytes(b'different model')
                self.assertIsNone(lookup(cache, image, model, {}))

    def test_new_defaults_preserve_historical_cache_identity(self):
        options = depth_settings({})
        self.assertEqual((options['strength'], options['speed']), (30, 40))
        self.assertEqual((options['person_expand'], options['landscape_expand']), (18, 4))
        self.assertEqual(mask_cache_suffix(LEGACY_MASK_OPTIONS), b'')
        self.assertNotEqual(mask_cache_suffix(mask_options({})), b'')


if __name__ == '__main__':
    unittest.main()
