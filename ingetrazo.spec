# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for IngeTrazo.

Produces (one-dir mode):
- Windows: dist\\ingetrazo\\  (ingetrazo.exe + DLLs + _internal resources)
- Linux:   dist/ingetrazo/   (binary + libs)

Build:
    pyinstaller ingetrazo.spec --noconfirm

The same spec works on every platform (mirrors ingepresupuestos.spec in the
sibling repo). Runtime resource lookups are repo-root-relative
(``Path(__file__).parents[1] / "resources"``), which in the frozen one-dir
layout resolves inside ``_internal/`` — so every data destination below
mirrors the repo layout exactly.

Rendering note (Windows): Qt 6 picks desktop OpenGL and falls back to the
bundled software rasterizer (``opengl32sw.dll``, shipped by the PySide6
wheel) when the driver can't give a 3.3 core context — both paths satisfy
the viewport's requirements, no forcing needed.
"""
import site
import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve()

# ── Bundled assets — destinations MIRROR the repo layout ─────────────────────
datas = [
    # The notices of what the Rust engine links in.
    ('rust/ingetrazo_core/LICENSE-*', 'licenses'),
    ('resources/shaders/*.vert',   'resources/shaders'),
    ('resources/shaders/*.frag',   'resources/shaders'),
    # edges.geom: missing from 0.6.3, the view went blank with line types (#1541).
    ('resources/shaders/*.geom',   'resources/shaders'),
    # Render with Blender (#181): the script Blender runs on the job.
    ('resources/blender/*.py',     'resources/blender'),
    # The cloth «Material for the render» previews a material on.
    ('resources/preview/*.npz',    'resources/preview'),
    ('resources/icons/*.png',      'resources/icons'),
    ('resources/icons/*.ico',      'resources/icons'),
    ('resources/icons/mimetypes/*.ico', 'resources/icons/mimetypes'),
    ('resources/mime/*.xml',       'resources/mime'),
    ('resources/colors/*.json',    'resources/colors'),
    ('resources/bim/*.json',       'resources/bim'),
    ('resources/textures/*.png',   'resources/textures'),
    ('resources/textures/library.json', 'resources/textures'),
    # Factory window layout (Marco's toolbar arrangement, harvested
    # 2026-08-31): fresh profiles restore it; user changes override it.
    ('resources/ui/*.state',       'resources/ui'),
    # The library itself — a whole tree, and it was MISSING: the Materials
    # tray read library.json and then found no images, so every category
    # came up empty in the packaged build (the Flatpak copies all of
    # resources/ and was fine, which is why it went unnoticed).
    ('resources/textures/library', 'resources/textures/library'),
    # Starter components are .igz since 0.3.7: one group per file with its
    # images packed inside, so the tray works with no network. (A stale glob
    # here is a HARD PyInstaller error, not a warning — the .glb set is gone.)
    ('resources/components/*.igz', 'resources/components'),
    ('resources/components/components.json', 'resources/components'),
    ('resources/components/people.json', 'resources/components'),
    ('resources/components/SOURCES.md', 'resources/components'),
    ('resources/components/*.png', 'resources/components'),
    ('resources/components/thumbs/*.png', 'resources/components/thumbs'),
    ('i18n/*.json',                'i18n'),
    # Bundled plugins (Extensions menu) — discovered by file path at runtime.
    ('plugins/*.py',               'plugins'),
    # Example extensions: shipped but NOT loaded — Extensions ▸ Example
    # extensions copies one into the user's plugins folder on request.
    # Whole folder: an example extension can be a package (CAM, PR #132).
    ('examples/extensions',        'examples/extensions'),
    # The MCP server (stdlib-only): `ingetrazo --mcp` runs it by path, and
    # the console build below makes it a program of its own on Windows.
    ('scripts/ingetrazo_mcp.py',   'scripts'),
]

# Bundled extension PACKAGES (plugins/<name>/__init__.py — Render Studio):
# the whole folder, as the loader reads it by path at run time. Their
# Blender scripts, translations and pictures are data files too; the glob
# above only takes the loose plugins/*.py.
for _pkg in sorted((ROOT / 'plugins').iterdir()):
    if (_pkg / '__init__.py').is_file():
        datas.append((f'plugins/{_pkg.name}', f'plugins/{_pkg.name}'))

# Optional trees (present today, tolerated if pruned later).
for opt_src, opt_dst in [
    ('resources/styles', 'resources/styles'),
    ('resources/fonts', 'resources/fonts'),
]:
    if (ROOT / opt_src).is_dir():
        datas.append((opt_src, opt_dst))

# The DWG satellite (LibreDWG dwg2dxf, see vendor/libredwg/SOURCES.md),
# found by formats/dwg_bridge.py at vendor/libredwg/bin inside the bundle
# (#101). Linux: the ELF in git. Windows: dwg2dxf.exe and its two DLLs,
# which build-windows.yml fetches from LibreDWG's own win64 release.
# macOS: built from the release tarball by release-macos.yml. A platform
# whose files are not there builds without DWG, and --check says so.
import sys as _sys


def _is_macho(path):
    """True when *path* begins with a Mach-O / universal binary magic.

    macOS builds its dwg2dxf from the LibreDWG tarball in release-macos.yml;
    the file committed to git is the LINUX ELF, so a plain macOS checkout
    must not bundle it (a dead 15 MB binary that also fooled --check).
    """
    try:
        head = path.read_bytes()[:4]
    except OSError:
        return False
    return head in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe",
                    b"\xfe\xed\xfa\xcf", b"\xfe\xed\xfa\xce",
                    b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca")


# ELF e_machine (uint16 at offset 18) per platform.machine() spelling, the
# same table as formats/dwg_bridge.py. The vendored Linux dwg2dxf is an
# x86_64 ELF: on an aarch64 build (#127) bundling it would ship a dead
# 15 MB binary that formats.dwg_bridge rightly ignores at run time.
_ELF_EXPECTED = {
    "x86_64": 62, "amd64": 62,
    "aarch64": 183, "arm64": 183,
    "i386": 3, "i686": 3,
    "armv7l": 40, "armv6l": 40, "arm": 40,
}


def _elf_matches_host(path):
    """True when *path* is an ELF naming this build machine's CPU."""
    try:
        head = path.read_bytes()[:20]
    except OSError:
        return False
    if len(head) < 20 or not head.startswith(b"\x7fELF"):
        return False
    import platform as _platform
    expected = _ELF_EXPECTED.get(_platform.machine().lower())
    if expected is None:
        return True
    byteorder = "big" if head[5] == 2 else "little"
    return int.from_bytes(head[18:20], byteorder) == expected


