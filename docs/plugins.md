# Writing an IngeTrazo plugin

The plugin API is **not stable yet** — expect breaking changes during the
0.x series.

A plugin is a Python file (or a package directory) that defines one or more
tools. Drop it in either of the two places IngeTrazo scans at startup:

- `<app>/plugins/` — plugins bundled with the application (read-only in an
  installed build);
- your per-user directory — `~/.local/share/ingetrazo/plugins/` on Linux
  (honouring `$XDG_DATA_HOME`), `%APPDATA%\ingetrazo\plugins\` on Windows.
  **Extensions ▸ Open plugins folder** creates and opens it for you.

Every `Tool` subclass **defined in the file** gets an entry in the
**Extensions** menu. (Classes a plugin merely imports are ignored, so
importing `LineTool` to reuse it does not duplicate the built-in.)

## Minimal example

```python
# ~/.local/share/ingetrazo/plugins/hello_tool.py
from tools.base import Tool


class HelloTool(Tool):
    name = "Hello"
    shortcut = None      # or "Ctrl+Shift+H" — silently dropped if taken
    # Optional: what it does, in the status bar and the F3 search.
    description = "Say hello in the status bar."

    def on_activate(self, viewport):
        viewport.flash_status("Hello from a plugin!", 3000)

    def on_deactivate(self, viewport):
        pass
```

Rules of the road:

- **A broken plugin cannot break IngeTrazo.** If your file raises on import
  or your tool raises in its constructor, the app still starts; the menu
  shows a disabled `⚠ name (load error)` entry with the exception in its
  tooltip, and the full traceback goes to the `ingetrazo.plugins` logger.
- Menu plugin tools are **one-shot**: `on_activate` runs (typically opening
  a dialog) and the viewport's active drawing tool is left untouched.
- Plugins are imported by file path under a private module name — never
  rely on being importable as `plugins.yourname`, and never assume the
  plugin directory is on `sys.path`.

## Mutating the document

Read anything you like. To **modify** the model, go through the command
layer so your changes are undoable and mark the document dirty — the
Python Console (below) does this for you; a dialog-based plugin does it
explicitly:

```python
from core.history import SnapshotImport

def on_activate(self, viewport):
    def mutate(scene):
        scene.mesh.add_face([...])          # any mesh/group/layer edits
    viewport.history.execute(SnapshotImport(mutate))
    viewport.notify_scene_changed()
