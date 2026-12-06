"""Song-first consumer interface for KaraMorph."""

from app.i18n import t
from app.i18n import LANGUAGES, configure, language, preset_label, translate_in
import base64
import logging
import shutil
import sys
import time
import uuid
from pathlib import Path

import numpy as np
from PySide6.QtCore import QBuffer, QByteArray, QEventLoop, QIODevice, QObject, QPoint, QProcess, QRect, QSize, QRunnable, QThreadPool, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFontMetrics, QIcon, QPainter, QPixmap
from PySide6.QtMultimedia import QtAudio, QAudioFormat, QAudioOutput, QAudioSink, QMediaDevices, QMediaPlayer
from PySide6.QtWidgets import (QApplication, QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QFileDialog,
                               QFormLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
                               QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QProgressDialog, QPushButton, QSlider, QSpinBox,
                               QScrollArea, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
                               QAbstractItemView, QSizePolicy)
from PySide6.QtWidgets import QHeaderView, QTreeWidgetItemIterator

from runtime_config import DEFAULTS, migration_issues, runtime as resolve_runtime, worker_env as resolve_worker_env

from app.jobs import JobManager
from app.karaoke_assets import (ActivityTask, DepthMotionTask, image_files,
                                shared_images_dir, song_images_dir)
from app.lyrics import WordTimeline, assets_dir, effective_speed, load_selected, lyric_status
from app.karaoke_window import KaraokeWindow
from app.library_media import cache_background_cover, cache_thumbnail, read_media
from app.playlist import load_playlist, resolve_item, save_playlist
from app.microphone import MicrophoneService
from app.exclusive_audio import ExclusivePlayer, test_exclusive_device
from app.recordings import load_recordings, delete_recording
from app.preview_audio import StemPreview
from app.storage import (data_dir, load_catalog, load_settings, merge_library, save_catalog,
                         save_settings, scan_songs, song_dir)
from app.style_presets import PRESETS
from app.style_execution import confirm_execution
from app.batch_lyrics import LyricsLookup, has_lrclib
from app.ui_icons import icon
from app.application_identity import application_icon, configure_process_identity
from app.audio_preferences import load_preferences
from app.profile_bundle import BundleError, Cancelled, export_bundle, import_bundle, read_manifest
from app.profiles import DEFAULT_PROFILE, ProfileStore, content_key, effective_adjustments, profile_name, variant_key
from app.song_images import selected_thumbnail
from app.image_search import ImageSearchRegistry

from runtime_config import ROOT

DEPTH_STATUS_ROLE = Qt.ItemDataRole.UserRole + 1
STATUS_ICONS_ROLE = Qt.ItemDataRole.UserRole + 2
STATUS_DETAILS_ROLE = Qt.ItemDataRole.UserRole + 3


def status_tooltip(details):
    return '\n'.join(f'• {detail}' for detail in details if detail)


def guitar_plugin_enabled(settings, root=ROOT):
    """New installs default off; preserve existing users who installed the plugin."""
    if 'guitar_plugin_enabled' in settings:
        return bool(settings['guitar_plugin_enabled'])
    return (Path(root) / '.runtime/guitar/karamorph-guitar.ready').is_file()


class DepthParameterSpinBox(QSpinBox):
    """Let the settings page scroll without changing animation values."""
    def wheelEvent(self, event):
        event.ignore()


class InlineStatusDelegate(QStyledItemDelegate):
    """Draw status symbols after the displayed label while retaining the cover."""
    @staticmethod
    def badges(index):
        badges = list(index.data(STATUS_ICONS_ROLE) or [])
        depth = index.data(DEPTH_STATUS_ROLE) if index.column() == 1 else None
        if depth in ('complete', 'partial'):
            badges.append(('depth_ready', '#168044' if depth == 'complete' else '#b87500'))
        return badges

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        badges = self.badges(index)
        if badges:
            size.setWidth(size.width() + len(badges) * 19 + 4)
        return size

    def paint(self, painter, option, index):
        badges = self.badges(index)
        if not badges:
            return super().paint(painter, option, index)
        item = QStyleOptionViewItem(option)
        self.initStyleOption(item, index)
        widget = item.widget
        style = widget.style() if widget else QApplication.style()
        metrics = QFontMetrics(item.font)
        size, gap = 15, 4
        reserve = len(badges) * (size + gap) + gap
        if item.rect.width() <= reserve:
            return super().paint(painter, option, index)
        # Paint the full background first, then constrain the style's text and
        # decoration to the remaining width so Qt cannot draw over the badges.
        background = QStyleOptionViewItem(item)
        background.text = ''
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, background, painter, widget)
        item.rect = item.rect.adjusted(0, 0, -min(reserve, item.rect.width()), 0)
        text_rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, item, widget)
        item.text = metrics.elidedText(item.text, Qt.TextElideMode.ElideRight,
                                       max(0, text_rect.width()))
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, item, painter, widget)
        x = item.rect.right() + gap
        y = item.rect.center().y() - size // 2
        painter.save()
        painter.setClipRect(option.rect)
        for name, color in badges:
            if x + size > option.rect.right() + 1:
                break
            icon(name, color).paint(painter, QRect(x, y, size, size))
            x += size + gap
        painter.restore()


LEVELS = {
    "小": (0.3, 0.25, "0.3,0.35,0.4", "0.2,0.25,0.3"),
    "適中": (0.2, 0.2, "0.17,0.2,0.25", "0.15,0.2,0.25"),
    "明顯": (0.15, 0.15, "0.1,0.15,0.18", "0.1,0.15,0.2"),
}


class ScanSignals(QObject):
    done = Signal(str, list)
    error = Signal(str)


class LibraryScan(QRunnable):
    def __init__(self, source: Path):
        super().__init__()
        self.source = source
        self.signals = ScanSignals()

    def run(self):
        try:
            songs = scan_songs(self.source)
            for song in songs:
                path = Path(song["path"])
                tags, artwork = read_media(path)
                song.update(tags)
                song["cover_path"] = cache_thumbnail(song["id"], artwork)
            self.signals.done.emit(str(self.source.resolve()), songs)
        except Exception as error:
            self.signals.error.emit(str(error))


def cover_icon(path: str | None) -> QIcon:
    if path and Path(path).is_file():
        original = QPixmap(path)
        if not original.isNull():
            scaled = original.scaled(48, 48, Qt.AspectRatioMode.KeepAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation)
            canvas = QPixmap(48, 48)
            canvas.fill(Qt.GlobalColor.transparent)
            painter = QPainter(canvas)
            painter.drawPixmap((48 - scaled.width()) // 2, (48 - scaled.height()) // 2, scaled)
            painter.end()
            return QIcon(canvas)
    pixmap = QPixmap(48, 48)
    pixmap.fill(QColor("#314b63"))
    painter = QPainter(pixmap)
    painter.setPen(QColor("#ffffff"))
    font = painter.font()
    font.setPixelSize(26)
    painter.setFont(font)
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "♫")
    painter.end()
    return QIcon(pixmap)


def version_label(variant: dict, variants_by_id: dict[str, dict] | None = None, translate=t) -> str:
    speed, semitones = effective_adjustments(variant, variants_by_id or {})
    if variant.get("kind") == "fx":
        parts = []
        if semitones:
            parts.append(f"♯ Key {semitones:+d}")
        if abs(speed - 1.0) > 0.001:
            parts.append(translate('◴ 速度 {p0:g}×', p0=speed))
        return " · ".join(parts) or translate('調整版本')
    style_name = variant.get('style_label')
    if style_name in PRESETS or style_name == '自訂風格':
        style_name = translate(style_name)
    parts = ["♪ " + (style_name or translate('風格版本'))]
    if semitones:
        parts.append(f"Key {semitones:+d}")
    if abs(speed - 1.0) > 0.001:
        parts.append(translate('速度 {p0:g}×', p0=speed))
    if all(key in variant for key in ("cover_strength", "cover_noise_strength", "seed")):
        parts.append(f"(s:{float(variant['cover_strength']):g}, cns:{float(variant['cover_noise_strength']):g}, se:{variant['seed']})")
    return " · ".join(parts)


