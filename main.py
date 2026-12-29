"""IngeTrazo entry point.

Free 3D modeler for architecture, engineering and 3D design.
Part of the IngePresupuestos ecosystem (modeling → quantity takeoff → budget).

Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
Licensed under GPL-3.0-or-later. See LICENSE.
"""
from __future__ import annotations

import faulthandler
import os
import sys
from pathlib import Path

# Before any thread allocates (see core.malloc_arenas).
from core import malloc_arenas
malloc_arenas.limit()

# Black box: a native crash (GL driver, Qt) kills the process without a
# Python traceback — faulthandler leaves the Python stacks of every thread
# in this file so the next "it just closed" has an autopsy. It lives in the
# user's log folder (core.paths.user_log_dir), beside ingetrazo-errors.log:
# the install folder is read-only under Program Files, and a windowed .exe
# has no sys.stderr to fall back on (the v0.3.8/v0.3.9 Windows startup
# crash: "sys.stderr is None").
from core.paths import open_crash_log
_crash_log = open_crash_log()
if _crash_log is not None:
    faulthandler.enable(file=_crash_log)
elif sys.stderr is not None:
    faulthandler.enable()

# Native Wayland is the default. Known cosmetic tradeoff (2026-07-12): the
# compositor interleaves stale GL viewport frames under fast zoom bursts (a
# brief ghost/double image; flawless under XWayland, but XWayland degrades
# mixed-DPI multi-monitor setups — the audience's common rig). Escape hatch
# if the ghost bothers you: run with QT_QPA_PLATFORM=xcb. Re-test the ghost
# when Mutter/Qt update; no app-side workaround cured it (see CLAUDE.md).

from PySide6.QtCore import (QEvent, QLibraryInfo, QSettings, Qt,
                            QTranslator)
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtWidgets import QApplication

from core import i18n


def _init_language() -> None:
    """Load the saved UI language, or follow the system's.

    Reads the persisted choice from :class:`QSettings`; with none yet, or
    "Same as the system" chosen (#818), the OS display language picks the
    closest catalog (see :func:`core.i18n.language_for_locales`).
    """
    lang = i18n.resolve_language(QSettings().value("language"))
    i18n.set_language(lang)
    _install_qt_translator(lang)
    # Arabic (#1067) and the other right-to-left languages mirror the
    # interface. Qt would do it from its own catalogue's QT_LAYOUT_DIRECTION
    # entry, which the buttons-only translator leaves out on purpose.
    from views.rtl import apply_language_direction
    app = QApplication.instance()
    if app is not None:
        apply_language_direction(app, lang)
        # Lao (#850) on Windows: a font that holds the script, so its marks
        # compose with their consonants.
        from views.script_fonts import apply_script_font
        apply_script_font(app, lang)


class _ButtonsOnlyTranslator(QTranslator):
    """Qt's own catalog, limited to the standard button texts.

    ``qtbase_<lang>.qm`` also names the keys — «Control+Mayúsculas+Re Pág»
    for Ctrl+Shift+PgUp in menus, tooltips and the shortcut editor — and
    the shortcuts stay in English on purpose. The button texts live in
    these contexts; everything else is left untranslated. QColorDialog
    joins them (#1178): the colour picker's own labels («Basic colors»,
    «Custom colors», the channel names) are plain words, no key names,
    so they translate with the rest of the interface."""

    _CONTEXTS = frozenset({"QPlatformTheme", "QMessageBox",
                           "QDialogButtonBox", "QColorDialog"})

    _BUILTIN = {
        "vi": {
            "&OK": "&Đồng ý",
            "OK": "Đồng ý",
            "&Cancel": "Hủy",
            "Cancel": "Hủy",
            "&Yes": "&Có",
            "Yes": "Có",
            "&No": "&Không",
            "No": "Không",
            "&Save": "&Lưu",
            "Save": "Lưu",
            "&Discard": "&Hủy thay đổi",
            "Discard": "Hủy thay đổi",
            "&Close": "&Đóng",
            "Close": "Đóng",
            "&Apply": "&Áp dụng",
            "Apply": "Áp dụng",
            "&Open": "&Mở",
            "Open": "Mở",
            "&Help": "&Trợ giúp",
            "Help": "Trợ giúp",
            "Don't Save": "Không lưu",
            "&Don't Save": "&Không lưu",
            "Reset": "Đặt lại",
            "Restore Defaults": "Khôi phục mặc định",
        }
    }

    # Languages Qt ships no qtbase_<lang>.qm for: their Cancel, Yes, No…
    # read in English beside the rest of the window.
    _ORDER = ("OK", "Cancel", "Yes", "No", "Save", "Discard", "Close",
              "Apply", "Open", "Help", "Don't Save", "Reset",
              "Restore Defaults")
    _WORDS = {
        "el": ("OK", "Ακύρωση", "Ναι", "Όχι", "Αποθήκευση", "Απόρριψη",
               "Κλείσιμο", "Εφαρμογή", "Άνοιγμα", "Βοήθεια",
               "Χωρίς αποθήκευση", "Επαναφορά", "Επαναφορά προεπιλογών"),
        "eu": ("Ados", "Utzi", "Bai", "Ez", "Gorde", "Baztertu", "Itxi",
               "Aplikatu", "Ireki", "Laguntza", "Ez gorde", "Berrezarri",
               "Berrezarri lehenetsiak"),
        "hi": ("ठीक है", "रद्द करें", "हाँ", "नहीं", "सहेजें", "बदलाव छोड़ें",
               "बंद करें", "लागू करें", "खोलें", "सहायता", "न सहेजें",
               "रीसेट करें", "डिफ़ॉल्ट सेटिंग बहाल करें"),
        "id": ("OK", "Batal", "Ya", "Tidak", "Simpan", "Buang", "Tutup",
               "Terapkan", "Buka", "Bantuan", "Jangan simpan", "Atur ulang",
               "Kembalikan bawaan"),
        "lo": ("ຕົກລົງ", "ຍົກເລີກ", "ແມ່ນ", "ບໍ່", "ບັນທຶກ", "ຖິ້ມ", "ປິດ",
               "ນຳໃຊ້", "ເປີດ", "ຊ່ວຍເຫຼືອ", "ບໍ່ບັນທຶກ", "ຕັ້ງຄືນໃໝ່",
               "ຄືນຄ່າເລີ່ມຕົ້ນ"),
        "mk": ("Во ред", "Откажи", "Да", "Не", "Зачувај", "Отфрли",
               "Затвори", "Примени", "Отвори", "Помош", "Не зачувувај",
               "Ресетирај", "Врати стандардни"),
        "ro": ("OK", "Anulează", "Da", "Nu", "Salvează", "Renunță",
               "Închide", "Aplică", "Deschide", "Ajutor", "Nu salva",
               "Resetează", "Restabilește valorile implicite"),
        "sr": ("У реду", "Откажи", "Да", "Не", "Сачувај", "Одбаци",
               "Затвори", "Примени", "Отвори", "Помоћ", "Не чувај",
               "Ресетуј", "Врати подразумеване"),
        "th": ("ตกลง", "ยกเลิก", "ใช่", "ไม่", "บันทึก", "ละทิ้ง", "ปิด",
               "นำไปใช้", "เปิด", "วิธีใช้", "ไม่บันทึก", "รีเซ็ต",
               "คืนค่าเริ่มต้น"),
    }
    for _code, _words in _WORDS.items():
        _BUILTIN[_code] = {}
        for _src, _word in zip(_ORDER, _words):
            _BUILTIN[_code][_src] = _word
            _BUILTIN[_code]["&" + _src] = (
                "&" + _word if _word[:1].isascii() or _code in ("el", "mk",
                                                                "ro", "sr")
                else _word)
    del _code, _words, _src, _word

    def __init__(self) -> None:
        super().__init__()
        self._qt = QTranslator()
        self._lang = ""

    def load_qt(self, lang: str) -> bool:
        self._lang = lang
        if lang in self._BUILTIN:
            return True
        folder = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
        return self._qt.load(f"qtbase_{lang.replace('-', '_')}", folder)

    def isEmpty(self) -> bool:
        if self._lang in self._BUILTIN:
            return False
        return self._qt.isEmpty()

    def translate(self, context, source, disambiguation=None, n=-1):
        if context not in self._CONTEXTS:
            return None                   # not ours: Qt keeps its text
        if self._lang in self._BUILTIN:
            trans = self._BUILTIN[self._lang].get(source)
            if trans:
                return trans
        return self._qt.translate(context, source, disambiguation, n)


