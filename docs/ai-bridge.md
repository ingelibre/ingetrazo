# AI Bridge — modelling with Claude (MCP)

*English · [Español](ai-bridge.es.md)*

IngeTrazo can be driven by an AI agent (Claude Code, Claude
Desktop) through the [Model Context Protocol](https://modelcontextprotocol.io):
the agent draws, queries and **sees** the model live — and every action it
takes is one transactional undo step (if its code fails, the whole document
is rolled back; the watertightness guard validates its recipes).

## Usage

1. In IngeTrazo: the sidebar's **AI** tab ▸ **AI bridge (MCP)** section ▸
   **Start bridge** (or **Extensions ▸ AI bridge (MCP)**, which
   opens that section and starts it) — this launches a local server (only
   127.0.0.1) on a free port assigned automatically. Start it in **each
   window** you want to share with the agent. **Stop bridge** stops sharing
   that window only.
2. Once it is running, the section shows the exact lines for
   your system, with a **Copy** button. You do not need Python installed: the
   package ships the MCP server.

   | Installation | MCP server command |
   |---|---|
   | Windows (installer or zip) | `C:\Program Files\IngeTrazo\ingetrazo-mcp.exe` |
   | Linux AppImage / tarball / Flatpak / snap | `<IngeTrazo executable> --mcp` |
   | From the repository | `python3 /path/to/app/scripts/ingetrazo_mcp.py` |

   **Claude Code** (in a terminal):

       claude mcp add ingetrazo -- "C:\Program Files\IngeTrazo\ingetrazo-mcp.exe"

   **Claude Desktop**: paste this into its configuration file
   (`%APPDATA%\Claude\claude_desktop_config.json` on Windows,
   `~/.config/Claude/claude_desktop_config.json` on Linux) and restart
   Claude Desktop:

       {
         "mcpServers": {
           "ingetrazo": {
             "command": "C:\\Program Files\\IngeTrazo\\ingetrazo-mcp.exe",
             "args": []
           }
         }
       }

   If Claude does not respond: check that IngeTrazo is still open with the
   bridge running (the AI bridge (MCP) section says "Listening on…"),
   that the command path exists, and, in Claude Desktop, that the server
   shows up under Settings ▸ Developer ▸ MCP without an error.
3. Register the MCP server **once**. Ask the agent to start with
   `list_documents`, identify the file and use its `document_id` in every
   call: *"in building.igz, draw a 6×4 m little house with a gable roof,
   group it and paint it brick; show me how it turned out"*.

### Several windows and documents

Open another window with **File ▸ New window**, in Flatpak too. That menu
already starts another process with `--new-window`; a normal launch hands
the file to the window already open. The bridge does not change that.

One MCP server discovers every window with the bridge running.
`list_documents` returns `document_id`, `instance_id`, PID, name, full path
(or `null` when it was never saved), title, `dirty` state and revision. The
path and the ID tell apart two files with the same name.

```python
list_documents()
query_model(document_id=building_id)
query_model(document_id=site_id)
run_python(document_id=building_id, code="print(len(groups))")
screenshot(document_id=building_id)
undo(document_id=building_id)
```

Every document tool requires `document_id`: **the agent has no active or
default window**. New window, New and Open create new identities; even
reopening the same file invalidates the previous ID (`open_document`
returns the new one). Save and Save As keep the ID. When the document
changes, the Python variables of the previous conversation are dropped.
Each document keeps its own undo history.

If a window closes, stops its bridge or changes document, calls with the
old ID fail without acting on another window. The agent must go back to
`list_documents` and choose the target. A request whose reply is lost **is
not repeated automatically**: it may have run, so check the state before
editing again.

Discovery uses endpoint records in a private folder of the user, which
holds no file names or contents:

| System | Default folder |
|---|---|
| Linux, Flatpak included | `~/.local/state/ingetrazo/ai-bridges` |
| Windows | `%LOCALAPPDATA%\\IngeTrazo\\ai-bridges` |
| macOS | `~/Library/Application Support/IngeTrazo/ai-bridges` |

`INGETRAZO_AI_REGISTRY` lets the application and the MCP server share
another folder. The copied instructions use the absolute path of the
published registry, even when the folder was set with a relative path. The
records go away when the bridge stops or the window closes, even if the
application's working directory changed; endpoints left behind by a
crashed process are skipped when queried. PNG pictures travel in the reply,
with no shared temporary file.

After updating from the single-document bridge, restart or reconnect the
MCP server to reload the tools. Old calls without `document_id` are
refused.

### The agent inside a container (Docker, WSL2)

The bridge listens **only on `127.0.0.1`** of the machine where IngeTrazo
runs, and it stays that way: it has no password and `run_python` executes
code inside the application, so opening it to the network would leave the
model (and the computer) at the mercy of anyone on it.

Listening locally is not enough against a browser on the same machine: a web
page can send a `POST` to the bridge (`http://127.0.0.1:<port>`) without the browser
asking for permission (`fetch` with `mode: "no-cors"` and a text body). That is
why the bridge drops the connection on the first line that is not a JSON
request — the first line of any HTTP request is `POST / HTTP/1.1` — and the
body is never read. Even so, **stop the bridge when you are not using it**.

- **Same network and a shared folder**: with `--network host` (for
  example, IngeTrazo in WSL2 with WSLg), also mount the records folder in
  the container. Point `INGETRAZO_AI_REGISTRY` at that mount in the MCP
  server; it must see the same records as the application. Sharing
  `127.0.0.1` alone is not enough to discover the windows.
- **A forwarded endpoint**: for an explicit tunnel, you can pin one
  window's port by starting it with `INGETRAZO_AI_PORT=4763`. Forward that
  port (`ssh -L 4763:127.0.0.1:4763 user@host`, `socat`…) and configure
  the MCP server:

      INGETRAZO_AI_HOST=host.docker.internal INGETRAZO_AI_PORT=4763 \
          python3 /path/to/app/scripts/ingetrazo_mcp.py

  With `INGETRAZO_AI_PORT` set to a non-zero port in the MCP server,
  `list_documents` asks **only that endpoint**, learns its identity and
  still requires `document_id`. Without that variable, or with `0`, every
  local window is discovered; in the application, `0` asks for an
  automatic free port. `INGETRAZO_AI_HOST` only changes where the explicit
  tunnel goes; the bridge never stops listening on localhost only. The
  copied instructions include the published registry and the explicit
  port, when one is set.

## Exposed tools

There are two ways to work. With `run_python` the agent writes Python
recipes against the document. The **named tools** have a schema and run no
code, so a client that does not allow `run_python` can still work. Each one
calls an order of the bridge that reuses what the menus use: the same
importers and exporters, the Scenes panel, the camera and the composer.
There is one tool for each job.

Common rules:

- What changes the document (importing, painting, showing or hiding
  layers) is **one undo step**, like `run_python`. The camera, the
  selection and the scene shown are the view, not the document: they stay
  out of the history, as in the app.
- File paths must be **absolute** (`~` is accepted). A relative path is
  refused.
- Nobody is at the screen to answer a dialog: the bridge cancels it, and if
  the step failed, the error repeats what it said.
- Without OpenGL, `screenshot`, `export_view`, `export_video`, `render_sheet` and
  `export_pdf` with rendered views return an error that explains why. They
  never hang.

| Tool | What it does | Example arguments |
|---|---|---|
| `list_documents` | The shared windows and the metadata of their live documents; needs no ID. The first call (#892). | `{}` |
| `run_python` | Runs Python against the live document (scope: `scene`, `mesh`, `selection`, `groups`, `bim`, `QVector3D`… and the builders `revolve(profile)` / `extrude(outline, z0, z1)`: one line → one solid, smooth, correctly oriented group). One undo per call; full rollback on failure. | `{"code": "extrude([(0,0),(4,0),(4,3),(0,3)], 0, 2.5, name='Shed')"}` |
| `query_model` | Counts, group/component names, materials, layers, bounds. | `{}` |
| `document_info` | The document's `instance_id` and `document_id` (after `open_document`, the new one's), path, whether it has unsaved changes (`modified`), the save format, sheets, scenes and what is allowed (`saving_allowed`, `shutdown_allowed`). | `{}` |
| `get_scene_info` | What `query_model` and `document_info` give, plus the scenes, the sheets (with their title-block number), the layers with their visibility, the georeference and whether it can render. The first call after `list_documents`. | `{}` |
| `get_object_info` | One group or component by name or id: box (min, max, size), layer, material, children and BIM (IFC) tag. | `{"name": "Shed"}` or `{"id": "3f2a9c0d1e4b5a67"}` |
| `get_takeoff` | The quantity takeoff of the BIM-tagged objects as `inge-takeoff` v1 JSON: the GlobalId the IFC export writes, class, name, type, storey, layer, material, quantities and budget measure (`metrado`), in SI units. What cannot be measured is absent, and `metrado` is `null`. `dirty` is `true` when the model has unsaved changes (the takeoff reads it live). `classes` and `selection_only` narrow it. Read-only. | `{}` or `{"classes": ["IfcWall"], "selection_only": true}` |
| `list_layers` | The layers: name, visible, locked, folder; and the active one. | `{}` |
| `set_layer_visibility` | Shows or hides layers (one undo step). | `{"layers": ["Furniture"], "visible": false}` |
| `list_scenes` | The saved scenes in the Scenes tab's order (`index` 1 = the first), the one shown, and the sheets whose frames show each (`used_by`). | `{}` |
| `show_scene` | Shows a scene as a click on its row does: camera, layers, style and hidden objects. | `{"name": "Plan"}` |
| `set_camera` | A standard view (`top`, `bottom`, `front`, `back`, `left`, `right`, `iso`) or `eye`/`target` (Z up, metres); projection `perspective`, `parallel` or `two_point`; `fov` in degrees; `zoom_extents` frames everything. | `{"view": "iso", "zoom_extents": true}` or `{"eye": [20, -15, 8], "target": [0, 0, 1], "projection": "perspective"}` |
| `select` | Selects groups or components by `names` or `ids`, or BIM objects by their IFC GlobalId with `global_ids`: those the model does not have come back in `not_found`, and tagged faces inside a closed group select that group, named in `by_group` (`mode`: `replace`, `add`, `remove` or `toggle`), or clears the selection with `clear`. | `{"names": ["Bench 1", "Bench 2"]}` or `{"clear": true}` |
| `screenshot` | Renders the view. The agent looks at it and iterates; with `path` it also keeps the PNG (or JPG) there. `view` (a standard view) and `fit` (zoom to the whole model) aim the camera for this picture only, leaving the user's view as it was. | `{"width": 1280, "height": 720}` |
| `export_view` | Renders a saved scene to PNG and the agent looks at it; with `path` it is kept there. The user's view (camera, layers, style, hidden objects) is put back and a saved document stays saved. | `{"view": "3D view", "path": "/home/ana/site/view.png"}` |
| `export_video` | **Starts** a video of the scenes, as File ▸ Export ▸ Scenes as Video… writes it, and returns at once with a `job_id`: the frames render in the background (see below). A `.mkv` file, or a PNG sequence for a `.png` path (`transparent`; `overwrite` replaces an earlier sequence's frames). `scenes` picks the scenes and their order (all by default); `transition` and `pause` (seconds) override the document's animation settings for this video only; `fps` 24, 25, 30 or 60. | `{"path": "/home/ana/site/tour.mkv", "scenes": ["Door", "Hall", "Kitchen"], "transition": 3, "pause": 0.5}` |
| `video_status` | How far a video got: `state` (`running`, `done`, `failed`, `cancelled`), `frames_done` / `frames_total`, `percent`, `elapsed_s`, `eta_s`, the `keyframes` so far and the file's `path`. Without `job_id`, every video of the window and `max_parallel`. | `{"job_id": "3f2a9c0d1e4b"}` |
| `video_keyframe` | Shows the frame where a scene is reached (480 px wide), while the video renders: the agent checks the framing without downloading the video. `index` as `video_status` lists them; the latest by default. | `{"job_id": "3f2a9c0d1e4b", "index": 1}` |
| `video_download` | Fetches a finished video over MCP, for a client that cannot read the IngeTrazo machine's disk (Docker, a server): base64 `data` of at most `length` bytes (2 MiB by default, 8 MiB at most) from `offset`, with the file's `size`, `sha256`, `next_offset` and `eof`. A PNG sequence goes a `frame` at a time. | `{"job_id": "3f2a9c0d1e4b", "offset": 0}` |
| `cancel_video` | Stops a video; the half-written file (or the frames written) is removed, the keyframes stay. | `{"job_id": "3f2a9c0d1e4b"}` |
| `render_sheet` | A PNG of a sheet, painted by the composer as its image export does (`ComposerWindow.render_sheet_image`; the window is never shown). The sheet is given by name, by title-block number (`L-02`) or by place (1 = the first); `width` in pixels or `dpi`. The reply carries the sheet's `warnings`. | `{"sheet": "L-02", "width": 1600}` |
| `export_pdf` | The sheets (all, or those in `sheets`: name, title-block number or place) into one PDF. `format: "png"` writes one PNG per sheet instead, `<stem>-<nn>-<sheet>.png` beside a `.png` path or inside a folder, at `dpi`. | `{"path": "/home/ana/site/plaza.pdf"}` or `{"path": "/home/ana/site/png/", "format": "png", "dpi": 150}` |
| `open_document` | Opens a document (`.igz`, `.dae`, `.skp`, `.dxf`, `.dwg`) in place of the one in front. If that one has unsaved changes it returns an error instead of a «save changes?» dialog, unless `discard_changes` is given. | `{"path": "/home/ana/site/plaza.igz"}` |
| `save_document` | Saves the document; with `path` (an `.igz`), saves it as that file; `format`: `auto` or `json`. **Only if the user allows it** (see below). | `{}` or `{"path": "/home/ana/site/plaza-v2.igz", "format": "json"}` |
| `import_file` | Imports into the document (one undo step): `.igz` (as a component), `.dae`, `.glb`/`.gltf`, `.skp`, `.obj`, `.stl`, `.dxf`, `.dwg`. `unit` (`m`, `cm`, `mm`, `in`, `ft`) for OBJ, STL and DXF; `make_faces` for DXF/DWG. | `{"path": "/home/ana/furniture/bench.obj", "unit": "cm"}` |
| `export_file` | Exports the model by the file's extension: `.ifc` (the objects tagged in BIM), `.glb`, `.usdz`, `.usda`, `.dae`, `.stl` (`unit`, mm by default), `.obj` and `.dxf` (the view's lines). `selection_only` for GLB and USD. Sheets go through `export_pdf`, pictures through `screenshot`, `export_view` and `render_sheet`. | `{"path": "/home/ana/site/plaza.ifc"}` |
| `list_materials` | The document's materials: name, colour, texture, opacity. | `{}` |
| `apply_material` | Paints the named objects (`names`/`ids`) as a whole with one of the document's materials, or else the selection. One undo step. | `{"material": "Brick", "names": ["North wall"]}` |
| `simulate_physics` | Would it stand? The named top-level objects (or the selection) fall under their own weight onto the rest of the visible model and each other. Changes nothing unless `apply` is given, which leaves them where they came to rest, in one undo step. See below. | `{"names": ["Shelf"], "seconds": 5}` or `{"names": ["Chair"], "apply": true}` |
| `list_extension_actions` | What the installed extensions offer the agent: each one's guide and its actions, with their arguments. `get_scene_info` gives just the names, under `extension_actions`. Read-only. | `{}` or `{"extension": "my_extension"}` |
| `run_extension_action` | Runs one. An action that changes the document is one undo step. One that would lose something answers `needs_confirmation` with the question to put to the user, and runs when called again with `confirm`. | `{"extension": "my_extension", "action": "add_stair", "arguments": {"steps": 16}}` |
| `undo` / `redo` | The usual history. | `{}` |
| `shutdown` | Ends a window-less IngeTrazo started with `--allow-shutdown`. Refused with unsaved changes unless `discard_changes` is given. | `{}` |

**`simulate_physics` is for staging and a quick look, not a structural
calculation.** Nothing in it bends, cracks or is held by a screw.

- Each object is one rigid body, made of the convex wrapping of each of its
  loose parts: a table built of a top and four legs has room for a chair
  under it. A part with hollows or overhangs of its own, like an L drawn in
  one piece, counts as solid there; the reply's `notes` name those objects.
- Objects that overlap something at the start are pushed apart; `notes` says
  so. What ends is then not what weight alone would do.
- `ground` is the height of a level ground (0 by default), `null` for none.
  `seconds` (5 by default, from 0.5 to 30) is simulated time, and it ends sooner
  once everything rests. `density` is in kg/m³.
- Per object: `moved` (m), `turned` (degrees), `standing` (at rest, within
  2 cm and 2°), `at_rest` and `position`, the centre of its box at the end.
  Overall: `at_rest`, `stable` (all standing), `seconds`, `applied`.
- Locked objects stay fixed and hold the others; hidden ones and the scale
  figure are left out. At most 300 objects and 20 seconds of work a call.
- It needs the Rust engine (Preferences ▸ General); without it the reply is
  an error that says so.

**Videos in the background.** A video takes minutes; a call that rendered
it whole would hold the window and every other call. So `export_video` only
starts a job and answers at once. IngeTrazo renders one frame per turn of its
event loop, between the other calls and the user's own work, and puts the
user's view back before each frame is written. The agent:

1. checks the framing first, if it likes, with `export_view` on each scene
   (a still of the scene is where the video arrives);
2. calls `export_video` and keeps the `job_id`;
3. polls `video_status` every few seconds (frames done, time left) and looks
   at `video_keyframe` as each scene is reached;
4. stops it with `cancel_video` if a keyframe shows it is wrong; nothing
   half-written is left behind;
5. once `state` is `done`, the file is at `path`; a client on another
   machine fetches it with `video_download` (call again with `next_offset`
   until `eof`, join the chunks, compare the `sha256`).

At most one video renders at a time by default; more are refused with the
running job's ID, not queued. `--max-videos N` (without a window) or the
environment variable `INGETRAZO_MAX_VIDEOS` allows more, but they share the
one GPU and the one view and take turns frame by frame, so two are not
faster than one after the other. A video whose document is replaced
(`open_document`) fails; one whose bridge is switched off is cancelled. The
keyframes go to the bridge's own temporary folder (`ingetrazo-ai/video-<job>`).

### Sheets and scenes

The sheet tools work on the document's sheets and scenes without the Sheet
Composer on screen (it is created hidden when a render needs its painters).
`run_python` has the same operations as the `sheets` object
(`core/sheets_api.py`): `sheets.list()`, `sheets.add_frame(...)`…

- **Places count from 1**, as the sheet tabs and the Scenes tab do. A sheet
  is named by place, name or title-block number (`L-02`) through one
  resolver (`core.sheets_api.find_sheet`); names are compared after
  Unicode normalisation and case folding (`Küche` finds `KÜCHE`). Frames
  are named by place, uid or Items-list name; texts by place.
- **Every edit is one undo step** and answers `changed` (no step when
  nothing changed) and `document_revision`. Give a read's
  `document_revision` as `expected_revision` and the edit is refused if
  the document changed since (another client, the user).
- **Warnings** (in `list_sheets`, `get_sheet`, `render_sheet`): a frame on
  a scene that no longer exists, a drawing that does not fit its frame, a
  scale that is not a standard one (with the nearest standard scale), and
  `{placeholders}` that would print literally.

| Tool | What it does | Example arguments |
|---|---|---|
| `list_sheets` / `get_sheet` | Every sheet with its warnings; one sheet in full (frames with where the drawing lands on paper, texts, title block). | `{"sheet": "L-02"}` |
| `list_sheet_folders` | The sheet explorer's folders with their Print flag and sheets. | `{}` |
| `create_sheet` / `update_sheet` / `delete_sheet` | Add (empty, or a copy of `template`), rename, change paper, move to place `index` or into `folder`, switch the Print flag; delete needs `confirm`. | `{"name": "EG", "paper": "A3", "title_block": true}` |
| `add_frame` / `update_frame` / `remove_frame` | A view frame: `view` is a scene's name, `std:top`… or `__current__`; `scale` `50` or `"1:50"`; a box in mm; `fit` `content` or `view`; `fields` for the rest (style, title…). | `{"sheet": "EG", "view": "Plan", "scale": 50, "fit": "content"}` |
| `fit_frame` | Centre a frame on what its view shows (`content`), or give it the scene's own framing (`view`). | `{"sheet": "EG", "frame": 1}` |
| `set_title_block` | Title-block rows `[[label, value], …]` on one sheet or on `"all"`; values may use `{placeholders}`. | `{"sheet": "all", "fields": [["PROJECT", "{project}"]]}` |
| `add_text` / `update_text` | A text block, and changes to one (`fields`). | `{"sheet": "EG", "text": "North", "x_mm": 20, "y_mm": 20}` |
| `create_scene` / `update_scene` / `delete_scene` | A scene (a copy of `from_scene`, or the camera now); a rename renames every frame that shows it; delete needs `confirm` and names the sheets that showed it. | `{"scene": "Plan", "name": "Plan EG"}` |
| `list_sheet_sets` / `get_sheet_set` / `create_sheet_set` / `update_sheet_set` / `delete_sheet_set` | **Sheet sets** (plan sets, #1519): named selections of sheets in an order of their own, one per audience (permit, roofer, client…). A sheet can be in several, and a set follows it when it is renamed or moved. Optional cover (printed first) and description. "All sheets" is implicit: what Print all takes. Deleting a set never deletes sheets. | `{"name": "Roofer", "sheets": ["L-03", "L-07"]}` |

`export_pdf` and `render_sheet` take `sheet_set`: the set's sheets with
Print on, in its order. `{hoja}`/`{page}`, `{total}` and the sheet index
count within the set, and `{juego}`/`{set}`/`{plansatz}` prints its name.

**Undo with the composer open.** A step made by `run_python` or a sheet
tool belongs to the document's history: the bridge's `undo` and the model
window's Ctrl+Z take it back. The composer's own undo for that sheet ends
where such a step begins (as when another sheet is opened); its steps on
the set of sheets stay.

Except `list_documents`, every tool requires `document_id`. With no bridge
running the list is empty, and the other tools say how to start the bridge
and discover the documents again. Each window runs the requests on its Qt
main thread, accepts one connection at a time and listens only on
localhost.

IFC export uses the current exporter. A lossless IFC round trip comes in
0.6.4.

**Saving from the agent** is off by default: in the window, the checkbox
**Allow the agent to save the document** in the AI bridge (MCP) section;
without a window, `--allow-save`. Without permission the agent can change
the model but never the file. (Remember that `run_python` runs code inside
the application: the permission prevents accidents, it is not a security
barrier.)

## Without a window: automation and version control

IngeTrazo can run **without a window** so that an agent works on a document
from start to finish — for example on a CI runner that opens an `.igz` from
a Git repository, lets Claude make changes, saves and opens a pull request
for review.

    ingetrazo --headless --ai-bridge --open House.igz \
              --allow-save --save-format json --allow-shutdown \
              --port 0 --ready-file port.txt

The short form `ingetrazo --server [House.igz] [--port N] [options…]` is
the same as `--headless --ai-bridge --open House.igz`: the same mode, with
the same options and exit codes.

| Option | What it does |
|---|---|
| `--headless` | No window on screen (the view is still drawn in a hidden window). No dialog waits for an answer: all are cancelled. |
| `--ai-bridge` | Starts the bridge (127.0.0.1 only). |
| `--open FILE` | Opens the document. **If it cannot be opened, IngeTrazo ends at once** with code 3, before the bridge starts. |
| `--port N` | The bridge's port (default `INGETRAZO_AI_PORT`, else a free one, published for the MCP server's discovery; `0` = a free one). |
| `--ready-file PATH` | Writes the port there once the document is open and the bridge listens (`INGETRAZO_BRIDGE_PORT=<n>` is printed too, and a line on standard error says whether OpenGL is available). |
| `--allow-save` | The agent may use `save_document`. |
| `--save-format auto\|json` | How it saves: `auto` (as always) or `json` (see below). |
| `--allow-shutdown` | The agent may use `shutdown`. Command line only. |
| `--no_mcp_python` | `run_python` is refused: the agent works with the named tools only. Also accepted by `ingetrazo_mcp.py` itself, which then does not list `run_python` either (`--no-mcp-python` works too). |
| `--exit-on-stdin-eof` | Ends (code 5) when its standard input closes: for a parent process that might die. |

Without a window no `.igz.bak` copies and no recovery copies are made on
saving: the history is Git. It does not use the single instance, so an open
IngeTrazo is not disturbed.

**Exit codes**

| Code | Meaning |
|---|---|
| 0 | The agent called `shutdown` — the only clean end. |
| 2 | Bad command line. |
| 3 | The `--open` document could not be opened. |
| 4 | The bridge could not listen (port taken…). |
| 5 | It ended some other way: a signal (`Ctrl+C`, SIGTERM), standard input closed… |

On Windows a process ended from outside (`TerminateProcess`) exits with the
code its killer sets (1 with `Popen.terminate`) — never 0.

**OpenGL.** `screenshot`, `export_view` and sheets with rendered views need
an OpenGL context. The other tools work without it. Without a context, the
line on standard error says so and those tools return an error that
explains why. Sheets drawn with lines only (vector style) render all the
same. On Linux without a display (a container, an ssh session) the
window-less mode picks the `offscreen` platform by itself; with it, OpenGL
depends on the machine's drivers. For a sure GL:

- **Xvfb**, a virtual display:

      xvfb-run -a -s "-screen 0 1920x1080x24" ingetrazo --server plaza.igz

  or by hand: `Xvfb :99 -screen 0 1920x1080x24 &` and then
  `DISPLAY=:99 QT_QPA_PLATFORM=xcb ingetrazo --server plaza.igz`.
- **On a desktop**: `QT_QPA_PLATFORM=xcb ingetrazo --server …` uses the
  real display without showing the window. You can also open IngeTrazo
  normally, minimise it and start the bridge from the AI tab.
- On Windows and macOS the window-less mode uses the system's display
  without showing the window.

**Slow calls.** A call may hold IngeTrazo for 180 seconds; then the agent
gets `timed out on the UI thread`. Exporting the sheets of a large model
rendered in software (a container with Mesa llvmpipe) can take longer:
set `INGETRAZO_AI_TIMEOUT` (seconds) for IngeTrazo and for the MCP server,
which waits 30 seconds more than the bridge.

### One command for the MCP client

The MCP server can start its own window-less IngeTrazo: there is no need to
have IngeTrazo open first.

    claude mcp add ingetrazo-headless -- ingetrazo --mcp --headless \
        --open /path/House.igz --allow-save --save-format json --allow-shutdown

(On Windows: `ingetrazo-mcp.exe --headless --open …`; from the repository:
`python3 scripts/ingetrazo_mcp.py --headless --open …`.) The server finds a
free port, waits until the document is open and ends its IngeTrazo when the
client goes. If the document does not open, the server ends with the same
code (3) without serving. After a `shutdown`, it ends with 0.

### Runner example

When the script needs the exit code, start IngeTrazo separately and point
the normal MCP server at its port:

    ingetrazo --headless --ai-bridge --open House.igz --allow-save \
        --save-format json --allow-shutdown --port 0 \
        --ready-file /tmp/port &
    PID=$!
    while [ ! -s /tmp/port ]; do
        kill -0 $PID 2>/dev/null || { wait $PID; exit $?; }   # did not open
        sleep 0.2
    done
    INGETRAZO_AI_PORT=$(cat /tmp/port) claude -p \
        "Add a 1×1 m window in the south wall, save and call shutdown" \
        --mcp-config ingetrazo-mcp.json --allowedTools "mcp__ingetrazo__*"
    wait $PID || exit 1                     # 0 only if the agent ended well
    git checkout -b ai/south-window && git add House.igz House.assets
    git commit -m "South window (Claude)" && gh pr create --fill

### Plain JSON format

With **Preferences ▸ General ▸ Save format ▸ Plain JSON** (or
`--save-format json`) the `.igz` is always indented JSON text, whatever its
size, so `git diff` shows what changed. Images (textures, the photo survey)
do not fit in text: they go to a folder beside the document,
`House.assets/`, which has to be versioned with it. An image no longer used
is deleted from that folder on saving; anything else in it is left alone.
It is a format-1 `.igz` with the mark `"layout": "plain-json"`: a document
opened with that mark **keeps being saved as plain JSON** even when the
chosen format is Automatic, so that it does not turn into a ZIP in the
repository; asking for another format by name
(`save_document(format="auto")`) does change it. Plain JSON carries no
picture of the model for the file manager (a PNG that changes on every save
would be noise in every diff). The usual formats (1, 2 and 3) do not change:
**Automatic** is still the default. A very large model in plain JSON takes
more space and opens more slowly than in the automatic format.

## AI assistant (inside the app)

For users who do not use Claude Code: the sidebar's **AI** tab
(Ctrl+Shift+A brings it to the front, even when hidden) is a chat
INSIDE IngeTrazo. Paste your API key — the
provider is detected from the prefix alone, following the IngePresupuestos convention:

| Prefix | Provider | Default model |
|---|---|---|
| `sk-ant-` | Anthropic | claude-sonnet-5 |
| `gsk_` | Groq (free) | llama-3.3-70b-versatile |
| `sk-or-` | OpenRouter | anthropic/claude-sonnet-5 |
| `AIza` | Gemini | gemini-2.5-flash |
| `sk-` | OpenAI | gpt-4o |
| *(empty)* | Local Ollama | qwen2.5-coder:7b |

Type what you want ("draw a 6×4 house with a gable roof") and the
assistant acts through transactional Python recipes — each action is one
undo step, and with vision-capable providers it receives viewport screenshots
to SEE what it built and iterate. The model is editable, and the key is
stored in the local configuration.

### Modelling from a photo

With the **Photo…** button you attach a picture of an object (a fountain, a
piece of furniture, a facade) and the assistant interprets it and recreates it piece by piece,
each piece as a named group, comparing its screenshots against the photo.
Give it the real measurements in the message ("the basin is 4 m in diameter, the
total height 2.30") — a photo carries no dimensions, and whatever the assistant
estimates by eye it states as an assumption so you can correct it. The photo is
rescaled to 1280 px and travels as a JPEG in that message only. It needs a
vision-capable provider (Anthropic, OpenAI, Gemini, OpenRouter).