_DWG_FILES = {
    "linux": ["dwg2dxf"],
    "win32": ["dwg2dxf.exe", "libredwg-0.dll", "libiconv-2.dll"],
    "darwin": ["dwg2dxf"],
}
for _plat, _names in _DWG_FILES.items():
    if _sys.platform.startswith(_plat):
        for _n in _names:
            _src = ROOT / "vendor/libredwg/bin" / _n
            if not _src.is_file():
                continue
            if _plat == "darwin" and not _is_macho(_src):
                print('spec: dwg2dxf is not a Mach-O — not bundled (macOS '
                      'DWG needs the LibreDWG build from release-macos.yml)')
                continue
            if _plat == "linux" and not _elf_matches_host(_src):
                print('spec: dwg2dxf is not an ELF for this machine — not '
                      'bundled (the vendored binary is x86_64; an aarch64 '
                      'build needs LibreDWG built from source, see '
                      'vendor/libredwg/SOURCES.md)')
                continue
            datas.append((f"vendor/libredwg/bin/{_n}", "vendor/libredwg/bin"))
        datas.append(("vendor/libredwg/SOURCES.md", "vendor/libredwg"))

# ── Hidden imports ───────────────────────────────────────────────────────────
hiddenimports = [
    # Qt submodules sometimes missed by static analysis.
    'PySide6.QtOpenGL',
    'PySide6.QtOpenGLWidgets',
    'PySide6.QtNetwork',        # tile/DEM fetch (georef)
    # Export ▸ Scenes as Video (.mkv): Qt Multimedia writes the file with
    # its own ffmpeg plugin; imported inside functions (views/video_export).
    'PySide6.QtMultimedia',
    # Lazily imported project modules (inside functions) — listed for safety.
    'core.text3d',
    'core.textlabel',
]

