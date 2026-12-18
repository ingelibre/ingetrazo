# SPDX-License-Identifier: GPL-3.0-or-later
"""Run INSIDE Blender: join rendered frames into an MP4 (H.264).

    blender -b --factory-startup --python encode_video.py -- encode.json

``encode.json``: ``{"frames": [png, …] (one per frame of the video, all in one folder; a pause repeats a file),
"fps", "width", "height", "output"}``."""
import json
import os
import sys

import bpy


def main():
    with open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8") as fh:
        spec = json.load(fh)
    frames = spec["frames"]
    scene = bpy.context.scene
    editor = scene.sequence_editor_create()
    strips = editor.strips if hasattr(editor, "strips") else editor.sequences       # (Blender 5 renamed them)
    strip = strips.new_image(name="frames", filepath=frames[0], channel=1, frame_start=1)
    for path in frames[1:]:
        strip.elements.append(os.path.basename(path))
    scene.frame_start, scene.frame_end = 1, len(frames)
    render = scene.render
    render.resolution_x, render.resolution_y, render.resolution_percentage = spec["width"], spec["height"], 100
    render.fps, render.fps_base = spec["fps"], 1.0
    settings = render.image_settings
    if hasattr(settings, "media_type"):
        settings.media_type = "VIDEO"
    settings.file_format = "FFMPEG"
    render.ffmpeg.format = "MPEG4"
    render.ffmpeg.codec = "H264"
    render.ffmpeg.constant_rate_factor = "HIGH"
    render.ffmpeg.audio_codec = "NONE"
    scene.view_settings.view_transform = "Standard"        # the frames already have their look: no second tone curve
    render.filepath = spec["output"]
    bpy.ops.render.render(animation=True)
    if not os.path.isfile(spec["output"]):
        raise SystemExit("INGETRAZO error: the video was not written")
    print("INGETRAZO video", spec["output"], flush=True)


try:
    main()
except SystemExit:
    raise
except Exception as exc:  # noqa: BLE001 - a script that fails must end Blender with an error
    import traceback
    traceback.print_exc()
    print("INGETRAZO error", exc, flush=True)
    sys.exit(1)
