import json
import subprocess
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from reel2llm import pipeline
from reel2llm.pipeline import Frame, choose_times, extract_url, platform_for


# ------------------------------------------------------------------ fixtures

@pytest.fixture(scope="session")
def video(tmp_path_factory) -> Path:
    """6 s synthetic clip: three solid-colour scenes (two hard cuts at 2 s and 4 s) plus a tone."""
    out = tmp_path_factory.mktemp("media") / "clip.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "color=c=red:s=360x640:d=2:r=25",
        "-f", "lavfi", "-i", "color=c=blue:s=360x640:d=2:r=25",
        "-f", "lavfi", "-i", "color=c=green:s=360x640:d=2:r=25",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
        "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
        "-map", "[v]", "-map", "3:a", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-shortest", str(out),
    ], check=True)
    return out


# ------------------------------------------------------------------ pure functions

@pytest.mark.parametrize("text,expected", [
    ("Check this out! https://www.instagram.com/reel/ABC123/?igsh=xyz", "https://www.instagram.com/reel/ABC123/?igsh=xyz"),
    ("https://vm.tiktok.com/ZM123/.", "https://vm.tiktok.com/ZM123/"),
    ("no link here", None),
])
def test_extract_url(text, expected):
    assert extract_url(text) == expected


@pytest.mark.parametrize("url,name", [
    ("https://www.instagram.com/reel/x", "Instagram"),
    ("https://m.tiktok.com/@a/video/1", "TikTok"),
    ("https://youtu.be/abc", "YouTube"),
    ("https://x.com/a/status/1", "X"),
    ("https://evil-instagram.com/reel/x", None),
])
def test_platform_for(url, name):
    assert platform_for(url) == name


def test_choose_times_uses_cuts_and_respects_limits():
    times = choose_times(30.0, [5.0, 12.0, 12.1, 20.0], n=9)
    assert len(times) == 9
    assert times == sorted(times)
    assert all(0 <= t <= 30 for t in times)
    assert any(abs(t - 5.35) < 0.01 for t in times)           # frame just after each cut
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert min(gaps) >= 30 / (9 * 2.5) - 1e-6                 # no near-duplicate frames


def test_choose_times_with_many_cuts_keeps_spread():
    times = choose_times(60.0, [i * 0.9 for i in range(1, 60)], n=9)
    assert len(times) == 9
    assert times[-1] - times[0] > 40


def test_choose_times_zero_duration():
    assert choose_times(0, []) == [0.0]


def test_markdown_sections():
    md = pipeline.build_markdown(
        {"source": "x.mp4", "platform": "Instagram", "duration": 65, "caption": "hello #tag", "creator": "chef"},
        [{"start": 1.2, "end": 2, "text": "Hi there"}],
        [Frame(time=0.3, path="a.jpg", text="STEP 1"), Frame(time=10, path="b.jpg")],
    )
    for needle in ("Instagram video", "**Creator:** chef", "## Caption", "[00:01] Hi there",
                   '"STEP 1"', "2. **00:10**", "**My question:**", "**Length:** 01:05"):
        assert needle in md


# ------------------------------------------------------------------ media stages

def test_probe(video):
    info = pipeline.probe(video)
    assert 5.5 < info["duration"] < 6.5 and info["has_audio"]


def test_probe_rejects_long_video(video, monkeypatch):
    monkeypatch.setattr(pipeline.config, "MAX_DURATION_SEC", 3)
    with pytest.raises(pipeline.PipelineError, match="limit"):
        pipeline.probe(video)


def test_scene_changes_finds_the_cuts(video):
    cuts = pipeline.scene_changes(video)
    assert any(abs(c - 2) < 0.2 for c in cuts) and any(abs(c - 4) < 0.2 for c in cuts)


def test_ocr_reads_text(tmp_path):
    img = Image.new("RGB", (720, 400), "white")
    ImageDraw.Draw(img).text((40, 150), "ADD TWO EGGS", fill="black", font=ImageFont.load_default(size=72))
    p = tmp_path / "f.jpg"
    img.save(p)
    frames = [Frame(time=0, path=str(p)), Frame(time=1, path=str(p))]
    pipeline.ocr_frames(frames)
    assert "EGGS" in frames[0].text.upper()
    assert frames[1].text == ""                                # repeated text is reported once


