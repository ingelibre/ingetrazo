# How `engineer.npz` and `motion.npz` are made

The figure (12 000 triangles, 22 bones) and its motion come from an animated
character made by Marco Sumari Tellez with Meshy (image to 3D, rigging and
animation). `from_glb.py` turns its `.glb` files into the two data files,
run by Blender without a window; nothing is remodelled or retargeted. The
`.glb` files are not in the repository (tens of megabytes).

Clips: `walk`, `run`, `idle`, `sit`, `sitdown`, `standup`, `air`, `climb`, `pole`, `greet`, `plan`.

Only `sitfloor` (sitting on the ground) is motion capture, trial 82_05 of
the CMU database, baked with `bake_motion.py` and `bvh.py`.

`pole` was added with `add_clips.py`, from a .glb of the same character; its
trunk is what is used, the limbs are put on the pole (`engineer.pole_pose`).

`greet` (frames 144–236 of a longer one) and `plan` came the same way, whole.

Then run `tests/test_walkthrough_extension.py`.