```

On failure, `SnapshotImport` restores the original membership and order of
groups, layers, saved views, dimensions, text labels and sheets, including
objects removed by the failed mutation. These collections are restored in
place so existing scripting-scope references stay valid. On undo it takes
away what the mutation added and puts back, in its old place, what it
removed: replacing your own container group is one clean step.

Useful, honest data points (what the app itself uses — see the bundled
`plugins/model_info.py` for a worked example):

- geometry: `scene.loose_mesh` (NOT `scene.mesh`, which is swapped while a
  group is open for editing), `scene.groups`;
- materials: per-face `attrs["color"]` (floats 0–1) and `attrs["texture"]`
  are the render truth; named identity lives in the registry
  (`scene.materials`, `attrs["mat"]` on faces — see `core/materials.py`);
- BIM: `core.bim` (`tag_faces`, `tag_group`, `collect_objects`) — the same
  calls behind the BIM tray and the IFC export;
- lengths for display: `scene.dimension_style` + the viewport's
  `_format_dim_value`;
- location: `scene.georef` is `None` until the user sets one in the
  Terrain tab; then a `georef.datum.SceneDatum` (`lat`, `lon`, `alt`,
  `north`). `geodetic_to_local(lat, lon)` gives the model's local metres
  (X east, Y north, Z up, already turned by the north angle; without `alt`,
  Z = 0 on the reference plane), `local_to_geodetic(point)` goes back.
  Read it when you need it rather than keeping it: moving the location or
  "Straighten model on the map" replaces it;
- terrain: `scene.terrain` is `None` until the user builds the 3D terrain,
  and is rebuilt in the background as tiles arrive. Its
  `height_at(x, y)` gives the ground Z at a local point, in the same
  frame as the model, or `None` outside the captured area. It is display
  only (never part of the mesh) and may be hidden (`visible`).

## Developing interactively

**Extensions → Python Console** (`Ctrl+Shift+P`) is a live REPL over the
open document — the fastest way to prototype a plugin. Everything a run
creates is one undo step; a run that raises is rolled back whole. "Run
script file…" executes a `.py` against the model the same way
(`scripts/create_architectural_showcase.py` is a worked example that
builds a small BIM-tagged pavilion).

## Building on the AI layer (`core/ai.py`)

The two AI plugins share a reusable layer that any plugin can import:

- `ai.run_transactional(viewport, code, scope)` — execute Python against
  the live document with the Python Console's guarantees: ONE undo step,
  whole rollback on error, no undo entry for inspect-only runs. This is
  the canonical way for generated or scripted code to mutate the model.
- A provider layer following the IngePresupuestos convention: one API
  key, provider detected by its prefix (`ai.detect_provider`), eight
  providers over two wire formats (Anthropic native + OpenAI-compatible),
  stdlib `urllib` only. `ai.chat(...)` does one blocking turn (run it on
  a worker thread), `ai.list_models(...)` returns what the key can
  actually use, `ai.probar_conexion(...)` validates credentials, and
  `ai.PROVIDERS` / `ai.DEFAULT_MODELS` / `ai.PROVIDER_INFO` feed a UI.

So "an assistant that speaks my domain" is a small plugin: your own
system prompt + `ai.chat` + `ai.run_transactional`. See
`plugins/ai_assistant.py` for the full worked example (agent loop with
screenshot feedback) and `docs/ai-bridge.md` for the MCP route.

Threading rule for any plugin doing network or background work: never
touch the document off the main thread. Relay results with a
`Signal(object)` on a queued connection to a bound method —
`Signal(dict)` would hand the slot a COPY of the payload, and a lambda
receiver runs on the WRONG thread (both bugs were hunted in these very
plugins; the details are in the AI plugins' comments).

## Beyond tools: `setup(app)`

A plugin that needs more than a menu entry defines a module-level
`setup(app)`. It is called once, when the main window is built, with an
`ExtensionApp` (`views/extension_api.py`, `API_VERSION` 2). A plugin may
have tools, a `setup`, or both; if `setup` raises, the plugin shows as a
load error and the application opens regardless.

```python
def setup(app):
    app.key                       # this plugin's name (its file stem)
    app.window, app.viewport, app.scene

    # Data IN THE DOCUMENT: one JSON-safe value per plugin, saved in the
    # .igz, reset by New/Open. Each set is one undo step.
    data = app.document_data(default={})
    app.set_document_data({"levels": [...]})
    app.on_document_changed(refresh)      # edits, undo, New, Open, tab switch
    app.on_document_closed(forget)        # forget(scene): a project tab closed
    app.on_style_changed(refresh)         # the display style was set or edited

    # A tab in the side tray, beside Properties / BIM / Terrain. It goes
    # back where the user left it and is listed in Window ▸ Panels (the
    # user may hide it there); `name` tells apart several panels of one
    # extension, `panel=` puts several extensions in ONE tab. The tabs show
    # only an icon (the name is their tooltip and heads the panel): `icon=`
    # takes a QIcon or one of IngeTrazo's drawn icons by key, which follows
    # the theme; without it, the tab shows the name's initial.
    dock = app.add_panel("Levels", my_widget, icon="panel_levels")
    # A panel few users need open all the time: closed the first time,
    # opened from Window ▸ Panels (and remembered from then on).
    app.add_panel("Levels — help", help_widget, name="help",
                  start_hidden=True)
    app.add_panel("AI", chat, panel="ai", stretch=1)
    app.show_panel(dock)                  # to the front, shown again if hidden

    # Several commands? A submenu of your own: Extensions ▸ Windowizer ▸ …
    sub = app.add_menu("Windowizer")
    sub.addAction("Edit window…", edit)

    # Entries in the viewport's right-click menu, after the selection's own
    # (open dialogs from them with QTimer.singleShot(0, …)):
    app.add_context_menu(lambda menu, selection: ...)

    # What YOUR container groups are, in the Browser: the type in
    # the Type column (the filter finds it), the properties in its tooltip.
    # Asked for every row: keep it cheap; None for groups that are not yours.
    app.add_outliner_kind(lambda group: {
        "type": "Window", "props": [("Panes", "3 × 2"), ("Width", "1.20 m")]}
        if app.key in (group.ext or {}) else None)

    # Parameters of YOUR container groups (a parametric window, a stair):
    # group.ext[app.key] — kept with copies, saved in the .igz, and apart
    # from group.ifc, which the BIM panel replaces when it retags.
    group.ext = {app.key: {"rows": 2, "cols": 3}}

    # An entry in the Extensions menu (a shortcut already taken is left off;
    # `tip` says what it does, in the status bar and in F3).
    app.add_menu_action("Levels…", lambda: app.show_panel(dock), "Ctrl+Shift+L",
                        tip="Show the levels of the building.")

    # Another .igz as ONE component, with no file dialog: it follows the
    # mouse and a click drops it, or `at=` puts its origin at a point now
    # (one undo step). Returns the component; None = no geometry.
    app.import_igz("/path/to/bench.igz")
    comp = app.import_igz("/path/to/bench.igz", at=(4.0, 2.0, 0.0))

    # Drawn with a QPainter over every frame, whatever the active tool;
    # world points (metres) to pixels, thousands at a time:
    app.add_overlay(lambda viewport, painter: ...)
    px, py, in_front = app.world_to_pixels(points_n_by_3)

    # The same marks on the SHEETS (0.6.2): lines and texts in world
    # points; each model-view frame projects and prints them as vectors,
    # texts at a height in paper mm, never upside down, and those with a
    # `priority` giving way (lower kept first) where they would overlap.
    # `sheet.scale_n`, `sheet.text_mm`, `sheet.paper(points)` say where.
    if hasattr(app, "add_sheet_annotations"):
        app.add_sheet_annotations(lambda scene, sheet: [
            {"line": [(0, 0, 0), (10, 0, 0)], "width_mm": 0.25},
            {"text": "0+010", "at": (10, 0, 0), "toward": (10, 5, 0),
             "anchor": "start", "size_mm": 2.5, "background": (255, 255, 255),
             "priority": 2}])

    # Your own items, selectable with the Select tool and deleted with
    # Supr (moving them comes later): `pick` says which item is under a
    # pixel (asked before the model's geometry), `on_select(id)` hears the
    # pick and `on_select(None)` its release, `delete(id)` removes it —
    # through set_document_data, so it is one undo step.
    app.add_pickable(pick=lambda viewport, px, py: None,
                     on_select=lambda item: ..., delete=lambda item: ...)

    # Offered the snap engine's answer on every hover and click; return a
    # core.snap.SnapResult (its `label` is the ScreenTip) or None.
    app.add_snap_provider(lambda viewport, snap, px, py: None)
