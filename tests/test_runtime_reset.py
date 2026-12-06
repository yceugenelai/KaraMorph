import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from app.runtime_reset import reset_runtime, runtime_targets


class RuntimeResetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in ('styling', 'separation', 'ui'):
            folder = self.root / '.runtime' / name
            folder.mkdir(parents=True)
            (folder / 'python.exe').write_bytes(b'python')
        self.marker = self.root / '.app_data/bootstrap-styling.ready'
        self.marker.parent.mkdir()
        self.marker.write_text('ready')
        self.model = self.root / 'models/acestep/model.bin'
        self.model.parent.mkdir(parents=True)
        self.model.write_bytes(b'model')
        self.song = self.root / 'outputs/songs/song/catalog.json'
        self.song.parent.mkdir(parents=True)
        self.song.write_text('{}')

    def test_only_selected_runtime_and_marker_are_removed(self):
        reset_runtime(self.root, 'styling')
        self.assertFalse((self.root / '.runtime/styling').exists())
        self.assertFalse(self.marker.exists())
        self.assertTrue((self.root / '.runtime/separation/python.exe').exists())
        self.assertTrue((self.root / '.runtime/ui/python.exe').exists())
        self.assertEqual(self.model.read_bytes(), b'model')
        self.assertTrue(self.song.exists())

    def test_disallow_unlisted_component(self):
        with self.assertRaises(ValueError):
            runtime_targets(self.root, '../models')

    def test_interrupted_deletion_leaves_no_ready_marker(self):
        with patch('app.runtime_reset.shutil.rmtree', side_effect=OSError('locked')):
            with self.assertRaises(OSError):
                reset_runtime(self.root, 'styling')
        self.assertFalse(self.marker.exists())
        self.assertTrue((self.root / '.runtime/styling').exists())

    def test_refuses_linked_runtime(self):
        folder = self.root / '.runtime/styling'
        with patch('app.runtime_reset._is_link', side_effect=lambda path: path == folder):
            with self.assertRaises(ValueError):
                reset_runtime(self.root, 'styling')
        self.assertTrue(self.marker.exists())
        self.assertTrue((folder / 'python.exe').exists())
