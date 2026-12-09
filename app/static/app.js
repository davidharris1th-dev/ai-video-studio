/* AI Video Studio - frontend logic (vanilla JS, no build step) */

const state = {
  workflows: [],
  selected: null,
  demoMode: false,
  comfyOnline: false,
  imageDataUrl: null,
  activeJobId: null,
};

const $ = (id) => document.getElementById(id);

/* ---------------- boot ---------------- */

document.addEventListener("DOMContentLoaded", () => {
  bindEvents();
  refreshStatus();
  refreshGallery();
  setInterval(pollActiveJob, 1500);
});

function bindEvents() {
  $("generate-btn").addEventListener("click", generate);
  $("refresh-gallery").addEventListener("click", refreshGallery);
  $("image-input").addEventListener("change", onImageChosen);
  $("lightbox-close").addEventListener("click", closeLightbox);
  $("lightbox").addEventListener("click", (e) => {
    if (e.target === $("lightbox")) closeLightbox();
  });

  const zone = $("upload-zone");
  ["dragover", "dragenter"].forEach((evt) =>
    zone.addEventListener(evt, (e) => { e.preventDefault(); zone.classList.add("dragover"); })
  );
  ["dragleave", "drop"].forEach((evt) =>
    zone.addEventListener(evt, (e) => { e.preventDefault(); zone.classList.remove("dragover"); })
  );
  zone.addEventListener("drop", (e) => {
    const file = e.dataTransfer.files && e.dataTransfer.files[0];
    if (file) readImage(file);
  });
}

/* ---------------- status ---------------- */

async function refreshStatus() {
  try {
    const res = await fetch("/api/status");
    const data = await res.json();
    state.workflows = data.workflows;
    state.comfyOnline = data.comfy_online;
    renderStatus(data);
    renderWorkflows();
  } catch {
    $("backend-status").className = "backend-status offline";
    $("backend-status").innerHTML = '<span class="dot"></span> Backend unreachable';
  }
}

function renderStatus(data) {
  const el = $("backend-status");
  if (data.comfy_online) {
    el.className = "backend-status online";
    el.innerHTML = `<span class="dot"></span> ComfyUI connected · ${data.models.checkpoints.length} checkpoint(s)`;
    $("setup-warning").classList.add("hidden");
  } else {
    el.className = "backend-status offline";
    el.innerHTML = '<span class="dot"></span> ComfyUI offline · demo mode';
    const warn = $("setup-warning");
    warn.classList.remove("hidden");
    warn.innerHTML =
      "ComfyUI isn't running at <code>127.0.0.1:8188</code>, so generations will be " +
      "<strong>labeled demo placeholders</strong>. Install ComfyUI and the free models " +
      "(see the README) to render real AI videos.";
  }
}

/* ---------------- workflows ---------------- */

function renderWorkflows() {
  const list = $("workflow-list");
  list.innerHTML = "";
  state.workflows.forEach((wf, i) => {
    const card = document.createElement("button");
    card.className = "workflow-card";
    const kindLabel = wf.kind === "image_to_video" ? "image → video" : "text → video";
    card.innerHTML =
      `<h3>${escapeHtml(wf.name)}<span class="badge">${kindLabel}</span></h3>` +
      `<p>${escapeHtml(wf.description)}</p>`;
    card.addEventListener("click", () => selectWorkflow(wf.id));
    list.appendChild(card);
    if (i === 0) selectWorkflow(wf.id);
  });
}

function selectWorkflow(id) {
  state.selected = state.workflows.find((w) => w.id === id);
  document.querySelectorAll(".workflow-card").forEach((el, i) => {
    el.classList.toggle("selected", state.workflows[i] && state.workflows[i].id === id);
  });
  const needsImage = state.selected && state.selected.kind === "image_to_video";
  $("upload-zone").classList.toggle("hidden", !needsImage);
  if (!needsImage) { state.imageDataUrl = null; $("image-preview").classList.add("hidden"); }
}

/* ---------------- image upload ---------------- */

function onImageChosen(e) {
  const file = e.target.files && e.target.files[0];
  if (file) readImage(file);
}

function readImage(file) {
  if (!file.type.startsWith("image/")) return;
  const reader = new FileReader();
  reader.onload = () => {
    state.imageDataUrl = reader.result;
    const preview = $("image-preview");
    preview.src = reader.result;
    preview.classList.remove("hidden");
  };
  reader.readAsDataURL(file);
}

/* ---------------- generation ---------------- */

