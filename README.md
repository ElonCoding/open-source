# MediaTrace

Check whether a picture or video fits the story told about it. Runs on your own computer. It goes online only when you press a button or run a command that says so.

Most tools ask "was this edited?". The most common false post is a real, unedited photo with a false date or place. MediaTrace asks for the claim, then looks for facts that cannot both be true.

## Start

**Windows, one click:** install [Python 3.12 or newer](https://www.python.org/downloads/), then double-click `Start MediaTrace.bat`. The first start sets everything up.

Or by hand:

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m mediatrace web
```

The app opens at http://127.0.0.1:8765. Video support is included.

## When was it first online?

Social sites strip camera data, so the file alone often proves nothing. The web check fills that gap:

1. Open an item and use the search links to find an older page with the picture.
2. Paste the address of that page. MediaTrace finds the picture on the page by its pixels, then dates it.

| Who vouches for the date | Strength |
|---|---|
| archive.org saved the picture on that day (the saved pixels are compared too) | Strong |
| The platform dated the post (X, TikTok, Instagram post numbers; YouTube upload date) | Strong |
| The page prints its own date | Weak, never more than a warning |

X and TikTok do not show pictures to programs. For such posts, open the page, compare it yourself and tick the box. The report then says that you matched it by eye.

**Automatic search (optional).** Set `MEDIATRACE_VISION_KEY` to your own Google Cloud Vision key. A button then sends a copy of the picture, without its metadata, to Google and checks the pages that it lists. Google may charge for this.

## Hand evidence to someone else

"Save signed pack" makes a zip with the file, the report, a SHA-256 list, your signature and an outside time stamp from SSL.com. Only a hash is sent to SSL.com. Anyone can check it:

```powershell
python -m mediatrace verify-pack pack.zip --key "FINGERPRINT YOU WERE GIVEN"
```

It shows that nothing changed since that time. It does not show that the claim is true, and courts set their own rules. Your signing key is `mediatrace_data\signing_key.pem`. Keep it private.

## More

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
| Metadata | `metadata.py` | EXIF, GPS, clock conflicts, hidden thumbnail, data hidden after the image, signs of edited dates |
| Provenance | `provenance.py` | Validates C2PA Content Credentials offline, reads AI-generator labels |
| Forensics | `forensics.py` | JPEG ghosts, copy-move, compression quality, ELA and noise views |
| Video | `video.py` | Container facts and scene keyframes |
| Vault match | `fingerprint.py` | Finds resized, mirrored, cropped or video copies among media you checked before |
| CLIP match | `clip.py`, `visual.py` | Suggests edited copies by meaning, then confirms them by geometry |
| Web check | `webseen.py`, `webdates.py`, `fetch.py` | Confirms the picture on a web page and finds the earliest date with proof |
| Signed pack | `pack.py` | Signature and outside time stamp that others can check |
| Sun and shadow | `sun.py` | Sun height and bearing, and time of day from a shadow |

To add one, write `analyze(evidence) -> Result` and list it in `pipeline.py`.

## Commands

| Command | Use |
|---|---|
| `python -m mediatrace web` | Local web app |
| `python -m mediatrace check FILE` | Analyse one file (`--report out.html` saves a report) |
| `python -m mediatrace online ITEM URL` | Look for the item's picture on web pages and date it |
| `python -m mediatrace pack ITEM out.zip` | Save a signed evidence pack |
| `python -m mediatrace verify-pack FILE` | Check a pack from anyone |
| `python -m mediatrace sun` | Sun position, or time windows from `--height` and `--shadow` |
| `python -m mediatrace verify` | Re-hash evidence and check the audit log (`--report FILE` checks a report, `--expect-hash HASH` finds removed log entries) |
| `python -m mediatrace clip` | Install the CLIP model and index older items |
| `python -m mediatrace demo` | Make sample files |

Data is kept in `mediatrace_data`, or in the folder named by `MEDIATRACE_HOME`. It is not encrypted.

## Limits

- It never says "real" or "fake". A clean result proves nothing.
- Metadata and AI labels can be forged or removed. Camera dates and GPS that fit a claim are shown as "Fits, weak proof".
- Pixel tests miss many edits, above all on social media copies. See [REPORT.md](REPORT.md) for measured rates.
- "Earlier copies" means copies in your own vault. Without a Google key, you search the web yourself.
- The audit log shows quiet edits. Someone with full access to the computer could rebuild it, so keep the latest log hash elsewhere.
- No face recognition, on purpose.

## Tests

```powershell
pip install -r requirements-dev.txt
python -m pytest -n 3 --cov=mediatrace
```
