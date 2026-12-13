# Plugins

This folder is for **third-party plugins** that extend IngeTrazo at runtime.

Drop a Python file or package here, and IngeTrazo will pick it up at startup.

See [../docs/plugins.md](../docs/plugins.md) for the API.

## Included community extensions

IngeTrazo's own bundled plugins are the loose `*.py` files here. A package
folder is a community extension included as its author publishes it; its
author keeps maintaining it and changes go to them as pull requests.

- `render_studio/` — **Render Studio** by moominot, GPL-3.0-or-later,
  <https://github.com/moominot/ingetrazo-render-studio>. Release v0.31.0
  (`releases/render_studio-0.31.0.zip` at the tag, SHA-256
  `13ebb66e061e200497d7b9ac2d29400bdcde9452f0ea7165033a063c5bc0aa8f`),
  with LF line endings (the tag's files) and no changes of its own: what was
  offered upstream before (the «Render» name, the palette, the drone photo
  and base map, the lights, the Panel button, the start-up) is part of the
  release.

A newer copy of one of them in the user's extensions folder runs instead
of the included one (`core/extensions.py`).
