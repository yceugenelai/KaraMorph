"""Read-only installation inspection for runtimes and pinned model assets."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

from PySide6.QtCore import QThread, Signal
from app.model_store import ModelStore
from runtime_config import ROOT, runtime


def directory_bytes(path):
    total = 0
    if not Path(path).is_dir():
        return total
    for folder, _, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                file = Path(folder) / name
                if not file.is_symlink():
                    total += file.stat().st_size
            except OSError:
                continue
    return total


def inspect_installation(settings, root=ROOT):
    root = Path(root)
    report = {'free_bytes': shutil.disk_usage(root).free, 'runtimes': {}, 'models': {}, 'plugins': {}}
    for name, python, lock in (
        ('ui', Path(sys.executable), 'requirements-ui-windows.lock.txt'),
        ('separation', runtime(settings, 'roformer_python'), 'requirements-separation-windows.lock.txt'),
        ('styling', runtime(settings, 'acestep_python'), 'requirements-styling-windows.lock.txt'),
    ):
        record = {'installed': bool(python and Path(python).is_file()), 'bytes': 0, 'status': 'missing', 'detail': ''}
        report['runtimes'][name] = record
        if not record['installed']:
            continue
        python = Path(python)
        environment = python.parent.parent if python.parent.name.lower() == 'scripts' else python.parent
        record['bytes'] = directory_bytes(environment)
        try:
            env = dict(os.environ, PYTHONNOUSERSITE='1', PYTHONUTF8='1')
            for key in ('PYTHONHOME', 'PYTHONPATH', 'VIRTUAL_ENV'):
                env.pop(key, None)
            result = subprocess.run([str(python), str(root / 'scripts/check_runtime.py'), str(root / 'scripts' / lock)],
                                    capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60,
                                    env=env, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            record['status'] = 'complete' if result.returncode == 0 else 'incomplete' if result.returncode == 1 else 'error'
            record['detail'] = (result.stdout or result.stderr).strip()[:4000]
        except (OSError, subprocess.TimeoutExpired) as error:
            record['status'], record['detail'] = 'error', str(error)
    store = ModelStore(settings, root=root)
    for group in ('separation', 'styling', 'depth', 'character'):
        assets = store.assets([group])
        present = verified = total_bytes = present_bytes = 0
        missing, wrong_size, unverified = [], [], []
        for asset in assets:
            total_bytes += asset.get('size', 0)
            try:
                path = store.target(asset)
                if path.is_file():
                    present += 1
                    size = path.stat().st_size
                    present_bytes += size
                    if asset.get('size') and size != asset['size']:
                        wrong_size.append(asset['path'])
                    elif store.valid(asset):
                        verified += 1
                    else:
                        unverified.append(asset['path'])
                else:
                    missing.append(asset['path'])
            except OSError:
                missing.append(asset['path'])
        source_ready = group != 'styling' or store.source_ready()
        report['models'][group] = {'files': len(assets), 'present': present, 'verified': verified,
                                   'expected_bytes': total_bytes, 'present_bytes': present_bytes,
                                   'source_ready': source_ready, 'missing': missing,
                                   'wrong_size': wrong_size, 'unverified': unverified}
    for name, marker in (('guitar', 'karamorph-guitar.ready'), ('word_lyrics', 'karamorph-word-lyrics.ready')):
        folder = root / '.runtime' / name
        python = folder / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        installed = python.is_file() and (folder / marker).is_file()
        if name == 'word_lyrics':
            installed = installed and (root / 'models/word_lyrics/Qwen3-ForcedAligner-0.6B/config.json').is_file()
        report['plugins'][name] = {'status': 'complete' if installed else 'incomplete' if folder.exists() else 'missing',
                                   'bytes': directory_bytes(folder)}
    return report


class InstallationCheck(QThread):
    result = Signal(object)
    failed = Signal(str)

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = dict(settings)

    def run(self):
        try:
            self.result.emit(inspect_installation(self.settings))
        except Exception as error:
            self.failed.emit(str(error))