#: Kept alive for the whole session: Qt drops a translator that is freed.
_qt_translator: QTranslator | None = None


def _install_qt_translator(lang: str) -> None:
    """Let Qt name its standard buttons in ``lang`` too.

    Our catalog only covers ``tr()`` strings; the standard buttons of
    QMessageBox and QDialogButtonBox (OK, Cancel, Yes, No…) come from
    Qt's own ``qtbase_<lang>.qm``, which PySide6 ships. Without it they
    stayed in English under every language. A missing file just leaves
    them in English, as before."""
    global _qt_translator
    if lang == "en":
        return
    translator = _ButtonsOnlyTranslator()
    if translator.load_qt(lang):
        QApplication.installTranslator(translator)
        _qt_translator = translator

from views.main_window import MainWindow


def _configure_surface_format() -> None:
    """Request an OpenGL 3.3 Core context with an explicit 24-bit depth buffer.

    Without this, hidden-line removal silently degrades: some platforms hand
    QOpenGLWidget a context with no (or 16-bit) depth buffer, and faces stop
    occluding back-facing edges.
    """
    fmt = QSurfaceFormat()
    # On Windows the version stays out of the application default: with an
    # NVIDIA driver a default that asks for 3.3 made Qt compose the whole
    # top-level window with a wrong transform — a warped black triangle
    # where the toolbars and panels were, after a zoom or a pan (#1830).
    # The viewport asks for its own 3.3 Core context, so nothing that draws
    # 3D loses it. macOS keeps it: there a Core profile needs the version
    # for the shared context to match the viewport's.
    if sys.platform != "win32":
        fmt.setVersion(3, 3)
    fmt.setProfile(QSurfaceFormat.CoreProfile)
    fmt.setDepthBufferSize(24)
    fmt.setStencilBufferSize(8)
    # NO setSamples here: MSAA lives in the viewport's offscreen scene FBO
    # (whose blit to the widget is the resolve). A multisampled widget/window
    # surface never antialiased the blitted scene, and its extra resolve step
    # interleaved stale frames on Wayland — the "ghost image" during fast zoom.
    QSurfaceFormat.setDefaultFormat(fmt)


def _share_gl_contexts() -> None:
    """Make every GL context of the application share its buffers with the
    others. Before the QApplication exists: Qt makes the global share
    context with it, in the default format set just before.

    Without it only the views of one window shared, through that window's
    own context, and each view sent its own copy of a point cloud — four
    views, four copies of a scan of five million points. One copy now
    serves them all, in whatever window (views/viewport/pointclouds.py).
    A view taken to a window of its own also keeps its context: Qt has
    nothing to make again."""
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)


def _open_document_in(window, doc: "Path") -> None:
    """Open *doc* in *window*: .igz as the document, .skp imported through
    the native backend after the first paint (big models parse for seconds —
    the window must be visible, not frozen pre-show). Shared by the initial
    launch and the single-instance second-launch handler."""
    # The extensions first, if the window deferred them (#440): one of them
    # may own this file type. A no-op once they are loaded.
    if hasattr(window, "load_extensions"):
        window.load_extensions()
    ext = doc.suffix.lower()
    if hasattr(window, "documents") and (
            ext in (".igz", ".skp", ".dae", ".dxf", ".dwg")
            or ext in getattr(window, "file_openers", {})):
        # Projects in tabs (#1066): the document comes in a tab of its own
        # (or its tab comes to the front), so nothing is discarded and
        # nothing needs asking. An .skp after the first paint, as below (a
        # big one parses for seconds); the rest at once — a cold start
        # queues the units question right after this call, and it must not
        # come up in the middle of the load.
        if ext == ".skp":
            from PySide6.QtCore import QTimer
            QTimer.singleShot(0, lambda: window.open_path(doc))
        else:
            window.open_path(doc)
        return
    if ext == ".igz" or ext in getattr(window, "file_openers", {}):
        # A document REPLACES the drawing this window holds. File ▸ Open
        # and Open Recent ask about unsaved changes before they call
        # open_path; a path arriving from outside — a double-click handed
        # over by the single instance, a macOS FileOpen event — had nobody
        # asking, so the running drawing went away silently (issue #956).
        # Ask here, at the seam every outside route shares. A cold launch
        # holds nothing to lose, so the question is a no-op there, and an
        # import (the .skp branch below) only ADDS to the drawing and is
        # not asked, like File ▸ Import.
        from core.i18n import tr
        confirm = getattr(window, "_confirm_discard", None)
        if confirm is not None and not confirm(
                tr("Discard current drawing and open another?")):
            return
        window.open_path(doc)       # an extension's own type goes to its opener
    elif ext == ".skp":
        from PySide6.QtCore import QTimer

        def _open_skp():
            if window.import_skp_path(doc) and hasattr(window, "_on_zoom_extents"):
                window._on_zoom_extents()

        QTimer.singleShot(0, _open_skp)


