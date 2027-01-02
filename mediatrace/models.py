"""Shared immutable data types."""

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Ordered from weakest to strongest. There is deliberately no "fake score":
# one number would hide which signal fired and how reliable it is.
LEVELS = ("info", "notice", "warning", "contradiction")


class MediaTraceError(Exception):
    """An expected failure whose message is safe to show to the user."""

    def __init__(self, message: str, field: str = "") -> None:
        super().__init__(message)
        self.field = field  # form field to point at, if one is to blame


@dataclass(frozen=True)
class Finding:
    level: str
    title: str
    detail: str
    caveat: str = ""

    def __post_init__(self) -> None:
        if self.level not in LEVELS:
            raise ValueError(f"unknown level: {self.level}")


@dataclass(frozen=True)
class Result:
    """Output of one analyzer."""

    analyzer: str
    status: str = "ok"  # ok | skipped | error
    message: str = ""
    findings: tuple[Finding, ...] = ()
    facts: dict[str, Any] = field(default_factory=dict)
    artifacts: tuple[str, ...] = ()  # file names inside the artifact folder

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Claim:
    """What the source SAYS about the media. Every field is optional."""

    when: datetime | None = None  # timezone-aware
    has_time: bool = False
    zone_known: bool = True  # False: the UTC offset was guessed
    lat: float | None = None
    lon: float | None = None
    light: str = "unknown"  # day | night | unknown, as observed by the analyst
    source_url: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "when": self.when.isoformat() if self.when else None}


@dataclass(frozen=True)
class Evidence:
    """A stored, hashed copy of the submitted file."""

    path: Path
    name: str
    kind: str  # image | video
    fmt: str
    size: int
    sha256: str
    md5: str
    out_dir: Path


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