```

Rules the host enforces: a snap provider never overrides a named point
(endpoint, midpoint, centre, intersection, on edge…) — the user aimed at
it; a provider that raises is logged and skipped, an overlay that raises
is logged once and removed, never breaking the frame or the cursor
(a sheet provider too, never breaking the sheet); the
painter state is saved and restored around every overlay; document data
that is not JSON-safe is dropped on save rather than failing it.

### Letting an AI agent use your extension

This only adds to API 2: test `hasattr(app, "add_ai_action")`.

An agent connected through the [AI bridge](ai-bridge.md) does not know your
extension exists. Tell it what the extension is for, and offer what it can
do as actions with a name and a schema; it finds them with
`list_extension_actions` and runs them with `run_extension_action`, also
where `run_python` is not allowed.

```python
def setup(app):
    if hasattr(app, "add_ai_action"):
        app.set_ai_guide("Stairs between two levels. Call list_levels "
                         "first; heights are in metres.", title="Stairs")
        app.add_ai_action(
            "add_stair", add_stair, "Add a straight stair.",
            params={"type": "object", "required": ["steps"], "properties": {
                "steps": {"type": "integer", "minimum": 2},
                "width": {"type": "number", "description": "metres"}}})
        app.add_ai_action("list_levels", list_levels, "The levels.",
                          changes="nothing")
        app.add_ai_action("export_report", export, "Write the report.",
                          changes="outside", confirm=lambda path: (
                              "The file exists." if exists(path) else None))
```

- `fn(**arguments)` runs on the GUI thread and returns a JSON-safe value.
  Raise with a message the agent can act on.
- `changes="document"` (the default) makes ONE undo step of every command
  the function executes on `app.viewport.history` (`set_document_data` is
  one), and undoes them all if it raises. What it changes without a command
  is not tracked, here as anywhere. `"nothing"` only reads; `"outside"` writes files or
  starts a job.
- A call holds the window, and the agent stops waiting after 180 s. Start
  long work, return, and offer an action that says how it goes and another
  that cancels it.
- `confirm` is what the user should be asked before something is lost. A
  dialog will not do: the bridge cancels every dialog.
- The schema takes `type`, `properties`, `required`, `items`, `enum`,
  `minimum`, `maximum`, `minItems`, `maxItems`, `default` and
  `description`; an argument it does not name is refused.

### Several projects in tabs

Tabs only add to API 2, so `API_VERSION` stays 2: an extension that
checks `app.api_version in (1, 2)` keeps loading. To know whether the
window has tabs, test `hasattr(app, "on_document_closed")`.

The window holds several projects, one per tab above the viewport, and
each project has a viewport of its own (scene, undo history, camera).
`app.viewport` and `app.scene` always answer the project **in front**, so
read them when you need them — a viewport kept from `setup()` stays the
first tab's. `on_document_changed(fn)` also fires when another tab comes
to the front, so a panel that shows document data refreshes with the same
callback; `on_document_closed(fn)` calls `fn(scene)` when a tab is closed,
with the scene that goes, to drop whatever you kept for it (keyed by the
scene object). Overlays, snap providers and pickables registered once
work in every tab, the ones opened later included. While a workspace is
shown, the tabs do not switch.

### Toolbars created after startup

A worker can publish its toolbars after `setup(app)` and the window's initial
layout restoration have finished. Give every toolbar a stable `objectName`.
Then call `app.restore_toolbar_layout()` from the worker's queued GUI-thread
ready handler, after adding all its toolbars:

```python
def on_worker_ready(self):             # a slot on the GUI-thread host QObject
    self.create_toolbars()             # stable object names, including their actions
    self.app.restore_toolbar_layout()
