# Plugins

This folder is for **third-party plugins** that extend IngeTrazo at runtime.

Drop a Python file or package here, and IngeTrazo will pick it up at startup.

See [../docs/plugins.md](../docs/plugins.md) for the API.

## Included community extensions

IngeTrazo's own bundled plugins are the loose `*.py` files here. A package
folder is a community extension included as its author publishes it; its
author keeps maintaining it and changes go to them as pull requests.

- `render_studio/` — **Render Studio** by moominot, GPL-3.0-or-later,
  <https://github.com/moominot/ingetrazo-render-studio>. Release v0.30.1
  (asset `render_studio-0.30.1.zip`, SHA-256
  `1ae6bfd3505e0d1e556106975c546df9d631e3d0463562731d7501baf172a736`),
  with LF line endings, plus two small changes offered upstream:
  `panel.py` `_shared_copies` passes on the keyword arguments of
  `formats.gltf.save_glb` (`by_object`, `linear_colors`…), and
  `blender/studio_scene.py` `build()` adds the job's `backdrop` (drone
  survey and reference images) with `render_scene.add_backdrop`.

A newer copy of one of them in the user's extensions folder runs instead
of the included one (`core/extensions.py`).
