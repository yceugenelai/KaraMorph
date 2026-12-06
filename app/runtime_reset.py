"""Remove only a selected, application-managed optional runtime."""
import os
from pathlib import Path
import shutil
import stat

from PySide6.QtCore import QThread, Signal


def _is_link(path):
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def runtime_targets(root, component):
    if component not in ('styling', 'separation'):
        raise ValueError('Unknown optional runtime')
    root = Path(root).resolve()
    runtime = root / '.runtime'
    metadata = root / '.app_data'
    for folder in (runtime, metadata):
        if (folder.exists() or folder.is_symlink()) and (_is_link(folder) or folder.resolve().parent != root):
            raise ValueError('Runtime or metadata directory is a link')
    target = runtime / component
    marker = metadata / ('bootstrap-' + component + '.ready')
    for path, parent in ((target, runtime), (marker, metadata)):
        if (path.exists() or path.is_symlink()) and (_is_link(path) or path.resolve().parent != parent.resolve()):
            raise ValueError('Runtime target is a link or outside the installation')
    if target.exists() and not target.is_dir():
        raise ValueError('Runtime target is not a directory')
    return target, marker


def _check_tree(target):
    def fail(error):
        raise error
    for folder, dirs, files in os.walk(target, followlinks=False, onerror=fail):
        for name in dirs + files:
            path = Path(folder) / name
            # Every directory entry is checked before os.walk descends into it;
            # rejecting reparse points prevents traversal outside the runtime.
            if _is_link(path):
                raise ValueError('Runtime contains a link; removal stopped')


def reset_runtime(root, component):
    target, marker = runtime_targets(root, component)
    if target.exists():
        _check_tree(target)
    # Remove the ready marker first so an interrupted removal is never ready.
    marker.unlink(missing_ok=True)
    if target.exists():
        _check_tree(target)
        shutil.rmtree(target)


class RuntimeReset(QThread):
    succeeded = Signal()
    failed = Signal(str)

    def __init__(self, root, component, parent=None):
        super().__init__(parent)
        self.root, self.component = root, component

    def run(self):
        try:
            reset_runtime(self.root, self.component)
            self.succeeded.emit()
        except Exception as error:
            self.failed.emit(str(error))
