import copy
import unittest
from types import SimpleNamespace

from app.plugins.word_lyrics.colors import DEFAULT_WORD_HIGHLIGHT_COLOR, word_highlight_color
from app.plugins.word_lyrics.display import display_segments
from app.plugins.word_lyrics.engine import align_lines
from app.plugins.word_lyrics.export import build_line, quantize_segments
from app.plugins.word_lyrics.timing import map_line


class WordColorTest(unittest.TestCase):
    def test_color_validation_and_default(self):
        self.assertEqual(DEFAULT_WORD_HIGHLIGHT_COLOR,'#69b9ff')
        self.assertEqual(word_highlight_color('#ABC123'),'#abc123')
        for invalid in (None,'white','#fff','#abcd00ff','#badxxx','red; color: black'):
            self.assertEqual(word_highlight_color(invalid),DEFAULT_WORD_HIGHLIGHT_COLOR)


class WordDisplayTest(unittest.TestCase):
    def setUp(self):
        self.line={'hint_start_ms':3000,'window_start_ms':2200,'segments':[
            {'text':'A','start_ms':2200,'end_ms':3000,'source':'model'},
            {'text':'B','start_ms':3000,'end_ms':5200,'source':'model'}]}

    def test_edge_pinned_line_is_estimated_from_hint_without_changing_data(self):
        original=copy.deepcopy(self.line)
        result=display_segments(self.line,5000,10000)
        self.assertEqual(self.line,original)
        self.assertEqual(result[0]['start_ms'],3000)
        self.assertLessEqual(result[-1]['end_ms'],5000)
        self.assertTrue(all(x['source']=='estimated' for x in result))
        self.assertTrue(all(x['start_ms']<x['end_ms'] for x in result))

    def test_non_edge_and_retried_lines_are_unchanged(self):
        self.line['window_start_ms']=2000
        self.assertIs(display_segments(self.line,5000,10000),self.line['segments'])

    def test_two_quantized_steps_from_window_still_counts_as_edge(self):
        self.line['segments'][0]['start_ms']=2360
        self.assertEqual(display_segments(self.line,5000,10000)[0]['start_ms'],3000)
        self.line['window_start_ms']=2200;self.line['edge_retry']=True
        self.assertIs(display_segments(self.line,5000,10000),self.line['segments'])

    def test_cannot_fit_does_not_invent_invalid_intervals(self):
        self.assertIs(display_segments(self.line,3010,10000),self.line['segments'])


class FakeAudio:
    def __len__(self): return 1000
    def __getitem__(self, item): return self

class FakeModel:
    def align(self, *, audio, text, language):
        return [[SimpleNamespace(text='君',start_time=1,end_time=1.5),
                 SimpleNamespace(text='歌',start_time=2,end_time=2.5)]]

