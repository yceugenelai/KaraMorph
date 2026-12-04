"""Conservative playback safeguard for old window-edge-pinned alignments."""


def display_segments(line, next_hint_ms, duration_ms):
    """Keep stored data untouched; only approximate clearly edge-pinned lines."""
    segments = line.get('segments') or []
    if not segments or line.get('edge_retry'):
        return segments
    hint = line.get('hint_start_ms')
    window = line.get('window_start_ms')
    first, last = segments[0]['start_ms'], segments[-1]['end_ms']
    if not isinstance(hint, int) or not isinstance(window, int):
        return segments
    # Qwen timestamps are quantized; allow two 80 ms steps near the edge.
    if hint-window < 500 or hint-first < 200 or abs(first-window) > 165:
        return segments
    end_limit = min(duration_ms, next_hint_ms if isinstance(next_hint_ms, int) else duration_ms)
    available, span = end_limit-hint, last-first
    if available < max(200, len(segments)*20) or span <= 0:
        return segments
    scale = min(1.0, available/span)
    corrected = []
    for segment in segments:
        start = hint + round((segment['start_ms']-first)*scale)
        end = hint + round((segment['end_ms']-first)*scale)
        if end <= start or end > end_limit:
            return segments
        corrected.append({**segment, 'start_ms':start, 'end_ms':end, 'source':'estimated'})
    return corrected
