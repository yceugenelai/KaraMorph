"""Preview and choose the animation used for each background image."""
import time
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QLabel,
                               QMessageBox, QPushButton, QVBoxLayout, QWidget)

from app.animation_choices import (choose_result, image_mode, image_settings_for,
                                   load_choices, save_choices)
from app.depth_cache import lookup
from app.depth_settings import depth_settings
from app.i18n import t
from app.karaoke_assets import DepthMotionTask
from app.karaoke_window import KaraokeCanvas, depth_mask_pixmap
from app.model_store import ModelStore
from runtime_config import ROOT


class AnimationCanvas(KaraokeCanvas):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(320, 180)
        self.show_mask = False
        self.show_points = False
        self.overlay_points = []

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._paint_background(painter, self.rect())
        if not self.background or self.background.isNull():
            return
        size = self.background.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        rect = QRectF((self.width() - size.width()) / 2, (self.height() - size.height()) / 2,
                      size.width(), size.height())
        if self.show_mask and self.depth_mask and not self.depth_mask.isNull():
            painter.setOpacity(.45)
            painter.drawPixmap(rect.toRect(), self.depth_mask)
            painter.setOpacity(1)
        if self.show_points:
            painter.setPen(QPen(QColor('#222222'), 2))
            painter.setBrush(QColor('#ffdf43'))
            for point in self.overlay_points:
                if len(point) < 2:
                    continue
                p = QPointF(rect.left() + float(point[0]) * rect.width(),
                            rect.top() + float(point[1]) * rect.height())
                painter.drawEllipse(p, 5, 5)