class _App(QApplication):
    """QApplication subclass so macOS's file-open Apple Event reaches the
    same code path as the argv-based association used on Linux/Windows.

    Double-clicking an associated file on Linux/Windows hands the path as
    plain ``argv[1]`` (see the single-instance block in ``main()``); macOS
    never does that — Launch Services always starts the app with a bare
    argv and delivers the path afterwards as a ``QFileOpenEvent``
    (``QEvent.FileOpen``, Qt's wrapper for the OS's ``kAEOpenDocuments``
    Apple Event). Without this override a macOS double-click on a ``.igz``
    silently opened a blank "Untitled" window — the document never arrived.
    """

    def __init__(self, argv: list[str]) -> None:
        super().__init__(argv)
        from core.macos_accessibility import install_cocoa_accessibility_fix
        try:
            install_cocoa_accessibility_fix(self)
        except RuntimeError as error:
            # The workaround only guards against a crash when an
            # accessibility client inspects the window; a Mac with another
            # Qt, or a source checkout without Apple's command line tools,
            # must still start (it ran before PR #657 the same way).
            print(f"IngeTrazo: Cocoa accessibility fix not installed: {error}",
                  file=sys.stderr)
        self.open_window = None            # set once MainWindow exists
        self.pending_open_path: Path | None = None

    def event(self, e) -> bool:
        if e.type() == QEvent.Type.FileOpen:
            path = Path(e.file())
            if self.open_window is not None:
                _open_document_in(self.open_window, path)
            else:
                # Arrived before MainWindow exists — a cold macOS launch can
                # deliver it this early. main() flushes this once it does.
                self.pending_open_path = path
            return True
        return super().event(e)


#: What resources/shaders must hold for the 3D view (see --check).
SHADERS = (
    "ao.frag",
    "ao.vert",
    "ao_apply.frag",
    "ao_blur.frag",
    "basic.frag",
    "basic.vert",
    "depth.frag",
    "depth.vert",
    "edges.frag",
    "edges.geom",
    "edges.vert",
    "grid.frag",
    "moving.frag",
    "moving.vert",
    "panorama.frag",
    "panorama.vert",
    "points.frag",
    "points.vert",
    "style_ground.frag",
    "style_ground.vert",
)


