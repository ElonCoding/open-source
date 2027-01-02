"""Local case store: SQLite records, hashed evidence copies and a tamper-evident log."""

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from mediatrace import fingerprint
from mediatrace.contradictions import Sighting
from mediatrace.fingerprint import RANK, Fingerprint, Match
from mediatrace.intake import IMAGE_FORMATS, hash_file, identify
from mediatrace.metadata import clean
from mediatrace.models import Claim, Evidence, MediaTraceError, Result, now_iso

log = logging.getLogger(__name__)

GENESIS = "0" * 64
ORIGINAL = "original"     # picture name for an image item; video items use frame file names
VECTOR_BYTES = 512 * 2    # 512 half-precision numbers
EMBEDDING_LIMIT = 20_000  # newest pictures that CLIP searches
SHA256 = re.compile(r"[0-9a-f]{64}")
MEDIA_ID = re.compile(r"[0-9a-f]{32}")
ARTIFACT = re.compile(r"(ela|noise|marked|thumbnail)\.png|frame_\d{3}\.jpg|web_[0-9a-f]{8}\.jpg")
VIDEO_COPY_SHARE = 0.6  # of the longer video's keyframes
POINT_MATCH_LIMIT = 2000  # newest fingerprints that get the slower crop search
SCHEMA = """
CREATE TABLE IF NOT EXISTS media (
  id TEXT PRIMARY KEY, case_name TEXT NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL, fmt TEXT NOT NULL,
  size INTEGER NOT NULL, sha256 TEXT NOT NULL, md5 TEXT NOT NULL, added_at TEXT NOT NULL,
  claim TEXT NOT NULL, results TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS fingerprints (
  media_id TEXT NOT NULL REFERENCES media(id), phash TEXT NOT NULL, mirror TEXT NOT NULL,
  points BLOB NOT NULL, descriptors BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS embeddings (
  media_id TEXT NOT NULL REFERENCES media(id), picture TEXT NOT NULL, vectors BLOB NOT NULL,
  PRIMARY KEY (media_id, picture));
CREATE TABLE IF NOT EXISTS web_checks (
  id TEXT PRIMARY KEY, media_id TEXT NOT NULL REFERENCES media(id), at TEXT NOT NULL, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit (
  seq INTEGER PRIMARY KEY, at TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL,
  previous TEXT NOT NULL, hash TEXT NOT NULL);
"""


@dataclass(frozen=True)
class Record:
    id: str
    case_name: str
    name: str
    kind: str
    fmt: str
    size: int
    sha256: str
    md5: str
    added_at: str
    claim: dict[str, Any]
    results: list[dict[str, Any]]

    @property
    def findings(self) -> list[dict[str, Any]]:
        return [finding for result in self.results for finding in result["findings"]]

    @property
    def picture_names(self) -> list[str]:
        if self.kind == "image":
            return [ORIGINAL]
        return [name for result in self.results for name in result["artifacts"] if name.startswith("frame_")]

    @property
    def web(self) -> list[dict[str, Any]]:
        """Web pages checked for this item, oldest check first."""
        return [result["facts"]["web"] for result in self.results if "web" in result["facts"]]

    def count(self, level: str) -> int:
        return sum(finding["level"] == level for finding in self.findings)


def entry_hash(seq: int, at: str, action: str, detail: str, previous: str) -> str:
    return hashlib.sha256(json.dumps([seq, at, action, detail, previous]).encode()).hexdigest()


def record_hash(values: tuple) -> str:
    """Covers every column, so a claim or file name cannot be changed unnoticed."""
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def default_home() -> Path:
    return Path(os.environ.get("MEDIATRACE_HOME", "mediatrace_data")).resolve()


