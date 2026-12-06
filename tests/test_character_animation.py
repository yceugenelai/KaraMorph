import os
import unittest
from pathlib import Path
import tempfile

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import QApplication
from app.karaoke_window import KaraokeCanvas
from app.mv_export import MvRenderer, Scene


class CharacterAnimationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_pose_layer_moves_and_depth_fallback_resets_pose(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            base = QImage(640, 360, QImage.Format.Format_RGB32); base.fill(QColor('blue'))
            foreground = QImage(640, 360, QImage.Format.Format_ARGB32); foreground.fill(QColor('transparent'))
            for y in range(120, 240):
                for x in range(260, 380):
                    foreground.setPixelColor(x, y, QColor('red'))
            mask = QImage(640, 360, QImage.Format.Format_Grayscale8); mask.fill(QColor('white'))
            paths = [root / name for name in ('image.png','bg.png','fg.png','mask.png')]
            for image, path in zip((base, base, foreground, mask), paths):
                self.assertTrue(image.save(str(path)))
            data = {'mask': str(paths[3]), 'method': 'character_pose',
                    'pose_points': [[.5, .5, 1., 0.]],
                    'pose_background': str(paths[1]), 'pose_foreground': str(paths[2]),
                    'pose_fallback_mask': str(paths[3])}
            renderer = MvRenderer((640, 360), [Scene(0, 5000, paths[0])], None,
                                  depth_results={paths[0]:data})
            first = renderer.frame(0).copy()
            later = renderer.frame(600).copy()
            self.assertNotEqual(first, later)
            # A solid interior must not expose background along mesh boundaries.
            for y in range(135, 225):
                for x in range(275, 365):
                    color = later.pixelColor(x, y)
                    self.assertGreater(color.red(), 240, (x, y, color.getRgb()))
            self.assertTrue(renderer.canvas.character_pose_points)
            self.assertFalse(renderer.canvas.character_pose_fallback_mask.isNull())
            self.assertIn(str(paths[3]), renderer._character_fallback_masks)
            renderer.canvas.depth_strength = 0
            still_first = renderer.frame(0).copy()
            still_later = renderer.frame(2400).copy()
            self.assertEqual(still_first, still_later)
            renderer.depth_results[paths[0]] = {'mask': str(paths[3]), 'method': 'near'}
            renderer.frame(1200)
            self.assertEqual(renderer.canvas.character_pose_points, [])
