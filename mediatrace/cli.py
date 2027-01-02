"""Command line entry point."""

import argparse
import math
import sys
from pathlib import Path

from mediatrace import __version__, sun
from mediatrace.intake import parse_claim
from mediatrace.models import LEVELS, MediaTraceError
from mediatrace.pipeline import bottom_line, run
from mediatrace.vault import Record, Vault


def _claim_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--date", default="", help="claimed date, YYYY-MM-DD")
    parser.add_argument("--time", default="", help="claimed local time, HH:MM")
    parser.add_argument("--utc-offset", default="", help="hours from UTC at that place, e.g. 5.5")
    parser.add_argument("--lat", default="", help="claimed latitude (write --lat=-33.8 if negative)")
    parser.add_argument("--lon", default="", help="claimed longitude")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mediatrace", description="Check what a picture or video claims against the evidence.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)

    web = commands.add_parser("web", help="open the local web app")
    web.add_argument("--port", type=int, default=8765)
    web.add_argument("--no-browser", action="store_true")

    check = commands.add_parser("check", help="analyse one file")
    check.add_argument("file", type=Path)
    check.add_argument("--case", default="")
    _claim_options(check)
    check.add_argument("--light", choices=("day", "night", "unknown"), default="unknown", help="what you see in the picture")
    check.add_argument("--url", default="", help="where the media was posted")
    check.add_argument("--report", type=Path, help="write a .html or .json report here")

    shadow = commands.add_parser("sun", help="sun position, or time of day from a shadow")
    _claim_options(shadow)
    shadow.add_argument("--height", type=float, help="height of an upright object")
    shadow.add_argument("--shadow", type=float, help="length of its shadow, same unit")

    verify = commands.add_parser("verify", help="check evidence files and the audit log for tampering")
    verify.add_argument("--report", type=Path, help="also check that this report came from this vault, unchanged")

    verify.add_argument("--expect-hash", default="", help="a log hash you saved earlier; finds removed entries")

    online = commands.add_parser("online", help="check web pages for an earlier copy of an item")
    online.add_argument("item", help="item id, shown by 'check'")
    online.add_argument("pages", nargs="+", help="web addresses to check")

    online.add_argument("--seen", action="store_true", help="you opened the page and saw the same picture there")

    bundle = commands.add_parser("pack", help="save a signed evidence pack with an outside time stamp")
    bundle.add_argument("item", help="item id, shown by 'check'")
    bundle.add_argument("out", type=Path, help="name of the .zip to write")

    judge = commands.add_parser("verify-pack", help="check a signed evidence pack from anyone")
    judge.add_argument("file", type=Path)
    judge.add_argument("--key", default="", help="key fingerprint the signer gave you")

    commands.add_parser("clip", help="turn on CLIP match: downloads an 89 MB model once, then indexes your vault")

    demo = commands.add_parser("demo", help="create sample files to try the tool on")
    demo.add_argument("--out", type=Path, default=Path("demo_media"))
    return parser


def _check(args: argparse.Namespace) -> int:
    if not args.file.is_file():
        raise MediaTraceError(f"No such file: {args.file}")
    if args.report and args.report.suffix not in {".html", ".json"}:
        raise MediaTraceError("Report name must end in .html or .json.")
    claim = parse_claim(args.date, args.time, args.utc_offset, args.lat, args.lon, args.light, args.url)
    vault = Vault()
    record = run(vault, args.file, args.file.name, claim, args.case)
    print(f"\n{record.name}\nItem {record.id}\nSHA-256 {record.sha256}\n\n>> {bottom_line(record)[1]}\n")
    for finding in sorted(record.findings, key=lambda f: -LEVELS.index(f["level"])):
        print(f"[{finding['level'].upper()}] {finding['title']}\n    {finding['detail']}")
        if finding["caveat"]:
            print(f"    But: {finding['caveat']}")
    for result in record.results:
        if result["status"] == "error":
            print(f"[NOT RUN] {result['analyzer']}: {result['message']}")
    if args.report:
        from mediatrace.report import build
        args.report.write_bytes(build(vault, record, args.report.suffix[1:]))
        print(f"\nReport: {args.report.resolve()}")
    return 0


