"""Map model timestamps to source text and estimate gaps on the original timeline."""
import math
import re
import unicodedata


def _normal(text):
    return ''.join(c for c in unicodedata.normalize('NFKC', text).casefold() if c.isalnum())


def _valid(token):
    a, b = token.get('start_seconds'), token.get('end_seconds')
    return (isinstance(a, (int, float)) and isinstance(b, (int, float)) and
            math.isfinite(a) and math.isfinite(b) and 0 <= a < b and token.get('source') != 'unresolved')


def _energy_boundary(start, end, fraction, evidence, step):
    if not evidence or step <= 0:
        return start + (end - start) * fraction
    lo = max(0, int(start / step))
    hi = min(len(evidence), math.ceil(end / step))
    if hi <= lo:
        return start + (end - start) * fraction
    peak = max(evidence[lo:hi])
    if not math.isfinite(peak) or peak < .0001:
        return start + (end - start) * fraction
    weights = [.12 + min(1, max(0, x) / peak) for x in evidence[lo:hi]]
    goal, total = sum(weights) * fraction, 0
    for i, value in enumerate(weights, lo):
        total += value
        if total >= goal:
            return min(end, max(start, (i + 1) * step))
    return start + (end - start) * fraction


def map_line(text, tokens, line_start, line_end, evidence=None, step=.02):
    """Return original-text segments; provenance distinguishes model from guesses.

    Audio energy is a weak distribution cue, never a claim of speech detection.
    All times are seconds relative to the original audio. Unmatched text is kept.
    """
    if not (math.isfinite(line_start) and math.isfinite(line_end) and 0 <= line_start < line_end):
        raise ValueError('invalid line interval')
    key, positions = '', []
    for index, char in enumerate(text):
        part = _normal(char)
        key += part
        positions.extend([(index, index + 1)] * len(part))
    exact = ''.join(_normal(t.get('text', '')) for t in tokens) == key
    parts, key_cursor, text_cursor, last_end = [], 0, 0, 0.0

    def gap(value):
        if not value:
            return
        for chunk in re.findall(r'[A-Za-z0-9]+|[^\W_]|[\W_]+', value, re.UNICODE):
            if not _normal(chunk) and parts:
                parts[-1]['text'] += chunk
            else:
                parts.append({'text': chunk, 'source': 'estimated', 'start': None, 'end': None})

    for token in tokens:
        piece = _normal(token.get('text', ''))
        if not piece:
            continue
        match = key.find(piece, key_cursor)
        if match < 0:
            continue
        begin, end = positions[match][0], positions[match + len(piece) - 1][1]
        if begin < text_cursor:
            continue
        gap(text[text_cursor:begin])
        valid = (_valid(token) and token['start_seconds'] >= line_start - .8 and
                 token['end_seconds'] <= line_end + .8 and token['start_seconds'] >= last_end)
        estimated = (not valid or not exact or token.get('source') in {'interpolated', 'audio_guided'})
        parts.append({'text': text[begin:end], 'source': 'estimated' if estimated else 'model',
                      'start': token['start_seconds'] if valid else None,
                      'end': token['end_seconds'] if valid else None})
        if valid:
            last_end = token['end_seconds']
        key_cursor, text_cursor = match + len(piece), end
    gap(text[text_cursor:])
    # Opening punctuation belongs to the first spoken segment; it does not
    # need a synthetic interval before the first model timestamp.
    while len(parts) > 1 and not _normal(parts[0]['text']):
        parts[1]['text'] = parts[0]['text'] + parts[1]['text']
        parts.pop(0)
    index = 0
    while index < len(parts):
        if parts[index]['start'] is not None:
            index += 1
            continue
        first = index
        while index < len(parts) and parts[index]['start'] is None:
            index += 1
        left = parts[first - 1]['end'] if first else line_start
        right = parts[index]['start'] if index < len(parts) else line_end
        if right <= left:
            # Adjacent anchors leave no gap. Borrow a bounded slice from their
            # edges and mark changed timestamps as estimates rather than model.
            if first:
                before = parts[first-1]
                borrowed = min(.12, max(0, (before['end']-before['start'])/2))
                before['end'] -= borrowed
                if borrowed: before['source'] = 'estimated'
                left = before['end']
            if index < len(parts):
                after = parts[index]
                borrowed = min(.12, max(0, (after['end']-after['start'])/2))
                after['start'] += borrowed
                if borrowed: after['source'] = 'estimated'
                right = after['start']
        if right <= left:
            # No room inside the line: represent the segment as unresolved.
            continue
        weights = [max(1, len(_normal(p['text']))) for p in parts[first:index]]
        total, acc, previous = sum(weights), 0, left
        min_step = min(.02, (right - left) / (index - first) * .25)
        for k in range(first, index):
            acc += weights[k-first]
            end = right if k == index-1 else _energy_boundary(left, right, acc / total, evidence, step)
            end = max(previous + min_step, min(right - min_step * (index-k-1), end))
            parts[k]['start'], parts[k]['end'] = previous, end
            previous = end
    return parts