class ConsumerWindow(QMainWindow):
    word_lyrics_updated = Signal(str, bool, str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("KaraMorph")
        self.setWindowIcon(application_icon())
        self.resize(1160, 760)
        self.settings = load_settings()
        self.profiles = ProfileStore(data_dir(), self.settings.get('active_profile'),
                                     legacy_preferences=self.settings.get('singing_preferences'))
        self.audio_preferences = load_preferences({'singing_preferences': self.profiles.read('preferences.json', {})})
        self.playing_pref = None
        self.image_search_registry = ImageSearchRegistry()
        self.preferences_timer = QTimer(self)
        self.preferences_timer.setSingleShot(True)
        self.preferences_timer.timeout.connect(self.flush_audio_preferences)
        configure(self.settings.get('ui_language', 'zh_TW'))
        self.workspace = Path(self.settings["workspace"]).expanduser().resolve()
        self.songs = []
        self.song_map = {}
        self.pending_ops = []
        self.active_op = None
        self.batches = {}
        self.last_batch = None
        self.work_started = None
        self.work_stage = t('準備就緒')
        self.work_device = ""
        self.work_candidate = ""
        self.lyric_lookup = LyricsLookup(self)
        self.lyric_lookup.done.connect(self._lyrics_finished)
        self.lyric_lookup.status.connect(self._lyrics_status)
        self.word_lyrics_task = None
        self.word_lyrics_install_process = None
        self.word_lyrics_install_log = ''
        self.playing_item = None
        self.models_dialog = None
        self.install_process = None
        self.karaoke_window = None
        self.activity_tasks = {}
        self.depth_batch_task = None
        self.depth_batch_images = []
        self.depth_batch_errors = []
        self.depth_batch_warnings = []
        self.depth_batch_total = 0
        self.depth_batch_settings = {}
        self.installation_check = None
        self.runtime_reset = None
        self._background_cover_cache = {}
        self._depth_cover_candidates = None
        self._queue_depth_states = {}
        self.activity_cache = {}
        self.current_activity_key = None
        self.expanded_song_ids = set()
        self.current_preview_key = None
        self.preview_checks = {}
        self.preview_buttons = {}
        self.preview_vocal_choices = {}
        self.stem_preview = StemPreview()
        self.microphone = MicrophoneService(self)
        self.microphone.monitor_enabled = self.audio_preferences['monitor_enabled']
        self.microphone.set_monitor_volume(self.audio_preferences['monitor_volume'] / 100)
        self.microphone.recordingFinished.connect(lambda _: self.refresh_tree())
        self.microphone.failed.connect(lambda message: QMessageBox.warning(self, t('麥克風錯誤'), message))
        self.job_state = {}
        self.failures = {}
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setVolume(self.audio_preferences['music_volume'] / 100)
        self.player.setAudioOutput(self.audio)
        self.player.mediaStatusChanged.connect(self._media_status)
        self.player.errorOccurred.connect(self._media_error)
        self.guide_player = QMediaPlayer(self)
        self.guide_audio = QAudioOutput(self)
        self.guide_audio.setVolume(self.audio_preferences['guide_volume'] / 100)
        self.guide_player.setAudioOutput(self.guide_audio)
        self.guide_vocal_path = None
        self.guide_player.mediaStatusChanged.connect(self._guide_media_status)
        self.player.positionChanged.connect(self._sync_guide_position)
        self.player.playbackStateChanged.connect(self._sync_guide_state)
        self.qt_player = self.player
        self.exclusive_player = ExclusivePlayer(self.microphone, self)
        self.shared_player = ExclusivePlayer(self.microphone, self, exclusive=False)
        self.shared_player.mediaStatusChanged.connect(self._media_status)
        self.shared_player.errorOccurred.connect(self._exclusive_error)
        self.audio.volumeChanged.connect(lambda value: setattr(self.shared_player, 'music_gain', value))
        self.guide_audio.volumeChanged.connect(lambda value: setattr(self.shared_player, 'guide_gain', value))
        self.exclusive_player.mediaStatusChanged.connect(self._media_status)
        self.exclusive_player.errorOccurred.connect(self._exclusive_error)
        self.audio.volumeChanged.connect(lambda value: setattr(self.exclusive_player, 'music_gain', value))
        self.guide_audio.volumeChanged.connect(lambda value: setattr(self.exclusive_player, 'guide_gain', value))
        self.jobs = JobManager(self)
        self.jobs.event.connect(self._job_event)
        self.jobs.finished.connect(self._job_finished)

        tabs = QTabWidget()
        self.setCentralWidget(tabs)
        self.sing_page = QWidget()
        self.process_page = QWidget()
        self.settings_page = QWidget()
        tabs.addTab(self.sing_page, t('唱歌'))
        tabs.addTab(self.process_page, t('處理歌曲'))
        self.mv_page = QWidget()
        tabs.addTab(self.mv_page, t('MV 匯出'))
        from app.plugins.guitar.widget import GuitarWidget
        self.guitar = GuitarWidget(self)
        tabs.addTab(self.guitar, t('吉他彈唱'))
        tabs.setTabVisible(tabs.indexOf(self.guitar), guitar_plugin_enabled(self.settings, ROOT))
        tabs.addTab(self.settings_page, t('設定'))
        language_panel = QWidget(tabs)
        language_layout = QHBoxLayout(language_panel)
        language_layout.setContentsMargins(8, 0, 12, 0)
        language_layout.addWidget(QLabel(t('個人設定檔')))
        self.profile_box = QComboBox()
        self.profile_box.setAccessibleName(t('個人設定檔'))
        language_layout.addWidget(self.profile_box)
        self.profile_new = QPushButton('＋')
        self.profile_delete = QPushButton('－')
        for button, tip, action in ((self.profile_new, t('新增個人設定檔'), self._new_profile),
                                    (self.profile_delete, t('刪除目前的個人設定檔'), self._delete_profile)):
            button.setFixedWidth(34)
            button.setToolTip(tip)
            button.setAccessibleName(tip)
            button.clicked.connect(lambda _=False, run=action: run())
            language_layout.addWidget(button)
        language_layout.addSpacing(12)
        language_layout.addWidget(QLabel(t('介面語言')))
        self.ui_language = QComboBox()
        for label, code in LANGUAGES:
            self.ui_language.addItem(label, code)
        self.ui_language.setCurrentIndex(self.ui_language.findData(language()))
        self.ui_language.setToolTip(t('介面語言（儲存後重新啟動生效）'))
        self.ui_language.setAccessibleName(t('介面語言'))
        language_layout.addWidget(self.ui_language)
        tabs.setCornerWidget(language_panel, Qt.Corner.TopRightCorner)
        self.ui_language.currentIndexChanged.connect(self._language_changed)
        self.profile_box.currentIndexChanged.connect(lambda *_: self._switch_profile(self.profile_box.currentData()))
        self._refresh_profile_box()
        self._build_sing_page()
        self._build_process_page()
        self._build_mv_page()
        tabs.currentChanged.connect(self._guitar_tab_changed)
        self._build_settings_page()
        self._closing = False
        self.work_timer = QTimer(self)
        self.work_timer.setInterval(1000)
        self.work_timer.timeout.connect(self._update_work_summary)
        self.work_timer.start()
        self._restore_last_queue()
        self.setStyleSheet("""
            QMainWindow, QWidget { background: #f5f7fa; color: #203044; font-size: 14px; }
            QTabWidget::pane { border: 0; }
            QTabBar::tab { padding: 12px 24px; background: #e6edf3; }
            QTabBar::tab:selected { background: #fff; color: #1464a0; font-weight: bold; }
            QPushButton { background: #e1ebf4; border: 1px solid #c6d6e4; border-radius: 7px; padding: 7px 12px; }
            QPushButton:hover { background: #cddfec; }
            QPushButton#primary { background: #176da9; color: white; border: 0; }
            QListWidget, QTreeWidget, QLineEdit, QComboBox, QDoubleSpinBox, QSpinBox { background: white; border: 1px solid #d5e0e9; border-radius: 6px; padding: 4px; }
            QDoubleSpinBox, QSpinBox { padding-right: 24px; }
            QDoubleSpinBox::up-button, QSpinBox::up-button {
                subcontrol-origin: border; subcontrol-position: top right; width: 22px;
            }
            QDoubleSpinBox::down-button, QSpinBox::down-button {
                subcontrol-origin: border; subcontrol-position: bottom right; width: 22px;
            }
            QGroupBox { border: 1px solid #d5e0e9; border-radius: 8px; margin-top: 12px; padding: 12px; font-weight: bold; }
            QGroupBox::title { subcontrol-origin: margin; left: 12px; }
        """)
        if self.settings.get("source_dir"):
            self.scan_library()
        else:
            self.info.setText(t('請先到設定選擇音樂資料夾'))

    def installation_active(self):
        return self.install_process is not None and self.install_process.state() != QProcess.ProcessState.NotRunning

    def open_install_manager(self):
        if self.runtime_reset is not None:
            return
        if self.installation_active():
            return
        if self.guitar.process:
            QMessageBox.information(self, t('管理安裝'), t('請先等待吉他插件目前的工作完成。'))
            return
        if self.playing_item or self.active_op or self.pending_ops or self.jobs.current or (self.models_dialog is not None and self.models_dialog.worker is not None):
            QMessageBox.information(self, t('管理安裝'), t('請先停止播放並等待處理完成。'))
            return
        process = QProcess(self)
        self.install_process = process
        self._stop_preview()
        self.centralWidget().setEnabled(False)
        process.finished.connect(self._installation_finished)
        process.errorOccurred.connect(self._installation_error)
        process.start(str(ROOT / 'KaraMorph.exe'), ['--setup', '--no-launch'])

    def clear_optional_runtime(self):
        if (self.runtime_reset is not None or self.installation_check is not None or self.installation_active()
                or self.playing_item is not None or self.current_preview_key or self.active_op is not None
                or self.pending_ops or self.jobs.current or self.jobs.queue
                or getattr(self.mv, 'job', None) or getattr(self.guitar, 'process', None)
                or getattr(self.mv, 'preparing_depth', False) or self.activity_tasks
                or (self.word_lyrics_install_process and self.word_lyrics_install_process.state() != QProcess.ProcessState.NotRunning)
                or (self.models_dialog is not None and self.models_dialog.worker is not None)):
            QMessageBox.information(self, t('管理安裝'), t('請先停止播放並等待處理完成。'))
            return
        labels = [t('人聲分離'), t('風格轉換')]
        selected, accepted = QInputDialog.getItem(self, t('清除功能執行環境'), t('選擇要清除的功能'), labels, 1, False)
        if not accepted:
            return
        component = 'styling' if selected == labels[1] else 'separation'
        from app.runtime_reset import RuntimeReset, runtime_targets
        try:
            target, marker = runtime_targets(ROOT, component)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, t('清除功能執行環境'), str(error))
            return
        message = t('將永久刪除下列目錄及其中所有檔案：\n{p0}\n以及安裝標記：\n{p1}\n\n模型、歌曲資料和其他功能會保留。請確認沒有放入自訂檔案。刪除後可在管理安裝重新準備。', p0=target, p1=marker)
        from runtime_config import configured_path
        key = 'acestep_python' if component == 'styling' else 'roformer_python'
        configured = configured_path(self.settings, key)
        if not configured.is_relative_to(target.resolve()):
            message += '\n\n' + t('目前設定使用其他執行檔，不會被刪除或修改：{p0}', p0=configured)
        if QMessageBox.question(self, t('清除功能執行環境'), message,
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        task = RuntimeReset(ROOT, component, self)
        self.runtime_reset = task
        self.centralWidget().setEnabled(False)
        self.runtime_reset_dialog = QProgressDialog(t('正在清除執行環境，請等待完成。'), None, 0, 0, self)
        self.runtime_reset_dialog.setWindowTitle(t('清除功能執行環境'))
        self.runtime_reset_dialog.setWindowModality(Qt.WindowModality.WindowModal)
        self.runtime_reset_dialog.setMinimumDuration(0)
        self.runtime_reset_dialog.show()
        task.succeeded.connect(lambda: self._runtime_reset_result(None))
        task.failed.connect(self._runtime_reset_result)
        task.finished.connect(self._runtime_reset_finished)
        task.start()

    def _runtime_reset_result(self, error):
        self.runtime_reset_dialog.close()
        if error is None:
            QMessageBox.information(self, t('清除功能執行環境'), t('已清除執行環境，請在管理安裝重新準備。'))
        else:
            QMessageBox.warning(self, t('清除功能執行環境'), error)

    def _runtime_reset_finished(self):
        task = self.runtime_reset
        self.runtime_reset = None
        self.centralWidget().setEnabled(True)
        if task:
            task.deleteLater()

    def check_installation(self):
        if self.installation_check is not None:
            return
        from app.installation_check import InstallationCheck
        self.install_check_button.setEnabled(False)
        self.install_check_button.setText(t('正在檢查安裝…'))
        task = InstallationCheck(self.settings, self)
        self.installation_check = task
        task.result.connect(self._installation_check_result)
        task.failed.connect(lambda message: QMessageBox.warning(self, t('安裝完整度'), message))
        task.finished.connect(self._installation_check_finished)
        task.start()

    def _installation_check_result(self, report):
        labels = {'ui': t('基本介面'), 'separation': t('人聲分離'), 'styling': t('風格轉換'),
                  'depth': t('背景深度動畫'), 'character': t('人物背景動畫')}
        states = {'complete': t('完整'), 'missing': t('未安裝'),
                  'incomplete': t('缺少或版本不符'), 'error': t('無法檢查')}
        lines = [t('執行元件')]
        for name, row in report['runtimes'].items():
            lines.append(f"{labels[name]}：{states[row['status']]} · {row['bytes']/2**30:.2f} GiB")
            if row['detail']:
                lines.extend('  ' + line for line in row['detail'].splitlines()[:10])
        lines.append('\n' + t('模型（已校驗／總數）'))
        for name, row in report['models'].items():
            lines.append(f"{labels[name]}：{row['verified']}/{row['files']} · {row['present_bytes']/2**30:.2f}/{row['expected_bytes']/2**30:.2f} GiB")
            for field, label in (('missing', t('缺少')), ('wrong_size', t('大小不符')), ('unverified', t('尚未校驗'))):
                for path in row[field]:
                    lines.append(f'  {label}: {path}')
            if not row['source_ready']:
                lines.append('  ' + t('來源程式尚未準備'))
        lines.append('\n' + t('插件（依安裝標記判斷）'))
        for name, row in report['plugins'].items():
            label = t('吉他彈唱插件') if name == 'guitar' else t('逐字歌詞插件')
            lines.append(f"{label}：{states[row['status']]} · {row['bytes']/2**30:.2f} GiB")
        lines.append('\n' + t('程式磁碟可用空間：{p0:.1f} GiB', p0=report['free_bytes']/2**30))
        lines.append(t('模型狀態根據已驗證的紀錄與檔案大小；如需重新計算雜湊，請在模型管理中選擇重新校驗。'))
        QMessageBox.information(self, t('安裝完整度'), '\n'.join(lines))

    def _installation_check_finished(self):
        task = self.installation_check
        self.installation_check = None
        self.install_check_button.setEnabled(True)
        self.install_check_button.setText(t('檢查安裝完整度'))
        if task:
            task.deleteLater()

    def _installation_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.centralWidget().setEnabled(True)
            QMessageBox.warning(self, t('管理安裝'), self.install_process.errorString())

    def _installation_finished(self, *args):
        self.centralWidget().setEnabled(True)
        updated = load_settings()
        selected = updated.get('ui_language', language())
        self.settings['ui_language'] = selected
        self.ui_language.blockSignals(True)
        self.ui_language.setCurrentIndex(self.ui_language.findData(selected))
        self.ui_language.blockSignals(False)
        if selected != language():
            QMessageBox.information(self, t('介面語言'), t('介面語言已儲存；請重新啟動程式以套用。'))

    def open_models(self):
        if self.installation_active():
            QMessageBox.information(self, t('管理安裝'), t('安裝管理中，請先關閉安裝視窗。'))
            return
        from app.models_dialog import ModelsDialog
        if self.models_dialog is None:
            self.models_dialog = ModelsDialog(self)
        self.models_dialog.refresh()
        self.models_dialog.show()
        self.models_dialog.raise_()

    def _button(self, text, callback, primary=False):
        button = QPushButton(text)
        button.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        if primary:
            button.setObjectName("primary")
        button.clicked.connect(callback)
        return button

    def _icon_button(self, name, description, callback, height=34):
        button = self._button('', callback)
        button.setIcon(icon(name, '#176da9'))
        button.setIconSize(QPixmap(20, 20).size())
        button.setFixedSize(36, height)
        button.setToolTip(description)
        button.setAccessibleName(description)
        return button

    def _build_sing_page(self):
        layout = QVBoxLayout(self.sing_page)
        title = QLabel(t('今天想唱的歌'))
        title.setStyleSheet("font-size: 24px; font-weight: bold; padding: 8px 0;")
        layout.addWidget(title)
        self.now_playing = QLabel(t('從「處理歌曲」加入歌曲，開始你的歌單'))
        self.now_playing.setStyleSheet("font-size: 17px; padding: 12px; background: white; border-radius: 8px;")
        layout.addWidget(self.now_playing)
        self.queue = QListWidget()
        self.queue.setItemDelegate(InlineStatusDelegate(self.queue))
        self.queue.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.queue.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.queue.setIconSize(QPixmap(48, 48).size())
        self.queue.itemDoubleClicked.connect(lambda _: self.play_selected())
        layout.addWidget(self.queue, 1)
        controls = QHBoxLayout()
        for label, action in ((t('上一首'), self.previous_song), (t('播放'), self.play_selected),
                              (t('暫停／繼續'), self.toggle_pause), (t('下一首'), self.next_song),
                              (t('移出歌單'), self.remove_queue_item)):
            controls.addWidget(self._button(label, action, label == t('播放')))
        layout.addLayout(controls)
        self.record_checkbox = QPushButton(t('整首錄音'))
        self.record_checkbox.setIcon(icon("record", "#b74754"))
        self.record_checkbox.setCheckable(True)
        self.record_checkbox.setAccessibleName(t('整首錄音：關'))
        self.record_checkbox.setToolTip(t('播放前開啟：每首歌獨立錄下麥克風歌聲；播放中不能切換。'))
        self.record_checkbox.setStyleSheet("QPushButton:checked { background: #ffe1e5; border: 2px solid #bc4656; color: #8a2036; }")
        self.record_checkbox.setChecked(False)
        self.record_checkbox.toggled.connect(self._record_choice_changed)
        controls.insertWidget(1, self.record_checkbox)
        layout.addWidget(self._button(t('停止播放'), self.stop_playback))
        volume_row = QHBoxLayout()
        volume_row.addWidget(QLabel(t('音量')))
        volume = QSlider(Qt.Orientation.Horizontal)
        volume.setRange(0, 100)
        volume.setValue(self.audio_preferences['music_volume'])
        volume.valueChanged.connect(self._set_singing_volume)
        self.sing_volume = volume
        volume_row.addWidget(volume)
        layout.addLayout(volume_row)
        files = QHBoxLayout()
        files.addWidget(self._button(t('儲存歌單'), self.save_queue))
        files.addWidget(self._button(t('載入歌單'), self.load_queue))
        files.addStretch()
        layout.addLayout(files)

    def _set_singing_volume(self, value):
        self.remember_audio_preference('music_volume', value)
        self.audio.setVolume(value / 100)
        if self.sing_volume.value() != value:
            self.sing_volume.setValue(value)
        if self.karaoke_window and self.karaoke_window.music_volume.value() != value:
            self.karaoke_window.music_volume.setValue(value)

    def _set_guide_volume(self, value):
        self.remember_audio_preference('guide_volume', value)
        self.guide_audio.setVolume(value / 100)

    def _set_monitor_volume(self, value):
        self.remember_audio_preference('monitor_volume', value)
        self.microphone.set_monitor_volume(value / 100)

    def remember_audio_preference(self, key, value):
        if self.audio_preferences[key] != value:
            self.audio_preferences[key] = value
            self.preferences_timer.start(250)

    def flush_audio_preferences(self):
        self.preferences_timer.stop()
        try:
            self.profiles.write('preferences.json', dict(self.audio_preferences))
        except OSError as error:
            QMessageBox.warning(self, t('無法保存音訊偏好'), str(error))

    def song_thumbnail(self, song):
        return selected_thumbnail(self.workspace, song['id']) or song.get('cover_path')

    def _build_process_page(self):
        layout = QVBoxLayout(self.process_page)
        title = QLabel(t('處理歌曲'))
        title.setStyleSheet("font-size: 24px; font-weight: bold; padding: 8px 0;")
        layout.addWidget(title)
        self.info = QLabel(t('讀取音樂資料夾中…'))
        layout.addWidget(self.info)
        self.tree = QTreeWidget()
        self.tree.setItemDelegateForColumn(1, InlineStatusDelegate(self.tree))
        self.tree.setItemDelegateForColumn(2, InlineStatusDelegate(self.tree))
        self.tree.setHeaderLabels([t('歌曲與版本'), t('狀態'), t('歌詞'), t('試聽'), t('加入唱歌頁'), t('製作版本'), t('素材')])
        self.tree.setColumnWidth(0, 525)
        self.tree.setColumnWidth(1, 140)
        self.tree.setColumnWidth(2, 155)
        self.tree.setColumnWidth(3, 180)
        self.tree.setColumnWidth(4, 130)
        self.tree.setColumnWidth(5, 120)
        self.tree.setColumnWidth(6, 85)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (4, 5, 6):
            self.tree.header().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.tree.setIconSize(QSize(48, 48))
        self.tree.itemSelectionChanged.connect(self._update_selection)
        self.tree.itemChanged.connect(lambda *_: self._update_selection())
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.itemClicked.connect(self._tree_clicked)
        self.tree.itemExpanded.connect(lambda item: self.expanded_song_ids.add(item.data(0, Qt.ItemDataRole.UserRole)) if item.parent() is None else None)
        self.tree.itemCollapsed.connect(lambda item: self.expanded_song_ids.discard(item.data(0, Qt.ItemDataRole.UserRole)) if item.parent() is None else None)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._context_menu)
        actions = QHBoxLayout()
        self.select_all = QCheckBox(t('全選'))
        self.select_all.setTristate(True)
        self.select_all.clicked.connect(self._select_all_songs)
        actions.addWidget(self.select_all)
        self.selected_count = QLabel(t('尚未勾選歌曲'))
        actions.addWidget(self.selected_count)
        actions.addStretch()
        self.reload_library = self._button(t('重新讀取'), self.scan_library)
        actions.addWidget(self.reload_library)
        actions.addWidget(self._button(t('批次分離人聲'), self.batch_separate))
        actions.addWidget(self._button(t('批次抓取歌詞'), self.batch_lyrics))
        self.batch_word_button = self._icon_button('word_lyrics', t('批次產生逐字歌詞'), self.batch_word_lyrics)
        self.batch_regenerate_word_button = self._icon_button('word_regenerate', t('批次重新產生逐字歌詞'), self.batch_regenerate_word_lyrics)
        actions.addWidget(self.batch_word_button)
        actions.addWidget(self.batch_regenerate_word_button)
        self.depth_prepare_button = self._icon_button('depth_prepare', t('預處理背景動畫'), self.batch_depth_motion)
        actions.addWidget(self.depth_prepare_button)
        self.batch_style_button = self._icon_button('style', t('批次風格轉換'), lambda: self.open_version_dialog(self._selected_for_batch()))
        actions.addWidget(self.batch_style_button)
        actions.addWidget(self._button(t('重新嘗試失敗項'), self.retry_failed))
        layout.addLayout(actions)
        layout.addWidget(self.tree, 1)

        self.version_dialog = QDialog(self)
        self.version_dialog.setWindowTitle(t('製作新版本'))
        self.version_dialog.resize(470, 350)
        dialog_layout = QVBoxLayout(self.version_dialog)
        self.version_targets_label = QLabel()
        dialog_layout.addWidget(self.version_targets_label)
        options = QWidget(self.version_dialog)
        form = QFormLayout(options)
        self.speed = QDoubleSpinBox()
        self.speed.setRange(0.5, 2.0)
        self.speed.setSingleStep(0.05)
        self.speed.setValue(1.0)
        self.speed.setSuffix(t(' 倍'))
        form.addRow(t('播放速度'), self.speed)
        self.key = QSpinBox()
        self.key.setRange(-12, 12)
        self.key.setSuffix(t(' 半音'))
        form.addRow(t('升降 Key'), self.key)
        self.style = QComboBox()
        for name in PRESETS:
            self.style.addItem(preset_label(name), name)
        self.style.addItem(t('自訂…'), 'custom')
        self.style.currentTextChanged.connect(self._style_changed)
        form.addRow(t('風格'), self.style)
        self.custom_style = QLineEdit()
        self.custom_style.setPlaceholderText(t('描述想要的樂器與氣氛'))
        self.custom_style.hide()
        form.addRow(t('自訂描述'), self.custom_style)
        level_row = QWidget()
        level_layout = QVBoxLayout(level_row)
        level_layout.setContentsMargins(0, 0, 0, 0)
        self.level = QSlider(Qt.Orientation.Horizontal)
        self.level.setRange(0, 2)
        self.level.setSingleStep(1)
        self.level.setPageStep(1)
        self.level.setValue(1)
        self.level.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.level.setTickInterval(1)
        level_layout.addWidget(self.level)
        markers = QHBoxLayout()
        for label in LEVELS:
            markers.addWidget(QLabel(t(label)))
            if label != '明顯':
                markers.addStretch()
        level_layout.addLayout(markers)
        form.addRow(t('風格變化'), level_row)
        dialog_layout.addWidget(options)
        bottom = QHBoxLayout()
        bottom.addWidget(self._button(t('只調整速度／Key'), lambda: self._submit_version_dialog("fx")))
        bottom.addWidget(self._button(t('製作風格版本'), lambda: self._submit_version_dialog("style"), True))
        bottom.addWidget(self._button(t('取消'), self.version_dialog.reject))
        bottom.addStretch()
        dialog_layout.addLayout(bottom)
        self.version_dialog.finished.connect(self._remember_version_options)
        self._load_version_options()
        work_row = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFixedWidth(130)
        self.process_status = QLabel(t('準備就緒'))
        self.process_status.setWordWrap(True)
        work_row.addWidget(self.process_status, 1)
        work_row.addWidget(self.progress)
        self.cancel_work = self._button(t('取消處理'), self.cancel_batch)
        self.cancel_work.setEnabled(False)
        work_row.addWidget(self.cancel_work)
        layout.addLayout(work_row)
        preview_box = QGroupBox(t('目前試聽'))
        preview_layout = QVBoxLayout(preview_box)
        self.preview_title = QLabel(t('尚未試聽'))
        preview_layout.addWidget(self.preview_title)
        timeline = QHBoxLayout()
        self.preview_elapsed = QLabel("0:00")
        self.preview_total = QLabel("0:00")
        self.preview_seek = QSlider(Qt.Orientation.Horizontal)
        self.preview_seek.setRange(0, 0)
        self.preview_seek.setEnabled(False)
        self.preview_seek.sliderMoved.connect(lambda value: self.preview_elapsed.setText(self._time_label(value)))
        self.preview_seek.sliderReleased.connect(self._preview_drag_end)
        timeline.addWidget(self.preview_elapsed)
        timeline.addWidget(self.preview_seek, 1)
        timeline.addWidget(self.preview_total)
        preview_layout.addLayout(timeline)
        levels = QHBoxLayout()
        for label, name in ((t('音樂'), "backing"), (t('人聲'), "vocal")):
            levels.addWidget(QLabel(label))
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(0, 100)
            slider.setValue(70)
            slider.valueChanged.connect(lambda value, channel=name: self._preview_gain(channel, value))
            levels.addWidget(slider, 1)
            setattr(self, f"preview_{name}_volume", slider)
        preview_layout.addLayout(levels)
        layout.addWidget(preview_box)
        self.preview_player = QMediaPlayer(self)
        self.preview_audio = QAudioOutput(self)
        self.preview_player.setAudioOutput(self.preview_audio)
        self.preview_audio.setVolume(0.7)
        self.preview_player.positionChanged.connect(lambda _: self._update_preview_progress())
        self.preview_player.durationChanged.connect(lambda _: self._update_preview_progress())
        self.preview_player.mediaStatusChanged.connect(self._preview_media_status)
        self.preview_player.errorOccurred.connect(self._preview_error)
        self.record_backing_player = QMediaPlayer(self)
        self.record_backing_audio = QAudioOutput(self)
        self.record_backing_player.setAudioOutput(self.record_backing_audio)
        self.record_backing_audio.setVolume(0.7)
        self.record_backing_player.mediaStatusChanged.connect(self._record_backing_ready)
        self.record_preview = None
        self.record_preview_check = QCheckBox(t('錄音試聽加入伴奏'))
        self.record_preview_check.setChecked(True)
        self.record_preview_check.toggled.connect(self._record_preview_option_changed)
        preview_layout.addWidget(self.record_preview_check)
        offset_row = QHBoxLayout()
        offset_row.addWidget(QLabel(t('錄音對齊 (毫秒)')))
        self.record_offset = QSpinBox()
        self.record_offset.setRange(-3000, 3000)
        self.record_offset.setSingleStep(50)
        self.record_offset.valueChanged.connect(self._record_preview_option_changed)
        offset_row.addWidget(self.record_offset)
        preview_layout.addLayout(offset_row)
        self.preview_timer = QTimer(self)
        self.preview_timer.setInterval(100)
        self.preview_timer.timeout.connect(self._update_preview_progress)

    def _build_settings_page(self):
        outer = QVBoxLayout(self.settings_page)
        scroll = QScrollArea(self.settings_page)
        scroll.setWidgetResizable(True)
        body = QWidget()
        scroll.setWidget(body)
        outer.addWidget(scroll)
        layout = QVBoxLayout(body)
        title = QLabel(t('設定'))
        title.setStyleSheet("font-size: 24px; font-weight: bold; padding: 8px 0;")
        layout.addWidget(title)
        form = QFormLayout()
        layout.addLayout(form)
        self.source_field = QLineEdit(self.settings.get("source_dir", ""))
        self.output_field = QLineEdit(self.settings.get("workspace", ""))
        for label, field, picker in ((t('音樂資料夾'), self.source_field, self.choose_source),
                                     (t('處理結果資料夾'), self.output_field, self.choose_output)):
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.addWidget(field)
            row_layout.addWidget(self._button(t('選擇…'), picker))
            form.addRow(label, row)
        self.background_mode = QComboBox()
        for label, value in ((t('只用歌曲影像'), "song_first"),
                             (t('使用共用影像 + 目錄影像'), "combined"),
                             (t('只使用共用影像'), "shared_only")):
            self.background_mode.addItem(label, value)
        self.background_mode.setCurrentIndex(max(0, self.background_mode.findData(self.settings.get("background_mode", "combined"))))
        self.background_mode.setToolTip(t('歌曲影像包含音樂檔封面與素材 images 資料夾圖片；沒有可用影像時顯示 no images。預設包含共用影像。'))
        form.addRow(t('唱歌背景影像'), self.background_mode)
        self.background_animation_toggle = QPushButton(t('展開背景動畫設定'))
        self.background_animation_toggle.setCheckable(True)
        form.addRow(self.background_animation_toggle)
        self.background_animation_panel = QWidget()
        animation_form = QFormLayout(self.background_animation_panel)
        animation_form.setContentsMargins(8, 0, 0, 0)
        self.background_animation_panel.hide()
        self.background_animation_toggle.toggled.connect(self.background_animation_panel.setVisible)
        self.background_animation_toggle.toggled.connect(
            lambda expanded: self.background_animation_toggle.setText(
                t('收合背景動畫設定') if expanded else t('展開背景動畫設定')))
        form.addRow(self.background_animation_panel)
        self.background_motion = QCheckBox(t('背景微動態'))
        self.background_motion.setChecked(bool(self.settings.get('background_motion', True)))
        self.background_motion.setToolTip(t('輕微縮放與移動，保留完整圖片；若音訊不穩可關閉比較。'))
        animation_form.addRow(self.background_motion)
        self.background_depth_motion = QCheckBox(t('深度背景動畫（實驗）'))
        self.background_depth_motion.setChecked(bool(self.settings.get('background_depth_motion', True)))
        self.background_depth_motion.setToolTip(t('使用本機深度模型產生局部動畫；模型不可用時使用原本的背景動作。'))
        animation_form.addRow(self.background_depth_motion)
        self.background_character_motion = QCheckBox(t('優先使用人物遮罩與骨架動畫（實驗）'))
        self.background_character_motion.setChecked(bool(self.settings.get('background_character_motion', True)))
        self.background_character_motion.setToolTip(t('需在模型與元件管理準備人物背景動畫模型；未準備或無有效人物時使用深度動畫。'))
        animation_form.addRow(self.background_character_motion)
        from app.depth_settings import depth_settings
        options = depth_settings(self.settings)
        self.depth_fields = {}
        for key, label, upper, suffix in (
            ('strength', t('動作強度'), 100, '%'), ('speed', t('動作速度'), 100, '%'),
            ('minimum', t('遮罩最低覆蓋'), 100, '%'), ('maximum', t('遮罩最高覆蓋'), 100, '%'),
            ('person_expand', t('人物遮罩擴張'), 80, ' px'), ('landscape_expand', t('風景遮罩擴張'), 80, ' px')):
            field = DepthParameterSpinBox()
            field.setRange(0, upper)
            field.setSuffix(suffix)
            field.setValue(options[key])
            self.depth_fields[key] = field
            animation_form.addRow(label, field)
        self.depth_solid = QCheckBox(t('遮罩實心化'))
        self.depth_solid.setChecked(options['solid'])
        animation_form.addRow(self.depth_solid)
        cache_hint = QLabel(t('調整強度或速度會沿用遮罩；調整覆蓋率、擴張或實心化後需重新預處理。'))
        cache_hint.setWordWrap(True)
        animation_form.addRow(cache_hint)
        self.guitar_enabled = QCheckBox(t('啟用吉他彈唱插件'))
        self.guitar_enabled.setChecked(guitar_plugin_enabled(self.settings, ROOT))
        self.image_receiver_percent = QSpinBox()
        self.image_receiver_percent.setRange(10, 30)
        self.image_receiver_percent.setSuffix('%')
        try:
            percent = int(self.settings.get('image_receiver_percent', 20))
        except (TypeError, ValueError, OverflowError):
            percent = 20
        self.image_receiver_percent.setValue(percent)
        form.addRow(t('圖片接收列高度'), self.image_receiver_percent)
        self.advanced_fields = {}
        self.runtime_path_status = QLabel(t('執行元件與模型由模型管理頁檢查。'))
        self.runtime_path_status.setWordWrap(True)
        layout.addWidget(self._button(t('模型與元件管理'), self.open_models))
        self.install_check_button = self._button(t('檢查安裝完整度'), self.check_installation)
        layout.addWidget(self.install_check_button)
        plugin_group = QGroupBox(t('插件管理'))
        plugin_layout = QVBoxLayout(plugin_group)
        plugin_layout.addWidget(self.guitar_enabled)
        plugin_layout.addWidget(self._button(t('安裝／修復吉他插件'), self.guitar.install_runtime))
        self.guitar_install_status = QLabel(t('吉他插件已安裝。') if (ROOT/'.runtime/guitar/karamorph-guitar.ready').is_file()
                                           else t('吉他插件尚未安裝。'))
        self.guitar_install_status.setWordWrap(True)
        self.guitar.installation_status.connect(self.guitar_install_status.setText)
        plugin_layout.addWidget(self.guitar_install_status)
        self.word_lyrics_enabled = QCheckBox(t('啟用逐字歌詞插件'))
        self.word_lyrics_enabled.setChecked(bool(self.settings.get('word_lyrics_enabled', False)))
        plugin_layout.addWidget(self.word_lyrics_enabled)
        plugin_layout.addWidget(self._button(t('安裝／修復逐字歌詞插件'), self.install_word_lyrics))
        from app.plugins.word_lyrics.task import runtime_paths
        self.word_lyrics_install_status = QLabel(t('逐字歌詞插件已安裝。') if runtime_paths()[1].is_file() else t('逐字歌詞插件尚未安裝。'))
        self.word_lyrics_install_status.setWordWrap(True)
        plugin_layout.addWidget(self.word_lyrics_install_status)
        self.word_lyrics_colors = QCheckBox(t('以不同顏色顯示模型與推測時間'))
        self.word_lyrics_colors.setChecked(bool(self.settings.get('word_lyrics_source_colors', False)))
        plugin_layout.addWidget(self.word_lyrics_colors)
        from app.plugins.word_lyrics.colors import word_highlight_color
        self.word_lyrics_color_value = word_highlight_color(self.settings.get('word_lyrics_highlight_color'))
        self.word_lyrics_color_button = QPushButton()
        self.word_lyrics_color_button.clicked.connect(self.choose_word_lyrics_color)
        self.word_lyrics_colors.toggled.connect(self._update_word_lyrics_color_button)
        self._update_word_lyrics_color_button()
        plugin_layout.addWidget(self.word_lyrics_color_button)
        plugin_layout.addWidget(self._button(t('還原逐字高亮預設顏色'), self.reset_word_lyrics_color))
        self.word_lyrics_language = QComboBox()
        for label, key in [(t('自動判斷'), 'auto'), (t('日文'), 'ja'), (t('英文'), 'en'), (t('中文'), 'zh')]: self.word_lyrics_language.addItem(label, key)
        self.word_lyrics_language.setCurrentIndex(max(0, self.word_lyrics_language.findData(self.settings.get('word_lyrics_language', 'auto'))))
        language_hint = QLabel(t('逐字歌詞語言（批次處理時套用至每首歌）'))
        language_hint.setToolTip(t('自動模式依假名或拉丁文字判斷；純漢字等無法判斷時請手動指定。'))
        plugin_layout.addWidget(language_hint)
        plugin_layout.addWidget(self.word_lyrics_language)
        layout.addWidget(plugin_group)
        if (ROOT / 'bootstrap-launcher.json').is_file():
            layout.addWidget(self._button(t('管理安裝'), self.open_install_manager))
            layout.addWidget(self._button(t('清除功能執行環境'), self.clear_optional_runtime))
        layout.addWidget(self.runtime_path_status)
        self.audio_device = QComboBox()
        self.audio_device.addItem(t('系統預設輸出'), None)
        saved_device = self.settings.get("audio_device", "")
        for device in QMediaDevices.audioOutputs():
            self.audio_device.addItem(device.description(), device)
            if base64.b64encode(bytes(device.id())).decode("ascii") == saved_device:
                self.audio_device.setCurrentIndex(self.audio_device.count() - 1)
                self.audio.setDevice(device)
                self.guide_audio.setDevice(device)
                self.preview_audio.setDevice(device)
                self.stem_preview.set_device(device)
        output_row = QWidget()
        output_layout = QHBoxLayout(output_row)
        output_layout.setContentsMargins(0, 0, 0, 0)
        output_layout.addWidget(self.audio_device, 1)
        output_layout.addWidget(self._button(t('測試播放'), self.test_audio_output))
        form.addRow(t('播放裝置'), output_row)
        self.microphone_device = QComboBox()
        self.microphone_device.addItem(t('系統預設麥克風'), None)
        saved_microphone = self.settings.get("microphone_device", "")
        for device in QMediaDevices.audioInputs():
            self.microphone_device.addItem(device.description(), device)
            if base64.b64encode(bytes(device.id())).decode("ascii") == saved_microphone:
                self.microphone_device.setCurrentIndex(self.microphone_device.count() - 1)
        microphone_row = QWidget()
        microphone_layout = QHBoxLayout(microphone_row)
        microphone_layout.setContentsMargins(0, 0, 0, 0)
        microphone_layout.addWidget(self.microphone_device, 1)
        microphone_layout.addWidget(self._button(t('測試麥克風'), self.test_microphone))
        form.addRow(t('麥克風'), microphone_row)
        self.singing_audio_mode = QComboBox()
        self.singing_audio_mode.addItem(t('WASAPI 獨占（低延遲，預設）'), "exclusive")
        self.singing_audio_mode.addItem(t('WASAPI 共用（相容模式）'), "shared")
        self.singing_audio_mode.setCurrentIndex(1 if self.settings.get("singing_audio_mode", "exclusive") == "shared" else 0)
        form.addRow(t('唱歌音訊模式'), self.singing_audio_mode)
        audio_note = QLabel(t('獨占會將伴奏、導唱與麥克風一起播放；設備需允許獨占。切換模式前請停止唱歌。'))
        audio_note.setWordWrap(True)
        form.addRow(audio_note)
        self.device_test_status = QLabel(t('選擇裝置後按測試；播放測試會發出短提示音。'))
        self.device_test_status.setWordWrap(True)
        form.addRow(t('裝置測試'), self.device_test_status)
        self.audio_device.currentIndexChanged.connect(self._apply_output_device)
        self._apply_output_device()
        bundle_box = QGroupBox(t('個人設定檔搬移'))
        bundle_layout = QHBoxLayout(bundle_box)
        bundle_layout.addWidget(self._button(t('匯出設定…'), lambda _=False: self._export_profile(False)))
        bundle_layout.addWidget(self._button(t('匯出全部（含音樂）…'), lambda _=False: self._export_profile(True)))
        bundle_layout.addWidget(self._button(t('匯入…'), lambda _=False: self._import_profile()))
        bundle_layout.addStretch()
        layout.addWidget(bundle_box)
        layout.addWidget(self._button(t('儲存設定'), self.save_settings, True))
        layout.addStretch()

    def _style_changed(self, name):
        self.custom_style.setVisible(self.style.currentData() == 'custom')

    def _apply_output_device(self, *_):
        device = self.audio_device.currentData() or QMediaDevices.defaultAudioOutput()
        # A running exclusive stream keeps its endpoint until stopped.
        for output in (self.audio, self.guide_audio, self.preview_audio, self.record_backing_audio):
            output.setDevice(device)
        try:
            self.stem_preview.set_device(device)
        except Exception as error:
            self._stop_preview()
            self.process_status.setText(t('切換試聽裝置失敗：{p0}', p0=error))

    def level_text(self):
        return list(LEVELS)[self.level.value()]

    def choose_source(self):
        folder = QFileDialog.getExistingDirectory(self, t('選擇音樂資料夾'), self.source_field.text() or str(ROOT / "input"))
        if folder:
            self.source_field.setText(folder)

    def choose_output(self):
        folder = QFileDialog.getExistingDirectory(self, t('選擇處理結果資料夾'), self.output_field.text() or str(ROOT / "outputs"))
        if folder:
            self.output_field.setText(folder)

    def test_microphone(self):
        if self.playing_item or self.microphone.source:
            self.device_test_status.setText(t('請先停止唱歌，再測試麥克風。'))
            return
        device = self.microphone_device.currentData() or QMediaDevices.defaultAudioInput()
        if self.singing_audio_mode.currentData() == "exclusive":
            self.device_test_status.setText(t('正在測試 WASAPI 獨占麥克風：{p0}，請說話…', p0=device.description()))
            QApplication.processEvents()
            try:
                peak, rate, dtype = test_exclusive_device(device, 'input')
                self.device_test_status.setText(t('獨占麥克風已開啟：{p0} Hz/{p1}，峰值 {p2:.2f}。', p0=rate, p1=dtype, p2=peak) + (t('未偵測到明顯聲音，請檢查輸入音量。') if peak < 0.001 else ""))
            except Exception as error:
                self.device_test_status.setText(str(error))
            return
        probe = MicrophoneService(self)
        levels = []
        probe.levelChanged.connect(lambda level: levels.append(level))
        self.device_test_status.setText(t('正在測試麥克風：{p0}，請說話…', p0=device.description()))
        QApplication.processEvents()
        try:
            probe.start(device)
            loop = QEventLoop()
            QTimer.singleShot(900, loop.quit)
            loop.exec()
            if probe.source and probe.source.error() != QtAudio.Error.NoError:
                raise RuntimeError(t('錄音中斷：{p0}', p0=probe.source.error().name))
            peak = max(levels, default=0)
            self.device_test_status.setText(
                t('麥克風「{p0}」已開啟；偵測到聲音（最高 {p1}%）。', p0=device.description(), p1=peak) if peak else
                t('麥克風「{p0}」已開啟，但未偵測到聲音；請說話並檢查系統輸入音量。', p0=device.description()))
        except Exception as error:
            self.device_test_status.setText(t('麥克風測試失敗：{p0}', p0=error))
        finally:
            probe.stop()
            probe.deleteLater()

    def test_audio_output(self):
        if self.playing_item:
            self.device_test_status.setText(t('請先停止唱歌，再測試播放裝置。'))
            return
        device = self.audio_device.currentData() or QMediaDevices.defaultAudioOutput()
        if device.isNull():
            self.device_test_status.setText(t('播放測試失敗：找不到輸出裝置。'))
            return
        if self.singing_audio_mode.currentData() == "exclusive":
            self.device_test_status.setText(t('正在測試 WASAPI 獨占播放：{p0}…', p0=device.description()))
            QApplication.processEvents()
            try:
                _, rate, dtype = test_exclusive_device(device, 'output')
                self.device_test_status.setText(t('獨占播放已開啟：{p0} Hz/{p1}；請確認聽到提示音。', p0=rate, p1=dtype))
            except Exception as error:
                self.device_test_status.setText(str(error))
            return
        fmt = QAudioFormat()
        fmt.setSampleRate(48000)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        if not device.isFormatSupported(fmt):
            fmt = device.preferredFormat()
        rate, channels = fmt.sampleRate(), fmt.channelCount()
        tone_times = np.arange(max(1, round(rate * 0.5)), dtype=np.float32) / rate
        tone = (np.sin(2 * np.pi * 440 * tone_times) * 0.15).astype(np.float32)
        samples = np.repeat(tone[:, None], channels, axis=1)
        encoding = fmt.sampleFormat()
        if encoding == QAudioFormat.SampleFormat.Int16:
            payload = (samples * 32767).astype("<i2").tobytes()
        elif encoding == QAudioFormat.SampleFormat.Int32:
            payload = (samples * 2147483647).astype("<i4").tobytes()
        elif encoding == QAudioFormat.SampleFormat.Float:
            payload = samples.astype("<f4").tobytes()
        elif encoding == QAudioFormat.SampleFormat.UInt8:
            payload = (samples * 127 + 128).astype("u1").tobytes()
        else:
            self.device_test_status.setText(t('播放測試失敗：輸出裝置的音訊格式不受支援。'))
            return
        buffer = QBuffer(QByteArray(payload), self)
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        sink = QAudioSink(device, fmt, self)
        self.device_test_status.setText(t('正在測試播放：{p0}…', p0=device.description()))
        QApplication.processEvents()
        try:
            sink.start(buffer)
            loop = QEventLoop()
            QTimer.singleShot(650, loop.quit)
            loop.exec()
            if sink.error() != QtAudio.Error.NoError:
                raise RuntimeError(sink.error().name)
            self.device_test_status.setText(t('播放裝置「{p0}」已開啟並送出提示音；請確認有聽到聲音。', p0=device.description()))
        except Exception as error:
            self.device_test_status.setText(t('播放測試失敗：{p0}', p0=error))
        finally:
            sink.stop()
            sink.deleteLater()
            buffer.close()
            buffer.deleteLater()

    def _refresh_profile_box(self):
        self.profile_box.blockSignals(True)
        self.profile_box.clear()
        for name in self.profiles.names():
            self.profile_box.addItem(name, name)
        self.profile_box.setCurrentIndex(self.profile_box.findData(self.profiles.active))
        self.profile_box.blockSignals(False)
        self.profile_delete.setEnabled(self.profiles.active != DEFAULT_PROFILE)

    def _switch_profile(self, name, reload=False):
        name = profile_name(name)
        if name != self.profiles.active or reload:
            if self.playing_item is not None:
                QMessageBox.information(self, t('個人設定檔'), t('請先停止播放，再切換個人設定檔。'))
            else:
                if name != self.profiles.active:  # a reload must not overwrite what was just imported
                    self.flush_audio_preferences()
                    self._save_last_queue()
                self.profiles.switch(name)
                self.settings['active_profile'] = name
                try:
                    save_settings(self.settings)
                except OSError as error:
                    QMessageBox.warning(self, t('儲存失敗'), str(error))
                self.audio_preferences = load_preferences(
                    {'singing_preferences': self.profiles.read('preferences.json', {})})
                prefs = self.audio_preferences
                self._set_singing_volume(prefs['music_volume'])
                self._set_guide_volume(prefs['guide_volume'])
                self._set_monitor_volume(prefs['monitor_volume'])
                self.microphone.monitor_enabled = prefs['monitor_enabled']
                if self.karaoke_window is not None:  # rebuilt on next play with the new profile's values
                    self.karaoke_window.close()
                    self.karaoke_window.deleteLater()
                    self.karaoke_window = None
                self.queue.clear()
                self._restore_last_queue()
                self.refresh_tree()
        self._refresh_profile_box()

    def _bundle_blocked(self):
        busy = self.playing_item or self.active_op or self.pending_ops or self.jobs.current
        if busy:
            QMessageBox.information(self, t('個人設定檔搬移'), t('請先停止播放並等待處理完成。'))
        return bool(busy)

    def _run_bundle(self, title, work):
        dialog = QProgressDialog(title, t('取消'), 0, 1, self)
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setMinimumDuration(0)

        def progress(done, total, label):
            dialog.setMaximum(max(total, 1))
            dialog.setValue(done)
            dialog.setLabelText(label)
            QApplication.processEvents()
            return not dialog.wasCanceled()
        try:
            work(progress)
            return True
        except Cancelled:
            QMessageBox.information(self, title, t('已取消。'))
        except (BundleError, OSError) as error:
            QMessageBox.warning(self, title, str(error))
        finally:
            dialog.close()
        return False

    def _export_profile(self, full):
        if self._bundle_blocked():
            return
        title = t('匯出個人設定檔')
        if full and QMessageBox.question(self, title, t('全部打包會包含音樂檔與所有歌曲的處理結果，檔案可能很大，且音樂可能受著作權保護；請只用於轉移到自己的電腦。要繼續嗎？')) \
                != QMessageBox.StandardButton.Yes:
            return
        path, _ = QFileDialog.getSaveFileName(self, title, str(ROOT / f'{self.profiles.active}.zip'), t('ZIP 封存檔 (*.zip)'))
        if not path:
            return
        self.flush_audio_preferences()
        self._save_last_queue()
        source = Path(self.settings.get('source_dir') or '')
        if self._run_bundle(title, lambda progress: export_bundle(
                Path(path), self.profiles, self.workspace, source, self.songs, full, progress)):
            QMessageBox.information(self, title, t('已匯出：{p0}', p0=path))

    def _import_profile(self):
        if self._bundle_blocked():
            return
        title = t('匯入個人設定檔')
        path, _ = QFileDialog.getOpenFileName(self, title, str(ROOT), t('ZIP 封存檔 (*.zip)'))
        if not path:
            return
        try:
            manifest = read_manifest(Path(path))
        except BundleError as error:
            QMessageBox.warning(self, title, str(error))
            return
        name, accepted = QInputDialog.getText(self, title, t('個人設定檔名稱'), text=manifest['profile'])
        if not accepted or not name.strip():
            return
        name = profile_name(name)
        if name in self.profiles.names() and QMessageBox.question(
                self, title, t('個人設定檔「{p0}」已存在，要覆蓋它的歌單與最佳設定嗎？', p0=name)) != QMessageBox.StandardButton.Yes:
            return
        results = []
        if not self._run_bundle(title, lambda progress: results.append(import_bundle(
                Path(path), self.profiles, self.workspace, self.settings.get('source_dir'), name, progress))):
            return
        result = results[0]
        self._switch_profile(name, reload=True)
        if manifest['kind'] == 'full':
            self.scan_library()
        QMessageBox.information(self, title, t('已匯入個人設定檔「{p0}」：歌曲 {p1} 首（其中 {p2} 首已存在而保留），歌單有 {p3} 首找不到對應歌曲而略過。',
                                               p0=result['profile'], p1=result['songs'], p2=result['kept'], p3=result['skipped_playlist']))

    def _new_profile(self):
        name, accepted = QInputDialog.getText(self, t('新增個人設定檔'), t('個人設定檔名稱'))
        if accepted and name.strip():
            self._switch_profile(name)

    def _delete_profile(self):
        name = self.profiles.active
        if name == DEFAULT_PROFILE or self.playing_item is not None:
            return
        if QMessageBox.question(self, t('個人設定檔'), t('刪除個人設定檔「{p0}」？歌單與最佳設定會被刪除，錄音檔仍保留在磁碟上。', p0=name))                 != QMessageBox.StandardButton.Yes:
            return
        self._switch_profile(DEFAULT_PROFILE)
        self.profiles.delete(name)
        self._refresh_profile_box()

    def _language_changed(self, *_):
        previous = self.settings.get('ui_language', language())
        selected = self.ui_language.currentData()
        if selected == previous:
            return
        updated = dict(self.settings, ui_language=selected)
        try:
            save_settings(updated)
        except Exception as error:
            self.ui_language.blockSignals(True)
            self.ui_language.setCurrentIndex(self.ui_language.findData(previous))
            self.ui_language.blockSignals(False)
            QMessageBox.warning(self, t('儲存失敗'), str(error))
            return
        self.settings['ui_language'] = selected
        QMessageBox.information(self, t('介面語言'), t('介面語言已儲存；請重新啟動程式以套用。'))

    def save_settings(self):
        if self.installation_active():
            QMessageBox.information(self, t('管理安裝'), t('安裝管理中，請先關閉安裝視窗。'))
            return
        if self.playing_item:
            QMessageBox.warning(self, t('設定'), t('請先停止唱歌，再儲存音訊設定。'))
            return
        if self.depth_fields['minimum'].value() > self.depth_fields['maximum'].value():
            QMessageBox.warning(self, t('設定'), t('遮罩最低覆蓋不可大於最高覆蓋。'))
            return
        source_text, output_text = self.source_field.text().strip(), self.output_field.text().strip()
        if not source_text or not Path(source_text).is_dir() or not output_text:
            QMessageBox.warning(self, t('設定'), t('請選擇有效的音樂資料夾與處理結果資料夾'))
            return
        source, output = Path(source_text).resolve(), Path(output_text).expanduser().resolve()
        if output == source or source in output.parents:
            QMessageBox.warning(self, t('設定'), t('處理結果資料夾不能放在音樂資料夾內'))
            return
        changed = str(source) != self.settings.get("source_dir") or output != self.workspace
        self.settings.update({"source_dir": str(source), "workspace": str(output)})
        self.settings.update({key: field.text().strip() for key, field in self.advanced_fields.items()})
        issues = migration_issues(self.settings)
        self.runtime_path_status.setText(t('路徑設定需要遷移：\n') + "\n".join(issues) if issues else t('模型與元件可透過模型管理準備。'))
        device = self.audio_device.currentData()
        self.settings["audio_device"] = base64.b64encode(bytes(device.id())).decode("ascii") if device else ""
        mic = self.microphone_device.currentData()
        self.settings["microphone_device"] = base64.b64encode(bytes(mic.id())).decode("ascii") if mic else ""
        self.settings["singing_audio_mode"] = self.singing_audio_mode.currentData()
        self.settings["background_mode"] = self.background_mode.currentData()
        self.settings['background_motion'] = self.background_motion.isChecked()
        self.settings['background_depth_motion'] = self.background_depth_motion.isChecked()
        self.settings['guitar_plugin_enabled'] = self.guitar_enabled.isChecked()
        self.settings['word_lyrics_enabled'] = self.word_lyrics_enabled.isChecked()
        self.settings['word_lyrics_source_colors'] = self.word_lyrics_colors.isChecked()
        self.settings['word_lyrics_highlight_color'] = self.word_lyrics_color_value
        self.settings['word_lyrics_language'] = self.word_lyrics_language.currentData()
        self.centralWidget().setTabVisible(self.centralWidget().indexOf(self.guitar),self.guitar_enabled.isChecked())
        self.settings.update({'depth_' + key: field.value() for key, field in self.depth_fields.items()})
        self.settings['depth_solid'] = self.depth_solid.isChecked()
        self.settings['background_character_motion'] = self.background_character_motion.isChecked()
        self.settings['image_receiver_percent'] = self.image_receiver_percent.value()
        self.settings['ui_language'] = self.ui_language.currentData()
        self._apply_output_device()
        save_settings(self.settings)
        self.workspace = output
        self.info.setText(t('設定已儲存'))
        if self.settings['ui_language'] != language():
            self.info.setText(t('設定已儲存；介面語言將在重新啟動後生效。'))
        if self.karaoke_window is not None:
            self.karaoke_window.set_background_motion(self.settings['background_motion'])
            self.karaoke_window.set_depth_motion(self.settings['background_depth_motion'])
            self.karaoke_window.canvas.word_source_colors = self.settings['word_lyrics_source_colors']
            self.karaoke_window.canvas.word_highlight_color = self.word_lyrics_color_value
            self.karaoke_window.canvas._lyric_cache.clear()
            self.karaoke_window.canvas.update()
        self.refresh_tree()
        if changed:
            self.scan_library()
        message = (t('設定已儲存；介面語言將在重新啟動後生效。')
                   if self.settings['ui_language'] != language() else t('設定已儲存'))
        QMessageBox.information(self, t('設定'), message)

    def persist_image_search_preferences(self):
        try:
            save_settings(self.settings)
        except OSError as error:
            QMessageBox.warning(self, t('無法保存圖片搜尋設定'), str(error))

    def scan_library(self):
        if getattr(self, "scan_task", None) is not None:
            return
        source = Path(self.settings.get("source_dir") or "")
        if not source.is_dir():
            self.info.setText(t('音樂資料夾不存在，請到設定重新選擇'))
            return
        if source.resolve() == self.workspace or source.resolve() in self.workspace.parents:
            self.info.setText(t('請將處理結果資料夾移出音樂資料夾'))
            return
        self.info.setText(t('正在整理歌曲…'))
        task = LibraryScan(source)
        task.signals.done.connect(self._scan_done)
        task.signals.error.connect(self._scan_failed)
        self.scan_task = task
        self.reload_library.setEnabled(False)
        QThreadPool.globalInstance().start(task)

    def _scan_failed(self, message):
        self.scan_task = None
        self.reload_library.setEnabled(True)
        self.info.setText(t('讀取失敗：{p0}', p0=message))

    def _scan_done(self, source_path, songs):
        self.scan_task = None
        self.reload_library.setEnabled(True)
        if source_path != str(Path(self.settings.get("source_dir") or "").resolve()):
            self.scan_library()
            return
        self.songs = merge_library(Path(source_path), songs)
        self.song_map = {song["id"]: song for song in self.songs}
        from app.song_folders import external_reference_ids, migrate_song, register_songs
        register_songs(self.workspace, self.songs)
        busy = (self.playing_item is not None or self.active_op is not None or bool(self.pending_ops)
                or bool(self.jobs.current) or bool(self.jobs.queue) or bool(self.current_preview_key)
                or bool(getattr(self.mv, 'job', None)) or bool(getattr(self.guitar, 'process', None)))
        migration_errors = []
        root = self.workspace / 'songs'
        migration_songs = [song for song in self.songs
                           if (root / song['id']).is_dir()
                           or (root / ('.karamorph-migrate-' + song['id'] + '.json')).is_file()]
        if not busy and migration_songs:
            try:
                external_refs = external_reference_ids(self.workspace)
            except (OSError, ValueError, KeyError, TypeError) as error:
                migration_errors.append(str(error))
            else:
                for song in migration_songs:
                    try:
                        migrate_song(self.workspace, song['id'], song.get('title', ''), external_refs)
                    except (OSError, ValueError, KeyError, TypeError) as error:
                        migration_errors.append(f"{song['title']}: {error}")
        self.info.setText(t('找到 {p0} 首歌曲 · 勾選歌曲後可批次處理', p0=len(songs)))
        if migration_errors:
            self.info.setText(self.info.text() + ' · ' + t('部分歌曲資料夾未改名'))
            self.info.setToolTip('\n'.join(migration_errors))
        else:
            self.info.setToolTip('')
        self.refresh_tree()
        self.refresh_queue_labels()

    def refresh_tree(self):
        from app.model_store import ModelStore
        from app.depth_cache import has_index
        from app.animation_choices import image_settings_for
        depth_cache = ROOT / '.app_data/cache/depth-motion'
        check_depth = (depth_cache / 'index').is_dir() and ModelStore(self.settings).ready('depth')
        self._depth_cover_candidates = {}
        self._queue_depth_states = {}
        covers = data_dir() / 'covers'
        if check_depth and covers.is_dir():
            try:
                for path in covers.iterdir():
                    parts = path.name.rsplit('_', 2)
                    if (len(parts) == 3 and parts[2] == 'background.png' and
                            (has_index(depth_cache, path, self.settings) or
                             has_index(depth_cache, path, image_settings_for(self.settings, 'depth')))):
                        self._depth_cover_candidates.setdefault(parts[0], []).append(path)
            except OSError:
                pass
        view = self._capture_tree_view()
        checked = {self.tree.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)
                   for i in range(self.tree.topLevelItemCount())
                   if self.tree.topLevelItem(i).checkState(0) == Qt.CheckState.Checked}
        self.tree.blockSignals(True)
        self.tree.clear()
        self.preview_checks = {}
        self.preview_buttons = {}
        for song in self.songs:
            previous_count = self.tree.topLevelItemCount()
            try:
                song_id = song["id"]
                catalog = load_catalog(self.workspace, song_id)
                state = self.job_state.get(song_id)
                summary = state or (t('✓ 有伴奏') if catalog.get("separation") else t('○ 尚未分離'))
                variant_badges, variant_details = self._variant_indicators(catalog)
                status_details = ([t('有伴奏')] if catalog.get('separation') else []) + variant_details
                if state: status_details.append(state)
                if not song.get('available', True): status_details.append(t('⚠ 來源檔案無法使用'))
                display_name = song["title"] + (f"  —  {song['artist']}" if song.get("artist") else "")
                lyrics_label, _ = lyric_status(self.workspace, song_id)
                word_selected = lyrics_label == f"{t('逐字歌詞')} · {t('同步')}"
                word_exists = (assets_dir(self.workspace, song_id)/'word_lyrics.json').is_file()
                if word_selected:
                    lyrics_label = t('同步')
                root = QTreeWidgetItem(self.tree, [display_name, summary, lyrics_label, "", "", ""])
                root.setSizeHint(0, QSize(48, 56))
                root.setSizeHint(6, QSize(48, 56))
                root.setData(1, STATUS_ICONS_ROLE, variant_badges)
                root.setData(1, STATUS_DETAILS_ROLE, status_details)
                root.setToolTip(1, status_tooltip(status_details))
                lyric_badges = []
                if word_exists:
                    lyric_badges.append(('word_lyrics', '#176da9' if word_selected else '#8090a0'))
                if has_lrclib(self.workspace, song_id):
                    lyric_badges.append(('cloud', '#176da9'))
                root.setData(2, STATUS_ICONS_ROLE, lyric_badges)
                if check_depth:
                    self._set_depth_indicator(root, song_id)
                    self._queue_depth_states[song_id] = root.data(1, DEPTH_STATUS_ROLE)
                _, lyric_details = self._lyric_indicators(song_id)
                root.setToolTip(2, status_tooltip(lyric_details))
                root.setIcon(0, cover_icon(self.song_thumbnail(song)))
                root.setToolTip(0, " · ".join(x for x in (song.get("artist"), song.get("album"), song["path"]) if x))
                root.setData(0, Qt.ItemDataRole.UserRole, song_id)
                root.setFlags(root.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                root.setCheckState(0, Qt.CheckState.Checked if song_id in checked else Qt.CheckState.Unchecked)
                self.tree.setItemWidget(root, 5, self._centered_icon_button('style', t('製作版本'), lambda _, sid=song_id: self.open_version_dialog([sid])))
                self.tree.setItemWidget(root, 6, self._centered_icon_button('assets', t('素材'), lambda _, sid=song_id: self.edit_song_assets(sid)))
                if state:
                    root.setForeground(1, QColor("#176da9" if "⚠" not in state else "#b54c25"))
                    font = root.font(1)
                    font.setBold(True)
                    root.setFont(1, font)
                if not song.get("available", True):
                    root.setText(1, t('⚠ 來源檔案無法使用'))
                else:
                    self.tree.setItemWidget(root, 3, self._preview_widget(song_id, "original", False))
                add_row = self._compact_button(t('加入歌'), lambda _, sid=song_id: self.add_song_to_queue(sid), 120)
                add_button = add_row.findChild(QPushButton)
                has_backing = self.version_path(song_id, 'instrumental') is not None
                add_button.setEnabled(has_backing)
                add_button.setToolTip(t('加入純伴奏到歌單') if has_backing else t('請先分離人聲並準備伴奏'))
                self.tree.setItemWidget(root, 4, add_row)
                self._add_version(root, song, "original", t('原曲'), Path(song["path"]))
                separation = catalog.get("separation")
                if separation:
                    self._add_version(root, song, "instrumental", t('純伴奏'), Path(separation["manifest"]["stems"]["instrumental"]))
                variants_by_id = {item["id"]: item for item in catalog.get("variants", [])}
                for variant in catalog.get("variants", []):
                    self._add_version(root, song, variant["id"], version_label(variant, variants_by_id), Path(variant["audio_path"]))
                recordings = load_recordings(self.workspace, song_id, self.profiles.active)
                if recordings:
                    group = QTreeWidgetItem(root, [t('錄音 ({p0})', p0=len(recordings)), "", "—", "", "", ""])
                    group.setData(0, Qt.ItemDataRole.UserRole, ("recordings", song_id))
                    labels = {"original": t('原曲'), "instrumental": t('純伴奏')}
                    labels.update({variant["id"]: version_label(variant, variants_by_id)
                                   for variant in catalog.get("variants", [])})
                    for index, recording in enumerate(recordings, 1):
                        version = labels.get(recording.get("variant_id"), t('原版本已遺失'))
                        take = QTreeWidgetItem(group, [t('錄音 {p0} · {p1}', p0=index, p1=recording.get('started_at', '')[:16]),
                                                       version, "—", "", "", ""])
                        take.setData(0, Qt.ItemDataRole.UserRole, ("recording", song_id, recording["session_id"]))
                        self.tree.setItemWidget(take, 3, self._button(t('試聽'), lambda _, sid=song_id, rid=recording["session_id"]: self.preview_recording(sid, rid)))
                root.setExpanded(song_id in self.expanded_song_ids)
            except Exception as error:
                logging.exception("Could not display song %s", song.get('id'))
                while self.tree.topLevelItemCount() > previous_count:
                    self.tree.takeTopLevelItem(previous_count)
                row = QTreeWidgetItem(self.tree, [song.get('title', ''), t('歌曲資料讀取失敗')])
                row.setData(0, Qt.ItemDataRole.UserRole, song.get('id'))
                row.setToolTip(1, str(error))
                row.setSizeHint(0, QSize(48, 56))
                row.setSizeHint(6, QSize(48, 56))
                row.setDisabled(True)
        self.tree.blockSignals(False)
        self._restore_tree_view(view)
        self._update_selection()
        self.refresh_queue_labels()

    def _set_depth_indicator(self, item, song_id):
        from app.depth_cache import has_index, lookup
        cache = ROOT / '.app_data/cache/depth-motion'
        model = ROOT / 'models/depth/Depth-Anything-V2-Small-hf'
        item.setData(1, DEPTH_STATUS_ROLE, None)
        base_details = item.data(1, STATUS_DETAILS_ROLE) or []
        item.setToolTip(1, status_tooltip(base_details))
        try:
            from app.animation_choices import load_choices, image_mode, image_settings_for
            choices = load_choices(self.workspace, song_id)
            mode = self.settings.get('background_mode', 'combined')
            candidates = ([] if mode == 'shared_only' else list(image_files(song_images_dir(self.workspace, song_id))))
            if mode != 'song_first':
                candidates += image_files(self.workspace / 'shared_images')
            covers = data_dir() / 'covers'
            if mode != 'shared_only':
                if self._depth_cover_candidates is not None:
                    candidates += self._depth_cover_candidates.get(song_id, [])
                elif covers.is_dir():
                    candidates += [p for p in covers.iterdir() if p.name.startswith(f'{song_id}_')
                                   and p.name.endswith('_background.png')]
            if not any(has_index(cache, image, image_settings_for(self.settings, image_mode(choices, image))) for image in candidates):
                return
            images = self._background_images(song_id, initialize_shared=False)
            prepared = sum(lookup(cache, image, model, image_settings_for(self.settings, image_mode(choices, image))) is not None for image in images)
            if prepared:
                item.setData(1, DEPTH_STATUS_ROLE, 'complete' if prepared == len(images) else 'partial')
                item.setToolTip(1, status_tooltip(list(base_details) + [t('深度背景已處理 {p0}／{p1} 張圖片', p0=prepared, p1=len(images))]))
        except (OSError, ValueError):
            pass

    def refresh_depth_indicator(self):
        if not self.playing_item:
            return
        entry = self.playing_item.data(Qt.ItemDataRole.UserRole)
        song_id = entry.get('song_id') if isinstance(entry, dict) else None
        self._depth_cover_candidates = None
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            if item.data(0, Qt.ItemDataRole.UserRole) == song_id:
                self._set_depth_indicator(item, song_id)
                self._queue_depth_states[song_id] = item.data(1, DEPTH_STATUS_ROLE)
                self.refresh_queue_labels()
                break

    def _compact_button(self, text, callback, width):
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        button = self._button(text, callback)
        button.setMinimumWidth(width)
        button.setFixedHeight(32)
        layout.addWidget(button)
        layout.addStretch()
        return row

    def _centered_icon_button(self, name, description, callback):
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._icon_button(name, description, callback, height=32), 0,
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        return row

    def _tree_items(self):
        iterator = QTreeWidgetItemIterator(self.tree)
        items = []
        while iterator.value():
            items.append(iterator.value())
            iterator += 1
        return items

    def _capture_tree_view(self):
        items = self._tree_items()
        key = lambda item: item.data(0, Qt.ItemDataRole.UserRole) if item else None
        current = self.tree.currentItem()
        top = self.tree.itemAt(QPoint(3, 1))
        siblings = []
        if current:
            parent = current.parent()
            siblings = ([parent.child(i) for i in range(parent.childCount())] if parent else
                        [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())])
            index = siblings.index(current)
            siblings = siblings[index+1:] + list(reversed(siblings[:index]))
            if parent:
                siblings.append(parent)
        return {"current": key(current), "neighbors": [key(item) for item in siblings],
                "top": key(top), "offset": self.tree.visualItemRect(top).top() if top else 0,
                "vertical": self.tree.verticalScrollBar().value(),
                "horizontal": self.tree.horizontalScrollBar().value(),
                "expanded": {key(item) for item in items if item.isExpanded()}}

    def _restore_tree_view(self, view):
        items = {item.data(0, Qt.ItemDataRole.UserRole): item for item in self._tree_items()}
        for key in view["expanded"]:
            if key in items:
                items[key].setExpanded(True)
        current = items.get(view["current"])
        if current is None:
            current = next((items[key] for key in view["neighbors"] if key in items), None)
        if current:
            self.tree.setCurrentItem(current)
        self.tree.doItemsLayout()
        top = items.get(view["top"])
        if top:
            self.tree.scrollToItem(top, QAbstractItemView.ScrollHint.PositionAtTop)
            self.tree.verticalScrollBar().setValue(self.tree.verticalScrollBar().value() - view["offset"])
        else:
            self.tree.verticalScrollBar().setValue(view["vertical"])
        self.tree.horizontalScrollBar().setValue(view["horizontal"])

    def _add_version(self, parent, song, variant_id, label, path):
        available = path.is_file() and (variant_id != "original" or song.get("available", True))
        item = QTreeWidgetItem(parent, [label, t('✓ 可播放') if available else t('⚠ 檔案遺失'), parent.text(2), "", "", ""])
        item.setSizeHint(0, QSize(48, 56))
        item.setSizeHint(6, QSize(48, 56))
        item.setToolTip(2, parent.toolTip(2))
        item.setData(2, STATUS_ICONS_ROLE, parent.data(2, STATUS_ICONS_ROLE))
        item.setIcon(0, cover_icon(self.song_thumbnail(song)))
        item.setData(0, Qt.ItemDataRole.UserRole, (song["id"], variant_id))
        item.setToolTip(0, label)
        if available:
            _, vocal = self._preview_paths(song["id"], variant_id)
            self.tree.setItemWidget(item, 3, self._preview_widget(song["id"], variant_id, bool(vocal)))
            button = self._compact_button(t('加入歌單'), lambda _, sid=song["id"], vid=variant_id: self.add_to_queue(sid, vid), 120)
            self.tree.setItemWidget(item, 4, button)

    def _preview_widget(self, song_id, variant_id, has_vocal):
        row = QWidget()
        controls = QHBoxLayout(row)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(4)
        check = QCheckBox(t('人聲'))
        check.setEnabled(has_vocal)
        check.setToolTip(t('原曲已包含人聲') if variant_id == "original" else t('試聽時混入這個版本對應的人聲'))
        key = (song_id, variant_id)
        check.setChecked(bool(self.preview_vocal_choices.get(key, False) and has_vocal))
        check.toggled.connect(lambda checked, item_key=key: self._preview_vocal_changed(item_key, checked))
        self.preview_checks[key] = check
        button = self._button(t('停止') if self.current_preview_key == key else t('試聽'),
                              lambda _, sid=song_id, vid=variant_id: self.preview_version(sid, vid))
        button.setFixedHeight(32)
        self.preview_buttons.setdefault(key, []).append(button)
        controls.addWidget(button)
        controls.addWidget(check)
        return row

    def _tree_clicked(self, item, column):
        key = item.data(0, Qt.ItemDataRole.UserRole)
        is_group = isinstance(key, tuple) and key[0] == "recordings"
        if (item.parent() is None or is_group) and column not in {3, 4, 5, 6}:
            item.setExpanded(not item.isExpanded())

    def _build_mv_page(self):
        from app.mv_export_widget import MvExportWidget
        layout = QVBoxLayout(self.mv_page)
        row = QHBoxLayout()
        row.addWidget(QLabel(t('歌曲')))
        self.mv_song = QComboBox()
        row.addWidget(self.mv_song, 1)
        layout.addLayout(row)
        self.mv = MvExportWidget(self, '')
        layout.addWidget(self.mv, 1)
        self.mv_song.currentIndexChanged.connect(lambda *_: self.mv.set_song(self.mv_song.currentData() or ''))
        self.centralWidget().currentChanged.connect(
            lambda _: self._refresh_mv_page() if self.centralWidget().currentWidget() is self.mv_page else None)

    def _guitar_tab_changed(self, _index):
        if self.centralWidget().currentWidget() is self.guitar:
            self.guitar.refresh()
        else:
            self.guitar.stop_playback()

    def _refresh_mv_page(self):
        if self.mv.job or self.mv.preparing_depth:
            return
        item = self.tree.currentItem()
        while item is not None and item.parent() is not None:
            item = item.parent()
        selected = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        wanted = selected if isinstance(selected, str) and selected in self.song_map else (self.mv_song.currentData() or '')
        self.mv_song.blockSignals(True)
        self.mv_song.clear()
        for song in self.songs:
            if song.get('available', True):
                label = song['title'] + (f" — {song['artist']}" if song.get('artist') else '')
                self.mv_song.addItem(label, song['id'])
        self.mv_song.setCurrentIndex(max(0, self.mv_song.findData(wanted)))
        self.mv_song.blockSignals(False)
        chosen = self.mv_song.currentData() or ''
        self.mv.song = self.song_map.get(chosen, {})
        if chosen == self.mv.song_id:
            self.mv.refresh()
        else:
            self.mv.set_song(chosen)

    def _context_menu(self, point):
        item = self.tree.itemAt(point)
        if not item:
            return
        self.tree.setCurrentItem(item)
        key = item.data(0, Qt.ItemDataRole.UserRole)
        menu = QMenu(self.tree)
        if isinstance(key, str):
            song_id = key
            assets = menu.addAction(t('編輯歌詞與背景素材'))
            assets.triggered.connect(lambda: self.edit_song_assets(song_id))
            prepare = menu.addAction(t('預處理背景動畫'))
            prepare.triggered.connect(lambda: self.prepare_depth_motion([song_id]))
            cleanup = menu.addAction(t('清理未引用的工作檔…'))
            cleanup.triggered.connect(lambda: self.cleanup_song_jobs(song_id))
            add = menu.addAction(t('加入歌'))
            add.setEnabled(self.version_path(song_id, 'instrumental') is not None)
            add.triggered.connect(lambda: self.add_song_to_queue(song_id))
            preview = menu.addAction(t('試聽原曲'))
            preview.triggered.connect(self.toggle_preview)
            catalog = load_catalog(self.workspace, song_id)
            if not catalog.get("separation"):
                separate = menu.addAction(t('分離人聲'))
                separate.triggered.connect(lambda: self._submit([song_id], "separate"))
            if catalog.get("separation") or catalog.get("variants"):
                menu.addSeparator()
                remove = menu.addAction(t('刪除這首歌的處理結果…'))
                remove.triggered.connect(lambda: self.delete_song_results(song_id))
        elif isinstance(key, tuple) and key[0] == "recording":
            _, song_id, session_id = key
            menu.addAction(t('試聽錄音'), lambda: self.preview_recording(song_id, session_id))
            menu.addAction(t('刪除錄音…'), lambda: self.remove_recording(song_id, session_id))
        elif isinstance(key, tuple) and key[0] == "recordings":
            return
        else:
            song_id, variant_id = key
            menu.addAction(t('預處理背景動畫'), lambda: self.prepare_depth_motion([song_id]))
            preview = menu.addAction(t('試聽這個版本'))
            preview.triggered.connect(self.toggle_preview)
            add = menu.addAction(t('加入唱歌頁'))
            add.triggered.connect(lambda: self.add_to_queue(song_id, variant_id))
            if variant_id not in {"original", "instrumental"}:
                menu.addSeparator()
                remove = menu.addAction(t('刪除這個版本…'))
                remove.triggered.connect(lambda: self.delete_version(song_id, variant_id))
        menu.exec(self.tree.viewport().mapToGlobal(point))

    def cleanup_song_jobs(self, song_id):
        if (self._song_is_processing(song_id) or self.playing_item is not None or self.current_preview_key
                or getattr(self.mv, 'job', None) or getattr(self.mv, 'preparing_depth', False)
                or getattr(self.guitar, 'process', None)):
            QMessageBox.information(self, t('清理工作檔'), t('請先停止播放並等待處理完成。'))
            return
        from app.generated_cleanup import find_unused_jobs, remove_unused_jobs
        try:
            candidates = find_unused_jobs(self.workspace, song_id)
        except (OSError, ValueError, KeyError, TypeError) as error:
            QMessageBox.warning(self, t('清理工作檔'), str(error))
            return
        if not candidates:
            QMessageBox.information(self, t('清理工作檔'), t('沒有找到未引用的工作目錄。'))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(t('清理工作檔'))
        dialog.resize(720, 420)
        layout = QVBoxLayout(dialog)
        summary = QLabel(t('找到 {p0} 個未被目前版本引用的工作目錄，共 {p1:.2f} GiB。請檢查清單後再刪除。',
                           p0=len(candidates), p1=sum(row['bytes'] for row in candidates)/2**30))
        summary.setWordWrap(True)
        layout.addWidget(summary)
        warning = QLabel(t('刪除後無法復原；若曾手動放入檔案，請先檢查清單中的目錄。'))
        warning.setWordWrap(True)
        layout.addWidget(warning)
        details = QPlainTextEdit()
        details.setReadOnly(True)
        details.setPlainText('\n'.join(f"{row['path']}  ({row['bytes']/2**20:.1f} MiB)" for row in candidates))
        layout.addWidget(details)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(t('刪除列出的工作檔'))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            removed = remove_unused_jobs(self.workspace, song_id, [row['path'] for row in candidates])
        except (OSError, ValueError, KeyError, TypeError) as error:
            QMessageBox.warning(self, t('清理工作檔'), str(error))
            return
        QMessageBox.information(self, t('清理工作檔'), t('已刪除 {p0} 個工作目錄。', p0=len(removed)))

    def edit_song_assets(self, song_id):
        from app.lyrics_dialog import LyricsDialog
        try:
            dialog = LyricsDialog(self, song_id)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, t('讀取歌曲素材失敗'), str(error))
            return
        dialog.exec()
        dialog.deleteLater()
        # Image imports are immediate and survive closing/canceling the editor.
        self.refresh_tree()
        self.refresh_queue_labels()
        if self.karaoke_window and self.karaoke_window.isVisible() and self.playing_item:
            item = self.playing_item.data(Qt.ItemDataRole.UserRole)
            if item["song_id"] == song_id:
                self._sync_karaoke_song(item)

    def _open_asset_folder(self, folder):
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder.resolve()))):
                raise OSError(t('無法開啟資料夾'))
        except OSError as error:
            QMessageBox.warning(self, t('開啟素材資料夾失敗'), str(error))

    def _song_is_processing(self, song_id):
        return ((self.active_op and self.active_op["song_id"] == song_id)
                or any(operation["song_id"] == song_id for operation in self.pending_ops)
                or (self.jobs.current and self.jobs.current["song_id"] == song_id)
                or any(job["song_id"] == song_id for job in self.jobs.queue))

    def _release_audio_files(self):
        self.microphone.stop()
        self.record_checkbox.setEnabled(True)
        self.player.stop()
        self.guide_player.stop()
        self.guide_player.setSource(QUrl())
        self.guide_vocal_path = None
        if self.karaoke_window:
            self.karaoke_window.set_guide_available(False)
        self._stop_preview()
        self.player.setSource(QUrl())
        self.preview_player.setSource(QUrl())
        QApplication.processEvents()

    def delete_version(self, song_id, variant_id):
        if self._song_is_processing(song_id):
            QMessageBox.warning(self, t('無法刪除'), t('這首歌正在處理，請等待完成或取消工作'))
            return
        catalog = load_catalog(self.workspace, song_id)
        variant = next((row for row in catalog.get("variants", []) if row["id"] == variant_id), None)
        if not variant:
            return
        if any(row.get("source_id") == variant_id for row in catalog["variants"]):
            QMessageBox.warning(self, t('無法刪除'), t('這個版本仍被其他版本使用，請先刪除衍生版本'))
            return
        if QMessageBox.question(self, t('刪除版本'), t('刪除此生成版本？原曲不會刪除，歌單中的項目會標示為無法使用。')) != QMessageBox.StandardButton.Yes:
            return
        base = (song_dir(self.workspace, song_id) / ("fx_jobs" if variant.get("kind") == "fx" else "style_jobs")).resolve()
        audio = Path(variant["audio_path"]).resolve()
        song_root = song_dir(self.workspace, song_id).resolve()
        if song_root.parent != (self.workspace.resolve() / "songs").resolve() or base.parent != song_root or base not in audio.parents:
            QMessageBox.warning(self, t('無法刪除'), t('版本音檔不在此歌曲的處理資料夾'))
            return
        self._release_audio_files()
        try:
            audio.unlink(missing_ok=True)
            if variant.get("kind") == "fx" and variant.get("vocal_path"):
                vocal = Path(variant["vocal_path"]).resolve()
                if base in vocal.parents:
                    vocal.unlink(missing_ok=True)
            (song_dir(self.workspace, song_id) / "preview" / f"consumer_{variant_id}_with_vocal.wav").unlink(missing_ok=True)
        except OSError as error:
            QMessageBox.warning(self, t('刪除失敗'), str(error))
            return
        catalog["variants"] = [row for row in catalog["variants"] if row["id"] != variant_id]
        save_catalog(self.workspace, song_id, catalog)
        self.refresh_tree()
        self.refresh_queue_labels()

    def delete_song_results(self, song_id):
        if self._song_is_processing(song_id):
            QMessageBox.warning(self, t('無法刪除'), t('這首歌正在處理，請等待完成或取消工作'))
            return
        if QMessageBox.question(self, t('刪除處理結果'), t('刪除此歌曲的分離與生成結果？錄音、歌詞、圖片、原曲和歌單會保留。')) != QMessageBox.StandardButton.Yes:
            return
        songs_root = (self.workspace.resolve() / "songs").resolve()
        target = song_dir(self.workspace, song_id).resolve()
        if (target.parent != songs_root or not (target.name == song_id or target.name.startswith(song_id + '_'))
                or song_id not in self.song_map):
            QMessageBox.warning(self, t('無法刪除'), t('處理資料夾位置不正確'))
            return
        self._release_audio_files()
        try:
            for name in ("separation_jobs", "fx_jobs", "style_jobs", "preview"):
                child = (target / name).resolve()
                if child.parent != target:
                    raise ValueError(t('處理資料夾位置不正確'))
                if child.is_dir():
                    shutil.rmtree(child)
            save_catalog(self.workspace, song_id, {"separation": None, "variants": []})
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, t('刪除失敗'), str(error))
            return
        self.job_state.pop(song_id, None)
        self.failures.pop(song_id, None)
        self.refresh_tree()
        self.refresh_queue_labels()

    def _update_selection(self):
        selected = self.selected_song_ids()
        self.selected_count.setText(t('已勾選 {p0} 首', p0=len(selected)) if selected else t('尚未勾選歌曲'))
        self.select_all.blockSignals(True)
        self.select_all.setCheckState(Qt.CheckState.Unchecked if not selected else
                                     Qt.CheckState.Checked if len(selected) == self.tree.topLevelItemCount() else
                                     Qt.CheckState.PartiallyChecked)
        self.select_all.blockSignals(False)

    def _select_all_songs(self):
        checked = len(self.selected_song_ids()) != self.tree.topLevelItemCount()
        self.tree.blockSignals(True)
        for i in range(self.tree.topLevelItemCount()):
            self.tree.topLevelItem(i).setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self.tree.blockSignals(False)
        self._update_selection()

    def selected_song_ids(self):
        return [self.tree.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)
                for i in range(self.tree.topLevelItemCount())
                if self.tree.topLevelItem(i).checkState(0) == Qt.CheckState.Checked]

    def version_path(self, song_id, variant_id):
        return resolve_item({"song_id": song_id, "variant_id": variant_id, "label": ""}, self.song_map, self.workspace)

    def add_song_to_queue(self, song_id):
        if not self.version_path(song_id, 'instrumental'):
            QMessageBox.warning(self, t('無法加入'), t('請先分離人聲並準備伴奏'))
            return
        self.add_to_queue(song_id, 'instrumental')

    def add_to_queue(self, song_id, variant_id):
        if not self.version_path(song_id, variant_id):
            QMessageBox.warning(self, t('無法加入'), t('這個版本的音檔目前無法使用'))
            return
        song = self.song_map[song_id]
        if variant_id == "original":
            version = t('原曲')
        elif variant_id == "instrumental":
            version = t('純伴奏')
        else:
            catalog = load_catalog(self.workspace, song_id)
            variant = next(v for v in catalog["variants"] if v["id"] == variant_id)
            version = version_label(variant, {item["id"]: item for item in catalog["variants"]})
        label = f"{song['title']} · {version}"
        if song.get("artist"):
            label += f" — {song['artist']}"
        self._append_queue({"song_id": song_id, "variant_id": variant_id, "label": label})

    def queue_display_label(self, item):
        """Translate recognizable generated labels without modifying saved/custom labels."""
        song = self.song_map.get(item['song_id'])
        if not song:
            return item['label']
        variant_id = item['variant_id']
        variants = {}
        if variant_id not in ('original', 'instrumental'):
            variants = {row['id']: row for row in load_catalog(self.workspace, item['song_id']).get('variants', [])}
            if variant_id not in variants:
                return item['label']

        def label(translate):
            version = (translate('原曲') if variant_id == 'original' else translate('純伴奏')
                       if variant_id == 'instrumental' else version_label(variants[variant_id], variants, translate))
            value = f"{song['title']} · {version}"
            return value + (f" — {song['artist']}" if song.get('artist') else '')

        known = [label(lambda source, **values: translate_in(code, source, **values))
                 for _, code in LANGUAGES]
        known.append(label(lambda source, **values: (source if source in PRESETS else
                          translate_in('zh_TW', source, **values))))
        return label(t) if item['label'] in known else item['label']

    def _append_queue(self, item):
        from PySide6.QtWidgets import QListWidgetItem
        row = QListWidgetItem(self.queue_display_label(item))
        song = self.song_map.get(item["song_id"])
        if song:
            row.setIcon(cover_icon(self.song_thumbnail(song)))
        row.setData(Qt.ItemDataRole.UserRole, item)
        self.queue.addItem(row)
        self._set_queue_status(row, item)

    def _variant_indicators(self, catalog):
        variants = catalog.get('variants', [])
        style_count = sum(variant.get('kind') != 'fx' for variant in variants)
        adjusted_count = len(variants) - style_count
        badges, details = [], []
        if style_count:
            badges.append(('style', '#6b559d'))
            details.append(t('風格版本：{p0}', p0=style_count))
        if adjusted_count:
            badges.append(('music', '#6b559d'))
            details.append(t('調整版本：{p0}', p0=adjusted_count))
        return badges, details

    def _lyric_indicators(self, song_id):
        badges, details = [], []
        try:
            text, timeline, state, warning = load_selected(self.workspace, song_id)
            if text.strip():
                if isinstance(timeline, WordTimeline):
                    badges.append(('word_lyrics', '#176da9'))
                    details.append(t('逐字歌詞（使用中）'))
                elif timeline:
                    badges.append(('lyrics_sync', '#176da9'))
                    source = state.get('word_base_source') if state.get('source') == 'word' else state.get('source')
                    details.append(t('LRCLIB 同步') if source == 'lrclib' else t('本機 LRC'))
                else:
                    badges.append(('lyrics', '#176da9'))
                    source = state.get('word_base_source') if state.get('source') == 'word' else state.get('source')
                    details.append(t('下載純文字') if source == 'downloaded' else t('人工純文字'))
            if not isinstance(timeline, WordTimeline) and (assets_dir(self.workspace, song_id)/'word_lyrics.json').is_file():
                badges.append(('word_lyrics', '#8090a0'))
                details.append(t('已有逐字歌詞檔'))
            if warning:
                badges.append(('warning', '#b54c25'))
                details.append(t('⚠ 無法讀取'))
        except (OSError, ValueError, TypeError):
            badges.append(('warning', '#b54c25'))
            details.append(t('⚠ 無法讀取'))
        if has_lrclib(self.workspace, song_id):
            badges.append(('cloud', '#176da9'))
            details.append(t('已下載 LRCLIB'))
        return badges, details

    def _song_queue_status(self, song_id):
        catalog = load_catalog(self.workspace, song_id)
        badges, details = [], []
        if catalog.get('separation'):
            badges.append(('guide', '#168044'))
            details.append(t('有伴奏'))
        lyric_badges, lyric_details = self._lyric_indicators(song_id)
        badges.extend(lyric_badges); details.extend(lyric_details)
        variant_badges, variant_details = self._variant_indicators(catalog)
        badges.extend(variant_badges); details.extend(variant_details)
        depth = getattr(self, '_queue_depth_states', {}).get(song_id)
        if depth in ('complete', 'partial'):
            badges.append(('depth_ready', '#168044' if depth == 'complete' else '#b87500'))
            details.append(t('背景動畫已處理') if depth == 'complete' else t('背景動畫部分已處理'))
        state = self.job_state.get(song_id)
        if state:
            badges.append(('warning', '#b54c25') if '⚠' in state else ('in_progress', '#176da9'))
            details.append(state)
        return badges, details

    def _set_queue_status(self, row, item, status=None):
        song_id = item['song_id']
        if song_id not in self.song_map:
            row.setData(STATUS_ICONS_ROLE, [])
            row.setToolTip('')
            row.setData(Qt.ItemDataRole.AccessibleDescriptionRole, '')
            return
        badges, details = status if status is not None else self._song_queue_status(song_id)
        row.setData(STATUS_ICONS_ROLE, badges)
        row.setToolTip(status_tooltip(details))
        row.setData(Qt.ItemDataRole.AccessibleDescriptionRole, status_tooltip(details))

    def queue_items(self):
        return [self.queue.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.queue.count())]

    def refresh_queue_labels(self):
        statuses = {}
        for i in range(self.queue.count()):
            row = self.queue.item(i)
            item = row.data(Qt.ItemDataRole.UserRole)
            missing = self.version_path(item["song_id"], item["variant_id"]) is None
            row.setText((t('⚠ 無法使用 · ') if missing else "") + self.queue_display_label(item))
            if item["song_id"] in self.song_map:
                row.setIcon(cover_icon(self.song_thumbnail(self.song_map[item["song_id"]])))
                if item['song_id'] not in statuses:
                    statuses[item['song_id']] = self._song_queue_status(item['song_id'])
                self._set_queue_status(row, item, statuses[item['song_id']])
            else:
                self._set_queue_status(row, item)
            if missing:
                badges = list(row.data(STATUS_ICONS_ROLE) or [])
                if not any(badge[0] == 'warning' for badge in badges):
                    badges.append(('warning', '#b54c25'))
                row.setData(STATUS_ICONS_ROLE, badges)
                detail = status_tooltip([t('⚠ 無法使用 · ').strip(' ·')])
                detail += ('\n' + row.toolTip()) if row.toolTip() else ''
                row.setToolTip(detail)
                row.setData(Qt.ItemDataRole.AccessibleDescriptionRole, detail)

    def play_selected(self):
        if not self.queue.count():
            return
        self._start_singing_from(max(self.queue.currentRow(), 0))

    def _start_singing_from(self, start):
        self.stop_playback()
        exclusive = self.settings.get("singing_audio_mode", "exclusive") == "exclusive"
        self.player = self.exclusive_player if exclusive else self.shared_player
        self.microphone.exclusive_player = self.player
        self.exclusive_player.music_gain = self.audio.volume()
        self.exclusive_player.guide_gain = self.guide_audio.volume()
        self.shared_player.music_gain = self.audio.volume()
        self.shared_player.guide_gain = self.guide_audio.volume()
        if self.karaoke_window is None:
            self.karaoke_window = KaraokeWindow(self)
        self.karaoke_window.show()
        self.karaoke_window.raise_()
        # Open capture first; an unsupported monitor format must not stop singing.
        self.microphone.monitor_enabled = False
        self.karaoke_window.set_monitor_checked(False)
        try:
            self.microphone.start(self.microphone_device.currentData(), self.audio_device.currentData())
            enabled = self.audio_preferences['monitor_enabled']
            self.karaoke_window.set_monitor_checked(enabled)
            self.karaoke_window._monitor_changed(enabled)
        except Exception as error:
            QMessageBox.warning(self, t('麥克風無法使用'), str(error))
        self._play_from(start)

    def _navigate_song(self, start):
        if not self.queue.count():
            return
        if start >= self.queue.count() or (self.playing_item is not None and
                self.karaoke_window is not None and self.karaoke_window.isVisible()):
            self._play_from(start)
        else:
            self._start_singing_from(start)

    def _play_from(self, start):
        self.guitar.stop_playback()
        self.microphone.finish_recording()
        self.microphone.resume()
        self._stop_preview()
        self.guide_vocal_path = None
        self.guide_player.stop()
        for index in range(start, self.queue.count()):
            item = self.queue.item(index).data(Qt.ItemDataRole.UserRole)
            path = self.version_path(item["song_id"], item["variant_id"])
            if path:
                self.queue.setCurrentRow(index)
                self.playing_item = self.queue.item(index)
                self.now_playing.setText(t('正在播放  {p0}', p0=self.queue_display_label(item)))
                self.player.setSource(QUrl.fromLocalFile(str(path)))
                self.playing_pref = self._pref_ids(item)
                start_effects = self.saved_effects() or (1., 0)
                if self.player in (self.exclusive_player, self.shared_player):
                    self.player.set_effects(*start_effects)
                    guide = self._preview_paths(item['song_id'], item['variant_id'])[1] if item['variant_id'] != 'original' else None
                    self.player.set_guide(guide)
                    self.player.guide_enabled = bool(guide and self.audio_preferences['guide_enabled'])
                if self.karaoke_window:
                    self.karaoke_window.reset_live_effects(apply=False, settings=start_effects)
                    self.karaoke_window.set_best_state(self.saved_effects(), self.playing_pref is not None)
                try:
                    self.player.play()
                except Exception as error:
                    self.stop_playback()
                    QMessageBox.warning(self, t('唱歌音訊無法使用'), str(error))
                    return
                self.record_checkbox.setEnabled(False)
                if self.record_checkbox.isChecked() and self.microphone.source:
                    try:
                        self.microphone.start_recording(self.workspace, item["song_id"], item["variant_id"], path,
                                                        profile=self.profiles.active)
                    except Exception as error:
                        QMessageBox.warning(self, t('錄音失敗'), str(error))
                if self.karaoke_window and self.karaoke_window.isVisible():
                    self._sync_karaoke_song(item)
                return
        self.player.stop()
        self.guide_player.stop()
        self.guide_vocal_path = None
        if self.karaoke_window:
            self.karaoke_window.set_guide_available(False)
        self.playing_item = None
        self.microphone.stop()
        self.record_checkbox.setEnabled(True)
        self.now_playing.setText(t('歌單已播完，或剩餘歌曲無法使用'))
        if self.karaoke_window and self.karaoke_window.isVisible():
            self.karaoke_window.set_song(t('歌單已播完'), "", [], 0)

    def _background_images(self, song_id, initialize_shared=True):
        song = self.song_map.get(song_id, {})
        mode = self.settings.get('background_mode', 'combined')
        local = image_files(song_images_dir(self.workspace, song_id))
        shared = image_files(shared_images_dir(self.workspace) if initialize_shared else self.workspace / 'shared_images')
        images = shared if mode == 'shared_only' else local + shared if mode == 'combined' else local
        if mode != 'shared_only':
            source = Path(song.get('path', ''))
            if source.is_file():
                stat = source.stat()
                cache_key = (str(source.resolve()), stat.st_size, stat.st_mtime_ns)
                cached = self._background_cover_cache.get(song_id)
                if (cached is None or cached[0] != cache_key or
                        (cached[1] is None and initialize_shared) or
                        (cached[1] is not None and not Path(cached[1]).is_file())):
                    cached = (cache_key, cache_background_cover(song_id, source))
                    self._background_cover_cache[song_id] = cached
                cover = cached[1]
                if cover:
                    images.append(cover)
        return list(dict.fromkeys(images))

    def _sync_karaoke_song(self, item):
        song_id, variant_id = item["song_id"], item["variant_id"]
        song = self.song_map.get(song_id, {})
        timeline, state, reason, playback_speed = None, {}, '', 1.0
        lyrics = ''
        try:
            lyrics, timeline, state, reason = load_selected(self.workspace, song_id)
            if timeline:
                playback_speed = effective_speed(variant_id, load_catalog(self.workspace, song_id).get('variants', []))
        except (OSError, ValueError) as error:
            reason = t('歌詞讀取／時間換算失敗：{p0}', p0=error)
            timeline = None
            reason += t('；暫用純文字估算字幕。')
        if reason:
            self.info.setText(reason)
            QMessageBox.warning(self.karaoke_window, t('歌詞無法同步'), reason)
        images = self._background_images(song_id)
        from app.animation_choices import load_choices
        self.karaoke_window.set_song(self.queue_display_label(item), lyrics, images, self.player.duration(),
            timeline=timeline, playback_speed=playback_speed,
            delay_ms=state.get('offsets', {}).get(variant_id, 0),
            animation_choices=load_choices(self.workspace, song_id))
        key = (song_id, variant_id)
        self.current_activity_key = key
        for pending, task in list(self.activity_tasks.items()):
            if pending != key or timeline:
                task.cancel()
                self.activity_tasks.pop(pending, None)
        guide = self._preview_paths(song_id, variant_id)[1] if variant_id != "original" else None
        self._set_guide_source(guide)
        if timeline:
            return
        vocal = self._karaoke_vocal_path(song_id, variant_id)
        if vocal:
            try:
                stat = vocal.stat()
                cache_key = (str(vocal), stat.st_mtime_ns, stat.st_size)
            except OSError:
                return
            cached = self.activity_cache.get(cache_key)
            if cached:
                self.karaoke_window.set_activity(*cached)
                return
            previous = self.activity_tasks.get(key)
            if previous:
                previous.cancel()
            task = ActivityTask(vocal, song_dir(self.workspace, song_id) / 'assets' / 'vocal_activity', self)
            self.activity_tasks[key] = task
            task.signals.ready.connect(lambda _, edges, voiced, selected=key, cache=cache_key:
                self._activity_ready(selected, cache, edges, voiced))
            task.signals.failed.connect(lambda message, selected=key: self._activity_failed(selected, message))
            task.start()

    def _karaoke_vocal_path(self, song_id, variant_id):
        if variant_id != "original":
            return self._preview_paths(song_id, variant_id)[1]
        separation = load_catalog(self.workspace, song_id).get("separation")
        if not separation:
            return None
        path = Path(separation["manifest"]["stems"]["vocals"])
        return path if path.is_file() else None

    def _activity_ready(self, selected, cache_key, edges, voiced):
        self.activity_tasks.pop(selected, None)
        self.activity_cache[cache_key] = (edges, voiced)
        if self.playing_item and selected == self.current_activity_key and self.karaoke_window and self.karaoke_window.isVisible():
            self.karaoke_window.set_activity(edges, voiced)

    def _activity_failed(self, selected, message):
        self.activity_tasks.pop(selected, None)
        if selected == self.current_activity_key:
            self.info.setText(t('人聲分析未完成，暫用歌曲時間捲動。'))
            self.info.setToolTip(message)

    def closeEvent(self, event):
        if self.runtime_reset is not None:
            QMessageBox.information(self, t('管理安裝'), t('正在清除執行環境，請等待完成。'))
            event.ignore()
            return
        if self.installation_check is not None:
            QMessageBox.information(self, t('安裝完整度'), t('正在檢查安裝，請等待完成。'))
            event.ignore()
            return
        if self.word_lyrics_install_process and self.word_lyrics_install_process.state() != QProcess.ProcessState.NotRunning:
            QMessageBox.information(self, t('管理安裝'), t('逐字歌詞插件安裝中，請等待完成。'))
            event.ignore()
            return
        if self.guitar.process and self.guitar.operation == 'install':
            QMessageBox.information(self, t('管理安裝'), t('吉他插件安裝中，請等待完成。'))
            event.ignore()
            return
        if self.installation_active():
            QMessageBox.information(self, t('管理安裝'), t('安裝管理中，請先關閉安裝視窗。'))
            event.ignore()
            return
        if self.models_dialog is not None and self.models_dialog.worker is not None:
            self.models_dialog.cancel_work()
            event.ignore()
            return
        self._closing = True
        self.mv.dispose()
        self.guitar.dispose()
        self.flush_audio_preferences()
        self._save_last_queue()
        self.lyric_lookup.cancel()
        if self.word_lyrics_task:
            self.word_lyrics_task.cancel()
            self.word_lyrics_task = None
        if self.depth_batch_task:
            self.depth_batch_task.cancel()
            self.depth_batch_task = None
        self.pending_ops.clear()
        self.jobs.cancel()
        for task in list(self.activity_tasks.values()):
            task.cancel()
        self.activity_tasks.clear()
        self.stop_playback()
        self._stop_preview()
        if self.karaoke_window:
            self.karaoke_window.hide()
        super().closeEvent(event)

    def _set_guide_source(self, path):
        self.guide_vocal_path = path
        self.guide_player.stop()
        checkbox = self.karaoke_window.guide_checkbox
        self.karaoke_window.set_guide_available(bool(path))
        if self.player in (self.exclusive_player, self.shared_player):
            try:
                self.player.set_guide(path)
                self.player.guide_enabled = bool(path) and checkbox.isChecked()
            except Exception as error:
                self.karaoke_window.set_guide_available(False)
                QMessageBox.warning(self, t('導唱無法使用'), str(error))
            return
        if not path:
            self.guide_player.setSource(QUrl())
        elif checkbox.isChecked():
            self.set_guide_vocal(True)

    def set_guide_vocal(self, enabled):
        if self.player in (self.exclusive_player, self.shared_player):
            self.player.guide_enabled = bool(enabled and self.guide_vocal_path)
            return
        if not enabled or not self.guide_vocal_path:
            self.guide_player.stop()
            return
        self.guide_player.setSource(QUrl.fromLocalFile(str(self.guide_vocal_path)))
        self.guide_player.setPosition(self.player.position())
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.guide_player.play()

    def _sync_guide_position(self, position):
        if (self.guide_vocal_path and self.karaoke_window and self.karaoke_window.guide_checkbox.isChecked()
                and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
                and abs(self.guide_player.position() - position) > 250):
            self.guide_player.setPosition(position)

    def _sync_guide_state(self, state):
        if not self.guide_vocal_path or not self.karaoke_window or not self.karaoke_window.guide_checkbox.isChecked():
            return
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self.guide_player.play()
            self._sync_guide_position(self.player.position())
        elif state == QMediaPlayer.PlaybackState.PausedState:
            self.guide_player.pause()
        else:
            self.guide_player.stop()

    def _guide_media_status(self, status):
        if (status == QMediaPlayer.MediaStatus.LoadedMedia and self.guide_vocal_path
                and self.karaoke_window and self.karaoke_window.guide_checkbox.isChecked()):
            self.guide_player.setPosition(self.player.position())

    def _media_status(self, status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            self.next_song()

    def _media_error(self, error, message):
        if error != QMediaPlayer.Error.NoError:
            self.now_playing.setText(t('播放失敗：{p0}，跳至下一首', p0=message))
            self.next_song()

    def _exclusive_error(self, error, message):
        self.stop_playback()
        QMessageBox.warning(self, t('唱歌音訊中斷'), message)

    def previous_song(self):
        if self.queue.count():
            row = self.queue.row(self.playing_item) if self.playing_item else self.queue.currentRow()
            self._navigate_song(max(0, row - 1))

    def next_song(self):
        row = self.queue.row(self.playing_item) if self.playing_item else self.queue.currentRow()
        self._navigate_song(row + 1)

    def toggle_pause(self):
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
            self.microphone.pause()
        elif self.player.source().isValid():
            self.player.play()
            self.microphone.resume()
        else:
            self.play_selected()

    def stop_playback(self):
        self.player.stop()
        self.guide_player.stop()
        self.microphone.stop()
        self.playing_item = None
        self.record_checkbox.setEnabled(True)
        self.now_playing.setText(t('已停止播放'))

    def _pref_ids(self, item):
        song = self.song_map.get(item["song_id"])
        try:
            ckey = content_key(Path(song["path"]))
        except (OSError, TypeError, KeyError):
            return None
        variants = load_catalog(self.workspace, item["song_id"]).get("variants", [])
        return ckey, variant_key(item["variant_id"], variants), song.get("title", "")

    def saved_effects(self):
        """This profile's best (speed, key) for the playing version, or None."""
        if self.playing_item is None or not self.playing_pref:
            return None
        return self.profiles.best_for(*self.playing_pref[:2])

    def save_best_effects(self, speed, key):
        self._update_best(lambda ckey, vkey, title: self.profiles.save_best(ckey, vkey, title, speed, key))

    def clear_best_effects(self):
        self._update_best(lambda ckey, vkey, title: self.profiles.clear_best(ckey, vkey))

    def _update_best(self, change):
        if self.playing_item is None or not self.playing_pref:
            return
        try:
            change(*self.playing_pref)
        except OSError as error:
            QMessageBox.warning(self, t('無法保存最佳設定'), str(error))
        self.karaoke_window.set_best_state(self.saved_effects(), True)

    def set_live_effects(self, tempo, key):
        self.player.set_effects(tempo, key) if self.player in (self.exclusive_player, self.shared_player) else None

    def _record_choice_changed(self, checked):
        self.record_checkbox.setText(t('播放時錄音') if checked else t('整首錄音'))
        self.record_checkbox.setIcon(icon("record_ready" if checked else "record", "#b74754"))
        self.record_checkbox.setAccessibleName(t('整首錄音：開') if checked else t('整首錄音：關'))
        if self.karaoke_window:
            self.karaoke_window._update_controls_state()

    def remove_queue_item(self):
        row = self.queue.currentRow()
        if row < 0:
            return
        if self.queue.item(row) is self.playing_item:
            self.stop_playback()
            self.player.stop()
            self.guide_player.stop()
            self.guide_vocal_path = None
            if self.karaoke_window:
                self.karaoke_window.set_guide_available(False)
            self.playing_item = None
        self.queue.takeItem(row)
        self.now_playing.setText(t('已從歌單移除；音檔仍保留'))

    def save_queue(self):
        path, _ = QFileDialog.getSaveFileName(self, t('儲存歌單'), str(ROOT / t('歌單1.txt')), t('歌單文字檔 (*.txt)'))
        if path:
            try:
                save_playlist(Path(path), self.queue_items())
                self.now_playing.setText(t('歌單已儲存：{p0}', p0=path))
            except Exception as error:
                QMessageBox.warning(self, t('儲存失敗'), str(error))

    def _save_last_queue(self):
        try:
            save_playlist(self.profiles.path("last_playlist.json"), self.queue_items())
        except Exception as error:
            QMessageBox.warning(self, t('無法保存上次歌單'), str(error))

    def _restore_last_queue(self):
        path = self.profiles.path("last_playlist.json")
        if not path.is_file():
            return
        try:
            items = load_playlist(path)
            for item in items:
                self._append_queue(item)
            self.refresh_queue_labels()
            self.now_playing.setText(t('已還原上次歌單：{p0} 首', p0=len(items)))
        except Exception as error:
            QTimer.singleShot(0, lambda detail=str(error): QMessageBox.warning(self, t('上次歌單無法還原'), detail))

    def load_queue(self):
        path, _ = QFileDialog.getOpenFileName(self, t('載入歌單'), str(ROOT), t('歌單文字檔 (*.txt)'))
        if not path:
            return
        try:
            items = load_playlist(Path(path))
            self.stop_playback()
            self.player.stop()
            self.guide_player.stop()
            self.guide_vocal_path = None
            if self.karaoke_window:
                self.karaoke_window.set_guide_available(False)
            self.playing_item = None
            self.queue.clear()
            for item in items:
                self._append_queue(item)
            self.refresh_queue_labels()
            missing = sum(self.version_path(item["song_id"], item["variant_id"]) is None for item in items)
            self.now_playing.setText(t('已載入 {p0} 首；{p1} 首目前無法使用', p0=len(items), p1=missing))
            if missing:
                QMessageBox.information(self, t('歌單已載入'), t('{p0} 個項目找不到音檔，已保留在歌單中並標記。播放時會跳過。', p0=missing))
        except Exception as error:
            QMessageBox.warning(self, t('載入失敗'), str(error))

    def toggle_preview(self):
        item = self.tree.currentItem()
        key = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if isinstance(key, str):
            key = (key, "original")
        if isinstance(key, tuple) and key[0] == "recording":
            self.preview_recording(key[1], key[2])
        elif isinstance(key, tuple) and key[0] != "recordings":
            self.preview_version(*key)

    def preview_version(self, song_id, variant_id):
        self.guitar.stop_playback()
        key = (song_id, variant_id)
        if self.current_preview_key == key:
            self._stop_preview()
            return
        self._stop_preview()
        backing, vocal = self._preview_paths(song_id, variant_id)
        if not backing:
            self.process_status.setText(t('音檔目前無法試聽'))
            return
        self.stop_playback()
        self._apply_output_device()
        if vocal:
            try:
                self.stem_preview.start(backing, vocal, self.preview_backing_volume.value() / 100,
                                        self.preview_vocal_volume.value() / 100,
                                        self.preview_vocal_choices.get(key, False))
            except Exception as error:
                self.process_status.setText(t('試聽失敗：{p0}', p0=error))
                return
            self.current_preview_key = key
            self._preview_started(key, self.stem_preview.duration_ms)
        else:
            self._play_preview(backing, key)

    def _preview_paths(self, song_id, variant_id):
        backing = self.version_path(song_id, variant_id)
        if not backing or variant_id == "original":
            return backing, None
        catalog = load_catalog(self.workspace, song_id)
        if variant_id == "instrumental":
            separation = catalog.get("separation")
            vocal_path = separation["manifest"]["stems"].get("vocals") if separation else None
        else:
            variant = next((item for item in catalog.get("variants", []) if item["id"] == variant_id), None)
            vocal_path = variant.get("vocal_path") if variant else None
        vocal = Path(vocal_path) if vocal_path else None
        return backing, vocal if vocal and vocal.is_file() else None

    def _play_preview(self, path, key):
        self.current_preview_key = key
        self.preview_player.setSource(QUrl.fromLocalFile(str(path)))
        self.preview_player.play()
        self._preview_started(key, 0)

    def _preview_started(self, key, duration):
        song = self.song_map.get(key[0], {})
        self.preview_title.setText(t('{p0} · {p1}', p0=song.get('title', t('歌曲')), p1=key[1] if key[1] != 'original' else t('原曲')))
        self.preview_seek.setEnabled(duration > 0)
        self.preview_seek.setRange(0, duration)
        self.preview_total.setText(self._time_label(duration))
        for button in self.preview_buttons.get(key, []):
            button.setText(t('停止'))
        self.preview_timer.start()

    def _stop_preview(self):
        old_key = self.current_preview_key
        self.current_preview_key = None
        self.preview_timer.stop()
        self.preview_player.stop()
        self.record_backing_player.stop()
        self.record_preview = None
        self.stem_preview.stop()
        for button in self.preview_buttons.get(old_key, []):
            button.setText(t('試聽'))
        self.preview_title.setText(t('尚未試聽'))
        self.preview_seek.setEnabled(False)
        self.preview_seek.setRange(0, 0)
        self.preview_elapsed.setText("0:00")
        self.preview_total.setText("0:00")

    @staticmethod
    def _time_label(milliseconds):
        seconds = max(0, milliseconds // 1000)
        return f"{seconds // 60}:{seconds % 60:02d}"

    def _preview_gain(self, channel, value):
        if channel == "backing":
            self.record_backing_audio.setVolume(value / 100)
            if self.stem_preview.stream:
                self.stem_preview.stream.backing_gain = value / 100
            else:
                self.preview_audio.setVolume(value / 100)
        elif self.stem_preview.stream:
            self.stem_preview.stream.vocal_gain = value / 100
        elif self.record_preview:
            self.preview_audio.setVolume(value / 100)

    def _preview_vocal_changed(self, key, checked):
        self.preview_vocal_choices[key] = checked
        if key == self.current_preview_key and self.stem_preview.stream:
            self.stem_preview.stream.vocal_enabled = checked

    def _update_preview_progress(self):
        if not self.current_preview_key or self.preview_seek.isSliderDown():
            return
        if self.stem_preview.stream:
            duration = self.stem_preview.duration_ms
            position = self.stem_preview.position_ms
            if position >= duration and duration:
                self._stop_preview()
                return
        else:
            duration = self.preview_player.duration()
            position = self.preview_player.position()
            if self.record_preview:
                self._sync_record_backing()
        self.preview_seek.setEnabled(duration > 0 and (bool(self.stem_preview.stream) or self.preview_player.isSeekable()))
        self.preview_seek.setRange(0, duration)
        self.preview_seek.setValue(position)
        self.preview_elapsed.setText(self._time_label(position))
        self.preview_total.setText(self._time_label(duration))

    def _preview_drag_end(self):
        position = self.preview_seek.value()
        if position >= self.preview_seek.maximum():
            self._stop_preview()
            return
        if self.stem_preview.stream:
            try:
                self.stem_preview.seek(position)
            except Exception as error:
                self.process_status.setText(t('跳轉失敗：{p0}', p0=error))
                self._stop_preview()
                return
        else:
            self.preview_player.setPosition(position)
            if self.record_preview:
                self._sync_record_backing(force=True)
        self._update_preview_progress()

    def preview_recording(self, song_id, session_id):
        row = next((entry for entry in load_recordings(self.workspace, song_id, self.profiles.active)
                    if entry["session_id"] == session_id), None)
        if not row:
            QMessageBox.warning(self, t('試聽失敗'), t('錄音檔案不存在'))
            return
        key = ("recording", song_id, session_id)
        if self.current_preview_key == key:
            self._stop_preview()
            return
        self._stop_preview()
        self.stop_playback()
        self._apply_output_device()
        self.record_preview = row
        backing = self._recorded_backing(row)
        self.record_preview_check.setEnabled(bool(backing))
        if not backing:
            self.record_preview_check.setChecked(False)
        self.record_offset.setValue(0)
        self.current_preview_key = key
        self.preview_player.setSource(QUrl.fromLocalFile(row["audio_path"]))
        self.preview_player.play()
        self.preview_title.setText(t('{p0} · 錄音', p0=self.song_map.get(song_id, {}).get('title', t('歌曲'))))
        self.preview_timer.start()
        if backing and self.record_preview_check.isChecked():
            self.record_backing_player.setSource(QUrl.fromLocalFile(str(backing)))
            self.record_backing_player.play()
            self._sync_record_backing(force=True)

    def _record_backing_ready(self, status):
        if self.record_preview and status == QMediaPlayer.MediaStatus.LoadedMedia:
            self._sync_record_backing(force=True)

    def _record_preview_option_changed(self, *_):
        if not self.record_preview:
            return
        if not self.record_preview_check.isChecked():
            self.record_backing_player.stop()
            return
        backing = self._recorded_backing(self.record_preview)
        if backing:
            if self.record_backing_player.source().toLocalFile() != str(backing):
                self.record_backing_player.setSource(QUrl.fromLocalFile(str(backing)))
            self.record_backing_player.play()
            self._sync_record_backing(force=True)

    def _sync_record_backing(self, force=False):
        if not self.record_preview or not self.record_preview_check.isChecked():
            return
        target = max(0, self.preview_player.position() + self.record_offset.value()
                     + (0 if self.record_preview.get('played_backing_path') else
                        int(self.record_preview.get("playback_start_offset_ms", 0))))
        if force or abs(self.record_backing_player.position() - target) > 250:
            self.record_backing_player.setPosition(target)
        state = self.preview_player.playbackState()
        if state == QMediaPlayer.PlaybackState.PausedState:
            self.record_backing_player.pause()
        elif state == QMediaPlayer.PlaybackState.PlayingState and self.record_backing_player.playbackState() != state:
            self.record_backing_player.play()

    def _recorded_backing(self, recording):
        played = recording.get('played_backing_path')
        if played and Path(played).is_file():
            return Path(played)
        if recording.get('played_backing') == 'played_backing.wav':
            # A missing transformed snapshot cannot be replaced by the original
            # backing without changing its tempo/key and breaking alignment.
            return None
        return self.version_path(recording['song_id'], recording.get('variant_id', 'original'))

    def remove_recording(self, song_id, session_id):
        if QMessageBox.question(self, t('刪除錄音'), t('確定刪除這次錄音？')) != QMessageBox.StandardButton.Yes:
            return
        self._stop_preview()
        try:
            delete_recording(self.workspace, song_id, session_id)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, t('刪除失敗'), str(error))
            return
        self.refresh_tree()

    def _preview_media_status(self, status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia and self.current_preview_key and not self.stem_preview.stream:
            self._stop_preview()

    def _preview_error(self, error, message):
        if error != QMediaPlayer.Error.NoError and self.current_preview_key and not self.stem_preview.stream:
            self.process_status.setText(t('試聽失敗：{p0}', p0=message))
            self._stop_preview()

    def runtime(self, key):
        return resolve_runtime(self.settings, key)

    def worker_env(self):
        return resolve_worker_env(self.settings)

    def _selected_for_batch(self):
        ids = [song_id for song_id in self.selected_song_ids() if self.song_map.get(song_id, {}).get("available", True)]
        if not ids:
            QMessageBox.information(self, t('先勾選歌曲'), t('請在歌曲列表左側勾選要處理的歌曲'))
        return ids

    def _request(self):
        name = self.style.currentData()
        caption = self.custom_style.text().strip() if name == 'custom' else PRESETS[name]
        if not caption:
            QMessageBox.warning(self, t('風格'), t('請輸入自訂風格描述'))
            return None
        fixed_strength, fixed_noise, strengths, noises = LEVELS[self.level_text()]
        return {"speed": self.speed.value(), "semitones": self.key.value(), "caption": caption,
                "style_label": '自訂風格' if name == 'custom' else name,
                "tag": "custom" if name == 'custom' else name,
                "fixed_strength": fixed_strength, "fixed_noise": fixed_noise,
                "strengths": strengths, "noises": noises, "count": 2}

    def _load_version_options(self):
        options = self.settings.get("version_options", {})
        self.speed.setValue(float(options.get("speed", 1)))
        self.key.setValue(int(options.get("semitones", 0)))
        name = options.get('style', 'City Pop')
        if name == '自訂…':
            name = 'custom'
        self.style.setCurrentIndex(max(0, self.style.findData(name)))
        self.custom_style.setText(options.get("custom", ""))
        self.level.setValue(int(options.get("level", 1)))

    def _remember_version_options(self):
        self.settings["version_options"] = {"speed": self.speed.value(), "semitones": self.key.value(),
                                           "style": self.style.currentData(), "custom": self.custom_style.text(),
                                           "level": self.level.value()}
        save_settings(self.settings)

    def open_version_dialog(self, ids):
        if not ids:
            return
        self.version_targets = list(ids)
        label = self.song_map.get(ids[0], {}).get("title", t('歌曲')) if len(ids) == 1 else t('{p0} 首勾選歌曲', p0=len(ids))
        self.version_targets_label.setText(t('為 {p0} 製作新版本 · 風格每首產生 2 個版本', p0=label))
        self.version_dialog.exec()

    def _submit_version_dialog(self, mode):
        if mode == "fx":
            request = {"speed": self.speed.value(), "semitones": self.key.value()}
            if request["speed"] == 1 and request["semitones"] == 0:
                QMessageBox.information(self.version_dialog, t('沒有變更'), t('請先調整速度或 Key'))
                return
        else:
            request = self._request()
            if request is None:
                return
        self._submit(self.version_targets, mode, request)
        self.version_dialog.accept()

    def batch_lyrics(self):
        self._submit(self._selected_for_batch(), "lyrics")

    def batch_word_lyrics(self):
        self.queue_word_lyrics(self._selected_for_batch())

    def batch_regenerate_word_lyrics(self):
        ids = self._selected_for_batch()
        if not ids:
            return
        if QMessageBox.question(self, t('批次重新產生逐字歌詞'),
                t('將重新產生所選歌曲的逐字歌詞，成功後取代舊結果；失敗時保留原結果。繼續嗎？')) != QMessageBox.StandardButton.Yes:
            return
        self.queue_word_lyrics(ids, replace_existing=True)

    def _update_word_lyrics_color_button(self, *_):
        self.word_lyrics_color_button.setText(t('逐字高亮顏色：{p0}', p0=self.word_lyrics_color_value.upper()))
        self.word_lyrics_color_button.setToolTip(t('啟用來源分色時，會優先使用模型與推測各自的顏色。'))
        color = QColor(self.word_lyrics_color_value)
        foreground = '#172235' if color.lightness() > 145 else '#ffffff'
        self.word_lyrics_color_button.setStyleSheet(f'background-color: {self.word_lyrics_color_value}; color: {foreground};')

    def choose_word_lyrics_color(self):
        color = QColorDialog.getColor(QColor(self.word_lyrics_color_value), self, t('選擇逐字高亮顏色'))
        if color.isValid():
            self.word_lyrics_color_value = color.name()
            self._update_word_lyrics_color_button()

    def reset_word_lyrics_color(self):
        from app.plugins.word_lyrics.colors import DEFAULT_WORD_HIGHLIGHT_COLOR
        self.word_lyrics_color_value = DEFAULT_WORD_HIGHLIGHT_COLOR
        self._update_word_lyrics_color_button()

    def queue_word_lyrics(self, ids, replace_existing=False):
        if not self.settings.get('word_lyrics_enabled', False):
            QMessageBox.information(self, t('逐字歌詞'), t('請先在設定啟用並安裝逐字歌詞插件。'))
            return
        from app.plugins.word_lyrics.task import runtime_paths
        python, marker, model = runtime_paths()
        if not python.is_file() or not marker.is_file() or not (model/'config.json').is_file():
            QMessageBox.information(self, t('逐字歌詞'), t('請先在設定安裝逐字歌詞插件。'))
            return
        self._submit(ids, 'word_lyrics', {'language':self.settings.get('word_lyrics_language', 'auto'), 'replace_existing':bool(replace_existing)})

    def install_word_lyrics(self):
        if self.word_lyrics_install_process or self.word_lyrics_task:
            QMessageBox.information(self, t('逐字歌詞'), t('請等待逐字歌詞目前的工作完成。'))
            return
        process = QProcess(self)
        self.word_lyrics_install_process = process
        self.word_lyrics_install_log = ''
        process.setWorkingDirectory(str(ROOT))
        from PySide6.QtCore import QProcessEnvironment
        env = QProcessEnvironment.systemEnvironment()
        env.insert('PYTHONUTF8', '1')
        env.insert('PYTHONIOENCODING', 'utf-8')
        process.setProcessEnvironment(env)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        def read():
            self.word_lyrics_install_log = (self.word_lyrics_install_log + bytes(process.readAllStandardOutput()).decode('utf-8', errors='replace'))[-12000:]
        def done(code, _status):
            if self.word_lyrics_install_process is not process:
                return
            read()
            self.word_lyrics_install_process = None
            self.word_lyrics_install_status.setText(t('逐字歌詞插件已安裝。') if code == 0 else t('逐字歌詞插件安裝失敗，請查看詳細資訊。'))
            if code != 0:
                QMessageBox.warning(self, t('安裝失敗'), self.word_lyrics_install_log[-2000:] or t('無法啟動安裝程式'))
            process.deleteLater()
        def failed(error):
            if error == QProcess.ProcessError.FailedToStart:
                self.word_lyrics_install_log = process.errorString()
                done(1, None)
        process.readyReadStandardOutput.connect(read)
        process.finished.connect(done)
        process.errorOccurred.connect(failed)
        self.word_lyrics_install_status.setText(t('正在安裝逐字歌詞插件與下載模型，可能需要數分鐘。'))
        process.start(sys.executable, [str(ROOT/'workers/word_lyrics_install.py')])

    def batch_depth_motion(self):
        self.prepare_depth_motion(self._selected_for_batch())

    def prepare_depth_motion(self, ids):
        if self.playing_item is not None:
            QMessageBox.information(self, t('預處理背景動畫'), t('請先停止播放，再預處理背景圖片。'))
            return
        self._submit(ids, 'depth')

    def _start_depth_preprocess(self, song_id):
        try:
            self.depth_batch_images = self._background_images(song_id)
        except (OSError, ValueError) as error:
            self._finish_operation(False, str(error), show_error=False)
            return
        self.depth_batch_errors = []
        self.depth_batch_warnings = []
        self.depth_batch_total = len(self.depth_batch_images)
        self.depth_batch_settings = dict(self.settings)
        from app.animation_choices import load_choices
        self.depth_batch_choices = load_choices(self.workspace, song_id)
        if not self.depth_batch_images:
            self._finish_operation(True, t('沒有背景圖片，已跳過'), outcome='skipped')
            return
        self.job_state[song_id] = t('◷ 正在預處理背景動畫')
        self.refresh_tree()
        self._next_depth_preprocess()

    def _next_depth_preprocess(self):
        if self._closing or not self.active_op or self.active_op['mode'] != 'depth' or self.depth_batch_task:
            return
        if not self.depth_batch_images:
            errors = len(self.depth_batch_errors)
            done = self.depth_batch_total - errors
            detail = t('背景圖片完成 {p0}／{p1}，失敗 {p2}', p0=done, p1=self.depth_batch_total, p2=errors)
            if errors:
                detail += '\n' + '\n'.join(self.depth_batch_errors)
            if self.depth_batch_warnings:
                detail += '\n' + t('部分圖片使用深度回退：') + '\n' + '\n'.join(self.depth_batch_warnings)
            self._finish_operation(not errors, detail, show_error=False)
            return
        image = self.depth_batch_images.pop(0)
        index = self.depth_batch_total - len(self.depth_batch_images)
        self.work_stage = t('預處理背景圖片 {p0}／{p1}', p0=index, p1=self.depth_batch_total)
        self.work_candidate = image.name
        self._update_work_summary()
        from app.animation_choices import image_mode, image_settings_for
        settings = image_settings_for(self.depth_batch_settings, image_mode(self.depth_batch_choices, image))
        task = DepthMotionTask(image, self.runtime('acestep_python'),
                               ROOT / 'models/depth/Depth-Anything-V2-Small-hf', self, settings=settings)
        self.depth_batch_task = task
        task.ready.connect(lambda path, result: self._depth_preprocess_finished(Path(path), result=result))
        task.failed.connect(lambda error, image=image: self._depth_preprocess_finished(image, error))
        task.start()

    def _depth_preprocess_finished(self, image=None, error=None, result=None):
        if self._closing or not self.active_op or self.active_op['mode'] != 'depth':
            return
        self.depth_batch_task = None
        if error is not None:
            self.depth_batch_errors.append(f'{image.name}: {error}')
        elif self.karaoke_window is not None:
            self.karaoke_window._depth_failed.clear()
            # A new model or command-line preprocessing can replace an existing
            # cache entry without changing the source image's mtime.
            if image is not None:
                key = str(Path(image).resolve())
                self.karaoke_window._depth_results = {
                    k: v for k, v in self.karaoke_window._depth_results.items() if k[0] != key}
        if result and image is not None:
            if result.get('character_error'):
                self.depth_batch_warnings.append(f"{image.name}: {result['character_error']}")
            elif result.get('character_status') == 'models_missing':
                self.depth_batch_warnings.append(f"{image.name}: " + t('人物背景動畫模型尚未準備'))
        QTimer.singleShot(0, self._next_depth_preprocess)

    def _lyrics_status(self, detail):
        if self.active_op and self.active_op["mode"] == "lyrics":
            self.work_stage = detail
            self._update_work_summary()

    def _lyrics_status_word(self, detail):
        if self.active_op and self.active_op['mode'] == 'word_lyrics':
            self.work_stage = detail
            self._update_work_summary()

    def _word_lyrics_finished(self, song_id, ok, detail):
        self.word_lyrics_task = None
        self.word_lyrics_updated.emit(song_id, ok, detail)
        if self._closing or not self.active_op or self.active_op.get('song_id') != song_id or self.active_op['mode'] != 'word_lyrics':
            return
        if ok and self.playing_item and self.playing_item.get('song_id') == song_id and self.karaoke_window:
            self._sync_karaoke_song(self.playing_item)
        self._finish_operation(ok, t(detail), show_error=False)

    def _lyrics_finished(self, outcome, detail):
        if not self.active_op or self.active_op["mode"] != "lyrics":
            return
        self._finish_operation(outcome == "success", detail, show_error=False, outcome=outcome)

    def _update_work_summary(self):
        op = self.active_op
        batch = self.batches.get(op.get("batch_id") if op else self.last_batch)
        self.cancel_work.setEnabled(bool(op or self.pending_ops))
        if not batch:
            return
        counts = batch["counts"]
        completed = sum(counts.values())
        total = batch["total"]
        totals = (t('完成 {p0} · 失敗 {p1} · 跳過 {p2} · 查無 {p3} · 需確認 {p4}', p0=counts.get('success', 0), p1=counts.get('failed', 0), p2=counts.get('skipped', 0), p3=counts.get('not_found', 0), p4=counts.get('review', 0)))
        if op:
            title = self.song_map.get(op["song_id"], {}).get("title", t('歌曲'))
            elapsed = round(time.monotonic() - self.work_started) if self.work_started else 0
            self.process_status.setText(t('第 {p0}／{p1} 首 · {p2} · {p3} {p4} {p5} · 已用 {p6}:{p7:02d} · 等待 {p8} · {p9}', p0=min(completed + 1, total), p1=total, p2=title, p3=self.work_stage, p4=self.work_device, p5=self.work_candidate, p6=elapsed // 60, p7=elapsed % 60, p8=len(self.pending_ops), p9=totals))
            self.progress.setRange(0, 0)
        else:
            if not self.pending_ops:
                all_counts = {}
                for entry in self.batches.values():
                    for name, value in entry["counts"].items():
                        all_counts[name] = all_counts.get(name, 0) + value
                total = sum(entry["total"] for entry in self.batches.values())
                completed = sum(all_counts.values())
                totals = (t('完成 {p0} · 失敗 {p1} · 跳過 {p2} · 查無 {p3} · 需確認 {p4}', p0=all_counts.get('success', 0), p1=all_counts.get('failed', 0), p2=all_counts.get('skipped', 0), p3=all_counts.get('not_found', 0), p4=all_counts.get('review', 0)))
            self.progress.setRange(0, max(1, total))
            self.progress.setValue(completed)
            self.process_status.setText(t('{p0} · {p1} 首工作 · {p2}', p0=t('等待下一首') if self.pending_ops else t('批次結束'), p1=total, p2=totals))
            self.process_status.setToolTip("\n".join(detail for entry in self.batches.values() for detail in entry["details"]))

    def _submit(self, ids, mode, request=None):
        if self.installation_active():
            QMessageBox.information(self, t('管理安裝'), t('安裝管理中，請先關閉安裝視窗。'))
            return
        if not ids:
            return
        from app.model_store import ModelStore
        if self.models_dialog is not None and self.models_dialog.worker is not None:
            QMessageBox.information(self, t('模型與元件管理'), t('模型準備中，請等待完成。'))
            return
        groups = ['separation'] if mode == 'separate' else ['styling'] if mode == 'style' else ['depth'] if mode == 'depth' else []
        if mode == 'style' and any(not load_catalog(self.workspace, sid).get('separation') for sid in ids):
            groups.append('separation')
        if any(not ModelStore(self.settings).ready(group) for group in groups):
            self.open_models()
            if mode == 'depth' and self.models_dialog is not None:
                self.models_dialog.separation.setChecked(False)
                self.models_dialog.styling.setChecked(False)
                self.models_dialog.depth.setChecked(True)
            return
        if mode in {"separate", "style"} and not self.runtime("roformer_python"):
            QMessageBox.warning(self, t('無法處理'), t('執行元件缺失，請從「設定 → 管理安裝」準備所需元件'))
            return
        if mode in {"style", "fx", "depth"} and not self.runtime("acestep_python"):
            QMessageBox.warning(self, t('無法處理'), t('執行元件缺失，請從「設定 → 管理安裝」準備所需元件'))
            return
        batch_id = uuid.uuid4().hex
        batch = {"total": len(set(ids)), "counts": {}, "details": []}
        self.batches[batch_id] = batch
        self.last_batch = batch_id
        busy = {(op["song_id"], op["mode"]) for op in self.pending_ops}
        if self.active_op:
            busy.add((self.active_op["song_id"], self.active_op["mode"]))
        accepted = []
        for sid in dict.fromkeys(ids):
            if (sid, mode) in busy:
                batch["counts"]["skipped"] = batch["counts"].get("skipped", 0) + 1
                batch["details"].append(t('{p0}：同類工作已在佇列，跳過', p0=self.song_map.get(sid, {}).get('title', sid)))
                continue
            accepted.append(sid)
            self.pending_ops.append({"song_id": sid, "mode": mode, "request": dict(request or {}), "batch_id": batch_id})
        for sid in accepted:
            if self.active_op and self.active_op["song_id"] == sid:
                continue
            self.job_state[sid] = t('◷ 等待處理')
        if not accepted:
            self.info.setText(t('選取的歌曲已有同類工作，已跳過重複排入。'))
        self.refresh_tree()
        self.process_status.setText(t('已排入 {p0} 首歌曲', p0=len(ids)))
        self._start_next_operation()
        self._update_work_summary()

    def batch_separate(self):
        self._submit(self._selected_for_batch(), "separate")

    def retry_failed(self):
        ids = self.selected_song_ids()
        retries = [self.failures.pop(sid) for sid in ids if sid in self.failures]
        if not retries:
            QMessageBox.information(self, t('沒有失敗項'), t('請勾選顯示失敗狀態的歌曲'))
            return
        for operation in retries:
            self._submit([operation["song_id"]], operation["mode"], operation["request"])

    def cancel_batch(self):
        for operation in self.pending_ops:
            batch = self.batches.get(operation.get("batch_id"))
            if batch:
                batch["counts"]["skipped"] = batch["counts"].get("skipped", 0) + 1
                batch["details"].append(t('{p0}：等待工作已取消', p0=self.song_map.get(operation['song_id'], {}).get('title', '')))
            if operation["song_id"] != (self.active_op or {}).get("song_id"):
                self.job_state.pop(operation["song_id"], None)
        self.pending_ops.clear()
        if self.active_op and self.active_op['mode'] == 'word_lyrics':
            task, self.word_lyrics_task = self.word_lyrics_task, None
            if task: task.cancel()
            if self.active_op: self._finish_operation(False, t('已取消'), show_error=False)
        elif self.active_op and self.active_op["mode"] == "lyrics":
            self.lyric_lookup.cancel()
            self._finish_operation(False, t('已取消'), show_error=False)
        elif self.active_op and self.active_op['mode'] == 'depth':
            if self.depth_batch_task:
                self.depth_batch_task.cancel()
                self.depth_batch_task = None
            self.depth_batch_images.clear()
            self._finish_operation(False, t('已取消'), show_error=False)
        else:
            self.jobs.cancel()
        self.process_status.setText(t('已取消目前與等待中的處理'))
        self.refresh_tree()
        self._update_work_summary()

    def _start_next_operation(self):
        if self._closing or self.active_op or not self.pending_ops:
            return
        self.active_op = self.pending_ops.pop(0)
        self.work_started = time.monotonic()
        self.work_stage, self.work_device, self.work_candidate = t('準備處理'), "", ""
        song_id = self.active_op["song_id"]
        song = self.song_map.get(song_id)
        if not song or not song.get("available", True) or not Path(song["path"]).is_file():
            self._finish_operation(True, t('來源音檔無法使用，已跳過'), outcome="skipped")
            return
        catalog = load_catalog(self.workspace, song_id)
        if self.active_op["mode"] == "word_lyrics":
            from app.plugins.word_lyrics.assets import detect_language, inputs, WORD_JSON, WORD_LRC
            from app.plugins.word_lyrics.task import WordLyricsTask
            folder = song_dir(self.workspace, song_id)/'assets'
            replace_existing = self.active_op['request'].get('replace_existing', False)
            if not replace_existing and ((folder/WORD_JSON).exists() or (folder/WORD_LRC).exists()):
                self.word_lyrics_updated.emit(song_id, False, t('已有逐字歌詞，已跳過'))
                self._finish_operation(True, t('已有逐字歌詞，已跳過'), outcome='skipped')
                return
            try:
                request = inputs(self.workspace, song_id)
                selected_language = self.active_op['request'].get('language', 'auto')
                inferred_language = detect_language(request['lines'])
                if selected_language == 'auto':
                    selected_language = inferred_language
                    if not selected_language:
                        raise ValueError(t('無法自動判斷歌詞語言，請在設定手動指定。'))
            except (OSError, ValueError) as error:
                self.word_lyrics_updated.emit(song_id, False, str(error))
                self._finish_operation(True, str(error), outcome='skipped')
                return
            self.job_state[song_id] = t('◷ 正在產生逐字歌詞')
            self.work_stage = t('正在產生逐字歌詞')
            self.refresh_tree()
            self._update_work_summary()
            if inferred_language and inferred_language != selected_language:
                self.work_stage = t('歌詞語言可能與插件設定不同')
                self._update_work_summary()
            task = WordLyricsTask(self.workspace, song_id, selected_language, self, replace_existing=replace_existing)
            self.word_lyrics_task = task
            task.status.connect(lambda message: self._lyrics_status_word(message))
            task.finished.connect(lambda ok, message: self._word_lyrics_finished(song_id, ok, message))
            task.start()
        elif self.active_op["mode"] == "lyrics":
            if has_lrclib(self.workspace, song_id):
                self._finish_operation(True, t('已有 LRCLIB 結果，已跳過'), outcome="skipped")
            else:
                self.job_state[song_id] = t('◷ 正在查詢歌詞')
                self.refresh_tree()
                self.work_stage = t('正在查詢 LRCLIB')
                self._update_work_summary()
                self.lyric_lookup.start(song, self.workspace)
        elif self.active_op["mode"] == "separate":
            if catalog.get("separation"):
                self._finish_operation(True, t('已分離，跳過'), outcome="skipped")
            else:
                self._enqueue_separation(song)
        elif self.active_op["mode"] == "style":
            if catalog.get("separation"):
                self._continue_style(catalog)
            else:
                self._enqueue_separation(song)
        elif self.active_op['mode'] == 'depth':
            self._start_depth_preprocess(song_id)
        else:
            request = self.active_op["request"]
            if catalog.get("separation"):
                stems = catalog["separation"]["manifest"]["stems"]
                self._enqueue_fx(song_id, Path(stems["instrumental"]), Path(stems["vocals"]), request)
            else:
                self._enqueue_fx(song_id, Path(song["path"]), None, request)

    def _enqueue_separation(self, song):
        python = self.runtime("roformer_python")
        song_id = song["id"]
        output = song_dir(self.workspace, song_id) / "separation_jobs" / uuid.uuid4().hex
        self._enqueue("separate", python, ROOT / "workers/separation_worker.py",
                      ["separate", "--input", song["path"], "--output-root", str(output)], song_id,
                      {"AIK_OUTPUT_ROOT": str(output)})

    def _continue_style(self, catalog):
        song_id = self.active_op["song_id"]
        request = self.active_op["request"]
        manifest = catalog["separation"]["manifest"]
        backing = Path(manifest["stems"]["instrumental"])
        vocal = Path(manifest["stems"]["vocals"])
        if request["speed"] != 1.0 or request["semitones"] != 0:
            self._enqueue_fx(song_id, backing, vocal, request)
        else:
            self._enqueue_style(song_id, backing, vocal, "instrumental", request,
                                catalog["separation"]["manifest_path"])

    def _enqueue_fx(self, song_id, backing, vocal, request):
        if not backing.is_file() or (vocal and not vocal.is_file()):
            self._finish_operation(False, t('音訊檔案無法使用'))
            return
        target = song_dir(self.workspace, song_id) / "fx_jobs" / uuid.uuid4().hex
        args = ["--backing", str(backing), "--output-dir", str(target),
                "--speed", str(request["speed"]), "--semitones", str(request["semitones"])]
        if vocal:
            args += ["--vocal", str(vocal)]
        self._enqueue("fx", self.runtime("acestep_python"), ROOT / "workers/fx_worker.py", args, song_id)

    def _enqueue_style(self, song_id, backing, vocal, source_id, request, manifest_path):
        if not backing.is_file() or not vocal or not vocal.is_file():
            self._finish_operation(False, t('伴奏或人聲檔案無法使用'))
            return
        if not self.active_op and not self.pending_ops:
            self.batches.clear()
        self._enqueue("style_probe", self.runtime("acestep_python"), ROOT / "workers/style_worker.py",
                      ["probe", "--backing", str(backing), "--count", str(request["count"])], song_id,
                      extra={"backing": str(backing), "vocal_path": str(vocal), "source_id": source_id,
                             "manifest_path": str(manifest_path)})

    def _queue_planned_style(self, song_id, metadata, request, plan):
        if not confirm_execution(self, plan):
            self._finish_operation(False, t('已取消風格轉換'), show_error=False)
            return
        backing, vocal = metadata["backing"], metadata["vocal_path"]
        source_id, manifest_path = metadata["source_id"], metadata["manifest_path"]
        target = song_dir(self.workspace, song_id) / "style_jobs" / uuid.uuid4().hex
        args = ["transform", "--manifest", str(manifest_path), "--job-dir", str(target),
                "--style", request["caption"], "--backing", str(backing), "--vocal", str(vocal),
                "--tag", request["tag"], "--count", str(request["count"]),
                "--fixed-strength", str(request["fixed_strength"]),
                "--fixed-noise-strength", str(request["fixed_noise"]),
                "--strengths", request["strengths"], "--noise-strengths", request["noises"]]
        args += ["--device", plan["device"]]
        if plan["device"] == "cpu":
            args += ["--cpu-confirmed"]
        self._enqueue("style", self.runtime("acestep_python"), ROOT / "workers/style_worker.py",
                      args, song_id, extra={"source_id": source_id, "vocal_path": str(vocal)})

    def _enqueue(self, stage, python, worker, args, song_id, env_extra=None, extra=None):
        env = self.worker_env() | (env_extra or {})
        metadata = {"workspace": str(self.workspace), "stage": stage} | (extra or {})
        self.job_state[song_id] = {"separate": t('◷ 正在分離人聲'), "fx": t('◷ 正在調整音訊'), "style": t('◷ 正在製作風格'), "style_probe": t('◷ 正在估算處理方式')}[stage]
        self.refresh_tree()
        self.work_stage = {"separate": t('分離人聲'), "fx": t('調整速度／Key'), "style": t('製作風格'), "style_probe": t('估算處理方式')}[stage]
        self.work_device = "CPU" if stage == "fx" else ""
        self.work_candidate = ""
        self._update_work_summary()
        self.jobs.enqueue(stage, python, worker, args, env, song_id, metadata)

    def _job_event(self, event):
        kind = event.get("type")
        if kind in {"running", "status", "progress"}:
            if event.get("device"):
                self.work_device = "GPU" if event["device"] == "cuda" else "CPU"
            if event.get("execution"):
                self.work_device = "CPU" if event["execution"]["device"] == "cpu" else "GPU"
            if kind == "progress":
                count = (self.active_op or {}).get("request", {}).get("count", 2)
                completed = round(float(event.get("value", 0)) * count)
                self.work_candidate = t('候選完成 {p0}／{p1}', p0=completed, p1=count)
        if kind == "status" and event.get("message") and not event.get("message", "").startswith("Generating"):
            self.work_stage = event["message"]
        self._update_work_summary()

    def _job_finished(self, job, ok):
        if self._closing:
            return
        if not self.active_op or job["song_id"] != self.active_op["song_id"]:
            return
        if not ok:
            if job.get("cancelled"):
                self._finish_operation(False, t('已取消'), show_error=False)
                return
            stage = {"separate": t('分離人聲'), "fx": t('調整速度／Key'), "style": t('製作風格版本')}.get(job["kind"], job["kind"])
            reason = job.get("error") or t('工作結束碼：{p0}', p0=job.get('exit_code', t('未知')))
            log_path = Path(job["log_path"]) if job.get("log_path") else None
            self._finish_operation(False, t('{p0}失敗：{p1}', p0=stage, p1=reason), log_path=log_path)
            return
        song_id = job["song_id"]
        result = job["result"]
        if job["kind"] == "style_probe":
            self._queue_planned_style(song_id, job["metadata"], self.active_op["request"], result["plan"])
            return
        catalog = load_catalog(Path(job["metadata"]["workspace"]), song_id)
        request = self.active_op["request"]
        if job["kind"] == "separate":
            manifest = result["manifest"]
            catalog["separation"] = {"manifest": manifest, "manifest_path": manifest["manifest_path"]}
            save_catalog(self.workspace, song_id, catalog)
            if self.active_op["mode"] == "style":
                self._continue_style(catalog)
                return
        elif job["kind"] == "fx":
            variant_id = uuid.uuid4().hex
            catalog["variants"].append({"id": variant_id, "kind": "fx", "audio_path": result["backing"],
                "vocal_path": result.get("vocal"), "speed": result["speed"], "semitones": result["semitones"],
                "source_id": "instrumental" if catalog.get("separation") else None,
                "source_label": '純伴奏' if catalog.get("separation") else '原曲'})
            save_catalog(self.workspace, song_id, catalog)
            if self.active_op["mode"] == "style":
                self._enqueue_style(song_id, Path(result["backing"]), Path(result["vocal"]), variant_id,
                                    request, catalog["separation"]["manifest_path"])
                return
        elif job["kind"] == "style":
            for candidate in result["candidates"]:
                catalog["variants"].append({"id": uuid.uuid4().hex, "audio_path": candidate["output"],
                    "vocal_path": job["metadata"]["vocal_path"], "source_id": job["metadata"]["source_id"],
                    "style": candidate["style"], "style_label": request["style_label"],
                    "seed": candidate["seed"], "cover_strength": candidate["cover_strength"],
                    "cover_noise_strength": candidate["cover_noise_strength"], "steps": candidate["steps"],
                    "execution": result.get("execution")})
            save_catalog(self.workspace, song_id, catalog)
        detail = (t('完成 {p0} 個版本，{p1} 個版本失敗', p0=len(result['candidates']), p1=len(result.get('failures', [])))
                  if job["kind"] == "style" else "")
        self._finish_operation(True, detail)

    def _finish_operation(self, ok, detail="", log_path=None, show_error=True, outcome=None):
        if not self.active_op:
            return
        operation = self.active_op
        song_id = operation["song_id"]
        outcome = outcome or ("success" if ok else "skipped" if not show_error and detail.startswith(t('已取消')) else "failed")
        batch = self.batches.get(operation.get("batch_id"))
        if batch:
            batch["counts"][outcome] = batch["counts"].get(outcome, 0) + 1
            label = {"success": t('已完成'), "failed": t('失敗'), "skipped": t('跳過'), "not_found": t('查無'), "review": t('需確認')}[outcome]
            batch["details"].append(f"{self.song_map.get(song_id, {}).get('title', song_id)}：{detail or label}")
            self.last_batch = operation["batch_id"]
        if outcome in {"review", "not_found"}:
            self.job_state[song_id] = "○ " + detail
            self.failures.pop(song_id, None)
        elif ok:
            self.job_state.pop(song_id, None)
            self.failures.pop(song_id, None)
            self.process_status.setText(t('{p0} 已完成', p0=self.song_map.get(song_id, {}).get('title', t('歌曲'))))
        elif not show_error and detail.startswith(t('已取消')):
            self.job_state.pop(song_id, None)
            self.failures.pop(song_id, None)
            self.process_status.setText(t('{p0}：{p1}', p0=self.song_map.get(song_id, {}).get('title', t('歌曲')), p1=detail))
        else:
            self.job_state[song_id] = t('⚠ 處理失敗')
            self.failures[song_id] = operation
            self.process_status.setText(t('{p0}：{p1}', p0=self.song_map.get(song_id, {}).get('title', t('歌曲')), p1=detail))
        self.active_op = None
        self.refresh_tree()
        QTimer.singleShot(0, self._start_next_operation)
        self._update_work_summary()
        if not ok and show_error:
            dialog = QMessageBox(self)
            dialog.setIcon(QMessageBox.Icon.Critical)
            dialog.setWindowTitle(t('歌曲處理失敗'))
            dialog.setText(t('{p0}：{p1}', p0=self.song_map.get(song_id, {}).get('title', t('歌曲')), p1=detail))
            if log_path:
                details = t('工作日誌：{p0}', p0=log_path)
                try:
                    if log_path.is_file():
                        with log_path.open("rb") as handle:
                            handle.seek(max(0, log_path.stat().st_size - 12000))
                            details += t('\n\n日誌末段：\n') + handle.read().decode("utf-8", errors="replace")
                except OSError as error:
                    details += t('\n\n無法讀取日誌：{p0}', p0=error)
                dialog.setDetailedText(details)
                dialog.setInformativeText(t('工作日誌：{p0}', p0=log_path))
            dialog.exec()


def main():
    configure_process_identity()
    app = QApplication(sys.argv)
    app.setWindowIcon(application_icon())
    window = ConsumerWindow()
    window.show()
    from app.model_store import ModelStore
    if not (ROOT / 'bootstrap-launcher.json').is_file() and not all(ModelStore(window.settings).ready(group) for group in ('separation', 'styling')):
        QTimer.singleShot(0, window.open_models)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
