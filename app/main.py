"""AI Video Studio backend.

Serves the web UI and a small JSON API that:
- lists workflow templates and ComfyUI status (models found on disk)
- queues generations on local ComfyUI (or a built-in demo renderer)
- tracks job progress and serves finished videos from outputs/
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .comfy import (
    ComfyClient,
    JobManager,
    OUTPUT_DIR,
    run_demo_generation,
    run_generation,
    save_init_image,
)

WORKFLOW_DIR = Path(__file__).resolve().parent / "workflows"
STATIC_DIR = Path(__file__).resolve().parent / "static"
COMFY_URL_DEFAULT = "http://127.0.0.1:8188"

app = FastAPI(title="AI Video Studio")
comfy = ComfyClient(COMFY_URL_DEFAULT)
manager = JobManager(comfy)


def load_workflows() -> list[dict]:
    workflows = []
    for path in sorted(WORKFLOW_DIR.glob("*.json")):
        data = json.loads(path.read_text())
        workflows.append(data)
    return workflows


def get_workflow(workflow_id: str) -> dict:
    for wf in load_workflows():
        if wf["id"] == workflow_id:
            return wf
    raise HTTPException(status_code=404, detail=f"Unknown workflow '{workflow_id}'")


class GenerateRequest(BaseModel):
    workflow_id: str
    prompt: str = ""
    negative_prompt: str = "blurry, low quality, distorted, watermark"
    width: int = Field(default=768, ge=256, le=1920)
    height: int = Field(default=512, ge=256, le=1920)
    frames: int = Field(default=97, ge=9, le=257)
    fps: int = Field(default=25, ge=8, le=60)
    steps: int = Field(default=20, ge=4, le=60)
    cfg: float = Field(default=3.0, ge=1.0, le=15.0)
    seed: int | None = None
    ckpt_name: str | None = None
    unet_name: str | None = None
    clip_name: str | None = None
    vae_name: str | None = None
    clip_vision_name: str | None = None
    init_image: str | None = None  # data URL for image-to-video


def snap(value: int, multiple: int, lo: int) -> int:
    return max(lo, int(round(value / multiple)) * multiple)


@app.get("/api/status")
def status() -> dict:
    online = comfy.ping()
    checkpoints: list[str] = []
    unets: list[str] = []
    clips: list[str] = []
    vaes: list[str] = []
    clip_visions: list[str] = []

    def names(node: str, key: str, bucket: list[str]) -> None:
        try:
            info = comfy.object_info(node)
            bucket.extend(info[node]["input"]["required"][key][0])
        except Exception:
            pass

    if online:
        names("CheckpointLoaderSimple", "ckpt_name", checkpoints)
        names("UNETLoader", "unet_name", unets)
        names("CLIPLoader", "clip_name", clips)
        names("VAELoader", "vae_name", vaes)
        names("CLIPVisionLoader", "clip_name", clip_visions)

    workflows = load_workflows()
    return {
        "comfy_online": online,
        "comfy_url": COMFY_URL_DEFAULT,
        "models": {
            "checkpoints": checkpoints,
            "unets": unets,
            "clips": clips,
            "vaes": vaes,
            "clip_visions": clip_visions,
        },
        "workflows": [
            {
                "id": wf["id"],
                "name": wf["name"],
                "description": wf["description"],
                "kind": wf["kind"],
                "checkpoint_hint": wf.get("checkpoint_hint", ""),
            }
            for wf in workflows
        ],
    }


@app.post("/api/generate")
def generate(req: GenerateRequest) -> dict:
    workflow = get_workflow(req.workflow_id)
    params: dict[str, Any] = {
        "prompt": req.prompt.strip(),
        "negative_prompt": req.negative_prompt.strip(),
        "width": snap(req.width, 32, 256),
        "height": snap(req.height, 32, 256),
        "fps": req.fps,
        "steps": req.steps,
        "cfg": req.cfg,
        "seed": req.seed if req.seed is not None else random.randint(0, 2**48),
    }

    # LTX and Wan both use 8n+1 frame counts; SVD takes any frame count.
    if "ltx" in workflow["id"]:
        params["length"] = snap(req.frames, 8, 9) + 1
    elif "wan" in workflow["id"]:
        params["length"] = snap(req.frames, 4, 9)
    else:
        params["length"] = req.frames

    if workflow["kind"] == "image_to_video":
        if not req.init_image:
            raise HTTPException(status_code=400, detail="This workflow needs an image. Upload one first.")
        stored = save_init_image(req.init_image)
        params["init_image"] = stored

    online = comfy.ping()
    if not online:
        job = run_demo_generation(workflow, params)
        with manager._lock:
            manager.jobs[job.id] = job
        return {"job": job.to_dict(), "needs_setup": False, "demo": True}

    missing = _resolve_model_placeholders(workflow["id"], params)
    if missing:
        return {
            "job": None,
            "needs_setup": True,
            "missing": missing,
            "message": "Not all model files were found in your ComfyUI folder. Download the files listed in 'missing'.",
        }

    job = run_generation(manager, workflow, params)
    return {"job": job.to_dict(), "needs_setup": False, "demo": False}


def _resolve_model_placeholders(workflow_id: str, params: dict[str, Any]) -> dict[str, str]:
    """Auto-pick model files that exist in ComfyUI; report what still needs downloading."""
    models = status()["models"]
    missing: dict[str, str] = {}

    def pick(bucket: list[str], *needles: str) -> str | None:
        if not bucket:
            return None
        for n in needles:
            for item in bucket:
                if n.lower() in item.lower():
                    return item
        return bucket[0] if needles else None

    if "ckpt_name" not in params:
        needles = ("svd",) if "svd" in workflow_id else ("ltxv", "ltx")
        got = pick(models["checkpoints"], *needles)
        if got:
            params["ckpt_name"] = got
        else:
            missing["ckpt_name"] = "ltxv-2B-0.9.6-distilled or svd_xt_1_1 checkpoint (ComfyUI/models/checkpoints)"

    if "unet_name" not in params and "wan" in workflow_id:
        got = pick(models["unets"], "wan", "t2v")
        if got:
            params["unet_name"] = got
        else:
            missing["unet_name"] = "wan2.1_t2v_1.3B_fp16 (ComfyUI/models/diffusion_models)"

    if "clip_name" not in params and "wan" in workflow_id:
        got = pick(models["clips"], "umt5")
        if got:
            params["clip_name"] = got
        else:
            missing["clip_name"] = "umt5_xxl_fp8_e4m3fn_scaled (ComfyUI/models/text_encoders)"

    if "vae_name" not in params and "wan" in workflow_id:
        got = pick(models["vaes"], "wan")
        if got:
            params["vae_name"] = got
        else:
            missing["vae_name"] = "wan_2.1_vae (ComfyUI/models/vae)"

    if "clip_vision_name" not in params and "svd" in workflow_id:
        got = pick(models["clip_visions"], "clip_vision_g")
        if got:
            params["clip_vision_name"] = got
        else:
            missing["clip_vision_name"] = "clip_vision_g (ComfyUI/models/clip_vision)"

    return missing


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    with manager._lock:
        job = manager.jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Unknown job")
        return job.to_dict()


@app.get("/api/jobs")
def recent_jobs() -> list[dict]:
    with manager._lock:
        jobs = sorted(manager.jobs.values(), key=lambda j: j.created_at, reverse=True)[:30]
        return [j.to_dict() for j in jobs]


@app.get("/api/gallery")
def gallery() -> list[dict]:
    """Finished outputs from disk, newest first (includes past sessions)."""
    files = []
    for path in sorted(OUTPUT_DIR.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True):
        if not path.is_file() or path.suffix.lower() not in (".mp4", ".webp", ".webm", ".gif"):
            continue
        files.append({
            "filename": path.name,
            "url": f"/api/outputs/{path.name}",
            "content_type": "image/webp" if path.suffix == ".webp" else "video/mp4",
            "size": path.stat().st_size,
            "created_at": path.stat().st_mtime,
        })
    return files


@app.get("/api/outputs/{filename}")
def outputs(filename: str) -> FileResponse:
    # serve from OUTPUT_DIR or the uploads subfolder; no path traversal
    safe = Path(filename).name
    candidate = OUTPUT_DIR / safe
    if not candidate.is_file():
        candidate = OUTPUT_DIR / "uploads" / safe
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(candidate)


app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