def _self_check() -> int:
    """Report whether this install can find everything it needs; --check.

    A packaged build can be missing a shader, a translation or a texture and
    still start, then fail the first time the user needs the piece. This is
    what CI asserts on after building the AppImage, and what to run when an
    install misbehaves. (Same contract as IngeCAD's --check.)
    """
    import shutil

    from core.paths import app_root, is_frozen
    from core.version import __version__

    root = app_root()
    print(f"IngeTrazo {__version__}")
    print(f"  packaged   : {'yes' if is_frozen() else 'no (running from the repo)'}")
    print(f"  app root   : {root}")

    problems: list[str] = []
    if sys.platform == "darwin" and is_frozen():
        from core.macos_accessibility import LIBRARY_NAME
        cocoa_fix = root / "resources" / "native" / LIBRARY_NAME
        print(f"  Cocoa a11y fix : {'found' if cocoa_fix.is_file() else 'MISSING'}  {cocoa_fix}")
        if not cocoa_fix.is_file():
            problems.append("Cocoa accessibility fix")
    # Only files something actually reads at runtime.
    for label, path in (
        # Every shader, by name: 0.6.3 shipped without edges.geom, and the
        # view went blank as soon as a style or a layer needed it (#1541).
        *((name, root / "resources" / "shaders" / name) for name in SHADERS),
        ("translations", root / "i18n" / "es.json"),
        ("texture library", root / "resources" / "textures" / "library.json"),
        ("components", root / "resources" / "components" / "components.json"),
        ("app icon", root / "resources" / "icons" / "ingetrazo_256.png"),
    ):
        ok = path.is_file()
        print(f"  {label:<15}: {'found' if ok else 'MISSING'}  {path}")
        if not ok:
            problems.append(label)

    # DWG import goes through LibreDWG's dwg2dxf (#101). Linux and Windows
    # packages carry it and a package without it is broken. macOS gets it
    # from release-macos.yml (built from the LibreDWG tarball), so a macOS
    # build from a plain checkout legitimately has none: reported, not
    # fatal. find_dwg2dxf ignores a binary built for another OS, so the
    # Linux ELF kept in vendor/ is never mistaken for a working converter.
    from formats.dwg_bridge import find_dwg2dxf
    dwg = find_dwg2dxf()
    print(f"  DWG converter  : {'found' if dwg else 'MISSING'}  {dwg or ''}")
    if dwg is None and is_frozen() and sys.platform != "darwin":
        problems.append("DWG converter")

    # The optional native kernels (rust/ingetrazo_core): without them the
    # Python code runs, so a missing module is not a fault — except in a
    # build that promises them, which sets INGETRAZO_REQUIRE_RUST. The
    # engine is off by default (Preferences), so the check asks whether
    # the module is there and loads, not whether it is on.
    from core._native import available, engine
    mod = available()
    print(f"  engine         : {engine()}"
          + (f" (Rust {mod.__version__} available)" if mod else ""))
    if mod is None and os.environ.get("INGETRAZO_REQUIRE_RUST") == "1":
        problems.append("native engine")
    if mod is not None:
        # Which C++ library's QVector3D length the kernels copy bit for bit
        # (none: those kernels stay in Python, e.g. Qt built another way).
        from core._native import qt_hypot
        print(f"  vector length  : {qt_hypot() or 'Python (no formula matches)'}")

    # ``ingetrazo --mcp`` runs scripts/ingetrazo_mcp.py by path, and that
    # server reads its recipe book from core.ai_recipes. The Flatpak of
    # 0.4.9 shipped without scripts/ at all: the app ran, and the MCP door
    # was simply dead — the same family as the skp scaffold below. A recipe
    # book that fails to import is worse than missing, because the server
    # still answers and the model goes back to probing the API by hand.
    script = root / "scripts" / "ingetrazo_mcp.py"
    ok = script.is_file()
    print(f"  MCP server     : {'found' if ok else 'MISSING'}  {script}")
    if not ok:
        problems.append("MCP server")
    try:
        from core.ai_recipes import reference

        text = reference()
        ok = "revolve(" in text and "house(" in text
        where = f"{len(text)} chars"
    except Exception as exc:  # noqa: BLE001 - unimportable in this bundle
        ok, where = False, f"({exc})"
    print(f"  AI recipe book : {'found' if ok else 'MISSING'}  {where}")
    if not ok:
        problems.append("AI recipe book")

    # The bundled extensions are loaded by path, so the package builder
    # never sees what they import. 0.5.6 left views.fold_section out and the
    # AI assistant, the MCP bridge and Render with Blender showed «error
    # loading» on Windows (#208): import each one here, as the app would.
    import importlib.util
    broken = []
    for plugin in sorted((root / "plugins").glob("*.py")):
        if plugin.name.startswith("_"):
            continue
        try:
            spec = importlib.util.spec_from_file_location(
                f"_check_plugin_{plugin.stem}", plugin)
            spec.loader.exec_module(importlib.util.module_from_spec(spec))
        except Exception as exc:  # noqa: BLE001 - any failure is the report
            broken.append(f"{plugin.stem} ({exc})")
    # The packages (Render Studio) too, every module of them: setup()
    # imports them only when it runs, so a module the build left out would
    # show up as a load error on the user's screen, not here.
    import pkgutil
    for init in sorted((root / "plugins").glob("*/__init__.py")):
        name = f"_check_plugin_{init.parent.name}"
        try:
            spec = importlib.util.spec_from_file_location(
                name, init, submodule_search_locations=[str(init.parent)])
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            for info in pkgutil.iter_modules([str(init.parent)]):
                if info.ispkg and info.name == "blender":
                    continue                # Blender's scripts: bpy
                importlib.import_module(f"{name}.{info.name}")
        except Exception as exc:  # noqa: BLE001 - any failure is the report
            broken.append(f"{init.parent.name} ({exc})")
    print(f"  extensions     : {'all load' if not broken else 'BROKEN'}"
          f"  {'; '.join(broken)}")
    if broken:
        problems.append("extensions")

    # openskp before 1.8 shipped a blank .skp template that its writer
    # built files on top of. IngeTrazo never distributes it (1.8 builds the
    # document in code): a bundle that carries it is a packaging regression.
    try:
        from importlib import resources

        scaffold = resources.files("openskp") / "_scaffold" / "blank_v17.skp"
        shipped = scaffold.is_file()
    except Exception:  # openskp itself missing: reported below
        shipped = False
    print(f"  skp template   : {'SHIPPED (remove it)' if shipped else 'not shipped'}")
    if shipped and getattr(sys, "frozen", False):
        problems.append(".skp writer template shipped")

    # openskp 1.3.0 triangulates with mapbox_earcut, a NATIVE extension that
    # ``import openskp`` needs before it will load at all. Reported on its
    # own line.
    try:
        import mapbox_earcut  # noqa: F401
        ok, where = True, getattr(mapbox_earcut, "__file__", "?")
    except Exception as exc:  # noqa: BLE001 — a bundle without the .so
        ok, where = False, f"({exc})"
    print(f"  earcut (openskp): {'found' if ok else 'MISSING'}  {where}")
    if not ok:
        problems.append("mapbox_earcut")

    # The Solid Tools' boolean kernel, another native extension imported
    # only when a tool runs — a bundle without it fails at the first click.
    try:
        import manifold3d  # noqa: F401
        ok, where = True, getattr(manifold3d, "__file__", "?")
    except Exception as exc:  # noqa: BLE001
        ok, where = False, f"({exc})"
    print(f"  manifold3d     : {'found' if ok else 'MISSING'}  {where}")
    if not ok:
        problems.append("manifold3d")

    # Qt's own catalog for the standard buttons (see _install_qt_translator).
    # Optional: without the file the buttons stay in English, as before, so
    # it is reported but never fails the check.
    try:
        from PySide6.QtCore import QLibraryInfo
        folder = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
        have = sorted(f.stem[len("qtbase_"):] for f in folder.glob("qtbase_*.qm"))
        where = f"{len(have)} languages, es {'yes' if 'es' in have else 'NO'}  {folder}"
    except Exception as exc:  # noqa: BLE001
        where = f"({exc})"
    print(f"  Qt buttons (opt): {where}")

    # Qt's HTTPS (extension manager, map tiles): the Windows package ships
    # no OpenSSL backend, so Qt never picks up a foreign libssl left in
    # System32 (#564). Read from the plugin folder: asking Qt which
    # backends exist would itself load OpenSSL.
    if sys.platform == "win32":
        try:
            from PySide6.QtCore import QLibraryInfo
            tls = Path(QLibraryInfo.path(
                QLibraryInfo.LibraryPath.PluginsPath)) / "tls"
            have = sorted(p.stem for p in tls.glob("*.dll"))
        except Exception as exc:  # noqa: BLE001
            have, tls = [], f"({exc})"
        print(f"  TLS (Qt)       : {', '.join(have) or 'none'}  {tls}")
        if is_frozen() and ("qopensslbackend" in have
                            or "qschannelbackend" not in have):
            problems.append("Qt TLS backend")

    if problems:
        print(f"\nNOT OK — missing: {', '.join(problems)}")
        return 1
    print("\nOK")
    return 0


def _run_mcp_server() -> int:
    """``ingetrazo --mcp``: the stdio MCP server, from the packaged app —
    no Python install needed on the user's machine. The script is shipped
    as data and run by path so the checkout and the package share one file.
    A windowed Windows exe has no console, but a client that spawns us with
    pipes hands valid handles and Python wires them up; when it did not,
    there is nobody to talk to and we say so."""
    from core.paths import app_root
    script = app_root() / "scripts" / "ingetrazo_mcp.py"
    if sys.stdin is None or sys.stdout is None:
        try:
            sys.stdin = open(0, "r", encoding="utf-8")
            sys.stdout = open(1, "w", encoding="utf-8")
        except OSError:
            return 2
    # The rest of the line is the server's own (``--headless --open …``:
    # it starts a window-less IngeTrazo of its own to talk to).
    sys.argv = [str(script)] + [a for a in sys.argv[1:] if a != "--mcp"]
    import runpy
    try:
        runpy.run_path(str(script), run_name="__main__")
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else 0
    return 0


# The command line that works without a window: ``-p`` (or any of the
# others) in argv switches to it; anything else is the GUI's, as before.
_CLI_FLAGS = frozenset({"-i", "--input-file", "-o", "--output-file",
                        "-p", "--create-pdf", "-h", "--help"})


