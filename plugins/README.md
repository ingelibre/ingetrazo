# Plugins

This folder is for **third-party plugins** that extend IngeTrazo at runtime.

Drop a Python file or package here, and IngeTrazo will pick it up at startup.

See [../docs/plugins.md](../docs/plugins.md) for the API.

## Included community extensions

IngeTrazo's own bundled plugins are the loose `*.py` files here. A package
folder is a community extension included as its author publishes it; its
author keeps maintaining it and changes go to them as pull requests.

- `render_studio/` — **Render Studio** by moominot, GPL-3.0-or-later,
  <https://github.com/moominot/ingetrazo-render-studio>. Release v0.30.2
  (`releases/render_studio-0.30.2.zip` at the tag, SHA-256
  `daaa05f209f2ff87f12ae305c12a67ca3a9e660d871ff54ec9e861dbcd7338e1`),
  with LF line endings (the tag's files), plus small changes offered
  upstream (since 0.30.2 its `panel.py` `_shared_copies` passes on the
  keyword arguments of `formats.gltf.save_glb` itself):
  `blender/studio_scene.py` `build()` adds the job's `backdrop` (drone
  survey and reference images) with `render_scene.add_backdrop`.
  Also offered upstream (0.6.5, «Render»): `i18n.show_name_as`/`named`,
  so the program that includes it may show it by a name of its own
  (`app.display_name`: IngeTrazo shows it as «Render», the credits keep
  Render Studio); its cards and buttons painted from the app's palette
  (`widgets.py`, `preview.py`, two buttons of `lights_panel.py` and
  `material_editor.py`) instead of tints of the accent; and `_expose`
  calls `render_scene.tune_backdrop` so the photo shows in its own
  colours under its look and automatic exposure; `panel.py` keeps its
  own ground under the drone photo and the base map (as `write_job`
  does); and `lights.py` `_lights_of` composes the matrices only down to
  a group that holds a light (it ran after every edit); and the preview window's «Panel»
  button (`preview.py` `_uncover`) no longer minimises it when there is no
  room beside the panel (on Windows an owned window minimises to a bare
  title bar): it goes as narrow as it can at the screen's edge, and
  `panel.py` `bring_back` shows a minimised preview window again.

A newer copy of one of them in the user's extensions folder runs instead
of the included one (`core/extensions.py`).
