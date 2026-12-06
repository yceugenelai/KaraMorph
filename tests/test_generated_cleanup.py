import json
from pathlib import Path
import tempfile
import unittest

from app.generated_cleanup import find_unused_jobs, remove_unused_jobs


class GeneratedCleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name)
        self.root = self.workspace / 'songs' / 'song'
        self.jobs = []
        for folder, letter in [('separation_jobs', 'a'), ('separation_jobs', 'b'),
                               ('style_jobs', 'c'), ('fx_jobs', 'd')]:
            path = self.root / folder / (letter * 32)
            path.mkdir(parents=True)
            (path / 'output.wav').write_bytes(letter.encode())
            self.jobs.append(path)
        (self.root / 'catalog.json').write_text(json.dumps({
            'variants': [{'audio_path': str(self.jobs[2] / 'output.wav')}]}), encoding='utf-8')
        (self.jobs[2] / 'manifest.json').write_text(json.dumps({'source': str(self.jobs[1] / 'output.wav')}), encoding='utf-8')
        recordings = self.root / 'recordings' / 'take'
        recordings.mkdir(parents=True)
        (recordings / 'microphone.wav').write_bytes(b'recording')

    def test_only_unreferenced_jobs_are_offered(self):
        unused = find_unused_jobs(self.workspace, 'song')
        self.assertEqual({row['path'] for row in unused}, {self.jobs[0], self.jobs[3]})
        remove_unused_jobs(self.workspace, 'song', [row['path'] for row in unused])
        self.assertTrue(self.jobs[1].exists())
        self.assertTrue(self.jobs[2].exists())
        self.assertTrue((self.root / 'recordings/take/microphone.wav').exists())

    def test_rechecks_before_delete(self):
        unused = find_unused_jobs(self.workspace, 'song')
        (self.root / 'catalog.json').write_text(json.dumps({'audio_path': str(self.jobs[0] / 'output.wav')}), encoding='utf-8')
        with self.assertRaises(ValueError):
            remove_unused_jobs(self.workspace, 'song', [self.jobs[0]])
        self.assertTrue(self.jobs[0].exists())

    def test_unreadable_metadata_prevents_cleanup(self):
        (self.root / 'catalog.json').write_text('{broken', encoding='utf-8')
        with self.assertRaises(ValueError):
            find_unused_jobs(self.workspace, 'song')
        self.assertTrue(all(path.exists() for path in self.jobs))

    def test_other_song_metadata_also_protects_referenced_job(self):
        other = self.workspace / 'songs' / 'other'
        other.mkdir()
        (other / 'catalog.json').write_text(json.dumps({'source': str(self.jobs[0] / 'output.wav')}), encoding='utf-8')
        unused = find_unused_jobs(self.workspace, 'song')
        self.assertEqual({row['path'] for row in unused}, {self.jobs[3]})