def test_process_end_to_end(video, tmp_path):
    job = tmp_path / "job"
    job.mkdir()
    upload = job / "upload__clip.mp4"
    upload.write_bytes(video.read_bytes())
    stages = []
    result = pipeline.process(job, upload=upload, progress=lambda s, p: stages.append(p))

    assert stages == sorted(stages)                            # progress only moves forward
    assert 3 <= len(result.frames) <= 9
    assert (job / "contact_sheet.png").exists() and (job / "reel_pack.md").exists()
    assert not upload.exists()                                 # source video deleted after processing
    data = json.loads((job / "result.json").read_text(encoding="utf-8"))
    assert data["meta"]["source"] == "clip.mp4"
    assert "No speech detected" in result.markdown             # a pure tone has no words


# ------------------------------------------------------------------ HTTP API

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    from reel2llm.jobs import JobStore
    from reel2llm.server import create_app
    from reel2llm.stats import Stats
    app = create_app(JobStore(root=tmp_path, workers=1), stats=Stats(tmp_path / "stats.json"))
    return app.test_client()


def wait(client, job_id, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{job_id}").get_json()
        if j["status"] in {"done", "error"}:
            return j
        time.sleep(0.3)
    raise TimeoutError


def test_api_full_flow(client, video):
    with open(video, "rb") as f:
        r = client.post("/api/jobs", data={"file": (f, "my clip.mp4")}, content_type="multipart/form-data")
    assert r.status_code == 202
    job_id = r.get_json()["id"]
    j = wait(client, job_id)
    assert j["status"] == "done", j["error"]
    assert client.get(f"/api/jobs/{job_id}/files/contact_sheet.png").status_code == 200
    frame = j["result"]["frames"][0]["path"]
    assert client.get(f"/api/jobs/{job_id}/files/frames/{frame}").status_code == 200
    assert client.get(f"/api/jobs/{job_id}/files/../../secret").status_code == 404
    z = client.get(f"/api/jobs/{job_id}/zip")
    assert z.status_code == 200 and z.data[:2] == b"PK"

    r = client.post(f"/api/jobs/{job_id}/ask", json={"question": "What happens?"})
    assert r.status_code == 401 and r.get_json()["need_key"]    # no server key, no user key


def test_api_validation(client):
    assert client.post("/api/jobs", data={}).status_code == 400
    r = client.post("/api/jobs", data={"file": (open(__file__, "rb"), "notes.txt")}, content_type="multipart/form-data")
    assert r.status_code == 400
    assert client.get("/api/jobs/doesnotexist").status_code == 404


def test_share_target_redirect(client):
    r = client.get("/share?text=Look%20https://www.instagram.com/reel/ABC/%20wow")
    assert r.status_code == 302 and "u=https%3A%2F%2Fwww.instagram.com%2Freel%2FABC%2F" in r.location
    assert client.get("/share").location == "/"


def test_static_and_health(client):
    assert client.get("/healthz").get_json()["ok"]
    assert b"Reel2LLM" in client.get("/").data
    assert client.get("/manifest.webmanifest").status_code == 200
    assert client.get("/api/config").get_json()["server_key"] is False


# ------------------------------------------------------------------ choosing what to pass on

META = {"source": "x", "platform": "TikTok", "duration": 20, "caption": "cap #tag", "creator": "dev",
        "likes": 12000, "views": 99000}
TRANSCRIPT = [{"start": 3, "end": 4, "text": "Use a hash map."}]
FRAMES = [Frame(time=1, path="a.jpg", text="O(n) LOOKUP")]


def test_engagement_is_off_by_default():
    md = pipeline.build_markdown(META, TRANSCRIPT, FRAMES)
    assert "Likes" not in md and "Views" not in md
    md = pipeline.build_markdown(META, TRANSCRIPT, FRAMES, include={"engagement"})
    assert "**Likes:** 12,000" in md and "**Views:** 99,000" in md


def test_sections_can_be_dropped():
    md = pipeline.build_markdown(META, TRANSCRIPT, FRAMES, include={"transcript"})
    assert "Use a hash map." in md and "[00:03]" not in md          # no timestamps unless ticked
    for gone in ("## Caption", "## Details", "## Key frames", "O(n) LOOKUP", "attached"):
        assert gone not in md


def test_ocr_without_frames_image_gets_its_own_section():
    md = pipeline.build_markdown(META, TRANSCRIPT, FRAMES, include={"ocr", "timestamps"})
    assert "## On-screen text" in md and "[00:01] O(n) LOOKUP" in md and "## Key frames" not in md


def test_unknown_sections_are_ignored():
    md = pipeline.build_markdown(META, [], [], include={"bogus"})
    assert md.startswith("# Context pack: TikTok video") and "**My question:**" in md


def test_pack_endpoint_respects_include(client, video):
    with open(video, "rb") as f:
        job_id = client.post("/api/jobs", data={"file": (f, "c.mp4")}, content_type="multipart/form-data").get_json()["id"]
    assert wait(client, job_id)["status"] == "done"
    full = client.get(f"/api/jobs/{job_id}/pack").get_data(as_text=True)
    lean = client.get(f"/api/jobs/{job_id}/pack?include=transcript").get_data(as_text=True)
    assert "## Key frames" in full and "## Key frames" not in lean and len(lean) < len(full)
    sections = client.get("/api/config").get_json()["sections"]
    assert {s["key"] for s in sections} >= {"engagement", "transcript", "frames"}


def test_intro_only_mentions_what_is_there():
    md = pipeline.build_markdown({"source": "x", "platform": ""}, TRANSCRIPT, [Frame(time=0, path="a.jpg")],
                                 include={"transcript", "ocr"})
    assert "here is what's in it: a transcript of the audio." in md


def test_url_key_ignores_tracking():
    from reel2llm.jobs import url_key
    assert url_key("https://www.instagram.com/reel/ABC/?igsh=xyz") == url_key("https://instagram.com/reel/ABC")
    assert url_key("https://instagram.com/reel/ABC") != url_key("https://instagram.com/reel/XYZ")


def test_same_link_reuses_job(tmp_path):
    from reel2llm.jobs import JobStore
    store = JobStore(root=tmp_path, workers=1)
    job = store.new(); job.url = "instagram.com/reel/ABC"; job.status = "done"
    assert store.find_url("https://www.instagram.com/reel/ABC/?igsh=1") is job
    job.status = "error"
    assert store.find_url("https://instagram.com/reel/ABC") is None


def test_stats_counts_by_source(tmp_path):
    from reel2llm.stats import Stats, clean_ref
    st = Stats(tmp_path / "s.json")
    assert st.record("installed", "LinkedIn") and st.record("installed", "linkedin") and st.record("installed", None)
    assert not st.record("hack", "x")  # unknown events are ignored
    s = st.summary()
    assert s["totals"]["installed"] == 3 and s["by_source"]["installed"] == {"linkedin": 2, "direct": 1}
    assert Stats(tmp_path / "s.json").summary()["totals"]["installed"] == 3  # saved to disk
    assert clean_ref("<script>") == "script" and clean_ref("") == "direct"


def test_event_endpoint_and_private_stats(client, monkeypatch):
    from reel2llm import config
    for _ in range(3):
        assert client.post("/api/event", json={"event": "install_page", "ref": "linkedin"}).status_code == 204
    page = client.get("/stats", environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert page.status_code == 200 and b"linkedin" in page.data
    assert client.get("/stats", environ_base={"REMOTE_ADDR": "8.8.8.8"}).status_code == 404  # not public
    monkeypatch.setattr(config, "STATS_TOKEN", "s3cret")
    assert client.get("/stats?token=nope").status_code == 404
    j = client.get("/stats?token=s3cret&format=json").get_json()
    assert j["totals"]["install_page"] == 3


def test_event_rate_limit(client):
    for _ in range(40):
        client.post("/api/event", json={"event": "installed", "ref": "x"})
    j = client.get("/stats?format=json", environ_base={"REMOTE_ADDR": "127.0.0.1"}).get_json()
    assert j["totals"]["installed"] == 30  # one visitor can't inflate the count


def test_install_page(client):
    r = client.get("/install?ref=linkedin")
    assert r.status_code == 200 and b"Install Reel2LLM" in r.data