def _wants_cli(argv: list[str]) -> bool:
    return any(a.split("=", 1)[0] in _CLI_FLAGS for a in argv)


def _server_argv(argv: list[str]) -> list[str]:
    """``ingetrazo --server [file.igz] [--port N] [flags…]`` — the short form
    Marco asked for (19-11) of ``--headless --ai-bridge --open file.igz``:
    the same mode, the same code (PR #1494's ``--headless``), not a second
    window-less run. The other ``--headless`` flags are taken as they are."""
    out = ["--headless", "--ai-bridge"]
    rest = [a for a in argv if a not in ("--server", "--headless",
                                         "--ai-bridge")]
    takes_value = {"--open", "--port", "--ready-file", "--save-format"}
    i = 0
    while i < len(rest):
        a = rest[i]
        if a in takes_value and i + 1 < len(rest):
            out += [a, rest[i + 1]]
            i += 2
            continue
        if not a.startswith("-") and "--open" not in out:
            out += ["--open", a]          # the positional document
        else:
            out.append(a)
        i += 1
    return out


def _wants_headless(argv: list[str]) -> bool:
    """``--headless`` — unless the line is the PDF export's, which is
    window-less already (``--help`` then is the headless one's)."""
    pdf = _CLI_FLAGS - {"-h", "--help"}
    return "--headless" in argv and not any(
        a.split("=", 1)[0] in pdf for a in argv)


def _attach_console() -> None:
    from views.headless import attach_console
    attach_console()


def _parse_cli(argv: list[str]):
    import argparse
    parser = argparse.ArgumentParser(
        prog="ingetrazo",
        description="IngeTrazo without a window: open a document and "
                    "export its sheets.")
    parser.add_argument("-i", "--input-file", required=True, type=Path,
                        help="the document to open (.igz)")
    parser.add_argument("-o", "--output-file", type=Path,
                        help="the PDF to write (default: the input file "
                             "with .pdf, beside it)")
    parser.add_argument("-p", "--create-pdf", action="store_true",
                        help="export all the sheets into one PDF, as "
                             "Export all sheets (PDF) does")
    args = parser.parse_args(argv)
    if not args.create_pdf:
        parser.error("nothing to do: add -p/--create-pdf")
    return args


def _run_cli(argv: list[str]) -> int:
    """``ingetrazo -i Casa.igz -p [-o Casa.pdf]``: open the document and
    run Export all sheets (PDF) on it — every sheet, one PDF, each page
    at its own paper size — with no window on screen.

    The sheets' views are GL renders, so the main window is still built
    and "shown" (that is what gives the viewport its GL context), but with
    ``WA_DontShowOnScreen``: nothing reaches the desktop. No single
    instance either: a running IngeTrazo is neither asked nor disturbed."""
    _attach_console()
    args = _parse_cli(argv)
    src = args.input_file.resolve()
    if not src.is_file():
        print(f"ingetrazo: no such file: {src}", file=sys.stderr)
        return 2
    out = (args.output_file or src.with_suffix(".pdf")).resolve()

    app = _headless_app()
    from views.headless import DialogRefuser, build_hidden_window, open_quietly
    window = build_hidden_window(app)
    if getattr(window.viewport, "_gl", None) is None:
        print("ingetrazo: no OpenGL context — the sheets' views will come "
              "out empty", file=sys.stderr)

    # Opening must not stop to ask: no progress bar on screen, and an
    # auto-saved copy of the document is left alone — the file on disk is
    # what gets exported. A failure's message box is answered at once.
    refuser = DialogRefuser()
    app.installEventFilter(refuser)
    opened = open_quietly(window, src)
    if not opened:
        print(f"ingetrazo: could not open {src}", file=sys.stderr)
        for text in refuser.refused:
            print(f"ingetrazo: {text}", file=sys.stderr)
        return 1
    app.processEvents()

    sheets = list(window.viewport.scene.compositions)
    if not sheets:
        print(f"ingetrazo: {src.name} has no sheets", file=sys.stderr)
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    troubled = window._ensure_composer().export_all_pdf(str(out), sheets)
    if not out.is_file():
        print(f"ingetrazo: the PDF was not written: {out}", file=sys.stderr)
        return 1
    print(f"Exported {len(sheets)} sheets to {out}")
    if troubled:
        print("ingetrazo: a view would not render on "
              + ", ".join(troubled), file=sys.stderr)
        return 3
    return 0


def _headless_app():
    """The QApplication of a run with no window on screen."""
    if (sys.platform.startswith("linux") and not os.environ.get("DISPLAY")
            and not os.environ.get("WAYLAND_DISPLAY")
            and not os.environ.get("QT_QPA_PLATFORM")):
        # No display at all (a container, ssh): Qt would abort on xcb. The
        # offscreen platform runs everything but the GL renders, and the
        # tools that render say so (n63-mcp, 19-11).
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    _configure_surface_format()
    _share_gl_contexts()
    app = _App(sys.argv[:1])
    app.setApplicationName("IngeTrazo")
    app.setOrganizationName("IngeTrazo")
    _init_language()
    return app


# ``--headless``: an IngeTrazo with no window that an agent drives over the
# AI bridge (docs/ai-bridge.md). How it ended, for the script that ran it:
EXIT_SHUTDOWN = 0      # the agent called shutdown (the only clean end)
EXIT_USAGE = 2         # bad command line
EXIT_OPEN_FAILED = 3   # --open: the document could not be opened
EXIT_BRIDGE_FAILED = 4  # the bridge could not listen (port taken…)
EXIT_ENDED = 5         # anything else: SIGTERM/SIGINT, stdin closed, …