# ezdxf (DXF/DWG import) is imported INSIDE functions — without this the
# packaged build ships with CAD import dead (the core.ai lesson again).
# collect_submodules because ezdxf lazy-loads its own internals too.
from PyInstaller.utils.hooks import collect_submodules
hiddenimports += collect_submodules('ezdxf')
# manifold3d (Solid Tools) is imported inside core.solids' functions — one
# self-contained native extension module (libstdc++/libm/libc only).
hiddenimports += ['manifold3d', 'core.solids', 'tools.solid_tools']
# truststore (#783): Python's HTTPS on Windows verifies through the system
# verifier; imported inside core.tls.https_context, and without it the
# extension manager silently falls back to Python's own store.
hiddenimports += ['truststore']
# Copy/Paste between windows (#76): imported lazily by the viewport and
# the main window.
hiddenimports += ['formats.clip']
# The optional native kernels (rust/ingetrazo_core, built with maturin):
# shipped when the build environment has them installed, and simply
# absent otherwise (core._native falls back to Python).
import importlib.util as _ilu
hiddenimports += ['core._native']
if _ilu.find_spec('ingetrazo_core') is not None:
    hiddenimports += ['ingetrazo_core']
if sys.platform == 'darwin':
    hiddenimports += ['hid', 'views.ndof_hid', 'views.ndof_macos']
hiddenimports += [
    # The bundled plugins import these at RUN time, so static analysis never
    # sees them and they were left out: the AI assistant died on load with
    # "cannot import name 'ai' from 'core'" in every packaged build.
    'core.ai',
    # The recipe book both AI doors read. It reaches the bundle only
    # through a plugin (the assistant) and a by-path script (the MCP
    # server), so analysis never sees it — and its absence is SILENT: the
    # server falls back to a short string and the model goes back to
    # probing the API, which is the very waste it exists to stop.
    'core.ai_recipes',
    'core.bim',
    # Render with Blender (#181): the plugin's logic and the GLB it sends.
    'core.render_blender',
    'formats.gltf',
    'tools.place_group',
    'tools.paste',
    'georef.points',
    'georef.terrain',
    'georef.dem',
    'georef.profile',
    # Pure-Python .skp backend (upstream openskp: classic-MFC + VFF readers
    # and the legacy writer) — imported lazily by formats/skp.py and
    # formats/skp_out.py.
    'openskp',
    'openskp.model',
    'openskp._core',
    'openskp.legacy',
    'openskp.vff',
    'openskp.parser',
    'openskp.transforms',
    'openskp.materials',
    'openskp.metadata',
    'openskp.triangulator',
    'openskp.create',
    'openskp.edit',
    'openskp.errors',
    'openskp.scene',
]

# ...and every other app module a by-path file imports, found by reading
# them rather than listed by hand. 0.5.6 shipped views.fold_section (new,
# imported only by the AI and Render plugins) outside every PyInstaller
# build, and those three extensions failed to load on Windows (#208).
def _app_imports(paths):
    import ast
    found = set()
    for path in paths:
        try:
            tree = ast.parse(Path(path).read_text(encoding='utf-8'))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
            else:
                continue
            for name in names:
                parts = name.split('.')
                if (Path(*parts).with_suffix('.py').is_file()
                        or (Path(*parts) / '__init__.py').is_file()):
                    found.add(name)
    return sorted(found)


hiddenimports += _app_imports(
    [*Path('plugins').rglob('*.py'),
     *Path('examples/extensions').rglob('*.py'),
     Path('scripts/ingetrazo_mcp.py')])


# ...and the standard library modules a bundled extension package imports
# that IngeTrazo itself may not: the frozen build only carries what the
# app's own imports reach, and a package read by path is invisible to that.
def _stdlib_imports(paths):
    import ast
    found = set()
    stdlib = getattr(sys, 'stdlib_module_names', frozenset())
    for path in paths:
        try:
            tree = ast.parse(Path(path).read_text(encoding='utf-8'))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names = [node.module]
            else:
                continue
            found.update(n for n in names if n.split('.')[0] in stdlib)
    return sorted(found)


