"""Signed evidence packs: a zip that someone else can check without trusting this computer.

The signature shows that nothing changed since signing. The outside time stamp (RFC 3161) shows that
the pack existed at that time. Neither shows that the media or the claim is true.
"""

import base64
import hashlib
import json
import logging
import os
import re
import urllib.request
import zipfile
import zlib
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import IO

import certifi
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from rfc3161_client import HashAlgorithm, TimestampRequestBuilder, VerificationError, VerifierBuilder, decode_timestamp_response

from mediatrace import __version__, report
from mediatrace.models import MediaTraceError, now_iso
from mediatrace.pipeline import bottom_line
from mediatrace.vault import Record, Vault

log = logging.getLogger(__name__)
STAMP_URL = "http://ts.ssl.com"  # plain http is normal here: the answer itself is signed
STAMP_ROOT = "85666a562ee0be5ce925c1d8890a6f76a87ec16d4d7d5f29ea7419cf20123b69"  # SHA-256 of "SSL.com Root Certification Authority RSA"
STAMP_SECONDS = 15
STAMP_BYTES = 100_000
KEY_FILE = "signing_key.pem"
MANIFEST, SIGNATURE, STAMP, README = "manifest.json", "manifest.sig", "manifest.tsr", "README.txt"
UNLISTED = {MANIFEST, SIGNATURE, STAMP, README}
MAX_MANIFEST = 5_000_000
TEXT = """This is a MediaTrace evidence pack.

To check it:  python -m mediatrace verify-pack FILE.zip

Signer key fingerprint:
{key}
Compare it with the one the signer gives you in person or by phone. Anyone can make a key.

manifest.json  SHA-256 of every file, signed in manifest.sig
manifest.tsr   RFC 3161 time stamp of manifest.json from SSL.com{stamp}

The signature and time stamp show that the files did not change. They do not show that the picture or the claim is true.
"""


@dataclass(frozen=True)
class Verdict:
    problems: tuple[str, ...]
    signer: str
    stamped: datetime | None


def signing_key(vault: Vault) -> Ed25519PrivateKey:
    path = vault.home / KEY_FILE
    try:
        handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
    except FileExistsError:
        key = serialization.load_pem_private_key(path.read_bytes(), None)
        if not isinstance(key, Ed25519PrivateKey):
            raise MediaTraceError(f"{path} is not a MediaTrace signing key.") from None
        return key
    key = Ed25519PrivateKey.generate()
    with os.fdopen(handle, "wb") as file:
        file.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return key


