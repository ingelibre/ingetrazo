"""Pictures of the «Site and terrain» tab in the real window, drawn
offscreen — no window on the desktop, no real settings touched.

    QT_QPA_PLATFORM=offscreen python scripts/shots_site_terrain.py OUT_DIR \
        [--model a-copy-of-a-georeferenced.igz] [--lang es]

Writes PNGs into OUT_DIR, in the dark and the light theme: the tab as it
sits in the window (``dock-…``) and its whole content, as tall as it gets
(``…``): every card folded, each card open, Expert mode and a search in it;
with ``--model``, the same over that model. And the whole window once,
to see where the tab is (the 3D view stays blank offscreen).

The model is opened from where it is given: hand it a COPY.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_tmp = tempfile.mkdtemp(prefix="shots-site-")
os.environ["XDG_DATA_HOME"] = os.path.join(_tmp, "data")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_tmp, "config")
os.environ["XDG_CACHE_HOME"] = os.path.join(_tmp, "cache")
os.environ["INGETRAZO_USER_LIBRARY"] = os.path.join(_tmp, "my-library")
os.environ["INGETRAZO_AI_REGISTRY"] = os.path.join(_tmp, "ai-bridges")
os.environ["INGETRAZO_CATEGORIES_DB"] = os.path.join(_tmp, "cats.sqlite")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QSettings  # noqa: E402

# Settings of our own, thrown away: nothing of the user's is read or saved.
QSettings.setDefaultFormat(QSettings.IniFormat)
for _scope in (QSettings.UserScope, QSettings.SystemScope):
    QSettings.setPath(QSettings.IniFormat, _scope, os.path.join(_tmp, "qs"))

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

_RENDER: list = []
WIDTH = 350          # a side panel, as wide as the docks usually are
PREFIX = "fase3-"


def _wait(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _beside(left, right):
    """Two pictures side by side, a gap between, on the window colour."""
    from PySide6.QtGui import QPainter, QPixmap
    from PySide6.QtWidgets import QApplication
    gap = 16
    pic = QPixmap(left.width() + gap + right.width(),
                  max(left.height(), right.height()))
    pic.fill(QApplication.palette().window().color())
    painter = QPainter(pic)
    painter.drawPixmap(0, 0, left)
    painter.drawPixmap(left.width() + gap, 0, right)
    painter.end()
    return pic


def _shot(window, out: Path, name: str) -> None:
    """The tab in its dock beside the Quick render tab (the look it
    follows), and its content at full height."""
    site = window.georef_tray.site
    _wait(80)
    beside = _RENDER[0]
    beside.resize(window.georef_tray.width(), window.georef_tray.height())
    _wait(40)
    _beside(window.georef_tray.grab(), beside.grab()).save(
        str(out / f"{PREFIX}dock-{name}.png"))
    content = site._content
    content.resize(site.scroll.viewport().width(),
                   max(content.sizeHint().height(), 200))
    _wait(40)
    content.grab().save(str(out / f"{PREFIX}{name}.png"))
    # Back into its scroll area as it was (the area sizes it again).
    site.scroll.setWidgetResizable(False)
    site.scroll.setWidgetResizable(True)
    _wait(40)
    print("·", name, flush=True)


def _only(site, key) -> None:
    """One section open, the others folded (several may be open)."""
    for k, card in site.cards.items():
        card.set_open(k == key)


def _series(window, out: Path, prefix: str, search: str) -> None:
    site = window.georef_tray.site
    site.set_expert(False)
    _only(site, None)
    _shot(window, out, f"{prefix}-0-cerradas")
    for i, key in enumerate(site.cards, 1):
        _only(site, key)
        _shot(window, out, f"{prefix}-{i}-{key}")
    for card in site.cards.values():
        card.set_open(True)
    _shot(window, out, f"{prefix}-5-todas-abiertas")
    site.set_expert(True)
    for key in ("map", "terrain", "survey"):
        _only(site, key)
        _shot(window, out, f"{prefix}-experto-{key}")
    site.search.setText(search)
    _shot(window, out, f"{prefix}-experto-buscar")
    site.search.clear()
    site.set_expert(False)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--model")
    ap.add_argument("--lang", default="es")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    app = QApplication(sys.argv[:1])
    from core import i18n
    i18n.set_language(args.lang)
    from views import theme
    theme.apply_theme(app, theme.SLATE)

    from views.main_window import MainWindow
    window = MainWindow(defer_extensions=True)     # loaded below
    window.resize(1500, 950)
    window.show()
    window.set_tray_shown(window.georef_tray, True)
    window.georef_tray.raise_()
    # A side panel as wide as they usually are.
    from PySide6.QtCore import Qt
    window.resizeDocks([window.georef_tray], [WIDTH], Qt.Horizontal)
    # The Quick render tab (an extension of the app's own), floating beside
    # it for the comparison.
    window.load_extensions()
    _wait(300)
    from PySide6.QtWidgets import QDockWidget
    render = next(d for d in window.findChildren(QDockWidget)
                  if d.windowTitle() == i18n.tr("Quick render"))
    render.setFloating(True)
    render.show()
    _RENDER.append(render)
    _wait(300)
    search = "nube" if args.lang == "es" else "cloud"

    for mode, name in ((theme.SLATE, "oscuro"), (theme.LIGHT, "claro")):
        theme.apply_theme(app, mode)
        _series(window, out, name, search)

    if args.model:
        if not window.open_path(Path(args.model)):
            print("could not open", args.model)
            os._exit(1)
        _wait(2000)
        window.georef_tray.raise_()
        _wait(300)
        site = window.georef_tray.site
        for mode, name in ((theme.SLATE, "modelo-oscuro"),
                           (theme.LIGHT, "modelo-claro")):
            theme.apply_theme(app, mode)
            site.set_expert(False)
            for key in ("location", "map", "terrain", "survey"):
                _only(site, key)
                _shot(window, out, f"{name}-{key}")
            site.set_expert(True)
            _only(site, "survey")
            _shot(window, out, f"{name}-experto-survey")
            site.set_expert(False)
        for key in ("location", "map"):
            site.cards[key].set_open(True)
        _RENDER[0].hide()
        _wait(100)
        # The window's right side: the side tabs with «Site and terrain» in
        # the Terrain tab's place (the 3D view is noise offscreen, left out).
        from PySide6.QtCore import QRect
        dock = window.georef_tray.geometry()
        side = QRect(dock.left() - 60, 0, window.width() - dock.left() + 60,
                     window.height())
        window.grab(side).save(str(out / f"{PREFIX}ventana.png"))
        print("· ventana", flush=True)
    os._exit(0)


if __name__ == "__main__":
    sys.exit(main())