hiddenimports += _stdlib_imports(
    [p for p in Path('plugins').rglob('*.py')
     # Blender's own scripts (bpy…) run inside Blender, not in IngeTrazo.
     if 'blender' not in p.parent.parts])
# The rest of openskp (export/*, _face_groups, instanced_scene, codegen…)
# plus its PACKAGE DATA: create.py loads ``_scaffold/blank_v17.skp`` via
# importlib.resources and PyInstaller never bundles non-Python files on its
# own. Without this every PyInstaller build (Windows exe, AppImage, tar)
# died on the .skp export with "[Errno 2] No such file or directory:
# …\\_internal\\openskp\\_scaffold\\blank_v17.skp" (reported from Windows,
# 0.4.1). The Flatpak was fine because it ships the whole site-packages.
from PyInstaller.utils.hooks import collect_data_files
hiddenimports += collect_submodules('openskp')
# ...except _scaffold/blank_v17.skp, the blank document openskp's writer
# built its files on top of before 1.8. IngeTrazo never distributes it;
# 1.8 builds the document in code and ships no template, so the filter is
# only a guard. main.py --check fails a frozen bundle that carries it.
datas += [(src, dst) for src, dst in collect_data_files('openskp')
          if '_scaffold' not in src.replace('\\', '/')]
# openskp 1.3.0 triangulates with mapbox_earcut instead of Shapely, so the
# reader now pulls a NATIVE extension (_core*.so) that did not exist in the
# dependency tree before. ``import openskp`` fails outright without it, so
# a bundle that misses it is dead on arrival — the same shape of failure as
# the missing scaffold in 0.4.1. PyInstaller would probably follow the
# import on its own; "probably" is what cost us that release, so it is
# named here and ``main.py --check`` verifies it in CI.
hiddenimports += collect_submodules('mapbox_earcut')
# …and naming it was not enough. The Windows wheel is repaired with
# delvewheel: ``_core.pyd`` is linked against DLLs that live in a SIBLING
# directory of the package, ``site-packages/mapbox_earcut.libs/``, exactly
# like numpy.libs and shapely.libs. Those two work because
# pyinstaller-hooks-contrib ships hooks for them; mapbox_earcut has none,
# so the .pyd travelled without its dependencies and the bundle died with
# «DLL load failed while importing _core: The specified module could not
# be found» — which, because openskp imports it at module level, means no
# .skp import or export at all. Caught by ``--check`` on the v0.4.3
# tag, which is what that check is for.
#
# The DLLs go to the bundle root: PyInstaller puts sys._MEIPASS on the DLL
# search path, and delvewheel's own ``os.add_dll_directory`` preamble
# cannot help here because it resolves a path relative to a __file__ that
# does not exist in a frozen app.
from PyInstaller.utils.hooks import collect_dynamic_libs
_earcut_libs = collect_dynamic_libs('mapbox_earcut')
for _sp in site.getsitepackages() + [site.getusersitepackages()]:
    _sib = Path(_sp) / 'mapbox_earcut.libs'
    if _sib.is_dir():
        _earcut_libs += [(str(f), '.') for f in _sib.iterdir() if f.is_file()]
        break
print('spec: mapbox_earcut native files: %d' % len(_earcut_libs))

# Cocoa wrappers borrow interfaces owned by Qt's accessibility caches.
# Ship the validated native ownership fix as a binary so PyInstaller
# processes and signs the library with the rest of the macOS bundle.
if sys.platform == 'darwin':
    _cocoa_fix = ROOT / 'build' / 'macos' / 'libingetrazo_cocoa_accessibility.dylib'
    if not _cocoa_fix.is_file():
        raise SystemExit('Build the Cocoa accessibility fix first: '
                         'python -m core.macos_accessibility')
    _earcut_libs.append((str(_cocoa_fix), 'resources/native'))

excludes = [
    'tkinter',
    'matplotlib',
    'pandas',
    'IPython',
    'jupyter',
    'numpy.tests',
    # Dev-only IFC validator: heavy, never imported by the app itself.
    'ifcopenshell',
    'pytest',
]

