"""Default and validation for the user-selected word highlight color."""
import re

DEFAULT_WORD_HIGHLIGHT_COLOR = '#69b9ff'


def word_highlight_color(value):
    if isinstance(value, str) and re.fullmatch(r'#[0-9a-fA-F]{6}', value):
        return value.lower()
    return DEFAULT_WORD_HIGHLIGHT_COLOR