def _parse_headless(argv: list[str]):
    import argparse
    parser = argparse.ArgumentParser(
        prog="ingetrazo --headless",
        description="IngeTrazo with no window, driven by an AI agent over "
                    "the AI bridge (MCP).",
        epilog="Exit codes: 0 ended by the agent's shutdown (needs "
               "--allow-shutdown); 2 bad command line; 3 the --open document "
               "could not be opened; 4 the bridge could not listen; 5 ended "
               "any other way (signal, stdin closed).")
    parser.add_argument("--headless", action="store_true",
                        help="no window on screen")
    parser.add_argument("--open", dest="open_file", type=Path,
                        metavar="FILE", help="the document to open")
    parser.add_argument("--ai-bridge", action="store_true",
                        help="start the AI bridge (127.0.0.1 only)")
    parser.add_argument("--port", type=int, default=None,
                        help="the bridge's port (default INGETRAZO_AI_PORT, "
                             "else any free one, published for the MCP "
                             "server's discovery; 0 = any free port)")
    parser.add_argument("--ready-file", type=Path, metavar="PATH",
                        help="write the bridge's port here once the "
                             "document is open and the bridge listens")
    parser.add_argument("--allow-save", action="store_true",
                        help="let the agent save the document "
                             "(save_document)")
    parser.add_argument("--save-format", choices=("auto", "json"),
                        default=None,
                        help="how the document is saved: auto (as the app "
                             "does) or json (plain JSON for version "
                             "control)")
    parser.add_argument("--allow-shutdown", action="store_true",
                        help="let the agent end this IngeTrazo (shutdown); "
                             "that end is exit code 0")
    parser.add_argument("--no_mcp_python", "--no-mcp-python",
                        dest="no_mcp_python", action="store_true",
                        help="refuse run_python: the agent works with the "
                             "named tools only")
    parser.add_argument("--max-videos", type=int, default=None,
                        metavar="N",
                        help="how many videos export_video may render at "
                             "once (default 1)")
    parser.add_argument("--exit-on-stdin-eof", action="store_true",
                        help="end (code 5) when standard input closes — "
                             "for a parent process that may die")
    args = parser.parse_args(argv)
    if not args.ai_bridge:
        parser.error("nothing to do: add --ai-bridge (or use -i/-p for a "
                     "PDF)")
    return args


def _run_headless(argv: list[str]) -> int:
    """``ingetrazo --headless --ai-bridge [--open Casa.igz] …``: no window
    on screen, the document opened, the bridge listening — until the agent
    calls ``shutdown`` (exit 0) or something else ends it (see the EXIT_
    codes). An open that fails ends it at once, before the bridge starts,
    so a waiting client never meets an empty document."""
    _attach_console()
    try:
        args = _parse_headless(argv)
    except SystemExit as stop:
        return EXIT_USAGE if stop.code else 0
    src = None
    if args.open_file is not None:
        src = args.open_file.expanduser().resolve()
        if not src.is_file():
            print(f"ingetrazo: no such file: {src}", file=sys.stderr)
            return EXIT_OPEN_FAILED

    app = _headless_app()
    from views.headless import DialogRefuser, build_hidden_window, open_quietly
    # Nobody can answer a dialog: every one is cancelled, and said.
    refuser = DialogRefuser()
    app.installEventFilter(refuser)
    window = build_hidden_window(app)
    window.save_format_override = args.save_format
    window.backup_override = False         # Git (or the caller) keeps those
    # No recovery copies either: the agent saves what it means to keep,
    # and a copy of work it discarded must not be offered back to the
    # next session that opens the file.
    timer = getattr(window, "_autosave_timer", None)
    if timer is not None:
        timer.stop()
    if src is not None:
        if not open_quietly(window, src):
            print(f"ingetrazo: could not open {src}", file=sys.stderr)
            for text in refuser.refused:
                print(f"ingetrazo: {text}", file=sys.stderr)
            return EXIT_OPEN_FAILED
        app.processEvents()

    from plugins.ai_bridge import _bridge_of
    bridge = _bridge_of(window.viewport)
    bridge.allow_save = bool(args.allow_save)
    bridge.allow_shutdown = bool(args.allow_shutdown)
    bridge.allow_python = not args.no_mcp_python
    if args.max_videos:
        bridge.max_videos = max(1, args.max_videos)
    ended = {"by_agent": False}

    def _agent_shutdown():
        ended["by_agent"] = True
        app.exit(EXIT_SHUTDOWN)
    bridge.on_shutdown = _agent_shutdown
    try:
        port = bridge.start(args.port)
    except OSError as exc:
        print(f"ingetrazo: the AI bridge could not listen: {exc}",
              file=sys.stderr)
        return EXIT_BRIDGE_FAILED
    print(f"INGETRAZO_BRIDGE_PORT={port}", flush=True)
    from views.bridge_tools import NO_GL, can_render
    print(f"IngeTrazo without a window, AI bridge on 127.0.0.1:{port}"
          + (f" — {src.name}" if src is not None else "")
          + ("" if can_render(window.viewport)
             else f" (screenshot, export_view and render_sheet: {NO_GL})"),
          file=sys.stderr, flush=True)
    if args.ready_file is not None:
        ready = args.ready_file.expanduser()
        tmp = ready.with_name(ready.name + ".part")
        tmp.write_text(str(port), encoding="utf-8")
        tmp.replace(ready)               # whole, or not there at all

    # Python only runs signal handlers between bytecodes: a tick lets it
    # in while Qt's loop waits. The same tick watches standard input.
    import signal
    import threading
    stop = {"why": None}

    def _on_signal(signum, _frame):
        stop["why"] = f"signal {signum}"
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except (ValueError, OSError):
                pass
    if args.exit_on_stdin_eof:
        def _watch_stdin():
            try:
                while os.read(0, 4096):
                    pass
            except OSError:
                pass
            stop["why"] = stop["why"] or "standard input closed"
        threading.Thread(target=_watch_stdin, name="ingetrazo-stdin",
                         daemon=True).start()
    from PySide6.QtCore import QTimer
    tick = QTimer()
    tick.timeout.connect(lambda: stop["why"] and app.exit(EXIT_ENDED))
    tick.start(200)
    code = app.exec()
    bridge.stop()
    if ended["by_agent"]:
        return EXIT_SHUTDOWN
    if stop["why"]:
        print(f"ingetrazo: ended ({stop['why']})", file=sys.stderr)
    return EXIT_ENDED if code == 0 else code


def _settings_elsewhere() -> None:
    """``INGETRAZO_SETTINGS_DIR``: this run keeps its settings in that
    folder, not with the user's (the registry on Windows). The test suite
    starts whole IngeTrazos of its own, and they left their files among the
    developer's recent ones."""
    folder = os.environ.get("INGETRAZO_SETTINGS_DIR")
    if not folder:
        return
    from PySide6.QtCore import QSettings
    QSettings.setDefaultFormat(QSettings.IniFormat)
    for scope in (QSettings.UserScope, QSettings.SystemScope):
        QSettings.setPath(QSettings.IniFormat, scope, folder)


