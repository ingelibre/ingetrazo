# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Document templates: what a new document starts from (#221).

Two kinds, one list:

* **Ready-made** templates come with IngeTrazo and are written here, not
  shipped as files: each one says which units the document works in,
  whether the scale figure stands in it, the style, the view and the layers
  it starts with. Architecture, Construction, Urban planning, Small parts
  and Imperial.
* **Your templates** are ordinary ``.igz`` documents kept in the user's data
  folder (``<AppData>/templates``), with a small ``.json`` beside each one
  for its name and description. Anything a document carries comes along:
  units, layers, materials, styles, scenes, dimensions, a title block or a
  print-bed outline.

One of them may be the default template (Preferences ▸ General): File ▸ New
and the first document at startup start from it. With none chosen, a new
document is exactly what it always was — the units for new documents and the
scale figure as Preferences say.

Each of your templates shows the view saved in it, one of the drawings the
ready-made ones use (:data:`ART`) or an image of the user's (a ``.png``
beside it); that choice is the ``picture`` in its ``.json``.

Your templates can be pinned: pinned ones come first in the list, the
others after them by name. A template can be loaded from any ``.igz`` (one
brought from another computer, say) and a copy of it saved anywhere.

When IngeTrazo starts with no file, the templates window comes up to pick
one (instead of the units question: each template brings its units), until
the user unticks «Show this window when IngeTrazo starts» there or in
Preferences ▸ General.
"""
from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

#: QSettings key: the :attr:`Template.key` File ▸ New starts from, or "".
DEFAULT_KEY = "templates/default"
#: QSettings key: "0" once the user asked not to see the templates at start.
SHOW_AT_START_KEY = "templates/show_at_start"
#: The groups of that window, and the QSettings key of each: "0" once the
#: user hid it.
GROUP_KEYS = {"builtin": "templates/show_builtin",
              "user": "templates/show_user",
              "recent": "templates/show_recent"}
#: QSettings key: "list" to see the recent files by name, else as cards.
RECENT_VIEW_KEY = "templates/recent_view"
#: QSettings key: the keys of the user's templates pinned first, as JSON.
PINNED_KEY = "templates/pinned"

BUILTIN_PREFIX = "builtin:"
USER_PREFIX = "user:"


@dataclass(frozen=True)
class Template:
    """A template, ready-made or the user's own.

    ``name`` and ``description`` of a ready-made one are the English source
    texts (translate them with ``tr`` to show them); the user's are shown as
    written. ``path`` is the ``.igz`` of a user template, ``None`` for a
    ready-made one, which is described by the fields after it instead."""

    key: str
    name: str
    description: str = ""
    path: Path | None = None
    #: A ``core.units.PROFILES`` name, or ``None`` for the units for new
    #: documents of Preferences.
    units: str | None = None
    #: Whether the scale figure stands in the new document (the one chosen in
    #: Preferences); ``None``: as Preferences say.
    figure: bool | None = None
    #: The name of a built-in style (``core.style.BUILTIN_STYLES``), or
    #: ``None`` for the default one.
    style: str | None = None
    #: The view: ``distance`` in metres, ``pitch`` and ``yaw`` in degrees
    #: (missing ones keep the default view's).
    camera: dict = field(default_factory=dict)
    #: The layers the document starts with, besides the default one (English
    #: names, translated when they are made).
    layers: tuple = ()
    #: A user template's picture: ``""`` the view saved in it, ``"art:<n>"``
    #: one of :data:`ART`, ``"image"`` the ``.png`` beside it.
    picture: str = ""

    @property
    def builtin(self) -> bool:
        return self.path is None


#: The ready-made templates, in the order they are shown.
BUILTIN: tuple[Template, ...] = (
    Template(
        f"{BUILTIN_PREFIX}architecture", "Architecture",
        "Metres, the scale figure and a clean white style.",
        units="metric", figure=True, style="Architectural"),
    Template(
        f"{BUILTIN_PREFIX}construction", "Construction",
        "Centimetres, the scale figure and layers for structure, walls, "
        "services and carpentry.",
        units="centimetric", figure=True,
        layers=("Structure", "Walls", "Services", "Carpentry")),
    Template(
        f"{BUILTIN_PREFIX}urban", "Urban planning",
        "Metres, no scale figure and a high, distant view.",
        units="metric", figure=False,
        camera={"distance": 250.0, "pitch": 55.0}),
    Template(
        f"{BUILTIN_PREFIX}small_parts", "Small parts and 3D printing",
        "Millimetres, no scale figure and a close view.",
        units="millimetric", figure=False,
        camera={"distance": 0.6}),
    Template(
        f"{BUILTIN_PREFIX}imperial", "Imperial",
        "Feet and inches and the scale figure.",
        units="imperial", figure=True),
)


#: The drawings a user template can show instead of its saved view: the
#: five of the ready-made ones and eleven more (drawn in
#: ``views.templates_dialog``), in the order they are offered.
ART: tuple[str, ...] = (
    "architecture", "construction", "urban", "small_parts", "imperial",
    "interior", "landscape", "furniture", "terrain", "plan",
    "structure", "services", "mechanical", "civil", "lighting", "stairs")

PICTURE_VIEW = ""
PICTURE_IMAGE = "image"
ART_PREFIX = "art:"


# ---- Where the user's templates live -----------------------------------------

def templates_dir() -> Path:
    """The user's templates, beside the rest of the app's data."""
    from PySide6.QtCore import QStandardPaths
    base = (QStandardPaths.writableLocation(QStandardPaths.AppDataLocation)
            or str(Path.home() / ".ingetrazo"))
    return Path(base) / "templates"


def _info_path(igz: Path) -> Path:
    return igz.with_suffix(".json")


def _read_info(igz: Path) -> dict:
    try:
        raw = json.loads(_info_path(igz).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def user_templates(folder: Path | None = None, settings=None
                   ) -> list[Template]:
    """The user's templates: the pinned ones first, then the rest, each
    group by name. A ``.igz`` dropped in the folder by hand counts too: its
    file name is its name."""
    folder = folder or templates_dir()
    if not folder.is_dir():
        return []
    out = []
    for igz in folder.glob("*.igz"):
        info = _read_info(igz)
        name = str(info.get("name") or igz.stem).strip() or igz.stem
        out.append(Template(f"{USER_PREFIX}{igz.stem}", name,
                            str(info.get("description") or ""), path=igz,
                            picture=_picture_of(info, igz)))
    pinned = set(pinned_keys(settings))
    return sorted(out, key=lambda t: (t.key not in pinned,
                                      t.name.casefold()))


def _picture_of(info: dict, igz: Path) -> str:
    pic = str(info.get("picture") or "")
    if pic.startswith(ART_PREFIX) and pic[len(ART_PREFIX):] in ART:
        return pic
    if pic == PICTURE_IMAGE and image_path(igz).is_file():
        return pic
    return PICTURE_VIEW


def image_path(igz: Path) -> Path:
    """Where the user's own image for the template ``igz`` is kept."""
    return igz.with_suffix(".png")


