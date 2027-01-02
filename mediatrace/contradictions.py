"""The core of MediaTrace: test what the source CLAIMS against independent evidence.

One forensic filter is weak. Two facts that cannot both be true are strong.
"""

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from mediatrace import sun
from mediatrace.models import Claim, Finding, Result

NEAR_KM, FAR_KM = 5, 50
# Two unzoned local times can be up to 26 h apart and still be the same instant.
ZONE_SLACK = timedelta(hours=26)
SUN_MARGIN = 3.0  # degrees
GUESSED_ZONE_HOURS = 4  # how far civil time may stray from a longitude-based guess


@dataclass(frozen=True)
class Sighting:
    """An earlier record in the vault that matches this media."""

    media_id: str
    name: str
    kind: str  # see fingerprint.Match
    how: str
    added_at: str
    claimed: datetime | None = None
    lat: float | None = None
    lon: float | None = None
    taken: datetime | None = None  # camera time found in that copy

    @property
    def same_content(self) -> bool:
        return self.kind in {"identical", "copy"}


def distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(min(1, h)))


def _read_time(facts: dict, key: str) -> datetime | None:
    return datetime.fromisoformat(facts[key]) if facts.get(key) else None


def _gap(claim: Claim, recorded: datetime) -> tuple[timedelta, bool]:
    """Return (claimed - recorded, is the gap beyond every timezone explanation?)."""
    aware = recorded.tzinfo is not None
    gap = claim.when - (recorded if aware else recorded.replace(tzinfo=timezone.utc))
    slack = timedelta(hours=2) if aware and claim.zone_known else ZONE_SLACK
    if not claim.has_time:
        slack = max(slack, timedelta(hours=36))
    return gap, abs(gap) > slack


def check_time(claim: Claim, facts: dict) -> list[Finding]:
    if not claim.when:
        return []
    found = []
    for key, label in (("taken_time", "Camera"), ("gps_time", "GPS")):
        recorded = _read_time(facts, key)
        if recorded is None:
            continue
        gap, beyond = _gap(claim, recorded)
        if not beyond:
            found.append(Finding("info", f"{label} time fits the claim", str(recorded), "Metadata can be edited to fit."))
        elif gap > timedelta(0):
            found.append(Finding("contradiction", f"{label} time is older than the claim",
                                 f"Claimed {claim.when:%Y-%m-%d}, recorded {recorded:%Y-%m-%d}. Old media may be reused.",
                                 "A wrong camera clock can cause this. Look for an earlier copy online."))
        else:
            found.append(Finding("contradiction", f"{label} time is after the claim",
                                 f"Claimed {claim.when:%Y-%m-%d}, recorded {recorded:%Y-%m-%d}.",
                                 "A wrong camera clock or a re-export can cause this."))
    return found


def check_place(claim: Claim, facts: dict) -> list[Finding]:
    if claim.lat is None or not facts.get("gps"):
        return []
    gap = distance_km((claim.lat, claim.lon), tuple(facts["gps"]))
    detail = f"File GPS is {gap:,.1f} km from the claimed place."
    if gap > FAR_KM:
        return [Finding("contradiction", "GPS is far from the claimed place", detail, "GPS tags can be edited or stale.")]
    if gap > NEAR_KM:
        return [Finding("notice", "GPS is a few km from the claimed place", detail, "City-centre coordinates often cause this.")]
    return [Finding("info", "GPS fits the claimed place", detail, "GPS tags can be edited to fit.")]