def _sun(args: argparse.Namespace) -> int:
    claim = parse_claim(args.date, args.time, args.utc_offset, args.lat, args.lon)
    if not claim.when or claim.lat is None:
        raise MediaTraceError("sun needs --date, --lat and --lon.")
    if not claim.zone_known:
        print(f"No --utc-offset given. Guessed {claim.when:%z} from the longitude. Real clocks can differ by hours.")
    if claim.has_time:
        height, azimuth = sun.position(claim.when, claim.lat, claim.lon)
        print(f"Sun height {height:.1f} deg, bearing {azimuth:.1f} deg. Shadows point to {(azimuth + 180) % 360:.1f} deg.")
    if args.height is not None or args.shadow is not None:
        if not args.height or not args.shadow or not all(math.isfinite(v) and v > 0 for v in (args.height, args.shadow)):
            raise MediaTraceError("Give both --height and --shadow, above zero.")
        height = sun.shadow_elevation(args.height, args.shadow)
        print(f"Shadow means the sun was {height:.1f} deg high. Possible local times:")
        windows = sun.times_for_elevation(claim.when, claim.lat, claim.lon, height)
        for start, end in windows:
            print(f"  {start:%H:%M} to {end:%H:%M}")
        if not windows:
            print("  none: the sun never stood at that height there on that day")
    elif not claim.has_time:
        lowest, highest = sun.day_range(claim.when, claim.lat, claim.lon)
        print(f"Sun height that day: {lowest:.1f} to {highest:.1f} deg.")
    return 0


def _verify(args: argparse.Namespace) -> int:
    from mediatrace.report import is_logged

    vault = Vault()
    problems = vault.verify(args.expect_hash)
    if args.report:
        if not args.report.is_file():
            raise MediaTraceError(f"No such file: {args.report}")
        if not is_logged(vault, args.report):
            problems.append(f"Report is changed or not from this vault: {args.report}")
    entries = vault.audit()
    print("\n".join(problems) if problems else f"OK. {len(entries)} log entries and all evidence files are intact.")
    if entries:
        print(f"Latest log hash: {entries[-1]['hash']}\nKeep a copy elsewhere. It proves the log was not rebuilt later.")
    return 1 if problems else 0


def _item(vault: Vault, media_id: str) -> Record:
    record = vault.get(media_id)
    if record is None:
        raise MediaTraceError(f"No item with this id: {media_id}")
    return record


def _online(args: argparse.Namespace) -> int:
    from mediatrace import webseen

    vault, failed = Vault(), 0
    for page in args.pages:
        try:
            result = webseen.check(vault, _item(vault, args.item), page, args.seen)
        except MediaTraceError as exc:
            failed += 1
            print(f"[NOT READ] {page}\n    {exc}")
            continue
        for finding in result.findings:
            print(f"[{finding.level.upper()}] {finding.title}\n    {finding.detail}\n    But: {finding.caveat}")
        if result.message:
            print(f"    Note: {result.message}")
    return 1 if failed else 0


def _pack(args: argparse.Namespace) -> int:
    from mediatrace import pack

    vault = Vault()
    record = _item(vault, args.item)
    with args.out.open("xb") as file:
        stamped = pack.build(vault, record, file)
    print(f"Saved {args.out.resolve()}" + ("" if stamped else "\nNo outside time stamp: SSL.com could not be reached."))
    return 0


def _verify_pack(args: argparse.Namespace) -> int:
    from mediatrace import pack

    verdict = pack.verify(args.file)
    problems = list(verdict.problems)
    if args.key and not pack.same_key(args.key, verdict.signer):
        problems.append("The pack was signed with a different key than the one you gave.")
    print("\n".join(problems) if problems else "OK. Nothing in the pack changed since it was signed.")
    print(f"Signer key: {verdict.signer}")
    print(f"Existed at: {verdict.stamped:%Y-%m-%d %H:%M} UTC, says SSL.com" if verdict.stamped else "No outside time stamp.")
    return 1 if problems else 0


def _web(args: argparse.Namespace) -> int:
    from mediatrace.web import serve

    serve(args.port, open_browser=not args.no_browser)
    return 0


def _clip(_args: argparse.Namespace) -> int:
    from mediatrace import clip, visual

    vault = Vault()
    if not clip.model_path(vault.home).exists():
        print(f"Downloading {clip.MODEL_BYTES // 1_000_000} MB from huggingface.co ...", flush=True)
    print("Model installed and its hash checked." if clip.install(vault.home) else "Model is already installed.")
    done, failed = visual.index_missing(vault)
    print(f"CLIP match is on. Indexed {done} older item(s).")
    for name in failed:
        print(f"Could not index: {name}")
    return 1 if failed else 0


def _demo(args: argparse.Namespace) -> int:
    from mediatrace.demo import create

    for path, hint in create(args.out):
        print(f"{path}\n    {hint}")
    return 0


def main(argv: list[str] | None = None) -> int:
    # Windows pipes default to a legacy code page that cannot print every file name.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    handlers = {"web": _web, "check": _check, "sun": _sun, "verify": _verify, "clip": _clip, "demo": _demo,
                "online": _online, "pack": _pack, "verify-pack": _verify_pack}
    try:
        return handlers[args.command](args)
    except (MediaTraceError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
