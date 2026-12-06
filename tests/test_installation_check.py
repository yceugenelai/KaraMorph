import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app.installation_check import inspect_installation


class InstallationCheckTests(unittest.TestCase):
    def test_reports_missing_runtime_and_model_size_without_download(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            python = root / 'python.exe'
            python.touch()
            model = root / 'model.bin'
            model.write_bytes(b'abc')
            asset = {'path': 'models/character-motion/model.bin', 'size': 4, 'sha256': 'test'}
            store = Mock()
            store.assets.side_effect = lambda groups: [asset] if groups == ['character'] else []
            store.target.return_value = model
            store.source_ready.return_value = True
            with patch('app.installation_check.runtime', return_value=None), \
                 patch('app.installation_check.sys.executable', str(python)), \
                 patch('app.installation_check.ModelStore', return_value=store), \
                 patch('app.installation_check.directory_bytes', return_value=0), \
                 patch('app.installation_check.subprocess.run', return_value=SimpleNamespace(returncode=1, stdout='missing package', stderr='')):
                result = inspect_installation({}, root)
            self.assertEqual(result['runtimes']['ui']['status'], 'incomplete')
            self.assertEqual(result['runtimes']['styling']['status'], 'missing')
            self.assertEqual(result['models']['character']['wrong_size'], [asset['path']])
            self.assertEqual(result['models']['character']['present_bytes'], 3)
            store.prepare.assert_not_called()