a = Analysis(
    ['main.py'],
    pathex=[str(ROOT)],
    binaries=_earcut_libs,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)
# ── The X client libraries come from the HOST, never from here ───────────────
# Bundling libX11 puts a SECOND copy of it in the process: Qt loads ours
# through $ORIGIN while the host's GL driver loads the system one, and the
# Display of one is not the Display of the other. Mesa tolerates it; NVIDIA
# does not, and the packaged builds die at start-up with
#   qt.glx: qglx_findConfig: Failed to finding matching FBConfig
#   Could not initialize GLX
# (issue #6 — the tarball and the AppImage fail on an NVIDIA + X11 machine
# where the same tag from source works). Note that `libxcb.so.1` was never
# bundled, which is what makes the split possible in the first place.
#
# Only these three go: they are on every system that can draw a window at
# all, and every one of them is also loaded by the host's GL driver. The
# other libxcb-* helpers stay — Qt's xcb plugin needs them and a minimal
# host may not have them.
#
# 2026-09-15, issue #6 again (v0.3.19, NVIDIA + Ubuntu 24.04): with the X
# libraries gone the bundle still aborts inside Qt's GLX integration while
# the same tag from pip PySide6 runs — so the culprit is something else the
# bundle carries and pip does not. The C++ runtime: PyInstaller ships the
# build runner's ``libstdc++.so.6`` / ``libgcc_s.so.1`` (Ubuntu 22.04,
# GLIBCXX ≤ 3.4.30) and they are loaded FIRST, so a driver library that
# was built against a newer runtime fails to load and GLX has no vendor
# to talk to. The AppImage exclude list has carried both for years for
# exactly that reason («Workaround for: libstdc++.so.6: version
# GLIBCXX_3.4.21 not found»); every desktop has a runtime at least as
# new as the runner's, which is all the bundled Qt needs — the pip wheels
# never bring their own either. ``libglib-2.0.so.0`` goes for the same
# reason: the host's GIO modules (gvfs, loaded through the platform theme)
# expect the host's GLib, and the bundled older one produced the
# ``g_task_set_static_name`` noise in every report.
_HOST_ONLY = {'libX11.so.6', 'libX11-xcb.so.1', 'libxcb-glx.so.0',
              'libstdc++.so.6', 'libgcc_s.so.1', 'libglib-2.0.so.0'}
if sys.platform.startswith('linux'):
    _before = len(a.binaries)
    a.binaries = [b for b in a.binaries
                  if Path(b[0]).name not in _HOST_ONLY]
    print('spec: dropped %d bundled X libraries (issue #6)'
          % (_before - len(a.binaries)))

# The DWG converter's DLLs live beside dwg2dxf.exe in vendor/libredwg/bin,
# where Windows looks for them when the .exe starts. PyInstaller also
# collects them into the bundle's root as dependencies of that .exe: a
# second copy of 31 MB nobody loads (#101).
if sys.platform == 'win32':
    _DWG_DLLS = {'libredwg-0.dll', 'libiconv-2.dll'}
    a.binaries = [b for b in a.binaries
                  if not (Path(b[0]).name.lower() in _DWG_DLLS
                          and Path(b[0]).parent == Path('.'))]

# Qt's HTTPS on Windows goes through Windows' own TLS (schannel), never
# OpenSSL. Qt looks for libssl-3-x64.dll beside the .exe, then in System32,
# and reaches the copy in _internal only through PATH — so a machine where
# another program left OpenSSL 3.6 in System32 got that libssl, linked
# against OUR libcrypto 3.5, and the extension manager died on «CRYPTO_calloc
# not found» (#564). Choosing schannel in code is too late: asking Qt which
# backends exist already loads OpenSSL. Without the plugin Qt picks
# schannel. Python's own ssl uses libssl-3.dll / libcrypto-3.dll (no -x64)
# and stays.
if sys.platform == 'win32':
    _QT_OPENSSL = {'qopensslbackend.dll', 'libssl-3-x64.dll',
                   'libcrypto-3-x64.dll'}
    _before = len(a.binaries)
    a.binaries = [b for b in a.binaries
                  if Path(b[0]).name.lower() not in _QT_OPENSSL]
    print('spec: dropped %d OpenSSL files of Qt (#564)'
          % (_before - len(a.binaries)))

