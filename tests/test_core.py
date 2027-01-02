"""Behaviour tests on synthetic media with known ground truth."""

import io
import json
import sqlite3
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import cv2
import numpy as np
import pytest
from PIL import Image

from mediatrace import cli, demo, fingerprint, forensics, intake, provenance, sun
from mediatrace.contradictions import Sighting, check_place, check_sightings, check_sun, check_time
from mediatrace.models import Claim, MediaTraceError
from mediatrace.pipeline import bottom_line, run
from mediatrace.report import build, is_logged
from mediatrace.vault import Vault


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIATRACE_HOME", str(tmp_path / "vault"))
    return Vault()


@pytest.fixture(scope="session")
def samples(tmp_path_factory):
    folder = tmp_path_factory.mktemp("demo")
    demo.create(folder)
    return {path.name[0]: path for path in folder.iterdir()}


def titles(record, level=None):
    return [f["title"] for f in record.findings if level in (None, f["level"])]


def check(vault, path, **claim):
    record = run(vault, path, path.name, intake.parse_claim(**claim))
    assert all(r["status"] != "error" for r in record.results), record.results
    return record


# --- claim check -----------------------------------------------------------
def test_old_photo_with_new_claim_is_contradicted(vault, samples):
    record = check(vault, samples["1"], date="2026-12-30", lat="19.07", lon="72.87")
    assert set(titles(record, "contradiction")) == {"Camera time is older than the claim", "GPS is far from the claimed place"}
    assert bottom_line(record)[0] == "contradiction"


def test_true_claim_is_not_contradicted(vault, samples):
    record = check(vault, samples["1"], date="2019-08-14", time="15:20", utc_offset="5.5", lat="28.61", lon="77.21", light="day")
    assert titles(record, "contradiction") == titles(record, "warning") == []
    assert "does not prove" in bottom_line(record)[1]


def test_repost_with_new_story_is_linked_to_first_sighting(vault, samples):
    check(vault, samples["1"], date="2019-08-14")
    record = check(vault, samples["2"], date="2026-12-30")
    assert "Same media already filed with a different story" in titles(record, "contradiction")


def test_unzoned_camera_time_gets_timezone_slack():
    claim = Claim(datetime(2024, 5, 2, 3, tzinfo=timezone(timedelta(hours=5.5))), has_time=True)
    assert check_time(claim, {"taken_time": "2024-05-01T20:00:00"})[0].level == "info"
    assert check_time(claim, {"taken_time": "2024-05-01T12:00:00+00:00"})[0].level == "contradiction"


def test_media_filed_before_claimed_event_is_a_conflict():
    seen = Sighting("a", "x.jpg", "identical", "identical file", "2024-01-01T00:00:00+00:00")
    claim = Claim(datetime(2024, 6, 1, tzinfo=timezone.utc))
    assert check_sightings(claim, [seen])[0].level == "contradiction"


@pytest.mark.parametrize(("light", "time", "level"), [("day", "00:30", "contradiction"), ("night", "12:30", "contradiction"),
                                                      ("day", "12:30", "info"), ("night", "00:30", "info")])
def test_light_against_sun(vault, samples, light, time, level):
    record = check(vault, samples["3"], date="2024-06-21", time=time, utc_offset="5.5", lat="28.61", lon="77.21", light=light)
    assert record.results[0]["findings"][0]["level"] == level


def test_repost_inherits_camera_time_of_first_copy(vault, samples):
    """Both posts make the SAME false claim; only the first still has metadata."""
    check(vault, samples["1"], date="2026-12-30")
    record = check(vault, samples["2"], date="2026-12-30")
    conflict = next(f for f in record.findings if f["level"] == "contradiction")
    assert "camera time of 2019-08-14" in conflict["detail"]


def test_blank_utc_offset_never_creates_a_conflict():
    claim = intake.parse_claim(date="2024-05-01", time="23:00", lat="28.6", lon="77.2")
    assert check_time(claim, {"gps_time": "2024-05-01T17:30:00+00:00"})[0].level == "info"
    tokyo = intake.parse_claim(date="2024-05-01", time="12:00", lat="35.7", lon="139.7", light="day")
    assert check_sun(tokyo)[0].level == "info"


@pytest.mark.parametrize(("date", "light", "level"), [("2024-06-21", "night", "contradiction"), ("2024-12-21", "day", "contradiction"),
                                                       ("2024-06-21", "day", "info"), ("2024-12-21", "night", "info")])