def main() -> int:
    _settings_elsewhere()
    # HTTPS from Python (the AI assistant) must find a CA bundle: the macOS
    # package asked for one where only the build machine had it (#198).
    from core.tls import ensure_once
    ensure_once()
    if "--check" in sys.argv[1:]:
        return _self_check()
    if "--mcp" in sys.argv[1:]:
        return _run_mcp_server()
    if "--server" in sys.argv[1:]:
        return _run_headless(_server_argv(sys.argv[1:]))
    if _wants_headless(sys.argv[1:]):
        return _run_headless(sys.argv[1:])
    if _wants_cli(sys.argv[1:]):
        return _run_cli(sys.argv[1:])
    # Identify the taskbar group before Qt creates windows or file dialogs.
    from core import windows_recent
    windows_recent.initialize()
    # Hang autopsy (Linux): `kill -USR1 <pid>` dumps every thread's Python
    # stack to stderr, so a frozen main loop names its exact line without a
    # debugger or elevated ptrace. No-op where SIGUSR1 doesn't exist.
    try:
        import faulthandler
        import signal as _signal
        faulthandler.register(_signal.SIGUSR1, all_threads=True)
    except (ImportError, AttributeError, ValueError):
        pass
    # Hybrid laptops (Intel + NVIDIA/AMD): claim the discrete GPU before any
    # GL context exists — a first run on the Intel chip is the classic
    # "IngeTrazo is unusably slow on Windows".
    from core.gpu_prefs import ensure_high_performance_gpu
    try:
        gpu_pref = ensure_high_performance_gpu()
    except Exception:
        gpu_pref = "failed"
    # Wayland with a fractional display scale composes a GL window through a
    # slow path (frames p90 149 ms vs 30 ms under XWayland on the same
    # model): start under xcb there unless the user chose otherwise.
    from core.platform_choice import apply_platform_preference
    try:
        platform_forced = apply_platform_preference()
    except Exception:
        platform_forced = None
    _configure_surface_format()
    _share_gl_contexts()
    app = _App(sys.argv)
    app.setProperty("platform_forced", platform_forced)
    app.setApplicationName("IngeTrazo")
    app.setOrganizationName("IngeTrazo")
    app.setProperty("gpu_pref", gpu_pref)
    # A driver that cannot serve the format we just asked for takes the
    # whole app down with it, window included — and Qt's own
    # "wayland;xcb" list never retries, because it is spent before the
    # first context. Ask for less, or come back under XCB; the call does
    # not return when it restarts us. See core/gl_fallback.py.
    from core.gl_fallback import ensure_gl_context
    gl_fallback = ensure_gl_context(app)
    app.setProperty("gl_fallback", gl_fallback)
    if gl_fallback == "failed":
        print("IngeTrazo: no OpenGL 3.3 context on this machine — the "
              "viewport will not draw. Send ingetrazo-gl.txt from the log "
              "folder.", file=sys.stderr)
    # Application icon (window title bar, task bar / dock). Generated by
    # scripts/gen_app_icon.py; the QIcon picks the right size per context.
    from PySide6.QtGui import QIcon
    icon = QIcon()
    from core.paths import app_root

    icon_dir = app_root() / "resources" / "icons"
    for size in (16, 32, 48, 64, 128, 256, 512):
        p = icon_dir / f"ingetrazo_{size}.png"
        if p.exists():
            icon.addFile(str(p))
    app.setWindowIcon(icon)
    # Wayland matches the running window to its .desktop entry (and thus the
    # dock icon) by this name — see scripts/install_desktop.sh. Inside the
    # Flatpak the entry is the app id: a window claiming "ingetrazo" there
    # matched nothing, so the shell (and GNOME Software's Open button, which
    # waits for the launched app to appear) never tied it to the launcher.
    import os as _os
    app.setDesktopFileName(_os.environ.get("FLATPAK_ID") or "ingetrazo")
    # Light or dark chrome: follows the desktop by default, live
    # (Preferences ▸ General ▸ Theme pins one). See views/theme.py.
    from views.theme import apply_theme
    apply_theme(app)
    _init_language()
    # Long hints wrap into a box instead of a strip across the window.
    from views.tooltips import WrappingToolTips
    tooltips = WrappingToolTips(app)
    app.installEventFilter(tooltips)
    # The Rust engine: if the last start with it on never
    # drew its first frame, this one goes back to the normal engine (and
    # says so below); --python-engine does it for one run.
    from core import _native
    engine_fell_back = _native.start_guard(sys.argv[1:])
    # The extensions that ship installed (En vivo), once per profile: an
    # uninstall stays. Before the window, so its setup runs with the rest.
    try:
        from core.extension_manager import install_default_extensions
        install_default_extensions()
    except Exception:  # noqa: BLE001 — never stop the start
        pass
    # The extensions' setup waits until the window is on screen (#440).
    window = MainWindow(defer_extensions=True)
    # From here on, a FileOpen Apple Event (macOS double-click / Open With,
    # or a second one while this instance is already the running app — see
    # _App.event) opens straight into this window, no process handoff
    # needed: unlike Linux/Windows, macOS delivers it to the ALREADY-RUNNING
    # process instead of spawning a new one.
    app.open_window = window

    # Single instance: if IngeTrazo is already running, hand the document to
    # that window and quit — so a second double-click opens the file in the
    # existing window instead of spawning a rival instance that the desktop
    # then kills as a duplicate (the 'it doesn't open' failure). Fail-open:
    # any socket trouble just launches a normal standalone instance.
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    _SOCKET = "ingetrazo-single-instance"
    # File ▸ New Window starts a second IngeTrazo with --new-window: it must
    # NOT hand over to the running one like a double-click does, or the
    # new window never appears (issue #76).
    new_window = "--new-window" in sys.argv[1:]
    args = [a for a in sys.argv[1:]
            if a not in ("--new-window", _native.FLAG)]
    arg = args[0] if args else ""
    if not arg and app.pending_open_path is not None:
        # A cold macOS launch by double-click: no argv, the path arrived as
        # the FileOpen event queued before `open_window` was set above.
        arg = str(app.pending_open_path)
        app.pending_open_path = None
    probe = QLocalSocket()
    if not new_window:
        probe.connectToServer(_SOCKET)
    if not new_window and probe.waitForConnected(200):
        probe.write((arg + "\n").encode("utf-8"))
        probe.flush()
        probe.waitForBytesWritten(300)
        # Only cede if the running instance ACKS — a hung or window-less
        # zombie holding the socket must NOT swallow the launch (that was
        # the 'it does not open' failure). No ack in 1.5s → launch anyway.
        if probe.waitForReadyRead(1500) and bytes(probe.readAll()).startswith(b"ok"):
            probe.disconnectFromServer()
            # The running instance took over: this start ends here, with
            # nothing wrong (the engine guard must not count it as failed).
            _native.start_ok()
            return 0
        probe.disconnectFromServer()
    # No responsive server — become one. A stale socket (crash / unresponsive
    # peer) is cleared by removeServer before listen; if even that fails we
    # run as a plain window with no server, still fully functional.
    # An extra window stays out of it: the first one keeps answering
    # double-clicks, and this one must not tear down its socket.
    server = None
    if not new_window:
        server = QLocalServer()
        QLocalServer.removeServer(_SOCKET)
        if not server.listen(_SOCKET):
            server = None

    def _handle_second_launch():
        conn = server.nextPendingConnection()
        if conn is None:
            return
        path = ""
        if conn.waitForReadyRead(300):
            path = bytes(conn.readAll()).decode("utf-8", "replace").strip()
        # ACK BEFORE opening: the launcher waits for it only 1.5 s and then
        # starts a window of its own. Opening may ask about unsaved changes
        # (#956) or take longer than that on a big model, and the file then
        # came up twice, here and in a second window (round Windows 0.5.11).
        conn.write(b"ok\n")            # ACK so the caller knows we are alive
        conn.flush()
        conn.waitForBytesWritten(300)
        conn.disconnectFromServer()
        window.show()
        window.raise_()
        window.activateWindow()
        if path:
            from PySide6.QtCore import QTimer as _Timer
            _Timer.singleShot(0, lambda: _open_document_in(window, Path(path)))

    if server is not None:
        server.newConnection.connect(_handle_second_launch)
        app._single_instance_server = server    # keep it alive
        # Drop the socket file on exit so no stale server lingers to swallow
        # the next launch.
        app.aboutToQuit.connect(lambda: QLocalServer.removeServer(_SOCKET))

    if getattr(window, "starts_maximized", False):
        window.showMaximized()
    else:
        window.show()
    from PySide6.QtCore import QTimer

    def _first_frame_drawn():
        # This start reached the screen: the engine guard is satisfied.
        try:
            window.viewport.frameSwapped.disconnect(_first_frame_drawn)
        except (RuntimeError, TypeError):
            pass
        _native.start_ok()
    window.viewport.frameSwapped.connect(_first_frame_drawn)
    if engine_fell_back:
        from PySide6.QtWidgets import QMessageBox
        from core.i18n import tr
        QTimer.singleShot(0, lambda: QMessageBox.information(
            window, tr("Rust engine"),
            tr("IngeTrazo did not open the last time with the Rust engine "
               "on, so it is back on the Python engine. You can turn it on "
               "again in Preferences ▸ General.")))

    def _after_first_frame():
        if getattr(window, "_closed", False):
            # The user closed the window before this deferred slot got
            # to run (#1269): the command-line open dies with it.
            return
        # The plugins' setup, now that the window is up (#440) — and only
        # then the document passed on the command line (the OS file
        # association's double-click hands it as argv[1]): an extension may
        # register the opener for its own file type.
        window.load_extensions()
        if not arg:
            # The first document starts from the default template, when
            # Preferences name one (#221); a file opened takes its place.
            window.start_from_default_template()
        if arg:
            # Not asked here whether it exists: on a network drive that does
            # not answer, that froze the window for 20 s and said nothing.
            # Opening waits for it aside, and tells what is wrong.
            _open_document_in(window, Path(arg))
        if getattr(window, "_closed", False):
            # Closed while the document was coming in: no units question
            # or update check on a window that is going away (#1269).
            return
        # Which units to work in, once the window is up and the document in
        # (off for good with «Don't show this at startup»; Preferences ▸
        # Units turns it back on). Offered after the opening, not beside
        # it: the load lets events through to move its bar, the question
        # came up in the middle of it, and the document stayed frozen at
        # 5 % behind it, the view blank, until it was answered.
        from views.workspace_profiles import offer_intro
        if arg:
            QTimer.singleShot(0, window.offer_units_at_start)
        elif not offer_intro(window):
            # No file: the templates window, or the units question when
            # the user turned it off (#221).
            QTimer.singleShot(0, window.offer_start_choice)
        QTimer.singleShot(4000, window.check_updates_quietly)

    QTimer.singleShot(0, _after_first_frame)
    _offer_appimage_integration(window)
    return app.exec()


