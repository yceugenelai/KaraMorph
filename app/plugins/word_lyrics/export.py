"""Versioned, editable word-timing data and Enhanced LRC serialization."""
import math
import re


def timestamp(ms):
    if not isinstance(ms, int) or ms < 0:
        raise ValueError('invalid timestamp')
    centiseconds = (ms + 5) // 10
    return f'{centiseconds // 6000:02d}:{centiseconds // 100 % 60:02d}.{centiseconds % 100:02d}'


def build_line(text, segments, duration_ms):
    """Validate before formatting; do not silently change original lyric text."""
    if re.search(r'(?:\[|<)\d+:\d{2}(?:[.:]\d+)?(?:\]|>)', text):
        raise ValueError('lyric contains an ambiguous literal timestamp')
    if not segments or ''.join(x.get('text', '') for x in segments) != text:
        raise ValueError('segments do not reconstruct original lyric')
    previous = 0
    for segment in segments:
        start, end = segment.get('start_ms'), segment.get('end_ms')
        if (not isinstance(start, int) or isinstance(start, bool) or
            not isinstance(end, int) or isinstance(end, bool) or
            start < previous or end <= start or end > duration_ms):
            raise ValueError('invalid or overlapping word timings')
        if segment.get('source') not in {'model', 'estimated'}:
            raise ValueError('invalid timing source')
        previous = end
    tags = ''.join(f"<{timestamp(x['start_ms'])}>{x['text']}" for x in segments)
    return f"[{timestamp(segments[0]['start_ms'])}]{tags}<{timestamp(segments[-1]['end_ms'])}>"


def quantize_segments(parts, duration_ms):
    """Convert to milliseconds without inventing missing or zero-duration timings."""
    result = []
    for part in parts:
        start, end = part.get('start'), part.get('end')
        if not isinstance(start, (float, int)) or not isinstance(end, (float, int)) or not math.isfinite(start) or not math.isfinite(end):
            raise ValueError('unresolved timing')
        result.append({'text': part['text'], 'start_ms': round(start * 1000),
                       'end_ms': round(end * 1000), 'source': part['source']})
    build_line(''.join(x['text'] for x in result), result, duration_ms)
    return result