def _raw(key: Ed25519PublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def fingerprint(raw: bytes) -> str:
    digest = hashlib.sha256(raw).hexdigest()
    return " ".join(digest[i:i + 8] for i in range(0, 64, 8))


def _stamp(manifest: bytes) -> bytes | None:
    """Ask SSL.com to sign the time. Only a hash is sent. None if it cannot be reached."""
    ask = TimestampRequestBuilder().data(manifest).hash_algorithm(HashAlgorithm.SHA256).build()
    call = urllib.request.Request(STAMP_URL, ask.as_bytes(), {"Content-Type": "application/timestamp-query"})
    try:
        with urllib.request.urlopen(call, timeout=STAMP_SECONDS) as reply:
            stamp = reply.read(STAMP_BYTES)
        _check_stamp(stamp, manifest)
        return stamp
    except (OSError, ValueError, VerificationError) as exc:
        log.warning("no outside time stamp: %s", exc)
        return None


@lru_cache(maxsize=1)
def _stamp_root() -> x509.Certificate:
    """Only this one root may vouch for the time."""
    for text in Path(certifi.where()).read_bytes().split(b"-----BEGIN CERTIFICATE-----")[1:]:
        der = base64.b64decode(text.partition(b"-----END")[0])
        if hashlib.sha256(der).hexdigest() == STAMP_ROOT:
            return x509.load_der_x509_certificate(der)
    raise MediaTraceError("The SSL.com root certificate is missing. Update the certifi package.")


def _check_stamp(stamp: bytes, manifest: bytes) -> datetime:
    answer = decode_timestamp_response(stamp)
    VerifierBuilder().add_root_certificate(_stamp_root()).build().verify_message(answer, manifest)
    return answer.tst_info.gen_time


def build(vault: Vault, record: Record, target: IO[bytes]) -> bool:
    """Write the pack. Returns True if it carries an outside time stamp."""
    evidence = vault.evidence_dir / f"{record.sha256}.{record.fmt}"
    if not evidence.is_file():
        raise MediaTraceError("The evidence file is missing. Run: python -m mediatrace verify")
    key = signing_key(vault)
    texts = {"report.html": report.build(vault, record, "html"), "report.json": report.build(vault, record, "json")}
    files = {f"evidence/{record.sha256}.{record.fmt}": evidence}
    for result in record.results:
        for name in result["artifacts"]:
            if path := vault.artifact_path(record.id, name):
                files[f"pictures/{name}"] = path
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in texts.items()}
    for name, path in files.items():
        with path.open("rb") as file:
            hashes[name] = hashlib.file_digest(file, "sha256").hexdigest()
    public = _raw(key.public_key())
    manifest = json.dumps({
        "format": "mediatrace-pack/1", "tool": f"MediaTrace {__version__}", "made_at": now_iso(), "original_name": record.name,
        "summary": bottom_line(record)[1], "latest_log_hash": vault.audit()[-1]["hash"],
        "signer": base64.b64encode(public).decode(), "files": hashes}, indent=2, ensure_ascii=False).encode()
    stamp = _stamp(manifest)
    vault.log("pack", {"media": record.id, "manifest_sha256": hashlib.sha256(manifest).hexdigest(), "time_stamp": bool(stamp)})
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as pack:
        for name, data in texts.items():
            pack.writestr(name, data)
        for name, path in files.items():
            pack.write(path, name, zipfile.ZIP_STORED)
        pack.writestr(MANIFEST, manifest)
        pack.writestr(SIGNATURE, base64.b64encode(key.sign(manifest)))
        if stamp:
            pack.writestr(STAMP, stamp)
        pack.writestr(README, _readme(public, bool(stamp)))
    return bool(stamp)


def _readme(public: bytes, stamped: bool) -> str:
    return TEXT.format(key=fingerprint(public), stamp="" if stamped else " (missing: it could not be reached)")


def _read(pack: zipfile.ZipFile, name: str) -> bytes:
    if pack.getinfo(name).file_size > MAX_MANIFEST:
        raise MediaTraceError(f"{name} in the pack is too large.")
    return pack.read(name)


def verify(path: Path) -> Verdict:
    try:
        with zipfile.ZipFile(path) as pack:
            return _verify(pack)
    except (zipfile.BadZipFile, KeyError, ValueError, TypeError, AttributeError, RuntimeError,
            NotImplementedError, EOFError, zlib.error) as exc:
        raise MediaTraceError("This is not a complete MediaTrace evidence pack.") from exc


def _verify(pack: zipfile.ZipFile) -> Verdict:
    names = pack.namelist()
    manifest = _read(pack, MANIFEST)
    body = json.loads(manifest)
    public = base64.b64decode(body["signer"], validate=True)
    problems = [] if len(names) == len(set(names)) else ["The pack holds two files with one name."]
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(base64.b64decode(_read(pack, SIGNATURE), validate=True), manifest)
    except InvalidSignature:
        problems.append("The signature does not match. The manifest was changed.")
    listed = body["files"]
    problems += [f"File missing: {name}" for name in sorted(listed.keys() - set(names))]
    problems += [f"File was added later: {name}" for name in sorted(set(names) - listed.keys() - UNLISTED)]
    for name in sorted(listed.keys() & set(names)):
        with pack.open(name) as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != listed[name]:
                problems.append(f"File was changed: {name}")
    if README in names and _read(pack, README).decode("utf-8", "replace") not in {_readme(public, True), _readme(public, False)}:
        problems.append(f"File was changed: {README}")
    stamped = None
    if STAMP in names:
        try:
            stamped = _check_stamp(_read(pack, STAMP), manifest)
        except (ValueError, VerificationError):
            problems.append("The time stamp does not belong to this pack.")
    return Verdict(tuple(problems), fingerprint(public), stamped)


def same_key(given: str, signer: str) -> bool:
    return re.sub(r"\s", "", given).lower() == signer.replace(" ", "")
