"""CLIP wiring. Most tests use a stand-in encoder; the last one needs the real model."""

import io
import os
import sqlite3
from pathlib import Path

import cv2
import numpy as np
import pytest

from mediatrace import clip, demo, visual
from mediatrace.cli import main
from mediatrace.intake import parse_claim
from mediatrace.models import MediaTraceError
from mediatrace.pipeline import run
from mediatrace.vault import Vault


def fake_embed(rgb, _home, count=6):
    """Every picture looks the same to this encoder, so only geometry can tell them apart."""
    return np.tile(np.eye(1, 512, dtype=np.float32), (count, 1))


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIATRACE_HOME", str(tmp_path / "v"))
    vault = Vault()
    clip.model_path(vault.home).parent.mkdir()
    clip.model_path(vault.home).write_bytes(b"stand-in")
    monkeypatch.setattr(clip, "embed", fake_embed)
    return vault


def check(vault, tmp_path, rgb, name, **claim):
    path = tmp_path / name
    path.write_bytes(demo.jpeg_bytes(rgb, 85))
    return run(vault, path, name, parse_claim(**claim))


def hard_crop(rgb):
    return cv2.resize(rgb[300:560, 400:790], None, fx=1.6, fy=1.6, interpolation=cv2.INTER_CUBIC)


def finding(record, title):
    return next((f for f in record.findings if f["title"] == title), None)


def test_confirmed_crop_with_new_date_is_a_warning(vault, tmp_path):
    rgb = demo.scene(1)
    check(vault, tmp_path, rgb, "first.jpg", date="2019-08-14")
    record = check(vault, tmp_path, hard_crop(rgb), "crop.jpg", date="2026-12-30")
    assert "points line up" in finding(record, "Looks like media filed with a different story")["detail"]
    assert record.count("contradiction") == 0


def test_clip_alone_is_never_evidence(vault, tmp_path):
    check(vault, tmp_path, demo.scene(1), "first.jpg", date="2019-08-14")
    record = check(vault, tmp_path, demo.scene(2), "other.jpg", date="2026-12-30")
    assert finding(record, "Similar-looking item in your vault")["level"] == "info"
    assert record.count("warning") == record.count("contradiction") == 0


def test_without_the_model_everything_else_runs(vault, tmp_path):
    clip.model_path(vault.home).unlink()
    record = check(vault, tmp_path, demo.scene(1), "a.jpg")
    assert {r["analyzer"]: r["status"] for r in record.results}["clip"] == "skipped"
    assert all(r["status"] != "error" for r in record.results)


def test_clip_crash_keeps_exact_matches(vault, tmp_path, monkeypatch):
    check(vault, tmp_path, demo.scene(1), "a.jpg", date="2019-01-01")

    def broken(*_args):
        raise RuntimeError("boom")

    monkeypatch.setattr(visual, "search", broken)
    record = check(vault, tmp_path, demo.scene(1), "b.jpg", date="2026-12-30")
    assert record.count("contradiction") == 1


def test_older_items_are_indexed_once_and_verify_stays_clean(vault, tmp_path):
    model = clip.model_path(vault.home)
    model.unlink()
    check(vault, tmp_path, demo.scene(1), "a.jpg")
    assert visual.index_missing(vault) == (1, [])
    assert visual.index_missing(vault) == (0, [])
    assert vault.verify() == []


def test_changed_model_file_is_refused(vault):
    clip._load.cache_clear()
    with pytest.raises(MediaTraceError, match="was changed"):
        clip._load(clip.model_path(vault.home))


@pytest.mark.parametrize("payload", [b"not the model", b"x" * 300])
def test_bad_download_installs_nothing(tmp_path, monkeypatch, payload):
    monkeypatch.setattr(clip.urllib.request, "urlopen", lambda *_a, **_k: io.BytesIO(payload))
    monkeypatch.setattr(clip, "MODEL_BYTES", 200)
    with pytest.raises(MediaTraceError, match="Nothing was installed"):
        clip.install(tmp_path)
    assert list((tmp_path / "models").iterdir()) == []


