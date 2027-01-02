"""Video container facts and scene keyframes, through ffprobe and ffmpeg."""

import json
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

import imageio_ffmpeg

from mediatrace.metadata import clean
from mediatrace.models import Evidence, Finding, MediaTraceError, Result

MAX_FRAMES = 24
MAX_FRAME_PIXELS = 36_000_000  # 8K video is 33 million
TIMEOUT = 300
SCENE_CHANGE = 0.3
DEMUXERS = {"mp4": "mov", "mov": "mov", "mkv": "matroska", "avi": "avi"}


def _run(tool: str, args: list[str], errors: bool = False) -> str:
    """Return what the tool printed, from its error stream if asked."""
    binary = shutil.which(tool) or (imageio_ffmpeg.get_ffmpeg_exe() if tool == "ffmpeg" else None)
    if not binary:
        raise MediaTraceError(f"{tool} is not installed.")
    if os.path.samefile(Path(binary).resolve().parent, Path.cwd()):
        # Windows looks in the current folder first, where a downloaded file could pose as ffmpeg.
        raise MediaTraceError(f"Refusing to run {tool} from the current folder.")
    try:
        done = subprocess.run([binary, *args], capture_output=True, timeout=TIMEOUT, check=True, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        raise MediaTraceError(f"{tool} took over {TIMEOUT} seconds.") from exc
    except subprocess.CalledProcessError as exc:
        raise MediaTraceError(f"{tool} could not read this video.") from exc
    return (done.stderr if errors else done.stdout).decode("utf-8", "replace")


def _input(evidence: Evidence) -> list[str]:
    """Pin the demuxer and allow only local files, so a crafted file cannot make ffmpeg go online."""
    return ["-v", "error", "-protocol_whitelist", "file", "-f", DEMUXERS[evidence.fmt], "-i", str(evidence.path)]


def probe(evidence: Evidence) -> dict[str, Any]:
    if not shutil.which("ffprobe"):  # the bundled copy has ffmpeg only
        return parse_listing(_run("ffmpeg", ["-hide_banner", "-nostdin", *_input(evidence), "-v", "info",
                                             "-map", "0:v:0?", "-c", "copy", "-t", "0", "-f", "null", "-"], errors=True))
    return json.loads(_run("ffprobe", ["-show_format", "-show_streams", "-of", "json", *_input(evidence)]))


def parse_listing(text: str) -> dict[str, Any]:
    """Read the facts ffmpeg prints about its input, in the shape ffprobe gives."""
    text = text.replace("\r", "").partition("\nOutput #")[0]
    head, _, body = text.partition("  Duration: ")
    tags = {key: value for key, value in re.findall(r"^    (\S[^:\n]*?)\s*: (.*)$", head, re.M)}
    streams = []
    for kind, codec, rest in re.findall(r"^  Stream #0:\d+.*?: (Video|Audio): (\w+)(.*)$", body, re.M):
        size = re.search(r"\b(\d{2,5})x(\d{2,5})\b", rest)
        streams.append({"codec_type": kind.lower(), "codec_name": codec,
                        **({"width": int(size[1]), "height": int(size[2])} if size else {})})
    clock = re.match(r"(\d+):(\d+):([\d.]+)", body)
    seconds = f"{int(clock[1]) * 3600 + int(clock[2]) * 60 + float(clock[3]):.2f}" if clock else "unknown"
    return {"format": {"tags": tags, "duration": seconds}, "streams": streams}


def keyframes(evidence: Evidence) -> list[Path]:
    """First frame, every scene change, and one frame each 10 seconds."""
    pick = f"select='eq(n,0)+gt(scene,{SCENE_CHANGE})+gte(t-prev_selected_t,10)'"
    fit = "scale='min(1280,iw)':'min(1280,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2"
    _run("ffmpeg", ["-nostdin", "-y", "-threads", "2", "-max_pixels", str(MAX_FRAME_PIXELS), *_input(evidence),
                    "-map", "0:v:0", "-vf", f"{pick},{fit}",
                    "-fps_mode", "vfr", "-frames:v", str(MAX_FRAMES), str(evidence.out_dir / "frame_%03d.jpg")])
    return sorted(evidence.out_dir.glob("frame_*.jpg"))


def parse_location(text: str) -> tuple[float, float] | None:
    """ISO 6709, e.g. +28.6139+077.2090/"""
    match = re.match(r"([+-]\d{1,2}(?:\.\d+)?)([+-]\d{1,3}(?:\.\d+)?)", text)
    if not match:
        return None
    lat, lon = float(match[1]), float(match[2])
    return (lat, lon) if abs(lat) <= 90 and abs(lon) <= 180 and (lat or lon) else None


def _creation(tags: dict[str, str]) -> datetime | None:
    try:
        made = datetime.fromisoformat(tags.get("creation_time", ""))
    except ValueError:
        return None
    return made if made.tzinfo and made.year > 1971 else None  # 1904/1970 = field left empty


def analyze(evidence: Evidence) -> Result:
    info = probe(evidence)
    tags = {key.lower(): clean(value) for key, value in info.get("format", {}).get("tags", {}).items()}
    stream = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    if stream is None:
        raise MediaTraceError("The file has no video track.")
    if int(stream.get("width") or 0) * int(stream.get("height") or 0) > MAX_FRAME_PIXELS:
        raise MediaTraceError("Video frames are too large to decode safely.")
    facts: dict[str, Any] = {
        "dimensions": f"{stream.get('width')} x {stream.get('height')}", "codec": clean(stream.get("codec_name")),
        "duration_seconds": clean(info["format"].get("duration", "unknown")),
        "audio": any(s.get("codec_type") == "audio" for s in info["streams"]),
    }
    facts |= {key: tags[key] for key in ("encoder", "com.apple.quicktime.make", "com.apple.quicktime.model",
                                        "com.android.version") if key in tags}
    findings = []
    if made := _creation(tags):
        # The field says UTC, but many cameras write local time there. Treat the zone as unknown.
        facts["taken_time"] = made.replace(tzinfo=None).isoformat()
    place = parse_location(tags.get("com.apple.quicktime.location.iso6709", "") or tags.get("location", ""))
    if place:
        facts["gps"] = list(place)
        findings.append(Finding("notice", "GPS position inside file", f"{place[0]}, {place[1]}",
                                "GPS tags are easy to edit. This may be a private home."))
    if tags.get("encoder", "").lower().startswith("lavf"):
        findings.append(Finding("notice", "Re-saved by software", f"Encoder: {tags['encoder']}",
                                "Not the camera original. Normal for downloads from social media."))
    frames = keyframes(evidence)
    facts["keyframes"] = len(frames)
    if not findings:
        findings.append(Finding("info", "No unusual container facts", "Nothing stands out.", "This does not show the video is real."))
    return Result("video", findings=tuple(findings), facts=facts, artifacts=tuple(frame.name for frame in frames))
