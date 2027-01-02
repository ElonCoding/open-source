import pytest

from mediatrace import demo, summary
from mediatrace.intake import parse_claim, parse_place
from mediatrace.models import MediaTraceError
from mediatrace.pipeline import run
from mediatrace.vault import Vault


@pytest.mark.parametrize(("text", "expected"), [
    ("28.6139, 77.2090", ("28.6139", "77.2090")), ("-33.86 151.21", ("-33.86", "151.21")),
    ("28.6139° N, 77.2090° E", ("28.6139", "77.2090")), ("33.86 S 70.65 W", ("-33.86", "-70.65")),
    ("https://www.google.com/maps/@28.6139,77.209,15z", ("28.6139", "77.209")),
    ("https://www.google.com/maps/place/X/@1.0,2.0,15z/data=!3d28.5!4d77.5", ("28.5", "77.5")),
    ("https://maps.google.com/?q=28.6%2C77.2", ("28.6", "77.2")),
    ("https://www.openstreetmap.org/?mlat=28.6&mlon=77.2#map=15/1/2", ("28.6", "77.2")),
    ("https://www.openstreetmap.org/#map=15/28.6/-77.2", ("28.6", "-77.2")), ("", ("", "")),
])
def test_place_formats(text, expected):
    assert parse_place(text) == expected


@pytest.mark.parametrize("text", ["Delhi", "https://maps.app.goo.gl/abc", "28.6", "1,2,3"])
def test_unreadable_place_is_refused(text):
    with pytest.raises(MediaTraceError) as caught:
        parse_place(text)
    assert caught.value.field == "place"


def rows(tmp_path, **claim):
    path = tmp_path / "a.jpg"
    path.write_bytes(demo.jpeg_bytes(demo.scene(1), exif=demo.camera_exif("2019:08:14 15:20:00", 28.6139, 77.2090)))
    return {row.topic: row for row in summary.comparison(run(Vault(tmp_path / "v"), path, "a.jpg", parse_claim(**claim)))}


def test_false_claim_shows_conflicts_beside_the_evidence(tmp_path):
    table = rows(tmp_path, date="2026-12-30", lat="19.07", lon="72.87")
    assert (table["Date"].claimed, table["Date"].status) == ("30 December 2026", "Conflict")
    assert "14 August 2019, 15:20" in table["Date"].found
    assert table["Place"].status == "Conflict" and "km" in table["Place"].found
    assert table["Light"].status == "Not checked"


def test_true_claim_fits_and_blank_claim_is_not_checked(tmp_path):
    table = rows(tmp_path, date="2019-08-14", time="15:20", utc_offset="5.5", lat="28.61", lon="77.21", light="day")
    assert [table[topic].status for topic in ("Date", "Place", "Light")] == ["Fits, weak proof", "Fits, weak proof", "Fits"]


def test_blank_claim_is_never_called_a_fit(tmp_path):
    assert {row.status for row in rows(tmp_path).values()} == {"Not checked"}


def test_earlier_copy_row_says_why_it_conflicts(tmp_path):
    vault = Vault(tmp_path / "v")
    path = tmp_path / "a.jpg"
    for name, seed, date in (("other.jpg", 2, "2026-12-30"), ("first.jpg", 1, "2019-08-14"), ("again.jpg", 1, "2026-12-30")):
        path.write_bytes(demo.jpeg_bytes(demo.scene(seed)))
        record = run(vault, path, name, parse_claim(date=date))
    row = {row.topic: row for row in summary.comparison(record)}["Earlier copies"]
    assert row.status == "Conflict" and row.found.startswith("first.jpg. Dates differ")
    assert summary.ranked_matches(record)[0]["name"] == "first.jpg"
