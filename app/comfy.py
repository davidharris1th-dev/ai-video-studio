"""ComfyUI HTTP client and in-process job manager.

Talks to a local ComfyUI server (default http://127.0.0.1:8188):
- uploads init images via /upload/image
- queues workflows via /prompt
- polls /history for completion
- downloads output media via /view into the studio's outputs/ folder
"""

from __future__ import annotations

import base64
import io
import mimetypes
import random
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

OUTPUT_DIR = Path(__file__).resolve().parent.parent / "outputs"
UPLOAD_DIR = OUTPUT_DIR / "uploads"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)


@dataclass
class Job:
    id: str
    workflow_id: str
    prompt: str
    status: str = "queued"  # queued | running | done | error
    detail: str = ""
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    files: list[dict] = field(default_factory=list)
    demo: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "workflow_id": self.workflow_id,
            "prompt": self.prompt,
            "status": self.status,
            "detail": self.detail,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "files": self.files,
            "demo": self.demo,
        }


class ComfyClient:
    def __init__(self, base_url: str, timeout: float = 300.0):
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(timeout=timeout)

    def ping(self) -> bool:
        try:
            r = self._client.get(f"{self.base_url}/system_stats", timeout=3.0)
            return r.status_code == 200
        except httpx.HTTPError:
            return False

    def queue_prompt(self, graph: dict[str, Any]) -> str:
        r = self._client.post(f"{self.base_url}/prompt", json={"prompt": graph, "client_id": "ai-video-studio"})
        r.raise_for_status()
        return r.json()["prompt_id"]

    def history(self, prompt_id: str) -> dict | None:
        r = self._client.get(f"{self.base_url}/history/{prompt_id}")
        if r.status_code != 200:
            return None
        return r.json().get(prompt_id)

    def object_info(self, class_type: str | None = None) -> dict:
        url = f"{self.base_url}/object_info"
        if class_type:
            url += f"/{class_type}"
        r = self._client.get(url, timeout=10.0)
        r.raise_for_status()
        return r.json()

    def available_checkpoints(self) -> list[str]:
        try:
            info = self.object_info("CheckpointLoaderSimple")
            return list(info["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"][0])
        except Exception:
            return []

    def upload_image(self, filename: str, data: bytes) -> str:
        content_type = mimetypes.guess_type(filename)[0] or "image/png"
        r = self._client.post(
            f"{self.base_url}/upload/image",
            files={"image": (filename, data, content_type)},
            data={"overwrite": "true", "type": "input"},
        )
        r.raise_for_status()
        payload = r.json()
        name = payload.get("name", filename)
        subfolder = payload.get("subfolder", "")
        return f"{subfolder}/{name}" if subfolder else name

    def download_output(self, filename: str, subfolder: str, dest: Path) -> None:
        r = self._client.get(
            f"{self.base_url}/view",
            params={"filename": filename, "subfolder": subfolder, "type": "output"},
        )
        r.raise_for_status()
        dest.write_bytes(r.content)


