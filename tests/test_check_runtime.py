import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from importlib import metadata

from scripts.check_runtime import main, missing_requirements


class RuntimeCheckTests(unittest.TestCase):
    def test_detects_only_missing_or_changed_distributions(self):
        with tempfile.TemporaryDirectory() as directory:
            lock = Path(directory) / 'requirements.txt'
            lock.write_text('# comment\npresent==1.2\nchanged==2.0\nabsent==3.0\n', encoding='utf-8')
            def version(name):
                if name == 'absent':
                    raise metadata.PackageNotFoundError(name)
                return {'present': '1.2', 'changed': '1.5'}[name]
            with patch('scripts.check_runtime.metadata.version', side_effect=version):
                self.assertEqual(missing_requirements(lock), [('changed', '2.0', '1.5'), ('absent', '3.0', None)])

    def test_unsupported_requirement_does_not_request_install(self):
        with tempfile.TemporaryDirectory() as directory:
            lock = Path(directory) / 'requirements.txt'
            lock.write_text('example>=1.0\n', encoding='utf-8')
            self.assertEqual(main([str(lock)]), 2)

    def test_all_pins_satisfied(self):
        with tempfile.TemporaryDirectory() as directory:
            lock = Path(directory) / 'requirements.txt'
            lock.write_text('torch==2.7.1+cu128\n', encoding='utf-8')
            with patch('scripts.check_runtime.metadata.version', return_value='2.7.1+cu128'):
                self.assertEqual(main([str(lock)]), 0)
