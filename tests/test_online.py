import json
from datetime import datetime, timezone

import pytest

from mediatrace import cameras, demo, fetch, summary, webdates, webfind, webseen
from mediatrace.contradictions import WebCopy, check_camera, check_web
from mediatrace.intake import parse_claim
from mediatrace.models import MediaTraceError
from mediatrace.pipeline import run
from mediatrace.vault import Vault

PAGE = "https://news.example/2019/flood"
PICTURE = "https://news.example/img/flood-photo.jpg"


@pytest.fixture
def web(monkeypatch):
    """A tiny fake web: address -> (type, body). Anything else is refused."""
    sites = {}

    def get(url, _limit=0):
        for address, (kind, body) in sites.items():
            if url == address or (address.endswith("*") and url.startswith(address[:-1])):
                return fetch.Answer(url, kind, body)
        raise MediaTraceError("refused", "page")

    monkeypatch.setattr(fetch, "get", get)
    return sites


@pytest.fixture
def filed(tmp_path):
    vault, path = Vault(tmp_path / "v"), tmp_path / "a.jpg"
    path.write_bytes(demo.jpeg_bytes(demo.scene(1)))
    return vault, run(vault, path, "a.jpg", parse_claim(date="2026-12-30"))


def page(date="2019-08-14", picture=PICTURE):
    return ("text/html", f'<title>Flood</title><meta property="article:published_time" content="{date}">'
                         f'<meta property="og:image" content="{picture}">'.encode())


def captures(stamp):
    return ("application/json", json.dumps([["timestamp"], [stamp]]).encode())


# --- safety ------------------------------------------------------------------
@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1",
                                     "::1", "fe80::1", "fc00::1", "::ffff:127.0.0.1", "2002:7f00:1::", "64:ff9b::a9fe:a9fe"])
def test_private_addresses_are_never_public(address):
    assert not fetch._public(address)


def test_public_addresses_are_allowed():
    assert fetch._public("93.184.215.14") and fetch._public("2606:2800:21f:cb07:6820:80da:af6b:8b2c")


@pytest.mark.parametrize("url", ["file:///c:/a", "ftp://a.com", "https://user:pw@a.com/", "http://a.com:8080/", "https://", "javascript:1"])
def test_odd_addresses_are_refused(url):
    with pytest.raises(MediaTraceError):
        fetch.clean_url(url)


def test_host_with_one_private_answer_is_refused(monkeypatch):
    answers = [(2, 1, 6, "", ("93.184.215.14", 443)), (2, 1, 6, "", ("127.0.0.1", 443))]
    monkeypatch.setattr(fetch.socket, "getaddrinfo", lambda *a, **k: answers)
    with pytest.raises(MediaTraceError, match="public"):
        fetch.get("https://two-faced.example/")


def test_redirect_to_this_computer_is_refused(monkeypatch):
    monkeypatch.setattr(fetch, "_once", lambda url, *_: (302, "http://127.0.0.1/", None) if "start" in url else fetch._connect(("127.0.0.1", 80), 1))
    with pytest.raises(MediaTraceError, match="public"):
        fetch.get("https://start.example/")


def test_slow_site_is_cut_off(monkeypatch):
    import socket
    import threading
    server = socket.create_server(("127.0.0.1", 0))
    threading.Thread(target=server.accept, daemon=True).start()
    monkeypatch.setattr(fetch, "_connect", lambda _address, timeout, _source=None: socket.create_connection(server.getsockname(), timeout))
    monkeypatch.setattr(fetch, "TOTAL_SECONDS", 1)
    with pytest.raises(MediaTraceError, match="Could not read"):
        fetch.get("http://slow.example/")
    server.close()


def test_zip_bomb_answer_is_refused():
    import gzip
    with pytest.raises(MediaTraceError, match="too large"):
        fetch._unpack(gzip.compress(b"0" * 1_000_000), "gzip", 1000)


# --- dates -------------------------------------------------------------------
@pytest.mark.parametrize(("url", "day"), [
    ("https://twitter.com/jack/status/1445078208190291973", "2021-10-04"), ("https://x.com/i/status/1023860881929711616?s=20", "2018-07-30"),
    ("https://www.tiktok.com/@a/video/7016451769268817153", "2021-10-07"), ("https://www.instagram.com/p/CUbHfhpswxt/", "2021-09-29"),
])
def test_post_number_gives_the_posting_day(url, day):
    assert f"{webdates.post_time(url):%Y-%m-%d}" == day


@pytest.mark.parametrize("url", ["https://x.com/jack", "https://x.com/a/status/12", "https://evil.example/x.com/status/1445078208190291973"])
def test_other_addresses_give_no_post_time(url):
    assert webdates.post_time(url) is None