```

The call restores saved docking areas, rows, order and visibility. Repeated
ready notifications on the same `ExtensionApp` do nothing after restoration,
so they cannot undo a subsequent user rearrangement. A fresh profile keeps
the extension's default placement. This hook is for startup completion;
do not create a new `ExtensionApp` and restore the layout on every command.

### Managing community extensions

**Extensions ▸ Manage extensions…** reads the community catalog from
[`ingetrazo-extensions`](https://github.com/ingelibre/ingetrazo-extensions),
downloads individual Python files or ZIP packages, and installs them in the
per-user plugins directory. The manager separates browsing from the list of
installed catalog extensions; both views support text and tag filtering.
Catalog data is cached locally: the manager shows the last cached catalog
immediately and refreshes it in the background. If GitHub is unavailable, the
last valid cache remains usable and its refresh time is shown. Catalog sorting
includes name, reviewed status, installed state, and available updates; sorting
by update date is available only when the catalog supplies per-extension
dates. The manager shows installed and available versions for updates, and
warns when an extension's tested IngeTrazo version is substantially older.
Each entry shows its license and links to the author's repository before
installation. Entries not in the maintainer-reviewed hash list are labelled
as Community; assume that exact catalog version has not been reviewed by an
IngeTrazo maintainer.
Extensions requiring a newer IngeTrazo version cannot be installed or enabled.

Each download is checked against the catalog's SHA-256 before it is installed.
The manager marks an extension as reviewed only when its hash matches the
maintainer's entry in `reviewed.toml`.

Use **Sources…** to add more catalogs or local folders; these choices are
stored in the current user's IngeTrazo settings. A catalog source is an HTTPS
URL to a format-1 `catalog.json` file. It uses the same fields as the community
catalog, and package downloads must also use HTTPS. Custom catalogs are not
treated as reviewed by IngeTrazo, even if they publish their own review list.

A local folder can contain a format-1 `catalog.json` whose `download` values
are relative paths to package files or folders inside that source directory.
Alternatively, without a `catalog.json`, the manager discovers `.py` and
`.zip` files at any depth and searches nested folders for package folders
containing `__init__.py`. It also accepts the selected folder itself if it
contains `__init__.py`; once a package folder is found, its contents are not
scanned as separate extensions. Local packages are unreviewed and show the
trust warning before installation. Their SHA-256 is checked again when
installed; local catalog paths that escape the selected folder are rejected.
Local package files are limited to 64 MiB; package folders are limited to
2,000 files and 128 MiB, and symbolic links inside a package are rejected.

Installed catalog extensions can be updated, enabled, disabled, or uninstalled
from the manager. Update availability is shown as soon as the catalog is
loaded; extension package files are downloaded only after choosing Download or
Update. These changes take effect after restarting IngeTrazo because
extensions register tools and UI during startup. Extensions are Python code:
install only extensions whose source and publisher you trust. The checksum
detects content that differs from the catalog; it is not a sandbox or a
guarantee that code is safe.

If an installed extension fails to load at startup, its manager entry shows
the load error and offers actions to disable it, open its folder, and open
IngeTrazo's log folder for the full traceback.

### Reusable resources and libraries

This only adds to API 2: to know whether the running build has it, test
`hasattr(app, "register_resource_type")`.

Extensions may register their own reusable resource types without teaching
the core what those resources mean. The extension owns the schema and payload;
IngeTrazo owns discovery, namespacing, libraries, dependency resolution,
search and portable bundle transport.

The public entry points on `ExtensionApp` are:

- `register_resource_type(...)` — register one extension-owned resource type;
- `resource_types()` — inspect registered types;
- `export_resource_bundle(...)` — write a portable `.iglib` bundle;
- `import_resource_bundle(...)` — import a bundle with explicit conflict policy.

The generic models and registry live in `core/resource_library.py`. Portable
`.iglib` bundles live in `core/resource_bundle.py`; the bundle manifest is
versioned independently from an extension's own resource schema.

A resource type is intentionally opaque to the core. A wall preset, CAM tool
library, component type or any future extension resource remains owned by its
extension. The core does not define architectural concepts such as walls,
layers, profiles, materials or BIM semantics.

See `docs/resource_api.md`, `docs/resource_bundle.md` and the example
`docs/examples/resource_api_demo.py` for the complete contract and a minimal example.

### Where your interface goes

The side tray is one place, not the only one. Pick by how the user works
with it:

- **A tray tab** (`add_panel`) — for what stays open *while modelling* and
  works on the viewport: placing things with a click, settings you tweak
  and look at the model again. Render with Blender and Levels live here.
  Keep it narrow-friendly: controls that shrink, sections that fold
  (`views/fold_section.py`), no fixed widths.
- **A dialog or a window of your own** (a `QDialog`, any Qt window, from a
  tool or a menu entry) — for what is opened, used and closed, or needs
  room: a report, a console, an image. Model Info, the Python Console and
  the render's image viewer do this. Parent it to `app.window`, make it
  non-modal unless it must block, and reuse one instance.
- **Only a menu entry or a tool** — for one-shot commands.
- **A workspace** (below) — when the extension has a document of its own
  that replaces the model for a while.

Nothing forces the tray: an extension may mix these (Render has its tab
and opens the image in a window).

### A document type of its own, and workspaces (API 2)

**Provisional while IngeTrazo is 0.x:** this protocol (`add_file_opener`,
`enter_workspace`/`leave_workspace`, the `workspace` object's shape) may
still change in a later 0.x release without a major-version bump. Pin to
a specific IngeTrazo version if you rely on it.

A bigger extension may have documents of its own — a CAM job, say, with
its drawing on the stock and its operations:

```python
def setup(app):
    def open_job(path):
        job = load(path)                  # an object with a Scene + History
        return app.enter_workspace(job)   # shown instead of the model

    # Files ending in .xyz are this extension's: opened from Open Recent,
    # the command line or a double-click, they go to open_job(path) (True
    # when it opened). The file dialog stays IngeTrazo's own; offer an
    # «Open…» in the extension's panel. A core suffix (.igz, .dae, .skp,
    # .dxf, .dwg, .obj, .stl, .glb), or one another extension already
    # claimed, is refused — logged, not raised.
    app.add_file_opener(".xyz", open_job)