def substitute(graph: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """Replace string parameters (e.g. "{{prompt}}") with concrete values.

    ComfyUI node references like ["1", 0] are left untouched.
    """
    out: dict[str, Any] = {}
    for node_id, node in graph.items():
        inputs = {}
        for key, val in node.get("inputs", {}).items():
            if isinstance(val, str) and val in values:
                inputs[key] = values[val]
            else:
                inputs[key] = val
        out[node_id] = {"class_type": node["class_type"], "inputs": inputs}
    return out


class JobManager:
    """Threaded background workers: queue to ComfyUI, poll, download results."""

    def __init__(self, comfy: ComfyClient):
        self.comfy = comfy
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._worker = threading.Thread(target=self._run_loop, daemon=True)
        self._worker.start()

    def create_job(self, workflow_id: str, prompt: str) -> Job:
        job = Job(id=uuid.uuid4().hex[:12], workflow_id=workflow_id, prompt=prompt)
        with self._lock:
            self.jobs[job.id] = job
        return job

    def _run_loop(self) -> None:
        while True:
            with self._lock:
                pending = [j for j in self.jobs.values() if j.status == "queued" and not j.demo]
            for job in pending:
                self._poll_one(job)
            time.sleep(1.0)

    def _poll_one(self, job: Job) -> None:
        # The job stores its comfy prompt_id once queued (kept in detail slot before files exist).
        prompt_id = getattr(job, "comfy_prompt_id", None)
        if prompt_id is None:
            return
        try:
            history = self.comfy.history(prompt_id)
        except httpx.HTTPError as exc:
            job.status = "error"
            job.detail = f"Lost connection to ComfyUI: {exc}"
            return
        if not history:
            job.status = "running"
            return
        status = history.get("status", {})
        if status.get("status_str") == "error":
            messages = status.get("messages", [])
            job.status = "error"
            job.detail = "ComfyUI reported an execution error. Check the ComfyUI console."
            for m in messages:
                if m and m[0] == "execution_error":
                    job.detail = f"{m[1].get('node_type', 'node')}: {m[1].get('exception_message', 'unknown error')}"
                    break
            return
        outputs = history.get("outputs", {})
        files = self._collect_outputs(outputs, job)
        if files:
            job.status = "done"
            job.detail = ""
            job.files = files
            job.finished_at = time.time()

    def _collect_outputs(self, outputs: dict, job: Job) -> list[dict]:
        files: list[dict] = []
        for _node_id, node_out in outputs.items():
            for key, entries in node_out.items():
                if key not in ("images", "videos", "gifs", "animated"):
                    continue
                for entry in entries:
                    if entry.get("type") != "output":
                        continue
                    filename = entry.get("filename", "")
                    subfolder = entry.get("subfolder", "")
                    ext = Path(filename).suffix.lower() or ".mp4"
                    dest = OUTPUT_DIR / f"{job.id}_{len(files)}{ext}"
                    try:
                        self.comfy.download_output(filename, subfolder, dest)
                    except httpx.HTTPError as exc:
                        job.detail = f"Failed to download {filename}: {exc}"
                        continue
                    files.append({
                        "url": f"/api/outputs/{dest.name}",
                        "filename": dest.name,
                        "content_type": mimetypes.guess_type(dest.name)[0] or "video/mp4",
                    })
        return files


def run_generation(
    manager: JobManager,
    workflow: dict,
    params: dict[str, Any],
) -> Job:
    """Queue a workflow on ComfyUI in a background thread; returns the job immediately."""
    job = manager.create_job(workflow["id"], params.get("prompt", ""))

    def _work() -> None:
        graph = substitute(workflow["graph"], params)
        try:
            prompt_id = manager.comfy.queue_prompt(graph)
            job.comfy_prompt_id = prompt_id
            job.status = "running"
        except httpx.HTTPError as exc:
            job.status = "error"
            job.detail = f"Could not reach ComfyUI: {exc}"

    threading.Thread(target=_work, daemon=True).start()
    return job


def run_demo_generation(workflow: dict, params: dict[str, Any]) -> Job:
    """Placeholder renderer so the studio is usable before ComfyUI is installed.

    Renders a short animated clip with PIL: drifting gradient washes, film grain,
    vignette and the prompt caption. Clearly labeled as a demo in the UI.
    """
    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

    job = Job(id=uuid.uuid4().hex[:12], workflow_id=workflow["id"], prompt=params.get("prompt", ""), demo=True)

    frames_n = int(params.get("length", 33))
    width = int(params.get("width", 768))
    height = int(params.get("height", 512))
    fps = int(params.get("fps", 25))
    width, height = min(width, 640), min(height, 360)
    text = params.get("prompt", "demo clip")[:60]

    rng = random.Random(hash(text) & 0xFFFFFFFF)
    h1, h2 = rng.randint(0, 359), rng.randint(0, 359)

    def color(hue: float, l: float = 0.55) -> tuple:
        import colorsys
        r, g, b = colorsys.hls_to_rgb((hue % 360) / 360, l, 0.65)
        return int(r * 255), int(g * 255), int(b * 255)

    images: list[Image.Image] = []
    for i in range(min(frames_n, 33)):
        t = i / max(1, frames_n - 1)
        base = Image.new("RGB", (width, height))
        top = color(h1 + 60 * t, 0.45)
        bottom = color(h2 + 60 * t, 0.25)
        for y in range(height):
            f = y / height
            row = tuple(int(top[c] * (1 - f) + bottom[c] * f) for c in range(3))
            base.paste(row, (0, y, width, y + 1))
        blob = Image.new("RGB", (width, height), (0, 0, 0))
        d = ImageDraw.Draw(blob)
        cx = int(width * (0.25 + 0.5 * (0.5 + 0.5 * __import__("math").sin(6.28 * t))))
        cy = int(height * 0.5 + 40 * __import__("math").cos(6.28 * t))
        r = int(min(width, height) * 0.35)
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=color(h2 + 120, 0.5))
        blob = blob.filter(ImageFilter.GaussianBlur(radius=60))
        base = Image.blend(base, Image.blend(base, blob, 0.35), 0.7)
        base = base.filter(ImageFilter.GaussianBlur(radius=2))
        d = ImageDraw.Draw(base)
        margin = 18
        d.rectangle((margin, height - 44, width - margin, height - 20), fill=(0, 0, 0))
        d.text((margin + 6, height - 40), f"DEMO · {text}", fill=(255, 255, 255))
        base = ImageEnhance.Contrast(base).enhance(1.05)
        images.append(base)

    buf = io.BytesIO()
    first, rest = images[0], images[1:]
    first.save(
        buf,
        format="WEBP",
        save_all=True,
        append_images=rest,
        duration=int(1000 / max(1, min(fps, 25))),
        loop=0,
        quality=80,
        method=4,
    )
    dest = OUTPUT_DIR / f"{job.id}_demo.webp"
    dest.write_bytes(buf.getvalue())
    job.files = [{
        "url": f"/api/outputs/{dest.name}",
        "filename": dest.name,
        "content_type": "image/webp",
    }]
    job.status = "done"
    job.detail = "demo"
    job.finished_at = time.time()
    return job


def save_init_image(data_url: str) -> str:
    """Decode a data URL image and store it under outputs/uploads; returns the stored filename."""
    header, _, b64 = data_url.partition(",")
    if not b64:
        raise ValueError("init_image must be a data URL")
    data = base64.b64decode(b64)
    ext = ".png"
    if "jpeg" in header or "jpg" in header:
        ext = ".jpg"
    elif "webp" in header:
        ext = ".webp"
    name = f"{uuid.uuid4().hex[:12]}{ext}"
    (UPLOAD_DIR / name).write_bytes(data)
    return name
