import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QByteArray, QObject, Signal
from PySide6.QtWidgets import QApplication, QCheckBox, QWidget

from app.karaoke_window import KaraokeWindow
from app.consumer import ConsumerWindow
from app.lyrics import assets_dir, load_selected, parse_lrc, save_lyric_state
from app.lyrics_dialog import LyricsDialog
from app.storage import save_catalog


class Reply(QObject):
    finished = Signal()

    def __init__(self, status=200, payload=None, retry=''):
        super().__init__()
        self.status, self.payload, self.retry = status, payload, retry
        self.aborted = False

    def attribute(self, _):
        return self.status

    def readAll(self):
        return QByteArray(json.dumps(self.payload).encode())

    def rawHeader(self, _):
        return QByteArray(self.retry.encode())

    def errorString(self):
        return 'fixture'

    def abort(self):
        self.aborted = True
        self.finished.emit()


class LyricsUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        existing = QApplication.instance()
        if existing is not None and not isinstance(existing, QApplication):
            raise unittest.SkipTest('Widget checks require a separate process: python -m unittest discover -s tests -p test_lyrics_ui.py')
        cls.app = existing or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.controller = QWidget()
        self.controller.workspace = Path(self.temp.name)
        self.controller.settings = {}
        self.controller.song_map = {'song': {'title': 'Original', 'artist': 'Singer', 'path': 'missing.mp3'}}
        self.controller._open_asset_folder = Mock()
        self.dialog = LyricsDialog(self.controller, 'song')

    def tearDown(self):
        self.dialog.reject()
        self.controller.close()
        self.controller.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def respond(self, reply):
        self.dialog.reply = reply
        reply.finished.connect(self.dialog._received)
        reply.finished.emit()

    def test_lyrics_and_images_are_separate_and_preserve_edits(self):
        self.assertEqual(self.dialog.tabs.count(), 2)
        self.assertEqual(self.dialog.lyric_tabs.count(), 5)
        self.assertEqual(self.dialog.lyric_tabs.tabText(4), '逐字歌詞')
        self.assertIs(self.dialog.lyric_tabs.widget(4), self.dialog.word_page)
        self.assertTrue(self.dialog.word_page.isAncestorOf(self.dialog.word_editor))
        self.assertTrue(self.dialog.word_page.isAncestorOf(self.dialog.word_button))
        self.assertTrue(self.dialog.word_page.isAncestorOf(self.dialog.word_export))
        self.assertEqual(self.dialog.images.tabs.count(), 4)
        self.dialog.manual.setPlainText('unsaved lyric')
        self.dialog.tabs.setCurrentWidget(self.dialog.images)
        self.assertEqual(self.dialog.tabs.currentWidget(), self.dialog.images)
        self.dialog.tabs.setCurrentWidget(self.dialog.lyrics_page)
        self.assertEqual(self.dialog.manual.toPlainText(), 'unsaved lyric')

    def test_word_editor_changes_preview_and_saves_both_formats(self):
        folder = assets_dir(self.controller.workspace, 'song')
        folder.mkdir(parents=True, exist_ok=True)
        data = {'schema_version': 1, 'audio_duration_ms': 5000, 'lines': [
            {'text': 'abc', 'hint_start_ms': 1000, 'segments': [
                {'text': 'a', 'start_ms': 1000, 'end_ms': 1300, 'source': 'model'},
                {'text': 'bc', 'start_ms': 1500, 'end_ms': 2000, 'source': 'estimated'}]}]}
        (folder/'word_lyrics.json').write_text(json.dumps(data), encoding='utf8')
        (folder/'word_lyrics.lrc').write_text('old', encoding='utf8')
        editor = self.dialog.word_editor
        self.assertEqual(editor.preview.center_ratio, .5)
        self.assertEqual(editor.preview.no_image_text, '')
        editor.reload()
        editor._set_times(0, 1100, 1400)
        self.assertTrue(editor.dirty)
        self.assertEqual(editor.timeline.segments[0][0]['start_ms'], 1100)
        self.assertTrue(editor.save())
        self.assertEqual(json.loads((folder/'word_lyrics.json').read_text(encoding='utf8'))['lines'][0]['segments'][0]['start_ms'], 1100)
        self.assertIn('<00:01.10>a', (folder/'word_lyrics.lrc').read_text(encoding='utf8'))
        editor._set_times(0, 1100, 2100)
        self.assertFalse(editor.dirty)
        self.assertEqual(editor.timeline.segments[0][0]['end_ms'], 1400)
        editor._set_times(0, 1100, 1600)
        self.assertEqual(editor.timeline.segments[0][1]['start_ms'], 1600)
        editor.table.selectRow(1)
        editor.split_segment()
        self.assertEqual([item['text'] for item in editor.timeline.segments[0]], ['a', 'b', 'c'])
        self.assertTrue(editor.save())

    def test_word_editor_does_not_overwrite_external_changes(self):
        folder = assets_dir(self.controller.workspace, 'song')
        folder.mkdir(parents=True, exist_ok=True)
        data = {'schema_version': 1, 'audio_duration_ms': 5000, 'lines': [
            {'text': 'a', 'hint_start_ms': 1000, 'segments': [
                {'text': 'a', 'start_ms': 1000, 'end_ms': 1300, 'source': 'model'}]}]}
        (folder/'word_lyrics.json').write_text(json.dumps(data), encoding='utf8')
        (folder/'word_lyrics.lrc').write_text('old', encoding='utf8')
        editor = self.dialog.word_editor
        editor.reload()
        editor._set_times(0, 1100, 1400)
        (folder/'word_lyrics.lrc').write_text('external', encoding='utf8')
        with patch('app.word_lyrics_editor.QMessageBox.warning'):
            self.assertFalse(editor.save())
        self.assertEqual((folder/'word_lyrics.lrc').read_text(encoding='utf8'), 'external')
        editor.dirty = False

    def test_shared_paste_routes_to_shared_gallery_and_save(self):
        from PySide6.QtCore import QMimeData
        from PySide6.QtGui import QImage, QColor
        from app.karaoke_assets import image_files, shared_images_dir, song_images_dir
        self.dialog.tabs.setCurrentWidget(self.dialog.images)
        self.dialog.images.tabs.setCurrentIndex(3)
        image = QImage(20, 20, QImage.Format.Format_RGB32)
        image.fill(QColor('blue'))
        mime = QMimeData()
        mime.setImageData(image)
        self.dialog.shared_images.receive_mime(mime)
        self.assertEqual(self.dialog.images.tabs.currentIndex(), 2)
        self.assertEqual(len(self.dialog.shared_images.imports), 1)
        self.assertEqual(self.dialog.images.imports, [])
        self.dialog.save()
        self.assertTrue(any(path.name.startswith('pasted-') for path in image_files(shared_images_dir(self.controller.workspace))))
        self.assertFalse(song_images_dir(self.controller.workspace, 'song').exists())

    def test_save_keeps_assets_open_and_returns_to_correct_image_scope(self):
        self.dialog.show()
        self.dialog.manual.setPlainText('saved without closing')
        self.dialog.save()
        self.assertTrue(self.dialog.isVisible())
        self.assertEqual((assets_dir(self.controller.workspace, 'song') / 'lyrics.txt').read_text(encoding='utf-8'),
                         'saved without closing')
        for editor, expected_index in ((self.dialog.images, 0), (self.dialog.shared_images, 2)):
            self.dialog.tabs.setCurrentWidget(self.dialog.lyrics_page)
            editor.show_receiver()
            editor.return_to_save()
            self.assertTrue(self.dialog.isVisible())
            self.assertEqual(self.dialog.tabs.currentWidget(), self.dialog.images)
            self.assertEqual(self.dialog.images.tabs.currentIndex(), expected_index)
            self.assertFalse(editor.receiver.isVisible())

    def test_request_preview_apply_and_offline_reopen_preserve_manual(self):
        reply = Reply()
        with patch.object(self.dialog.network, 'get', return_value=reply) as get:
            self.dialog.search()
            request = get.call_args.args[0]
            self.assertIn('api/get', request.url().toString())
            self.assertIn('track_name=Original', request.url().toString())
            self.assertEqual(b'KaraMorph/0.1.0-preview', bytes(request.rawHeader('User-Agent')))
            self.dialog.cancel_search()
            self.assertTrue(reply.aborted)
        candidate = {'id': 1, 'trackName': 'Original', 'artistName': 'Singer', 'duration': 100,
                     'plainLyrics': 'download', 'syncedLyrics': '[00:10]download'}
        self.respond(Reply(200, [candidate]))
        self.dialog.results.setCurrentRow(0)
        self.assertIn('download', self.dialog.preview_text.toPlainText())
        self.dialog.manual.setPlainText('my manual')
        self.dialog.apply_candidate()
        self.dialog.save()
        text, timeline, state, warning = load_selected(self.controller.workspace, 'song')
        self.assertEqual(timeline.times, [10000])
        self.assertFalse(warning)
        self.assertEqual((assets_dir(self.controller.workspace, 'song')/'lyrics.txt').read_text(encoding='utf-8'), 'my manual')
        self.assertEqual(state['lrclib']['id'], 1)
        # Reopening cached sources must not send requests.
        with patch('app.lyrics_dialog.QNetworkAccessManager.get', side_effect=AssertionError('offline')):
            reopened = LyricsDialog(self.controller, 'song')
            self.assertEqual(reopened.source.currentData(), 'lrclib')
            reopened.reject()

    def test_no_results_bad_response_fallback_limits_and_cancel(self):
        self.respond(Reply(200, []))
        self.assertIn('查無', self.dialog.status.text())
        self.respond(Reply(200, {'wrong': 'payload'}))
        self.assertIn('無法', self.dialog.status.text())
        self.dialog.endpoint, self.dialog.params = 'get', {'track_name': 'Title', 'duration': '100'}
        self.respond(Reply(404))
        self.assertEqual(self.dialog.endpoint, 'search')
        self.assertNotIn('duration', self.dialog.params)
        self.assertTrue(self.dialog.retry.isActive())
        self.dialog.cancel_search()
        self.respond(Reply(429, retry='5'))
        self.assertGreaterEqual(self.dialog.retry.remainingTime(), 4500)
        self.dialog.cancel_search()
        self.assertFalse(self.dialog.retry.isActive())
        self.dialog._timed_out()
        self.assertIn('逾時', self.dialog.status.text())
        self.respond(Reply(200, [{'id': 2, 'plainLyrics': 'plain only'}]))
        self.dialog.results.setCurrentRow(0)
        self.dialog.apply_candidate()
        self.assertEqual(self.dialog.source.currentData(), 'downloaded')

    def test_canvas_tempo_seek_delay_and_only_repaint_on_line_change(self):
        c = self.controller
        for name in ['previous_song', 'toggle_pause', 'stop_playback', 'next_song', 'set_guide_vocal',
                     '_set_singing_volume', '_set_guide_volume', '_set_monitor_volume', 'remember_audio_preference']:
            setattr(c, name, Mock())
        from app.audio_preferences import load_preferences
        c.audio_preferences = load_preferences(c.settings)
        c.audio, c.guide_audio = Mock(), Mock()
        c.audio.volume.return_value = .6
        c.guide_audio.volume.return_value = .12
        c.record_checkbox = QCheckBox()
        c.microphone = Mock()
        c.player = Mock()
        c.player.position.return_value = 0
        c.player.duration.return_value = 150000
        window = KaraokeWindow(c)
        window.set_song('Title', '', [], 150000, timeline=parse_lrc('[01:00]first\n[01:10]'), playback_speed=.8)
        self.assertEqual(window.canvas.progress, -1)
        with patch.object(window.canvas, 'update') as update:
            window.update_progress()
            update.assert_not_called()
            c.player.position.return_value = 75000
            window.update_progress()
            update.assert_called_once()
        self.assertEqual(window.canvas.progress, 0)
        self.assertNotIn('字幕調整', [action.text() for action in window.more_menu.actions()])
        c.player.position.return_value = 90000
        window.update_progress()
        self.assertEqual(window.canvas.lines[int(window.canvas.progress)], '')
        c.player.position.return_value = 75000
        window.update_progress()
        self.assertEqual(window.canvas.progress, 0)
        window.show()
        window.grab()  # exercise cached text drawing
        window.set_song('Plain', 'previous\ncurrent\nnext', [], 150000)
        window.canvas.progress = 1
        window.grab()
        self.assertFalse(window.canvas.synced)
        window.close()
        window.deleteLater()

    def test_consumer_sync_uses_variant_speed_and_cancels_vocal_analysis(self):
        c = self.controller
        folder = assets_dir(c.workspace, 'song')
        folder.mkdir(parents=True)
        (folder/'local.lrc').write_text('[01:00]line', encoding='utf-8')
        save_lyric_state(c.workspace, 'song', {'source': 'local', 'offsets': {'slow': 400}})
        save_catalog(c.workspace, 'song', {'variants': [{'id': 'slow', 'kind': 'fx', 'speed': .8}]})
        c.karaoke_window, c.info, c.player = Mock(), Mock(), Mock()
        c.player.duration.return_value = 150000
        task = Mock()
        c.activity_tasks = {('song', 'slow'): task}
        c._preview_paths = Mock(return_value=(None, None))
        c._set_guide_source = Mock()
        c._karaoke_vocal_path = Mock()
        c._background_images = Mock(return_value=[])
        c.queue_display_label = lambda item: ConsumerWindow.queue_display_label(c, item)
        ConsumerWindow._sync_karaoke_song(c, {'song_id': 'song', 'variant_id': 'slow', 'label': 'Slow'})
        kwargs = c.karaoke_window.set_song.call_args.kwargs
        self.assertEqual(kwargs['playback_speed'], .8)
        self.assertEqual(kwargs['delay_ms'], 400)
        self.assertEqual(kwargs['timeline'].index_at(75400, .8, 400), 0)
        task.cancel.assert_called_once()
        c._karaoke_vocal_path.assert_not_called()
        self.assertFalse(c.activity_tasks)
        self.assertNotIn('save_delay', kwargs)
        self.assertEqual(load_selected(c.workspace, 'song')[2]['offsets']['slow'], 400)

    def test_word_timeline_repaints_within_line_and_keeps_original_text(self):
        c = self.controller
        for name in ['previous_song', 'toggle_pause', 'stop_playback', 'next_song', 'set_guide_vocal',
                     '_set_singing_volume', '_set_guide_volume', '_set_monitor_volume', 'remember_audio_preference']:
            setattr(c, name, Mock())
        from app.audio_preferences import load_preferences
        from app.lyrics import parse_word_lyrics
        c.audio_preferences=load_preferences(c.settings)
        c.audio,c.guide_audio,c.microphone,c.player=Mock(),Mock(),Mock(),Mock()
        c.audio.volume.return_value=.6; c.guide_audio.volume.return_value=.12
        c.record_checkbox=QCheckBox(); c.player.duration.return_value=5000; c.player.position.return_value=1250
        timeline=parse_word_lyrics({'schema_version':1,'audio_duration_ms':5000,'lines':[{'text':'君の歌','hint_start_ms':1000,
            'segments':[{'text':'君','start_ms':1000,'end_ms':1500,'source':'model'},
                        {'text':'の歌','start_ms':1500,'end_ms':2500,'source':'estimated'}]}]})
        window=KaraokeWindow(c)
        window.set_song('Song','',[],5000,timeline=timeline)
        self.assertEqual(window.canvas.lines,['君の歌'])
        self.assertEqual(window.lyrics_status.text(),'逐字歌詞')
        self.assertFalse(window.canvas.word_source_colors)
        self.assertEqual(window.canvas.word_highlight_color,'#69b9ff')
        self.assertEqual(window.timer.interval(),50)
        with patch.object(window.canvas,'update') as update:
            c.player.position.return_value=1600
            window.update_progress()
            update.assert_called_once()
        window.show(); window.grab()
        self.assertTrue(window.canvas._lyric_cache)
        window.set_song('Plain','lyrics',[],5000)
        self.assertEqual(window.timer.interval(),250)
        window.close(); window.deleteLater()

    def test_word_timing_tracks_variant_speed_delay_seek_and_live_tempo(self):
        c = self.controller
        for name in ['previous_song', 'toggle_pause', 'stop_playback', 'next_song', 'set_guide_vocal',
                     '_set_singing_volume', '_set_guide_volume', '_set_monitor_volume', 'remember_audio_preference', 'set_live_effects']:
            setattr(c, name, Mock())
        from app.audio_preferences import load_preferences
        from app.lyrics import parse_word_lyrics
        c.audio_preferences=load_preferences(c.settings)
        c.audio,c.guide_audio,c.microphone,c.player=Mock(),Mock(),Mock(),Mock()
        c.audio.volume.return_value=.6; c.guide_audio.volume.return_value=.12
        c.record_checkbox=QCheckBox(); c.player.duration.return_value=30000
        c.settings['word_lyrics_highlight_color']='#12aBcD'
        timeline=parse_word_lyrics({'schema_version':1,'audio_duration_ms':30000,'lines':[{'text':'歌','hint_start_ms':10000,
            'segments':[{'text':'歌','start_ms':10000,'end_ms':11000,'source':'model'}]}]})
        window=KaraokeWindow(c)
        for speed, position in ((.8,13400),(1.25,8720)):
            c.player.position.return_value=position
            window.set_song('Song','',[],30000,timeline=timeline,playback_speed=speed,delay_ms=400)
            self.assertEqual(window.canvas.word_position_ms,10400)
            self.assertEqual(window.canvas.progress,0)
            self.assertEqual(window.canvas.word_highlight_color,'#12abcd')
            c.player.position.return_value=400
            window.update_progress()
            self.assertEqual(window.canvas.word_position_ms,0)
            self.assertEqual(window.canvas.progress,-1)
        c.player.position.return_value=8020
        window.set_song('Song','',[],30000,timeline=timeline,playback_speed=1.25,delay_ms=-300)
        self.assertEqual(window.canvas.word_position_ms,10400)
        # Live tempo changes source position as audio plays; position itself is
        # already on the source clock and must not be multiplied by tempo again.
        c.player.position.return_value=10400
        window.set_song('Song','',[],30000,timeline=timeline,playback_speed=1,delay_ms=0)
        window.live_speed.setValue(130)
        window.update_progress()
        self.assertEqual(window.canvas.word_position_ms,10400)
        window.live_speed.setValue(70)
        window.update_progress()
        self.assertEqual(window.canvas.word_position_ms,10400)
        window.close();window.deleteLater()

    def test_overlapping_word_lines_are_both_rendered(self):
        from app.karaoke_window import KaraokeCanvas
        canvas=KaraokeCanvas();canvas.resize(640,360)
        canvas.lines=['AAAA','BBBB'];canvas.synced=True;canvas.progress=0;canvas.word_position_ms=1950
        canvas.word_segments=[[{'text':'AAAA','start_ms':1000,'end_ms':2100,'source':'model'}],
                              [{'text':'BBBB','start_ms':1900,'end_ms':2400,'source':'estimated'}]]
        canvas.show();canvas.grab()
        # Both current and upcoming lines have timed drawing cache entries.
        states=[key[-2] for key in canvas._lyric_cache if key[-2] is not None]
        self.assertEqual(len(states),2)
        canvas.close();canvas.deleteLater()

    def test_word_result_updates_source_and_exports_separately(self):
        folder=assets_dir(self.controller.workspace,'song'); folder.mkdir(parents=True,exist_ok=True)
        original='[00:01.00]君の歌\n'
        (folder/'local.lrc').write_text(original,encoding='utf8')
        (folder/'word_lyrics.lrc').write_text('[00:01.00]<00:01.00>君の歌<00:02.00>\n',encoding='utf8')
        data={'schema_version':1,'audio_duration_ms':5000,'lines':[{'text':'君の歌','hint_start_ms':1000,
              'segments':[{'text':'君の歌','start_ms':1000,'end_ms':2000,'source':'estimated'}]}]}
        (folder/'word_lyrics.json').write_text(json.dumps(data,ensure_ascii=False),encoding='utf8')
        save_lyric_state(self.controller.workspace,'song',{'source':'word','word_base_source':'local','offsets':{}})
        self.dialog._word_lyrics_updated('song',True,'ok')
        self.assertEqual(self.dialog.source.currentData(),'word')
        self.assertTrue(self.dialog.word_export.isEnabled())
        self.assertEqual(self.dialog.word_editor.line.count(), 1)
        export=folder/'copy.lrc'
        with patch('app.lyrics_dialog.QFileDialog.getSaveFileName',return_value=(str(export),'LRC')):
            self.dialog.export_word_lrc()
        self.assertEqual(export.read_text(encoding='utf8'),(folder/'word_lyrics.lrc').read_text(encoding='utf8'))
        with patch('app.lyrics_dialog.QFileDialog.getSaveFileName',return_value=(str(folder/'local.lrc'),'LRC')), \
             patch('app.lyrics_dialog.QMessageBox.warning') as warning:
            self.dialog.export_word_lrc()
        warning.assert_called_once()
        self.assertEqual((folder/'local.lrc').read_text(encoding='utf8'),original)

    def test_word_preview_pauses_only_after_leaving_combined_tab(self):
        player = Mock()
        with patch.object(self.dialog.word_editor, 'player', player):
            self.dialog.lyric_tabs.setCurrentWidget(self.dialog.word_page)
            player.pause.assert_not_called()
            self.dialog.lyric_tabs.setCurrentWidget(self.dialog.manual)
            player.pause.assert_called_once()

    def test_word_result_warns_wrong_language_and_regeneration_needs_confirmation(self):
        folder=assets_dir(self.controller.workspace,'song'); folder.mkdir(parents=True,exist_ok=True)
        data={'language':'zh','lines':[{'text':'君のことを歌う'}]}
        (folder/'word_lyrics.json').write_text(json.dumps(data,ensure_ascii=False),encoding='utf8')
        self.controller.queue_word_lyrics=Mock()
        self.dialog._refresh_word_status()
        self.assertIn('日文',self.dialog.word_status.text())
        self.assertIn('重新產生',self.dialog.word_button.text())
        from PySide6.QtWidgets import QMessageBox
        with patch('app.lyrics_dialog.QMessageBox.question',return_value=QMessageBox.StandardButton.No):
            self.dialog._request_word_lyrics()
        self.controller.queue_word_lyrics.assert_not_called()
        with patch('app.lyrics_dialog.QMessageBox.question',return_value=QMessageBox.StandardButton.Yes):
            self.dialog._request_word_lyrics()
        self.controller.queue_word_lyrics.assert_called_once_with(['song'],replace_existing=True)
        self.assertTrue((folder/'word_lyrics.json').exists())


if __name__ == '__main__':
    unittest.main()