async function generate() {
  const prompt = $("prompt").value.trim();
  if (!prompt) { $("prompt").focus(); return; }
  if (!state.selected) return;

  const btn = $("generate-btn");
  btn.disabled = true;
  btn.textContent = "Queuing…";
  $("setup-warning").classList.add("hidden");

  const body = {
    workflow_id: state.selected.id,
    prompt,
    negative_prompt: $("negative-prompt").value,
    width: num("width"),
    height: num("height"),
    frames: num("frames"),
    fps: num("fps"),
    steps: num("steps"),
    cfg: num("cfg"),
    seed: $("seed").value ? parseInt($("seed").value, 10) : null,
    init_image: state.selected.kind === "image_to_video" ? state.imageDataUrl : null,
  };

  try {
    const res = await fetch("/api/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok) {
      showError(data.detail || `Request failed (${res.status})`);
      return;
    }
    if (data.needs_setup) {
      showSetupWarning(data.missing);
      return;
    }
    state.activeJobId = data.job.id;
    state.demoMode = !!data.demo;
    showProgress(data.job);
  } catch (err) {
    showError(`Could not reach the studio backend: ${err}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "✨ Generate";
  }
}

function num(id) { return parseFloat($(id).value) || 0; }

function showSetupWarning(missing) {
  const warn = $("setup-warning");
  warn.classList.remove("hidden");
  const items = Object.values(missing)
    .map((m) => `<li><code>${escapeHtml(m)}</code></li>`)
    .join("");
  warn.innerHTML =
    "<strong>Missing model files</strong> — download these free files from Hugging Face " +
    "into your ComfyUI folder, then restart ComfyUI:<ul style='margin:8px 0 0;padding-left:18px;'>" +
    items + "</ul>";
}

function showProgress(job) {
  const card = $("progress-card");
  card.classList.remove("hidden", "error");
  $("progress-fill").style.width = "5%";
  $("progress-pct").textContent = "5%";
  $("progress-label").textContent = job.demo ? "Rendering demo clip…" : "Queued on ComfyUI…";
}

async function pollActiveJob() {
  if (!state.activeJobId) return;
  try {
    const res = await fetch(`/api/jobs/${state.activeJobId}`);
    if (!res.ok) return;
    const job = await res.json();
    updateProgress(job);
    if (job.status === "done") {
      state.activeJobId = null;
      setTimeout(() => { $("progress-card").classList.add("hidden"); refreshGallery(); }, 600);
    } else if (job.status === "error") {
      state.activeJobId = null;
      showError(job.detail || "Generation failed");
    }
  } catch { /* transient network hiccup; next tick retries */ }
}

function updateProgress(job) {
  const label = $("progress-label");
  const fill = $("progress-fill");
  const pct = $("progress-pct");
  if (job.status === "running") {
    label.textContent = "Rendering frames… (this can take a few minutes)";
    fill.style.width = "55%";
    pct.textContent = "55%";
  } else if (job.status === "queued") {
    label.textContent = "Queued on ComfyUI…";
  }
}

function showError(message) {
  const card = $("progress-card");
  card.classList.remove("hidden");
  card.classList.add("error");
  $("progress-label").textContent = `⚠ ${message}`;
  $("progress-fill").style.width = "100%";
  $("progress-fill").style.background = "var(--err)";
  $("progress-pct").textContent = "";
  state.activeJobId = null;
}

/* ---------------- gallery ---------------- */

async function refreshGallery() {
  try {
    const res = await fetch("/api/gallery");
    const items = await res.json();
    renderGallery(items);
  } catch { /* ignore */ }
}

function renderGallery(items) {
  const grid = $("gallery-grid");
  grid.innerHTML = "";
  $("gallery-empty").style.display = items.length ? "none" : "block";
  items.forEach((item) => {
    const card = document.createElement("div");
    card.className = "gallery-item";
    const isVideo = (item.content_type || "").startsWith("video");
    const media = isVideo
      ? `<video src="${item.url}" muted loop playsinline preload="metadata"></video>`
      : `<img src="${item.url}" alt="clip" loading="lazy" />`;
    const chip = item.filename.endsWith("_demo.webp") ? '<span class="chip">DEMO</span>' : "";
    card.innerHTML = `${chip}${media}<div class="meta">${escapeHtml(item.filename)}</div>`;
    card.addEventListener("mouseenter", () => { const v = card.querySelector("video"); if (v) v.play().catch(() => {}); });
    card.addEventListener("mouseleave", () => { const v = card.querySelector("video"); if (v) v.pause(); });
    card.addEventListener("click", () => openLightbox(item));
    grid.appendChild(card);
  });
}

/* ---------------- lightbox ---------------- */

function openLightbox(item) {
  const isVideo = (item.content_type || "").startsWith("video");
  $("lightbox-media").innerHTML = isVideo
    ? `<video src="${item.url}" controls autoplay loop></video>`
    : `<img src="${item.url}" alt="clip" />`;
  const dl = $("lightbox-download");
  dl.href = item.url;
  dl.setAttribute("download", item.filename);
  $("lightbox").classList.remove("hidden");
}

function closeLightbox() {
  $("lightbox").classList.add("hidden");
  $("lightbox-media").innerHTML = "";
}

/* ---------------- utils ---------------- */

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text == null ? "" : String(text);
  return div.innerHTML;
}
