"""The core of MediaTrace: test what the source CLAIMS against independent evidence.

One forensic filter is weak. Two facts that cannot both be true are strong.
"""

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from mediatrace import cameras, sun
from mediatrace.models import Claim, Finding, Result

SIGHTING_TITLES = ("Same media already filed with a different story", "Looks like media filed with a different story",
                   "You already have this media", "Looks like media you already have",
                   "Looks related to an item you already have", "Similar-looking item in your vault")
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


@dataclass(frozen=True)
class WebCopy:
    """A web page that was checked for this media."""

    url: str
    title: str
    kind: str  # copy | similar | eye (the user saw it there) | "" when the picture was not found
    points: int
    readable: bool  # could any picture on the page be compared?
    dates: tuple[tuple[str, str, str], ...]  # (ISO time, basis, address that proves it)


# Who vouches for the date. A page can print any date it likes, so "page" alone is weak.
BASIS = {"archive": "archive.org saved it", "platform": "the platform dated the post", "page": "the page dates itself"}
STRONG_BASIS = {"archive", "platform"}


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


def check_sun(claim: Claim) -> list[Finding]:
    if not claim.when or claim.lat is None:
        return []
    lowest, highest = sun.day_range(claim.when, claim.lat, claim.lon)
    exact = claim.has_time and claim.zone_known
    if exact:
        height, azimuth = sun.position(claim.when, claim.lat, claim.lon)
        lowest = highest = height
        detail = f"At the claimed time the sun was {height:.0f}° high, bearing {azimuth:.0f}°."
    elif claim.has_time:
        lowest, highest = sun.range_around(claim.when, GUESSED_ZONE_HOURS, claim.lat, claim.lon)
        detail = f"Around the claimed time the sun was between {lowest:.0f}° and {highest:.0f}°. Give the UTC offset for an exact answer."
    else:
        detail = f"That day the sun moved between {lowest:.0f}° and {highest:.0f}°."
    caveat = "Depends on your own reading of day or night, and on the right UTC offset."
    # Civil twilight (-6°) can still look like daylight to a phone camera.
    if claim.light == "day" and highest < -6 - SUN_MARGIN:
        return [Finding("contradiction", "Picture shows daylight, but it was night there", detail, caveat)]
    if claim.light == "night" and lowest > sun.HORIZON + SUN_MARGIN:
        return [Finding("contradiction", "Picture shows night, but the sun was up there", detail, caveat)]
    tip = " Shadows should point to about {:.0f}°.".format((azimuth + 180) % 360) if exact and highest > 0 else ""
    return [Finding("info", "Sun position for the claim", detail + tip, "Compare this with light and shadows in the picture.")]


def check_camera(claim: Claim, facts: dict) -> list[Finding]:
    model = facts.get("Model", "")
    if not claim.when or not cameras.too_early(model, claim.when.date()):
        return []
    return [Finding("contradiction", "Camera was not on sale at the claimed date",
                    f"Claimed {claim.when:%Y-%m-%d}, but the {model} went on sale on {cameras.first_sold(model)}.",
                    "The camera name inside a file can be edited.")]


def check_web(claim: Claim, copy: WebCopy) -> list[Finding]:
    """Compare the claimed date with the oldest date that this page supports."""
    dates = sorted(((datetime.fromisoformat(when), basis) for when, basis, _ in copy.dates),
                   key=lambda item: item[0].replace(tzinfo=None))
    if not copy.kind:
        if dates and not copy.readable:
            return [Finding("notice", "Post date known, picture not compared",
                            f"{copy.title}: {dates[0][0]:%Y-%m-%d}, {BASIS[dates[0][1]]}.",
                            "MediaTrace could not see the picture there. Open it. If it is the same, check the page again and tick the box.")]
        return [Finding("info", "Picture not found on that page", copy.title, "It may load later, need a login, or be a video.")]
    same = {"copy": "same picture", "eye": "same picture, matched by your own eye"}.get(
        copy.kind, f"crop, edit or same scene ({copy.points} points line up)")
    if not dates:
        return [Finding("notice", "Found online, but without a date", f"{copy.title}: {same}.", "Look for another copy with a date.")]
    older = [(when, basis) for when, basis in dates if claim.when and _gap(claim, when)[1] and when_before(claim, when)]
    when, basis = next((item for item in older if item[1] in STRONG_BASIS), (older or dates)[0])
    detail = f"{copy.title}: {same}, online by {when:%Y-%m-%d} ({BASIS[basis]})."
    if not older:
        caveat = "An earlier copy may still exist." if claim.when else "Add the claimed date to compare."
        return [Finding("notice", "Found online", detail, caveat)]
    if basis in STRONG_BASIS and copy.kind == "copy":
        return [Finding("contradiction", "Picture was online before the claimed date", f"Claimed {claim.when:%Y-%m-%d}. {detail}",
                        "Check that the claim is about when the picture was taken.")]
    return [Finding("warning", "Looks like it was online before the claimed date", f"Claimed {claim.when:%Y-%m-%d}. {detail}",
                    "Pages can change their date or swap a picture later." if basis == "page"
                    else "This rests on your own comparison." if copy.kind == "eye"
                    else "It can also be another shot from the same spot. Compare by eye.")]


