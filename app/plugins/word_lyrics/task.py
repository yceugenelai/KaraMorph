"""Asynchronous, cancellable generation using the optional isolated runtime."""
import json
from pathlib import Path
import tempfile
import uuid
from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, Signal
from runtime_config import ROOT, worker_env
from app.i18n import t
from app.plugins.word_lyrics.assets import inputs, result_hashes, save_result


def runtime_paths():
    folder = ROOT/'.runtime'/'word_lyrics'
    return (folder/('Scripts/python.exe' if __import__('os').name == 'nt' else 'bin/python'),
            folder/'karamorph-word-lyrics.ready', ROOT/'models'/'word_lyrics'/'Qwen3-ForcedAligner-0.6B')


class WordLyricsTask(QObject):
    status = Signal(str)
    finished = Signal(bool, str)

    def __init__(self, workspace, song_id, language='ja', parent=None, replace_existing=False):
        super().__init__(parent)
        self.workspace, self.song_id, self.language = Path(workspace), song_id, language
        self.replace_existing = replace_existing
        self.process = QProcess(self)
        self.process.setWorkingDirectory(str(ROOT))
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        env = QProcessEnvironment.systemEnvironment()
        for key, value in worker_env().items(): env.insert(key, str(value))
        self.process.setProcessEnvironment(env)
        self.process.readyReadStandardOutput.connect(self._read)
        self.process.errorOccurred.connect(self._error)
        self.process.finished.connect(self._done)
        self.temp = None
        self.request = None
        self.log = ''
        self.log_path = ROOT/'.app_data'/'logs'/f'word-lyrics-{uuid.uuid4().hex}.log'
        self.done = False
        self.cancelled = False

    def start(self):
        python, marker, model = runtime_paths()
        try:
            if not python.is_file() or not marker.is_file() or not (model/'config.json').is_file():
                raise ValueError('請先至設定安裝逐字歌詞插件')
            self.request = inputs(self.workspace, self.song_id)
            from app.lyrics import assets_dir
            target = assets_dir(self.workspace, self.song_id)
            if not self.replace_existing and ((target/'word_lyrics.json').exists() or (target/'word_lyrics.lrc').exists()):
                raise ValueError('已有逐字歌詞，未覆寫')
            if self.replace_existing:
                self.request['prior_result_hashes'] = result_hashes(target)
            self._write_log(f'language: {self.language}\n')
            cache = ROOT/'.app_data/cache/word-lyrics'
            cache.mkdir(parents=True, exist_ok=True)
            self.temp = tempfile.TemporaryDirectory(prefix='job-', dir=cache)
            directory = Path(self.temp.name)
            (directory/'lines.json').write_text(json.dumps(self.request['lines'], ensure_ascii=False), encoding='utf-8')
            self.process.start(str(python), [str(ROOT/'workers/word_lyrics_worker.py'), '--audio', str(self.request['vocal']),
                '--lines', str(directory/'lines.json'), '--model', str(model), '--output', str(directory/'result.json'),
                '--language', self.language])
        except (OSError, ValueError) as error:
            self._finish(False, str(error))

    def _read(self):
        text = bytes(self.process.readAllStandardOutput()).decode('utf-8', errors='replace')
        self.log = (self.log + text)[-16000:]
        self._write_log(text)
        if text.strip(): self.status.emit(text.strip().splitlines()[-1])

    def _write_log(self, text):
        if not text: return
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open('a', encoding='utf-8') as log:
                log.write(text)
        except OSError:
            pass

    def _error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self._finish(False, self.process.errorString())

    def _done(self, code, exit_status):
        if self.done: return
        self._read()
        if self.cancelled:
            self._finish(False, '已取消')
            return
        if code != 0:
            self._finish(False, self.log.strip()[-1500:] or f'工作結束碼 {code}')
            return
        try:
            result = json.loads((Path(self.temp.name)/'result.json').read_text(encoding='utf-8'))
            save_result(self.workspace, self.song_id, result, self.request, replace_existing=self.replace_existing)
            line_only = sum(not line.get('segments') for line in result['lines'])
            message = t('逐字歌詞已產生並設為播放來源')
            if line_only:
                message += t('；{p0} 行保留逐行時間', p0=line_only)
            warning_lines = sum(bool(line.get('warnings')) for line in result['lines'])
            if warning_lines:
                message += t('；{p0} 行需要人工確認', p0=warning_lines)
            self._finish(True, message)
        except (OSError, ValueError, TypeError, KeyError) as error:
            self._finish(False, str(error))

    def cancel(self):
        if self.done: return
        self.cancelled = True
        self.process.kill()
        self.process.waitForFinished(1000)
        self._finish(False, '已取消')

    def _finish(self, ok, message):
        if self.done: return
        self.done = True
        self._write_log(f"\n{'OK' if ok else 'ERROR'}: {message}\n")
        if not ok and self.log_path.is_file():
            message = f'{message}\n工作日誌：{self.log_path}'
        if self.temp:
            self.temp.cleanup()
            self.temp = None
        self.finished.emit(ok, message)
        self.deleteLater()
