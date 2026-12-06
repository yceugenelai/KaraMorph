import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.song_folders import external_reference_ids, migrate_song, register_songs, song_folder
from app.storage import load_catalog, song_dir


class SongFolderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name)
        self.identifier = 'a' * 20
        self.old = self.workspace / 'songs' / self.identifier
        self.old.mkdir(parents=True)
        self.audio = self.old / 'style_jobs' / ('b' * 32) / 'output.wav'
        self.audio.parent.mkdir(parents=True)
        self.audio.write_bytes(b'audio')
        self.catalog = self.old / 'catalog.json'
        self.catalog.write_text(json.dumps({'variants': [{'id': 'v', 'audio_path': str(self.audio)}],
                                            'other': str(self.old) + '_elsewhere'}), encoding='utf-8')
        self.patch = patch('app.depth_cache.reindex_moved_directory')
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_migrates_paths_without_touching_audio_or_song_id(self):
        new = migrate_song(self.workspace, self.identifier, '歌 / title:*?')
        self.assertEqual(new.name, self.identifier + '_歌 _ title___')
        self.assertFalse(self.old.exists())
        catalog = load_catalog(self.workspace, self.identifier)
        self.assertEqual(Path(catalog['variants'][0]['audio_path']).read_bytes(), b'audio')
        self.assertEqual(catalog['other'], str(self.old) + '_elsewhere')
        self.assertEqual(song_dir(self.workspace, self.identifier), new)

    def test_migration_updates_saved_image_animation_choice(self):
        from app.animation_choices import load_choices, save_choices, image_mode
        image = self.old / 'assets' / 'images' / 'background.png'
        image.parent.mkdir(parents=True)
        image.write_bytes(b'image')
        save_choices(self.workspace, self.identifier, {str(image): 'mask'})
        new = migrate_song(self.workspace, self.identifier, 'name')
        self.assertEqual(image_mode(load_choices(self.workspace, self.identifier), new / 'assets/images/background.png'), 'mask')

    def test_new_song_gets_readable_name_but_legacy_is_kept_until_migration(self):
        register_songs(self.workspace, [{'id': self.identifier, 'title': 'name'}])
        self.assertEqual(song_folder(self.workspace, self.identifier), self.old)
        second = 'c' * 20
        register_songs(self.workspace, [{'id': second, 'title': 'same name'}])
        self.assertEqual(song_folder(self.workspace, second).name, second + '_same name')

    def test_conflict_or_invalid_json_preserves_legacy_folder(self):
        destination = self.old.with_name(self.identifier + '_name')
        destination.mkdir()
        with self.assertRaises(FileExistsError):
            migrate_song(self.workspace, self.identifier, 'name')
        self.assertTrue(self.audio.exists())
        destination.rmdir()
        (self.old / 'bad.json').write_text('{broken', encoding='utf-8')
        with self.assertRaises(ValueError):
            migrate_song(self.workspace, self.identifier, 'name')
        self.assertTrue(self.audio.exists())

    def test_interrupted_after_rename_finishes_on_next_access(self):
        replace = Path.replace
        def interrupted(path, target):
            if path.name.startswith('catalog.json.karamorph-'):
                raise OSError('interrupted')
            return replace(path, target)
        with patch.object(Path, 'replace', interrupted):
            with self.assertRaises(OSError):
                migrate_song(self.workspace, self.identifier, 'name')
        self.assertFalse(self.old.exists())
        recovered = song_folder(self.workspace, self.identifier)
        self.assertEqual(recovered.name, self.identifier + '_name')
        self.assertEqual(Path(load_catalog(self.workspace, self.identifier)['variants'][0]['audio_path']).read_bytes(), b'audio')
        self.assertFalse(list((self.workspace / 'songs').glob('.karamorph-migrate-*.json')))

    def test_missing_staged_metadata_is_recreated_only_from_unchanged_original(self):
        replace = Path.replace
        def interrupted(path, target):
            if path.name.startswith('catalog.json.karamorph-'):
                raise OSError('interrupted')
            return replace(path, target)
        with patch.object(Path, 'replace', interrupted):
            with self.assertRaises(OSError):
                migrate_song(self.workspace, self.identifier, 'name')
        moved = self.workspace / 'songs' / (self.identifier + '_name')
        for temp in moved.glob('catalog.json.karamorph-*.tmp'):
            temp.unlink()
        recovered = song_folder(self.workspace, self.identifier)
        self.assertEqual(Path(load_catalog(self.workspace, self.identifier)['variants'][0]['audio_path']).read_bytes(), b'audio')
        self.assertEqual(recovered, moved)

    def test_missing_staged_metadata_does_not_overwrite_later_edits(self):
        replace = Path.replace
        def interrupted(path, target):
            if path.name.startswith('catalog.json.karamorph-'):
                raise OSError('interrupted')
            return replace(path, target)
        with patch.object(Path, 'replace', interrupted):
            with self.assertRaises(OSError):
                migrate_song(self.workspace, self.identifier, 'name')
        moved = self.workspace / 'songs' / (self.identifier + '_name')
        for temp in moved.glob('catalog.json.karamorph-*.tmp'):
            temp.unlink()
        (moved / 'catalog.json').write_text('{"user_edit": true}', encoding='utf-8')
        with self.assertRaises(ValueError):
            song_folder(self.workspace, self.identifier)
        self.assertEqual(json.loads((moved / 'catalog.json').read_text()), {'user_edit': True})

    def test_changed_staging_file_cannot_overwrite_original(self):
        replace = Path.replace
        def interrupted(path, target):
            if path.name.startswith('catalog.json.karamorph-'):
                raise OSError('interrupted')
            return replace(path, target)
        with patch.object(Path, 'replace', interrupted):
            with self.assertRaises(OSError):
                migrate_song(self.workspace, self.identifier, 'name')
        moved = self.workspace / 'songs' / (self.identifier + '_name')
        next(moved.glob('catalog.json.karamorph-*.tmp')).write_text('{"bad": true}')
        with self.assertRaisesRegex(ValueError, 'Staged song metadata changed'):
            song_folder(self.workspace, self.identifier)
        self.assertIn('variants', json.loads((moved / 'catalog.json').read_text()))

    def test_locked_legacy_folder_remains_available_until_next_migration(self):
        with patch.object(Path, 'rename', side_effect=PermissionError('locked')):
            with self.assertRaises(PermissionError):
                migrate_song(self.workspace, self.identifier, 'name')
        self.assertEqual(song_folder(self.workspace, self.identifier), self.old)
        self.assertTrue(Path(load_catalog(self.workspace, self.identifier)['variants'][0]['audio_path']).is_file())

    def test_external_song_references_prevent_migration(self):
        other = self.workspace / 'songs' / ('c' * 20)
        other.mkdir()
        (other / 'catalog.json').write_text(json.dumps({'audio_path': str(self.audio)}), encoding='utf-8')
        self.assertIn(self.identifier, external_reference_ids(self.workspace))
        with self.assertRaisesRegex(ValueError, 'Another song'):
            migrate_song(self.workspace, self.identifier, 'name', external_reference_ids(self.workspace))
        with self.assertRaisesRegex(ValueError, 'Another song'):
            migrate_song(self.workspace, self.identifier, 'name')
        self.assertTrue(self.audio.exists())
