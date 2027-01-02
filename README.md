# MediaTrace

Check whether a picture or video fits the story told about it. Runs on your own computer. Nothing is uploaded unless you click a search or map link. The `clip` command downloads one model file, once.

Most tools ask "was this edited?". The most common false post is a real, unedited photo with a false date or place. MediaTrace asks for the claim, then looks for facts that cannot both be true.

## Start

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m mediatrace web
```

The app opens at http://127.0.0.1:8765. Video needs ffmpeg: `winget install Gyan.FFmpeg`.

Turn on CLIP match, which finds hard crops, filtered copies and screenshots (89 MB download, once):

```powershell
python -m mediatrace clip
```

Try it with safe, synthetic samples:

```powershell
python -m mediatrace demo
python -m mediatrace check demo_media\1_old_photo.jpg --date 2026-12-30 --lat 19.07 --lon 72.87
```

## The sub-models

Each one runs alone. If one fails, the others still report.

| Sub-model | File | What it does |
|---|---|---|
| Claim check | `contradictions.py` | Claimed date, place and light against camera time, GPS, sun and earlier copies |
| Metadata | `metadata.py` | EXIF, GPS, clock conflicts, hidden thumbnail, data hidden after the image |
| Provenance | `provenance.py` | Validates C2PA Content Credentials offline, reads AI-generator labels |
| Forensics | `forensics.py` | JPEG ghosts, copy-move, compression quality, ELA and noise views |
| Video | `video.py` | Container facts and scene keyframes |
| Vault match | `fingerprint.py` | Finds resized, mirrored, cropped or video copies among media you checked before |
| CLIP match | `clip.py`, `visual.py` | Suggests edited copies by meaning, then confirms them by geometry |
| Sun and shadow | `sun.py` | Sun height and bearing, and time of day from a shadow |

To add one, write `analyze(evidence) -> Result` and list it in `pipeline.py`.

## Commands

| Command | Use |
|---|---|
| `python -m mediatrace web` | Local web app |
| `python -m mediatrace check FILE` | Analyse one file (`--report out.html` saves a report) |
| `python -m mediatrace sun` | Sun position, or time windows from `--height` and `--shadow` |
| `python -m mediatrace verify` | Re-hash evidence and check the audit log (`--report FILE` checks a report, `--expect-hash HASH` finds removed log entries) |
| `python -m mediatrace clip` | Install the CLIP model and index older items |
| `python -m mediatrace demo` | Make sample files |

Data is kept in `mediatrace_data`, or in the folder named by `MEDIATRACE_HOME`. It is not encrypted.

## Limits

- It never says "real" or "fake". A clean result proves nothing.
- Metadata and AI labels can be forged or removed.
- Pixel tests miss many edits, above all on social media copies. See [REPORT.md](REPORT.md) for measured rates.
- "Earlier copies" means copies in your own vault, not on the web.
- The audit log shows quiet edits. Someone with full access to the computer could rebuild it, so keep the latest log hash elsewhere.
- No face recognition, on purpose.

## Tests

```powershell
pip install -r requirements-dev.txt
python -m pytest -n 3 --cov=mediatrace
```