def _offer_appimage_integration(window) -> None:
    """Running as an AppImage that is not in the applications menu yet:
    offer to add it, once (Help ▸ Add to the applications menu stays
    available). The answer «not now» is remembered per AppImage path."""
    from core.appimage import appimage_path, is_integrated
    img = appimage_path()
    if img is None or is_integrated(img):
        return
    from PySide6.QtCore import QSettings, QTimer
    from PySide6.QtWidgets import QMessageBox
    st = QSettings()
    if str(st.value("appimage/declined", "")) == str(img):
        return

    def ask():
        from core.i18n import tr
        box = QMessageBox(window)
        box.setWindowTitle(tr("Add IngeTrazo to the applications menu?"))
        box.setText(tr(
            "You are running IngeTrazo as an AppImage. Add a launcher with "
            "its icon to your applications menu, and associate .igz files "
            "with it? Nothing is copied: the launcher points at this file, "
            "so keep it where it is."))
        yes = box.addButton(tr("Add to menu"), QMessageBox.AcceptRole)
        box.addButton(tr("Not now"), QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is yes:
            window.add_appimage_to_menu()
        else:
            st.setValue("appimage/declined", str(img))

    QTimer.singleShot(600, ask)


def _exit_now(code) -> None:
    """Leave without tearing the model down object by object. Everything
    that must reach the disk has by now: the window closed, the document
    was saved or discarded, and the settings are synced here. What is left
    is freeing millions of Python objects one at a time, which on a big
    model kept the process — and its gigabytes — alive for a minute after
    the window was gone (issue #158, @pacaeiro: 21 406 groups, 6.7 GB)."""
    import logging
    from PySide6.QtCore import QSettings
    QSettings().sync()
    logging.shutdown()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass
    status = code if isinstance(code, int) else 0
    if sys.platform == "win32":
        _terminate_windows_process(status)
    os._exit(status)


def _terminate_windows_process(status: int) -> None:
    """End the process without running the DLLs' exit code. On Windows
    os._exit still unloads them, and the destructor of shiboken's binding
    manager can then crash (0xC0000005) walking wrappers Qt has already
    deleted. It happens after everything is saved, but the system logs a
    crash. Returns only if the call fails, and the caller then exits the
    usual way."""
    import ctypes
    try:
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        kernel32.TerminateProcess.restype = ctypes.c_int
        # A negative status keeps its 32 bits, as with os._exit.
        kernel32.TerminateProcess(
            kernel32.GetCurrentProcess(), status & 0xFFFFFFFF)
    except (OSError, AttributeError, ValueError):
        pass


if __name__ == "__main__":
    _exit_now(main())
