"""HTTP API + static web app."""
from __future__ import annotations

import hmac
import html
import io
import logging
import re
import threading
import time
import zipfile
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import quote

from flask import Flask, Response, abort, jsonify, redirect, request, send_file, send_from_directory, stream_with_context

from . import __version__, config, pipeline
from .ask import AskError, has_server_key, stream_answer
from .jobs import JobStore
from .stats import EVENTS, Stats
from .pipeline import DEFAULT_SECTIONS, SECTIONS, Frame, build_markdown, extract_url

STATIC = Path(__file__).resolve().parent.parent / "static"
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".3gp"}
BROWSERS = {"chrome", "edge", "firefox", "brave", "safari", "opera"}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def create_app(store: JobStore | None = None, stats: Stats | None = None) -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = config.MAX_UPLOAD_MB * 1024 * 1024
    jobs = store or JobStore()
    if store is None:  # real server, not tests: load models now, in the background
        threading.Thread(target=pipeline.warm_up, daemon=True).start()
    ask_log: dict[str, deque] = defaultdict(deque)
    ask_lock = threading.Lock()
    stats = stats or Stats()
    event_log: dict[str, deque] = defaultdict(deque)

    # ------------------------------------------------------------ pages

    @app.get("/")
    def index():
        return send_from_directory(STATIC, "index.html")

    @app.get("/install")
    def install_page():
        """The link to share: /install?ref=linkedin. Install button + per-device steps."""
        return send_from_directory(STATIC, "install.html")

    @app.get("/stats")
    def stats_page():
        if config.STATS_TOKEN:
            if not hmac.compare_digest(request.args.get("token", ""), config.STATS_TOKEN):
                abort(404)
        elif request.remote_addr not in {"127.0.0.1", "::1"}:
            abort(404)  # no token set: only viewable on the machine running the server
        s = stats.summary()
        if request.args.get("format") == "json":
            return s
        refs = sorted({r for c in s["by_source"].values() for r in c})
        head = "".join(f"<th>{html.escape(r)}</th>" for r in refs)
        rows = "".join(
            f"<tr><td>{html.escape(s['labels'][e])}</td><td><b>{s['totals'][e]}</b></td>"
            + "".join(f"<td>{s['by_source'][e].get(r, 0)}</td>" for r in refs) + "</tr>" for e in EVENTS)
        return (f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                f"<title>Reel2LLM stats</title><style>body{{font:15px system-ui;background:#0e0f13;color:#eee;"
                f"padding:24px}}table{{border-collapse:collapse}}td,th{{padding:8px 14px;border-bottom:1px solid #333;"
                f"text-align:left}}th{{color:#aaa;font-weight:600}}</style><h2>Reel2LLM usage</h2>"
                f"<p style=color:#999>Counting since {html.escape(s['since'] or '?')}. Columns are where people came "
                f"from (the ?ref= in your link).</p><table><tr><th>Event</th><th>Total</th>{head}</tr>{rows}</table>")

    @app.get("/share")
    def share():
        """PWA share target: Android's share sheet sends ?url=&text=&title=."""
        link = request.args.get("url") or extract_url(request.args.get("text", "")) or \
            extract_url(request.args.get("title", ""))
        return redirect(f"/?u={quote(link, safe='')}" if link else "/")

    @app.get("/<path:name>")
    def static_files(name):
        if name in {"sw.js", "manifest.webmanifest"}:
            resp = send_from_directory(STATIC, name)
            resp.headers["Cache-Control"] = "no-cache"
            return resp
        return send_from_directory(STATIC, name)

    @app.get("/healthz")
    def health():
        return {"ok": True, "version": __version__}

    # ------------------------------------------------------------ API

    @app.post("/api/event")
    def event():
        body = request.get_json(silent=True) or {}
        ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()
        now = time.time()
        with ask_lock:  # max 30 events per visitor per hour, so nobody can inflate the counts
            q = event_log[ip]
            while q and q[0] < now - 3600:
                q.popleft()
            if len(q) >= 30:
                return "", 204
            q.append(now)
        stats.record(str(body.get("event", "")), str(body.get("ref", "")))
        return "", 204

    @app.get("/api/config")
    def api_config():
        return {
            "version": __version__,
            "server_key": has_server_key(),
            "user_keys": config.ALLOW_USER_API_KEYS,
            "browser_cookies": config.ALLOW_BROWSER_COOKIES,
            "max_upload_mb": config.MAX_UPLOAD_MB,
            "max_duration_sec": config.MAX_DURATION_SEC,
            "model": config.CLAUDE_MODEL,
            "sections": [{"key": k, "label": l, "hint": h, "default": on} for k, (l, h, on) in SECTIONS.items()
                         if k != "ocr" or config.OCR_ENABLED],
        }

    @app.post("/api/jobs")
    def create_job():
        upload = request.files.get("file")
        url = (request.form.get("url") or "").strip()
        if not upload and not url:
            return jsonify(error="Paste a link or choose a video file."), 400
        if url and not upload:
            url = extract_url(url) or url
        browser = request.form.get("cookies_browser") or None
        if browser and browser not in BROWSERS:
            browser = None

        if url and not (upload and upload.filename) and (same := jobs.find_url(url)):
            return jsonify(id=same.id, cached=True), 202
        job = jobs.new()
        kwargs: dict = {"cookies_browser": browser}
        if upload and upload.filename:
            ext = Path(upload.filename).suffix.lower()
            if ext not in VIDEO_EXT:
                return jsonify(error=f"'{ext or 'that'}' files aren't supported. Use MP4, MOV or WEBM."), 400
            safe = re.sub(r"[^\w.\- ]", "_", Path(upload.filename).name)[:80]
            path = job.dir / f"upload__{safe}"
            upload.save(path)
            kwargs["upload"] = path
        else:
            kwargs["url"] = url
        jobs.submit(job, **kwargs)
        return jsonify(id=job.id), 202

    @app.get("/api/jobs/<job_id>")
    def job_status(job_id):
        job = jobs.get(job_id) or abort(404)
        return job.public()

    @app.get("/api/jobs/<job_id>/files/<path:name>")
    def job_file(job_id, name):
        job = jobs.get(job_id) or abort(404)
        if not re.fullmatch(r"(contact_sheet\.png|reel_pack\.md|result\.json|frames/frame_\w+\.jpg)", name):
            abort(404)
        return send_from_directory(job.dir, name)

    def parse_include(raw) -> set[str]:
        if raw is None:
            return set(DEFAULT_SECTIONS)
        items = raw.split(",") if isinstance(raw, str) else raw
        return {str(i).strip() for i in items} & SECTIONS.keys()

    def pack_for(job, include: set[str]) -> str:
        r = job.result
        frames = [Frame(time=f["time"], path=f["path"], text=f.get("text", "")) for f in r["frames"]]
        return build_markdown(r["meta"], r["transcript"], frames,
                              scene_based=r["meta"].get("scene_based", True), include=include)

    @app.get("/api/jobs/<job_id>/pack")
    def job_pack(job_id):
        """The context pack with only the sections the user ticked: ?include=details,transcript,..."""
        job = jobs.get(job_id) or abort(404)
        if job.status != "done":
            abort(409)
        include = parse_include(request.args.get("include"))
        return Response(pack_for(job, include), mimetype="text/markdown; charset=utf-8")

    @app.get("/api/jobs/<job_id>/zip")
    def job_zip(job_id):
        job = jobs.get(job_id) or abort(404)
        if job.status != "done":
            abort(409)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for name in ("reel_pack.md", "contact_sheet.png", "result.json"):
                z.write(job.dir / name, name)
            for f in sorted((job.dir / "frames").glob("*.jpg")):
                z.write(f, f"frames/{f.name}")
        buf.seek(0)
        return send_file(buf, download_name=f"reel2llm_{job_id}.zip", as_attachment=True)

    @app.post("/api/jobs/<job_id>/ask")
    def ask(job_id):
        job = jobs.get(job_id) or abort(404)
        if job.status != "done":
            return jsonify(error="The video is still processing."), 409
        body_json = request.get_json(silent=True) or {}
        question = (body_json.get("question") or "").strip()
        include = parse_include(body_json.get("include"))
        if not question:
            return jsonify(error="Type a question first."), 400
        if len(question) > 2000:
            return jsonify(error="Keep the question under 2000 characters."), 400

        user_key = request.headers.get("X-Anthropic-Key", "").strip() or None
        if user_key and not config.ALLOW_USER_API_KEYS:
            user_key = None
        if not user_key:
            if not has_server_key():
                return jsonify(error="No Claude API key on this server. Add your own key in Settings.", need_key=True), 401
            ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()
            now = time.time()
            with ask_lock:
                q = ask_log[ip]
                while q and q[0] < now - 3600:
                    q.popleft()
                if len(q) >= config.ASK_RATE_PER_HOUR:
                    return jsonify(error="Hourly limit reached for the shared key. Add your own key in Settings.",
                                   need_key=True), 429
                q.append(now)

        gen = stream_answer(job.dir, question, pack_for(job, include), "frames" in include, user_key)
        try:  # surface auth/credit errors as JSON before we start streaming
            first = next(gen)
        except StopIteration:
            first = ""
        except AskError as e:
            return jsonify(error=str(e)), 502

        def body():
            yield first
            try:
                yield from gen
            except AskError as e:
                yield f"\n\n_{e}_"

        return Response(stream_with_context(body()), mimetype="text/plain; charset=utf-8",
                        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"})

    @app.errorhandler(413)
    def too_big(_):
        return jsonify(error=f"That file is over {config.MAX_UPLOAD_MB} MB."), 413

    return app


if __name__ == "__main__":  # production: gunicorn "reel2llm.server:create_app()"
    import os
    port = int(os.getenv("PORT", "5055"))
    print(f"Reel2LLM running at http://127.0.0.1:{port}")
    create_app().run(host=os.getenv("HOST", "127.0.0.1"), port=port, threaded=True)