pyz =PYZ(a.pure, a.zipped_data)

icon = None
if sys.platform == 'win32':
    win_ico = ROOT / 'resources' / 'icons' / 'ingetrazo.ico'
    if win_ico.exists():
        icon = str(win_ico)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='ingetrazo',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,                  # UPX sometimes breaks PySide6 — never enable
    console=False,              # GUI app, no terminal window
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon,
)

# ── ingetrazo-mcp: a CONSOLE program for Claude Desktop / Claude Code ───────
# MCP clients talk over stdin/stdout; a windowed exe may have no std handles
# to give them, so Windows gets a console build of the stdlib-only server
# sharing this bundle's _internal/. Spawned with pipes it opens no window.
mcp_a = Analysis(
    ['scripts/ingetrazo_mcp.py'],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[],
    hiddenimports=['core.ai_recipes'],       # its recipe book, read at import
    hookspath=[],
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)
mcp_pyz = PYZ(mcp_a.pure)
mcp_exe = EXE(
    mcp_pyz,
    mcp_a.scripts,
    [],
    exclude_binaries=True,
    name='ingetrazo-mcp',
    debug=False,
    strip=False,
    upx=False,
    console=True,
    icon=icon,
)

coll = COLLECT(
    exe,
    mcp_exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    mcp_a.binaries,
    mcp_a.zipfiles,
    mcp_a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='ingetrazo',
)

# ── macOS: wrap the onedir COLLECT as a double-clickable .app ────────────────
# ingetrazo-mcp rides along inside Contents/MacOS/ as a sibling binary (same
# onedir the other platforms ship); nothing launches it but a stdio-speaking
# MCP client that already knows its path, so it does not need its own bundle.
if sys.platform == 'darwin':
    from core.version import __version__ as _version
    mac_icon = ROOT / 'resources' / 'icons' / 'ingetrazo.icns'
    app = BUNDLE(
        coll,
        name='IngeTrazo.app',
        icon=str(mac_icon) if mac_icon.exists() else None,
        bundle_identifier='com.ingetrazo.IngeTrazo',
        info_plist={
            'CFBundleName': 'IngeTrazo',
            'CFBundleDisplayName': 'IngeTrazo',
            'CFBundleShortVersionString': _version,
            'CFBundleVersion': _version,
            'NSHighResolutionCapable': True,
            # PyInstaller's own Info.plist template defaults this to True,
            # which makes macOS treat the bundle as agent-only: no Dock icon,
            # no window, no menu bar — a GUI app must say so explicitly.
            'LSBackgroundOnly': False,
            'NSHumanReadableCopyright': 'GPL-3.0-or-later — Marco Sumari Tellez and IngeTrazo contributors',
            # .igz / .skp double-click-to-open, same association the other
            # platforms register (packaging/ingetrazo.desktop, the .iss).
            'CFBundleDocumentTypes': [
                {
                    'CFBundleTypeName': 'IngeTrazo document',
                    'CFBundleTypeExtensions': ['igz'],
                    'LSItemContentTypes': ['com.ingetrazo.igz'],
                    'CFBundleTypeRole': 'Editor',
                    'LSHandlerRank': 'Owner',
                },
                {
                    'CFBundleTypeName': 'SKP document',
                    'CFBundleTypeExtensions': ['skp'],
                    'CFBundleTypeRole': 'Editor',
                    'LSHandlerRank': 'Alternate',
                },
            ],
            # .igz as a type of its own. Without it macOS gave the extension
            # a dynamic type (dyn.*), which the thumbnail extension
            # (packaging/macos/thumbnail, QLSupportedContentTypes) cannot
            # name: Finder showed only the icon, never the picture the
            # document carries (#1380).
            'UTExportedTypeDeclarations': [
                {
                    'UTTypeIdentifier': 'com.ingetrazo.igz',
                    'UTTypeDescription': 'IngeTrazo document',
                    'UTTypeConformsTo': ['public.data', 'public.content'],
                    'UTTypeTagSpecification': {
                        'public.filename-extension': ['igz'],
                    },
                },
            ],
        },
    )
