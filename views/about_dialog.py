# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Help ▸ About IngeTrazo, with the contributors rolling like film credits.

The list of people whose work is IN the program keeps growing — a
draftsman's reports, a reviewer's drafting norms, a translation, the Mac
package, a whole tool — and a static paragraph of names would soon push
the dialog off the screen. So they roll up slowly in a band a few lines
tall, like the credits at the end of a film, round and round: nothing to
click, several people in view at once (Marco, 23-09 — a one-at-a-time
carousel paused under the mouse and read as needing clicks). AUTHORS
says what each one gave, in full.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from core.i18n import tr

#: (name, what they gave — English source for tr(), link or "").
#: Those who have given the most — a star beside their name, first in
#: the roll (Marco, 18-10): measured by merged pull requests, reports and
#: the work they carried, not by order of arrival.
STARRED = frozenset({
    "Pedro Caeiro",
    "Gabriel Rodríguez Arregin",
    "Félix Riestra",
    "Rafael García Rodríguez",
    "Ahsan Mehmood",
})

CONTRIBUTORS = [
    ("Pedro Caeiro",
     "Draftsman. Pull requests and dozens of issue reports from daily "
     "drafting work: much of how IngeTrazo draws today. Real arcs and "
     "circles in the DXF that extensions write.",
     "https://github.com/pacaeiro"),
    ("Gabriel Rodríguez Arregin",
     "Architect. The units system, the Browser, Layers 2.0, the Solid "
     "Inspector, Fillet 3D bevels, Bridge, Join Segments, Camera ▸ "
     "Axes, soft ambient occlusion, round curved surfaces, view "
     "layouts, scenes as tabs, cleaner exports and many everyday "
     "editing tools. And for 0.6.2: the North tool, camera settings, "
     "scene transitions with video and the view as layered SVG. In "
     "0.6.5, materials for the render with a gallery of finishes, "
     "Blender passes, the look of shadows, the angular dimension, "
     "live booleans and Split with Plane.",
     "https://github.com/canalsecuario-blip"),
    ("Félix Riestra",
     "The macOS package: IngeTrazo for Mac. Components that come apart "
     "(parts, cut list, exploded view) and the Extension API 2.",
     "https://github.com/felixriestra"),
    ("Rafael García Rodríguez",
     "Draftsman and 3D reviewer. Filmed reviews of the whole program and "
     "the drafting standards for dimensions.",
     "https://youtube.com/@Rafa3D"),
    ("Ahsan Mehmood",
     "Author of OpenSKP, the free reader behind the .skp import; "
     "his plugin work became the Extensions system.",
     "https://github.com/iamahsanmehmood"),
    ("dafrobozao",
     "Brazilian Portuguese translation of the interface.",
     "https://github.com/dafrobozao"),
    ("José Castro Basso (FADU–UDELAR)",
     "Architect and teacher of architectural representation. Two-point "
     "perspective, the current view as DXF, and the Levels extension.",
     "https://github.com/castrobasso"),
    ("Sherod Taylor",
     "The First Person tool: walk the model like a game.",
     "https://github.com/sherodtaylor"),
    ("liuandy",
     "Simplified Chinese translation of the interface.",
     "https://github.com/liujvnes"),
    ("deedend",
     "Italian translation of the interface, and the 3D mouse's axes and "
     "navigation profiles.",
     "https://github.com/deedend"),
    ("Rainjalin",
     "Indonesian translation of the interface.",
     "https://github.com/Rainjalin"),
    ("Bane Andreev",
     "Architect. The Windowizer example extension: parametric windows from "
     "faces, and the extension API's menus and group data.",
     ""),
    ("Rony Leonel Janampa Monago",
     "The Polygon properties example extension: area, centroid and "
     "second moments of a face.",
     "https://github.com/Ronyleonel6"),
    ("Carlos Martins",
     "Bug reports with videos that pinned down guides, group paint and "
     "exploded groups; the Project Structure plugin behind the Outliner.",
     "https://github.com/fafecm"),
    ("mnavarromugas",
     "First to test the 3D mouse on a real SpaceMouse; per-axis inversion.",
     "https://github.com/mnavarromugas"),
    ("xyont",
     "Reports from mechanical modelling: pulling against a wall, units "
     "for new files.",
     "https://github.com/xyont"),
    ("Roy Méndez Castro",
     "Wrote down the Outliner: what a tree of nested groups needs.",
     "https://github.com/roymendezcastro"),
    ("kagehak",
     "STL import, Simplify Mesh and the extension manager.",
     "https://github.com/kagehak"),
    ("FG-RVT",
     "Push/Pull usability: a preselected face arms the tool, the real "
     "result previewed on split faces, the distance kept ready to "
     "retype. Point clouds moved and snapped like any object.",
     "https://github.com/FG-RVT"),
    ("Guy Wydouw",
     "Fixes for macOS (text layout, frame colours) and faces kept the "
     "right way round when erasing a dividing line.",
     "https://github.com/GWydouw"),
    ("Aaron Kern",
     "German fixes, Zoom Extents that frames reference images, and tags "
     "kept on groups imported from .skp.",
     "https://github.com/Aaron1992"),
    ("Alex Joedt",
     "Keeps the German translation up to date.",
     "https://github.com/alexjoedt"),
    ("PESI3D",
     "German translation of the interface.",
     "https://github.com/PESI3D"),
    ("Yann Steffan",
     "French translation of the interface. In 0.6.5, the report of "
     "the AI bridge losing a busy document.",
     "https://github.com/YannFR81"),
    ("Piotr Szmitkowski",
     "Polish translation of the interface.",
     "https://github.com/jackalski"),
    ("RomanErshow",
     "Russian translation of the interface.",
     "https://github.com/RomanErshow"),
    ("vandang890615",
     "Vietnamese translation of the interface.",
     "https://github.com/vandang890615"),
    ("BoneNI",
     "Lao translation of the interface.",
     "https://github.com/bounkirdni-2025"),
    ("Prida Takon",
     "Thai translation of the interface.",
     "https://github.com/PRIDA-TAKON"),
    ("ChangWoo Lee",
     "Korean translation of the interface, and the AI key from an "
     "environment variable. In 0.6.2, soft shadows and fixes for "
     "macOS. In 0.6.5, Korean completed, also in the Windows "
     "installer. In 0.6.6, two tests made to pass on macOS (#1876).",
     "https://github.com/ultracat"),
    ("nonasige-ui",
     "Japanese translation of the interface.",
     "https://github.com/nonasige-ui"),
    ("Francis Rebouças",
     "Sheet dimensions and level marks in the document's units, "
     "dimensions that follow their object, Push/Pull fixes and the "
     "«System language» choice.",
     "https://github.com/francisreboucas"),
    ("pkoska",
     "Fixes for the location map, Move's rotation grips, typed values, "
     "the Line tool, snapping, long thin rectangles, .skp thumbnails and "
     "the extension manager's downloads on Windows, and DWG conversion "
     "with a Cancel button. DXF export in the document's units.",
     "https://github.com/pkoska"),
    ("Kone Venkatesh",
     "Fixes deep in the modelling core: windows cut at a box's corner, "
     "lines over other edges, Follow Me's undo and splitting edges.",
     "https://github.com/konevenkatesh"),
    ("Clint Armstrong",
     "A failed scripted import that gives back what it had removed.",
     "https://github.com/clinta"),
    ("nicolasmarc",
     "DXF polyface and mesh entities imported as faces, merged part by "
     "part. The request that started the game engine for "
     "extensions.",
     "https://github.com/nicolasmarc"),
    ("BastelBaus",
     "DAE and .skp imports that keep the file's groups, nested and "
     "named, BIM tags inside groups and Help ▸ Documentation. In "
     "0.6.5, 39 more IFC classes and Expand all / Collapse all. In 0.6.6, the BIM table, plan sets, linked PDF indexes and sheets over the AI bridge.",
     "https://github.com/BastelBaus"),
    ("David",
     "The choice of tool cursor: the tool's icon, a crosshair or an "
     "arrow.",
     "https://github.com/Booshdag-io"),
    ("Matt Van Horn",
     "A fix for the AI Assistant crash in the Flatpak. In 0.6.5, cuts "
     "into an inner corner and subtracted cylinders that stay solid.",
     "https://github.com/mvanhorn"),
    ("Luis Romo",
     "Offset with its distance live in the measurements box, ready to "
     "retype.",
     "https://github.com/luisfergromo"),
    ("Victor Crespo",
     "A confirmation before installing an extension nobody has reviewed, "
     "safer archives from outside, COLLADA export with groups and tags, "
     "and fixes for copies and undone imports. And the design of the "
     "radial menu: fixed sectors and a held key for the tools.",
     "https://github.com/vicc3d"),
    ("APBureauEtude",
     "OBJ and MTL files read and written as UTF-8 on every system, the "
     "active layer's pencil in the accent colour and clearer group "
     "editing.",
     "https://github.com/APBureauEtude"),
    ("SebWell",
     "A cleaner macOS package.",
     "https://github.com/SebWell"),
    ("BlackFlash73",
     "Exports that take colours with transparency.",
     "https://github.com/blackflash73"),
    ("borborborja",
     "Documents with textual curve IDs open again.",
     "https://github.com/borborborja"),
    ("lelopes05",
     "Sturdier value labels for extensions.",
     "https://github.com/lelopes05"),
    ("PINYO PATTANAWASANPORN",
     "The fix for the base map that closed the program on Windows with "
     "AMD graphics.",
     "https://github.com/PINYOPATTANAWASANPORN"),
    ("Orian Beltrame",
     "Performance: hover with Line and Move up to twice as fast, the "
     "pick index split into cells, and the interaction benchmark.",
     "https://github.com/orianbsilva"),
    ("jonson7777",
     "Bug reports and requests from daily use: Push/Pull, Offset, "
     "toolbars and the sidebars.",
     "https://github.com/jonson7777"),
    ("tomlai-git",
     "Reports on installation, the extension manager, shortcuts and "
     "curved surfaces.",
     "https://github.com/tomlai-git"),
    ("arthurarquitetoamb",
     "Feature requests from modelling practice: 3D text, copies along "
     "Follow Me, points and Push/Pull on lines.",
     "https://github.com/arthurarquitetoamb"),
    ("tony1233200",
     "Fixes for reopened dimensions, New's materials, the extension "
     "manager, face areas, textures on rotated groups, unnamed groups "
     "and .skp scale, and a faster viewer. Cut Opening's layers, and "
     "Camera from Photo no longer mirrored.",
     "https://github.com/tony1233200"),
    ("Bogdan Demchenko",
     "Extension toolbars back in place at start-up, the Rectangle's "
     "preview, Measure from the line under the cursor, Offset's "
     "reference, pool water and Push/Pull on edge midpoints.",
     "https://github.com/hamzah1985"),
    ("Alexis",
     "Ctrl+Enter in the leader-text dialog.",
     "https://github.com/bernalalexis-try"),
    ("SPMech",
     "Reports and requests from mechanical modelling.",
     "https://github.com/SPMech"),
    ("xcd-droid",
     "Reports on snapping, the Rectangle and pasting.",
     "https://github.com/xcd-droid"),
    ("Oleksandr Bolotov",
     "Ukrainian translation of the interface. The request for "
     "hinges.",
     "https://github.com/bolotov"),
    ("Amer Alhlhli",
     "Arabic translation of the interface: the first right-to-left one.",
     "https://github.com/Alhlhli"),
    ("Nicolas Grossi",
     "The OpenCode Go provider and a readable chat for the AI Assistant.",
     "https://github.com/changastyle"),
    ("Alexey Tkachenko",
     ".skp components scaled by −1 that keep their front, and nested "
     "groups that wear their nearest painted container.",
     "https://github.com/alteralto"),
    ("Reza Prama Arviandi",
     "Exact Move+Ctrl copies, overlapping rotated copies, faster box "
     "selection on huge models and the reviewed Indonesian translation.",
     "https://github.com/rezaprama"),
    ("Francesco Fantoni",
     "Snapping to the rest of the model from inside a group or component.",
     "https://github.com/hvfrancesco"),
    ("Aashish — IngeTrazo Tutorials",
     "The IngeTrazo Tutorials channel on YouTube, and nine extensions: "
     "MultiView, Phasing Animator, Kitchen Maker, Taper and more.",
     "https://github.com/aashishzharbade-arch"),
    ("Phillip Edwards (Eddy)",
     "Twenty-three extensions in the catalogue: period doors and windows, "
     "roof tiles, brick and block, gutters, fences, Loft, Wrap and more.",
     "https://github.com/eddy-99"),
    ("Dugan Caswell",
     "Levels: heights in the document's units.",
     "https://github.com/consumr"),
    ("David Mavrov",
     "The Bulgarian translation. In 0.6.4, five more translations, "
     "and in 0.6.5, radius and diameter dimensions. In 0.6.6, seven translations polished (#1884).",
     "https://github.com/davidsmavrov-debug"),
    ("KuoYaMu",
     "The Traditional Chinese translation.",
     "https://github.com/KuoYaMu"),
    ("DarkBiscuits",
     "A .skp component 10 000 times too big, traced.",
     "https://github.com/DarkBiscuits"),
    ("İbrahim Halim Gökbulut",
     "Turkish localization and workspace guide.",
     "https://github.com/h-skycloud"),
    ("Luciano Ribeiro",
     "Automatic publishing on Winget (#766).",
     "https://github.com/calieno"),
    ("Tristan Cebulla",
     "History.execute says whether a command ran (#1241), rejected "
     "commands inside run_python reported as reverted (#1242), the "
     "shortcuts page follows actions added later (#1244) and "
     "placing a group honours the workspace's tool filter (#1243).",
     "https://github.com/d1rty-pixel"),
    ("Daniel Ramos",
     "One eye of a stereo pair from the camera (#1174, #1311).",
     "https://github.com/danielcamposramos"),
    ("diegog321",
     "A large .igz could lose a mesh's faces on opening: cause and "
     "fix (#1533).",
     "https://github.com/diegog321"),
    ("Max",
     "Faster .skp import and .igz saving with less memory (#938, "
     "#1145, #1146, #1147) and drawing inside a set reaching its "
     "copies (#1148).",
     "https://github.com/mle-gall"),
    ("moominot",
     "Render Studio, IngeTrazo's main render since 0.6.5: looks, "
     "one-click lights, a live preview, materials and sections for "
     "Blender. The Catalan translation (#1497) and the Location tab "
     "of Model Info (#1502). In 0.6.5, also Enscape lights from .skp "
     "files, per-scene data for extensions and Cut Opening flush with "
     "the wall. In 0.6.6, Cut Opening through layered walls, a faster Render Studio live view and dynamic components kept in .skp export.",
     "https://github.com/moominot"),
    ("renancadastros01-gif",
     "Push/Pull bases kept with Ctrl stay sound and cracked results "
     "are refused (#1155). In 0.6.6, section planes and scenes written to IFC as drawings (#1907).",
     "https://github.com/renancadastros01-gif"),
    ("Henry Salinas Flores",
     "Camera roll with a 3D mouse (#1406). In 0.6.6, navigation with a gamepad (#1913).",
     "https://github.com/salinashf"),
    ("sneffetsd",
     "A preference to swap orbit and pan on the middle button "
     "(#467).",
     "https://github.com/sneffetsd"),
    ("Urkoh00",
     "IFC export writes the project north, the site location and "
     "the owning application (#1498).",
     "https://github.com/Urkoh00"),
    ("Steven South",
     "The cases of a line across a face that closed its openings.",
     "https://github.com/Starrigger"),
    ("Gustavo Grassi",
     "The report of styled edges seen through faces.",
     "https://github.com/gusgrassi"),
    ("Magpius",
     "The report of huge groups freezing the click.",
     "https://github.com/Magpius"),
    ("ahladik",
     "The report of the layers panel closing the program.",
     "https://github.com/ahladik"),
    ("jorce-arg",
     "Confirming Push/Pull deleting lines on Windows and Linux.",
     "https://github.com/jorce-arg"),
    ("刘学森 (LeoSasion)",
     "Faster saving, selection and zoom in large models "
     "(#1620–#1633).",
     "https://github.com/LeoSasion"),
    ("Gian Martinez",
     "Edge layers kept across imports and groups (#1589).",
     "https://github.com/gianmartinez22-pixel"),
    ("anarchitektur",
     "The report of sheet frames showing the wrong layers.",
     "https://github.com/anarchitektur"),
    ("pkosinski1984-collab",
     "The report of section cuts not clipping styled edges.",
     "https://github.com/pkosinski1984-collab"),
    ("Mark Kennedy",
     "The report of Push/Pull putting new geometry on the wrong layer.",
     "https://github.com/mrmonkington"),
    ("Spirou4D",
     "The report of groups and components that could not be rotated.",
     "https://github.com/Spirou4D"),
    ("Ronaldo Alves",
     "Sheets: a shape's size typed while drawing it, and pictures that "
     "resize in proportion. In 0.6.6, title-block fields in every language and restoring a picture's proportions.",
     "https://github.com/ronaldogalves"),
    ("Debarghya Saha",
     "Sheets: lines drawn and stretched by their two ends.",
     "https://github.com/debarghyaRONIN"),
    ("Felipe Breia",
     "The idea of the interface contest and its most voted proposal: the "
     "radial menu.",
     "https://github.com/Felipe-Breia"),
    ("BOBOROSE28",
     "The reports of a texture tint that froze the window and of "
     "softened edges that did not show.",
     "https://github.com/BOBOROSE28"),
    ("lutrigame-code",
     "The report of the Rectangle's square suggestion pulling it off a "
     "snap.",
     "https://github.com/lutrigame-code"),
    ("FirstLine 3D",
     "The report of a subtracted cylinder that left an open result.",
     "https://github.com/firstline3d"),
    ("이유노 (Leeyuno0419)",
     "A standard sheet view shows the whole model through a live section box (#1886).",
     "https://github.com/Leeyuno0419"),
    ("ToS (SteBuTOS)",
     "STL export of the selected objects only (#1873).",
     "https://github.com/SteBuTOS"),
    ("Dmitry Wolf",
     "The report of the Mac trackpad zooming out much faster than in (#1887).",
     "https://github.com/diimdeep"),
    ("jftabellano-hub",
     "The report of rings inside a raised frame that would not push up (#1853).",
     "https://github.com/jftabellano-hub"),
    ("Flávio Martil",
     "The Linux ARM64 packages (#1918).",
     "https://github.com/flaviomartil"),
    ("sebaapg1",
     "Two fingers on the Mac trackpad pan the view (#1938).",
     "https://github.com/sebaapg1"),
    ("Jaceguay Zukoski",
     "The report of Push/Pull flattening finely segmented outlines (#1942).",
     "https://github.com/jaceguay"),
    ("j-or-ge",
     "The report of Push/Pull leaving some faces without volume (#1946).",
     "https://github.com/j-or-ge"),
]

