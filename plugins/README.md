# Plugins

This folder is for **third-party plugins** that extend IngeTrazo at runtime.

Drop a Python file or package here, and IngeTrazo will pick it up at startup.

See [../docs/plugins.md](../docs/plugins.md) for the API.

## Included community extensions

IngeTrazo's own bundled plugins are the loose `*.py` files here. A package
folder is a community extension included as its author publishes it; its
author keeps maintaining it and changes go to them as pull requests.

- `render_studio/` — **Render Studio** by moominot, GPL-3.0-or-later,
  <https://github.com/moominot/ingetrazo-render-studio>. Release v0.37.0
  (`render_studio-0.37.0.zip`, SHA-256
  `a238eca2c57a254a2a06eb9bfcb8fb970185c90577a5b187bf303081c21c11ad`),
  with LF line endings and no other change.

A newer copy of one of them in the user's extensions folder runs instead
of the included one (`core/extensions.py`).
