# SPDX-License-Identifier: GPL-3.0-or-later
"""The scenes as a video rendered by Blender: the camera glides from one ticked scene to the next, with the times of
IngeTrazo's Camera ▸ Animation (``core.scene_animation``), and Blender renders every frame.

Only the camera moves: the model, the layers, the section, the sun and the look are the FIRST ticked scene's.

1. **Prepare** (the drawing is needed): the model and the look are written once, with the camera of every frame and,
   if the style draws outlines, their picture for each. Then the drawing goes back to how it was.
2. **Render** (in the background): one Blender kept open renders each different frame once; a scene's pause is one
   picture repeated.
3. **Encode**: Blender joins the frames into an MP4 (H.264).

The first frames rendered also tell how long the whole video will take: beyond a few minutes it asks before going on
(``ASK_OVER``). They are frames of the video, so nothing is rendered twice.

The frames stay on disk until the video is made: a cancelled video goes on where it was when asked again with
nothing changed. The planning is plain Python.
"""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
import time
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout

from . import bulk_render, labels_above, output, presets, settings_store, view_camera, wheel_guard
from .i18n import tr

_log = logging.getLogger(__name__)
HERE = Path(__file__).resolve().parent
FPS = (24, 25, 30, 60)
DEFAULT_FPS = 24
ASK_OVER = 300          # seconds still to go beyond which it asks before rendering them all
SAMPLE_FRAMES = 3       # rendered to tell how long it takes: the first (Blender still preparing) is not counted


def available() -> bool:
    """Whether this IngeTrazo has scene transitions (the camera path and its times)."""
    try:
        from core.scene_animation import Pose, video_at, video_frame_count  # noqa: F401
    except ImportError:
        return False
    return True


def timing(scene) -> tuple:
    """(glide, pause) in seconds: the drawing's, as its own «Play» and video use them."""
    anim = scene.animation
    return float(anim.transition), float(anim.pause)


def length(count: int, scene, fps: int) -> tuple:
    """(seconds, frames) of a video of ``count`` scenes."""
    from core.scene_animation import video_frame_count, video_seconds
    glide, pause = timing(scene)
    return video_seconds(count, glide, pause), video_frame_count(count, glide, pause, fps)


def path_of(views, scene, fps: int) -> list:
    """[(pose, index of the scene last reached)] for every frame of the video."""
    from core.scene_animation import Pose, video_at
    glide, pause = timing(scene)
    poses = [Pose.of_view(v) for v in views]
    total = length(len(views), scene, fps)[1]
    return [video_at(poses, glide, pause, i / fps) for i in range(total)]


def cameras_of(base_camera, views, path) -> tuple:
    """(different cameras, the index of each frame's among them): equal frames that follow each other (a pause) are one
    camera, rendered once. ``base_camera``: the 3D view's, copied, never moved."""
    from .host_api import copy_camera
    cameras, order, last = [], [], None
    for pose, reached in path:
        cam = copy_camera(base_camera)
        if getattr(cam, "lock_parts", None):
            cam.lock_parts = type(cam.lock_parts)()          # a locked view would not take the scene's pose
        pose.put_on(cam)
        lens = getattr(views[reached], "lens", None)
        if hasattr(cam, "apply_lens"):
            cam.apply_lens(lens)
        key = json.dumps(view_camera.camera_dict(cam), sort_keys=True, default=str)
        if key != last:
            cameras.append(cam)
            last = key
        order.append(len(cameras) - 1)
    return cameras, order


def has_water(scene, specs) -> bool:
    """Whether some material of the model is water that can move (it has ripples or waves)."""
    from . import materials
    return any(s and s.get("type") == "water" and
               (float(s.get("bump", 0.0)) > 0.0 or float(s.get("waves", 0.5)) > 0.0)
               for s in materials.with_detected(scene, specs).values())


