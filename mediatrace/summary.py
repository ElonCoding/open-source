"""Turns stored results into plain words: what was claimed, beside what was found."""

from dataclasses import dataclass, fields
from datetime import datetime
from typing import Any

from mediatrace.contradictions import BASIS, SIGHTING_TITLES, check_place, check_sun, check_time
from mediatrace.models import LEVELS, Claim, Finding
from mediatrace.vault import Record

STATUS = {"contradiction": "Conflict", "warning": "Look closer", "notice": "Note", "info": "Fits", "weak": "Fits, weak proof", "": "Not checked"}
ADVICE = {
    "contradiction": "Do not repeat the claim yet. Start with the rows marked Conflict, then look for an earlier copy.",
    "warning": "Look at the points below yourself. Each one also has an innocent cause.",
    "info": "Keep checking: look for the oldest copy online, then ask the source for the original file.",
}
LIGHT = {"day": "Daylight", "night": "Night"}
INTERNAL_FACTS = {"web", "matches", "ghost", "ai_generated", "clip_pictures", "fingerprints", "c2pa", "thumbnail_difference", "clone_points"}
FACT_LABELS = {
    "dimensions": "Size in pixels", "Make": "Camera maker", "Model": "Camera model", "LensModel": "Lens",
    "Software": "Saved by", "DateTime": "File changed", "DateTimeOriginal": "Picture taken", "DateTimeDigitized": "Digitised",
    "OffsetTimeOriginal": "UTC offset", "ImageDescription": "Description", "ExposureTime": "Exposure", "FNumber": "Aperture",
    "ISOSpeedRatings": "ISO", "FocalLength": "Focal length", "gps": "GPS position", "ai_markers": "AI labels",
    "jpeg_quality": "JPEG quality", "duration_seconds": "Length in seconds", "keyframes": "Key frames", "audio": "Has sound",
}
# Repeats of EXIF tags that already have a row of their own.
DERIVED = {"taken_time": "DateTimeOriginal", "modified_time": "DateTime"}


@dataclass(frozen=True)
class Row:
    topic: str
    claimed: str
    found: str
    level: str  # "" = could not be checked

    @property
    def status(self) -> str:
        return STATUS[self.level]


def merged_facts(record: Record) -> dict[str, Any]:
    return {key: value for result in record.results for key, value in result["facts"].items()}


def claim_of(record: Record) -> Claim:
    """Rebuild the claim. Older records may lack newer fields, which then take their defaults."""
    known = {item.name for item in fields(Claim)}
    values = {key: value for key, value in record.claim.items() if key in known}
    return Claim(**{**values, "when": datetime.fromisoformat(values["when"]) if values.get("when") else None})


def _when(moment: datetime, with_time: bool = True) -> str:
    text = f"{moment.day} {moment:%B %Y}"
    return f"{text}, {moment:%H:%M}" if with_time else text


def _worst(findings: list[Finding]) -> str:
    return max((f.level for f in findings), key=LEVELS.index, default="")


def _file_proof(findings: list[Finding]) -> str:
    """Dates and GPS inside a file take a minute to forge. They can expose a claim, but hardly support one."""
    return "weak" if (level := _worst(findings)) == "info" else level


def _web_row(record: Record, claim: Claim) -> Row:
    claimed = _when(claim.when, False) if claim.when else "No date given"
    seen = [item for item in record.web if item["kind"] and item["dates"]]
    if not seen:
        return Row("First seen online", claimed, "No dated copy found yet" if record.web else "Not searched yet. Use the web check below.", "")
    when, basis, item = min(((when, basis, item) for item in seen for when, basis, _ in item["dates"]), key=lambda x: x[0][:10])
    levels = [f["level"] for r in record.results if "web" in r["facts"] for f in r["findings"]]
    return Row("First seen online", claimed, f"By {_when(datetime.fromisoformat(when), False)}, {BASIS[basis]}: {item['title']}",
               max(levels, key=LEVELS.index, default=""))


def web_checks(record: Record) -> list[dict[str, Any]]:
    """Checked pages for the item page, newest check first."""
    return [{**result["facts"]["web"], "finding": result["findings"][0], "message": result["message"],
             "dates": [(_when(datetime.fromisoformat(when), False), BASIS[basis], proof)
                       for when, basis, proof in result["facts"]["web"]["dates"]]}
            for result in reversed(record.results) if "web" in result["facts"]]