def test_polar_day_and_night_without_time(date, light, level):
    assert check_sun(intake.parse_claim(date=date, lat="80", lon="20", light=light))[0].level == level


@pytest.mark.parametrize(("lon", "level"), [("77.21", "info"), ("77.45", "notice"), ("80", "contradiction")])
def test_place_levels(lon, level):
    assert check_place(intake.parse_claim(lat="28.61", lon=lon), {"gps": [28.61, 77.21]})[0].level == level


# --- forensics -------------------------------------------------------------
def test_splice_is_located(vault, samples):
    record = check(vault, samples["3"])
    assert "One area has a different save history" in titles(record, "warning")
    facts = next(r["facts"] for r in record.results if r["analyzer"] == "forensics")
    x, y, w, h = facts["ghost"]["box"]
    assert abs(x - 480) <= 48 and abs(y - 240) <= 48 and abs(w - 400) <= 96 and abs(h - 320) <= 96


def test_copy_move_is_found(vault, samples):
    assert "Same detail appears twice" in titles(check(vault, samples["4"]), "warning")


@pytest.mark.parametrize("seed", range(10, 18))
@pytest.mark.parametrize("quality", [75, 92])
def test_untouched_pictures_raise_no_pixel_alarm(seed, quality):
    rgb = np.asarray(Image.open(io.BytesIO(demo.jpeg_bytes(demo.scene(seed), quality))))
    assert forensics.ghost_scan(rgb, quality) is None
    assert forensics.find_clones(rgb) is None


def test_repeating_pattern_is_not_called_a_clone():
    tile = demo.scene(5, (100, 100))
    assert forensics.find_clones(np.tile(tile, (7, 10, 1))) is None


@pytest.mark.parametrize("quality", [55, 75, 90])
def test_jpeg_quality_estimate(quality):
    image = Image.open(io.BytesIO(demo.jpeg_bytes(demo.scene(1), quality)))
    assert forensics.standard_quality(image.quantization[0]) == (quality, True)


# --- metadata and provenance ----------------------------------------------
def test_ai_label_contradicts_event_claim(vault, samples):
    record = check(vault, samples["5"], date="2024-01-01")
    assert "File is labelled as AI-made" in titles(record, "warning")
    assert "Claimed as a real event, labelled as AI-made" in titles(record, "contradiction")


def test_hidden_thumbnail_mismatch(vault, samples):
    assert "Hidden thumbnail shows a different picture" in titles(check(vault, samples["6"]), "warning")


def test_matching_thumbnail_is_quiet(vault, tmp_path):
    rgb = demo.scene(1)
    thumb = demo.jpeg_bytes(cv2.resize(rgb, (160, 107), interpolation=cv2.INTER_AREA))
    path = tmp_path / "ok.jpg"
    path.write_bytes(demo.jpeg_bytes(rgb, exif=demo.thumbnail_exif(thumb)))
    record = check(vault, path)
    assert titles(record, "warning") == []
    assert (vault.artifact_dir / record.id / "thumbnail.png").exists()


@pytest.mark.parametrize("fmt", ["JPEG", "PNG"])
def test_appended_archive_is_reported(vault, tmp_path, fmt):
    path = tmp_path / "x"
    Image.fromarray(demo.scene(1)).save(path, fmt)
    path.write_bytes(path.read_bytes() + b"PK\x03\x04" + b"x" * 500)
    record = check(vault, path)
    assert "Extra data after the image ends" in titles(record, "warning")


def test_iptc_ai_source_in_xmp(vault, tmp_path):
    xmp = b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><d>http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia</d></x:xmpmeta>'
    path = tmp_path / "ai.jpg"
    Image.fromarray(demo.scene(1)).save(path, "JPEG", xmp=xmp)
    assert "File is labelled as AI-made" in titles(check(vault, path))


# --- video -----------------------------------------------------------------
def test_video_frame_matches_earlier_photo(vault, samples):
    check(vault, samples["1"], date="2019-08-14")
    record = check(vault, samples["7"], date="2026-12-30")
    assert next(r["facts"]["keyframes"] for r in record.results if r["analyzer"] == "video") == 3
    assert "Camera time is older than the claim" in titles(record, "contradiction")
    assert "Looks like media filed with a different story" in titles(record, "warning")


