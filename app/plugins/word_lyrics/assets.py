"""Separate word-timed assets from existing manual and line-synced lyrics."""
import hashlib
import json
import uuid
from pathlib import Path

from app.i18n import t
from app.lyrics import assets_dir, load_lyric_state, parse_lrc, parse_word_lyrics, save_lyric_state
from app.storage import load_catalog

WORD_JSON = 'word_lyrics.json'
WORD_LRC = 'word_lyrics.lrc'


def detect_language(lines):
    """Recognize only unambiguous Japanese kana or Latin-only English."""
    text = ''.join(line.get('text', '') for line in lines)
    kana = sum('\u3040' <= c <= '\u30ff' or '\uff66' <= c <= '\uff9f' for c in text)
    han = sum('\u3400' <= c <= '\u9fff' for c in text)
    latin = sum(c.isascii() and c.isalpha() for c in text)
    if kana >= 3: return 'ja'
    if kana == 0 and han == 0 and latin >= 4: return 'en'
    return None


def result_hashes(folder):
    hashes = []
    for name in (WORD_JSON, WORD_LRC):
        path = folder/name
        hashes.append(hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None)
    return tuple(hashes)


def save_edits(workspace, song_id, data, expected_hashes):
    """Save edited timings and their LRC together, without changing the selected source."""
    from app.plugins.word_lyrics.export import build_line, timestamp
    folder = assets_dir(workspace, song_id)
    if result_hashes(folder) != expected_hashes:
        raise ValueError(t('逐字歌詞在處理期間已變更，未套用結果'))
    parse_word_lyrics(data)
    duration = data['audio_duration_ms']
    encoded = []
    for line in data['lines']:
        segments = line['segments']
        encoded.append(build_line(line['text'], segments, duration) if segments else
                       f"[{timestamp(line['hint_start_ms'])}]{line['text']}")
    paths = [folder/WORD_JSON, folder/WORD_LRC]
    previous = {path: path.read_bytes() if path.is_file() else None for path in paths}
    temporary = [folder/(path.name + '.' + uuid.uuid4().hex + '.tmp') for path in paths]
    changed = []
    try:
        temporary[0].write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
        temporary[1].write_text('\n'.join(encoded) + '\n', encoding='utf-8')
        for temp, path in zip(temporary, paths):
            temp.replace(path)
            changed.append(path)
    except Exception:
        for path in changed:
            if previous[path] is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(previous[path])
        raise
    finally:
        for temp in temporary:
            temp.unlink(missing_ok=True)
    return result_hashes(folder)


def inputs(workspace, song_id):
    folder = assets_dir(workspace, song_id)
    state = load_lyric_state(workspace, song_id)
    selected_source = state.get('source', 'manual')
    source = selected_source
    if source == 'word': source = state.get('word_base_source')
    if source not in {'local', 'lrclib'}:
        raise ValueError(t('需要選用有逐行時間的 LRC 歌詞'))
    path = folder / ('local.lrc' if source == 'local' else 'lrclib.lrc')
    if not path.is_file(): raise ValueError(t('找不到選用的逐行 LRC'))
    content = path.read_text(encoding='utf-8-sig')
    timeline = parse_lrc(content)
    lines = [{'start_ms':ms, 'text':text} for ms,text in zip(timeline.times,timeline.lines) if text.strip()]
    if not lines: raise ValueError(t('逐行 LRC 沒有歌詞'))
    if any(line['start_ms'] < 0 or (i and line['start_ms'] <= lines[i-1]['start_ms']) for i, line in enumerate(lines)):
        raise ValueError(t('逐行 LRC 時間必須為非負且依序遞增'))
    catalog = load_catalog(workspace, song_id)
    manifest = (catalog.get('separation') or {}).get('manifest') or {}
    vocal_path = (manifest.get('stems') or {}).get('vocals')
    if not vocal_path or not Path(vocal_path).is_file(): raise ValueError(t('需要先分離人聲'))
    vocal = Path(vocal_path)
    stat = vocal.stat()
    return {'source':source, 'selected_source':selected_source, 'lyrics_path':path, 'lyrics_hash':hashlib.sha256(content.encode('utf-8')).hexdigest(),
            'vocal':vocal, 'vocal_signature':(stat.st_size, stat.st_mtime_ns), 'lines':lines}


def save_result(workspace, song_id, data, request, replace_existing=False):
    folder = assets_dir(workspace, song_id)
    originals = [folder/WORD_JSON, folder/WORD_LRC]
    if any(path.exists() for path in originals) and not replace_existing:
        raise FileExistsError(t('已有逐字歌詞，未覆寫'))
    if replace_existing and result_hashes(folder) != request.get('prior_result_hashes'):
        raise ValueError(t('逐字歌詞在處理期間已變更，未套用結果'))
    # Guard against changing the input or selected lyric source while the worker runs.
    current = inputs(workspace, song_id)
    if (current['source'] != request['source'] or current['selected_source'] != request['selected_source'] or current['lyrics_hash'] != request['lyrics_hash'] or
            current['vocal'].resolve() != request['vocal'].resolve() or current['vocal_signature'] != request['vocal_signature']):
        raise ValueError(t('來源已變更，未套用結果'))
    lrc = data.get('lrc')
    if not isinstance(lrc, str) or not lrc.strip() or data.get('schema_version') != 1:
        raise ValueError(t('逐字歌詞輸出無效'))
    timeline = parse_word_lyrics(data)
    if timeline.lines != [line['text'] for line in request['lines']]:
        raise ValueError(t('逐字歌詞內容與原歌詞不一致'))
    if not any(timeline.segments):
        raise ValueError(t('無法產生有效的逐字時間'))
    state = load_lyric_state(workspace, song_id)
    saved = dict(data)
    saved.pop('lrc')
    saved['base_source'] = request['source']
    saved['base_lyrics_hash'] = request['lyrics_hash']
    saved['vocal_signature'] = {'size': request['vocal_signature'][0], 'mtime_ns': request['vocal_signature'][1]}
    # Keep previous bytes only during the transaction to recover from errors.
    # Successful regeneration retains the latest version only.
    previous = {path: path.read_bytes() if path.is_file() else None for path in originals}
    temporary_json = folder/(WORD_JSON + '.' + uuid.uuid4().hex + '.tmp')
    temporary_lrc = folder/(WORD_LRC + '.' + uuid.uuid4().hex + '.tmp')
    changed = []
    try:
        with temporary_json.open('x', encoding='utf-8', newline='\n') as f:
            json.dump(saved, f, ensure_ascii=False, indent=2, allow_nan=False)
        with temporary_lrc.open('x', encoding='utf-8', newline='\n') as f: f.write(lrc)
        temporary_json.replace(folder/WORD_JSON)
        changed.append(folder/WORD_JSON)
        temporary_lrc.replace(folder/WORD_LRC)
        changed.append(folder/WORD_LRC)
        state['word_base_source'] = request['source']
        state['source'] = 'word'
        save_lyric_state(workspace, song_id, state)
    except Exception:
        for path in changed:
            if previous[path] is None:
                path.unlink(missing_ok=True)
            else:
                rollback = folder/(path.name + '.' + uuid.uuid4().hex + '.tmp')
                try:
                    rollback.write_bytes(previous[path])
                    rollback.replace(path)
                finally:
                    rollback.unlink(missing_ok=True)
        raise
    finally:
        temporary_json.unlink(missing_ok=True)
        temporary_lrc.unlink(missing_ok=True)
