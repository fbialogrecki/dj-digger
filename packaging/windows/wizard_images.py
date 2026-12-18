"""Draw the Windows installer's wizard images from the app icon's record.

The tall image (Setup Completed page) is the website's record, half hidden past the
left edge on the installer background; the small header image is the app icon. Sizes
are the image areas Inno Setup 6.7 lists for 100-250 % DPI, so Setup picks a sharp one.
Run with the desktop extra and commit the PNGs:

    uv run --extra gui python packaging/windows/wizard_images.py
"""
import sys
from pathlib import Path

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
from app_icon import draw  # noqa: E402  (draw only: app_icon.main rewrites the shipped icons)

OUT = Path(__file__).with_name('wizard')
BACKGROUND = QColor('#0b0b0e')
LARGE = ((202, 386), (269, 515), (336, 643), (430, 824), (534, 1022))
SMALL = (58, 77, 97, 124, 159)


def record(width: int, height: int) -> QImage:
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(BACKGROUND)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    radius = width * .86
    centre = QPointF(width * .10, height * .5)  # vertical margin on both sides: only the left edge hides it
    # The icon's disc is .84 of its tile: draw a tile that large and keep only the disc.
    tile = round(2 * radius / .84)
    disc = QPainterPath()
    disc.addEllipse(centre, radius, radius)
    painter.setClipPath(disc)
    painter.drawImage(QPointF(centre.x() - tile / 2, centre.y() - tile / 2), draw(tile))
    painter.setClipping(False)

    # Site record colours (site/src/components/Record.astro, global.css).
    label = radius * .34
    gradient = QLinearGradient(centre.x() - label, centre.y() - label, centre.x() + label, centre.y() + label)
    gradient.setColorAt(0, QColor('#ff2fa8'))
    gradient.setColorAt(1, QColor('#3a5fd6'))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(gradient)
    painter.drawEllipse(centre, label, label)
    painter.setBrush(BACKGROUND)
    painter.drawEllipse(centre, radius * .025, radius * .025)
    sheen = QLinearGradient(centre.x() - radius, centre.y() - radius, centre.x() + radius, centre.y() + radius)
    sheen.setColorAt(0, QColor(255, 255, 255, 23))
    sheen.setColorAt(.5, QColor(255, 255, 255, 0))
    sheen.setColorAt(1, QColor(255, 255, 255, 15))
    painter.setBrush(sheen)
    painter.setPen(QPen(QColor('#26262d'), max(1.0, radius * .6 / 96)))
    painter.drawEllipse(centre, radius, radius)
    painter.end()
    return image


def main() -> int:
    app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    OUT.mkdir(exist_ok=True)
    for width, height in LARGE:
        record(width, height).save(str(OUT / f'record-{width}x{height}.png'), 'PNG')
    for size in SMALL:
        draw(size).save(str(OUT / f'icon-{size}.png'), 'PNG')
    del app
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
