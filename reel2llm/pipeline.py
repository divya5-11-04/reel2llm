"""Video -> LLM context pack.

Stages: fetch -> probe -> transcribe -> pick frames (scene changes) -> OCR -> contact sheet -> Markdown.
Every stage is a plain function so it can be tested on its own.
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
import os
import re
import subprocess
import wave
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import config

Progress = Callable[[str, int], None]   # (stage label, percent)

SUPPORTED_HOSTS = {
    "instagram.com": "Instagram", "tiktok.com": "TikTok", "youtube.com": "YouTube",
    "youtu.be": "YouTube", "x.com": "X", "twitter.com": "X", "facebook.com": "Facebook",
    "fb.watch": "Facebook", "threads.net": "Threads", "reddit.com": "Reddit", "vimeo.com": "Vimeo",
}


class PipelineError(Exception):
    """An error whose message is safe and useful to show the user."""


@dataclass
class Frame:
    time: float
    path: str
    text: str = ""


@dataclass
class Result:
    meta: dict
    transcript: list[dict] = field(default_factory=list)   # [{start, end, text}]
    frames: list[Frame] = field(default_factory=list)
    markdown: str = ""

    def to_json(self) -> dict:
        d = asdict(self)
        for f in d["frames"]:
            f["path"] = Path(f["path"]).name
        return d


# ---------------------------------------------------------------- helpers

def fmt(t: float) -> str:
    t = max(t, 0)
    return f"{int(t // 60):02d}:{int(t % 60):02d}"


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise PipelineError(f"{cmd[0]} failed: {proc.stderr.strip().splitlines()[-1] if proc.stderr else 'unknown error'}")
    return proc


def platform_for(url: str) -> str | None:
    host = (urlparse(url).hostname or "").lower().removeprefix("www.").removeprefix("m.")
    for domain, name in SUPPORTED_HOSTS.items():
        if host == domain or host.endswith("." + domain):
            return name
    return None


def extract_url(text: str) -> str | None:
    """Share sheets send 'Check out this reel! https://...' - pull the link out."""
    m = re.search(r"https?://\S+", text or "")
    return m.group(0).rstrip(").,!") if m else None


# ---------------------------------------------------------------- 1. fetch

def download(url: str, job: Path, cookies_browser: str | None = None) -> tuple[Path, dict]:
    import yt_dlp

    if urlparse(url).scheme not in {"http", "https"}:
        raise PipelineError("That doesn't look like a link. Paste the full https:// address.")
    opts = {
        "outtmpl": str(job / "video.%(ext)s"),
        "format": "best[ext=mp4][height<=720]/best[height<=720]/best",
        "quiet": True, "no_warnings": True, "noplaylist": True,
        "max_filesize": config.MAX_UPLOAD_MB * 1024 * 1024,
        "socket_timeout": 30,
    }
    if cookies_browser and config.ALLOW_BROWSER_COOKIES:
        opts["cookiesfrombrowser"] = (cookies_browser,)
    elif config.YTDLP_COOKIES_FILE:
        opts["cookiefile"] = config.YTDLP_COOKIES_FILE
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except Exception as e:  # yt-dlp raises many types; translate the common ones
        msg = str(e).lower()
        if any(k in msg for k in ("login", "cookies", "private", "rate-limit", "not available")):
            raise PipelineError(
                "The site wouldn't hand over this video without a login. Either choose your browser under "
                "'Use my login' (when running locally), or save the video and upload the file instead."
            ) from e
        if "unsupported url" in msg:
            raise PipelineError("That site isn't supported. Upload the video file instead.") from e
        raise PipelineError(f"Couldn't download the video: {str(e).splitlines()[0][:200]}") from e
    if info.get("_type") == "playlist" and info.get("entries"):
        info = info["entries"][0]
    videos = [p for p in job.glob("video.*") if p.suffix not in {".part", ".ytdl"}]
    if not videos:
        raise PipelineError("The download finished but no video file came back.")
    meta = {
        "source": url,
        "canonical": info.get("webpage_url") or url,
        "platform": platform_for(url) or info.get("extractor_key", ""),
        "creator": info.get("uploader") or info.get("channel") or info.get("uploader_id") or "",
        "title": info.get("title") or "",
        "caption": info.get("description") or "",
        "likes": info.get("like_count"),
        "views": info.get("view_count"),
        "date": _date(info.get("upload_date")),
    }
    return videos[0], meta


def _date(d: str | None) -> str:
    return f"{d[:4]}-{d[4:6]}-{d[6:]}" if d and len(d) == 8 else ""


# ---------------------------------------------------------------- 2. probe

def probe(video: Path) -> dict:
    out = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(video)])
    data = json.loads(out.stdout or "{}")
    streams = data.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not v:
        raise PipelineError("That file doesn't contain a video stream.")
    dur = float(data.get("format", {}).get("duration") or v.get("duration") or 0)
    if dur > config.MAX_DURATION_SEC:
        raise PipelineError(f"That video is {fmt(dur)} long; the limit is {fmt(config.MAX_DURATION_SEC)} (short-form only).")
    return {
        "duration": dur,
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
        "width": v.get("width"), "height": v.get("height"),
    }


# ---------------------------------------------------------------- 3. transcribe

_whisper = None


def _model():
    global _whisper
    if _whisper is None:
        from faster_whisper import WhisperModel
        _whisper = WhisperModel(config.WHISPER_MODEL, device="cpu", compute_type="int8")
    return _whisper


def transcribe(video: Path, job: Path) -> tuple[list[dict], str]:
    wav = job / "audio.wav"
    run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", str(wav)])
    with wave.open(str(wav)) as w:
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    wav.unlink(missing_ok=True)
    if pcm.size == 0:
        return [], ""
    audio = pcm.astype(np.float32) / 32768.0
    segments, info = _model().transcribe(audio, vad_filter=True, beam_size=config.WHISPER_BEAM,
                                        temperature=0.0, condition_on_previous_text=False)
    lines = [{"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()}
             for s in segments if s.text.strip()]
    return lines, info.language if lines else ""


# ---------------------------------------------------------------- 4. frames

def scene_changes(video: Path, threshold: float = config.SCENE_THRESHOLD) -> list[float]:
    """Timestamps where the picture changes a lot (cuts, new slides, new shots)."""
    proc = subprocess.run(
        ["ffmpeg", "-v", "info", "-i", str(video), "-an", "-vf",
         f"scale=160:-2,select='gt(scene,{threshold})',showinfo", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    return [float(t) for t in re.findall(r"pts_time:([\d.]+)", proc.stderr)]


def choose_times(duration: float, cuts: list[float], n: int = config.MAX_FRAMES) -> list[float]:
    """Pick up to n moments: one just after each cut, topped up with evenly spaced ones, never too close.

    Grabbing slightly *after* a cut avoids transition blur; the opening frame is always included.
    """
    if duration <= 0:
        return [0.0]
    min_gap = max(duration / (n * 2.5), 0.4)
    candidates = [min(0.3, duration / 2)] + [min(c + 0.35, duration - 0.05) for c in sorted(cuts)]
    picked: list[float] = []
    for t in candidates:
        if all(abs(t - p) >= min_gap for p in picked):
            picked.append(t)
    if len(picked) > n:  # too many cuts: keep an even spread of them
        idx = np.linspace(0, len(picked) - 1, n).round().astype(int)
        picked = [picked[i] for i in sorted(set(idx))]
    step = duration / n
    for i in range(n):  # too few cuts: fill the biggest gaps with evenly spaced frames
        if len(picked) >= n:
            break
        t = step * i + step / 2
        if all(abs(t - p) >= min_gap for p in picked):
            picked.append(t)
    return sorted(round(t, 2) for t in picked)[:n]


def extract_frames(video: Path, times: list[float], out_dir: Path) -> list[Frame]:
    out_dir.mkdir(exist_ok=True)
    frames = []
    for i, t in enumerate(times, 1):
        path = out_dir / f"frame_{i:02d}_{fmt(t).replace(':', 'm')}s.jpg"
        run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1",
             "-vf", "scale='min(720,iw)':-2", "-q:v", "3", str(path)])
        if path.exists():
            frames.append(Frame(time=t, path=str(path)))
    if not frames:
        raise PipelineError("Couldn't read any frames from the video.")
    return frames


# ---------------------------------------------------------------- 5. OCR

_ocr = None


def _ocr_engine():
    global _ocr
    if _ocr is None:
        from rapidocr_onnxruntime import RapidOCR
        _ocr = RapidOCR()
    return _ocr


def warm_up() -> None:
    """Load the speech and OCR models ahead of time so the first video isn't slow."""
    try:
        _model()
        if config.OCR_ENABLED:
            _ocr_engine()
    except Exception:  # a failure here will surface properly on the first real job
        pass