def all_templates(folder: Path | None = None) -> list[Template]:
    return list(BUILTIN) + user_templates(folder)


def find(key: str, folder: Path | None = None) -> Template | None:
    """The template called ``key`` (see :attr:`Template.key`), or ``None``
    when it is unknown or its file is gone."""
    if not key:
        return None
    for t in BUILTIN:
        if t.key == key:
            return t
    if key.startswith(USER_PREFIX):
        igz = (folder or templates_dir()) / f"{key[len(USER_PREFIX):]}.igz"
        if igz.is_file():
            for t in user_templates(igz.parent):
                if t.key == key:
                    return t
    return None


def find_by_name(name: str, folder: Path | None = None) -> Template | None:
    """The user's template called ``name`` (any case), or ``None``."""
    wanted = name.strip().casefold()
    for t in user_templates(folder):
        if t.name.casefold() == wanted:
            return t
    return None


# ---- The default template ----------------------------------------------------

def default_key(settings=None) -> str:
    from PySide6.QtCore import QSettings
    st = settings if settings is not None else QSettings()
    return str(st.value(DEFAULT_KEY, "") or "")


def default_template(settings=None, folder: Path | None = None
                     ) -> Template | None:
    """The template File ▸ New starts from, or ``None``: none chosen, or the
    chosen one's file is gone (then a new document is a plain one)."""
    return find(default_key(settings), folder)


