#!/usr/bin/env python3
"""video2md: turn a short video (reel / screen recording) into a compact Markdown note
without anyone having to look at the video.

  python video2md.py VIDEO [VIDEO ...] --out DIR [--model small] [--sheet]

Per video it writes DIR/<name>.md with:
  - duration and timestamp
  - on-screen text (OCR, Hebrew + English, de-duplicated across frames)
  - speech transcript (faster-whisper, run locally on CPU)
  - links / repos / @handles spotted in either
  - optionally (--sheet) a 6-frame contact sheet DIR/<name>.jpg for visual-only videos
"""
import argparse, difflib, json, os, re, subprocess, sys, tempfile
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
from collections import OrderedDict

UI_NOISE = re.compile(r"(Reels|סרטוני|חברים|מעקב|הגב|Comment|Send|אהבתי|לא מעוניין|אני בעניין|במעקב|^\d+([.,]\d+)?[KMk]?$|אלפים)")
URL = re.compile(r"(https?://\S+|github\.com/\S+|[\w-]+\.(?:com|ai|io|dev|co\.il|app)\S*)", re.I)
HANDLE = re.compile(r"@?\b([a-z0-9_.]{4,30})\b")

def sh(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)

def duration(v):
    r = sh(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", v])
    return float(r.stdout.strip() or 0)

def frames(v, d, tmp, n=16):
    # one frame every d/n seconds; cheap and robust for 10-90 s reels
    fps = n / max(d, 1)
    sh(["ffmpeg", "-v", "error", "-y", "-i", v, "-vf", f"fps={fps}", f"{tmp}/f_%02d.png"])
    return sorted(os.path.join(tmp, f) for f in os.listdir(tmp) if f.startswith("f_"))

def norm(l):
    return re.sub(r"[^\w]", "", l.replace("\u200e", "").replace("\u200f", "")).lower()

def ocr(paths):
    groups = []  # [best_line, key, count]
    for p in paths:
        # drop the phone status bar (top 7%) and the app's action/caption strip (bottom 17%)
        sh(["ffmpeg", "-v", "error", "-y", "-i", p, "-vf", "crop=iw:ih*0.76:0:ih*0.07", p + ".c.png"])
        txt = sh(["tesseract", p + ".c.png", "-", "-l", "heb+eng", "--psm", "11"]).stdout
        for line in txt.splitlines():
            line = re.sub(r"\s+", " ", line.replace("\u200e", "").replace("\u200f", "")).strip(" |\\")
            letters = sum(c.isalpha() for c in line)
            if len(line) < 5 or letters < 4 or letters / len(line) < 0.65 or UI_NOISE.search(line):
                continue
            k = norm(line)
            for g in groups:
                if difflib.SequenceMatcher(None, k, g[1]).ratio() > 0.7:
                    g[2] += 1
                    if len(line) > len(g[0]): g[0], g[1] = line, k
                    break
            else:
                groups.append([line, k, 1])
    total = max(len(paths), 1)
    # keep text that a frame or two confirm; lines on most frames are chrome (author, caption)
    body = [g[0] for g in groups if 2 <= g[2] < total * 0.5 or (g[2] == 1 and len(g[0]) >= 12)]
    sticky = [g[0] for g in groups if g[2] >= total * 0.5]
    return body, sticky

def transcribe(v, model_name):
    from faster_whisper import WhisperModel
    m = transcribe.cache.get(model_name)
    if m is None:
        m = transcribe.cache[model_name] = WhisperModel(model_name, device="cpu", compute_type="int8")
    # decode with ffmpeg ourselves (16 kHz mono float32): avoids PyAV version mismatches
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", v, "-f", "f32le", "-ac", "1", "-ar", "16000", "-"],
                         capture_output=True).stdout
    audio = np.frombuffer(raw, dtype=np.float32)
    if audio.size < 16000:
        return "", "-"
    segs, info = m.transcribe(audio, vad_filter=True, beam_size=1)
    text = " ".join(s.text.strip() for s in segs).strip()
    return text, info.language
transcribe.cache = {}

def sheet(v, d, out):
    fps = 6 / max(d, 1)
    sh(["ffmpeg", "-v", "error", "-y", "-i", v, "-vf", f"fps={fps},scale=240:-1,tile=6x1", "-frames:v", "1", out])

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("videos", nargs="+")
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", default="small")
    ap.add_argument("--sheet", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    for v in a.videos:
        name = os.path.splitext(os.path.basename(v))[0]
        d = duration(v)
        with tempfile.TemporaryDirectory() as tmp:
            body, sticky = ocr(frames(v, d, tmp))
        try:
            speech, lang = transcribe(v, a.model)
        except Exception as e:
            speech, lang = f"(transcription failed: {e})", "?"
        blob = "\n".join(body + sticky) + "\n" + speech
        links = sorted(set(m.rstrip(".,)") for m in URL.findall(blob)))
        md = [f"# {name}", "", f"- length: {d:.0f}s · speech language: {lang}", ""]
        md += ["## On-screen text", ""] + ([f"- {l}" for l in body] or ["- (none)"])
        if sticky:
            md += ["", "## Persistent text (captions / UI, likely author or title)", ""] + [f"- {l}" for l in sticky]
        md += ["", "## Speech", "", speech or "(no speech)"]
        if links:
            md += ["", "## Links spotted", ""] + [f"- {l}" for l in links]
        if a.sheet:
            sheet(v, d, os.path.join(a.out, name + ".jpg"))
            md += ["", f"## Frames", "", f"![frames]({name}.jpg)"]
        with open(os.path.join(a.out, name + ".md"), "w") as f:
            f.write("\n".join(md) + "\n")
        print(f"{name}: {len(body)} text lines, {len(speech.split())} words, {len(links)} links", flush=True)

if __name__ == "__main__":
    main()