def test_same_video_again_is_the_same_media(vault, samples, tmp_path):
    check(vault, samples["7"], date="2021-05-01")
    copy = tmp_path / "again.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(samples["7"]), "-crf", "32", str(copy)], check=True, timeout=60)
    assert "Same media already filed with a different story" in titles(check(vault, copy, date="2026-12-30"), "contradiction")


# --- fingerprints ----------------------------------------------------------
def prints(rgb):
    return fingerprint.compute(rgb)


def test_fingerprint_survives_common_changes():
    rgb = demo.scene(1)
    base = prints(rgb)
    small = np.asarray(Image.open(io.BytesIO(demo.jpeg_bytes(cv2.resize(rgb, (500, 333)), 50))))
    assert fingerprint.compare(prints(small), base).kind == "copy"
    assert fingerprint.compare(prints(rgb[:, ::-1].copy()), base).text.startswith("mirrored copy")
    assert fingerprint.compare(prints(rgb[150:650, 250:950].copy()), base)


def test_different_pictures_do_not_match():
    made = [prints(demo.scene(seed)) for seed in range(20, 32)]
    assert not [1 for i, a in enumerate(made) for b in made[i + 1:] if fingerprint.compare(a, b)]


def test_plain_picture_has_no_fingerprint():
    assert prints(np.full((200, 200, 3), 90, np.uint8)) is None


# --- sun -------------------------------------------------------------------
def test_sun_known_positions():
    # Solar noon on the equator at the March 2024 equinox: overhead.
    assert sun.day_range(datetime(2024, 3, 20, tzinfo=timezone.utc), 0, 0)[1] == pytest.approx(90, abs=0.5)
    # London, June solstice: highest sun is 90 - 51.5 + 23.44.
    assert sun.day_range(datetime(2024, 6, 20, tzinfo=timezone.utc), 51.5, 0)[1] == pytest.approx(61.94, abs=0.1)
    # Morning sun is in the east, afternoon sun in the west.
    assert 80 < sun.position(datetime(2024, 3, 20, 8, tzinfo=timezone.utc), 30, 0)[1] < 120
    assert 240 < sun.position(datetime(2024, 3, 20, 16, tzinfo=timezone.utc), 30, 0)[1] < 280


def test_shadow_gives_morning_and_afternoon_windows():
    day = datetime(2024, 3, 20, tzinfo=timezone.utc)
    windows = sun.times_for_elevation(day, 0, 0, sun.shadow_elevation(1, 1))
    assert len(windows) == 2
    # Solar noon is 12:07 UTC that day; 45 degrees is three hours either side.
    for (start, end), hour in zip(windows, (9, 15)):
        assert start <= day.replace(hour=hour, minute=7) <= end


# --- vault -----------------------------------------------------------------
def test_verify_detects_each_kind_of_tampering(vault, samples):
    record = check(vault, samples["2"])
    assert vault.verify() == []
    stored = vault.evidence_dir / f"{record.sha256}.{record.fmt}"
    good = stored.read_bytes()
    stored.write_bytes(good + b"x")
    assert any("Evidence file changed" in p for p in vault.verify())
    stored.write_bytes(good)
    with sqlite3.connect(vault.home / "vault.db") as db:
        db.execute("UPDATE media SET results = '[]'")
    assert any("record changed" in p for p in vault.verify())
    with sqlite3.connect(vault.home / "vault.db") as db:
        db.execute("DELETE FROM audit WHERE seq = 1")
    assert any("Log entry" in p for p in vault.verify())


def test_report_is_logged_and_escaped(vault, samples, tmp_path):
    record = run(vault, samples["2"], "<script>alert(1)</script>.jpg", intake.parse_claim(note="<img src=x>"))
    page = build(vault, record, "html")
    assert b"<script>" not in page and b"<img src=x>" not in page
    saved = tmp_path / "r.html"
    saved.write_bytes(page)
    assert is_logged(vault, saved)
    saved.write_bytes(page + b" ")
    assert not is_logged(vault, saved)
    assert json.loads(build(vault, record, "json"))["media"]["sha256"] == record.sha256