class Vault:
    def __init__(self, home: Path | None = None) -> None:
        self.home = home or default_home()
        self.match_lock = threading.Lock()
        self._store_lock = threading.Lock()
        self.evidence_dir = self.home / "evidence"
        self.artifact_dir = self.home / "artifacts"
        for folder in (self.evidence_dir, self.artifact_dir):
            folder.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript(SCHEMA)
            if "thumb" not in {row["name"] for row in db.execute("PRAGMA table_info(fingerprints)")}:
                db.execute("ALTER TABLE fingerprints ADD COLUMN thumb BLOB NOT NULL DEFAULT x''")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.home / "vault.db", timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:  # commit or roll back
                yield db
        finally:
            db.close()

    # --- evidence -------------------------------------------------------
    def intake(self, source: Path, name: str) -> tuple[str, Evidence]:
        """Copy a file in under its hash. The original is never touched."""
        kind, fmt = identify(source)
        sha256, md5 = hash_file(source)
        stored = self.evidence_dir / f"{sha256}.{fmt}"
        # Windows refuses to open a file during its rename, so only one upload stores at a time.
        with self._store_lock:
            if not stored.exists():
                partial = stored.with_suffix(f".{uuid.uuid4().hex}.part")
                shutil.copyfile(source, partial)
                try:
                    partial.rename(stored)
                except FileExistsError:  # another MediaTrace program stored the same file first
                    partial.unlink()
        if hash_file(stored)[0] != sha256:
            raise MediaTraceError("The stored copy does not match its hash. Check the disk, then run: python -m mediatrace verify")
        media_id = uuid.uuid4().hex
        out_dir = self.artifact_dir / media_id
        out_dir.mkdir()
        evidence = Evidence(stored, clean(Path(name.replace("\\", "/")).name, 200) or "unnamed", kind, fmt,
                            stored.stat().st_size, sha256, md5, out_dir)
        self.log("intake", {"media": media_id, "sha256": sha256, "name": evidence.name})
        return media_id, evidence

    def save(self, media_id: str, case_name: str, evidence: Evidence, claim: Claim,
             results: list[Result], prints: list[Fingerprint], vectors: dict[str, np.ndarray]) -> None:
        row = (media_id, case_name, evidence.name, evidence.kind, evidence.fmt, evidence.size, evidence.sha256,
               evidence.md5, now_iso(), json.dumps(claim.to_dict()), json.dumps([result.to_dict() for result in results]))
        artifacts = {name: hash_file(evidence.out_dir / name)[0] for result in results for name in result.artifacts}
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")  # record and log entry appear together or not at all
            db.execute("INSERT INTO media VALUES (?,?,?,?,?,?,?,?,?,?,?)", row)
            db.executemany("INSERT INTO fingerprints (media_id, phash, mirror, points, descriptors, thumb) VALUES (?,?,?,?,?,?)",
                           [(media_id, f"{p.phash:016x}", f"{p.mirror:016x}", p.points, p.descriptors, p.thumb) for p in prints])
            _insert_embeddings(db, media_id, vectors)
            _append_log(db, "analysis", {"media": media_id, "record_sha256": record_hash(row), "artifacts": artifacts})

    def get(self, media_id: str) -> Record | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM media WHERE id = ?", (media_id,)).fetchone()
            web = db.execute("SELECT * FROM web_checks WHERE media_id = ? ORDER BY rowid", (media_id,)).fetchall()
        return _record(row, web) if row else None

    def recent(self, limit: int = 200) -> list[Record]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM media ORDER BY added_at DESC, rowid DESC LIMIT ?", (limit,)).fetchall()
            web = db.execute("SELECT * FROM web_checks ORDER BY rowid").fetchall()
        return [_record(row, [check for check in web if check["media_id"] == row["id"]]) for row in rows]

    def add_web_check(self, media_id: str, result: Result) -> None:
        """File a web check beside the record. The first analysis itself is never rewritten."""
        row = (uuid.uuid4().hex, media_id, now_iso(), json.dumps(result.to_dict()))
        artifacts = {name: hash_file(self.artifact_dir / media_id / name)[0] for name in result.artifacts}
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO web_checks VALUES (?,?,?,?)", row)
            _append_log(db, "web", {"media": media_id, "check": row[0], "check_sha256": record_hash(row), "artifacts": artifacts})

    # --- matching -------------------------------------------------------
    def exact_matches(self, prints: list[Fingerprint], sha256: str) -> dict[str, Match]:
        """Earlier items found by file hash, picture hash or shared points."""
        with self._connect() as db:
            same = {row["id"] for row in db.execute("SELECT id FROM media WHERE sha256 = ?", (sha256,))}
            stored = db.execute("SELECT * FROM fingerprints ORDER BY rowid DESC").fetchall() if prints else []
            hits: dict[str, list[Match]] = {}
            totals: dict[str, int] = {}
            for index, row in enumerate(stored):
                key = row["media_id"]
                totals[key] = totals.get(key, 0) + 1
                if key not in same and (match := _best_match(prints, row, index < POINT_MATCH_LIMIT)):
                    hits.setdefault(key, []).append(match)
            matches = {key: Match("identical", "identical file") for key in same}
            return matches | {key: _overall(found, len(prints), totals[key]) for key, found in hits.items()}

    def sightings(self, matches: dict[str, Match]) -> list[Sighting]:
        with self._connect() as db:
            rows = [db.execute("SELECT * FROM media WHERE id = ?", (key,)).fetchone() for key in matches]
        records = sorted((_record(row) for row in rows if row), key=lambda r: r.added_at)
        return [_sighting(record, matches[record.id]) for record in records]

    # --- CLIP vectors ---------------------------------------------------
    def embeddings(self) -> Iterator[tuple[str, str, np.ndarray]]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM embeddings ORDER BY rowid DESC LIMIT ?", (EMBEDDING_LIMIT + 1,)).fetchall()
        if len(rows) > EMBEDDING_LIMIT:
            log.warning("CLIP searched only the newest %s pictures in this vault", EMBEDDING_LIMIT)
        for row in rows[:EMBEDDING_LIMIT]:
            if not row["vectors"] or len(row["vectors"]) % VECTOR_BYTES:
                log.warning("damaged CLIP vectors for %s were skipped", row["media_id"])
                continue
            yield row["media_id"], row["picture"], np.frombuffer(row["vectors"], np.float16).reshape(-1, 512).astype(np.float32)

    def add_embeddings(self, media_id: str, vectors: dict[str, np.ndarray]) -> None:
        with self._connect() as db:
            _insert_embeddings(db, media_id, vectors)

    def without_embeddings(self) -> list[Record]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM media WHERE id NOT IN (SELECT media_id FROM embeddings) ORDER BY rowid").fetchall()
        return [_record(row) for row in rows]

    def picture_path(self, media_id: str, name: str) -> Path | None:
        """File behind a stored picture name, or None if it is missing."""
        if name != ORIGINAL:
            return self.artifact_path(media_id, name)
        record = self.get(media_id)
        if record is None or not SHA256.fullmatch(record.sha256) or record.fmt not in IMAGE_FORMATS.values():
            return None
        path = self.evidence_dir / f"{record.sha256}.{record.fmt}"
        return path if path.is_file() else None

    # --- audit log ------------------------------------------------------
    def log(self, action: str, detail: dict[str, Any]) -> str:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")  # one writer at a time keeps the chain linear
            return _append_log(db, action, detail)

    def audit(self, media_id: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = [dict(row) for row in db.execute("SELECT * FROM audit ORDER BY seq")]
        return [row for row in rows if media_id is None or json.loads(row["detail"]).get("media") == media_id]

    def verify(self, expect_hash: str = "") -> list[str]:
        """Return every integrity problem found. Empty list = all good."""
        with self._connect() as db:
            db.execute("BEGIN")  # one snapshot, so a running analysis cannot look like tampering
            entries = [dict(row) for row in db.execute("SELECT * FROM audit ORDER BY seq")]
            stored = db.execute("SELECT * FROM media").fetchall()
            web = db.execute("SELECT * FROM web_checks").fetchall()
        problems = _chain_problems(entries)
        if expect_hash and expect_hash.strip().lower() not in {row["hash"] for row in entries}:
            problems.append("The hash you saved is not in this log. Entries were removed or the log was rebuilt.")
        analysed: dict[str, dict] = {}
        for row in entries:
            if row["action"] != "analysis":
                continue
            detail = json.loads(row["detail"])
            if detail["media"] in analysed:
                problems.append(f"Log entry {row['seq']} is a second analysis of one item. MediaTrace never writes that.")
            else:
                analysed[detail["media"]] = detail
        for row in stored:
            problems += self._record_problems(row, analysed.get(row["id"]))
        problems += self._web_problems(web, entries)
        missing = analysed.keys() - {row["id"] for row in stored}
        return problems + [f"Analysed item missing from the database: {key}" for key in sorted(missing)]

    def _web_problems(self, stored: list[sqlite3.Row], entries: list[dict[str, Any]]) -> list[str]:
        logged = {detail["check"]: detail for row in entries if row["action"] == "web" and (detail := json.loads(row["detail"]))}
        problems = [f"Web check missing from the database: {key}" for key in sorted(logged.keys() - {row["id"] for row in stored})]
        for row in stored:
            detail = logged.get(row["id"])
            if detail is None or record_hash(tuple(row)) != detail["check_sha256"]:
                problems.append(f"Web check changed or not in the log: {row['id']}")
                continue
            for name, digest in detail["artifacts"].items():
                file = self.artifact_path(row["media_id"], name)
                if file is None or hash_file(file)[0] != digest:
                    problems.append(f"Saved web picture changed or missing: {name}")
        return problems

    def _record_problems(self, row: sqlite3.Row, logged: dict[str, Any] | None) -> list[str]:
        name, problems = row["name"], []
        path = self.evidence_dir / f"{row['sha256']}.{row['fmt']}"
        if not path.exists():
            problems.append(f"Evidence file missing: {name}")
        elif hash_file(path)[0] != row["sha256"]:
            problems.append(f"Evidence file changed: {name}")
        if logged is None:
            return [*problems, f"Record is not in the log: {name}"]
        if "record_sha256" in logged:
            intact = record_hash(tuple(row)) == logged["record_sha256"]
        else:  # items checked before full-record hashing was added
            intact = hashlib.sha256(row["results"].encode()).hexdigest() == logged.get("results_sha256")
        if not intact:
            problems.append(f"Stored record changed: {name}")
        for artifact, digest in logged.get("artifacts", {}).items():
            file = self.artifact_path(row["id"], artifact)
            if file is None or hash_file(file)[0] != digest:
                problems.append(f"Working picture changed or missing: {name}, {artifact}")
        return problems

    def artifact_path(self, media_id: str, name: str) -> Path | None:
        """Only names MediaTrace itself writes: a doctored vault must not expose other files."""
        if not MEDIA_ID.fullmatch(media_id) or not ARTIFACT.fullmatch(name):
            return None
        path = self.artifact_dir / media_id / name
        return path if path.is_file() else None


def _insert_embeddings(db: sqlite3.Connection, media_id: str, vectors: dict[str, np.ndarray]) -> None:
    db.executemany("INSERT OR REPLACE INTO embeddings VALUES (?,?,?)",
                   [(media_id, name, value.astype(np.float16).tobytes()) for name, value in vectors.items()])


def _append_log(db: sqlite3.Connection, action: str, detail: dict[str, Any]) -> str:
    text = json.dumps(detail, sort_keys=True)
    last = db.execute("SELECT seq, hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
    seq, previous = (last["seq"] + 1, last["hash"]) if last else (1, GENESIS)
    at = now_iso()
    digest = entry_hash(seq, at, action, text, previous)
    db.execute("INSERT INTO audit VALUES (?,?,?,?,?,?)", (seq, at, action, text, previous, digest))
    return digest


def _chain_problems(entries: list[dict[str, Any]]) -> list[str]:
    previous = GENESIS
    for seq, row in enumerate(entries, start=1):
        expected = entry_hash(row["seq"], row["at"], row["action"], row["detail"], row["previous"])
        if row["seq"] != seq or row["previous"] != previous or row["hash"] != expected:
            return [f"Log entry {row['seq']} was changed, removed or reordered."]
        previous = row["hash"]
    return []


def _overall(found: list[Match], new_frames: int, old_frames: int) -> Match:
    """Judge a whole item, not one frame: a shared intro does not make two videos the same."""
    best = min(found, key=lambda match: RANK.index(match.kind))
    frames = max(new_frames, old_frames)
    if best.kind != "copy" or frames == 1:
        return best
    copies = sum(match.kind == "copy" for match in found)
    if min(new_frames, old_frames) > 1 and copies >= VIDEO_COPY_SHARE * frames:
        return Match("copy", f"same video ({copies} of {frames} keyframes match)")
    return Match("similar", f"shares {copies} of {frames} keyframes")


def _record(row: sqlite3.Row, web: Iterable[sqlite3.Row] = ()) -> Record:
    results = [*json.loads(row["results"]), *(json.loads(check["result"]) for check in web)]
    return Record(**{**dict(row), "claim": json.loads(row["claim"]), "results": results})


def _sighting(record: Record, match: Match) -> Sighting:
    facts = {key: value for result in record.results for key, value in result["facts"].items()}
    when, taken = (datetime.fromisoformat(text) if text else None for text in (record.claim["when"], facts.get("taken_time")))
    return Sighting(record.id, record.name, match.kind, match.text, record.added_at, when,
                    record.claim["lat"], record.claim["lon"], taken)


def _best_match(prints: list[Fingerprint], row: sqlite3.Row, use_points: bool) -> Match | None:
    points, descriptors = (row["points"], row["descriptors"]) if use_points else (b"", b"")
    stored = Fingerprint(int(row["phash"], 16), int(row["mirror"], 16), points, descriptors, row["thumb"])
    found = [match for item in prints if (match := fingerprint.compare(item, stored))]
    return min(found, key=lambda match: RANK.index(match.kind), default=None)