@pytest.mark.parametrize(("url", "name"), [
    ("https://youtu.be/dQw4w9WgXcQ?t=3", "dQw4w9WgXcQ"), ("https://www.youtube.com/shorts/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
    ("https://m.youtube.com/watch?v=dQw4w9WgXcQ&t=1", "dQw4w9WgXcQ"), ("https://youtube.com/@someone", None),
])
def test_youtube_forms(url, name):
    assert webdates.youtube_id(url) == name


def test_page_reader_takes_the_newest_date_and_absolute_pictures():
    made = webdates.read_page('<script type="application/ld+json">{"@graph":[{"datePublished":"2019-08-15T10:00:00+05:30","image":{"url":"/a.jpg"}},'
                              '{"datePublished":"2011-01-01"}]}</script><script type="application/ld+json">{broken</script>'
                              '<img src="b.png" srcset="s.png 1x, big.png 2x"><img src="data:image/gif;base64,xx">', PAGE)
    assert made.published.isoformat() == "2019-08-15T10:00:00+05:30" and made.lead == ("https://news.example/a.jpg",)
    assert "https://news.example/2019/big.png" in made.pictures and not any("data:" in url for url in made.pictures)


@pytest.mark.parametrize("text", ["03/04/2019", "", "9999-12-31", "2019-13-45", "1970-01-01"])
def test_unclear_dates_are_skipped(text):
    assert webdates.read_date(text) is None


# --- judging -----------------------------------------------------------------
def copy(kind="copy", basis="archive", day="2019-08-14T00:00:00+00:00", readable=True):
    return WebCopy(PAGE, "Flood", kind, 40, readable, ((day, basis, PAGE),))


@pytest.mark.parametrize(("seen", "level"), [
    (copy(), "contradiction"), (copy(basis="platform"), "contradiction"), (copy(basis="page"), "warning"), (copy(kind="similar"), "warning"),
    (copy(kind="eye", basis="platform"), "warning"), (copy(day="2026-12-31T00:00:00+00:00"), "notice"),
    (copy(kind="", readable=False), "notice"), (copy(kind=""), "info"),
])
def test_level_depends_on_who_vouches_for_date_and_picture(seen, level):
    assert [f.level for f in check_web(parse_claim(date="2026-12-30"), seen)] == [level]


def test_no_claimed_date_never_conflicts():
    assert check_web(parse_claim(), copy())[0].level == "notice"


def test_strong_date_wins_over_an_older_weak_one():
    seen = WebCopy(PAGE, "Flood", "copy", 0, True, (("2012-01-01", "page", PAGE), ("2019-08-14T00:00:00+00:00", "archive", PAGE)))
    found = check_web(parse_claim(date="2026-12-30"), seen)[0]
    assert found.level == "contradiction" and "2019-08-14" in found.detail


# --- whole check -------------------------------------------------------------
def test_page_with_older_archived_picture_is_a_conflict(filed, web):
    vault, record = filed
    photo = ("image/jpeg", demo.jpeg_bytes(demo.scene(1), quality=70))
    web |= {PAGE: page("2026-12-31"), PICTURE: photo, "https://web.archive.org/cdx/*": captures("20190814101500"), "https://web.archive.org/web/*": photo}
    webseen.check(vault, record, PAGE)
    record = vault.get(record.id)
    row = {row.topic: row for row in summary.comparison(record)}["First seen online"]
    assert row.status == "Conflict" and "14 August 2019, archive.org saved it" in row.found
    assert record.web[0]["picture"] and vault.verify() == []
    with pytest.raises(MediaTraceError, match="already"):
        webseen.check(vault, record, PAGE)


def test_page_with_another_picture_proves_nothing(filed, web):
    vault, record = filed
    web |= {PAGE: page(), PICTURE: ("image/jpeg", demo.jpeg_bytes(demo.scene(2)))}
    result = webseen.check(vault, record, PAGE)
    assert [f.level for f in result.findings] == ["info"]


def test_archive_failure_is_told_and_page_date_still_counts(filed, web):
    vault, record = filed
    web |= {PAGE: page(), PICTURE: ("image/jpeg", demo.jpeg_bytes(demo.scene(1)))}
    result = webseen.check(vault, record, PAGE)
    assert result.findings[0].level == "warning" and "archive.org did not answer" in result.message


def test_archived_copy_with_other_content_gives_no_date(filed, web):
    vault, record = filed
    web |= {PICTURE: ("image/jpeg", demo.jpeg_bytes(demo.scene(1))), "https://web.archive.org/cdx/*": captures("20150101000000"),
            "https://web.archive.org/web/*": ("image/jpeg", demo.jpeg_bytes(demo.scene(3)))}
    assert webseen.check(vault, record, PICTURE).facts["web"]["dates"] == ()


def test_hidden_post_needs_the_users_eye(filed, web):
    vault, record = filed
    post = "https://x.com/a/status/1023860881929711616"
    assert webseen.check(vault, record, post).findings[0].title == "Post date known, picture not compared"
    assert webseen.check(vault, record, post, seen_by_eye=True).findings[0].level == "warning"


def test_changed_web_check_is_reported(filed, web):
    vault, record = filed
    web[PAGE] = page()
    webseen.check(vault, record, PAGE)
    with vault._connect() as db:
        db.execute("UPDATE web_checks SET result = replace(result, '2019', '2009')")
    assert any("Web check changed" in text for text in vault.verify())
    with vault._connect() as db:
        db.execute("DELETE FROM web_checks")
    assert any("Web check missing" in text for text in vault.verify())


def test_picture_can_be_added_by_address(web, tmp_path):
    web |= {PAGE: page(), PICTURE: ("image/jpeg", b"bytes")}
    assert webseen.download_picture(PAGE, tmp_path / "x") == "flood-photo.jpg" and (tmp_path / "x").read_bytes() == b"bytes"


# --- regressions found in review ----------------------------------------------
def test_same_file_name_on_an_old_page_is_not_proof(filed, web):
    vault, record = filed
    old = "https://news.example/2015/flood-photo.jpg"
    web |= {PAGE: page("2026-12-31"), PICTURE: ("image/jpeg", demo.jpeg_bytes(demo.scene(1))),
            "https://web.archive.org/cdx/search/cdx?url=https%3A%2F%2Fnews.example%2F2019*": captures("20150301000000"),
            f"https://web.archive.org/web/20150301000000id_/{PAGE}": page("2015-03-01", old),
            f"https://web.archive.org/web/20150301000000id_/{old}": ("image/jpeg", demo.jpeg_bytes(demo.scene(2)))}
    assert webseen.check(vault, record, PAGE).findings[0].level == "notice"


def test_archive_date_is_the_capture_that_was_really_served(filed, monkeypatch):
    photo = demo.jpeg_bytes(demo.scene(1))

    def get(url, _limit=0):
        if "/cdx/" in url:
            return fetch.Answer(url, *captures("20150301000000"))
        late = url.replace("20150301000000", "20270101000000")  # archive.org redirects to the nearest capture
        return fetch.Answer(late, "image/jpeg", photo)

    monkeypatch.setattr(fetch, "get", get)
    dates = webseen.check(*filed, PICTURE).facts["web"]["dates"]
    assert [when[:10] for when, _, _ in dates] == ["2027-01-01"]


@pytest.mark.parametrize(("frame", "level"), [("hq2", "contradiction"), ("maxresdefault", "warning")])
def test_replaced_video_cover_does_not_take_the_upload_date(filed, web, frame, level):
    web |= {"https://www.youtube.com/watch?v=dQw4w9WgXcQ": ("text/html", b'<meta itemprop="uploadDate" content="2015-01-01T00:00:00-07:00">'),
            f"https://i.ytimg.com/vi/dQw4w9WgXcQ/{frame}.jpg": ("image/jpeg", demo.jpeg_bytes(demo.scene(1)))}
    assert webseen.check(*filed, "https://youtu.be/dQw4w9WgXcQ").findings[0].level == level


def test_broken_addresses_are_errors_not_crashes():
    with pytest.raises(MediaTraceError):
        fetch.get("http://[abc")
    made = webdates.read_page('<img src="http://[x"><img src="/ok.jpg">', PAGE)
    assert made.pictures == ("https://news.example/ok.jpg",)


def test_deep_json_does_not_crash():
    deep = '{"image":' + '{"url":' * 900 + '"a"' + "}" * 901
    assert webdates.read_page(f'<script type="application/ld+json">{deep}</script>', PAGE).lead == ()


def test_huge_pictures_are_shrunk_before_use():
    import io

    from PIL import Image
    buffer = io.BytesIO()
    Image.new("RGB", (5000, 4000)).save(buffer, "PNG")
    assert max(webseen._decode(buffer.getvalue()).shape) == webseen.WORK_SIDE


# --- camera dates and automatic search -----------------------------------------
def test_photo_cannot_be_older_than_its_phone():
    assert cameras.too_early("iPhone 15", datetime(2019, 1, 1).date()) and not cameras.too_early("iPhone 15", datetime(2024, 1, 1).date())
    assert not cameras.too_early("Unknown 9000", datetime(1999, 1, 1).date())
    assert check_camera(parse_claim(date="2019-01-01"), {"Model": "iPhone 15"})[0].level == "contradiction"


def test_automatic_search_is_off_without_a_key(filed, monkeypatch):
    monkeypatch.delenv(webfind.KEY_NAME, raising=False)
    with pytest.raises(MediaTraceError, match="off"):
        webfind.find_pages(*filed)


def test_automatic_search_reads_pages_and_hides_the_key(filed, monkeypatch):
    import io
    sent = {}

    def urlopen(call, timeout):
        sent.update(url=call.full_url, body=call.data)
        pages = [{"url": PAGE}, {"url": PAGE}, {"url": "javascript:1"}]
        return io.BytesIO(json.dumps({"responses": [{"webDetection": {"pagesWithMatchingImages": pages}}]}).encode())

    monkeypatch.setenv(webfind.KEY_NAME, "secret-test-key")
    monkeypatch.setattr(webfind.urllib.request, "urlopen", urlopen)
    vault, record = filed
    assert webfind.find_pages(vault, record) == [PAGE]
    assert "secret" not in sent["url"] and vault.audit()[-1]["action"] == "web search"
    assert "secret" not in json.dumps(vault.audit())
