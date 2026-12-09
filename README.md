# 🎬 AI Video Studio

A free, local, web-based AI video generator — an OpenArt / Higgsfield-style studio
that runs on your own machine using **ComfyUI** and **open-source models**. No
subscriptions, no credits, no cloud. Your prompts and videos never leave your computer.

## What you get

- **Three generation modes** (free open models, all running locally via ComfyUI):
  - **LTX-Video · Text to Video** — fast, great default (2B distilled, runs on ~8 GB VRAM)
  - **Wan 2.1 · Text to Video** — more cinematic motion, strong prompt adherence
  - **Stable Video Diffusion · Image to Video** — animate any photo
- **Studio UI** — prompt box, resolution/length/fps/seed/steps/CFG controls,
  live job progress, and a gallery that remembers past generations
- **Demo mode** — if ComfyUI isn't running, the app still works and renders
  labeled placeholder clips, so you can explore the UI before downloading models
- **Model auto-detection** — scans your ComfyUI models folder and picks the right
  files; tells you exactly which files to download if something is missing

## Quick start

### 1. Install ComfyUI (one time)

Follow https://docs.comfy.org/get_started — the desktop app is easiest.

### 2. Download models (free, from Hugging Face)

| Model | File | Put it in |
|---|---|---|
| LTX-Video (recommended first) | `ltxv-2B-0.9.6-distilled.safetensors` | `ComfyUI/models/checkpoints` |
| Wan 2.1 (cinematic) | `wan2.1_t2v_1.3B_fp16.safetensors` | `ComfyUI/models/diffusion_models` |
| Wan text encoder | `umt5_xxl_fp8_e4m3fn_scaled.safetensors` | `ComfyUI/models/text_encoders` |
| Wan VAE | `wan_2.1_vae.safetensors` | `ComfyUI/models/vae` |
| SVD (image-to-video) | `svd_xt_1_1.safetensors` | `ComfyUI/models/checkpoints` |
| SVD vision encoder | `clip_vision_g.safetensors` | `ComfyUI/models/clip_vision` |

All are free on Hugging Face (`Lightricks/LTX-Video`, `Wan-AI/Wan2.1-T2V-1.3B`,
`stabilityai/stable-video-diffusion-img2vid-xt-1-1`, `Comfy-Org` repos).
You only need the ones for the modes you want to use.

### 3. Start ComfyUI, then start the studio

```bash
# start ComfyUI first (its default port is 8188)

pip install -r requirements.txt
python run.py            # studio at http://127.0.0.1:8000
```

Open http://127.0.0.1:8000, type a prompt, press **Generate**.

## Tips for impressive videos

- **Be a director, not a poet**: describe camera, subject, motion, lighting.
  > "Cinematic drone shot flying over neon-lit Tokyo street at night, rain, reflections, slow dolly forward, film grain"
- **Negative prompt** (already defaulted): `blurry, low quality, distorted, watermark`
- LTX likes 768×512 (landscape) or 512×768 (portrait); keep length 97 frames (~4 s @ 25 fps)
- Wan shines at 832×480; use 30–40 steps and CFG ~6 for best adherence
- For SVD, start from a sharp, well-lit photo; motion bucket 127 is the default "medium"

## Requirements

- Python 3.10+
- ComfyUI running locally (default `http://127.0.0.1:8188`)
- GPU: 8 GB VRAM works with LTX 2B distilled; 12–16 GB comfortable for Wan/SVD
- CPU-only works too, but a single clip can take 30+ minutes

## Project layout

```
aivideostudio/
├── run.py                  # start script
├── requirements.txt
├── app/
│   ├── main.py             # FastAPI backend + JSON API
│   ├── comfy.py            # ComfyUI client, job manager, demo renderer
│   ├── workflows/          # ComfyUI graph templates (LTX / Wan / SVD)
│   └── static/             # studio UI (single page, no build step)
└── outputs/                # your generated videos (uploads/ holds init images)
```

## API quick reference

| Endpoint | What it does |
|---|---|
| `GET /api/status` | ComfyUI status, detected models, workflow list |
| `POST /api/generate` | Queue a generation (returns job id) |
| `GET /api/jobs/{id}` | Job progress/result |
| `GET /api/gallery` | All finished clips on disk |
| `GET /api/outputs/{file}` | Serve a generated clip |

## Troubleshooting

- **"Demo mode" banner**: the studio can't reach ComfyUI at `127.0.0.1:8188`.
  Start ComfyUI (or edit `COMFY_URL_DEFAULT` in `app/main.py`).
- **"needs_setup" response with missing files**: download the listed model files
  into the stated `ComfyUI/models/...` subfolders, then restart ComfyUI.
- **Execution error on LTX**: make sure your ComfyUI is up to date (`git pull`
  or update via the desktop app) — the LTX and video nodes are built into recent versions.
- **OOM (out of memory)**: lower resolution (e.g. 512×320), fewer frames, or
  close other GPU apps.

## Legal / content notes

- Each open model has its own license (LTX: LightX2V license, Wan: Apache-2.0,
  SVD: Stability AI Community License). Check before commercial use.
- Don't generate real people without consent, and respect each model's usage policies.
