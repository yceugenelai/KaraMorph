"""Local lyric sources and original-timeline LRC lookup; no playback networking."""

from app.i18n import t
from bisect import bisect_right
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re

from app.storage import atomic_json, song_dir

STAMP = re.compile(r'\[(\d+):([0-5]\d)(?:[.:](\d{1,3}))?\]')
META = re.compile(r'^\[(?!offset:)[a-z][a-z0-9_-]*:.*\]$', re.I)


@dataclass
class Timeline:
    times: list[int]
    lines: list[str]

    def index_at(self, position_ms: int, speed: float = 1.0, delay_ms: int = 0) -> int:
        return bisect_right(self.times, (position_ms - delay_ms) * speed) - 1


@dataclass
class WordTimeline(Timeline):
    segments: list[list[dict]]

    def index_at(self, position_ms: int, speed: float = 1.0, delay_ms: int = 0) -> int:
        original_ms = (position_ms - delay_ms) * speed
        index = bisect_right(self.times, original_ms) - 1
        # Adjacent lines may overlap; keep the prior line visible until its
        # final segment ends, while the canvas can highlight the next line too.
        if index > 0 and self.segments[index-1]:
            previous_end = self.segments[index-1][-1]['end_ms']
            if self.times[index] < previous_end <= self.times[index] + 1000 and original_ms < previous_end:
                return index - 1
        return index


def parse_word_lyrics(data):
    from app.plugins.word_lyrics.display import display_segments
    if not isinstance(data, dict) or data.get('schema_version') != 1 or not isinstance(data.get('lines'), list):
        raise ValueError('逐字歌詞格式無效')
    duration = data.get('audio_duration_ms')
    if not isinstance(duration, int) or isinstance(duration, bool) or duration <= 0:
        raise ValueError('逐字歌詞音訊長度無效')
    times, lines, all_segments = [], [], []
    for line_index, line in enumerate(data['lines']):
        if not isinstance(line, dict):
            raise ValueError('逐字歌詞內容無效')
        text, segments, hint = line.get('text'), line.get('segments'), line.get('hint_start_ms')
        if not isinstance(text, str) or not isinstance(segments, list) or not isinstance(hint, int) or isinstance(hint, bool):
            raise ValueError('逐字歌詞內容無效')
        if any(not isinstance(token, dict) or not isinstance(token.get('text'), str) for token in segments):
            raise ValueError('逐字歌詞片段無效')
        if segments and ''.join(x.get('text','') for x in segments) != text:
            raise ValueError('逐字歌詞與原文不一致')
        last = 0
        for token in segments:
            start, end = token.get('start_ms'), token.get('end_ms')
            if (not isinstance(start, int) or isinstance(start, bool) or not isinstance(end, int) or isinstance(end, bool) or
                start < last or end <= start or end > duration or
                token.get('source') not in {'model','estimated'}):
                raise ValueError('逐字歌詞時間無效')
            last = end
        next_line = data['lines'][line_index + 1] if line_index + 1 < len(data['lines']) else None
        next_hint = next_line.get('hint_start_ms') if isinstance(next_line, dict) else None
        segments = display_segments(line, next_hint, duration)
        # Reveal the line at its hint or first segment, whichever comes first;
        # highlighting still uses the segment times.
        start = min(hint, segments[0]['start_ms']) if segments else hint
        if not 0 <= start < duration or (times and start < times[-1]):
            raise ValueError('逐字歌詞行時間無效')
        times.append(start); lines.append(text); all_segments.append(segments)
    if not times:
        raise ValueError('逐字歌詞為空')
    return WordTimeline(times, lines, all_segments)