class AnimationAssetsWidget(QWidget):
    def __init__(self, controller, song_id, parent=None):
        super().__init__(parent)
        self.controller, self.song_id = controller, song_id
        self.choices = load_choices(controller.workspace, song_id)
        self.task = None
        self.result = None
        self.started = time.monotonic()
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(t('每張背景可個別選擇動畫；設定會立即儲存並用於唱歌及 MV。')))
        row = QHBoxLayout()
        self.images = QComboBox()
        self.mode = QComboBox()
        for label, key in [(t('自動'), 'auto'), (t('人物遮罩'), 'mask'), (t('深度動畫'), 'depth')]:
            self.mode.addItem(label, key)
        row.addWidget(self.images, 1)
        row.addWidget(self.mode)
        self.prepare = QPushButton(t('產生並預覽'))
        row.addWidget(self.prepare)
        layout.addLayout(row)
        self.canvas = AnimationCanvas()
        self.canvas.motion_enabled = True
        options = depth_settings(controller.settings)
        self.canvas.depth_strength = options['strength'] / 100
        self.canvas.depth_speed = options['speed'] / 100
        layout.addWidget(self.canvas, 1)
        controls = QHBoxLayout()
        self.mask = QCheckBox(t('顯示遮罩'))
        self.points = QCheckBox(t('顯示人物控制點'))
        controls.addWidget(self.mask)
        controls.addWidget(self.points)
        controls.addStretch()
        layout.addLayout(controls)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self._tick)
        self.images.currentIndexChanged.connect(self._image_changed)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.prepare.clicked.connect(self._prepare)
        self.mask.toggled.connect(self._overlays)
        self.points.toggled.connect(self._overlays)

    def refresh_images(self):
        current = self.images.currentData()
        paths = self.controller._background_images(self.song_id)
        self.images.blockSignals(True)
        self.images.clear()
        for path in paths:
            self.images.addItem(Path(path).name, str(Path(path).resolve()))
        self.images.setCurrentIndex(max(0, self.images.findData(current)))
        self.images.blockSignals(False)
        self._image_changed()

    def _cancel(self):
        if self.task:
            self.task.cancel()
            self.task = None

    def _image_changed(self, *_):
        self._cancel()
        image = self.images.currentData()
        self.mode.blockSignals(True)
        self.mode.setCurrentIndex(max(0, self.mode.findData(image_mode(self.choices, image) if image else 'auto')))
        self.mode.blockSignals(False)
        self.canvas.background = QPixmap(image) if image else None
        self._load()

    def _mode_changed(self, *_):
        image = self.images.currentData()
        if not image:
            return
        self._cancel()
        self.choices[image] = self.mode.currentData()
        try:
            save_choices(self.controller.workspace, self.song_id, self.choices)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, t('動畫'), str(error))
            self.choices = load_choices(self.controller.workspace, self.song_id)
            self._image_changed()
            return
        self._load()

    def _load(self):
        self.result = None
        self.canvas.depth_mask = None
        self.canvas.character_pose_points = []
        self.canvas.overlay_points = []
        image = self.images.currentData()
        self.prepare.setEnabled(bool(image))
        if not image:
            self.status.setText(t('沒有可用的背景圖片。'))
            self.canvas.update()
            return
        mode = self.mode.currentData()
        settings = image_settings_for(self.controller.settings, mode)
        result = lookup(ROOT / '.app_data/cache/depth-motion', image,
                        ROOT / 'models/depth/Depth-Anything-V2-Small-hf', settings)
        if result:
            self._apply(result)
        else:
            self.status.setText(t('尚無此模式的快取，按「產生並預覽」開始處理。'))
            self.canvas.update()

    def _prepare(self):
        image = self.images.currentData()
        if not image or self.task:
            return
        settings = image_settings_for(self.controller.settings, self.mode.currentData())
        python = self.controller.runtime('acestep_python')
        if not python or not ModelStore(settings).ready('depth'):
            self.status.setText(t('深度模型或執行元件未準備；請至模型與元件管理準備，或取消勾選深度背景動畫。'))
            return
        self.prepare.setEnabled(False)
        self.status.setText(t('正在處理圖片，首次可能需要數分鐘。'))
        task = DepthMotionTask(image, python, ROOT / 'models/depth/Depth-Anything-V2-Small-hf', self, settings=settings)
        self.task = task
        task.ready.connect(self._ready)
        task.failed.connect(self._failed)
        task.start()

    def _ready(self, image, result):
        self.task = None
        self.prepare.setEnabled(True)
        if image == self.images.currentData():
            self._apply(result)

    def _failed(self, message):
        self.task = None
        self.prepare.setEnabled(True)
        self.status.setText(t('動畫處理失敗：{p0}', p0=message))

    def _apply(self, result):
        self.result = result
        chosen = choose_result(result, self.mode.currentData())
        self.canvas.depth_mask = depth_mask_pixmap(chosen['mask'])
        self.canvas.overlay_points = result.get('pose_points', [])
        self.canvas.character_pose_points = chosen.get('pose_points', []) if chosen.get('method') == 'character_pose' else []
        self.canvas.character_pose_background = QPixmap(str(chosen.get('pose_background', ''))) if self.canvas.character_pose_points else None
        self.canvas.character_pose_foreground = QPixmap(str(chosen.get('pose_foreground', ''))) if self.canvas.character_pose_points else None
        self.canvas.character_pose_fallback_mask = (depth_mask_pixmap(chosen['pose_fallback_mask'])
                                                     if self.canvas.character_pose_points and chosen.get('pose_fallback_mask') else None)
        self.canvas.depth_motion_factor = float(chosen.get('motion_factor', 1))
        method = chosen.get('method', '')
        label = t('人物骨架') if method == 'character_pose' else t('人物遮罩') if method == 'character' else t('深度動畫')
        self.status.setText(t('目前預覽：{p0}；控制點顯示的是偵測到的頭部與手部位置。', p0=label))
        if self.mode.currentData() == 'mask' and method not in ('character', 'character_pose'):
            self.status.setText(self.status.text() + ' ' + t('未找到可用人物，已回退深度動畫。'))
        if result.get('character_error'):
            self.status.setText(self.status.text() + ' ' + str(result['character_error']))
        elif result.get('character_status') == 'models_missing':
            self.status.setText(self.status.text() + ' ' + t('人物背景動畫模型尚未準備'))
        self.started = time.monotonic()
        self._overlays()

    def _overlays(self):
        self.canvas.show_mask = self.mask.isChecked()
        self.canvas.show_points = self.points.isChecked()
        self.canvas.update()

    def _tick(self):
        self.canvas.motion_ms = (time.monotonic() - self.started) * 1000
        self.canvas.update()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh_images()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def dispose(self):
        self.timer.stop()
        self._cancel()
