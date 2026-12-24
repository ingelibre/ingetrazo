#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""IngeTrazo MCP server — connect Claude (Code / Desktop) to the live app.

Stdlib-only stdio MCP server: it discovers every enabled local AI Bridge
and routes each document tool to the explicitly selected document. Enable
the bridge in IngeTrazo's AI side tray or Extensions > AI Bridge (MCP).

Register it with Claude Code:

    claude mcp add ingetrazo -- python3 /path/to/app/scripts/ingetrazo_mcp.py

Tools: list_documents (start here: every other call names its
document_id, #892), run_python (transactional, one undo step per call),
query_model, screenshot (the agent SEES the viewport), undo, redo — and
named tools with a schema, for clients that do not allow code:
get_scene_info, get_object_info, get_takeoff, list_layers,
set_layer_visibility, list_scenes, show_scene, set_camera, select,
render_sheet, export_view, export_video (in the background:
video_status, video_keyframe, video_download, cancel_video),
list_materials, apply_material, simulate_physics, import_file,
export_file, list_extension_actions, run_extension_action; and for automation document_info, open_document, save_document, export_pdf and
shutdown. Every mutation goes through IngeTrazo's command engine — the
hermeticity guard validates the agent's recipes, and Ctrl+Z always works.

**Without a window** — one command for the MCP client, no IngeTrazo to
start first:

    ingetrazo_mcp.py --headless --open Casa.igz [--allow-save]
                     [--save-format json] [--allow-shutdown]
                     [--no_mcp_python]

``--no_mcp_python`` (with or without ``--headless``) takes ``run_python``
away: not listed, refused when called — only the named tools remain.

starts an IngeTrazo of its own with no window (``ingetrazo --headless``)
on a free port, talks to it, and ends it when the client goes. When that
IngeTrazo ends — the agent's ``shutdown``, or an open that failed — this
server ends too, with its exit code (see ``main.EXIT_*``). An IngeTrazo
started by hand without a window (``ingetrazo --server [file.igz]``, the
short form of ``--headless --ai-bridge --open``) is reached like a
windowed one.
"""
from __future__ import annotations

import atexit
import base64
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# A configured PORT deliberately selects one forwarded endpoint. Otherwise
# discover all local windows, regardless of HOST (which only names a tunnel).
_PORT = os.environ.get("INGETRAZO_AI_PORT", "").strip()
PORT = (int(_PORT) or None) if _PORT else None
HOST = os.environ.get("INGETRAZO_AI_HOST", "").strip() or "127.0.0.1"
#: The MCP revisions this server speaks (PR #463): the stdio framing and the
#: tools/* methods used here are the same in all three. A client's own is
#: answered in kind, any other gets the newest.
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
PROTOCOL = PROTOCOLS[0]
DISCOVERY_TIMEOUT = 0.5


def _operation_timeout() -> float:
    """How long to wait for a reply: the bridge's own limit
    (``INGETRAZO_AI_TIMEOUT``, default 180 s — plugins/ai_bridge.py
    ``call_timeout``) plus a margin, so a slow call ends with the bridge's
    "timed out on the UI thread" and not with a bare socket timeout here.
    Kept stdlib-only: this process never imports the Qt plugin."""
    raw = os.environ.get("INGETRAZO_AI_TIMEOUT", "").strip()
    try:
        value = float(raw) if raw else 180.0
    except ValueError:
        value = 180.0
    return (value if value > 0 else 180.0) + 30.0


OPERATION_TIMEOUT = _operation_timeout()

# The recipe book the model needs, from the app's own copy — the SAME text
# the in-app assistant teaches (core/ai_recipes.py explains what its absence
# cost). This process is stdlib-only and starts from four layouts (checkout,
# PyInstaller bundle, AppImage, Flatpak), so the app root goes on the path
# first; if that import ever fails the server still answers, with the short
# reference it can state truthfully.
_APP_ROOT = str(Path(__file__).resolve().parents[1])
sys.path.insert(0, _APP_ROOT)
try:
    from core.ai_discovery import read_endpoints
    try:
        from core.ai_recipes import reference as _reference
        REFERENCE = _reference("call", lang="en")
    except ImportError:                         # pragma: no cover - packaging
        REFERENCE = ("IngeTrazo: Z up, units in METRES. In scope: "
                     "scene, mesh, selection, groups, layers, viewport, "
                     "QVector3D, Mesh, Group, Edge, Face, bim. Recipe book: "
                     "box / revolve / extrude / prism / wall / house.")
finally:
    if sys.path and sys.path[0] == _APP_ROOT:   # leave the process as found
        del sys.path[0]

#: ``--no_mcp_python`` (or ``--no-mcp-python``): no ``run_python`` — the
#: tool is not listed, a call to it is refused, and a window-less IngeTrazo
#: started with ``--headless`` refuses it in its bridge too. Only the named
#: tools with a schema remain.
NO_PYTHON_FLAGS = ("--no_mcp_python", "--no-mcp-python")
PYTHON_ALLOWED = True

_STANCE = (
    "These tools operate on OPEN IngeTrazo documents, live: what you write "
    "appears on the user's screen and enters their undo history. Start "
    "with list_documents and choose a document_id explicitly for every "
    "call. If the document changes or closes, call list_documents again; "
    "a window is never chosen by default.\n")
_EXTENSIONS = (
    "Installed extensions may offer more (renders, 360 tours, libraries): "
    "list_extension_actions says what and how. ")
_AUTOMATION = (
    "Automation: document_info says what is open and what is allowed "
    "(and the new document_id after open_document); save_document saves "
    "(if IngeTrazo allows it); export_pdf exports the sheets; shutdown "
    "ends a window-less IngeTrazo when you are done.")

#: MCP's ``initialize`` hands this to the client before any tool is listed —
#: the stance, with the recipes themselves on ``run_python`` where every
#: client is sure to put them in front of the model.
INSTRUCTIONS = (
    _STANCE + REFERENCE + "\nThen get_scene_info to see what is there, "
    "build with run_python (or with the named tools if your client does "
    "not allow code) and LOOK at the result with screenshot, export_view "
    "or render_sheet. " + _EXTENSIONS + _AUTOMATION)

#: The same without ``run_python`` (``--no_mcp_python``): no recipe book —
#: nothing here could run it.
INSTRUCTIONS_NO_PYTHON = (
    _STANCE + "run_python is disabled on this server (--no_mcp_python): "
    "work with the named tools. Units are METRES, Z up. Start with "
    "get_scene_info to see what is there, change the document with the "
    "named tools and LOOK at the result with screenshot, export_view or "
    "render_sheet. " + _EXTENSIONS + _AUTOMATION)

TOOLS = [
    {
        "name": "list_documents",
        "description": (
            "Discover enabled IngeTrazo windows and their live document IDs, "
            "names, paths, titles, dirty state and revisions. Enable the "
            "AI bridge in each desired window. Rescan after New/Open/close."),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "run_python",
        "description": (
            "Execute Python against the LIVE IngeTrazo document (Z-up, "
            "metres). Returns stdout/stderr. The reference below is "
            "everything you need — read it instead of exploring the API.\n\n"
            + REFERENCE),
        "inputSchema": {
            "type": "object",
            "properties": {"document_id": {"type": "string"},
                           "code": {"type": "string"}},
            "required": ["document_id", "code"],
        },
    },
    {
        "name": "query_model",
        "description": ("Model overview: entity counts, group/component "
                        "names, materials, layers, bounds, selection size."),
        "inputSchema": {
            "type": "object",
            "properties": {"document_id": {"type": "string"}},
            "required": ["document_id"],
        },
    },
    {
        "name": "screenshot",
        "description": ("Render the current viewport and LOOK at it — use "
                        "after building to verify and iterate (a saved "
                        "scene: export_view). Needs OpenGL (an error says "
                        "so when there is none)."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "width": {"type": "integer", "minimum": 64,
                          "maximum": 4096},
                "height": {"type": "integer", "minimum": 64,
                           "maximum": 4096},
                "path": {"type": "string",
                         "description": "absolute .png / .jpg path to "
                                        "keep it"},
                "view": {"type": "string",
                         "enum": ["iso", "top", "bottom", "front", "back",
                                  "left", "right"],
                         "description": "aim the camera for this picture "
                                        "only"},
                "fit": {"type": "boolean",
                        "description": "zoom to the whole model for this "
                                       "picture only"},
            },
        },
    },
    {
        "name": "undo",
        "description": "Undo the last step in IngeTrazo.",
        "inputSchema": {
            "type": "object",
            "properties": {"document_id": {"type": "string"}},
            "required": ["document_id"],
        },
    },
    {
        "name": "redo",
        "description": "Redo the last undone step in IngeTrazo.",
        "inputSchema": {
            "type": "object",
            "properties": {"document_id": {"type": "string"}},
            "required": ["document_id"],
        },
    },
    {
        "name": "document_info",
        "description": ("The open document: its path, whether it has unsaved "
                        "changes, the save format, its sheets and scenes "
                        "(saved views), and whether save_document, "
                        "shutdown and run_python are allowed."),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "open_document",
        "description": ("Open a document (absolute path; .igz, .dae, .skp, "
                        ".dxf, .dwg) in place of the one in front. An error "
                        "if it cannot be opened, and a refusal if the one "
                        "in front has unsaved changes, unless "
                        "discard_changes is true."),
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"},
                           "discard_changes": {"type": "boolean"}},
            "required": ["path"],
        },
    },
    {
        "name": "save_document",
        "description": (
            "Save the open document, to its own path or to `path` (.igz). "
            "`format`: 'json' (plain JSON for version control; images go to "
            "a <name>.assets folder beside it) or 'auto'; default: the one "
            "IngeTrazo was told to use. Only works when the user allowed it "
            "(--allow-save, or the checkbox in the AI tab)."),
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"},
                           "format": {"type": "string",
                                      "enum": ["auto", "json"]}},
        },
    },
    {
        "name": "export_pdf",
        "description": ("Export the document's sheets (all, or the ones "
                        "given by name, title-block number such as L-02, "
                        "or place, 1 = first): format pdf (default) writes "
                        "ONE PDF at `path`; format png writes one PNG per "
                        "sheet, <stem>-<nn>-<sheet>.png beside a .png "
                        "`path` or inside a folder `path`, at `dpi`."),
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"},
                           "sheets": {"type": "array",
                                      "items": {"type": ["string",
                                                         "integer"]}},
                           "format": {"type": "string",
                                      "enum": ["pdf", "png"]},
                           "dpi": {"type": "number",
                                   "description": "png only (default 150)"},
                           "sheet_set": {"type": "string", "description": (
                               "export this sheet set instead (name or id): "
                               "its sheets with Print on, in the set's "
                               "order; page numbers, counts and sheet "
                               "indexes count within the set, {set} prints "
                               "its name")}},
            "required": ["path"],
        },
    },
    {
        "name": "export_view",
        "description": ("Render a scene (saved view, by name — see "
                        "document_info) to a PNG and LOOK at it; kept at "
                        "`path` when given. The user's view (camera, "
                        "layers, style, hidden objects) is put back "
                        "afterwards. Needs OpenGL."),
        "inputSchema": {
            "type": "object",
            "properties": {"view": {"type": "string"},
                           "path": {"type": "string"},
                           "width": {"type": "integer"},
                           "height": {"type": "integer"}},
            "required": ["view"],
        },
    },
    {
        "name": "export_video",
        "description": (
            "START a video of the scenes, as File > Export > Scenes as "
            "Video does: the camera glides from scene to scene (e.g. a "
            "walk-through at eye level: front door, hall, kitchen). Returns "
            "at once with a job_id; the frames render in the BACKGROUND "
            "while IngeTrazo keeps answering. Then poll video_status, look "
            "at video_keyframe while it renders, cancel_video to stop. "
            "`path`: an absolute .mkv file, or a .png path for a PNG "
            "sequence (a folder of that name; `transparent` for no sky or "
            "ground; `overwrite` replaces an earlier sequence). `scenes` "
            "picks the saved views and their order (default: all); "
            "`transition` and `pause` (seconds) override the document's "
            "animation settings for this video only. At most a few videos "
            "at once (1 by default): more are refused. Needs OpenGL."),
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"},
                           "scenes": {"type": "array",
                                      "items": {"type": "string"}},
                           "width": {"type": "integer"},
                           "height": {"type": "integer"},
                           "fps": {"type": "integer",
                                   "enum": [24, 25, 30, 60]},
                           "transition": {"type": "number"},
                           "pause": {"type": "number"},
                           "transparent": {"type": "boolean"},
                           "overwrite": {"type": "boolean"}},
            "required": ["path"],
        },
    },
    {
        "name": "video_status",
        "description": (
            "How far a video from export_video got (job_id), or every "
            "video of this window (none given): state (running, done, "
            "failed, cancelled), frames done of the total, percent, "
            "elapsed and estimated seconds left, the keyframes so far, and "
            "the file's path. Poll it every few seconds, not in a tight "
            "loop."),
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string"}},
        },
    },
    {
        "name": "video_keyframe",
        "description": (
            "LOOK at a video while it renders, without downloading it: "
            "the frame where a scene is reached, small (480 px wide). "
            "`index` as video_status lists the keyframes (0 = the first "
            "scene); the latest when not given."),
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string"},
                           "index": {"type": "integer"}},
            "required": ["job_id"],
        },
    },
    {
        "name": "video_download",
        "description": (
            "Fetch a finished video (state done) over MCP, for a client "
            "that cannot read the IngeTrazo machine's disk (Docker, a "
            "server). Returns base64 `data` of at most `length` bytes "
            "(default 2 MiB, max 8 MiB) from `offset`, plus the file's "
            "`size`, `sha256`, `next_offset` and `eof`: call again with "
            "next_offset until eof, join the chunks, check the sha256. A "
            "PNG sequence is fetched one `frame` at a time (0 = first)."),
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string"},
                           "offset": {"type": "integer"},
                           "length": {"type": "integer"},
                           "frame": {"type": "integer"}},
            "required": ["job_id"],
        },
    },
    {
        "name": "cancel_video",
        "description": (
            "Stop a video from export_video: the half-written file (or the "
            "frames of a PNG sequence) is removed; the keyframes stay."),
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string"}},
            "required": ["job_id"],
        },
    },
    {
        "name": "shutdown",
        "description": (
            "End this IngeTrazo when the work is done (exit code 0). Only "
            "for an IngeTrazo started with --allow-shutdown. Refused with "
            "unsaved changes unless discard_changes is true."),
        "inputSchema": {
            "type": "object",
            "properties": {"discard_changes": {"type": "boolean"}},
        },
    },
]

_STR = {"type": "string"}
_NAMES = {"type": "array", "items": {"type": "string"},
          "description": "group / component names"}
_IDS = {"type": "array", "items": {"type": "string"},
        "description": "group / component ids (get_object_info's id)"}
_POINT = {"type": "array", "items": {"type": "number"},
          "minItems": 3, "maxItems": 3, "description": "[x, y, z] metres"}
#: A sheet tool's guard against a stale read (#1505).
EXPECTED = {"type": "integer",
            "description": ("the document_revision a read gave: the edit "
                            "is refused if the document changed since")}
_SHEET = {"type": ["string", "integer"],
          "description": "the sheet's name, its number in the title block "
                         "(L-02) or its place (1 = first)"}
_UNIT = {"type": "string", "enum": ["m", "cm", "mm", "in", "ft"]}
#: Sheets for a sheet set (#1519), and whether it keeps the order given.
_SHEETS = {"type": "array", "items": _SHEET}
_ORDERED = {"type": "boolean",
            "description": ("true: the set prints in the order given; "
                            "false: in the sheet explorer's order")}

#: Tools with a name and a schema — no code: a client that does not allow
#: run_python works with these (Marco, 19-11). Each one is an order of the
#: bridge (views/bridge_tools.py); what changes the document is one undo
#: step, like run_python.
TOOLS += [
    {
        "name": "get_scene_info",
        "description": ("The document: file, unsaved changes, counts, "
                        "groups, materials, layers with visibility, saved "
                        "scenes, sheets, georeference, bounds, whether it "
                        "can render. Start here."),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_object_info",
        "description": ("One group or component by name or id: bounding "
                        "box, layer, material, children, BIM (IFC) tag."),
        "inputSchema": {"type": "object",
                        "properties": {"name": _STR, "id": _STR}},
    },
    {
        "name": "get_takeoff",
        "description": ("Quantity takeoff (metrado) of the BIM-tagged "
                        "objects as inge-takeoff v1 JSON: IFC GlobalId (the "
                        "one the IFC export writes), class, name, type, "
                        "storey, layer, material, quantities and budget "
                        "measure in SI units (m, m2, m3, kg, und). What "
                        "cannot be measured is absent. \"dirty\": true "
                        "when the model has unsaved changes (the takeoff "
                        "reads it live). Optionally only some IFC classes, "
                        "or only the selection."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "classes": {"type": "array", "items": {"type": "string"},
                            "description": "IFC classes, e.g. IfcWall"},
                "selection_only": {"type": "boolean"},
            },
        },
    },
    {
        "name": "list_layers",
        "description": "The layers: name, visible, locked, folder; the active one.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "set_layer_visibility",
        "description": "Show or hide layers (one undo step).",
        "inputSchema": {
            "type": "object",
            "properties": {"layers": {"type": "array",
                                      "items": {"type": "string"}},
                           "visible": {"type": "boolean"}},
            "required": ["layers", "visible"],
        },
    },
    {
        "name": "list_scenes",
        "description": ("The saved scenes (named views) in the Scenes "
                        "tab's order (index 1 = first), the one shown, and "
                        "the sheets whose frames show each (used_by)."),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "show_scene",
        "description": ("Show a saved scene, as clicking it in the Scenes "
                        "tab: its camera, layers, style, hidden objects."),
        "inputSchema": {"type": "object", "properties": {"name": _STR},
                        "required": ["name"]},
    },
    {
        "name": "set_camera",
        "description": ("Move the camera: a standard view, or eye/target "
                        "(Z up, metres); projection perspective / parallel "
                        "/ two_point; fov in degrees; zoom_extents frames "
                        "the whole model. Returns the camera."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "view": {"type": "string",
                         "enum": ["top", "bottom", "front", "back", "left",
                                  "right", "iso"]},
                "eye": _POINT, "target": _POINT, "up": _POINT,
                "projection": {"type": "string",
                               "enum": ["perspective", "parallel",
                                        "two_point"]},
                "fov": {"type": "number"},
                "zoom_extents": {"type": "boolean"},
            },
        },
    },
    {
        "name": "select",
        "description": ("Select groups / components by names or ids, or "
                        "BIM objects by IFC global_ids (mode replace, add, "
                        "remove, toggle), or clear. global_ids the model "
                        "does not have come back in not_found."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "names": _NAMES, "ids": _IDS,
                "global_ids": {"type": "array", "items": {"type": "string"},
                               "description": "IFC GlobalIds "
                                              "(get_takeoff's global_id)"},
                "clear": {"type": "boolean"},
                "mode": {"type": "string",
                         "enum": ["replace", "add", "remove", "toggle"]},
            },
        },
    },
    {
        "name": "render_sheet",
        "description": ("Render a sheet (lámina) of the composer as a PNG "
                        "and LOOK at it. Views that are GL renders need "
                        "OpenGL."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "sheet": _SHEET,
                "width": {"type": "integer",
                          "description": "pixels across (default 1600)"},
                "dpi": {"type": "number",
                        "description": "instead of width"},
                "path": {"type": "string",
                         "description": "absolute .png path to keep it"},
                "sheet_set": {"type": "string", "description": (
                    "render it as this sheet set prints it: page number, "
                    "count and sheet index within the set")},
            },
            "required": ["sheet"],
        },
    },
    {
        "name": "list_sheets",
        "description": ("Every sheet (lámina) in order: index (1 = first), "
                        "name, title-block number, paper, frames, folder, "
                        "Print flag, and warnings (a frame on a missing "
                        "scene, clipped, at a non-standard scale with a "
                        "suggested one, {placeholders} printed literally). "
                        "Also document_revision for expected_revision."),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_sheet",
        "description": ("One sheet in full: frames (index, uid, view, "
                        "scale, box, where the drawing lands on paper), "
                        "texts, title block rows, warnings. dimensions="
                        "true adds the sheet's dimensions."),
        "inputSchema": {"type": "object",
                        "properties": {"sheet": _SHEET,
                                       "dimensions": {"type": "boolean"}},
                        "required": ["sheet"]},
    },
    {
        "name": "list_sheet_folders",
        "description": ("The sheet explorer's folders, top to bottom: id, "
                        "path, Print flag, and their sheets."),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "create_sheet",
        "description": ("A new sheet (one undo step): empty with one frame "
                        "filling the page, or a copy of `template`; after "
                        "the sheet `after` (into its folder) or last; "
                        "`folder` (path A/B, '' the top) puts it there."),
        "inputSchema": {"type": "object", "properties": {
            "name": _STR, "template": _SHEET, "after": _SHEET,
            "paper": {"type": "string",
                      "enum": ["A0", "A1", "A2", "A3", "A4"]},
            "landscape": {"type": "boolean"}, "frame": {"type": "boolean"},
            "title_block": {"type": "boolean"}, "folder": _STR,
            "expected_revision": EXPECTED},
            "required": ["name"]},
    },
    {
        "name": "update_sheet",
        "description": ("Rename a sheet, change its paper or margin, move "
                        "it to place `index` (1 = first) or into `folder`, "
                        "or switch its Print flag. One undo step."),
        "inputSchema": {"type": "object", "properties": {
            "sheet": _SHEET, "name": _STR,
            "paper": {"type": "string",
                      "enum": ["A0", "A1", "A2", "A3", "A4"]},
            "landscape": {"type": "boolean"},
            "index": {"type": "integer"}, "margin_mm": {"type": "number"},
            "folder": _STR, "print_in_all": {"type": "boolean"},
            "expected_revision": EXPECTED},
            "required": ["sheet"]},
    },
    {
        "name": "delete_sheet",
        "description": ("Delete a sheet (needs confirm=true; a document "
                        "keeps at least one). One undo step."),
        "inputSchema": {"type": "object", "properties": {
            "sheet": _SHEET, "confirm": {"type": "boolean"},
            "expected_revision": EXPECTED},
            "required": ["sheet", "confirm"]},
    },
    {
        "name": "add_frame",
        "description": ("A view frame on a sheet. `view`: a scene's name, "
                        "std:top / std:front / … or __current__. scale 50 "
                        "or '1:50'. Without a box it fills the page inside "
                        "the margins. fit 'content' centres the drawing, "
                        "'view' takes the scene's own framing. `fields`: "
                        "more frame attributes (style, show_title, "
                        "title_text, list_name, hidden, …)."),
        "inputSchema": {"type": "object", "properties": {
            "sheet": _SHEET, "view": _STR,
            "scale": {"type": ["number", "string"]},
            "x_mm": {"type": "number"}, "y_mm": {"type": "number"},
            "w_mm": {"type": "number"}, "h_mm": {"type": "number"},
            "fit": {"type": "string", "enum": ["content", "view"]},
            "fields": {"type": "object"},
            "expected_revision": EXPECTED},
            "required": ["sheet"]},
    },
    {
        "name": "update_frame",
        "description": ("Change a frame (by place, 1 = first, uid or Items "
                        "name): view, scale, box, fit, `fields`."),
        "inputSchema": {"type": "object", "properties": {
            "sheet": _SHEET, "frame": {"type": ["integer", "string"]},
            "view": _STR, "scale": {"type": ["number", "string"]},
            "x_mm": {"type": "number"}, "y_mm": {"type": "number"},
            "w_mm": {"type": "number"}, "h_mm": {"type": "number"},
            "fit": {"type": "string", "enum": ["content", "view"]},
            "fields": {"type": "object"},
            "expected_revision": EXPECTED},
            "required": ["sheet", "frame"]},
    },
    {
        "name": "remove_frame",
        "description": "Remove a frame from a sheet. One undo step.",
        "inputSchema": {"type": "object", "properties": {
            "sheet": _SHEET, "frame": {"type": ["integer", "string"]},
            "expected_revision": EXPECTED},
            "required": ["sheet", "frame"]},
    },
    {
        "name": "fit_frame",
        "description": ("Frame a view: mode 'content' centres it on what "
                        "the view shows, 'view' takes the scene's (or the "
                        "model's) centre."),
        "inputSchema": {"type": "object", "properties": {
            "sheet": _SHEET, "frame": {"type": ["integer", "string"]},
            "mode": {"type": "string", "enum": ["content", "view"]},
            "expected_revision": EXPECTED},
            "required": ["sheet", "frame"]},
    },
    {
        "name": "set_title_block",
        "description": ("Fill the title block of one sheet, or of every "
                        "sheet with sheet='all': fields [[label, value], "
                        "…] (set, added if missing; replace=true makes them "
                        "THE rows). Values may use {placeholders}: "
                        "{proyecto}/{project}, {fecha}/{date}, {escala}, "
                        "{hoja}/{page}, {total}, …"),
        "inputSchema": {"type": "object", "properties": {
            "sheet": _SHEET,
            "fields": {"type": "array", "items": {
                "type": "array", "items": {"type": "string"},
                "minItems": 2, "maxItems": 2}},
            "columns": {"type": "integer"},
            "x_mm": {"type": "number"}, "y_mm": {"type": "number"},
            "w_mm": {"type": "number"}, "h_mm": {"type": "number"},
            "replace": {"type": "boolean"},
            "expected_revision": EXPECTED}},
    },
    {
        "name": "add_text",
        "description": ("A text block on a sheet at x_mm, y_mm; `fields`: "
                        "size_pt, bold, align, w_mm, color, …"),
        "inputSchema": {"type": "object", "properties": {
            "sheet": _SHEET, "text": _STR,
            "x_mm": {"type": "number"}, "y_mm": {"type": "number"},
            "fields": {"type": "object"},
            "expected_revision": EXPECTED},
            "required": ["sheet", "text"]},
    },
    {
        "name": "update_text",
        "description": ("Change a text block (`text` is its place on the "
                        "sheet, 1 = first): `fields` text, x_mm, size_pt, "
                        "…"),
        "inputSchema": {"type": "object", "properties": {
            "sheet": _SHEET, "text": {"type": "integer"},
            "fields": {"type": "object"},
            "expected_revision": EXPECTED},
            "required": ["sheet", "text", "fields"]},
    },
    {
        "name": "create_scene",
        "description": ("A new scene (saved view): a copy of `from_scene`, "
                        "else what the camera shows now; folder, hidden "
                        "layers, target [x, y, z] in metres."),
        "inputSchema": {"type": "object", "properties": {
            "name": _STR, "from_scene": _STR, "folder": _STR,
            "hidden_layers": {"type": "array", "items": _STR}, "target": _POINT,
            "expected_revision": EXPECTED},
            "required": ["name"]},
    },
    {
        "name": "update_scene",
        "description": ("Change a scene. Renaming it renames every frame "
                        "that shows it, so no sheet loses its view."),
        "inputSchema": {"type": "object", "properties": {
            "scene": _STR, "name": _STR, "folder": _STR,
            "hidden_layers": {"type": "array", "items": _STR}, "target": _POINT,
            "expected_revision": EXPECTED},
            "required": ["scene"]},
    },
    {
        "name": "delete_scene",
        "description": ("Delete a scene (needs confirm=true); the reply "
                        "names the sheets whose frames showed it."),
        "inputSchema": {"type": "object", "properties": {
            "scene": _STR, "confirm": {"type": "boolean"},
            "expected_revision": EXPECTED},
            "required": ["scene", "confirm"]},
    },
    {
        "name": "list_sheet_sets",
        "description": ("Sheet sets (plan sets): named, ordered selections "
                        "of sheets for one audience (permit, roofer, "
                        "client…), each with its sheets in its order "
                        "(cover first) and those Print takes. 'All sheets' "
                        "is implicit: what Print all takes."),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_sheet_set",
        "description": "One sheet set by name or id.",
        "inputSchema": {"type": "object", "properties": {"set": _STR},
                        "required": ["set"]},
    },
    {
        "name": "create_sheet_set",
        "description": ("A new sheet set with `sheets`. They print in the "
                        "sheet explorer's order, or in the order given "
                        "with ordered=true; an optional cover sheet "
                        "(printed first) and a description. One undo "
                        "step."),
        "inputSchema": {"type": "object", "properties": {
            "name": _STR, "sheets": _SHEETS, "cover": _SHEET,
            "description": _STR, "ordered": _ORDERED,
            "expected_revision": EXPECTED},
            "required": ["name"]},
    },
    {
        "name": "update_sheet_set",
        "description": ("Rename a set, replace its sheets (`sheets`, in that "
                        "order) or `add` / `remove` some (added ones take "
                        "their place in the explorer's order); set its "
                        "`cover` ('' clears it) or description. Sets follow "
                        "renamed and moved sheets."),
        "inputSchema": {"type": "object", "properties": {
            "set": _STR, "name": _STR, "sheets": _SHEETS, "add": _SHEETS,
            "remove": _SHEETS, "cover": _SHEET, "description": _STR,
            "ordered": _ORDERED, "expected_revision": EXPECTED},
            "required": ["set"]},
    },
    {
        "name": "delete_sheet_set",
        "description": ("Delete a sheet set (needs confirm=true); its sheets "
                        "stay."),
        "inputSchema": {"type": "object", "properties": {
            "set": _STR, "confirm": {"type": "boolean"},
            "expected_revision": EXPECTED},
            "required": ["set", "confirm"]},
    },
    {
        "name": "import_file",
        "description": ("Import a file into the document (one undo step): "
                        ".igz (as a component), .dae, .glb/.gltf, .skp, "
                        ".obj, .stl, .dxf, .dwg. unit for OBJ/STL/DXF, "
                        "make_faces for DXF/DWG."),
        "inputSchema": {
            "type": "object",
            "properties": {"path": _STR, "unit": _UNIT,
                           "make_faces": {"type": "boolean"}},
            "required": ["path"],
        },
    },
    {
        "name": "export_file",
        "description": ("Export the model by the file's extension "
                        "(absolute path): .ifc (BIM-tagged objects), .glb, "
                        ".usdz, .usda, .dae, .stl (unit, default mm), .obj, .dxf (the "
                        "view's lines). layers (.glb only): every node "
                        "names its layer and hidden layers are written "
                        "too, for a viewer that switches them. Sheets: "
                        "export_pdf; pictures: screenshot, export_view, "
                        "render_sheet."),
        "inputSchema": {
            "type": "object",
            "properties": {"path": _STR, "unit": _UNIT,
                           "selection_only": {"type": "boolean"},
                           "layers": {"type": "boolean"}},
            "required": ["path"],
        },
    },
    {
        "name": "list_materials",
        "description": "The document's materials: name, colour, texture, opacity.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "apply_material",
        "description": ("Paint with one of the document's materials: the "
                        "objects named (names / ids) as a whole, or else "
                        "the selection. One undo step."),
        "inputSchema": {
            "type": "object",
            "properties": {"material": _STR, "names": _NAMES, "ids": _IDS},
            "required": ["material"],
        },
    },
    {
        "name": "simulate_physics",
        "description": (
            "Would it stand? Lets whole top-level objects (names / ids, or "
            "else the selection) go under gravity, onto the rest of the "
            "visible model and each other, and says per object how far it "
            "moved (m) and turned (degrees), whether it is standing and at "
            "rest, and its centre at the end; overall at_rest and stable. "
            "Changes NOTHING unless apply is true: then they stay where "
            "they came to rest (drop furniture on a floor, pile a heap), "
            "in one undo step. For staging and a quick look, NOT a "
            "structural calculation: each object is one rigid body, the "
            "convex wrapping of each loose part (an L drawn in one piece is "
            "only rough), and objects "
            "that overlap at the start are pushed apart. Read notes. Needs "
            "the Rust engine."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "names": _NAMES, "ids": _IDS,
                "seconds": {"type": "number", "exclusiveMinimum": 0,
                            "maximum": 30,
                            "description": "simulated time (default 5); it "
                                           "ends sooner once all rest"},
                "ground": {"type": ["number", "null"],
                           "description": "height of a level ground under "
                                          "it all (default 0), null for "
                                          "none"},
                "density": {"type": "number", "exclusiveMinimum": 0,
                            "description": "kg/m3 (default 1000)"},
                "apply": {"type": "boolean",
                          "description": "leave them where they ended "
                                         "(default false)"}},
        },
    },
    {
        "name": "list_extension_actions",
        "description": (
            "What the extensions installed in this window can do for you: "
            "each one's guide (read it first) and its actions with their "
            "arguments. Look here when the user asks for something the "
            "other tools do not do, or names an extension. extension: only "
            "that one, by its key."),
        "inputSchema": {"type": "object", "properties": {"extension": _STR}},
    },
    {
        "name": "run_extension_action",
        "description": (
            "Run an action of an extension, as list_extension_actions "
            "describes it. One that changes the document is one undo step, "
            "rolled back if it fails. If the reply is needs_confirmation, "
            "nothing was done: put that question to the user, and call "
            "again with confirm true only if they agree. If the user already "
            "asked for exactly what the question says, that is their answer."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "extension": _STR, "action": _STR,
                "arguments": {"type": "object",
                              "description": "as the action describes them"},
                "confirm": {"type": "boolean",
                            "description": "the user agreed to what needs_confirmation asked"}},
            "required": ["extension", "action"],
        },
    },
]

#: The tools whose reply is a picture the client is shown.
IMAGE_TOOLS = ("screenshot", "render_sheet", "export_view",
               "video_keyframe")


# Every tool but list_documents names the document it acts on (#892): the
# named tools above get the same document_id the PR's tools carry.
for _tool in TOOLS:
    if _tool["name"] == "list_documents":
        continue
    _schema = _tool["inputSchema"]
    _schema.setdefault("properties", {})["document_id"] = {"type": "string"}
    if "document_id" not in _schema.setdefault("required", []):
        _schema["required"].append("document_id")
del _tool, _schema
_req_id = 0


#: MCP tool annotations (PR #463): looking is safe for a client to
#: auto-approve; running code or opening another document is not. Every
#: other tool changes the document through one undoable step.
_READ_ONLY = ("list_documents", "query_model", "screenshot", "get_scene_info",
              "get_object_info", "get_takeoff", "list_layers", "list_scenes",
              "list_materials", "render_sheet", "document_info",
              "export_view", "export_video", "video_status",
              "video_keyframe", "video_download", "list_sheets", "get_sheet",
              "list_sheet_folders", "list_sheet_sets",
              "get_sheet_set", "list_extension_actions")
# Opening another document, overwriting a file or ending the program can
# lose work a client did not mean to lose (names as merged with #1494).
_DESTRUCTIVE = ("run_python", "open_document", "save_document", "shutdown",
                "delete_sheet", "delete_scene", "delete_sheet_set",
                "run_extension_action")
for _tool in TOOLS:
    _name = _tool["name"]
    _tool["annotations"] = (
        {"readOnlyHint": True, "openWorldHint": False}
        if _name in _READ_ONLY else
        {"readOnlyHint": False, "destructiveHint": _name in _DESTRUCTIVE,
         "openWorldHint": False})


def _bridge(endpoint: dict, tool: str, args: dict,
            document_id: str | None = None,
            timeout: float | None = None) -> dict:
    """Send once on a fresh socket; an uncertain operation is never replayed."""
    global _req_id
    _req_id += 1
    request = {"id": _req_id, "tool": tool, "args": args}
    if endpoint.get("instance_id"):
        request["instance_id"] = endpoint["instance_id"]
    if document_id is not None:
        request["document_id"] = document_id
    if timeout is None:
        timeout = (DISCOVERY_TIMEOUT if tool == "list_documents"
                   else OPERATION_TIMEOUT)
    with socket.create_connection((endpoint["host"], endpoint["port"]),
                                  timeout=timeout) as connection:
        connection.sendall((json.dumps(request) + "\n").encode())
        with connection.makefile("rb") as stream:
            line = stream.readline()
        if not line.endswith(b"\n"):
            raise OSError("bridge closed before replying; operation was not retried")
        reply = json.loads(line)
    if (not isinstance(reply, dict)
            or type(reply.get("id")) is not int
            or reply["id"] != request["id"]):
        raise ValueError("bridge reply has a mismatched request ID")
    if type(reply.get("ok")) is not bool:
        raise ValueError("bridge returned an invalid response")
    if reply["ok"] and not isinstance(reply.get("result"), dict):
        raise ValueError("bridge returned an invalid result")
    return reply


def _documents_of(endpoint: dict,
                  timeout: float | None = None) -> list[tuple[dict, dict]]:
    """The live documents one endpoint reports. Raises OSError / ValueError
    when it does not answer (``socket.timeout`` when it accepted the
    connection but did not reply in time: alive, but busy)."""
    reply = _bridge(endpoint, "list_documents", {}, timeout=timeout)
    if not reply["ok"]:
        return []
    metadata = reply["result"].get("documents")
    if not isinstance(metadata, list):
        return []
    documents = []
    for document in metadata:
        if not isinstance(document, dict):
            continue
        instance_id = document.get("instance_id")
        document_id = document.get("document_id")
        if (not isinstance(instance_id, str) or not instance_id
                or not isinstance(document_id, str)
                or not document_id.startswith(instance_id + ":")
                or document_id == instance_id + ":"
                or (endpoint.get("instance_id") is not None
                    and endpoint["instance_id"] != instance_id)):
            continue
        live_endpoint = dict(endpoint, instance_id=instance_id)
        documents.append((document, live_endpoint))
    return documents


def _surely_gone(endpoint: dict) -> bool:
    """A record whose process certainly no longer exists (same machine,
    same PID namespace): its port may belong to someone else by now."""
    try:
        from core import ai_discovery
        node = endpoint.get("node")
        if node is not None and node != ai_discovery._node():
            return False
        return ("pid_ns" in endpoint
                and endpoint["pid_ns"] == ai_discovery._pid_namespace()
                and ai_discovery._pid_gone(endpoint.get("pid")))
    except Exception:  # noqa: BLE001 — a probe, never a failure
        return False


def _discover(wait_for: str | None = "*",
              unanswered: list | None = None) -> list[tuple[dict, dict]]:
    """Read registry and live metadata anew; stale records are never targets.

    A window that takes the connection but does not answer within
    ``DISCOVERY_TIMEOUT`` is not gone: it is busy — running a long call of
    this agent or of another client, or drawing what one just made. Taking
    it for gone told the agent «Document … is no longer available» and gave
    an empty list while IngeTrazo was only working (#1838). Such a window is
    asked again, waiting as long as an operation may take, when it is the
    one ``wait_for`` names (an instance id, or ``"*"`` for any). A refused
    connection is still taken at once for a window that is gone."""
    endpoints = ([{"host": HOST, "port": PORT}] if PORT is not None
                 else read_endpoints())
    documents = []
    busy = []
    for endpoint in endpoints:
        try:
            documents.extend(_documents_of(endpoint))
        except socket.timeout:
            busy.append(endpoint)
        except (OSError, ValueError):
            continue
    for endpoint in busy:
        if wait_for is None or _surely_gone(endpoint):
            continue
        if wait_for != "*" and endpoint.get("instance_id") not in (
                None, wait_for):
            continue
        try:
            documents.extend(_documents_of(endpoint, OPERATION_TIMEOUT))
        except socket.timeout:
            if unanswered is not None:
                unanswered.append(endpoint)
        except (OSError, ValueError):
            continue
    return documents


def _target(document_id: str) -> dict:
    instance_id = document_id.split(":", 1)[0]
    unanswered: list = []
    for document, endpoint in _discover(wait_for=instance_id,
                                        unanswered=unanswered):
        if document["document_id"] == document_id:
            return endpoint
    if unanswered:
        raise ValueError(
            f"the IngeTrazo window of document {document_id!r} is still busy:"
            f" it took the connection but did not answer in "
            f"{OPERATION_TIMEOUT:g} s (a long call still running, or the "
            "window waiting on something). The document was not closed and "
            "nothing was undone; wait and call list_documents again")
    location = f" at {HOST}:{PORT}" if PORT is not None else ""
    raise ValueError(
        f"Document {document_id!r} is no longer available{location}. "
        "Call list_documents and choose a live document_id. Enable the AI "
        "bridge in the desired IngeTrazo window (AI side tray > Start bridge "
        "or Extensions > AI Bridge (MCP)).")


def _tool_result(text: str, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _tools() -> list[dict]:
    """The tools this server offers: all of them, or all but
    ``run_python`` under ``--no_mcp_python``."""
    if PYTHON_ALLOWED:
        return TOOLS
    return [tool for tool in TOOLS if tool["name"] != "run_python"]


def _call(name: str, args: dict) -> dict:
    if name == "run_python" and not PYTHON_ALLOWED:
        return _tool_result(
            "run_python is disabled on this server (--no_mcp_python). "
            "Use the named tools instead (get_scene_info, set_camera, "
            "apply_material, import_file and the rest).", is_error=True)
    if name not in {tool["name"] for tool in TOOLS}:
        return _tool_result(f"Unknown tool: {name}", is_error=True)
    if not isinstance(args, dict):
        return _tool_result("Tool arguments must be an object.", is_error=True)
    if name == "list_documents":
        return _tool_result(json.dumps(
            {"documents": [document for document, _ in _discover()]},
            indent=2, ensure_ascii=False))
    document_id = args.get("document_id")
    if not isinstance(document_id, str) or not document_id.strip():
        return _tool_result(
            "document_id is required. Call list_documents and choose a live "
            "document explicitly.", is_error=True)
    try:
        endpoint = _target(document_id)
        bridge_args = {key: value for key, value in args.items()
                       if key != "document_id"}
        reply = _bridge(endpoint, name, bridge_args, document_id)
    except (OSError, ValueError) as exc:
        return _tool_result(
            f"Cannot operate on document {document_id!r}: {exc}. "
            "No operation was retried. Call list_documents to rediscover "
            "available documents; enable the AI bridge in the desired "
            "IngeTrazo window if necessary (or start one without a window: "
            "ingetrazo --server [file.igz]).", is_error=True)
    if not reply.get("ok"):
        return _tool_result(str(reply.get("error")), is_error=True)
    result = reply.get("result") or {}
    if name in IMAGE_TOOLS and not isinstance(result.get("data"), str) \
            and result.get("path"):
        # main's named tools (views/bridge_tools.py) write the PNG to a
        # path; the client reads it and shows it inline, as #892 does.
        try:
            with open(result["path"], "rb") as fh:
                result = dict(result, data=base64.b64encode(fh.read()).decode(),
                              mimeType="image/png")
        except OSError as exc:
            return _tool_result(f"{name} unreadable: {exc}", is_error=True)
    if name in IMAGE_TOOLS:
        if (not isinstance(result.get("data"), str)
                or result.get("mimeType") != "image/png"):
            return _tool_result("Bridge returned an invalid screenshot.",
                                is_error=True)
        content = [{"type": "image", "data": result["data"],
                    "mimeType": result["mimeType"]}]
        # main's named renders also say what was drawn (sheet, size, path).
        meta = {k: v for k, v in result.items()
                if k not in ("data", "mimeType")}
        if meta:
            content.append({"type": "text",
                            "text": json.dumps(meta, ensure_ascii=False)})
        return {"content": content}
    if name == "run_python":
        parts = []
        if result.get("stdout"):
            parts.append(result["stdout"].rstrip())
        if result.get("stderr"):
            parts.append("stderr:\n" + result["stderr"].rstrip())
        if result.get("error"):
            parts.append("ROLLED BACK — the document is unchanged: "
                         + str(result["error"]))
        parts.append("(changed: %s)" % result.get("changed"))
        return _tool_result("\n".join(p for p in parts if p),
                            is_error=bool(result.get("error")))
    return _tool_result(json.dumps(result, indent=2, ensure_ascii=False))


def handle(msg: dict) -> dict | None:
    """One JSON-RPC message → the reply dict (None for notifications)."""
    method = msg.get("method")
    msg_id = msg.get("id")
    if method == "initialize":
        asked = (msg.get("params") or {}).get("protocolVersion")
        return {"jsonrpc": "2.0", "id": msg_id, "result": {
            "protocolVersion": (asked if asked in PROTOCOLS
                                else PROTOCOL),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "ingetrazo", "version": "2.0.0"},
            "instructions": (INSTRUCTIONS if PYTHON_ALLOWED
                             else INSTRUCTIONS_NO_PYTHON),
        }}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id,
                "result": {"tools": _tools()}}
    if method == "tools/call":
        params = msg.get("params") or {}
        result = _call(params.get("name", ""),
                       params.get("arguments") or {})
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if msg_id is None:          # notification (initialized, cancelled, ...)
        return None
    return {"jsonrpc": "2.0", "id": msg_id,
            "error": {"code": -32601, "message": f"unknown {method}"}}


# ---- A window-less IngeTrazo of our own (--headless) -------------------------
_child: subprocess.Popen | None = None
#: How long the child may take to open its document and start listening.
READY_TIMEOUT = float(os.environ.get("INGETRAZO_HEADLESS_TIMEOUT", 300))


def _app_command() -> list[str]:
    """How to start IngeTrazo from here: the program beside this one in a
    package (``ingetrazo-mcp.exe`` → ``ingetrazo.exe``; ``ingetrazo --mcp``
    is the program itself), or ``main.py`` from a checkout."""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable)
        if exe.stem.lower() == "ingetrazo-mcp":
            return [str(exe.with_name("ingetrazo" + exe.suffix))]
        return [str(exe)]
    return [sys.executable, str(Path(_APP_ROOT) / "main.py")]


def _start_child(argv: list[str]) -> int:
    """Start ``ingetrazo --headless`` with ``argv`` and wait until its
    bridge listens; the port. If it ends first (its document would not
    open…), so does this server, with its exit code."""
    global _child
    ready = Path(tempfile.mkdtemp(prefix="ingetrazo-mcp-")) / "port"
    cmd = _app_command() + ["--headless", "--ai-bridge", "--port", "0",
                            "--ready-file", str(ready),
                            "--exit-on-stdin-eof"]
    cmd += [a for a in argv if a not in ("--headless", "--ai-bridge",
                                         "--exit-on-stdin-eof")]
    try:
        err_out = sys.stderr.fileno()
    except (AttributeError, OSError, ValueError):
        err_out = subprocess.DEVNULL
    # Our stdout is the MCP channel: nothing of the child's may land there.
    # Its stdin is a pipe we never write — when this process goes, however
    # it goes, the pipe closes and the child ends (--exit-on-stdin-eof).
    _child = subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=err_out, stderr=err_out,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    atexit.register(_stop_child)
    end = time.monotonic() + READY_TIMEOUT
    while time.monotonic() < end:
        if ready.is_file():
            try:
                return int(ready.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        code = _child.poll()
        if code is not None:
            sys.stderr.write(f"ingetrazo-mcp: IngeTrazo ended before it was "
                             f"ready (exit code {code})\n")
            raise SystemExit(code or 1)
        time.sleep(0.1)
    sys.stderr.write("ingetrazo-mcp: IngeTrazo was not ready in time\n")
    _stop_child()
    raise SystemExit(1)


def _stop_child() -> None:
    if _child is None or _child.poll() is not None:
        return
    try:
        _child.stdin.close()               # asks it to end (code 5)
        _child.wait(timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        _child.kill()
        _child.wait()


def _child_ended(wait: float = 0.0) -> int | None:
    """The child's exit code once it has ended (waiting up to ``wait``
    seconds), else None. None too without a child."""
    if _child is None:
        return None
    try:
        return _child.wait(timeout=wait) if wait else _child.poll()
    except subprocess.TimeoutExpired:
        return None


def _utf8_stdio() -> None:
    """MCP's stdio transport is UTF-8 by definition, but Python reads and
    writes pipes in the locale's encoding — cp1252 on Windows: a «Küche»
    in run_python code arrived as «KÃ¼che» and matched nothing."""
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):   # not a text file (tests)
            pass


def main() -> None:
    global PORT, PYTHON_ALLOWED
    _utf8_stdio()
    argv = sys.argv[1:]
    if any(flag in argv for flag in NO_PYTHON_FLAGS):
        # Refused here for any IngeTrazo this server reaches; a headless
        # child gets the flag too (_start_child passes argv on) and
        # refuses it in its own bridge.
        PYTHON_ALLOWED = False
    if "--headless" in argv:
        PORT = _start_child(argv)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        reply = handle(msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()
        if _child is not None:
            shut = (msg.get("method") == "tools/call"
                    and (msg.get("params") or {}).get("name") == "shutdown"
                    and not (reply or {}).get("result", {}).get("isError"))
            code = _child_ended(30.0 if shut else 0.0)
            if code is not None:
                # Its IngeTrazo is gone (the agent's shutdown, a crash):
                # nothing left to serve — end with its code.
                raise SystemExit(code)
    # The client went away: so does our IngeTrazo, and we end with its code.
    if _child is not None:
        _stop_child()
        raise SystemExit(_child.returncode)


if __name__ == "__main__":
    main()
