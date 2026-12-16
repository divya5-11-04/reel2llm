<p align="center"><img src="static/icons/icon-192.png" width="88" alt=""></p>

<h1 align="center">Reel2LLM</h1>
<p align="center"><b>Let AI watch some reels too.</b><br>
Share any Instagram reel, TikTok or YouTube Short and get context that Claude, ChatGPT or Gemini actually understand, or ask Claude about it right in the app.</p>

<p align="center">
  <a href="https://reel2llm.onrender.com">Live demo</a> ·
  <a href="#phone-share-sheet">Use it from your phone</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#design-decisions">Design decisions</a>
</p>

<p align="center"><a href="https://render.com/deploy?repo=https://github.com/divya5-11-04/reel2llm"><img src="https://render.com/images/deploy-to-render-button.svg" alt="Deploy to Render"></a></p>

> **About the live demo:** it runs on Render's free plan (512 MB), so it uses a smaller speech model, skips on-screen text, and sleeps when idle (the first visit takes about a minute to wake). Instagram and YouTube often block downloads from cloud servers, so **upload the video file** if a link fails. Run it locally for the full, fast version.
<p align="center"><a href="docs/linkedin-short.mp4"><b>▶ Watch the 24-second demo</b></a>: share a reel, Claude opens already filled in, Ctrl+V adds the key frames.</p>

---

## The problem

More and more of what people share (recipes, tutorials, news, product tips) lives in short-form video. But LLMs take text and images, not video links. Paste a reel URL into ChatGPT or Claude and you get *"I can't access that link."* The workaround today is screenshots and retyping captions.

## What Reel2LLM does

| | |
|---|---|
| **Share → done** | Install it as an app on your phone, then tap **Share → Reel2LLM** inside Instagram or TikTok. No copying links. |
| **Listens** | Timestamped transcript with Whisper, in 90+ languages, running locally on the server. |
| **Watches** | Scene-change detection picks the frames where something *new* appears, so you get the 9 moments that matter, not 9 random ones. |
| **Reads** | OCR pulls on-screen text (captions, recipe steps, slide text), with repeated text removed. |
| **Packs** | One Markdown prompt + one labelled frames image. Every multimodal model accepts that. |
| **You choose the context** | Checkboxes for details, views & likes, caption, transcript, timestamps, on-screen text and the frames image. An engineer asking about code doesn't need like counts; a creator studying what went viral does. The choice is remembered and the token estimate updates live. |
| **Hands off** | **Open in Claude / ChatGPT / Gemini** in one tap: the prompt is pre-filled and the image is on your clipboard. |
| **Answers** | **Ask Claude** mode streams an answer that cites timestamps like `[00:12]`. |
| **Works everywhere** | Instagram, TikTok, YouTube Shorts, X, Facebook, Threads, Reddit, Vimeo, or upload any video file. |

## How it works

```mermaid
flowchart LR
    A[Link or upload] --> B[yt-dlp download]
    B --> C[ffprobe: validate & limits]
    C --> D[Whisper: transcript]
    C --> E[ffmpeg scene detection]
    E --> F[Frame picker]
    F --> G[RapidOCR: on-screen text]
    D --> H[Context pack<br/>Markdown + frames image]
    G --> H
    H --> I[Copy / Open in any AI]
    H --> J[Ask Claude<br/>streamed answer]
```

Conversions run in a background worker pool; the web app polls for progress (`Downloading → Transcribing → Finding scene changes → Reading on-screen text`). Results, including the source video, are deleted after an hour.

## Design decisions

**One grid image instead of 9 separate frames.** Every chat UI accepts a single pasted image, and it's one action for the user. A 3×3 grid at 360 px per frame keeps detail readable while costing far fewer image tokens than nine full frames. Each tile is numbered and timestamped so the model can line frames up with the transcript.

**Scene detection rather than evenly spaced frames.** Evenly spaced sampling misses fast cuts and wastes frames on long static shots. Reel2LLM runs ffmpeg's scene score on a 160 px downscale (fast), grabs each frame 0.35 s *after* the cut to avoid transition blur, enforces a minimum gap, then tops up with evenly spaced frames if a video has few cuts. See `choose_times()` in [`pipeline.py`](reel2llm/pipeline.py).

**Local Whisper and OCR, not cloud APIs.** No cost per video, no third party sees the content, and it works offline. `faster-whisper` with int8 quantization transcribes a 60 s reel in a few seconds on CPU.

**OCR de-duplication.** Reels keep the same caption on screen for several seconds. Text already seen in an earlier frame is dropped, so the pack lists each new line once.

**Ask Claude: one request, streamed.** The pack and the image go to Claude in a single request with a short system prompt that asks for timestamp citations. Responses stream to the browser. Server-side refusal fallbacks are on, and API errors map to plain-English messages.