```

`enter_workspace(workspace)` parks the model — its scene, undo history,
camera, file and saved state wait untouched — and shows the workspace's
`scene` with its `history`. Meanwhile New / Open / Save / Save As, the
title, the unsaved-changes prompts and quitting go to the workspace, the
model's autosave pauses, and only the tools in `workspace.allowed_tools`
(`None` = all) can be picked; placing a component uses the key
`place_group`. `leave_workspace()` brings the model back
exactly as it was; opening an `.igz` does so first. The workspace object
provides `scene`, `history`, `title()`, `is_dirty()`, `save()`,
`save_as()` and `confirm_leave()` (True when it may go: saved, discarded,
or nothing to lose); optionally `new()`, `open()`, `allowed_tools`,
`camera` and `left()`, called once it is gone. Every swap is a document
boundary for the viewport (`reset_document_caches()`), like New or Open.

**Worked example:** `examples/extensions/niveles.py` — building levels
(PB, PA…) kept in the document, a side panel to edit them, dashed guides in
parallel elevations and sections, and the cursor snapping to their heights
(«PA» on the tip). Idea and first version by José Castro Basso (FADU–UDELAR)
for teaching architectural representation. It ships with the app but is not loaded:
**Extensions ▸ Manage extensions…** installs it (and disables or uninstalls
it again); restart to load it. Features only some users need
belong in extensions like this one, not in the core.

**A second one:** `examples/extensions/windowizer.py` — parametric windows
from faces drawn on a wall: one container group per window (`IfcWindow`,
with a Frame and its Glass panes), the wall opened through or with reveals,
Edit window rebuilding it in place from `group.ext`, and Erase window
closing the wall again; all in a submenu (`add_menu`) and the right-click
menu (`add_context_menu`), each command one undo step. A port of Rick
Wilson's Windowizer 3 by Bane Andreev, an architect, written with AI help.

### Games, mechanisms and animation (since 0.6.6)

Everything in this section is new in **0.6.6**. Check for it with
`hasattr(app, "start_session")` if your extension also runs on older
versions.

**Moving geometry every frame without touching the model.**
`app.add_mesh_overlay(fn)` (since 0.6.6) draws triangles of your own in the
3D view, every frame, with depth (the model hides them and they hide the
model) and the style's light, but they are not part of the document: no
undo steps, nothing saved. `fn(viewport)` returns `(tris, colors)` — `tris`
an `(T, 3, 3)` NumPy array of triangle corners in metres, `colors` one
`(r, g, b)` in 0–1, one per triangle `(T, 3)` or one per corner
`(T, 3, 3)` — or `(tris, colors, normals)`, with `normals` an `(T, 3, 3)`
array of one normal per corner for smooth shading (a character's skin, a
car's body; without them each triangle takes its own plane's light) — or
`None` to draw nothing this frame. A function that raises is logged and taken out.
`app.remove_mesh_overlay(fn)` takes it out yourself. Debris, characters,
machines and moving parts are drawn this way: thousands of triangles a
frame cost a single draw call.

**Objects that move** (since 0.6.6). When the shape stays the same and only
moves, let the graphics card keep it: `app.add_moving_object(shape)` sends it
once, and each frame says only where it is. 2 000 balls (1.9 million
triangles) take about 11 ms a frame this way, 450 ms through
`add_mesh_overlay` (which is still right for what changes shape).

```python
from core.game import box, sphere, cylinder, capsule, placement, Shape

