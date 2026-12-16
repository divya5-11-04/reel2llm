"""Background job queue: conversions run off the request thread, the UI polls for progress.

State lives in memory plus each job's folder. Run one server process (gunicorn -w 1 --threads N);
for several machines, swap this for Redis + RQ - the pipeline functions don't change.
"""
from __future__ import annotations

import logging
import secrets
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from . import config
from .pipeline import PipelineError, process

log = logging.getLogger("reel2llm.jobs")


@dataclass
class Job:
    id: str
    dir: Path
    status: str = "queued"          # queued | running | done | error
    stage: str = "Waiting in line"
    percent: int = 0
    error: str = ""
    result: dict | None = None
    created: float = field(default_factory=time.time)
    url: str = ""

    def public(self) -> dict:
        return {"id": self.id, "status": self.status, "stage": self.stage, "percent": self.percent,
                "error": self.error, "result": self.result}


def url_key(url: str) -> str:
    """Same reel, same key: ignore tracking params (?igsh=...), 'www.', and trailing slashes."""
    if not url:
        return ""
    u = urlsplit(url.strip())
    return (u.netloc.lower().removeprefix("www.") + u.path.rstrip("/")) or url


class JobStore:
    def __init__(self, root: Path = config.DATA_DIR, workers: int = config.WORKERS):
        self.root = root / "jobs"
        self.root.mkdir(parents=True, exist_ok=True)
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="pipeline")
        threading.Thread(target=self._janitor, daemon=True).start()

    def new(self) -> Job:
        job_id = secrets.token_urlsafe(9).replace("-", "a").replace("_", "b")
        job = Job(id=job_id, dir=self.root / job_id)
        job.dir.mkdir()
        with self.lock:
            self.jobs[job_id] = job
        return job

    def get(self, job_id: str) -> Job | None:
        if not job_id.isalnum():
            return None
        return self.jobs.get(job_id)

    def find_url(self, url: str) -> Job | None:
        """A finished or in-progress job for the same link, so sharing a reel twice is instant."""
        key = url_key(url)
        with self.lock:
            for job in self.jobs.values():
                meta = (job.result or {}).get("meta", {})
                known = {job.url, url_key(meta.get("source", "")), url_key(meta.get("canonical", ""))}
                if job.status in ("queued", "running", "done") and key in known:
                    return job
        return None

    def submit(self, job: Job, **kwargs) -> None:
        if kwargs.get("url"):
            job.url = url_key(kwargs["url"])
        self.pool.submit(self._run, job, kwargs)

    def _run(self, job: Job, kwargs: dict) -> None:
        def progress(stage: str, pct: int) -> None:
            job.stage, job.percent = stage, pct

        job.status = "running"
        started = time.time()
        try:
            result = process(job.dir, progress=progress, **kwargs)
            job.result = result.to_json()
            job.status, job.stage, job.percent = "done", "Done", 100
            log.info("job %s done in %.1fs", job.id, time.time() - started)
        except PipelineError as e:
            job.status, job.error = "error", str(e)
            log.info("job %s failed: %s", job.id, e)
        except Exception:  # unexpected: log the traceback, show a generic message
            job.status, job.error = "error", "Something went wrong while processing this video."
            log.exception("job %s crashed", job.id)

    def _janitor(self) -> None:
        """Delete results older than JOB_TTL_MINUTES, including folders left by a previous run."""
        while True:
            cutoff = time.time() - config.JOB_TTL_MINUTES * 60
            with self.lock:
                for job_id in [j for j, job in self.jobs.items() if job.created < cutoff]:
                    del self.jobs[job_id]
            for d in self.root.iterdir():
                if d.is_dir() and d.name not in self.jobs and d.stat().st_mtime < cutoff:
                    shutil.rmtree(d, ignore_errors=True)
            time.sleep(300)
