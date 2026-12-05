"""Pictures of the «Site and terrain» mock-up (views/site_terrain_panel.py),
drawn offscreen — no window on the desktop, no real settings touched.

    QT_QPA_PLATFORM=offscreen python scripts/maqueta_sitio_terreno.py OUT_DIR \
        [--model a-copy-of-a-georeferenced.igz] [--lang es]

Writes PNGs into OUT_DIR: every card folded, each card open, Expert mode
(and a search in it), in the dark and the light theme, and — with
``--model`` — the same over a georeferenced model.

The model is opened from where it is given: hand it a COPY.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_tmp = tempfile.mkdtemp(prefix="maqueta-sitio-")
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

#: The mock-up's new strings in Spanish, for these pictures only (the
#: real translations come with phase 2, in i18n/*.json).
MAQUETA_ES = {
    "Site and terrain": "Sitio y terreno",
    "Expert": "Experto",
    "Show every setting, the fine ones too, with a search box":
        "Muestra todos los ajustes, también los finos, con un buscador",
    "Search a setting…": "Buscar un ajuste…",
    "Location": "Ubicación",
    "Search a place…": "Buscar lugar…",
    "Coordinates": "Coordenadas",
    "Latitude": "Latitud", "Longitude": "Longitud",
    "UTM zone": "Zona UTM", "Hemisphere": "Hemisferio",
    "East (m)": "Este (m)", "North (m)": "Norte (m)",
    "Go to these coordinates": "Ir a estas coordenadas",
    "North": "Norte", "Draw north": "Dibujar norte",
    "Base map": "Mapa base",
    "Show the base map": "Mostrar el mapa base",
    "Opacity": "Opacidad", "Map": "Mapa",
    "Map detail (zoom)": "Detalle del mapa (zoom)",
    "Detail of the map tiles: higher is sharper and slower to fetch":
        "Detalle de las teselas: más alto es más nítido y tarda más",
    "Terrain": "Terreno", "Create": "Crear", "Model": "Modelar",
    "Analyse": "Analizar",
    "From the map\n(3D)": "Desde el mapa\n(3D)",
    "From\ncontours": "Desde curvas\nde nivel",
    "From\npoints": "Desde\npuntos", "Grid": "Rejilla",
    "Height": "Altura", "Deform": "Deformar", "Pad": "Plataforma",
    "Drape": "Proyectar", "Detail": "Detalle", "Flip": "Invertir",
    "Path": "Trazado", "Profile": "Perfil", "Surface": "Superficie",
    "Show the profile panel": "Mostrar el panel de perfil",
    "Survey": "Levantamiento",
    "Photo mesh (drone)": "Malla fotográfica (dron)",
    "Show the photo mesh": "Mostrar la malla",
    "Import…": "Importar…",
    "Layer of the photo mesh": "Capa de la malla fotográfica",
    "Reference images": "Imágenes de referencia",
    "Image…": "Imagen…", "Orthomosaic…": "Ortomosaico…",
    "No reference images in the model":
        "Ninguna imagen de referencia en el modelo",
    "{n} reference images in the model":
        "{n} imágenes de referencia en el modelo",
    "Point clouds": "Nubes de puntos",
    "Show the point clouds": "Mostrar las nubes",
    "Surveyed points": "Puntos topográficos",
    "No surveyed points": "Ningún punto topográfico",
    "{n} surveyed points": "{n} puntos topográficos",
    "Paths from KML / GeoJSON…": "Trazados de KML / GeoJSON…",
    "Raise the base map into a 3D terrain from the elevation data of the "
    "place": "Levanta el mapa base en un terreno 3D con las alturas del "
             "lugar",
    "Fill the selected closed path with the terrain: flat, draped or none":
        "Rellena el trazado cerrado elegido con el terreno: plano, sobre "
        "el relieve o nada",
    "Find the site on the map by name or by pointing at it, and draw the "
    "area to capture": "Busca el sitio en el mapa por su nombre o "
                       "señalándolo, y dibuja el área a capturar",
    "Place a picture in the model to trace over.":
        "Coloca una imagen en el modelo para calcar encima.",
}

WIDTH = 350          # a side panel, as wide as the docks usually are


def _wait(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _shot(panel, out: Path, name: str, full: bool = True) -> None:
    """The panel as it shows; ``full``: tall enough for all of it (the
    real tab scrolls)."""
    QApplication.processEvents()
    panel._content.adjustSize()
    height = 820
    if full:
        top = panel.scroll.mapTo(panel, panel.scroll.rect().topLeft()).y()
        height = max(420, top + panel._content.sizeHint().height() + 14)
    panel.resize(WIDTH, height)
    _wait(60)
    panel.grab().save(str(out / f"{name}.png"))
    print("·", name, flush=True)


def _series(panel, out: Path, theme: str) -> None:
    for card in panel.cards.values():
        card.set_open(False)
    panel.set_expert(False)
    _shot(panel, out, f"{theme}-0-tarjetas-cerradas")
    for i, (key, card) in enumerate(panel.cards.items(), 1):
        card.set_open(True)                # the accordion folds the rest
        _shot(panel, out, f"{theme}-{i}-{key}")
    panel.set_expert(True)
    for key in ("location", "map", "terrain", "survey"):
        panel.cards[key].set_open(True)
        _shot(panel, out, f"{theme}-experto-{key}")
    panel.search.setText("nube" if theme_lang == "es" else "cloud")
    _shot(panel, out, f"{theme}-experto-buscar")
    panel.search.clear()
    panel.set_expert(False)


theme_lang = "es"


def main() -> int:
    global theme_lang
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--model")
    ap.add_argument("--lang", default="es")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    theme_lang = args.lang

    app = QApplication(sys.argv[:1])
    from core import i18n
    i18n.set_language(args.lang)
    if args.lang == "es":
        i18n._catalog.update(MAQUETA_ES)
    from views import theme
    theme.apply_theme(app, theme.SLATE)

    from views.main_window import MainWindow
    window = MainWindow(defer_extensions=True)
    window.resize(1400, 900)
    from views.site_terrain_panel import SiteTerrainPanel
    panel = SiteTerrainPanel(window)
    panel.show()

    for mode, name in ((theme.SLATE, "oscuro"), (theme.LIGHT, "claro")):
        theme.apply_theme(app, mode)
        _series(panel, out, name)

    if args.model:
        if not window.open_path(Path(args.model)):
            print("could not open", args.model)
            return 1
        _wait(1500)
        window.georef_tray.base_map.sync_from_document()
        window.georef_tray.base_map.sync_photo_mesh()
        window.georef_tray.base_map.sync_point_clouds()
        panel.sync()
        for mode, name in ((theme.SLATE, "modelo-oscuro"),
                           (theme.LIGHT, "modelo-claro")):
            theme.apply_theme(app, mode)
            panel.set_expert(False)
            for key in ("location", "map", "survey"):
                panel.cards[key].set_open(True)
                _shot(panel, out, f"{name}-{key}")
            panel.set_expert(True)
            panel.cards["survey"].set_open(True)
            _shot(panel, out, f"{name}-experto-survey")
            panel.set_expert(False)
        # The old tab beside it, over the same model, for comparison.
        old = window.georef_tray.widget()
        old.setParent(None)
        old.resize(WIDTH, 1100)
        old.show()
        _wait(100)
        old.grab().save(str(out / "antes-panel-mapa-base.png"))
        print("· antes-panel-mapa-base", flush=True)
    window._closed = True
    os._exit(0)


if __name__ == "__main__":
    sys.exit(main())