ball = app.add_moving_object(sphere(0.3), texture="/path/ball.png")
ball.place((x, y, z), yaw=angle)          # every frame; or matrix=4×4
ball.color = (1, 0.5, 0.2)                # tints its picture too
ball.opacity, ball.visible
twin = ball.copy()                        # shares the shape on the card
ball.remove()

door = app.add_moving_object(group)       # a group of the model, with its
group.hidden = True; app.scene.bump_shown()   # paint: hide the real one
```

`Shape(triangles, normals, uvs, colors)` takes your own arrays (normals,
`uvs` and colours per corner, all optional); `Shape.join(a, b)` and
`shape.moved(matrix)` build one out of several.

**Collisions of whole bodies** (since 0.6.6). A ray says what a line meets; a
`Body` is a ball or a person-sized capsule that stops at walls, slides along
them, climbs stairs no higher than `step`, stands on slopes up to 50° and
does not go through anything however fast it is.

```python
from core.game import Body

world = app.collision_world()             # the visible model, as it is now
world.ground_plane(0.0)                   # when it has no floor of its own
solid = crate.collide_in(world)           # a moving object: it goes with it
me = Body(world, (0, 0, 1), radius=0.3, height=1.7, step=0.35)

def on_frame(self, dt):
    me.walk(vx, vy)                       # metres a second
    me.update(dt)                         # weight, walls, stairs
    me.position, me.on_ground, me.touched # `solid in me.touched`
```

`Body(…, bounce=0.7)` is a ball; `me.jump(5)`; `ignore=[solid]` leaves
something out; `world.touching(centre, radius)` and `world.move(position,
step, radius, height)` ask one question. It costs about a millisecond a
frame, also in a model of a million triangles. `core.game` uses neither Qt
nor OpenGL, so a game's rules can be tested without a window.

**Rigid bodies** (since 0.6.6). For things that fall, tumble, pile up and
knock each other over, `app.physics_world()` puts real weight in the model.
Which of the two:

- **`Body`** (above) for what somebody steers: a person, a ball, a vehicle
  that must climb stairs, stop where it is told and never topple. It goes
  where you say and works with or without the Rust engine.
- **Physics** for what nobody steers: crates, blocks, debris, dominoes, a
  wrecking ball, a chain, a door that swings. You give it a push and it goes
  where its weight takes it. It needs the Rust engine, so ask first:

```python
from core.game import box

if not app.physics_available:             # tell the user, do not fail
    ...
world = app.physics_world()               # the visible model, as it is now
world.ground_plane(0.0)                   # when it has no floor of its own

size = (0.39, 0.14, 0.19)
brick = world.add_box(size, (0, 0, 2), yaw=0.3, density=1200, friction=0.7)
brick.show(app.add_moving_object(box(*size)))   # drawn, and it follows

def on_frame(self, dt):
    world.step(dt)                        # moves every object that is shown
    for a, b, impulse in world.contacts():      # what began to touch
        ...                               # a sound as loud as the impulse