def test_offline_download_gives_a_clear_error(tmp_path, monkeypatch, capsys):
    def offline(*_args, **_kwargs):
        raise OSError("no network")

    monkeypatch.setenv("MEDIATRACE_HOME", str(tmp_path))
    monkeypatch.setattr(clip.urllib.request, "urlopen", offline)
    assert main(["clip"]) == 2
    assert "Could not download the model" in capsys.readouterr().err


def test_geometry_accepts_edits_and_rejects_strangers():
    rgb = demo.scene(1)
    assert clip.shared_points(hard_crop(rgb), rgb)
    assert clip.shared_points(hard_crop(rgb)[:, ::-1].copy(), rgb)
    assert not clip.shared_points(demo.scene(2), rgb)
    assert not clip.shared_points(np.full((300, 300, 3), 9, np.uint8), rgb)


# --- regressions found in review -------------------------------------------
def with_banner(rgb):
    strip = demo.scene(9, (rgb.shape[1], 140))
    return np.vstack([rgb[:-140], strip])


def test_same_news_banner_does_not_confirm_different_scenes(vault, tmp_path):
    check(vault, tmp_path, with_banner(demo.scene(1)), "a.jpg", date="2019-08-14")
    record = check(vault, tmp_path, with_banner(demo.scene(2)), "b.jpg", date="2026-12-30")
    assert record.count("warning") == record.count("contradiction") == 0


@pytest.mark.parametrize("page", [246, 18])
def test_crop_on_a_plain_page_is_confirmed(page):
    """The page covers the rest of the original; that is not a mismatch."""
    shot = demo.screenshot_of_crop(demo.scene(1))
    shot = np.where(shot == 246, page, shot).astype(np.uint8)
    assert clip.shared_points(shot, demo.scene(1))


def test_damaged_vectors_and_pictures_do_not_stop_the_search(vault, tmp_path):
    rgb = demo.scene(1)
    check(vault, tmp_path, rgb, "good.jpg", date="2019-08-14")
    for seed in (3, 4):
        check(vault, tmp_path, demo.scene(seed), f"{seed}.jpg")
    _, third, fourth = reversed(vault.recent())
    with sqlite3.connect(vault.home / "vault.db") as db:
        db.execute("UPDATE embeddings SET vectors = x'010203' WHERE media_id = ?", (third.id,))
    (vault.evidence_dir / f"{fourth.sha256}.jpg").write_bytes(b"broken")
    record = check(vault, tmp_path, hard_crop(rgb), "crop.jpg", date="2026-12-30")
    assert all(r["status"] == "ok" for r in record.results)
    assert finding(record, "Looks like media filed with a different story")


def test_second_best_video_frame_can_confirm(vault, monkeypatch):
    frames = {"frame_001.jpg": demo.scene(5), "frame_002.jpg": demo.scene(1)}
    scores = {"frame_001.jpg": 0.97, "frame_002.jpg": 0.90}
    monkeypatch.setattr(vault, "embeddings", lambda: [("old", name, name) for name in frames])
    monkeypatch.setattr(vault, "picture_path", lambda _id, name: name)
    monkeypatch.setattr(clip, "similarity", lambda _own, stored: scores[stored])
    monkeypatch.setattr(visual, "load_picture", lambda name: frames[name])
    found = visual.search(vault, {"original": hard_crop(demo.scene(1))}, {"original": None}, set())
    assert found["old"].kind == "similar"


def test_missing_evidence_is_reported_not_counted(vault, tmp_path):
    clip.model_path(vault.home).unlink()
    record = check(vault, tmp_path, demo.scene(1), "a.jpg")
    (vault.evidence_dir / f"{record.sha256}.jpg").unlink()
    assert visual.index_missing(vault) == (0, ["a.jpg"])


REAL_HOME = Path(os.environ.get("MEDIATRACE_TEST_MODEL_HOME", "mediatrace_data")).resolve()


@pytest.mark.skipif(not clip.model_path(REAL_HOME).exists(), reason="run: python -m mediatrace clip")
def test_real_model_ranks_the_true_source_first():
    clip._load.cache_clear()
    rgb = demo.scene(1)
    own = clip.embed(hard_crop(rgb), REAL_HOME)
    scores = [clip.similarity(own, clip.embed(demo.scene(seed), REAL_HOME)) for seed in (1, 2, 3)]
    assert scores[0] == max(scores)
