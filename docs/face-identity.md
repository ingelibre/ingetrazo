# Persistent face identity

`Scene.ensure_uid(face)` assigns a UUID string to a live `core.mesh.Face`
only when requested. Repeated calls return the same string.
`Scene.find_by_uid(uid)` returns the live face or `None` after deletion.
Lookup includes nested and hidden groups and the current editing context.
It does not cache object references, so deletion and undo cannot leave stale
lookup entries. A lookup skips deferred meshes whose identity table does
not contain the requested value.

```python
uid = scene.ensure_uid(face)
# Later, after editing or reopening the document:
face = scene.find_by_uid(uid)
if face is not None:
    scene.selection = {face}
```

This implements the face stage of issue #2033. Edges and saved-view hidden
face lists are follow-up work. This API currently accepts faces only; group
and component placement IDs continue to use their existing `Group.uid` API.

## Editing rules

- Moving, rotating, scaling, repainting and reversing a face keep its ID.
- When an extrusion consumes its base, the cap continues its identity.
  A push that retains the base leaves the identity on the base.
- When a face is replaced by several pieces, its largest surviving piece
  by net area keeps the ID. Ties follow the operation's output order.
- A merge keeps the largest contributor's ID (or no ID if that contributor
  was anonymous). Other contributors' IDs stop resolving. Duplicate-face
  cleanup keeps the survivor's ID, or inherits the removed duplicate's if
  the survivor was anonymous.
- Loose-geometry copies, paste and arrays start without IDs. Classic group
  copies also start without face IDs. Make Unique starts an independent
  definition without inheriting the shared definition's face IDs.
- Grouping and exploding carry IDs. Exploding a component with another live
  placement leaves the ID on the shared definition and creates anonymous
  loose faces, avoiding two independent faces with the same ID.
- Mesh snapshots preserve IDs for undo/redo, including deletion and splits.

Component instances share a mesh, and therefore share its face IDs. An
extension referencing a particular placement must store both the placement's
`Group.uid` and the face ID. Opening a component for editing carries the IDs
into the temporary world-coordinate mesh and back into its definition.

## Storage and cost

Each face has a nullable `uid` slot (one additional object pointer). No UUID
string or registry entry is allocated for anonymous faces. IDs are separate
from `Face.attrs`, so paint sharing is unaffected.

The optional `face_uids` field on a mesh block is a sparse list of
`[face_index, uid]` pairs. It is the same for plain JSON, zipped JSON and
format-3 binary geometry. It is omitted entirely when unused; the existing
IGZ format version and geometry blobs are unchanged. Older readers ignore
this optional field. Identity tables survive saving deferred meshes without
materializing their geometry. Invalid entries are ignored on load.

Lookup is a linear search over live meshes/faces, with no index maintenance
on ordinary modeling operations. This favors an opt-in extension API over
adding a registry update to every mesh mutation.
