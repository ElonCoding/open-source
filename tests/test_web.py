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
    assert upload(client, photo, lat="10").status_code == 400
    assert client.post("/check", headers=ORIGIN).status_code == 400


def test_sun_page(client):
    fields = {"date": "2024-03-20", "lat": "0", "lon": "0", "height": "1", "shadow": "1"}
    assert "Possible local times: 0" in client.post("/sun", data=fields, headers=ORIGIN).text
    assert client.post("/sun", data={**fields, "shadow": "x"}, headers=ORIGIN).status_code == 400