```

Bodies are `add_box`, `add_ball`, `add_capsule`, `add_cylinder` and
`add_hull` (the convex wrapping of a shape or of points), and
`add_compound([part, part…])`, one body of several such parts: a table with
room under it. Each has its
origin where the shape of the same name in `core.game` has it, so one
placement serves both. `kind="fixed"` never moves; `kind="kinematic"` goes
where you `place()` it and pushes what it meets (a lift, a crane's trolley);
`fast=True` is for a small quick thing (a bullet), which could otherwise jump
through another moving body between two frames; the model and what is fixed
stop it anyway. `add_static(shape)` adds fixed triangles of any
form. `app.physics_world(without=[group])` leaves out the group that is to
become a body, and `model=False` starts with nothing.

A body has `position`, `matrix`, `velocity` and `spin` (read or set), `mass`,
`sleeping`, `push(impulse, at=point)` in newton-seconds — the mass times the
change of speed you want —, `place(…)`, `wake()`, `data` for whatever you
want to keep with it, and `remove(shown=True)`, which takes the drawn object
away too. What comes to rest — slower than 0.2 m/s for a second — falls
asleep and costs little until something touches it (with `gravity=0` nothing
falls asleep). Think in hundreds of pieces: a thousand falling at once is
near what a frame allows, and a dense heap costs the most.
`world.clear()` in your `on_end` lets go of everything at once.

- **Joints**: `world.hinge(a, b, point, axis, limits=None, motor=None)`,
  `world.ball_joint(a, b, point)` and `world.weld(a, b)`; one of the two may
  be `None`, the world itself. `joint.motor(speed, torque)`,
  `joint.remove()`. Two bodies joined do not collide with each other. Do not
  hang something very heavy from a chain of very light links: the joints
  stretch. One joint, with the cable drawn, holds better.
- **Explosions**: `world.blast(centre, radius, speed)` throws away from
  `centre` everything within `radius`, less the farther it is.
- **Rays**: `world.ray(origin, direction, reach)` gives `distance`, `body`,
  `normal` and `point` of the first thing met, model or body, or `None`.

Its limits: making the world takes a moment on a very big model (about two
seconds for a million triangles), so do it once, at the start. The model is
solid and fixed, and **a wall of the model does not
break into pieces by itself** — the extension hides it or leaves it out and
makes the pieces, as many as it wants to see fall. Pieces laid inside
something solid, or inside each other, are thrown out at once: leave a gap.
And nothing of it is saved or undone: it all goes with the session, like any
moving object. `examples/games/muro_demolicion.py` («Wall demolition» in
the extension catalog, tag Gaming) is the template: 247 loose blocks, a tower crane
with its ball on a cable, balls to throw, a charge, and sounds as loud as the
blows.

**Sounds** (since 0.6.6): `app.sound("music.ogg", loop=True).play()` and, with
no file at all, `app.tone([(880, 0.06), (1320, 0.14)])`. Where there is no
sound they are silent, never an error.

**A template.** `examples/games/juego_monedas.py` («Coin hunt» in the
extension catalog, tag Gaming) is a complete small game in 300 lines — a ball, coins, a
crate to push, a clock, sounds, a pad — written to be copied.

**Hinges** (since 0.6.6). Right-click a group ▸ Hinge makes it a door, a lid,
a drawer or a sliding panel. From code, `core.hinges`: `hinge_of(group)`,
`make_hinge(group, "turn" or "slide", point, axis, amount)`,
`set_hinge_command([(group, hinge)])` and `toggle_command([groups])`, each one
undo step; `swing_matrix(group, 0…1)` is the way there, to animate it.

**Making the model work** (since 0.6.6). A piece at any depth is named by its
path, `[top-level object, …, piece]`: `core.interact.acting_paths(scene)`
lists those that do something — a hinge, or a dynamic component with a click
action (`onClick`: `ANIMATE`, `ANIMATESLOW`, `ANIMATEFAST`, `ANIMATECUSTOM`,
`SET`, `GOTOSCENE`, `REDRAW`, several with «;») —,
`views.interact.path_at(viewport, x, y)` says which is under a pixel, and
`views.interact.start(viewport, path, commit)` does it on screen and hands
`commit` the undo step.

**An interactive session.** `app.start_session(handler, capture_mouse=False)`
(since 0.6.6) gives your extension the view in front, like a game: every
method of `handler` is optional.

```python
class Walker:
    def on_frame(self, dt):              # ~60 a second, dt in seconds (≤ 0.1)
        ...
    def on_key(self, key, pressed, modifiers, text):   # press AND release
        ...
    def on_look(self, dx, dy):           # with capture_mouse=True
        ...
    def on_mouse(self, kind, x, y, button, modifiers):  # "press", "move"…
        return True                      # True keeps it from the active tool
    def on_wheel(self, steps, x, y):
        return False
    def on_gamepad(self, sample, dt):    # a game pad's sticks (0.6.6)
        ...
    def on_gamepad_button(self, name, down):  # "a", "b", "x", "start"…
        ...
    def on_end(self, reason):            # "escape", "ended", "left"…
        ...

