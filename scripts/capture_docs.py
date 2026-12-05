"""Capture documentation UI from disposable, synthetic data; no services or playback."""
import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from unittest.mock import patch
import wave

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication, QGroupBox, QScrollArea

from app.consumer import ConsumerWindow
from app.i18n import t
from app.lyrics import assets_dir, save_lyric_state
from app.lyrics_dialog import LyricsDialog
from app.plugins.guitar.widget import AlignmentDialog
from app.plugins.word_lyrics.export import build_line
from app.storage import save_catalog


def fixture(root):
    workspace = root/'workspace'
    source = root/'demo.wav'
    with wave.open(str(source), 'wb') as out:
        out.setnchannels(1); out.setsampwidth(2); out.setframerate(16000)
        out.writeframes(b'\0\0' * (16000 * 24))
    songs = [dict(id=f'demo{i}', title=title, artist='Demo Artist', path=str(source), available=True)
             for i, title in enumerate(('Morning Light', 'Quiet Horizon', 'A New Day'))]
    segments = [
        {'text':'Morning ', 'start_ms':2000, 'end_ms':2800, 'source':'model'},
        {'text':'light, ', 'start_ms':2800, 'end_ms':3400, 'source':'model'},
        {'text':'we ', 'start_ms':3400, 'end_ms':3700, 'source':'estimated'},
        {'text':'sing ', 'start_ms':3700, 'end_ms':4200, 'source':'model'},
        {'text':'along', 'start_ms':4200, 'end_ms':5000, 'source':'model'}]
    lines = [{'text':'Morning light, we sing along','hint_start_ms':2000, 'segments':segments},
             {'text':'Together we can find our way','hint_start_ms':7000, 'segments':[
                 {'text':'Together we can find our way','start_ms':7000,'end_ms':10000,'source':'estimated'}]}]
    for i, song in enumerate(songs):
        folder = assets_dir(workspace, song['id']); folder.mkdir(parents=True)
        (folder/'local.lrc').write_text('[00:02.00]Morning light, we sing along\n[00:07.00]Together we can find our way\n', encoding='utf8')
        save_lyric_state(workspace, song['id'], {'source':'word' if i == 0 else 'local', 'word_base_source':'local', 'offsets':{}})
        if i == 0:
            data = {'schema_version':1,'audio_duration_ms':24000,'language':'en','lines':lines}
            (folder/'word_lyrics.json').write_text(json.dumps(data, ensure_ascii=False), encoding='utf8')
            (folder/'word_lyrics.lrc').write_text('\n'.join(build_line(row['text'], row['segments'], 24000) for row in lines)+'\n',encoding='utf8')
        catalog = {'separation':{'manifest':{'stems':{'instrumental':str(source),'vocals':str(source)}}} if i < 2 else None,
                   'variants':[{'id':'demo-style','audio_path':str(source),'style_label':'Jazz'}] if i == 0 else []}
        save_catalog(workspace, song['id'], catalog)
    return workspace, songs


def capture(widget, destination, app):
    app.processEvents()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not widget.grab().save(str(destination)):
        raise OSError(f'could not save {destination}')