#: Roll speed: pixels per tick, and the tick.
ROLL_PX = 1
ROLL_MS = 45


def _credits_html(people) -> str:
    rows = []
    for name, role, link in people:
        who = (f"<a href='{link}'><b>{name}</b></a>" if link
               else f"<b>{name}</b>")
        if name in STARRED:
            who = f"<span style='color:#e8a33d'>★</span> {who}"
        rows.append(f"<p{_DIR()} style='margin:0 0 10px 0'>{who}<br>{tr(role)}</p>")
    return "".join(rows)


def _DIR() -> str:  # noqa: N802
    """A paragraph's direction attribute: rich text picks each paragraph's
    direction from its first letter, and a credit starts with a Latin
    name — right to left (#1067) it is said outright. Nothing left to
    right."""
    from views.rtl import is_rtl_ui
    return " dir='rtl'" if is_rtl_ui() else ""


class _Fade(QWidget):
    """Soft top and bottom edges over the roll, in the window's colour."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def paintEvent(self, event) -> None:  # noqa: N802
        from PySide6.QtGui import QColor, QLinearGradient, QPainter
        bg = self.palette().window().color()
        clear = QColor(bg)
        clear.setAlpha(0)
        p = QPainter(self)
        edge = min(22, self.height() // 4)
        for y0, y1, a, b in ((0, edge, bg, clear),
                             (self.height() - edge, self.height(), clear, bg)):
            g = QLinearGradient(0, y0, 0, y1)
            g.setColorAt(0.0, a)
            g.setColorAt(1.0, b)
            p.fillRect(0, y0, self.width(), y1 - y0, g)
        p.end()


class _Credits(QWidget):
    """Every contributor, rolling up slowly and looping, like film credits.
    Two copies of the list sit one above the other; when the first has
    rolled out of view the roll starts over, seamlessly. The pointer over
    it stops the roll and the wheel scrolls it by hand, both ways (Marco:
    «me gustaría poder scrollear para saber qué usuarios hay apoyando»);
    it rolls on again when the pointer leaves."""

    LINES = 11

    def __init__(self, people, parent=None) -> None:
        super().__init__(parent)
        self._people = list(people)
        html = _credits_html(self._people)
        self._copies = []
        for _ in range(2):
            lab = QLabel(html, self)
            lab.setWordWrap(True)
            lab.setTextFormat(Qt.RichText)
            lab.setOpenExternalLinks(True)
            lab.setAlignment(Qt.AlignLeft | Qt.AlignTop)
            self._copies.append(lab)
        self._fade = _Fade(self)
        self.setFixedHeight(self.fontMetrics().lineSpacing() * self.LINES + 8)
        self._offset = 0.0
        self._span = 1
        self._timer = QTimer(self)
        self._timer.setInterval(ROLL_MS)
        self._timer.timeout.connect(self.tick)
        self._timer.start()

    @property
    def running(self) -> bool:
        return self._timer.isActive()

    @property
    def offset(self) -> float:
        return self._offset

    @property
    def span(self) -> int:
        return self._span

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        w = self.width()
        self._span = max(1, self._copies[0].heightForWidth(w))
        for lab in self._copies:
            lab.resize(w, self._span)
        self._fade.setGeometry(0, 0, w, self.height())
        self._place()

    def tick(self) -> None:
        self._offset = (self._offset + ROLL_PX) % self._span
        self._place()

    def scroll_by(self, pixels: float) -> None:
        """Move the roll by hand (positive = on down the list), looping."""
        self._offset = (self._offset + pixels) % self._span
        self._place()

    def wheelEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        steps = event.angleDelta().y() / 120.0
        self.scroll_by(-steps * self.fontMetrics().lineSpacing() * 3)
        event.accept()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()                  # read a name without it moving
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._timer.start()
        super().leaveEvent(event)

    def _place(self) -> None:
        y = -int(self._offset)
        self._copies[0].move(0, y)
        self._copies[1].move(0, y + self._span)
        self._fade.raise_()


def system_info(version: str, gl_line: str = "") -> str:
    """The lines a bug report needs (#476), as plain text to paste in an
    issue: program, system, Python, Qt, OpenGL, screen and language.

    Always in English, whatever the interface language, so whoever reads
    the report can read it too. Nothing personal: no user name, no paths."""
    import platform

    import PySide6
    from PySide6.QtCore import qVersion
    from PySide6.QtWidgets import QApplication

    from core.i18n import current_language

    lines = [f"IngeTrazo {version} ({_build()})",
             f"OS: {_os_name()} ({platform.machine()})",
             f"Python: {platform.python_version()}",
             f"Qt: {qVersion()}, PySide6: {PySide6.__version__}"]
    if gl_line:
        lines.append(f"OpenGL: {gl_line}")
    app = QApplication.instance()
    screen = app.primaryScreen() if app is not None else None
    if screen is not None:
        size = screen.size()
        lines.append(f"Screen: {size.width()}x{size.height()} "
                     f"@ {screen.devicePixelRatio():g}x")
    lines.append(f"Language: {current_language()}")
    return "\n".join(lines)


def _build() -> str:
    """How this copy runs: a Flatpak or an AppImage say so — a Flatpak is
    not frozen, and read «from source» in reports."""
    import os
    import sys
    if os.environ.get("FLATPAK_ID"):
        return "Flatpak"
    if os.environ.get("APPIMAGE"):
        return "AppImage"
    return "packaged" if getattr(sys, "frozen", False) else "from source"


def _os_name() -> str:
    """The system, in words no locale translates. ``platform.platform()``
    asks ``uname -p``, which answers in the user's language: a Spanish
    Linux reported «…-x86_64-desconocido-with-glibc2.43»."""
    import platform
    system = platform.system()
    if system == "Darwin":
        return f"macOS {platform.mac_ver()[0]}"
    if system == "Windows":
        return f"Windows {platform.release()} ({platform.version()})"
    name = f"{system} {platform.release()}"
    try:
        pretty = platform.freedesktop_os_release().get("PRETTY_NAME")
    except OSError:
        pretty = None
    return f"{name}, {pretty}" if pretty else name


class AboutDialog(QDialog):
    def __init__(self, parent, version: str, gl_line: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("About IngeTrazo"))
        self.setMinimumWidth(480)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(18, 18, 18, 14)
        outer.setSpacing(16)
        from PySide6.QtWidgets import QApplication
        icon = QApplication.windowIcon()
        if not icon.isNull():
            pic = QLabel(self)
            pic.setPixmap(icon.pixmap(64, 64))
            pic.setAlignment(Qt.AlignTop)
            outer.addWidget(pic, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(4)
        outer.addLayout(col, 1)

        def para(html: str) -> QLabel:
            if _DIR():
                html = f"<div{_DIR()}>{html}</div>"
            lab = QLabel(html, self)
            lab.setWordWrap(True)
            lab.setTextFormat(Qt.RichText)
            lab.setOpenExternalLinks(True)
            col.addWidget(lab)
            return lab

        # The top is one compact block, so the credits below get the room
        # (Marco, 23-09).
        gl = f"<br><small>OpenGL: {gl_line}</small>" if gl_line else ""
        from core._native import engine
        # Which engine computes the heavy parts (Rust when the experimental
        # native engine is on and loads) — the first thing a report needs.
        gl += f"<br><small>{tr('Engine')}: {engine()}</small>"
        # What changed in this and every version, beside the number.
        from core.update_check import RELEASES_PAGE
        news_text = tr("What's New")
        news = f" · <a href='{RELEASES_PAGE}'>{news_text}</a>"
        para("<b style='font-size:15px'>IngeTrazo</b> "
             f"{tr('Version')} {version}{news}{gl}<br>"
             f"{tr('Free 3D modeler for architecture, engineering and 3D design.')}<br>"
             f"{tr('Created by')} <b>Marco Sumari Tellez</b> — "
             f"{tr('Civil Engineer — Arequipa, Peru')}")
        head = para(f"<b>{tr('With contributions from')}</b>")
        head.setContentsMargins(0, 8, 0, 0)
        self.credits = _Credits(CONTRIBUTORS, self)
        col.addWidget(self.credits)
        para("<small><a href='https://github.com/ingelibre/ingetrazo-extensions'>"
             f"{tr('Thanks as well to all the authors of the extensions catalogue')}"
             "</a>.</small>")
        para(f"<small>{tr('And thanks to everyone who tries IngeTrazo and reports what they find.')}</small>")
        para(f"<small>{tr('Licensed under GPL-3.0-or-later.')} · "
             "<a href='https://github.com/ingelibre/ingetrazo'>"
             "github.com/ingelibre/ingetrazo</a></small>")
        buttons = QDialogButtonBox(QDialogButtonBox.Ok, self)
        buttons.accepted.connect(self.accept)
        # What to paste in a bug report, one click away (#476).
        self._info = system_info(version, gl_line)
        self.copy_button = buttons.addButton(
            tr("Copy to clipboard"), QDialogButtonBox.ActionRole)
        self.copy_button.setToolTip(self._info)
        self.copy_button.clicked.connect(self.copy_info)
        col.addWidget(buttons)

    def copy_info(self) -> None:
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setText(self._info)
        self.copy_button.setText(tr("Copied"))
        # Tied to the button: closing the dialog first cancels the reset.
        QTimer.singleShot(
            1500, self.copy_button,
            lambda: self.copy_button.setText(tr("Copy to clipboard")))