def even(n: int) -> int:
    """H.264 wants even sizes."""
    return max(2, int(n) // 2 * 2)


def duration(seconds: float) -> str:
    """A long time, as it is read: whole minutes, with the hours when there are any."""
    h, m = divmod(max(1, round(seconds / 60)), 60)
    return tr("{h} h {m} min", h=h, m=m) if h else tr("{m} min", m=m)


def free_name(folder: Path, name: str) -> Path:
    """``folder/name``, numbered if that file is there already: a video is never written over another."""
    out, n = folder / name, 1
    while out.exists():
        n += 1
        out = folder / f"{Path(name).stem}-{n}{Path(name).suffix}"
    return out


class VideoRun(QObject):
    """One video: ``start()`` prepares it (with the drawing) and leaves Blender rendering."""

    progress = Signal(int, int, str)       # done, total, what is being done
    finished = Signal(str, str)            # "done" | "cancelled" | "failed", the video's path or the reason
    ask = Signal(str)                      # how long it will take: answer with go_on() or cancel()
    released = Signal()                    # the drawing is no longer needed

    def __init__(self, panel, views, folder, pattern, fps: int, parent=None):
        super().__init__(parent or panel)
        self.panel, self.views = panel, list(views)
        self.folder, self.pattern, self.fps = Path(folder), pattern, int(fps)
        self.proc = None
        self.cancelled = False
        self.preparing = False
        self._over = False
        self._lines: list = []
        self._buffer = ""
        self.rendered_now = 0
        self.reused = 0
        self.outlines = False              # the style draws them: a picture per camera, made with the drawing
        self.measuring = False
        self.waiting = False               # asked, not answered yet
        self._drawn: set = set()
        self._line_seconds: list = []

    # -- prepare (the drawing is in use) ------------------------------------------------------
    def start(self) -> bool:
        from core import render_blender as rb
        panel = self.panel
        found = panel.check_blender()
        if found is None:
            return self._fail(tr("Blender was not found."))
        self.command = found.command
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            return self._fail(tr("The folder could not be made."))
        panel._stop_live()                 # the live Blender and the video's should not run together
        self.root = rb.work_base().parent / "render-studio" / "video"
        self.job_dir, self.frames_dir = self.root / "job", self.root / "frames"
        self._t_start = time.monotonic()
        try:
            self._with_drawing(self._prepare)
        except Exception as exc:  # noqa: BLE001 - say it, never crash the app
            _log.exception("video not prepared")
            return self._fail(tr("Could not prepare the video: {error}", error=exc))
        if self.cancelled:
            return self._end("cancelled", "")
        self._start_render()
        return True

    def _with_drawing(self, work) -> None:
        """``work(base)`` with the drawing and the panel as the video's first scene has them; then they are put back."""
        from core.saved_views import SavedView
        panel = self.panel
        app = panel.app
        base = bulk_render.hold_settings(panel)
        snap = SavedView.capture("render-studio video", app.scene, app.viewport.camera)
        self.preparing = True
        try:
            self._recall(self.views[0])
            panel.apply_settings(bulk_render.scene_settings(base, self.views[0]))
            work(base)
        finally:
            self.preparing = False
            self._recall(snap)
            bulk_render.release_settings(panel, base)

    def _recall(self, view) -> None:
        from core.saved_views import shown_state
        app = self.panel.app
        before = shown_state(app.scene)
        view.apply(app.scene, app.viewport.camera)
        if shown_state(app.scene) != before:
            app.scene.version += 1
        app.viewport.update()

    def _prepare(self, base: dict) -> None:
        from core import render_blender as rb
        panel = self.panel
        self.progress.emit(0, 0, tr("Preparing the model…"))
        QApplication.processEvents()
        app = panel.app
        width, height = panel.output_tab.frame()
        self.width, self.height = even(width), even(height)
        self.engine = panel._render_engine()
        quality = panel.quality.currentIndex()
        self.samples = rb.SAMPLES[self.engine][max(0, min(2, quality))]
        cameras, self.order = cameras_of(app.viewport.camera, self.views, path_of(self.views, app.scene, self.fps))
        stamp = time.strftime("%Y%m%d-%H%M%S")
        look = presets.label(panel.preset.currentData(), "en")
        doc = Path(panel.doc_path()).stem if panel.doc_path() else ""
        self.target = free_name(self.folder, output.file_name(self.pattern, doc, look, stamp, ".mp4", scene="video"))

        shutil.rmtree(self.job_dir, ignore_errors=True)
        self.job_dir.mkdir(parents=True, exist_ok=True)
        out = output.clean({"size": "custom", "height": self.height, "format": "png", "outlines": False})
        from .panel import write_studio_job
        job, script = write_studio_job(
            app.scene, cameras[0], self.job_dir,
            panel.preset.currentData(), panel.slider_values(),
            engine=self.engine, quality=quality, width=self.width, height=self.height, serve=True,
            hdri=panel.hdri_settings(), backdrop=panel.backdrop_settings(), flat=panel.flat_settings(),
            shadows=panel.shadow_settings(), fine=panel.fine_settings(), ground=panel.ground.isChecked(),
            ground_material=panel.ground_material_settings(), ground_look=panel.ground_look_settings(),
            skyline=panel.skyline_settings(), style=panel.style_settings(), lines=None,
            ground_shadow=panel.ground_shadow.isChecked(), materials=panel.material_specs(), output=out,
            doc_path=panel.doc_path(), section_opts=panel.section_tab.settings(),
            viewport=getattr(app, "viewport", None))
        self.job, self.script = job, script

        from . import outlines
        self.cameras = cameras
        self.outlines = bool(outlines.wanted(panel.style_with_cut(settings_store.style(panel.style_settings()))))
        self.requests = []
        for i, cam in enumerate(cameras):
            req = {"camera": view_camera.camera_dict(cam), "width": self.width, "height": self.height,
                   "samples": self.samples, "persistent": True}
            if self.outlines:
                req["lines"] = str(self._lines_path(i))
            self.requests.append(req)
        self.camera_of = list(range(len(cameras)))           # of each request
        water = panel.output_tab.water_motion() and has_water(app.scene, panel.material_specs())
        if water:
            # moving water: no two frames are alike, the pauses' neither; each has its own instant
            self.camera_of = list(self.order)
            self.requests = [dict(self.requests[c], water_time=i / self.fps) for i, c in enumerate(self.order)]
            self.order = list(range(len(self.requests)))
        self.water = bool(water)
        self.quality_name, self.quality = panel.quality.currentText(), quality
        self._keep_frames()
        self.queue = [i for i in range(len(self.requests)) if not self.frame_path(i).is_file()]
        self.reused = len(self.requests) - len(self.queue)
        self.measuring = len(self.queue) > SAMPLE_FRAMES
        if self.measuring:                                   # the first, one from half way and the last go first
            picked = [self.queue[0], self.queue[len(self.queue) // 2], self.queue[-1]]
            self.queue = picked + [i for i in self.queue if i not in picked]
        self._draw_lines(self.queue[:SAMPLE_FRAMES] if self.measuring else self.queue)

    def _lines_path(self, camera: int) -> Path:
        return self.job_dir / f"lines-{camera:05d}.png"

    def _to_draw(self, requests) -> list:
        """The cameras of ``requests`` whose outlines are not drawn yet."""
        if not self.outlines:
            return []
        return sorted({self.camera_of[i] for i in requests} - self._drawn)

    def _draw_lines(self, requests) -> None:
        todo = self._to_draw(requests)
        for n, c in enumerate(todo, 1):
            if self.cancelled:
                return
            self.progress.emit(n, len(todo), tr("Drawing the outlines…"))
            QApplication.processEvents()
            t = time.monotonic()
            path = self.panel.line_layer(self.cameras[c], self.width, self.height, self._lines_path(c), quiet=True)
            self._line_seconds.append(time.monotonic() - t)
            self._drawn.add(c)
            if not path:
                for i, req in enumerate(self.requests):
                    if self.camera_of[i] == c:
                        req.pop("lines", None)

    def needs_drawing(self) -> bool:
        """Whether the drawing will still be read: it must not change meanwhile."""
        return bool(not self._over and self._to_draw(self.queue))

    def _digest(self) -> str:
        """What the frames depend on: the job, the model, the script, and each frame's camera and outlines."""
        h = hashlib.sha256()
        for path in (self.job, self.script, self.job_dir / "model.glb"):
            if path.is_file():
                h.update(path.read_bytes())
        for req in self.requests:                     # (the outlines follow from the job, the model and the camera)
            h.update(json.dumps(req, sort_keys=True).encode("utf-8"))
        return h.hexdigest()

    def _keep_frames(self) -> None:
        """The frames of an earlier try are kept only if nothing they depend on has changed."""
        digest, note = self._digest(), self.frames_dir / "digest.txt"
        if not (note.is_file() and note.read_text(encoding="utf-8") == digest):
            shutil.rmtree(self.frames_dir, ignore_errors=True)
        self.frames_dir.mkdir(parents=True, exist_ok=True)
        note.write_text(digest, encoding="utf-8")

    def frame_path(self, i: int) -> Path:
        return self.frames_dir / f"frame-{i:05d}.png"

    # -- render (in the background) -----------------------------------------------------------
    def _process(self, argv: list) -> QProcess:
        from core import render_blender as rb
        proc = QProcess(self)
        env = QProcessEnvironment()
        for k, v in rb.clean_env().items():
            env.insert(k, v)
        proc.setProcessEnvironment(env)
        proc.setProcessChannelMode(QProcess.MergedChannels)
        self._lines, self._buffer = [], ""
        proc.readyReadStandardOutput.connect(self._read)
        proc.finished.connect(self._process_done)
        proc.errorOccurred.connect(self._process_error)
        self.proc = proc
        proc.start(argv[0], argv[1:])
        return proc

    def _start_render(self) -> None:
        self.current = None
        self._t_mark, self._n_mark = None, 0         # from when and how many the time left is reckoned
        if not self.queue:
            self._encode()
            return
        self.stage = "render"
        self.progress.emit(self.reused, len(self.requests), tr("Blender is preparing the scene…"))
        self._process([*self.command, "-b", "--factory-startup", "--python", str(self.script), "--", str(self.job)])

    def _send(self) -> None:
        if not self.queue:
            self.current = None
            self.proc.write(b'{"quit": true}\n')
            return
        self.current = self.queue.pop(0)
        req = dict(self.requests[self.current], output=str(self.frames_dir / "part.png"))
        self.proc.write((json.dumps(req) + "\n").encode("utf-8"))

    def _read(self) -> None:
        if self.proc is None:
            return
        self._buffer += bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
        *lines, self._buffer = self._buffer.split("\n")
        for line in lines:
            line = line.strip()
            self._lines.append(line)
            del self._lines[:-200]
            if self.stage != "render":
                continue
            if line.startswith("INGETRAZO ready"):
                self._t_mark = time.monotonic()
                if self.measuring:
                    self.progress.emit(self.reused, len(self.requests), self._measuring_text())
                self._send()
            elif line.startswith("INGETRAZO done") and self.current is not None:
                (self.frames_dir / "part.png").replace(self.frame_path(self.current))
                self.rendered_now += 1
                if self.measuring and self._measure():
                    continue
                self.progress.emit(self.reused + self.rendered_now, len(self.requests),
                                   self._measuring_text() if self.measuring else self._remaining())
                self._send()

    def _measuring_text(self) -> str:
        return tr("Measuring how long it will take: frame {i} of {total}…",
                  i=min(self.rendered_now + 1, SAMPLE_FRAMES), total=SAMPLE_FRAMES)

    def _measure(self) -> bool:
        """A sample frame is done. True when it was the last: the estimate comes next, nothing is sent meanwhile."""
        now = time.monotonic()
        if self.rendered_now == 1:
            self._t_warm = now
        if self.rendered_now < SAMPLE_FRAMES:
            return False
        per_frame = (now - self._t_warm) / (SAMPLE_FRAMES - 1)
        self.measuring = False
        self.current = None
        QTimer.singleShot(0, self, lambda: self._estimate(per_frame))
        return True

    def _estimate(self, per_frame: float) -> None:
        if self._over or self.cancelled or self.proc is None:
            return
        per_lines = sum(self._line_seconds) / len(self._line_seconds) if self._line_seconds else 0.0
        rest = per_frame * len(self.queue) + per_lines * len(self._to_draw(self.queue))
        if rest <= ASK_OVER:
            self.go_on()
            return
        self.waiting = True
        self.ask.emit(self.warning(time.monotonic() - self._t_start + rest, rest))

    def warning(self, total: float, rest: float) -> str:
        """What is asked before a long video: how long, what of, and what would make it quicker."""
        engine = "Cycles" if self.engine == "cycles" else "EEVEE"
        ways = [tr("a smaller size")]
        if self.engine == "cycles":
            ways.append(tr("the EEVEE engine"))
        if self.quality > 0:
            ways.append(tr("a lower quality"))
        if self.water:
            ways.append(tr("no water movement"))
        if self.fps > DEFAULT_FPS:
            ways.append(tr("fewer frames per second"))
        return "\n\n".join([
            tr("The video will take about {total} in all, {rest} of it still to come.",
               total=duration(total), rest=duration(rest)),
            tr("{frames} frames to render at {width} × {height}, {engine}, quality: {quality}.",
               frames=len(self.requests) - self.reused, width=self.width, height=self.height, engine=engine,
               quality=self.quality_name),
            tr("Quicker with: {ways}.", ways=", ".join(ways)),
            tr("If you cancel, the frames already rendered are kept and used again if nothing is changed.")])

    def go_on(self) -> None:
        """Render the rest (drawing first the outlines still missing)."""
        if self._over or self.proc is None:
            return
        self.waiting = False
        if self.needs_drawing():
            try:
                self._with_drawing(lambda _base: self._draw_lines(self.queue))
            except Exception as exc:  # noqa: BLE001 - say it, never crash the app
                _log.exception("outlines of the video not drawn")
                proc = self.proc
                self._end("failed", tr("Could not prepare the video: {error}", error=exc))
                proc.kill()
                return
        if self.cancelled:
            self.proc.kill()
            return
        self.released.emit()
        self._t_mark, self._n_mark = time.monotonic(), self.rendered_now
        self.progress.emit(self.reused + self.rendered_now, len(self.requests), self._remaining())
        self._send()

    def _remaining(self) -> str:
        text = tr("Rendering frame {i} of {total}", i=self.reused + self.rendered_now, total=len(self.requests))
        left = len(self.requests) - self.reused - self.rendered_now
        done = self.rendered_now - self._n_mark
        if self._t_mark is None or done <= 0 or not left:
            return text
        seconds = (time.monotonic() - self._t_mark) / done * left
        return text + " · " + tr("about {time} left", time=self.panel._fmt_elapsed(seconds))

    def _encode(self) -> None:
        self.stage = "encode"
        self.progress.emit(len(self.requests), len(self.requests), tr("Making the video…"))
        self.part = self.root / "video-part.mp4"
        self.part.unlink(missing_ok=True)
        spec = self.root / "encode.json"
        spec.write_text(json.dumps({"frames": [str(self.frame_path(i)) for i in self.order], "fps": self.fps,
                                    "width": self.width, "height": self.height, "output": str(self.part)}),
                        encoding="utf-8")
        script = self.root / "encode_video.py"
        shutil.copyfile(HERE / "blender" / "encode_video.py", script)
        self._process([*self.command, "-b", "--factory-startup", "--python", str(script), "--", str(spec)])

    def _process_error(self, error) -> None:
        if error == QProcess.FailedToStart and not self._over:
            self._end("failed", tr("Blender could not be started."))

    def _process_done(self, code, _status) -> None:
        if self._over or self.proc is None:
            return
        self._read()
        self.proc = None
        tail = "\n".join(l for l in self._lines if "Error" in l or "INGETRAZO" in l)[-600:]
        if self.cancelled:
            self._end("cancelled", "")
        elif self.stage == "render":
            if code != 0 or self.queue or self.current is not None:
                self._end("failed", tr("The render failed (code {code}).\n{tail}", code=code, tail=tail))
            else:
                self._encode()
        elif code != 0 or not self.part.is_file():
            self._end("failed", tr("The video could not be made (code {code}).\n{tail}", code=code, tail=tail))
        else:
            try:
                shutil.move(str(self.part), str(self.target))
            except OSError as exc:
                self._end("failed", str(exc))
                return
            shutil.rmtree(self.frames_dir, ignore_errors=True)
            self._end("done", str(self.target))

    # -- the end ---------------------------------------------------------------------------------
    def cancel(self) -> None:
        self.cancelled = True
        if self.proc is not None and not self.preparing:     # (drawing: it stops itself, then Blender)
            self.proc.kill()

    def _fail(self, why: str) -> bool:
        self._end("failed", why)
        return False

    def _end(self, how: str, what: str) -> bool:
        if not self._over:
            self._over = True
            self.finished.emit(how, what)
        return how == "done"


class VideoDialog(QDialog):
    """What the video is doing, a bar, Cancel. What to render and where are the Output tab's."""

    def __init__(self, panel, parent=None):
        super().__init__(parent or panel)
        self.panel = panel
        self.run = None
        self.setWindowTitle(tr("Render Studio — video"))
        self.resize(460, 150)
        lay = QVBoxLayout(self)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.bar = QProgressBar()
        lay.addWidget(self.bar)
        row = QHBoxLayout()
        row.addStretch(1)
        self.go_btn = QPushButton("Continue")
        self.go_btn.setAutoDefault(False)
        self.go_btn.clicked.connect(self._go_on)
        self.go_btn.hide()
        row.addWidget(self.go_btn)
        self.close_btn = QPushButton("Close")
        self.close_btn.setAutoDefault(False)
        self.close_btn.clicked.connect(self._close_or_cancel)
        row.addWidget(self.close_btn)
        lay.addLayout(row)
        labels_above.apply(self)
        wheel_guard.watch(self)

    def start(self, views, folder, pattern, fps) -> bool:
        if self.run is not None:
            self.show()
            self.raise_()
            return False
        run = self.run = VideoRun(self.panel, views, folder, pattern, fps, self)
        run.progress.connect(self._progress)
        run.finished.connect(self._finished)
        run.ask.connect(self._ask)
        run.released.connect(lambda: self._show_as(Qt.NonModal) if self.isVisible() else None)
        self.go_btn.hide()
        self.bar.setRange(0, 0)
        self.close_btn.setText(tr("Cancel"))
        self.status.setText(tr("Starting…"))
        self._show_as(Qt.ApplicationModal)          # the drawing is being read: not to be changed meanwhile
        QTimer.singleShot(0, self, lambda: self._begin(run))
        return True

    def _begin(self, run) -> None:
        if self.run is not run or run.cancelled:
            return
        run.start()
        if not run.needs_drawing():                 # else it stays: the rest of the outlines come after the samples
            self._show_as(Qt.NonModal)              # Blender goes on by itself: work on

    def _show_as(self, modality) -> None:
        if self.windowModality() != modality:
            self.hide()                             # (Qt takes a change of modality at the next show)
            self.setWindowModality(modality)
        self.show()
        self.raise_()

    def _ask(self, message: str) -> None:
        """How long it will take, to go on or not: the window comes back if it was hidden."""
        self.status.setText(message)
        self.go_btn.show()
        lay = self.layout()                          # (adjustSize() cuts wrapped text short)
        self.resize(self.width(), max(self.height(), lay.totalHeightForWidth(self.width())))
        self.show()
        self.raise_()
        self.activateWindow()

    def _go_on(self) -> None:
        self.go_btn.hide()
        if self.run is not None:
            self.run.go_on()

    def running(self) -> bool:
        return self.run is not None

    def _progress(self, done: int, total: int, what: str) -> None:
        self.bar.setRange(0, total)                  # 0 of 0: a moving bar
        self.bar.setValue(done)
        self.status.setText(what)

    def _finished(self, how: str, what: str) -> None:
        run, self.run = self.run, None
        self.go_btn.hide()
        if self.windowModality() != Qt.NonModal:
            self._show_as(Qt.NonModal)
        self.close_btn.setText(tr("Close"))
        if how == "done":
            text = tr("Saved: {path}", path=what)
            self.bar.setRange(0, 1)
            self.bar.setValue(1)
        elif how == "cancelled":
            text = tr("Cancelled. The frames already rendered are kept: ask for the video again to go on.")
        else:
            text = what
        if self.bar.maximum() == 0:
            self.bar.setRange(0, 1)
        self.status.setText(text)
        self.panel._set_status(text)
        if run is not None:
            run.deleteLater()

    def _close_or_cancel(self) -> None:
        if self.run is None:
            self.close()
            return
        run = self.run
        run.cancel()
        if run.proc is None and not run.preparing:   # not started yet (preparing ends itself)
            run._end("cancelled", "")

    def reject(self) -> None:                        # Esc and the window's ✕: the video goes on, hidden
        run = self.run
        if run is not None and not run.preparing and (run.waiting or run.needs_drawing()):
            self._close_or_cancel()     # unanswered, or the drawing still needed: hidden, it could be changed under it
        self.hide()
