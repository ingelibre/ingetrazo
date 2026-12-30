# IngeTrazo roadmap

*Last updated: 20 December 2026, after 0.6.6. This is a direction, not a promise: priorities change with what users report, and a release waits when it needs more testing. It is reviewed after every release. Questions and proposals are welcome in [discussion #553](https://github.com/ingelibre/ingetrazo/discussions/553).*

*Thanks to Félix for proposing this roadmap ([#364](https://github.com/ingelibre/ingetrazo/issues/364)).*

**In one line:** IngeTrazo wants to be the free, offline 3D modeller where you **draw like by hand, tag what you drew, and get quantities out** — model → BIM tags → IFC → quantity take-off → budget. IngeTrazo is and will stay free and libre software.

## How IngeTrazo is developed

- **A release every two weeks or so**, each with new features and fixes. Small patch releases only for critical problems.
- **Each release starts from what people ask for:** pull requests, issues, Discussions, emails and comments on videos and social media. Similar requests are grouped, and a plan is written for that version. You can see the result in each release's notes and in the [CHANGELOG](CHANGELOG.md).
- **Written with AI help, checked by tests and by hand:** features are split into small tasks that can be tested on their own. Nothing is merged without the test suite passing (thousands of tests, with both the Rust and the Python engine) and a manual check in the real app, on Linux and on Windows, before each release.
- **Community pull requests** are reviewed and tested the same way; many features of the last releases came from them (see the credits in the CHANGELOG and in Help ▸ About).

## How to help

- **Pick an issue:** issues labelled `good first issue` are small and well described; `help wanted` ones are bigger. Leave a comment before you start, so two people don't do the same work.
- **Pull requests** go to this repository. Every PR needs the test suite green, and changes to the geometry engine or to the `.igz` file format are reviewed by Marco before merging.
- **Niche tools become extensions, not core features.** If something would be used by few people, it belongs in the [extension catalog](https://ingetrazo.com/extensiones), and it can still be installed from inside the app with the Extension Manager. Anyone is free to write their own extensions, free or paid.
- **Bugs:** a short `.igz` file that reproduces the problem is worth more than a long description.
- **Slow models:** share a real model that is slow for you in [ingetrazo-benchmark-models](https://github.com/ingelibre/ingetrazo-benchmark-models) (a link and a checksum, not the file), and say what is slow in it.
- **Support the project:** [ingetrazo.com/apoyar](https://ingetrazo.com/apoyar).

---

## Now — 0.6.6 (released on 18 December)

[Release notes and downloads](https://github.com/ingelibre/ingetrazo/releases/tag/v0.6.6). The main changes:

- **A game engine built in, with physics**, open to extensions: textured moving objects, collisions, sounds, hinges and joints. Two examples in the catalog (tag *Gaming*).
- **Hinges and Interact:** doors, lids and drawers that open with a click, also dynamic components from `.skp` files.
- **Walkthrough with the 3D engineer**, with keyboard or gamepad.
- **Live:** share the model on your local network with one link, with a chat.
- **New Preferences**, by category, with search and changes applied at once.
- **Sheets:** hybrid views, a BIM table, sheet sets and PDFs with links.
- **Openings from `.skp` files** are cut when importing.

What came before, from 0.5.9 to 0.6.5.1: the Rust engine (much faster editing and opening of large models), sheets and dimensions, groups and components, `.skp` export, Render Studio, the AI bridge (MCP) and many community extensions. The [CHANGELOG](CHANGELOG.md) has every detail.

## Next — 0.6.7

Planned for the next release. Everything is measured so it doesn't make the program slower.

**Photos**
- **Camera from photo that measures:** one known length and you can read every other length in the photo.
- **Project the photo onto the faces** of the model, with the perspective corrected.
- **Model from two photos:** mark the same corner in both and get its position in 3D; join points into lines and faces. A magnifier for exact clicks.

**Walkthrough and characters**
- More characters, starting with an **architect**, with realistic proportions.
- **First-person view** in the walkthrough.
- **Walkthrough in a group:** several people walk the same model on a network, each with their own character, and can point at things.
- An optional **game-style gamepad scheme** (left stick walks, right stick looks; [#1975](https://github.com/ingelibre/ingetrazo/discussions/1975)). Today's scheme stays the default.

**The basics first**
- **Performance with large models**: selecting, editing groups and components, several views ([#1800](https://github.com/ingelibre/ingetrazo/discussions/1800)).
- **Snapping on lines inside groups** ([#1960](https://github.com/ingelibre/ingetrazo/discussions/1960)) and the bugs reported since 0.6.6.

**Tools**
- **Trim, extend and fillet lines** in the core.
- **Mirror** with a preview, **Arc** that repeats the last fillet with a double click ([#1793](https://github.com/ingelibre/ingetrazo/discussions/1793)).
- **Axes tool** for the whole model, **Paste** that remembers the grab point, **Make unique** on several components at once, `Parent!Parent!` in dynamic components.
- A **transform gizmo** and a **navigation cube**, both optional.

**Interface**
- Thinner cursors, adjustable axis thickness, fewer handles when scaling, shorter guide dashes, no face-centre points on curved surfaces, menus with Alt + letter, the name of the selected object on screen.
- Extension Manager: **Update all**, and the list no longer jumps to the end.

**Sheet composer**
- Font for labels, rotate and mirror images, filled polylines, clipping masks, image brightness and contrast, and the Dimension tool remembering its style.

**Other**
- A real **portable mode**, `.igz` thumbnails in Linux file managers, a path and minimap for walkthrough videos.

## Then — 0.6.8 and 0.6.9

- **Extensions:** tidier extension toolbars (own toolbars, icon only, close with an X) and a clear message when an extension fails to load.
- **Sheet composer:** keyboard shortcuts and 3D mouse.
- **Chamfer** on several edges at once.
- **Twinmotion / Unreal** (Datasmith) exchange.
- **Interface colours:** selection and highlight colours, font size (0.6.9).
- Probably also: dimensions in the 3D view that can be moved and formatted like in the composer, and custom text fields in the composer.

## 0.7 — the stable version

0.7 will be the **stable, long-term version**, meant for offices that need a version that doesn't change every two weeks.

- **Core and meshes in Rust**, for speed close to the big commercial modellers on very large models. Extensions stay in Python and keep working.
- **Update from inside the app**, without reinstalling.
- **Signed installers** on Windows and macOS, so antivirus software and Smart App Control stop blocking them.
- **Published minimum requirements** (integrated graphics, older processors).

## After 0.7

- A first step towards **tablets** (Android / iPad with a pen).
- A **site to share models, textures and styles**.
- **Walkthroughs in VR**.
- A **symbol library** for the sheet composer.

## Good extension projects

These fit best as extensions, and help with the extension API is always available: **MEP** (electrical, plumbing, HVAC), **roads** fitted to the terrain with crossings, **solar analysis**, **macros**, a **2D plan mode** for BIM, FBX / 3DS import with mesh reduction, CNC toolpaths ([#107](https://github.com/ingelibre/ingetrazo/issues/107)), cut lists ([#309](https://github.com/ingelibre/ingetrazo/issues/309)), stairs ([#506](https://github.com/ingelibre/ingetrazo/issues/506)), national coordinate systems ([#192](https://github.com/ingelibre/ingetrazo/issues/192)).

## Not planned

- **Changing the name:** IngeTrazo belongs to a family of programs (IngeTrazo, IngeCAD, IngePresupuestos).
- **Running Ruby plugins written for other modellers:** it would mean shipping and maintaining a second language and another API. Extensions are written in Python; the most-requested tools become built-in tools or extensions.
- **A B-rep core** (OpenCascade or similar) instead of meshes: the work goes into making the current engine faster and more robust, in Rust.
- **The sheet composer inside the main window:** it stays a separate window.
