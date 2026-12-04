"""Isolated alignment worker logic; does not modify lyric sources or application state."""
import math
import time
from app.plugins.word_lyrics.export import build_line, quantize_segments, timestamp
from app.plugins.word_lyrics.timing import map_line


def align_lines(audio, rate, lines, model, language, energy=None, progress=None):
    """Align known, timed original lines using one already-loaded local model.

    `lines` are canonical original-audio milliseconds from the application parser.
    A failed or ambiguous segment remains a plain line and is reported.
    """
    if not rate or not len(audio) or not lines:
        raise ValueError('audio and timed lyrics are required')
    duration = len(audio) / rate
    duration_ms = round(duration * 1000)
    previous = -1
    for line in lines:
        ms = line.get('start_ms')
        if not isinstance(ms, int) or isinstance(ms, bool) or not 0 <= ms < duration_ms or ms <= previous:
            raise ValueError('line timestamps must be strictly increasing within the audio')
        if not isinstance(line.get('text'), str):
            raise ValueError('invalid lyric line')
        previous = ms
    lang = {'ja':'Japanese', 'en':'English', 'zh':'Chinese'}.get(language)
    if not lang:
        raise ValueError('unsupported language')
    rows, lrc, model_successes = [], [], 0
    previous_line_start = -1
    started = time.monotonic()
    for i, line in enumerate(lines):
        hint = line['start_ms'] / 1000
        next_hint = lines[i+1]['start_ms']/1000 if i+1 < len(lines) else duration
        start = max(0, hint - .8)
        end = min(duration, next_hint + .8, hint + 30)
        warnings, raw, initial_raw, edge_retry = [], [], None, False
        try:
            result = model.align(audio=(audio[int(start*rate):int(end*rate)], rate),
                                 text=line['text'], language=lang)[0]
            raw = [{'text': token.text, 'start_seconds': float(token.start_time) + start,
                    'end_seconds': float(token.end_time) + start} for token in result]
            model_successes += 1
        except Exception as error:
            warnings.append(f'model inference failed: {type(error).__name__}: {error}')
        # A timestamp pinned to the beginning of the padded window is often
        # the preceding lyric, not the line being aligned. Retry this case at
        # the line hint; keep the initial model result for diagnostics.
        if (raw and hint-start >= .5 and math.isfinite(raw[0]['start_seconds']) and
                abs(raw[0]['start_seconds']-start) <= .165 and hint < end):
            edge_retry, initial_raw = True, raw
            retry_start = int(hint*rate)/rate
            try:
                result = model.align(audio=(audio[int(hint*rate):int(end*rate)], rate),
                                     text=line['text'], language=lang)[0]
                raw = [{'text': token.text, 'start_seconds': float(token.start_time) + retry_start,
                        'end_seconds': float(token.end_time) + retry_start} for token in result]
                warnings.append('模型結果貼近搜尋視窗起點，已從逐行時間重試')
            except Exception as error:
                raw = []
                warnings.append(f'line-boundary retry failed: {type(error).__name__}: {error}')
        valid = [x for x in raw if isinstance(x['start_seconds'], (int, float)) and
                 x['start_seconds'] >= 0 and x['end_seconds'] > x['start_seconds']]
        interval_start = max(0, min(hint, valid[0]['start_seconds'] if valid else hint))
        interval_end = min(duration, next_hint if next_hint > interval_start else hint + 8)
        if valid:
            interval_end = max(interval_end, min(duration, valid[-1]['end_seconds']))
        if interval_end <= interval_start:
            interval_end = min(duration, interval_start + 1)
        try:
            parts = map_line(line['text'], raw, interval_start, interval_end, energy)
            segments = quantize_segments(parts, duration_ms)
            # A line whose model time reaches the following line is a wrong
            # segment, even if its timestamps are individually well formed.
            if segments and (segments[0]['start_ms'] >= round(next_hint*1000) or
                             segments[0]['start_ms'] < previous_line_start):
                warnings.append('模型行時間錯位，改用原行時間與音訊估算')
                fallback_end = min(duration, next_hint, hint + 8)
                parts = map_line(line['text'], [], hint, fallback_end, energy)
                segments = quantize_segments(parts, duration_ms)
                if segments[0]['start_ms'] < previous_line_start:
                    raise ValueError('無法建立遞增的行時間')
            encoded = build_line(line['text'], segments, duration_ms)
        except ValueError as error:
            if 'ambiguous literal timestamp' in str(error):
                raise
            warnings.append(str(error))
            segments = []
            encoded = f"[{timestamp(line['start_ms'])}]{line['text']}"
        current_start = segments[0]['start_ms'] if segments else line['start_ms']
        if current_start < previous_line_start:
            raise ValueError('無法建立遞增的行時間')
        previous_line_start = current_start
        rows.append({'text':line['text'], 'hint_start_ms':line['start_ms'],
                     'segments':segments, 'warnings':warnings,
                     'window_start_ms':round(start*1000), 'window_end_ms':round(end*1000),
                     'edge_retry':edge_retry,
                     'initial_model_tokens':None if initial_raw is None else [{'text':x['text'],
                         'start_ms':round(x['start_seconds']*1000) if math.isfinite(x['start_seconds']) else None,
                         'end_ms':round(x['end_seconds']*1000) if math.isfinite(x['end_seconds']) else None} for x in initial_raw],
                     'model_tokens':[{'text':x['text'],
                         'start_ms':round(x['start_seconds']*1000) if math.isfinite(x['start_seconds']) else None,
                         'end_ms':round(x['end_seconds']*1000) if math.isfinite(x['end_seconds']) else None} for x in raw]})
        lrc.append(encoded)
        if progress:
            progress(i + 1, len(lines))
    if not model_successes:
        raise ValueError('所有行的模型對齊均失敗')
    return {'schema_version':1, 'audio_duration_ms':duration_ms, 'language':language,
            'lines':rows, 'elapsed_seconds':time.monotonic()-started}, '\n'.join(lrc) + '\n'
