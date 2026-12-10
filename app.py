#!/usr/bin/env python3
"""
Ultra-Clean, Zero-Icon, Single-Button Step-by-Step CAPTCHA Bot Demo (SSRC-II'2026)
Splits Step 2 into crystal-clear individual clicks (0 -> 1 -> 2 -> 3 steps to background match -> text match).
"""

import argparse
import base64
import io
import webbrowser
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import ddddocr
import numpy as np
from PIL import Image

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DEMO_DATA_DIR", str(APP_DIR / "samples"))).resolve()
FONTS_DIR = APP_DIR / "fonts"
FONT_FILES = {
    "BeVietnamPro-Regular.ttf": FONTS_DIR / "BeVietnamPro-Regular.ttf",
    "BeVietnamPro-Medium.ttf": FONTS_DIR / "BeVietnamPro-Medium.ttf",
    "BeVietnamPro-SemiBold.ttf": FONTS_DIR / "BeVietnamPro-SemiBold.ttf",
    "BeVietnamPro-Bold.ttf": FONTS_DIR / "BeVietnamPro-Bold.ttf",
    "LiberationMono-Bold.ttf": FONTS_DIR / "LiberationMono-Bold.ttf",
}

PORT = int(os.environ.get("DEMO_PORT", "8085"))
HOST = os.environ.get("DEMO_HOST", "127.0.0.1")

SHIFTS = [(dx, dy) for dx in range(-6, 7) for dy in range(-4, 5)]

_OCR_LOCK = threading.Lock()
_OCR = ddddocr.DdddOcr(show_ad=False)

def load_samples(data_dir: Path):
    """Load sample list from manifest.json, or discover *.gif files if no manifest exists."""
    manifest_path = data_dir / "manifest.json"
    samples = []
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for i, m in enumerate(manifest):
            fname = m["file"]
            if (data_dir / fname).exists():
                samples.append(
                    {
                        "idx": i + 1,
                        "file": fname,
                        "answer": m.get("answer", ""),
                        "width": m.get("width", 300),
                        "height": m.get("height", 150),
                    }
                )
    elif data_dir.exists():
        for i, gif_path in enumerate(sorted(data_dir.glob("*.gif"))):
            samples.append(
                {
                    "idx": i + 1,
                    "file": gif_path.name,
                    "answer": "",
                    "width": 300,
                    "height": 150,
                }
            )
    return samples, {s["file"]: s for s in samples}


def configure_data_dir(data_dir: Path):
    global DATA_DIR, _SAMPLES, _SAMPLE_MAP
    DATA_DIR = data_dir.resolve()
    _SAMPLES, _SAMPLE_MAP = load_samples(DATA_DIR)


_SAMPLES, _SAMPLE_MAP = load_samples(DATA_DIR)


