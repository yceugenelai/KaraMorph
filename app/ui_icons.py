"""Small consistent SVG icons, independent of the system emoji font."""
from functools import lru_cache

from PySide6.QtCore import QByteArray
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

STAR = 'M12 3l2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1L3.2 9.5l6.1-.9z'

PATHS = {
    'play': '<path d="M8 4l13 8-13 8z"/>',
    'pause': '<path d="M8 5v14M16 5v14"/>',
    'stop': '<rect x="6" y="6" width="12" height="12" rx="1"/>',
    'previous': '<path d="M5 5v14M19 5L8 12l11 7z"/>',
    'next': '<path d="M19 5v14M5 5l11 7-11 7z"/>',
    'music': '<path d="M9 17V5l11-2v12M9 7l11-2"/><ellipse cx="6" cy="18" rx="3" ry="2"/><ellipse cx="17" cy="16" rx="3" ry="2"/>',
    'guide': '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M6 10v2a6 6 0 0012 0v-2M12 18v3M9 21h6"/>',
    'guide_on': '<rect x="6" y="3" width="6" height="11" rx="3"/><path d="M3 10v2a6 6 0 0012 0v-2M9 18v3M6 21h6M16 6l2 2 4-5"/>',
    'monitor': '<path d="M4 13v-2a8 8 0 0116 0v2"/><rect x="3" y="12" width="4" height="8" rx="2"/><rect x="17" y="12" width="4" height="8" rx="2"/>',
    'record': '<circle cx="12" cy="12" r="7"/>',
    'record_ready': '<circle cx="12" cy="12" r="7"/><path d="M7 12l3 3 6-6"/>',
    'recording': '<circle cx="12" cy="12" r="7" fill="{color}"/>',
    'more': '<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
    'star': f'<path d="{STAR}"/>',
    'star_on': f'<path d="{STAR}" fill="{{color}}"/>',
    'star_edit': f'<path d="{STAR}" fill="{{color}}"/><circle cx="20" cy="4" r="2.5" fill="{{color}}"/>',
    'star_swap': f'<path d="M12 3L9.3 8.6l-6.1.9 4.4 4.3-1 6.1L12 17z" fill="{{color}}"/><path d="{STAR}"/>',
    'fullscreen': '<path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5"/>',
    'restore': '<path d="M9 4v5H4M20 9h-5V4M15 20v-5h5M4 15h5v5"/>',
    'depth_ready': '<rect x="2.5" y="3.5" width="19" height="17" rx="2"/><circle cx="8" cy="8.5" r="1.2"/><path d="M4.5 17l5-5 3.5 3 2.5-2.5 4 4.5"/>',
    'depth_prepare': '<rect x="2.5" y="3.5" width="19" height="17" rx="2"/><circle cx="8" cy="8.5" r="1.2"/><path d="M4.5 17l5-5 3.5 3 2.5-2.5 4 4.5M18 2v4M16 4h4"/>',
    'style': '<path d="M8 17V6l9-2v10M8 8l9-2"/><ellipse cx="5.5" cy="18" rx="2.5" ry="1.8"/><ellipse cx="14.5" cy="15" rx="2.5" ry="1.8"/><path d="M20 2v4M18 4h4"/>',
    'assets': '<path d="M3 6h7l2 2h9v11H3z"/><circle cx="8" cy="12" r="1"/><path d="M5 17l4-3 3 2 2-2 4 3"/>',
    'lyrics': '<path d="M5 4h14v16H5zM8 8h8M8 12h8M8 16h5"/>',
    'lyrics_sync': '<path d="M4 4h14v16H4zM7 8h8M7 12h5M7 16h4"/><circle cx="17" cy="16" r="4.5"/><path d="M17 13.5v2.5l1.5 1"/>',
    'word_lyrics': '<path d="M4 4h16v16H4zM7 8h10M7 12h4M13 12h4M7 16h10"/><path d="M7 19h4"/>',
    'word_regenerate': '<path d="M4 4h12v12H4zM7 8h6M7 12h4M14 18a5 5 0 007-4M21 18v-4h-4"/>',
    'cloud': '<path d="M6 18h12a4 4 0 000-8 6 6 0 00-11-1 4.5 4.5 0 00-1 9z"/>',
    'warning': '<path d="M12 3L2.5 20h19zM12 9v5M12 17h.01"/>',
    'in_progress': '<circle cx="12" cy="12" r="8"/><path d="M12 7v5l3 2"/>',
}


@lru_cache(maxsize=64)
def icon(name, color='#edf5fc'):
    result = QIcon()
    for mode, ink in ((QIcon.Mode.Normal, color), (QIcon.Mode.Disabled, '#768697')):
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
               f'<g fill="none" stroke="{ink}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
               + PATHS[name].replace('{color}', ink) + '</g></svg>')
        renderer = QSvgRenderer(QByteArray(svg.encode()))
        for size in (24, 48):
            pix = QPixmap(size, size)
            pix.fill('transparent')
            painter = QPainter(pix)
            renderer.render(painter)
            painter.end()
            result.addPixmap(pix, mode)
    return result