def parse_lrc(text: str) -> Timeline:
    entries, errors, offset = [], [], 0
    for number, raw in enumerate(text.lstrip('\ufeff').splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        match = re.fullmatch(r'\[offset:([+-]?\d+)\]', line, re.I)
        if match:
            offset = int(match[1])
            continue
        if META.fullmatch(line):
            continue
        stamps = list(STAMP.finditer(line))
        # Only consecutive leading timestamps are accepted; never render bad tags.
        prefix = ''.join(m.group() for m in stamps)
        if not stamps or not line.startswith(prefix):
            errors.append(str(number))
            continue
        lyric = line[len(prefix):].strip()
        if (lyric.startswith('[') and re.match(r'\[\d', lyric)) or re.search(r'<\d+:\d', lyric):
            errors.append(str(number))
            continue
        for stamp in stamps:
            minute, second, fraction = stamp.groups()
            ms = (int(minute) * 60 + int(second)) * 1000 + int((fraction or '').ljust(3, '0'))
            entries.append((ms, lyric))
    if errors:
        raise ValueError(t('LRC 格式無法解析，請檢查第 ') + '、'.join(errors[:8]) + t(' 行'))
    if not entries:
        raise ValueError(t('沒有有效的 LRC 逐行時間戳'))
    # Positive LRC offset advances lyrics; user delay is separately in playback ms.
    entries.sort(key=lambda entry: entry[0])
    return Timeline([ms - offset for ms, _ in entries], [line for _, line in entries])


def plain_from_lrc(text: str) -> str:
    lines = []
    for raw in text.splitlines():
        if META.fullmatch(raw.strip()) or re.fullmatch(r'\[offset:.*\]', raw.strip(), re.I):
            continue
        lines.append(re.sub(r'\[[^\]]*\]', '', raw).strip())
    return '\n'.join(lines)


def assets_dir(workspace: Path, song_id: str) -> Path:
    return song_dir(workspace, song_id) / 'assets'


def load_lyric_state(workspace: Path, song_id: str) -> dict:
    path = assets_dir(workspace, song_id) / 'lyric_sources.json'
    state = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {'source': 'manual', 'offsets': {}}
    if not isinstance(state, dict) or state.get('source', 'manual') not in {'manual', 'downloaded', 'lrclib', 'local', 'word'}:
        raise ValueError(t('歌詞來源設定無效'))
    offsets = state.get('offsets', {})
    if not isinstance(offsets, dict) or any(not isinstance(value, int) for value in offsets.values()):
        raise ValueError(t('歌詞時間偏移設定無效'))
    return state


def save_lyric_state(workspace: Path, song_id: str, state: dict):
    atomic_json(assets_dir(workspace, song_id) / 'lyric_sources.json', state)


def save_delay(workspace: Path, song_id: str, variant_id: str, delay_ms: int):
    state = load_lyric_state(workspace, song_id)
    state.setdefault('offsets', {})[variant_id] = delay_ms
    save_lyric_state(workspace, song_id, state)


def load_selected(workspace: Path, song_id: str):
    """Return plain text, timeline (if valid), state and a visible fallback reason."""
    folder = assets_dir(workspace, song_id)
    state = load_lyric_state(workspace, song_id)
    source = state.get('source', 'manual')
    if source == 'word':
        path = folder / 'word_lyrics.json'
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            timeline = parse_word_lyrics(data)
            return '\n'.join(timeline.lines), timeline, state, ''
        except (OSError, ValueError, TypeError, KeyError) as error:
            fallback = dict(state, source=state.get('word_base_source', 'manual'))
            name = {'local':'local.lrc', 'lrclib':'lrclib.lrc', 'manual':'lyrics.txt', 'downloaded':'lrclib.txt'}.get(fallback['source'], 'lyrics.txt')
            original = folder/name
            text = original.read_text(encoding='utf-8-sig') if original.is_file() else ''
            try:
                timeline = parse_lrc(text) if fallback['source'] in {'local','lrclib'} else None
            except ValueError:
                timeline = None
            return plain_from_lrc(text) if timeline else text, timeline, state, t('逐字歌詞無法讀取；使用原歌詞：{p0}', p0=error)
    name = {'manual': 'lyrics.txt', 'downloaded': 'lrclib.txt',
            'lrclib': 'lrclib.lrc', 'local': 'local.lrc'}.get(source, 'lyrics.txt')
    path = folder / name
    text = path.read_text(encoding='utf-8-sig') if path.is_file() else ''
    if source in {'lrclib', 'local'}:
        try:
            return plain_from_lrc(text), parse_lrc(text), state, ''
        except ValueError as error:
            return plain_from_lrc(text), None, state, t('{p0}；暫用純文字估算字幕。', p0=error)
    return text, None, state, ''


def effective_speed(variant_id: str, variants: list[dict]) -> float:
    by_id = {row['id']: row for row in variants}
    speed, seen = 1.0, set()
    current = variant_id
    while current not in {None, 'original', 'instrumental'}:
        if current in seen:
            raise ValueError(t('版本來源鏈有循環，無法換算歌詞時間'))
        seen.add(current)
        row = by_id.get(current)
        if row is None:
            raise ValueError(t('版本來源缺失，無法換算歌詞時間'))
        if row.get('kind') == 'fx':
            try:
                value = float(row.get('speed', 1))
            except (TypeError, ValueError):
                raise ValueError(t('版本速度無效，無法換算歌詞時間')) from None
            if not math.isfinite(value) or value <= 0:
                raise ValueError(t('版本速度無效，無法換算歌詞時間'))
            speed *= value
        current = row.get('source_id')
    if not math.isfinite(speed) or speed <= 0:
        raise ValueError(t('累積版本速度無效'))
    return speed


def lyric_status(workspace: Path, song_id: str) -> tuple[str, str]:
    """Describe the selected playback source, without any network requests."""
    try:
        text, timeline, state, warning = load_selected(workspace, song_id)
    except (OSError, ValueError) as error:
        return t('⚠ 無法讀取'), str(error)
    source = state.get('source', 'manual')
    name = {'manual': t('人工'), 'downloaded': 'LRCLIB', 'lrclib': 'LRCLIB', 'local': t('本機 LRC'), 'word': t('逐字歌詞')}[source]
    if not text.strip():
        return t('○ 無歌詞'), warning or t('目前選用「{p0}」，尚無歌詞內容。可按素材新增或切換來源。', p0=name)
    mode = t('同步') if timeline else t('純文字')
    label = f'{name} · {mode}'
    if warning:
        label = '⚠ ' + label
    return label, warning or t('目前唱歌使用：{p0}。同首歌曲各版本共用歌詞來源，可在素材切換。', p0=label)