def render_locale(app, root, workspace, songs, output, language, folder_name):
    font = {'zh_TW':'Microsoft JhengHei UI', 'ja':'Meiryo UI', 'en':'Arial'}[language]
    app.setFont(QFont(font, 10))
    settings = {'workspace':str(workspace), 'source_dir':'', 'ui_language':language,
                'guitar_plugin_enabled':True, 'word_lyrics_enabled':True}
    demo_data = root/'app_data'/folder_name
    with patch('app.consumer.load_settings', return_value=settings), \
         patch('app.consumer.save_settings'), patch('app.consumer.data_dir', return_value=demo_data), \
         patch('app.storage.data_dir', return_value=demo_data), \
         patch('app.plugins.guitar.widget.data_dir', return_value=demo_data):
        window = ConsumerWindow()
        window.songs = songs
        window.song_map = {song['id']:song for song in songs}
        window.info.setText(t('找到 {p0} 首歌曲 · 勾選歌曲後可批次處理', p0=len(songs)))
        window.guitar_install_status.setText(t('吉他插件已安裝。'))
        window.word_lyrics_install_status.setText(t('逐字歌詞插件已安裝。'))
        window.refresh_tree()
        window.add_song_to_queue('demo0')
        window.add_to_queue('demo0', 'demo-style')
        window.add_song_to_queue('demo1')
        window.centralWidget().setCurrentWidget(window.process_page)
        window.tree.topLevelItem(0).setExpanded(True)
        window.resize(1400, 850)
        window.show()
        app.processEvents()
        target = output/folder_name
        capture(window, target/'process-songs.png', app)
        capture(window, target/'readme-processing.png', app)
        window.centralWidget().setCurrentWidget(window.sing_page)
        capture(window, target/'sing-tab.png', app)
        window.centralWidget().setCurrentWidget(window.mv_page)
        window.resize(1400, 1050)
        capture(window, target/'mv-export.png', app)
        window.resize(1400, 850)

        dialog = LyricsDialog(window, 'demo0')
        dialog.resize(1000, 820)
        dialog.show()
        dialog.lyric_tabs.setCurrentIndex(1)
        capture(dialog, target/'lyrics-local.png', app)
        dialog.sync.set_rows([[2000,'Morning light, we sing along'],[7000,'Together we can find our way'],
                              [12000,'A brighter day begins']], True)
        dialog.lyric_tabs.setCurrentWidget(dialog.sync)
        capture(dialog, target/'lyric-timing.png', app)
        dialog.lyric_tabs.setCurrentWidget(dialog.word_page)
        dialog.word_editor.timer.stop()
        dialog.word_editor.preview.word_position_ms = 3800
        dialog.word_editor.preview.progress = 0
        dialog.word_editor.preview.update()
        capture(dialog, target/'word-lyrics.png', app)
        dialog.reject(); dialog.deleteLater()

        window.centralWidget().setCurrentWidget(window.settings_page)
        window.source_field.setText('C:/Music')
        window.output_field.setText('C:/KaraMorph/outputs')
        scroll = window.settings_page.findChild(QScrollArea)
        group = next(group for group in window.settings_page.findChildren(QGroupBox) if group.title() == t('個人設定檔搬移'))
        app.processEvents()
        scroll.ensureWidgetVisible(group, 0, 80)
        capture(window, target/'settings-tab.png', app)

        window.centralWidget().setCurrentWidget(window.guitar)
        window.guitar.refresh()
        chords = [{'start':float(i*3),'end':float(i*3+3),'chord':chord}
                  for i,chord in enumerate(('C','G','Am','F','C','G','F','C'))]
        window.guitar.payload = {'duration':24., 'simple':chords, 'standard':chords, 'smooth':chords, 'raw':chords}
        window.guitar.status.setText(t('已載入和弦譜。'))
        window.guitar.clock.setText('0:04 / 0:24')
        window.guitar._render()
        capture(window, target/'guitar-1.png', app)
        alignment = AlignmentDialog(window.guitar, 'Morning light, we sing along',
                                    chords[:3], [0, 8, 16], [0, 8, 16], 0)
        alignment.show()
        capture(alignment, target/'guitar-2.png', app)
        alignment.reject(); alignment.deleteLater()
        window.close(); window.deleteLater()
        app.processEvents()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT.resolve()):
        parser.error('output must be inside the workspace')
    fonts = ['C:/Windows/Fonts/msjh.ttc', 'C:/Windows/Fonts/meiryo.ttc', 'C:/Windows/Fonts/arial.ttf']
    app = QApplication.instance() or QApplication([])
    for path in fonts:
        if QFontDatabase.addApplicationFont(path) < 0:
            raise RuntimeError(f'font unavailable: {path}')
    cache = ROOT/'.app_data'/'cache'
    cache.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix='docs-capture-', dir=cache)).resolve()
    if not temp.is_relative_to(cache.resolve()) or temp == cache.resolve():
        raise RuntimeError('unexpected fixture location')
    try:
        workspace, songs = fixture(temp)
        for language, folder in [('zh_TW','zh-TW'), ('en','en'), ('ja','ja')]:
            print(f'Capturing {language}...', flush=True)
            render_locale(app, temp, workspace, songs, output, language, folder)
    finally:
        # Only delete the unique fixture created above, after checking its resolved path.
        if temp.resolve().is_relative_to(cache.resolve()) and temp != cache.resolve() and not temp.is_symlink():
            shutil.rmtree(temp)


if __name__ == '__main__':
    main()