class WordEngineTest(unittest.TestCase):
    def test_known_text_preserved_and_provenance_written(self):
        result,lrc=align_lines(FakeAudio(),100,[{'start_ms':1000,'text':'君の歌'}],FakeModel(),'ja')
        line=result['lines'][0]
        self.assertEqual(''.join(x['text'] for x in line['segments']),'君の歌')
        self.assertIn('estimated',[x['source'] for x in line['segments']])
        self.assertIn('の',lrc)

    def test_duplicate_and_out_of_range_hints_are_rejected(self):
        lines=[{'start_ms':1000,'text':'a'},{'start_ms':1000,'text':'a'}]
        with self.assertRaises(ValueError): align_lines(FakeAudio(),100,lines,FakeModel(),'en')

    def test_model_line_after_next_hint_is_estimated_in_original_window(self):
        class LateModel:
            def __init__(self): self.calls=0
            def align(self, *, audio, text, language):
                self.calls+=1
                if self.calls==1: return [[SimpleNamespace(text=text,start_time=2.81,end_time=2.89)]]
                return [[SimpleNamespace(text=text,start_time=.1,end_time=.7)]]
        lines=[{'start_ms':1000,'text':'歌'},{'start_ms':3000,'text':'声'}]
        result,_=align_lines(FakeAudio(),100,lines,LateModel(),'ja')
        first,second=result['lines']
        self.assertEqual(first['segments'][0]['source'],'estimated')
        self.assertEqual(first['segments'][0]['start_ms'],1000)
        self.assertTrue(first['warnings'])
        self.assertLessEqual(first['segments'][0]['start_ms'],second['segments'][0]['start_ms'])
        self.assertEqual(first['model_tokens'][0]['start_ms'],3010)

    def test_window_edge_retries_from_line_hint(self):
        class EdgeModel:
            def __init__(self): self.calls=0
            def align(self, *, audio, text, language):
                self.calls+=1
                start=0 if self.calls==1 else .12
                return [[SimpleNamespace(text=text,start_time=start,end_time=start+.5)]]
        model=EdgeModel()
        result,_=align_lines(FakeAudio(),100,[{'start_ms':1000,'text':'歌詞'}],model,'ja')
        line=result['lines'][0]
        self.assertEqual(model.calls,2)
        self.assertTrue(line['edge_retry'])
        self.assertEqual(line['initial_model_tokens'][0]['start_ms'],200)
        self.assertEqual(line['segments'][0]['start_ms'],1120)


class WordExportTest(unittest.TestCase):
    def test_original_and_provenance_survive(self):
        segments=quantize_segments([{'text':'君、','start':1.0,'end':1.5,'source':'model'},
                                    {'text':'の歌','start':1.5,'end':2.0,'source':'estimated'}],3000)
        self.assertEqual(build_line('君、の歌',segments,3000),'[00:01.00]<00:01.00>君、<00:01.50>の歌<00:02.00>')
        self.assertEqual([x['source'] for x in segments],['model','estimated'])

    def test_rejects_overlaps_missing_text_and_literal_timestamp(self):
        segment={'text':'歌','start_ms':100,'end_ms':200,'source':'model'}
        with self.assertRaises(ValueError): build_line('別', [segment], 1000)
        with self.assertRaises(ValueError): build_line('歌<00:01.00>', [segment], 1000)
        with self.assertRaises(ValueError): build_line('歌歌', [segment,segment], 1000)


class WordTimingTest(unittest.TestCase):
    def test_missing_words_keep_original_and_are_estimated(self):
        tokens = [{'text':'君', 'start_seconds':.2, 'end_seconds':1},
                  {'text':'歌', 'start_seconds':2, 'end_seconds':3}]
        parts = map_line('「君の歌！」', tokens, 0, 4)
        self.assertEqual(''.join(p['text'] for p in parts), '「君の歌！」')
        missing = next(p for p in parts if 'の' in p['text'])
        self.assertEqual((missing['source'], missing['start'], missing['end']), ('estimated', 1, 2))

    def test_exact_model_with_zero_duration(self):
        tokens = [{'text':'君', 'start_seconds':.2, 'end_seconds':1},
                  {'text':'の', 'start_seconds':1, 'end_seconds':1},
                  {'text':'歌', 'start_seconds':2, 'end_seconds':3}]
        parts = map_line('君の歌', tokens, 0, 4)
        self.assertEqual([p['source'] for p in parts], ['model', 'estimated', 'model'])
        self.assertTrue(all(p['start'] < p['end'] for p in parts))

    def test_audio_changes_estimate_and_preserves_text(self):
        flat = map_line('あい', [], 0, 4)
        audio = map_line('あい', [], 0, 4, [1, 0, 0, 0], 1)
        self.assertNotEqual(flat[0]['end'], audio[0]['end'])
        self.assertEqual(''.join(p['text'] for p in audio), 'あい')

    def test_invalid_interval_rejected(self):
        with self.assertRaises(ValueError): map_line('歌', [], 2, 1)


if __name__ == '__main__':
    unittest.main()