def set_default(key: str | None, settings=None) -> None:
    from PySide6.QtCore import QSettings
    st = settings if settings is not None else QSettings()
    st.setValue(DEFAULT_KEY, key or "")
    st.sync()


def show_at_start(settings=None) -> bool:
    """Whether the templates window comes up when IngeTrazo starts (on
    until the user unticks it). Never chosen yet, it follows the startup
    question it replaces: whoever had turned the units question off
    (before 0.6.5) starts with no window, as before."""
    from PySide6.QtCore import QSettings
    st = settings if settings is not None else QSettings()
    value = st.value(SHOW_AT_START_KEY)
    if value is None:
        value = st.value("units/ask_at_start", "1")
    return str(value) != "0"


def set_show_at_start(show: bool, settings=None) -> None:
    from PySide6.QtCore import QSettings
    st = settings if settings is not None else QSettings()
    st.setValue(SHOW_AT_START_KEY, "1" if show else "0")
    st.sync()


def pinned_keys(settings=None) -> list[str]:
    """The keys of the user's templates pinned first."""
    from PySide6.QtCore import QSettings
    st = settings if settings is not None else QSettings()
    try:
        raw = json.loads(str(st.value(PINNED_KEY, "[]") or "[]"))
    except ValueError:
        return []
    return [str(k) for k in raw] if isinstance(raw, list) else []


def is_pinned(template: Template, settings=None) -> bool:
    return template.key in pinned_keys(settings)


def set_pinned(template: Template, pinned: bool, settings=None) -> None:
    """Pin the user's ``template`` first in the list, or unpin it."""
    from PySide6.QtCore import QSettings
    st = settings if settings is not None else QSettings()
    keys = [k for k in pinned_keys(st) if k != template.key]
    if pinned:
        keys.append(template.key)
    st.setValue(PINNED_KEY, json.dumps(keys))
    st.sync()


def show_group(group: str, settings=None) -> bool:
    """Whether the templates window shows ``group`` (one of
    :data:`GROUP_KEYS`; on until the user hides it)."""
    from PySide6.QtCore import QSettings
    st = settings if settings is not None else QSettings()
    return str(st.value(GROUP_KEYS[group], "1")) != "0"


def set_show_group(group: str, show: bool, settings=None) -> None:
    from PySide6.QtCore import QSettings
    st = settings if settings is not None else QSettings()
    st.setValue(GROUP_KEYS[group], "1" if show else "0")
    st.sync()


def recent_as_list(settings=None) -> bool:
    """Whether the recent files are listed by name instead of as cards."""
    from PySide6.QtCore import QSettings
    st = settings if settings is not None else QSettings()
    return str(st.value(RECENT_VIEW_KEY, "")) == "list"


def set_recent_as_list(on: bool, settings=None) -> None:
    from PySide6.QtCore import QSettings
    st = settings if settings is not None else QSettings()
    st.setValue(RECENT_VIEW_KEY, "list" if on else "cards")
    st.sync()


# ---- Saving, renaming and removing the user's own ----------------------------

def _slug(name: str) -> str:
    """A file name for ``name``: letters, digits, - and _ only."""
    slug = re.sub(r"[^\w-]+", "_", name.strip(), flags=re.UNICODE).strip("_")
    return slug[:60] or "template"


def _free_stem(folder: Path, name: str) -> str:
    base = _slug(name)
    stem, n = base, 2
    while (folder / f"{stem}.igz").exists():
        stem, n = f"{base}_{n}", n + 1
    return stem