# --- intake ----------------------------------------------------------------
@pytest.mark.parametrize("content", [b"", b"hello", b"#EXTM3U\nhttp://x/", b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"\xff\xd8\xff\xe0broken"])
def test_bad_files_are_refused(vault, tmp_path, content):
    path = tmp_path / "bad.jpg"
    path.write_bytes(content)
    with pytest.raises(MediaTraceError):
        run(vault, path, "bad.jpg", Claim())


def test_truncated_image_reports_failed_checks(vault, tmp_path, samples):
    path = tmp_path / "cut.jpg"
    path.write_bytes(samples["2"].read_bytes()[:20000])
    record = run(vault, path, "cut.jpg", Claim())
    assert "could not run" in bottom_line(record)[1]


@pytest.mark.parametrize("fields", [{"date": "31/12/2024"}, {"time": "10:00"}, {"lat": "10"}, {"lat": "91", "lon": "0"}, {"lat": "nan", "lon": "0"},
                                    {"source_url": "javascript:alert(1)"}, {"source_url": "file:///c:/x"}, {"date": "2024-01-01", "utc_offset": "99"}])
def test_bad_claims_are_refused(fields):
    with pytest.raises(MediaTraceError):
        intake.parse_claim(**fields)


# --- command line ----------------------------------------------------------
def test_cli_round_trip(vault, samples, tmp_path, capsys):
    report = tmp_path / "out.html"
    assert cli.main(["check", str(samples["1"]), "--date", "2026-12-30", "--report", str(report)]) == 0
    assert "CONTRADICTION" in capsys.readouterr().out
    assert cli.main(["verify", "--report", str(report)]) == 0
    assert cli.main(["sun", "--date", "2024-03-20", "--lat", "0", "--lon", "0", "--height", "1", "--shadow", "1"]) == 0
    assert cli.main(["check", "missing.jpg"]) == 2


# --- regressions found in review -------------------------------------------
def test_fixed_camera_with_new_object_is_not_the_same_media():
    first = demo.scene(1)
    second = first.copy()
    second[300:460, 500:660] = (250, 250, 250)
    match = fingerprint.compare(prints(second), prints(first))
    assert match is None or match.kind != "copy"


def test_caption_mentioning_ai_is_not_an_ai_label(vault, tmp_path):
    exif = Image.Exif()
    exif[0x010E] = "Artists protest against Midjourney"
    path = tmp_path / "news.jpg"
    path.write_bytes(demo.jpeg_bytes(demo.scene(1), exif=exif))
    assert titles(check(vault, path, date="2024-01-01"), "warning") == []


def test_partial_ai_edit_is_a_warning_not_a_contradiction(vault, tmp_path):
    xmp = b'<x:xmpmeta>http://cv.iptc.org/newscodes/digitalsourcetype/compositeWithTrainedAlgorithmicMedia</x:xmpmeta>'
    path = tmp_path / "edit.jpg"
    Image.fromarray(demo.scene(1)).save(path, "JPEG", xmp=xmp)
    record = check(vault, path, date="2024-01-01")
    assert titles(record, "contradiction") == [] and "File carries a hint of AI use" in titles(record, "warning")


def test_parallel_uploads_see_each_other(vault, samples):
    errors = []

    def work(year):
        try:
            run(vault, samples["2"], "x.jpg", intake.parse_claim(date=f"{year}-01-01"))
        except Exception as exc:  # collected for the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(year,)) for year in range(2020, 2024)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == [] and vault.verify() == []
    assert sum(record.count("contradiction") > 0 for record in vault.recent()) == 3


def test_rotated_storage_still_matches(vault, samples, tmp_path):
    check(vault, samples["1"], date="2019-08-14")
    exif = Image.Exif()
    exif[0x0112] = 6
    path = tmp_path / "sideways.jpg"
    path.write_bytes(demo.jpeg_bytes(np.rot90(demo.scene(1)).copy(), exif=exif))
    assert "Same media already filed with a different story" in titles(check(vault, path, date="2026-12-30"), "contradiction")


def test_broken_clock_keeps_other_metadata(vault, tmp_path):
    path = tmp_path / "odd.jpg"
    path.write_bytes(demo.jpeg_bytes(demo.scene(1), exif=demo.camera_exif("0001:01:01 00:00:00", 28.6, 77.2)))
    assert "GPS position inside file" in titles(check(vault, path))


def test_skipped_ghost_test_is_admitted(vault, tmp_path):
    path = tmp_path / "low.jpg"
    path.write_bytes(demo.jpeg_bytes(demo.scene(1), 45))
    assert "JPEG ghost test was not run" in titles(check(vault, path))


