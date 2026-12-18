# Plugins

This folder is for **third-party plugins** that extend IngeTrazo at runtime.

Drop a Python file or package here, and IngeTrazo will pick it up at startup.

See [../docs/plugins.md](../docs/plugins.md) for the API.

## Included community extensions

IngeTrazo's own bundled plugins are the loose `*.py` files here. A package
folder is a community extension included as its author publishes it; its
author keeps maintaining it and changes go to them as pull requests.

- `render_studio/` — **Render Studio** by moominot, GPL-3.0-or-later,
  <https://github.com/moominot/ingetrazo-render-studio>. Release v0.36.1
  (`render_studio-0.36.1.zip`, SHA-256
  `d97553c7a1813a0d443aaaaa505032575d200e1f3d0fc7c403b1eaf4281c89a2`),
  with LF line endings and no other change: the two fixes IngeTrazo made to
  the 0.35.0 copy are now in the release itself.

A newer copy of one of them in the user's extensions folder runs instead
of the included one (`core/extensions.py`).