session = app.start_session(Walker(), capture_mouse=True)
```

While it is open the keys reach the session before the window's shortcuts
(W does not start a tool), auto-repeat is left out, and with
`capture_mouse` the pointer is hidden and held in the middle so `on_look`
gets endless deltas. **Esc always ends the session**, and a handler that
raises ends it too, so the user is never locked in. `session.end()` closes
it from your code; `app.session()` is the open one or `None`. The frame
pulse pauses while IngeTrazo is not the active window.

A game pad (Preferences ▸ Gamepad) goes to the session when
its handler has `on_gamepad` / `on_gamepad_button`, instead of moving the
camera: `sample` is a `core.gamepad.GamepadSample` (`left_x`, `left_y`,
`right_x`, `right_y` in −1…1, right and up positive; `left_trigger`,
`right_trigger` in 0…1) with the user's dead zone and curve already
applied; buttons come by name (`"a"`, `"b"`, `"x"`, `"y"`, `"lb"`, `"rb"`,
`"start"`, `"back"`, `"left_stick"`, `"right_stick"`, `"dpad_up"`…).
Return `False` to let one through to the camera navigation. Since 0.6.6.

**Rays and the camera** (all since 0.6.6, points as `(x, y, z)` tuples in
metres):

- `app.pixel_to_ray(x, y)` — `(origin, direction)` of the camera ray
  through a pixel of the view, or `None`.
- `app.ray_plane(origin, direction, point, normal)` — where a ray meets a
  plane, or `None`.
- `app.cast_ray(origin, direction, reach=None)` — distance to the nearest
  visible face of the model, or `None`: the floor under a character, the
  wall ahead, where a bullet lands. It uses the same index as picking (and
  the Rust engine when it is on). With `passable=fn`, `fn(face, placement)`
  says which faces the ray goes on through — water, for a body that wades
  into a pond (slower: the faces met are looked at one by one).
- `app.face_finish(face, placement=None)` — what a face is made of, as the
  render sees it: `"water"`, `"glass"`, `"metal"`, `"gloss"`, `"satin"` or
  `"matte"` (the finish chosen for its material, else guessed from its name
  and picture). Glass is see-through but solid; water is not.
- `app.replace_group_mesh(group, vertices, faces, smooth=True)` — a
  group's whole geometry from arrays (vertices `(V, 3)`, faces as vertex
  indices) in one call and one undo step, with no per-face work; `smooth`
  softens the edges between faces so the surface shades round. Returns the
  command, ready for `amend_last`.
- `app.amend_last(cmd, mutate)` — refine the command you just ran with
  `viewport.history.execute(cmd)` inside the SAME undo step: show a light
  result at once, build the full one a moment later, and one Undo still
  takes everything away. `mutate(scene)` (or a command); False when
  another step came in between.
- `app.remove_overlay(fn)` — take out an `add_overlay` drawing (a game's
  help text when it ends).
- `app.place_camera(eye, target)` — put the camera there, keeping its lens:
  third-person, follow and cinematic cameras.

A typical game plays on a **copy** of the model inside a workspace
(`enter_workspace`, above), so nothing it breaks ever reaches the user's
document.

## Bundled reference plugins

- `plugins/model_info.py` — Model Info dialog (geometry / materials /
  layers / BIM statistics). A read-only, dialog-based plugin.
- `plugins/python_console.py` — the Python Console. A stateful,
  command-layer-integrated plugin.
- `plugins/solid_inspector.py` — Solid Inspector: per-edge watertightness
  diagnosis with viewport highlighting, step-by-step navigation and a
  one-undo-step repair (`RepairSolidsCommand`, snapshot undo over several
  meshes). A side-tray tab (`setup(app)` + `add_panel`) with a viewport
  overlay that paints each problem in its colour.
- `plugins/ai_assistant.py` — the in-app AI assistant (Ctrl+Shift+A): a
  multi-provider chat agent that models through `core.ai`, in the «AI»
  tray tab. The reference for worker threads, per-provider settings and a
  menu entry that brings a tab forward.
- `plugins/ai_bridge.py` — the MCP bridge: a localhost TCP server that
  lets an external agent (Claude Code/Desktop) drive the document; a
  section of the same «AI» tab (`panel="ai"`). The reference for socket
  servers and main-thread relays.
- `plugins/render_blender.py` — Render with Blender: a tray tab with
  folding sections, lights placed with a click and drawn over the
  viewport, document data, a child process, and the image in a window of
  its own. The reference for a full panel extension.

## Roadmap

- Tool registration — **done** (Extensions menu, this page).
- Importer / exporter registration.
- Side-panel registration, document data, viewport overlays and snap
  providers — **done** (`setup(app)`, above).
- Plugin manifest (`plugin.toml`) for metadata and dependencies.
- Plugin manager UI (install, enable, disable, update) — **done**; it uses
  the community catalog without imposing a package format on the extension
  API.