def when_before(claim: Claim, when: datetime) -> bool:
    return _gap(claim, when)[0] > timedelta(0)


def check_sightings(claim: Claim, sightings: Iterable[Sighting]) -> list[Finding]:
    found = []
    for seen in sightings:
        label = f"{seen.name}, {seen.how}, added {seen.added_at[:10]}"
        problems = _sighting_conflicts(claim, seen)
        if seen.kind == "lookalike":
            found.append(Finding("info", "Similar-looking item in your vault", label,
                                 "CLIP compares meaning. Two different beaches can look alike to it. This is not evidence."))
            continue
        if seen.kind == "scene":
            found.append(Finding("notice", "Looks related to an item you already have", label,
                                 "Same place, same object or a crop. Compare by eye."))
            continue
        if problems and not seen.same_content:
            found.append(Finding("warning", "Looks like media filed with a different story", f"{label}. {' '.join(problems)}",
                                 "Could be an edited copy, a shared clip, or another shot from the same spot. Compare by eye."))
        elif problems:
            found.append(Finding("contradiction", "Same media already filed with a different story", f"{label}. {' '.join(problems)}",
                                 "One of the two claims is wrong. It may be the earlier one."))
        else:
            found.append(Finding("notice", "You already have this media" if seen.same_content else "Looks like media you already have",
                                 f"{label}. The two claims do not conflict."))
    return found


def _sighting_conflicts(claim: Claim, seen: Sighting) -> list[str]:
    problems = []
    if claim.when and seen.claimed and abs(claim.when - seen.claimed) > timedelta(hours=36):
        problems.append(f"Dates differ: {claim.when:%Y-%m-%d} now, {seen.claimed:%Y-%m-%d} before.")
    elif claim.when and claim.when.astimezone(timezone.utc).date() > _added_day(seen) + timedelta(days=1):
        problems.append(f"It was filed on {seen.added_at[:10]}, before the claimed event.")
    if claim.when and seen.taken:
        gap, beyond = _gap(claim, seen.taken)
        if beyond and gap > timedelta(0):
            problems.append(f"That copy holds a camera time of {seen.taken:%Y-%m-%d}, before the claimed date.")
    if claim.lat is not None and seen.lat is not None:
        gap = distance_km((claim.lat, claim.lon), (seen.lat, seen.lon))
        if gap > FAR_KM:
            problems.append(f"Places are {gap:,.0f} km apart.")
    return problems


def _added_day(seen: Sighting) -> date:
    return datetime.fromisoformat(seen.added_at).date()


def analyze(claim: Claim, facts: dict, ai_labelled: bool, sightings: Iterable[Sighting]) -> Result:
    findings = [*check_time(claim, facts), *check_camera(claim, facts), *check_place(claim, facts), *check_sun(claim), *check_sightings(claim, sightings)]
    if claim.when and claim.when > datetime.now(timezone.utc) + timedelta(days=1):
        findings.append(Finding("warning", "Claimed date is in the future", f"{claim.when:%Y-%m-%d}", "Check for a typing error."))
    if ai_labelled and (claim.when or claim.lat is not None):
        findings.append(Finding("contradiction", "Claimed as a real event, labelled as AI-made",
                                "A date or place was claimed, but the file carries an AI label.",
                                "The label can be forged."))
    if not findings:
        findings.append(Finding("info", "Nothing to cross-check yet", "Add a claimed date and place to run these checks.", ""))
    return Result("claim check", findings=tuple(findings))
