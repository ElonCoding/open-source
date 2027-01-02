import io
import json
import zipfile

import pytest

from mediatrace import demo, pack
from mediatrace.cli import main
from mediatrace.intake import parse_claim
from mediatrace.models import MediaTraceError
from mediatrace.pipeline import run
from mediatrace.vault import Vault


@pytest.fixture
def made(tmp_path, monkeypatch):
    monkeypatch.setattr(pack, "_stamp", lambda _manifest: None)
    vault, path = Vault(tmp_path / "v"), tmp_path / "a.jpg"
    path.write_bytes(demo.jpeg_bytes(demo.scene(1)))
    record = run(vault, path, "a.jpg", parse_claim(date="2026-12-30"))
    target = tmp_path / "pack.zip"
    with target.open("wb") as file:
        pack.build(vault, record, file)
    return vault, record, target


def rewrite(target, change):
    with zipfile.ZipFile(target) as old:
        files = {name: old.read(name) for name in old.namelist()}
    change(files)
    with zipfile.ZipFile(target, "w") as new:
        for name, data in files.items():
            new.writestr(name, data)


def test_untouched_pack_is_good_and_holds_the_evidence(made):
    vault, record, target = made
    verdict = pack.verify(target)
    assert verdict.problems == () and verdict.stamped is None
    assert f"evidence/{record.sha256}.jpg" in zipfile.ZipFile(target).namelist()
    assert vault.verify() == [] and vault.audit()[-1]["action"] == "pack"
    assert b"PRIVATE" not in target.read_bytes()


@pytest.mark.parametrize(("change", "text"), [
    (lambda f: f.update({"report.html": b"changed"}), "File was changed"), (lambda f: f.pop("report.json"), "File missing"),
    (lambda f: f.update({"README.txt": b"CONFIRMED TRUE by a lab"}), "File was changed: README"),
    (lambda f: f.update({"extra.txt": b"x"}), "added later"), (lambda f: f.update({"manifest.tsr": b"junk"}), "time stamp"),
    (lambda f: f.update({"manifest.json": f["manifest.json"].replace(b"a.jpg", b"b.jpg")}), "signature"),
])
def test_every_change_is_found(made, change, text):
    rewrite(made[2], change)
    assert any(text in problem for problem in pack.verify(made[2]).problems)


def test_same_vault_keeps_one_key_and_another_vault_has_its_own(made, tmp_path):
    vault = made[0]
    assert pack._raw(pack.signing_key(vault).public_key()) == pack._raw(pack.signing_key(vault).public_key())
    other = pack.fingerprint(pack._raw(pack.signing_key(Vault(tmp_path / "w")).public_key()))
    assert not pack.same_key(other, pack.verify(made[2]).signer)


def test_forged_pack_shows_a_different_key(made, tmp_path, capsys):
    other = pack.fingerprint(pack._raw(pack.signing_key(Vault(tmp_path / "w")).public_key()))
    assert main(["verify-pack", str(made[2])]) == 0
    assert main(["verify-pack", str(made[2]), "--key", other]) == 1
    assert "different key" in capsys.readouterr().out


@pytest.mark.parametrize("body", [b"not a zip", b""])
def test_other_files_are_refused(tmp_path, body):
    (tmp_path / "x.zip").write_bytes(body)
    with pytest.raises(MediaTraceError):
        pack.verify(tmp_path / "x.zip")


def test_manifest_of_wrong_shape_is_refused(tmp_path):
    with zipfile.ZipFile(tmp_path / "x.zip", "w") as file:
        file.writestr("manifest.json", json.dumps([1]))
    with pytest.raises(MediaTraceError):
        pack.verify(tmp_path / "x.zip")


def test_no_network_still_gives_a_pack(made, monkeypatch):
    def fail(*_a, **_k):
        raise OSError("offline")

    monkeypatch.undo()
    monkeypatch.setattr(pack.urllib.request, "urlopen", fail)
    target = io.BytesIO()
    assert pack.build(made[0], made[1], target) is False and target.getbuffer().nbytes > 1000


def test_damaged_zip_is_refused_cleanly(made):
    target = made[2]
    data = bytearray(target.read_bytes())
    start = data.index(b"report.html") + 400
    data[start:start + 200] = b"\xff" * 200
    target.write_bytes(data)
    with pytest.raises(MediaTraceError):
        pack.verify(target)