def _date_row(claim: Claim, facts: dict) -> Row:
    times = [f"{label}: {_when(datetime.fromisoformat(facts[key]))}"
             for key, label in (("taken_time", "Camera clock"), ("gps_time", "GPS clock")) if facts.get(key)]
    return Row("Date", _when(claim.when, claim.has_time) if claim.when else "Not given",
               ". ".join(times) or "The file holds no time", _file_proof(check_time(claim, facts)))


def _place_row(claim: Claim, facts: dict) -> Row:
    checks = check_place(claim, facts)
    place = facts.get("gps")
    found = f"{place[0]:.4f}, {place[1]:.4f}" if place else "The file holds no position"
    return Row("Place", f"{claim.lat:.4f}, {claim.lon:.4f}" if claim.lat is not None else "Not given",
               ". ".join([found, *(check.detail for check in checks)]), _file_proof(checks))


def _light_row(claim: Claim) -> Row:
    checks = check_sun(claim)
    return Row("Light", LIGHT.get(claim.light, "Not given"), checks[0].detail if checks else "Needs a date and a place",
               _worst(checks) if claim.light in LIGHT else "")


def ranked_matches(record: Record) -> list[dict[str, str]]:
    """Matches with the most serious first."""
    def rank(match: dict[str, str]) -> int:
        levels = [LEVELS.index(f["level"]) for f in record.findings
                  if f["title"] in SIGHTING_TITLES and f["detail"].startswith(f"{match['name']}, {match['how']}")]
        return max(levels, default=-1)

    return sorted(merged_facts(record).get("matches", []), key=rank, reverse=True)


def _copies_row(record: Record, claim: Claim, facts: dict) -> Row:
    seen = [f for f in record.findings if f["title"] in SIGHTING_TITLES]
    names = list(dict.fromkeys(match["name"] for match in ranked_matches(record)))
    strongest = max(seen, key=lambda f: LEVELS.index(f["level"]), default={"level": "", "detail": ""})
    level = strongest["level"]
    found = f"In your vault: {', '.join(names[:3])}" + (f" and {len(names) - 3} more" if len(names) > 3 else "")
    if level in {"contradiction", "warning"}:  # say why, not only that there is a clash
        found = f"{names[0]}. {strongest['detail'].partition('. ')[2]}"
    return Row("Earlier copies", _when(claim.when, False) if claim.when else "No date given",
               found if names else "None in your vault", "notice" if level == "info" else level)


def _origin_row(facts: dict) -> Row | None:
    signed = facts.get("c2pa") or {}
    labels = [*facts.get("ai_markers", []), *(["Content Credentials report AI use"] if signed.get("ai") else [])]
    if not labels and not signed:
        return None
    intact = signed.get("state", "").lower() != "invalid"
    if signed:
        labels = [f"Signed by {signed.get('signer') or 'an unknown signer'}" + ("" if intact else ", but the check failed"), *labels]
    return Row("Origin label", "Not given", ". ".join(labels), "notice" if signed and intact and len(labels) == 1 else "warning")


def comparison(record: Record) -> list[Row]:
    claim, facts = claim_of(record), merged_facts(record)
    rows = [_date_row(claim, facts), _place_row(claim, facts), _light_row(claim), _web_row(record, claim), _copies_row(record, claim, facts), _origin_row(facts)]
    return [row for row in rows if row]


def short_result(record: Record) -> tuple[str, str]:
    """Level and a few words for lists."""
    if count := record.count("contradiction"):
        return "contradiction", f"{count} conflict{'s' * (count > 1)}"
    if count := record.count("warning"):
        return "warning", f"{count} to look at"
    return "info", "No conflict found"


def story(record: Record) -> list[tuple[str, str]]:
    """The few facts that matter when two copies are compared."""
    claim, facts = claim_of(record), merged_facts(record)
    return [("Claimed date", _when(claim.when, claim.has_time) if claim.when else "Not given"),
            ("Camera clock", _when(datetime.fromisoformat(facts["taken_time"])) if facts.get("taken_time") else "None in file"),
            ("Added here", record.added_at[:10])]


def readable_facts(record: Record) -> list[tuple[str, str]]:
    facts = merged_facts(record)
    rows = []
    for key, value in facts.items():
        if key in INTERNAL_FACTS or DERIVED.get(key) in facts or value in (None, "", [], 0):
            continue
        text = ", ".join(map(str, value)) if isinstance(value, list) else {True: "Yes", False: "No"}.get(value, str(value))
        rows.append((FACT_LABELS.get(key, key.replace("_", " ").capitalize()), text))
    return rows