def test_jpeg_scan_bomb_is_refused(tmp_path):
    data = demo.jpeg_bytes(demo.scene(1, (64, 64)))
    path = tmp_path / "bomb.jpg"
    path.write_bytes(data[:-2] + b"\xff\xda\x00\x02" * 200 + data[-2:])
    with pytest.raises(MediaTraceError, match="abnormal"):
        intake.identify(path)


@pytest.mark.parametrize("change", ["UPDATE media SET claim = '{}'", "UPDATE media SET name = 'other.jpg'", "UPDATE media SET md5 = 'x'"])
def test_verify_covers_the_whole_record(vault, samples, change):
    check(vault, samples["2"])
    with sqlite3.connect(vault.home / "vault.db") as db:
        db.execute(change)
    assert any("record changed" in p for p in vault.verify())


def test_verify_covers_pictures_second_entries_and_cut_logs(vault, samples):
    record = check(vault, samples["2"])
    saved_hash = vault.audit()[-1]["hash"]
    assert vault.verify(saved_hash) == []
    (vault.artifact_dir / record.id / "ela.png").write_bytes(b"x")
    assert any("ela.png" in p for p in vault.verify())
    vault.log("analysis", {"media": record.id, "results_sha256": "x"})
    assert any("second analysis" in p for p in vault.verify())
    assert any("not in this log" in p for p in vault.verify("ab" * 32))


def test_doctored_vault_cannot_put_local_files_in_a_report(vault, samples):
    record = check(vault, samples["2"])
    (vault.home / "secret.png").write_bytes(b"TOPSECRET")
    with sqlite3.connect(vault.home / "vault.db") as db:
        db.execute("UPDATE media SET results = replace(results, 'ela.png', '../../secret.png')")
    assert b"VE9QU0VDUkVU" not in build(vault, vault.get(record.id), "html")


def test_old_vault_is_upgraded_in_place(vault, samples):
    check(vault, samples["2"], date="2024-01-01")
    with sqlite3.connect(vault.home / "vault.db") as db:
        db.execute("ALTER TABLE fingerprints DROP COLUMN thumb")
    record = check(Vault(), samples["2"], date="2024-01-01")
    assert "You already have this media" in titles(record)


def test_c2pa_reader_is_kept_offline():
    """Each of these, if loosened, lets a file trigger a request to a host it names."""
    settings = provenance.C2PA_SETTINGS
    assert settings["verify"] == {"remote_manifest_fetch": False, "ocsp_fetch": False}
    assert settings["core"] == {"decode_identity_assertions": False, "allowed_network_hosts": []}


def test_same_file_stored_by_many_threads_at_once(vault, tmp_path):
    for trial in range(15):
        path = tmp_path / f"{trial}.png"
        Image.fromarray(np.full((64, 64, 3), trial, np.uint8)).save(path)
        with ThreadPoolExecutor(8) as pool:
            hashes = {item[1].sha256 for item in pool.map(lambda _, p=path: vault.intake(p, "x.png"), range(8))}
        assert len(hashes) == 1
    assert not list(vault.evidence_dir.glob("*.part"))


def test_bundled_ffmpeg_reads_the_same_facts(monkeypatch):
    from mediatrace import video

    listing = """Input #0, mov,mp4, from 'a.mp4':\r
  Metadata:\r
    creation_time   : 2021-05-01T10:00:00.000000Z\r
    location        : +28.6139+077.2090/\r
  Duration: 00:01:03.50, start: 0.000000, bitrate: 2 kb/s\r
  Stream #0:0[0x1](und): Video: h264 (High) (avc1 / 0x31637661), yuv420p(progressive), 1280x720 [SAR 1:1], 10 fps\r
  Stream #0:1[0x2](und): Audio: aac (LC), 44100 Hz\r
Output #0, null, to 'pipe:':\r
  Stream #0:0: Video: h264, 9999x9999\r
"""
    info = video.parse_listing(listing)
    assert info["format"]["duration"] == "63.50" and info["format"]["tags"]["creation_time"].endswith("Z")
    assert info["streams"] == [{"codec_type": "video", "codec_name": "h264", "width": 1280, "height": 720},
                               {"codec_type": "audio", "codec_name": "aac"}]
