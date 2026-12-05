"""Edit one line of word timings at a time while previewing the whole song."""
import copy
import json
import unicodedata
from pathlib import Path

from PySide6.QtCore import QTimer, Qt, QUrl
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QHeaderView, QHBoxLayout,
    QLabel, QMessageBox, QPushButton, QSlider, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from app.i18n import t
from app.karaoke_window import KaraokeCanvas
from app.lyrics import assets_dir, parse_word_lyrics
from app.lyrics_sync import format_time, parse_time
from app.plugins.word_lyrics.assets import result_hashes, save_edits
from app.plugins.word_lyrics.colors import word_highlight_color
from app.plugins.word_lyrics.export import quantize_segments
from app.plugins.word_lyrics.timing import map_line


class WordLyricsEditor(QWidget):
    def __init__(self, workspace, song_id, audio_path, settings, output_device=None, parent=None):
        super().__init__(parent)
        self.folder = assets_dir(workspace, song_id)
        self.workspace, self.song_id = workspace, song_id
        self.settings, self.output_device = settings, output_device
        self.data, self.timeline, self.hashes, self.dirty = None, None, None, False
        self.player = self.output = None
        self.building = False
        layout = QVBoxLayout(self)
        self.preview = KaraokeCanvas()
        self.preview.setMinimumSize(0, 140)
        self.preview.setMaximumHeight(180)
        self.preview.ui_scale = .65
        self.preview.center_ratio = .5
        self.preview.no_image_text = ''
        self.preview.word_highlight_color = word_highlight_color(settings.get('word_lyrics_highlight_color'))
        self.preview.word_source_colors = bool(settings.get('word_lyrics_source_colors', False))
        layout.addWidget(self.preview)
        transport = QHBoxLayout()
        self.play_button = QPushButton(t('播放／暫停'))
        self.play_button.clicked.connect(self.toggle_play)
        transport.addWidget(self.play_button)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.sliderMoved.connect(self.seek)
        transport.addWidget(self.slider, 1)
        self.clock = QLabel('00:00.00')
        transport.addWidget(self.clock)
        layout.addLayout(transport)
        navigation = QHBoxLayout()
        self.previous = QPushButton(t('上一句'))
        self.previous.clicked.connect(lambda: self.select_line(self.line.currentIndex()-1))
        navigation.addWidget(self.previous)
        self.line = QComboBox()
        self.line.currentIndexChanged.connect(self._line_changed)
        navigation.addWidget(self.line, 1)
        self.next = QPushButton(t('下一句'))
        self.next.clicked.connect(lambda: self.select_line(self.line.currentIndex()+1))
        navigation.addWidget(self.next)
        self.from_line = QPushButton(t('從此句預覽'))
        self.from_line.clicked.connect(self.preview_line)
        navigation.addWidget(self.from_line)
        layout.addLayout(navigation)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels([t('歌詞'), t('開始時間'), t('結束時間')])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.itemChanged.connect(self._item_changed)
        layout.addWidget(self.table, 1)
        controls = QHBoxLayout()
        for title, action in [(t('開始時間設為播放位置'), lambda: self.stamp('start_ms')),
                              (t('結束時間設為播放位置'), lambda: self.stamp('end_ms')),
                              (t('拆分選取片段'), self.split_segment),
                              ('−0.1s', lambda: self.nudge(-100)), ('+0.1s', lambda: self.nudge(100))]:
            button = QPushButton(title)
            button.clicked.connect(action)
            controls.addWidget(button)
        layout.addLayout(controls)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.save_button = QPushButton(t('儲存逐字調整'))
        self.save_button.clicked.connect(self.save)
        layout.addWidget(self.save_button)
        if audio_path and Path(audio_path).is_file():
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
            self.player = QMediaPlayer(self)
            self.output = QAudioOutput(self)
            self.player.setAudioOutput(self.output)
            self.player.setSource(QUrl.fromLocalFile(str(Path(audio_path).resolve())))
            self.player.durationChanged.connect(lambda ms: self.slider.setRange(0, max(0, ms)))
        else:
            self.play_button.setEnabled(False)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(50)
        self.reload()

    def reload(self):
        path = self.folder/'word_lyrics.json'
        if not path.is_file():
            self.status.setText(t('尚未產生逐字歌詞。'))
            self.save_button.setEnabled(False)
            return
        try:
            self.data = json.loads(path.read_text(encoding='utf-8'))
            timeline = parse_word_lyrics(self.data)
            # Edit what the user sees, including compatibility corrections.
            for row, segments in zip(self.data['lines'], timeline.segments):
                if row['segments'] != segments:
                    row['segments'] = copy.deepcopy(segments)
                    row['edge_retry'] = True
            for index, row in enumerate(self.data['lines']):
                if not row['segments']:
                    end = (self.data['lines'][index+1]['hint_start_ms'] if index+1 < len(self.data['lines'])
                           else self.data['audio_duration_ms'])
                    try:
                        row['segments'] = quantize_segments(map_line(row['text'], [], row['hint_start_ms']/1000,
                                                                     end/1000), self.data['audio_duration_ms'])
                        row['edge_retry'] = True
                    except ValueError:
                        pass
            self.hashes = result_hashes(self.folder)
            self.dirty = False
            self.building = True
            self.line.clear()
            for index, row in enumerate(self.data['lines']):
                self.line.addItem(f"{index+1}. {row['text']}")
            self.building = False
            self._line_changed(0)
            self.save_button.setEnabled(True)
            self.status.setText(t('選取一句，調整片段時間；播放可連續預覽整首歌。'))
        except (OSError, ValueError, TypeError, KeyError) as error:
            self.data = None
            self.save_button.setEnabled(False)
            self.status.setText(str(error))

    def select_line(self, index):
        if 0 <= index < self.line.count():
            self.line.setCurrentIndex(index)

    def _line_changed(self, index):
        if self.building or self.data is None or not 0 <= index < len(self.data['lines']):
            return
        self.building = True
        segments = self.data['lines'][index]['segments']
        self.table.setRowCount(len(segments))
        for row, segment in enumerate(segments):
            for col, value in enumerate((segment['text'], format_time(segment['start_ms']), format_time(segment['end_ms']))):
                item = QTableWidgetItem(value)
                if col == 0:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(row, col, item)
        self.building = False
        self._refresh_preview()

    def _refresh_preview(self):
        self.timeline = parse_word_lyrics(self.data)
        self.preview.synced = True
        self.preview.lines, self.preview.word_segments = self.timeline.lines, self.timeline.segments
        self.tick()

    def _set_times(self, row, start, end):
        index = self.line.currentIndex()
        if index < 0 or row < 0:
            return
        segment = self.data['lines'][index]['segments'][row]
        line = self.data['lines'][index]
        old_retry = line.get('edge_retry')
        before = copy.deepcopy(line['segments'])
        segment.update(start_ms=start, end_ms=end)
        if row and start < line['segments'][row-1]['end_ms']:
            line['segments'][row-1]['end_ms'] = start
        if row+1 < len(line['segments']) and end > line['segments'][row+1]['start_ms']:
            line['segments'][row+1]['start_ms'] = end
        line['edge_retry'] = True
        try:
            parse_word_lyrics(self.data)
        except (ValueError, TypeError):
            line['segments'] = before
            if old_retry is None: line.pop('edge_retry', None)
            else: line['edge_retry'] = old_retry
            self.status.setText(t('時間無效或與相鄰片段重疊，請重新調整。'))
            self._line_changed(index)
            return
        self.dirty = True
        self._line_changed(index)
        self.table.selectRow(row)
        self.status.setText(t('調整尚未儲存，可繼續播放預覽。'))

    def _item_changed(self, item):
        if self.building or item.column() == 0:
            return
        segment = self.data['lines'][self.line.currentIndex()]['segments'][item.row()]
        try:
            value = parse_time(item.text())
            if value is None: raise ValueError()
        except ValueError:
            self.status.setText(t('時間格式請用 分:秒.小數，例如 01:23.45'))
            self._line_changed(self.line.currentIndex())
            return
        self._set_times(item.row(), value if item.column() == 1 else segment['start_ms'],
                        value if item.column() == 2 else segment['end_ms'])

    def stamp(self, key):
        row = self.table.currentRow()
        if row < 0 or not self.player: return
        segment = self.data['lines'][self.line.currentIndex()]['segments'][row]
        self._set_times(row, self.player.position() if key == 'start_ms' else segment['start_ms'],
                        self.player.position() if key == 'end_ms' else segment['end_ms'])

    def nudge(self, delta):
        row = self.table.currentRow()
        if row < 0: return
        segment = self.data['lines'][self.line.currentIndex()]['segments'][row]
        self._set_times(row, segment['start_ms'] + delta, segment['end_ms'] + delta)

    def split_segment(self):
        row, index = self.table.currentRow(), self.line.currentIndex()
        if row < 0 or index < 0: return
        line = self.data['lines'][index]
        segment = line['segments'][row]
        units = []
        for character in segment['text']:
            if units and (unicodedata.combining(character) or character in ('\ufe0f', '\u200d') or units[-1].endswith('\u200d')):
                units[-1] += character
            else:
                units.append(character)
        duration = segment['end_ms'] - segment['start_ms']
        if len(units) < 2 or duration < len(units) * 10:
            self.status.setText(t('此片段無法再拆分。'))
            return
        start = segment['start_ms']
        parts = [{'text': unit, 'start_ms': start + duration*i//len(units),
                  'end_ms': start + duration*(i+1)//len(units), 'source': 'estimated'}
                 for i, unit in enumerate(units)]
        line['segments'][row:row+1] = parts
        line['edge_retry'] = True
        self.dirty = True
        self._line_changed(index)
        self.table.selectRow(row)
        self.status.setText(t('調整尚未儲存，可繼續播放預覽。'))

    def seek(self, position):
        if self.player: self.player.setPosition(max(0, int(position)))
        self.tick()

    def preview_line(self):
        if self.data and self.line.currentIndex() >= 0:
            row = self.data['lines'][self.line.currentIndex()]
            self.seek(max(0, (row['segments'][0]['start_ms'] if row['segments'] else row['hint_start_ms']) - 1000))
            if self.player and not self.player.isPlaying(): self.toggle_play()

    def toggle_play(self):
        if not self.player: return
        if self.player.isPlaying(): self.player.pause()
        else:
            if self.output_device:
                device = self.output_device()
                if device: self.output.setDevice(device)
            self.player.play()

    def tick(self):
        position = self.player.position() if self.player else 0
        if not self.slider.isSliderDown(): self.slider.setValue(position)
        self.clock.setText(format_time(position))
        if self.timeline:
            self.preview.word_position_ms = position
            self.preview.progress = self.timeline.index_at(position)
            self.preview.update()

    def save(self):
        try:
            self.hashes = save_edits(self.workspace, self.song_id, self.data, self.hashes)
            self.dirty = False
            self.status.setText(t('逐字調整已儲存。'))
            return True
        except (OSError, ValueError, TypeError) as error:
            QMessageBox.warning(self, t('儲存素材失敗'), str(error))
            return False

    def dispose(self):
        self.timer.stop()
        if self.player:
            self.player.stop()
            self.player.setSource(QUrl())