def ocr_frames(frames: list[Frame]) -> None:
    """Read on-screen text (captions, recipe steps, slide text). Repeated text is reported once."""
    global _ocr
    if not config.OCR_ENABLED:
        return
    eng = _ocr_engine()
    # Reel text is never rotated, so skip the angle classifier (same text, ~40% faster),
    # and read a few frames at once (~3x faster on a normal laptop).
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda f: eng(f.path, use_cls=False)[0], frames))
    seen: set[str] = set()
    for f, result in zip(frames, results):
        lines = [r[1].strip() for r in (result or []) if r[2] >= 0.6 and len(r[1].strip()) > 1]
        fresh = [l for l in lines if _norm(l) not in seen]
        seen.update(_norm(l) for l in lines)
        f.text = " / ".join(fresh)


def _norm(s: str) -> str:
    return re.sub(r"\W+", "", s.lower())


# ---------------------------------------------------------------- 6. contact sheet

def contact_sheet(frames: list[Frame], out: Path, cols: int = 3) -> Path:
    thumbs = [Image.open(f.path).convert("RGB") for f in frames]
    w = 360
    thumbs = [im.resize((w, round(im.height * w / im.width))) for im in thumbs]
    h = max(im.height for im in thumbs)
    rows = -(-len(thumbs) // cols)
    pad = 8
    sheet = Image.new("RGB", (cols * w + (cols + 1) * pad, rows * h + (rows + 1) * pad), "white")
    try:
        font = ImageFont.load_default(size=26)
    except TypeError:  # Pillow < 10.1
        font = ImageFont.load_default()
    draw = ImageDraw.Draw(sheet)
    for i, (im, f) in enumerate(zip(thumbs, frames)):
        x = pad + (i % cols) * (w + pad)
        y = pad + (i // cols) * (h + pad)
        sheet.paste(im, (x, y))
        label = f"{i + 1}  {fmt(f.time)}"
        box = draw.textbbox((x + 10, y + 10), label, font=font)
        draw.rectangle((box[0] - 6, box[1] - 4, box[2] + 6, box[3] + 4), fill=(0, 0, 0))
        draw.text((x + 10, y + 10), label, fill="white", font=font)
    sheet.save(out, optimize=True)
    return out


# ---------------------------------------------------------------- 7. markdown

# Sections a user can switch on/off. Defaults suit most people; engagement is mostly for creators.
SECTIONS = {
    "details":    ("Details",            "source, creator, date, length, language", True),
    "engagement": ("Views & likes",      "useful for creators, noise for most questions", False),
    "caption":    ("Caption",            "the post's text and hashtags", True),
    "transcript": ("Transcript",         "everything said in the video", True),
    "timestamps": ("Timestamps",         "[00:12] markers on transcript lines", True),
    "ocr":        ("On-screen text",     "captions, steps and slide text read from frames", True),
    "frames":     ("Frames image",       "one picture of the key moments", True),
}
DEFAULT_SECTIONS = {k for k, (_, _, on) in SECTIONS.items() if on}


def build_markdown(meta: dict, transcript: list[dict], frames: list[Frame], scene_based: bool = True,
                   include: set[str] | None = None) -> str:
    inc = DEFAULT_SECTIONS if include is None else set(include) & SECTIONS.keys()
    kind = f"{meta['platform']} video" if meta.get("platform") else "short video"
    parts = [label.lower() for key, label in (("details", "details"), ("engagement", "engagement stats"),
             ("caption", "the caption"), ("transcript", "a transcript of the audio"), ("ocr", "on-screen text"))
             if key in inc and (key != "caption" or (meta.get("caption") or "").strip())
             and (key != "ocr" or any(f.text for f in frames))]
    if "frames" in inc:
        parts.append("(attached) one image of key frames, numbered and timestamped in reading order")
    what = ", ".join(parts[:-1]) + (" and " if len(parts) > 1 else "") + parts[-1] if parts else "its basic details"
    md = [f"# Context pack: {kind}", "",
          f"I'm sharing a {kind}. Since you can't play video, here is what's in it: {what}."]

    rows = []
    if "details" in inc:
        rows += [("Source", meta.get("source")), ("Creator", meta.get("creator")), ("Posted", meta.get("date")),
                 ("Length", fmt(meta["duration"]) if meta.get("duration") else None),
                 ("Spoken language", meta.get("language"))]
    if "engagement" in inc:
        rows += [("Views", f"{meta['views']:,}" if meta.get("views") else None),
                 ("Likes", f"{meta['likes']:,}" if meta.get("likes") else None)]
    rows = [(k, v) for k, v in rows if v]
    if rows:
        md += ["", "## Details"] + [f"- **{k}:** {v}" for k, v in rows]

    caption = (meta.get("caption") or "").strip()
    if "caption" in inc and caption:
        md += ["", "## Caption", "", caption]

    if "transcript" in inc:
        md += ["", "## Transcript", ""]
        if transcript:
            if "timestamps" in inc:
                md += [f"[{fmt(s['start'])}] {s['text']}" for s in transcript]
            else:
                md.append(" ".join(s["text"] for s in transcript))
        elif not meta.get("has_audio", True):
            md.append("_(The video has no audio track.)_")
        else:
            md.append("_(No speech detected: probably music only.)_")

    show_ocr = "ocr" in inc and any(f.text for f in frames)
    if "frames" in inc:
        md += ["", "## Key frames", ""]
        for i, f in enumerate(frames, 1):
            md.append(f"{i}. **{fmt(f.time)}**" + (f' - on-screen text: "{f.text}"' if show_ocr and f.text else ""))
        md += ["", "Frames were picked at scene changes, so each one shows a new shot or step." if scene_based
               else "Frames are evenly spaced through the video."]
    elif show_ocr:
        md += ["", "## On-screen text", ""]
        md += [(f"[{fmt(f.time)}] " if "timestamps" in inc else "- ") + f.text for f in frames if f.text]

    md += ["", "---", "", "**My question:** "]
    return "\n".join(md)


# ---------------------------------------------------------------- orchestration

def process(job: Path, *, url: str | None = None, upload: Path | None = None,
            cookies_browser: str | None = None, progress: Progress = lambda s, p: None) -> Result:
    if url:
        progress("Downloading video", 5)
        video, meta = download(url, job, cookies_browser)
    elif upload:
        video, meta = upload, {"source": upload.name.split("__", 1)[-1], "platform": ""}
    else:
        raise PipelineError("Paste a link or upload a video.")

    progress("Reading video", 20)
    info = probe(video)
    meta.update(duration=info["duration"], has_audio=info["has_audio"])

    # Finding and grabbing frames is light ffmpeg work: do it while speech is transcribed.
    # OCR and Whisper both want every CPU core, so OCR waits until speech is done.
    def visual():
        cuts = scene_changes(video)
        return cuts, extract_frames(video, choose_times(info["duration"], cuts), job / "frames")

    with ThreadPoolExecutor(max_workers=1) as pool:
        vis = pool.submit(visual)
        transcript, lang = [], ""
        if info["has_audio"]:
            progress("Transcribing speech + reading frames", 30)
            transcript, lang = transcribe(video, job)
        cuts, frames = vis.result()
    progress("Reading on-screen text", 80)
    ocr_frames(frames)
    meta["language"] = lang

    progress("Building the pack", 92)
    contact_sheet(frames, job / "contact_sheet.png")
    meta["scene_based"] = bool(cuts)
    md = build_markdown(meta, transcript, frames, scene_based=bool(cuts))
    (job / "reel_pack.md").write_text(md, encoding="utf-8")
    result = Result(meta=meta, transcript=transcript, frames=frames, markdown=md)
    (job / "result.json").write_text(json.dumps(result.to_json(), indent=2, ensure_ascii=False), encoding="utf-8")
    video.unlink(missing_ok=True)  # don't keep other people's videos around
    return result