**Bring your own key.** The hosted demo can run with a shared, rate-limited key, or none at all. Visitors can add their own Anthropic key, which stays in their browser's localStorage and is sent per request, never stored on the server.

## Phone share sheet

**Android:** open the site in Chrome → menu → **Install app**. Reel2LLM now appears in the share sheet of every app. In Instagram tap **Share → Reel2LLM** and the conversion starts on its own. (This uses the Web Share Target API declared in [`manifest.webmanifest`](static/manifest.webmanifest).)

**iPhone:** iOS doesn't let web apps join the share sheet, so use a Shortcut:
1. Shortcuts app → **+** → *Add Action* → **Receive** *URLs* from **Share Sheet**.
2. Add **URL** → `https://YOUR-DOMAIN/share?url=` then insert the *Shortcut Input* variable at the end.
3. Add **Open URLs**. Name it *Reel2LLM* and turn on **Show in Share Sheet**.

Now **Share → Reel2LLM** works in Instagram on iPhone too.

## Quick start

Requires Python 3.10+ and ffmpeg.

```bash
git clone https://github.com/<you>/reel2llm && cd reel2llm
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                # optional: add ANTHROPIC_API_KEY
python -m reel2llm.server                           # → http://127.0.0.1:5055
```

Or with Docker:

```bash
docker build -t reel2llm .
docker run -p 8000:8000 -e ANTHROPIC_API_KEY=sk-ant-... reel2llm
```

## Deploy

The repo includes a [`Dockerfile`](Dockerfile) (models pre-downloaded into the image, non-root user, health check) and a Render blueprint ([`render.yaml`](render.yaml)). Any Docker host works: Render, Railway, Fly.io, Google Cloud Run.

Give it **at least 1 GB RAM** for Whisper. Instagram often blocks downloads from datacenter IPs without a login; set `YTDLP_COOKIES_FILE` to a cookies.txt from a throwaway account, or rely on file upload, which always works.

## API

| Method | Path | Description |
|---|---|---|
| `POST` | `/api/jobs` | Form data: `url` **or** `file`. Returns `202 {id}` |
| `GET` | `/api/jobs/{id}` | `{status, stage, percent, error, result}` |
| `GET` | `/api/jobs/{id}/files/contact_sheet.png` | Frames image (also `reel_pack.md`, `result.json`, `frames/*.jpg`) |
| `GET` | `/api/jobs/{id}/zip` | Everything in one archive |
| `POST` | `/api/jobs/{id}/ask` | JSON `{question}`, optional `X-Anthropic-Key` header. Streams plain text |
| `GET` | `/share?url=` | Share-sheet entry point |
| `GET` | `/healthz` | Liveness |

`result.json` is structured (`meta`, `transcript[]`, `frames[]` with OCR text), so other tools and agents can use Reel2LLM as a building block.

## Install link and usage stats

Share **`/install?ref=<where>`**, for example `https://reel2llm.onrender.com/install?ref=linkedin`. It opens a page with a one-tap install button (Chrome, Edge, Android) or step-by-step instructions (iPhone), and counts, per `ref`:

| Event | Meaning |
|---|---|
| Opened the install link | Someone opened your link |
| Installed the app | The browser confirmed an install (Chrome, Edge, Android) |
| Opened the installed app | First launch from the home screen or app list. iPhones never report installs, so this is how they're counted |
| Visited the app / Converted a video | Use of the app itself |

See them at **`/stats?token=<STATS_TOKEN>`** (on your own computer, plain `/stats` works). Counts are anonymous: an event name and the `ref`, no names, IPs or cookies, and one visitor can add at most 30 events an hour. On Render's free plan, a restart resets the counts, because there's no disk; set `GOATCOUNTER_CODE` to a free [GoatCounter](https://www.goatcounter.com) site to keep them for good.

## Configuration

All settings are environment variables. See [`.env.example`](.env.example). The main ones: `ANTHROPIC_API_KEY`, `WHISPER_MODEL` (`tiny`…`medium`), `MAX_FRAMES`, `MAX_DURATION_SEC`, `OCR_ENABLED`, `ASK_RATE_PER_HOUR`.

## Testing

```bash
pip install pytest && pytest -q
```

The tests generate their own synthetic video with ffmpeg (coloured scenes plus a tone), so they need no network and no fixtures.

## Limitations & roadmap

- Job state is in memory, so the app runs as a single process. To scale out: Redis + RQ workers and object storage for results; the pipeline functions stay the same.
- Instagram's anti-bot measures change often. yt-dlp keeps up, so keep it updated (`pip install -U yt-dlp`).
- Speaker labels (diarization) and music recognition aren't included yet.
- Next: a browser extension with a **Send to AI** button on reels, and an MCP server so Claude can call Reel2LLM as a tool.

## Responsible use

Reel2LLM is for personal understanding of content you're allowed to view. Respect creators' rights and each platform's terms. Videos are deleted right after processing, and results after an hour.

## License

MIT