def _write_info(igz: Path, name: str, description: str,
                picture: str = "") -> None:
    info = {"name": name, "description": description}
    if picture:
        info["picture"] = picture
    _info_path(igz).write_text(
        json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")


def save_user_template(scene, name: str, description: str = "",
                       thumbnail: bytes | None = None,
                       folder: Path | None = None) -> Template:
    """Save ``scene`` as the user's template ``name``. One of the same name
    (any case) is replaced. Raises ``ValueError`` for an empty name and
    ``OSError`` when it cannot be written."""
    from formats import igz
    name = name.strip()
    if not name:
        raise ValueError("a template needs a name")
    folder = folder or templates_dir()
    folder.mkdir(parents=True, exist_ok=True)
    same = find_by_name(name, folder)
    stem = same.path.stem if same is not None else _free_stem(folder, name)
    path = folder / f"{stem}.igz"
    igz.save_scene(scene, path, thumbnail=thumbnail)
    image_path(path).unlink(missing_ok=True)
    _write_info(path, name, description.strip())
    return Template(f"{USER_PREFIX}{stem}", name, description.strip(),
                    path=path)


def rename_user_template(template: Template, name: str,
                         description: str | None = None) -> Template:
    """Give the user's ``template`` another name (and description)."""
    if template.path is None:
        raise ValueError("a ready-made template cannot be renamed")
    name = name.strip()
    if not name:
        raise ValueError("a template needs a name")
    other = find_by_name(name, template.path.parent)
    if other is not None and other.key != template.key:
        raise FileExistsError(name)
    desc = template.description if description is None else description.strip()
    _write_info(template.path, name, desc, template.picture)
    return Template(template.key, name, desc, path=template.path,
                    picture=template.picture)


def delete_user_template(template: Template, settings=None) -> None:
    """Remove the user's ``template`` (its ``.igz`` and ``.json``); when it
    was the default one, File ▸ New goes back to a plain document."""
    if template.path is None:
        raise ValueError("a ready-made template cannot be removed")
    for p in (template.path, _info_path(template.path),
              image_path(template.path)):
        try:
            p.unlink()
        except FileNotFoundError:
            pass
    assets = _assets_of(template.path)
    if assets.is_dir():
        shutil.rmtree(assets, ignore_errors=True)
    if default_key(settings) == template.key:
        set_default(None, settings)
    if is_pinned(template, settings):
        set_pinned(template, False, settings)


def _assets_of(igz: Path) -> Path:
    """The images folder of a document saved as plain JSON (see
    :mod:`formats.igz`); a packed ``.igz`` has none."""
    return igz.with_name(igz.stem + ".assets")


def looks_like_document(path: Path) -> bool:
    """Whether ``path`` is an IngeTrazo document (packed, or plain JSON),
    by its first bytes: enough to refuse a wrong file before copying it."""
    try:
        with open(path, "rb") as f:
            head = f.read(64)
    except OSError:
        return False
    return head[:4] == b"PK\x03\x04" or head.lstrip()[:1] == b"{"


def import_user_template(source: Path, name: str | None = None,
                         folder: Path | None = None,
                         replace: bool = False) -> Template:
    """Make the document ``source`` one of the user's templates, called
    ``name`` (by default the name kept beside it, else its file name). A
    copy is taken: ``source`` is not changed nor needed afterwards.

    Raises ``ValueError`` when ``source`` is not a document and
    ``FileExistsError`` when a template has that name and ``replace`` is
    false."""
    source = Path(source)
    if not source.is_file() or not looks_like_document(source):
        raise ValueError(f"not an IngeTrazo document: {source}")
    info = _read_info(source)
    if name is None:
        name = str(info.get("name") or source.stem)
    name = name.strip() or source.stem
    description = str(info.get("description") or "").strip()
    picture = _picture_of(info, source)
    folder = folder or templates_dir()
    folder.mkdir(parents=True, exist_ok=True)
    same = find_by_name(name, folder)
    if same is not None and not replace:
        raise FileExistsError(name)
    stem = same.path.stem if same is not None else _free_stem(folder, name)
    path = folder / f"{stem}.igz"
    if source.resolve() != path.resolve():
        shutil.copyfile(source, path)
        assets = _assets_of(path)
        if assets.is_dir():
            shutil.rmtree(assets, ignore_errors=True)
        if _assets_of(source).is_dir():
            shutil.copytree(_assets_of(source), assets)
        image_path(path).unlink(missing_ok=True)
        if picture == PICTURE_IMAGE:
            shutil.copyfile(image_path(source), image_path(path))
    _write_info(path, name, description, picture)
    return Template(f"{USER_PREFIX}{stem}", name, description, path=path,
                    picture=picture)


def export_user_template(template: Template, target: Path) -> Path:
    """Save a copy of the user's ``template`` at ``target`` (a ``.igz``),
    with its name and description beside it, to load it on another
    computer with :func:`import_user_template`."""
    if template.path is None:
        raise ValueError("a ready-made template is not a file")
    target = Path(target)
    if target.suffix.lower() != ".igz":
        target = target.with_name(target.name + ".igz")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.resolve() != template.path.resolve():
        shutil.copyfile(template.path, target)
        if _assets_of(template.path).is_dir():
            shutil.rmtree(_assets_of(target), ignore_errors=True)
            shutil.copytree(_assets_of(template.path), _assets_of(target))
        if template.picture == PICTURE_IMAGE:
            shutil.copyfile(image_path(template.path), image_path(target))
    _write_info(target, template.name, template.description,
                template.picture)
    return target


#: The longest side of a user's own image, as kept (pixels).
IMAGE_SIDE = 640


def set_picture(template: Template, picture: str,
                image: Path | None = None) -> Template:
    """Give the user's ``template`` another picture: ``""`` (its saved
    view), ``"art:<name>"`` (one of :data:`ART`) or ``"image"`` with the
    ``image`` file to show (any picture Qt reads; kept as a ``.png`` of at
    most :data:`IMAGE_SIDE` pixels). Raises ``ValueError`` for an unknown
    drawing or an image that cannot be read."""
    if template.path is None:
        raise ValueError("a ready-made template has its own picture")
    own = image_path(template.path)
    if picture == PICTURE_IMAGE:
        if image is None:
            raise ValueError("no image given")
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QImage
        img = QImage(str(image))
        if img.isNull():
            raise ValueError(f"not an image: {image}")
        if max(img.width(), img.height()) > IMAGE_SIDE:
            img = img.scaled(IMAGE_SIDE, IMAGE_SIDE, Qt.KeepAspectRatio,
                             Qt.SmoothTransformation)
        if not img.save(str(own), "PNG"):
            raise OSError(f"cannot write {own}")
    else:
        if picture and not (picture.startswith(ART_PREFIX)
                            and picture[len(ART_PREFIX):] in ART):
            raise ValueError(f"unknown picture: {picture}")
        own.unlink(missing_ok=True)
    _write_info(template.path, template.name, template.description, picture)
    return Template(template.key, template.name, template.description,
                    path=template.path, picture=picture)


def thumbnail_of(template: Template) -> bytes | None:
    """The PNG picture saved in a user template, or ``None``."""
    if template.path is None:
        return None
    from formats import igz
    try:
        return igz.read_thumbnail(template.path)
    except Exception:  # noqa: BLE001 - a damaged file just shows no picture
        return None


# ---- Starting a document from a ready-made one -------------------------------

def units_of(template: Template | None) -> dict:
    """The units a new document from ``template`` works in."""
    from core import units
    if template is None or template.units not in units.PROFILES:
        return units.new_document_units()
    return units.with_profile(units.new_document_units(), template.units)


def wants_figure(template: Template | None) -> bool | None:
    """``True``/``False`` when ``template`` says whether the scale figure
    stands in it, ``None`` to follow Preferences."""
    return None if template is None else template.figure


def apply_builtin(scene, template: Template) -> None:
    """Give a fresh ``scene`` what the ready-made ``template`` brings
    besides units and figure: its style and its layers. Not an edit of the
    document (nothing to save yet)."""
    from core.i18n import tr
    from core.layers import Layer
    if template.style:
        from core.style import style_by_name
        style = style_by_name(template.style)
        if style is not None:
            scene.display_style = style
    have = {ly.name for ly in scene.layers}
    for name in template.layers:
        shown = tr(name)
        if shown not in have:
            scene.layers.append(Layer(shown))
            have.add(shown)


def camera_of(template: Template | None) -> dict:
    """The view of a ready-made ``template`` as ``OrbitCamera`` fields
    (radians), only those it sets."""
    import math
    out = {}
    cam = (template.camera if template is not None else None) or {}
    if "distance" in cam:
        out["distance"] = float(cam["distance"])
    for k in ("yaw", "pitch"):
        if k in cam:
            out[k] = math.radians(float(cam[k]))
    return out
