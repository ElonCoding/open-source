import io

import pytest

from mediatrace import demo
from mediatrace.vault import Vault
from mediatrace.web import create_app

ORIGIN = {"Origin": "http://localhost"}


@pytest.fixture
def client(tmp_path):
    return create_app(Vault(tmp_path)).test_client()


@pytest.fixture(scope="module")
def photo():
    return demo.jpeg_bytes(demo.scene(1, (600, 400)), exif=demo.camera_exif("2019:08:14 15:20:00", 28.6, 77.2))


def upload(client, data, name="a.jpg", headers=ORIGIN, **fields):
    return client.post("/check", data={"file": (io.BytesIO(data), name), **fields}, headers=headers)


def test_full_flow(client, photo):
    done = upload(client, photo, date="2026-12-30", source_url="https://example.com/a.jpg?x=1&y=2")
    assert done.status_code == 303
    page = client.get(done.location).text
    assert "The evidence conflicts with the claim" in page
    assert "https%3A%2F%2Fexample.com%2Fa.jpg%3Fx%3D1%26y%3D2" in page
    assert client.get(done.location + "/original").data == photo
    assert client.get(done.location + "/picture/ela.png").status_code == 200
    saved = client.post(done.location + "/report.html", headers=ORIGIN)
    assert saved.status_code == 200 and b"Chain of custody" in saved.data
    assert "a.jpg" in client.get("/").text
    assert "are intact" in client.post("/log", headers=ORIGIN).text


def test_hostile_names_are_escaped(client, photo):
    done = upload(client, photo, name="<script>alert(1)</script>.jpg", note="<b>x</b>", case="<i>c</i>")
    for address in (done.location, "/", "/log"):
        page = client.get(address).text
        assert "<script>alert" not in page and "<i>c" not in page


def test_other_websites_cannot_drive_the_app(client, photo):
    assert upload(client, photo, headers={"Origin": "https://evil.example"}).status_code == 403
    assert upload(client, photo, headers={}).status_code == 403
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 403
    assert client.get("/log", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_only_listed_pictures_are_served(client, photo):
    address = upload(client, photo).location
    for name in ("nope.png", "..%2F..%2Fvault.db", "..%5C..%5Cvault.db"):
        assert client.get(f"{address}/picture/{name}").status_code == 404


def test_errors_are_shown_and_form_is_kept(client, photo):
    bad = upload(client, b"not an image", note="keep me")
    assert bad.status_code == 400 and "Not a supported" in bad.text and "keep me" in bad.text
    assert upload(client, photo, place="10").status_code == 400
    assert client.post("/check", headers=ORIGIN).status_code == 400


def test_sun_page(client):
    fields = {"date": "2024-03-20", "place": "0, 0", "height": "1", "shadow": "1"}
    assert "Possible local times" in client.post("/sun", data=fields, headers=ORIGIN).text
    assert client.post("/sun", data={**fields, "shadow": "x"}, headers=ORIGIN).status_code == 400


def test_error_points_at_the_field_that_caused_it(client, photo):
    page = upload(client, photo, place="Delhi").text
    assert 'href="#place"' in page and 'aria-invalid="true"' in page and "<title>Error:" in page


def test_every_page_has_basic_access_landmarks(client, photo):
    item = upload(client, photo, date="2026-12-30").location
    for address in ("/", item, "/sun", "/log"):
        page = client.get(address).text
        assert page.count("<h1") == 1 and 'href="#main"' in page and '<html lang="en">' in page
        assert all("alt=" in tag.split(">")[0] for tag in page.split("<img")[1:])


def test_thumbnail_and_side_by_side(client, photo):
    first = upload(client, photo, date="2019-08-14").location
    page = client.get(upload(client, photo, date="2026-12-30", place="19.07, 72.87").location).text
    assert "Side by side" in page and "14 August 2019" in page and "30 December 2026" in page
    small = client.get(first + "/thumb")
    assert small.mimetype == "image/jpeg" and len(small.data) < len(photo)


def test_web_address_can_replace_the_file(client, photo, monkeypatch):
    from mediatrace import web

    def save(_url, target):
        target.write_bytes(photo)
        return "from-web.jpg"

    monkeypatch.setattr(web.webseen, "download_picture", save)
    done = client.post("/check", data={"source_url": "https://news.example/a"}, headers={"Origin": "http://localhost"})
    assert done.status_code == 303 and "from-web.jpg" in client.get(done.location).text


def test_bad_page_address_shows_the_error_on_the_item(client, photo):
    item = upload(client, photo).location
    done = client.post(item + "/web", data={"page": "http://127.0.0.1/"}, headers={"Origin": "http://localhost"})
    assert done.status_code == 400 and "not on the public web" in done.text and 'href="#page"' in done.text
    assert client.post(item + "/web", data={"page": "https://a.example"}).status_code == 403


def test_signed_pack_downloads(client, photo, monkeypatch):
    from mediatrace import web

    monkeypatch.setattr(web.pack, "_stamp", lambda _manifest: None)
    done = client.post(upload(client, photo).location + "/pack.zip", headers={"Origin": "http://localhost"})
    assert done.status_code == 200 and done.data[:2] == b"PK"
