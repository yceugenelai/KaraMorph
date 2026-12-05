import tempfile
import unittest
from pathlib import Path
from app.lyrics import assets_dir, load_selected, save_lyric_state, WordTimeline
from app.plugins.word_lyrics.assets import detect_language, inputs, result_hashes, save_result
from app.storage import save_catalog


class WordAssetsTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.workspace=Path(self.temp.name); self.folder=assets_dir(self.workspace,'song')
        self.folder.mkdir(parents=True)
        (self.folder/'local.lrc').write_text('[offset:+100]\n[00:01.00]君の歌\n',encoding='utf8')
        self.vocal=self.workspace/'vocal.wav'; self.vocal.write_bytes(b'audio')
        save_catalog(self.workspace,'song',{'separation':{'manifest':{'stems':{'vocals':str(self.vocal)}}},'variants':[]})
        save_lyric_state(self.workspace,'song',{'source':'local','offsets':{}})

    def tearDown(self): self.temp.cleanup()

    def result(self):
        return {'schema_version':1,'audio_duration_ms':3000,'lrc':'[00:00.90]<00:00.90>君の歌<00:01.90>\n',
                'lines':[{'text':'君の歌','hint_start_ms':900,'segments':[{'text':'君の歌','start_ms':900,'end_ms':1900,'source':'estimated'}]}]}

    def test_save_separately_and_auto_select_without_overwriting_source(self):
        request=inputs(self.workspace,'song')
        self.assertEqual(request['lines'][0]['start_ms'],900)
        before=(self.folder/'local.lrc').read_text(encoding='utf8')
        save_result(self.workspace,'song',self.result(),request)
        text,timeline,state,warning=load_selected(self.workspace,'song')
        self.assertIsInstance(timeline,WordTimeline)
        self.assertEqual((text,state['source'],warning),('君の歌','word',''))
        self.assertEqual((self.folder/'local.lrc').read_text(encoding='utf8'),before)
        self.assertTrue((self.folder/'word_lyrics.lrc').is_file())
        with self.assertRaises(FileExistsError): save_result(self.workspace,'song',self.result(),request)

    def test_no_lrc_and_source_change_do_not_write_output(self):
        save_lyric_state(self.workspace,'song',{'source':'manual','offsets':{}})
        with self.assertRaises(ValueError): inputs(self.workspace,'song')
        save_lyric_state(self.workspace,'song',{'source':'local','offsets':{}})
        request=inputs(self.workspace,'song')
        (self.folder/'local.lrc').write_text('[00:01.00]別',encoding='utf8')
        with self.assertRaises(ValueError): save_result(self.workspace,'song',self.result(),request)
        self.assertFalse((self.folder/'word_lyrics.json').exists())

    def test_invalid_word_result_falls_back_to_original_line_lyrics(self):
        (self.folder/'word_lyrics.json').write_text('{broken',encoding='utf8')
        save_lyric_state(self.workspace,'song',{'source':'word','word_base_source':'local','offsets':{}})
        text,timeline,state,warning=load_selected(self.workspace,'song')
        self.assertEqual(text,'君の歌')
        self.assertEqual(timeline.times,[900])
        self.assertTrue(warning)

    def test_duplicate_lrc_times_skip_before_starting_model(self):
        (self.folder/'local.lrc').write_text('[00:01.00]一\n[00:01.00]二',encoding='utf8')
        with self.assertRaisesRegex(ValueError,'LRC'): inputs(self.workspace,'song')

    def test_detect_only_unambiguous_japanese_or_latin(self):
        self.assertEqual(detect_language([{'text':'君のことを歌う'}]),'ja')
        self.assertEqual(detect_language([{'text':'hello world'}]),'en')
        self.assertIsNone(detect_language([{'text':'山川'}]))
        self.assertIsNone(detect_language([]))

    def test_regeneration_replaces_prior_result_and_detects_races(self):
        request=inputs(self.workspace,'song')
        original=self.result()
        save_result(self.workspace,'song',original,request)
        request=inputs(self.workspace,'song'); request['prior_result_hashes']=result_hashes(self.folder)
        updated=self.result();updated['language']='ja'
        save_result(self.workspace,'song',updated,request,replace_existing=True)
        self.assertFalse((self.folder/'word_lyrics_history').exists())
        self.assertIn('"language": "ja"',(self.folder/'word_lyrics.json').read_text(encoding='utf8'))
        self.assertEqual(load_selected(self.workspace,'song')[2]['source'],'word')
        request=inputs(self.workspace,'song'); request['prior_result_hashes']=result_hashes(self.folder)
        (self.folder/'word_lyrics.lrc').write_text('external edit',encoding='utf8')
        with self.assertRaises(ValueError): save_result(self.workspace,'song',updated,request,replace_existing=True)
        self.assertEqual((self.folder/'word_lyrics.lrc').read_text(encoding='utf8'),'external edit')

    def test_regeneration_rolls_back_existing_files_if_commit_fails(self):
        from unittest.mock import patch
        request=inputs(self.workspace,'song');save_result(self.workspace,'song',self.result(),request)
        before_json=(self.folder/'word_lyrics.json').read_bytes();before_lrc=(self.folder/'word_lyrics.lrc').read_bytes()
        request=inputs(self.workspace,'song');request['prior_result_hashes']=result_hashes(self.folder)
        with patch('app.plugins.word_lyrics.assets.save_lyric_state',side_effect=OSError('fixture')):
            with self.assertRaises(OSError): save_result(self.workspace,'song',self.result(),request,replace_existing=True)
        self.assertEqual((self.folder/'word_lyrics.json').read_bytes(),before_json)
        self.assertEqual((self.folder/'word_lyrics.lrc').read_bytes(),before_lrc)

    def test_regeneration_respects_changed_playback_source(self):
        request=inputs(self.workspace,'song');save_result(self.workspace,'song',self.result(),request)
        before=(self.folder/'word_lyrics.json').read_bytes()
        request=inputs(self.workspace,'song');request['prior_result_hashes']=result_hashes(self.folder)
        save_lyric_state(self.workspace,'song',{'source':'local','word_base_source':'local','offsets':{}})
        with self.assertRaises(ValueError): save_result(self.workspace,'song',self.result(),request,replace_existing=True)
        self.assertEqual((self.folder/'word_lyrics.json').read_bytes(),before)
        self.assertEqual(load_selected(self.workspace,'song')[2]['source'],'local')

if __name__ == '__main__': unittest.main()