def _img_to_b64(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def load_gif_frames(src, max_frames=2):
    rgb_frames = []
    packed_frames = []
    with Image.open(src) as im:
        for idx in range(max_frames):
            try:
                im.seek(idx)
            except EOFError:
                break
            rgb = np.array(im.convert("RGB"), dtype=np.uint8)
            rgb_frames.append(rgb)
            u32 = rgb.astype(np.uint32)
            packed = (u32[:, :, 0] << 16) | (u32[:, :, 1] << 8) | u32[:, :, 2]
            packed_frames.append(packed)
    return rgb_frames, packed_frames


def score_pair(f0: np.ndarray, f1: np.ndarray):
    H, W = f0.shape
    all_scores = []
    for dx, dy in SHIFTS:
        x0_s = max(0, dx)
        x0_e = W + min(0, dx)
        y0_s = max(0, dy)
        y0_e = H + min(0, dy)
        eq = f1[y0_s:y0_e, x0_s:x0_e] == f0[y0_s - dy : y0_e - dy, x0_s - dx : x0_e - dx]
        matched = int(np.sum(eq))
        total = int(eq.size)
        s = matched / total if total else 0.0
        all_scores.append((s, dx, dy, matched, total))
    all_scores.sort(key=lambda x: x[0], reverse=True)
    return all_scores[0], all_scores[1]


def pair_mask(f0: np.ndarray, f1: np.ndarray, db: tuple, ds: tuple) -> np.ndarray:
    f0_b = np.roll(np.roll(f0, db[0], axis=1), db[1], axis=0)
    f0_s = np.roll(np.roll(f0, ds[0], axis=1), ds[1], axis=0)
    return ((f1 == f0_s) & (f1 != f0_b)).astype(np.float32)


def box_filter_3x3(arr: np.ndarray) -> np.ndarray:
    H, W = arr.shape
    pad = np.pad(arr, 1, mode="edge")
    acc = np.zeros_like(arr)
    for i in range(3):
        for j in range(3):
            acc += pad[i : i + H, j : j + W]
    return acc / 9.0


def otsu_thresh(arr: np.ndarray) -> float:
    counts, bins = np.histogram(arr.flatten(), bins=50, range=(0.0, 1.0))
    total = arr.size
    curr_max, thresh = -1.0, 0.5
    sumB, wB = 0.0, 0
    bin_mids = 0.5 * (bins[:-1] + bins[1:])
    sum1 = float(np.sum(counts * bin_mids))
    for i in range(len(counts)):
        wB += int(counts[i])
        if wB == 0:
            continue
        wF = total - wB
        if wF == 0:
            break
        sumB += float(counts[i] * bin_mids[i])
        mB = sumB / wB
        mF = (sum1 - sumB) / wF
        between = float(wB) * float(wF) * (mB - mF) ** 2
        if between > curr_max:
            curr_max = between
            thresh = float(bin_mids[i])
    return thresh


def solve_captcha(src, ground_truth: str = ""):
    t0 = time.perf_counter()
    rgb_frames, packed_frames = load_gif_frames(src, max_frames=2)
    t_decode = time.perf_counter()

    if len(packed_frames) < 2:
        return {"ok": False, "error": "File GIF phải có ít nhất 2 khung hình."}

    b1, b2 = score_pair(packed_frames[0], packed_frames[1])
    db = (b1[1], b1[2])
    ds = (b2[1], b2[2])
    t_shift = time.perf_counter()

    mask = pair_mask(packed_frames[0], packed_frames[1], db, ds)

    H, W = packed_frames[0].shape
    smoothed = box_filter_3x3(mask)
    th = otsu_thresh(smoothed)
    bw = (smoothed >= th).astype(np.uint8)
    padded = np.pad(bw, 1, mode="constant", constant_values=0)
    neighbors = np.stack([padded[i : i + H, j : j + W] for i in range(3) for j in range(3)], axis=0)
    med = (np.sum(neighbors, axis=0) >= 5).astype(np.uint8)

    ys, xs = np.where(med > 0)
    t_seg = time.perf_counter()

    pred = ""
    if len(ys) > 0:
        y0, y1 = max(0, int(ys.min()) - 6), min(H, int(ys.max()) + 7)
        x0, x1 = max(0, int(xs.min()) - 6), min(W, int(xs.max()) + 19)
        crop = (1 - med[y0:y1, x0:x1]) * 255
        crop_img = Image.fromarray(crop.astype(np.uint8), mode="L")
        buf = io.BytesIO()
        crop_img.save(buf, format="PNG")
        with _OCR_LOCK:
            pred = _OCR.classification(buf.getvalue()).strip().upper()
    t_ocr = time.perf_counter()

    f0_img = Image.fromarray(rgb_frames[0], mode="RGB")
    f1_img = Image.fromarray(rgb_frames[1], mode="RGB")
    f0_buf = io.BytesIO()
    f0_img.save(f0_buf, format="PNG")
    with _OCR_LOCK:
        static_ocr_pred = _OCR.classification(f0_buf.getvalue()).strip().upper()

    full_clean = (1 - med) * 255
    clean_mask_b64 = _img_to_b64(Image.fromarray(full_clean.astype(np.uint8), mode="L"))

    return {
        "ok": True,
        "width": W,
        "height": H,
        "pred": pred,
        "static_ocr_pred": static_ocr_pred,
        "ground_truth": ground_truth,
        "is_correct": (pred == ground_truth) if ground_truth else None,
        "db": list(db),
        "db_score_pct": round(b1[0] * 100.0, 1),
        "ds": list(ds),
        "ds_score_pct": round(b2[0] * 100.0, 1),
        "total_ms": round((t_ocr - t0) * 1000.0, 1),
        "decode_ms": round((t_decode - t0) * 1000.0, 1),
        "shift_ms": round((t_shift - t_decode) * 1000.0, 1),
        "seg_ms": round((t_seg - t_shift) * 1000.0, 1),
        "ocr_ms": round((t_ocr - t_seg) * 1000.0, 1),
        "frame0_b64": _img_to_b64(f0_img),
        "frame1_b64": _img_to_b64(f1_img),
        "clean_mask_b64": clean_mask_b64,
    }


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Demo Bot Giải CAPTCHA</title>
<style>
  @font-face {
    font-family: "Be Vietnam Pro";
    src: url("fonts/BeVietnamPro-Regular.ttf") format("truetype");
    font-weight: 400;
    font-style: normal;
    font-display: swap;
  }
  @font-face {
    font-family: "Be Vietnam Pro";
    src: url("fonts/BeVietnamPro-Medium.ttf") format("truetype");
    font-weight: 500;
    font-style: normal;
    font-display: swap;
  }
  @font-face {
    font-family: "Be Vietnam Pro";
    src: url("fonts/BeVietnamPro-SemiBold.ttf") format("truetype");
    font-weight: 600;
    font-style: normal;
    font-display: swap;
  }
  @font-face {
    font-family: "Be Vietnam Pro";
    src: url("fonts/BeVietnamPro-Bold.ttf") format("truetype");
    font-weight: 700;
    font-style: normal;
    font-display: swap;
  }
  @font-face {
    font-family: "Liberation Mono";
    src: url("fonts/LiberationMono-Bold.ttf") format("truetype");
    font-weight: 700;
    font-style: normal;
    font-display: swap;
  }
  :root {
    --navy: #142573;
    --blue: #1d4ed8;
    --green: #15803d;
    --red: #b91c1c;
    --sky: #0369a1;
    --amber: #b45309;
    --bg: #eef2f6;
    --card: #ffffff;
    --border: #d8e0ea;
    --text: #111827;
    --muted: #4b5563;
  }
  * { box-sizing: border-box; }
  body, button, select {
    font-family: "Be Vietnam Pro", Arial, Helvetica, sans-serif;
  }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    height: 100vh;
    overflow: hidden;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 8px 14px;
  }
  .app {
    width: 100%;
    max-width: 1240px;
    height: calc(100vh - 16px);
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 10px;
    box-shadow: 0 4px 16px rgba(15, 23, 42, 0.06);
    overflow: hidden;
    display: flex;
    flex-direction: column;
  }

  /* Thin progress bar */
  .prog-track {
    width: 100%;
    height: 4px;
    background: #e2e8f0;
    flex-shrink: 0;
  }
  .prog-fill {
    height: 100%;
    width: 0%;
    background: var(--navy);
    transition: width 0.25s ease;
  }

  /* Minimal header: step label on left, sample picker on right */
  .bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding: 10px 22px;
    border-bottom: 1px solid var(--border);
    flex-shrink: 0;
  }
  .step-indicator {
    font-size: clamp(15px, 1.25vw, 18px);
    font-weight: 600;
    color: var(--muted);
  }
  .tools {
    display: flex;
    align-items: center;
    gap: 10px;
  }
  select {
    padding: 6px 12px;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    font-size: clamp(14px, 1.1vw, 15px);
    font-weight: 500;
    background: #fff;
    color: var(--text);
  }
  .link-btn {
    border: none;
    background: transparent;
    color: var(--blue);
    font-size: clamp(14px, 1.1vw, 15px);
    font-weight: 600;
    cursor: pointer;
    padding: 6px 10px;
    border-radius: 6px;
  }
  .link-btn:hover { background: #eff6ff; }

  /* Center stage: fixed 3-slot grid so the center frame NEVER shifts vertically */
  .stage {
    flex: 1;
    min-height: 0;
    padding: 12px 28px;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: space-between;
    text-align: center;
  }
  .stage-head {
    height: clamp(86px, 14vh, 114px);
    flex-shrink: 0;
    width: 100%;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 6px;
  }
  .stage-media {
    flex: 1;
    min-height: 0;
    width: 100%;
    display: flex;
    align-items: center;
    justify-content: center;
  }
  .stage-note {
    height: clamp(46px, 7.5vh, 58px);
    flex-shrink: 0;
    width: 100%;
    display: flex;
    align-items: center;
    justify-content: center;
  }
  .title {
    margin: 0;
    font-size: clamp(23px, 2.3vw, 34px);
    font-weight: 700;
    color: var(--navy);
    line-height: 1.2;
    letter-spacing: -0.2px;
  }
  .sub {
    margin: 0;
    font-size: clamp(15px, 1.3vw, 19px);
    font-weight: 400;
    color: var(--muted);
    max-width: 880px;
    line-height: 1.4;
  }

  .hero-img, .slide-canvas {
    width: min(720px, 84vw, calc(40vh * 2));
    height: auto;
    aspect-ratio: 2 / 1;
    image-rendering: pixelated;
    border-radius: 8px;
    border: 2px solid #1e293b;
    background: #0f172a;
  }

  .pair {
    display: flex;
    flex-wrap: nowrap;
    align-items: center;
    justify-content: center;
    gap: 26px;
    width: 100%;
  }
  .img-box {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 8px;
  }
  .img-box img {
    width: min(500px, 40vw, calc(36vh * 2));
    height: auto;
    image-rendering: pixelated;
    border-radius: 6px;
    border: 1.5px solid #cbd5e1;
    background: #0f172a;
  }
  .cap {
    font-size: clamp(15px, 1.3vw, 19px);
    font-weight: 600;
    color: var(--navy);
  }
  .sep-word {
    font-size: clamp(15px, 1.25vw, 18px);
    font-weight: 600;
    color: var(--muted);
    text-transform: uppercase;
    letter-spacing: 0.5px;
  }

  .note {
    padding: 9px 18px;
    border-radius: 7px;
    font-size: clamp(15px, 1.3vw, 19px);
    font-weight: 600;
  }
  .note-gray { background: #f1f5f9; color: #374151; }
  .note-red  { background: #fef2f2; color: var(--red); }
  .note-sky  { background: #e0f2fe; color: var(--sky); }
  .note-gold { background: #fef3c7; color: var(--amber); }
  .note-ok   { background: #dcfce7; color: var(--green); }

  .ans-card {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 10px;
    padding: 20px 42px;
    border-radius: 10px;
    background: #f8fafc;
    border: 1.5px solid #cbd5e1;
  }
  .ans-code {
    font-family: "Liberation Mono", Consolas, "Courier New", monospace;
    font-size: clamp(54px, 5.8vw, 90px);
    font-weight: 700;
    letter-spacing: 8px;
    line-height: 1;
  }
  .ans-meta {
    font-size: clamp(15px, 1.35vw, 20px);
    font-weight: 600;
    color: var(--navy);
  }

  /* Footer: strictly 2 clear buttons */
  .foot {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 12px 22px;
    border-top: 1px solid var(--border);
    background: #f8fafc;
    flex-shrink: 0;
  }
  .nav-btn {
    padding: 11px 28px;
    border-radius: 8px;
    border: none;
    font-size: clamp(15px, 1.25vw, 18px);
    font-weight: 600;
    cursor: pointer;
  }
  @media (max-width: 720px) {
    body { height: auto; overflow: auto; }
    .app { height: auto; min-height: calc(100vh - 16px); }
    .pair { flex-wrap: wrap; }
  }
  .nav-back { background: #e2e8f0; color: var(--text); }
  .nav-back:hover { background: #cbd5e1; }
  .nav-next { background: var(--blue); color: #fff; }
  .nav-next:hover { background: #1d4ed8; }
  .nav-next:disabled { opacity: 0.5; cursor: not-allowed; }
</style>
</head>
<body>
<div class="app">
  <div class="prog-track"><div id="progFill" class="prog-fill"></div></div>

  <div class="bar">
    <div id="stepIndicator" class="step-indicator">Ảnh đầu vào</div>
    <div class="tools">
      <select id="sampleSelect" onchange="loadSample()"></select>
      <button class="link-btn" onclick="pickRandom()">Đổi mẫu</button>
      <button class="link-btn" onclick="document.getElementById('uploadInput').click()">Tải GIF</button>
      <input id="uploadInput" type="file" accept=".gif,image/gif" style="display:none" onchange="handleUpload(event)">
    </div>
  </div>

  <div id="stage" class="stage"></div>

  <div class="foot">
    <button id="prevBtn" class="nav-btn nav-back" onclick="goPrev()">Quay lại</button>
    <button id="nextBtn" class="nav-btn nav-next" onclick="goNext()">Bắt đầu</button>
  </div>
</div>

<script>
const BASE = window.location.pathname.endsWith('/') ? window.location.pathname : window.location.pathname + '/';
let SAMPLES = [];
let CURRENT = null;
let UPLOADED_FILE = null;
let UPLOADED_URL = null;
let SOLVE_DATA = null;
let PIXELS = null;
let STEPS = [];
let stepIdx = 0;

function api(p) { return BASE + p.replace(/^\//, ''); }

function describeMove(dx, dy) {
  if (dx === 0 && dy === 0) return 'không trượt (0 bước)';
  const parts = [];
  if (dx > 0) parts.push(`sang phải ${dx}`);
  else if (dx < 0) parts.push(`sang trái ${-dx}`);
  if (dy > 0) parts.push(`xuống ${dy}`);
  else if (dy < 0) parts.push(`lên ${-dy}`);
  return parts.join(', ') + ' bước';
}

function currentGifUrl() {
  return UPLOADED_URL || api('media/' + encodeURIComponent(CURRENT.file));
}

async function init() {
  const res = await fetch(api('api/samples'));
  const data = await res.json();
  SAMPLES = data.samples;
  document.getElementById('sampleSelect').innerHTML = SAMPLES.map(s =>
    `<option value="${s.file}">Mẫu #${String(s.idx).padStart(2, '0')}</option>`
  ).join('');
  loadSample();
}

function loadSample() {
  UPLOADED_FILE = null;
  if (UPLOADED_URL) { URL.revokeObjectURL(UPLOADED_URL); UPLOADED_URL = null; }
  const fname = document.getElementById('sampleSelect').value;
  CURRENT = SAMPLES.find(s => s.file === fname) || SAMPLES[0];
  SOLVE_DATA = null;
  PIXELS = null;
  STEPS = [{ kind: 'intro' }];
  stepIdx = 0;
  render();
}

function handleUpload(evt) {
  const file = evt.target.files && evt.target.files[0];
  evt.target.value = '';
  if (!file) return;
  UPLOADED_FILE = file;
  if (UPLOADED_URL) URL.revokeObjectURL(UPLOADED_URL);
  UPLOADED_URL = URL.createObjectURL(file);
  SOLVE_DATA = null;
  PIXELS = null;
  STEPS = [{ kind: 'intro' }];
  stepIdx = 0;
  render();
}

function pickRandom() {
  const idx = Math.floor(Math.random() * SAMPLES.length);
  document.getElementById('sampleSelect').selectedIndex = idx;
  loadSample();
}

function loadImage(src) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = reject;
    img.src = src;
  });
}

function buildSteps(d) {
  const [bdx, bdy] = d.db;
  const [sdx, sdy] = d.ds;

  // Build individual micro-steps walking from (0,0) to background velocity db
  const bgPath = [];
  let x = 0, y = 0;
  while (x !== bdx || y !== bdy) {
    if (x !== bdx) x += Math.sign(bdx - x);
    else if (y !== bdy) y += Math.sign(bdy - y);
    if (x !== bdx || y !== bdy) bgPath.push([x, y]);
  }
  // Keep at most 2 intermediate "miss" clicks so demo stays crisp and rhythmic
  let missSteps = bgPath;
  if (missSteps.length > 2) {
    missSteps = [bgPath[0], bgPath[bgPath.length - 1]];
  } else if (missSteps.length === 0) {
    missSteps = [[-bdx || 1, -bdy]];
  }

  const list = [
    { kind: 'intro', label: 'Ảnh đầu vào' },
    { kind: 'frames', label: 'Bước 1 — Lấy 2 ảnh' },
    { kind: 'slide', role: 'zero', dx: 0, dy: 0, label: 'Bước 2.1 — Chồng thẳng 2 ảnh' },
  ];

  missSteps.forEach((pt, idx) => {
    list.push({
      kind: 'slide',
      role: 'miss',
      dx: pt[0],
      dy: pt[1],
      label: `Bước 2.${idx + 2} — Trượt thử ${describeMove(pt[0], pt[1])}`,
    });
  });

  const bgSubIdx = missSteps.length + 2;
  list.push({
    kind: 'slide',
    role: 'bg',
    dx: bdx,
    dy: bdy,
    label: `Bước 2.${bgSubIdx} — Khớp hướng nền`,
  });

  list.push({
    kind: 'slide',
    role: 'txt',
    dx: sdx,
    dy: sdy,
    label: 'Bước 3 — Khớp hướng chữ',
  });

  list.push({ kind: 'mask', label: 'Bước 4 — Xóa nền, giữ chữ' });
  list.push({ kind: 'ocr', label: 'Bước 5 — Đọc đáp án' });

  return list;
}

async function ensureSolved() {
  if (SOLVE_DATA && PIXELS) return SOLVE_DATA;
  const nextBtn = document.getElementById('nextBtn');
  nextBtn.disabled = true;
  nextBtn.textContent = 'Đang xử lý...';
  try {
    const res = UPLOADED_FILE
      ? await fetch(api('api/solve_upload'), { method: 'POST', headers: { 'Content-Type': 'image/gif' }, body: UPLOADED_FILE })
      : await fetch(api(`api/solve?file=${encodeURIComponent(CURRENT.file)}`));
    const d = await res.json();
    if (!d.ok) throw new Error(d.error || 'Lỗi xử lý');
    SOLVE_DATA = d;

    const [img0, img1] = await Promise.all([loadImage(d.frame0_b64), loadImage(d.frame1_b64)]);
    const w = img0.naturalWidth, h = img0.naturalHeight;
    const c0 = document.createElement('canvas'); c0.width = w; c0.height = h;
    c0.getContext('2d').drawImage(img0, 0, 0);
    const c1 = document.createElement('canvas'); c1.width = w; c1.height = h;
    c1.getContext('2d').drawImage(img1, 0, 0);
    PIXELS = {
      w, h,
      f0: c0.getContext('2d').getImageData(0, 0, w, h).data,
      f1: c1.getContext('2d').getImageData(0, 0, w, h).data,
    };
    STEPS = buildSteps(d);
    return d;
  } finally {
    nextBtn.disabled = false;
  }
}

function drawPixelMatch(canvas, dx, dy, role) {
  const { w, h, f0, f1 } = PIXELS;
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext('2d');
  const out = ctx.createImageData(w, h);
  const dst = out.data;

  const tint = role === 'bg' ? [56, 189, 248] : role === 'txt' ? [250, 204, 21] : [148, 163, 184];

  for (let i = 0; i < dst.length; i += 4) {
    dst[i] = 15; dst[i + 1] = 23; dst[i + 2] = 42; dst[i + 3] = 255;
  }

  const xStart = Math.max(0, dx), xEnd = w + Math.min(0, dx);
  const yStart = Math.max(0, dy), yEnd = h + Math.min(0, dy);
  let matched = 0;
  const total = Math.max(0, xEnd - xStart) * Math.max(0, yEnd - yStart);

  for (let y = yStart; y < yEnd; y++) {
    const sy = y - dy;
    for (let x = xStart; x < xEnd; x++) {
      const sx = x - dx;
      const i1 = (y * w + x) * 4;
      const i0 = (sy * w + sx) * 4;
      const r1 = f1[i1], g1 = f1[i1 + 1], b1 = f1[i1 + 2];
      if (r1 === f0[i0] && g1 === f0[i0 + 1] && b1 === f0[i0 + 2]) {
        matched++;
        dst[i1]     = Math.min(255, Math.round(r1 * 0.30 + tint[0] * 0.70));
        dst[i1 + 1] = Math.min(255, Math.round(g1 * 0.30 + tint[1] * 0.70));
        dst[i1 + 2] = Math.min(255, Math.round(b1 * 0.30 + tint[2] * 0.70));
        dst[i1 + 3] = 255;
      } else {
        dst[i1]     = Math.round(r1 * 0.12);
        dst[i1 + 1] = Math.round(g1 * 0.12);
        dst[i1 + 2] = Math.round(b1 * 0.12);
        dst[i1 + 3] = 255;
      }
    }
  }
  ctx.putImageData(out, 0, 0);
  return total > 0 ? (matched / total) * 100.0 : 0.0;
}

function render() {
  const step = STEPS[stepIdx];
  const totalSteps = STEPS.length > 1 ? STEPS.length - 1 : 8;
  const pctProg = stepIdx === 0 ? 0 : Math.round((stepIdx / totalSteps) * 100);
  document.getElementById('progFill').style.width = pctProg + '%';
  document.getElementById('stepIndicator').textContent =
    stepIdx === 0 ? 'Ảnh đầu vào' : `${step.label}  (${stepIdx}/${totalSteps})`;

  const prevBtn = document.getElementById('prevBtn');
  const nextBtn = document.getElementById('nextBtn');
  prevBtn.style.visibility = stepIdx === 0 ? 'hidden' : 'visible';

  if (stepIdx === 0) nextBtn.textContent = 'Bắt đầu';
  else if (stepIdx >= STEPS.length - 1) nextBtn.textContent = 'Thử mẫu khác';
  else nextBtn.textContent = 'Tiếp theo';

  const stage = document.getElementById('stage');

  if (step.kind === 'intro') {
    stage.innerHTML = `
      <div class="stage-head">
        <h1 class="title">Bot giải CAPTCHA động như thế nào?</h1>
        <p class="sub">Mắt người thấy chữ nhờ ảnh chuyển động liên tục. Bấm Bắt đầu để xem Bot tách chữ từng bước trên ảnh thật.</p>
      </div>
      <div class="stage-media">
        <img class="hero-img" src="${currentGifUrl()}?t=${Date.now()}" alt="CAPTCHA gốc">
      </div>
      <div class="stage-note"></div>
    `;
    return;
  }

  const d = SOLVE_DATA;

  if (step.kind === 'frames') {
    const ocrNote = d.static_ocr_pred
      ? `Máy đọc chữ thường đọc Ảnh 1: ra sai "${d.static_ocr_pred}"`
      : 'Máy đọc chữ thường đọc Ảnh 1: không thấy ký tự nào';
    stage.innerHTML = `
      <div class="stage-head">
        <h1 class="title">Chụp 2 ảnh liên tiếp</h1>
        <p class="sub">Bot chỉ lấy 2 khung hình đầu tiên. Đứng riêng từng ảnh thì chỉ toàn hạt nhiễu.</p>
      </div>
      <div class="stage-media">
        <div class="pair">
          <div class="img-box"><img src="${d.frame0_b64}" alt="Ảnh 1"><span class="cap">Ảnh 1</span></div>
          <div class="img-box"><img src="${d.frame1_b64}" alt="Ảnh 2"><span class="cap">Ảnh 2</span></div>
        </div>
      </div>
      <div class="stage-note"><span class="note note-red">${ocrNote}</span></div>
    `;
  } else if (step.kind === 'slide') {
    const moveText = describeMove(step.dx, step.dy);
    let title = '', sub = '', noteClass = 'note-gray', noteFmt = (p) => '';

    if (step.role === 'zero') {
      title = 'Chồng thẳng Ảnh 1 lên Ảnh 2 (chưa trượt)';
      sub = 'So từng điểm ảnh khi chưa dịch chuyển. Vì các hạt đã di chuyển sang chỗ khác nên hai ảnh không khớp nhau.';
      noteClass = 'note-gray';
      noteFmt = (p) => `Trùng ${p.toFixed(1)}% ngẫu nhiên — toàn nhiễu, chưa thấy chữ`;
    } else if (step.role === 'miss') {
      title = `Trượt Ảnh 1 ${moveText}`;
      sub = 'Thử dịch Ảnh 1 sang vị trí mới rồi so lại với Ảnh 2. Do chưa đúng tốc độ chạy nên vẫn chưa khớp.';
      noteClass = 'note-gray';
      noteFmt = (p) => `Trùng ${p.toFixed(1)}% ngẫu nhiên — vẫn toàn nhiễu`;
    } else if (step.role === 'bg') {
      title = `Trượt Ảnh 1 ${moveText} — Khớp nền`;
      sub = 'Vừa trượt đúng hướng chạy của nền, toàn bộ hạt nền trùng màu nhau và sáng lên, làm lộ rõ bóng đen của 5 chữ cái.';
      noteClass = 'note-sky';
      noteFmt = (p) => `Khớp ${p.toFixed(1)}% điểm ảnh nền — 5 chữ cái tự lộ ra`;
    } else if (step.role === 'txt') {
      title = `Trượt Ảnh 1 ${moveText} — Khớp chữ`;
      sub = 'Trượt theo hướng chạy của chữ: lần này phần nền tối đi, chỉ đúng 5 chữ cái trùng màu và phát sáng.';
      noteClass = 'note-gold';
      noteFmt = (p) => `Khớp ${p.toFixed(1)}% đúng vùng chữ — 5 chữ cái hiện rõ`;
    }

    stage.innerHTML = `
      <div class="stage-head">
        <h1 class="title">${title}</h1>
        <p class="sub">${sub}</p>
      </div>
      <div class="stage-media">
        <canvas id="slideCanvas" class="slide-canvas"></canvas>
      </div>
      <div class="stage-note"><span id="slideNote" class="note ${noteClass}"></span></div>
    `;
    const pct = drawPixelMatch(document.getElementById('slideCanvas'), step.dx, step.dy, step.role);
    document.getElementById('slideNote').textContent = noteFmt(pct);
  } else if (step.kind === 'mask') {
    stage.innerHTML = `
      <div class="stage-head">
        <h1 class="title">Xóa phần nền, chỉ giữ lại chữ</h1>
        <p class="sub">Bỏ hết hạt thuộc phần nền, giữ lại đúng phần chữ vừa tách được để tạo ảnh đen trắng sạch.</p>
      </div>
      <div class="stage-media">
        <div class="pair">
          <div class="img-box"><img src="${d.frame0_b64}" alt="Trước khi lọc"><span class="cap">Ảnh nhiễu ban đầu</span></div>
          <span class="sep-word">thành</span>
          <div class="img-box"><img src="${d.clean_mask_b64}" alt="Sau khi xóa nền" style="background:#fff;"><span class="cap" style="color:#15803d;">Ảnh chữ sạch</span></div>
        </div>
      </div>
      <div class="stage-note"></div>
    `;
  } else if (step.kind === 'ocr') {
    let noteHtml = `<span class="note note-sky">Đọc từ file GIF tải lên</span>`;
    let codeColor = '#142573';
    if (d.ground_truth) {
      codeColor = d.is_correct ? '#15803d' : '#b91c1c';
      noteHtml = d.is_correct
        ? `<span class="note note-ok">Đọc chính xác (Đáp án gốc: ${d.ground_truth})</span>`
        : `<span class="note note-red">Đọc lệch (Đáp án gốc: ${d.ground_truth})</span>`;
    }
    stage.innerHTML = `
      <div class="stage-head">
        <h1 class="title">Máy đọc ra đáp án</h1>
        <p class="sub">Đưa ảnh chữ sạch vào phần mềm đọc chữ miễn phí — hoàn thành nhanh hơn một cái chớp mắt.</p>
      </div>
      <div class="stage-media">
        <div class="pair">
          <div class="img-box"><img src="${d.clean_mask_b64}" alt="Ảnh chữ sạch" style="width:min(400px, 36vw, calc(34vh * 2)); background:#fff;"></div>
          <span class="sep-word">ra</span>
          <div class="ans-card">
            <div class="ans-code" style="color:${codeColor}">${d.pred || '—'}</div>
            <div class="ans-meta">Tổng thời gian giải: ${d.total_ms} ms</div>
          </div>
        </div>
      </div>
      <div class="stage-note">${noteHtml}</div>
    `;
  }
}

async function goNext() {
  if (stepIdx === 0) {
    await ensureSolved();
    stepIdx = 1;
    render();
    return;
  }
  if (stepIdx < STEPS.length - 1) {
    stepIdx++;
    render();
  } else {
    pickRandom();
  }
}

function goPrev() {
  if (stepIdx > 0) {
    stepIdx--;
    render();
  }
}

document.addEventListener('keydown', (e) => {
  if (e.target && (e.target.tagName === 'SELECT' || e.target.tagName === 'INPUT')) return;
  if (e.key === 'ArrowRight' || e.key === ' ') { e.preventDefault(); goNext(); }
  else if (e.key === 'ArrowLeft') { e.preventDefault(); goPrev(); }
});

init();
</script>
</body>
</html>
"""


class DemoHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _send_json(self, obj, code=200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_html(self, text, code=200):
        raw = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            return self._send_html(HTML_PAGE)

        if path == "/api/health":
            return self._send_json({"ok": True, "samples": len(_SAMPLES)})

        if path == "/api/samples":
            return self._send_json({"ok": True, "samples": _SAMPLES})

        if path.startswith("/fonts/"):
            fname = os.path.basename(path[len("/fonts/") :])
            fpath = FONT_FILES.get(fname)
            if not fpath or not fpath.exists():
                return self._send_json({"ok": False, "error": "Not found"}, 404)
            data = fpath.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "font/ttf")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(data)
            return

        if path.startswith("/media/"):
            fname = os.path.basename(path[len("/media/") :])
            if fname not in _SAMPLE_MAP:
                return self._send_json({"ok": False, "error": "Not found"}, 404)
            data = (DATA_DIR / fname).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/gif")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/api/solve":
            fname = os.path.basename((qs.get("file") or [""])[0])
            if fname not in _SAMPLE_MAP:
                return self._send_json({"ok": False, "error": "Sample not found"}, 404)
            gt = _SAMPLE_MAP[fname]["answer"]
            return self._send_json(solve_captcha(DATA_DIR / fname, ground_truth=gt))

        return self._send_json({"ok": False, "error": "Not found"}, 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/solve_upload":
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 20 * 1024 * 1024:
                return self._send_json({"ok": False, "error": "File GIF quá lớn (>20MB) hoặc trống."}, 400)
            body = self.rfile.read(length)
            return self._send_json(solve_captcha(io.BytesIO(body), ground_truth=""))
        return self._send_json({"ok": False, "error": "Not found"}, 404)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Step-by-step Motion-Noise CAPTCHA Bot Demo server"
    )
    parser.add_argument(
        "--host",
        default=HOST,
        help=f"Bind address (default: {HOST} or DEMO_HOST env)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=PORT,
        help=f"HTTP port (default: {PORT} or DEMO_PORT env)",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DATA_DIR,
        help=f"Directory containing sample GIFs / manifest.json (default: {DATA_DIR})",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="Open the demo URL in the default web browser on startup",
    )
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    configure_data_dir(args.data_dir)
    url = f"http://{args.host}:{args.port}"
    print(
        f"WAU Motion-Noise CAPTCHA Demo on {url} ({len(_SAMPLES)} samples from {DATA_DIR})",
        flush=True,
    )
    server = ThreadingHTTPServer((args.host, args.port), DemoHandler)
    if args.open:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
