"""'Create clips' tests: upload a video or paste a link, the job runner clips it."""
import zipfile
import io

import pytest
from fastapi.testclient import TestClient

from clipstudio import pipeline
from clipstudio.core.transcribe import FileTranscriber
from clipstudio.dashboard.app import create_app, get_token
from clipstudio.jobs import JobRunner
from tests.sample import make_sample


@pytest.fixture
def create(cfg, tmp_path, monkeypatch):
    cfg.data["paths"]["uploads"] = str(tmp_path / "uploads")
    cfg.data["paths"]["health"] = str(tmp_path / "health.json")
    sample = make_sample(tmp_path / "sample")
    # No real speech-to-text in tests: the sample's word timings stand in for it.
    monkeypatch.setattr(pipeline, "make_transcriber", lambda cfg, words_file=None: FileTranscriber(sample["words"]))
    client = TestClient(create_app(cfg, start_jobs=False))
    client.headers["x-token"] = get_token(cfg)
    return client, cfg, sample


def run_queued(cfg):
    """Runs every queued job right here (the real runner does this in a thread)."""
    runner = JobRunner(cfg, log=lambda *_: None)
    from clipstudio.core import db as dbmod
    conn = dbmod.connect(cfg.path("paths.database", "data/studio.db"))
    while row := conn.execute("SELECT * FROM jobs WHERE status = 'queued' ORDER BY id LIMIT 1").fetchone():
        runner.run_job(conn, row)
    conn.close()


def test_upload_is_clipped_with_captions_and_downloadable(create):
    client, cfg, sample = create
    with open(sample["video"], "rb") as f:
        r = client.post("/api/jobs/upload", files={"file": ("my stream.mp4", f, "video/mp4")},
                        data={"language": "en", "finder": "auto", "max_clips": "2"})
    assert r.status_code == 200, r.text
    jobs = client.get("/api/jobs").json()
    assert jobs[0]["status"] == "queued" and jobs[0]["title"] == "my stream.mp4"

    run_queued(cfg)
    job = client.get("/api/jobs").json()[0]
    assert job["status"] == "done", job["message"]
    assert job["progress"] == 100
    assert 1 <= len(job["clips"]) <= 2

    clip = job["clips"][0]
    video = client.get(f"/api/clips/{clip['id']}/download")
    assert video.status_code == 200
    assert "attachment" in video.headers["content-disposition"]
    assert video.content[4:8] == b"ftyp"                     # a real MP4

    z = client.get(f"/api/jobs/{job['id']}/zip")
    assert z.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
    assert len(names) == len(job["clips"]) and all(n.endswith(".mp4") for n in names)


def test_upload_rejects_non_videos_and_bad_options(create):
    client, _, _ = create
    r = client.post("/api/jobs/upload", files={"file": ("notes.txt", b"hello", "text/plain")})
    assert r.status_code == 400 and "video" in r.json()["error"]
    r = client.post("/api/jobs/upload", files={"file": ("a.mp4", b"x", "video/mp4")}, data={"language": "fr"})
    assert r.status_code == 400
    assert client.get("/api/jobs").json() == []


def test_upload_size_limit(create):
    client, cfg, _ = create
    cfg.data.setdefault("create", {})["max_upload_gb"] = 0.000001     # 1 KB
    r = client.post("/api/jobs/upload", files={"file": ("big.mp4", b"x" * 5000, "video/mp4")})
    assert r.status_code == 400 and "bigger" in r.json()["error"]
    assert not list(cfg.path("paths.uploads", "data/uploads").glob("*"))             # the partial file is removed


def test_links_become_jobs_and_live_links_are_watched(create):
    client, _, _ = create
    r = client.post("/api/jobs/link", json={"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "max_clips": 3,
                                            "start": "1:00", "end": "5:00"})
    assert r.status_code == 200, r.text
    assert r.json()["live"] is False
    r = client.post("/api/jobs/link", json={"url": "https://www.twitch.tv/somestreamer"})
    assert r.json()["live"] is True
    jobs = client.get("/api/jobs").json()
    assert [j["status"] for j in jobs] == ["watching", "queued"]
    assert jobs[1]["max_clips"] == 3
    assert client.post("/api/jobs/link", json={"url": "hello"}).status_code == 400
    assert client.post("/api/jobs/link", json={"url": "https://youtu.be/dQw4w9WgXcQ", "start": "soon"}).status_code == 400


def test_a_failed_job_does_not_stop_the_runner(create, monkeypatch):
    client, cfg, sample = create
    with open(sample["video"], "rb") as f:
        client.post("/api/jobs/upload", files={"file": ("a.mp4", f, "video/mp4")})
    with open(sample["video"], "rb") as f:
        client.post("/api/jobs/upload", files={"file": ("b.mp4", f, "video/mp4")})
    real = JobRunner.process
    calls = []

    def flaky(self, row, progress):
        calls.append(row["id"])
        if len(calls) == 1:
            raise RuntimeError("download broke")
        return real(self, row, progress)

    monkeypatch.setattr(JobRunner, "process", flaky)
    run_queued(cfg)
    jobs = {j["title"]: j for j in client.get("/api/jobs").json()}
    assert jobs["a.mp4"]["status"] == "failed" and "download broke" in jobs["a.mp4"]["message"]
    assert jobs["b.mp4"]["status"] == "done"
