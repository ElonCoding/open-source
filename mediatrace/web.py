"""Local web app. Binds to this computer only and has no remote assets."""

import io
import logging
import tempfile
import threading
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, Response, abort, redirect, render_template, request, send_file, send_from_directory, url_for

from PIL import Image, ImageOps

from mediatrace import clip, pack, report, search, summary, sun, visual, webfind, webseen
from mediatrace.intake import MAX_BYTES, parse_claim, parse_place
from mediatrace.models import MediaTraceError
from mediatrace.pipeline import bottom_line, run
from mediatrace.vault import Record, Vault

LOCAL_HOSTS = {"127.0.0.1", "localhost"}
CLAIM_FIELDS = ("date", "time", "utc_offset", "light", "source_url", "note")
SUN_FIELDS = ("date", "time", "utc_offset")
THUMB_SIDE = 480
LOG_ACTIONS = {"intake": "File added", "analysis": "File checked", "report": "Report saved",
               "web": "Web page checked", "web search": "Picture sent to Google Vision", "pack": "Signed pack saved"}
PACK_MEMORY = 20_000_000  # larger packs go through a temporary file
# A wrong guess creates false conflicts, so "not sure" comes first and is handled safely.
UTC_OFFSETS = (
    ("-10", "UTC-10, Hawaii"), ("-9", "UTC-9, Alaska"), ("-8", "UTC-8, Los Angeles"), ("-7", "UTC-7, Denver"),
    ("-6", "UTC-6, Chicago, Mexico City"), ("-5", "UTC-5, New York, Lima"), ("-4", "UTC-4, Santiago, Halifax"),
    ("-3.5", "UTC-3:30, Newfoundland"), ("-3", "UTC-3, Sao Paulo, Buenos Aires"), ("-2", "UTC-2"), ("-1", "UTC-1, Azores"),
    ("0", "UTC, London, Accra"), ("1", "UTC+1, Paris, Lagos"), ("2", "UTC+2, Cairo, Kyiv"), ("3", "UTC+3, Moscow, Nairobi"),
    ("3.5", "UTC+3:30, Tehran"), ("4", "UTC+4, Dubai"), ("4.5", "UTC+4:30, Kabul"), ("5", "UTC+5, Karachi"),
    ("5.5", "UTC+5:30, India, Sri Lanka"), ("5.75", "UTC+5:45, Nepal"), ("6", "UTC+6, Dhaka"), ("6.5", "UTC+6:30, Myanmar"),
    ("7", "UTC+7, Bangkok, Jakarta"), ("8", "UTC+8, Beijing, Manila"), ("9", "UTC+9, Tokyo, Seoul"),
    ("9.5", "UTC+9:30, Darwin"), ("10", "UTC+10, Sydney"), ("11", "UTC+11, Solomon Islands"), ("12", "UTC+12, Auckland"),
    ("13", "UTC+13, Samoa"), ("14", "UTC+14, Kiribati"))


def _guard_request() -> None:
    """Block DNS rebinding (wrong Host) and posts from other websites (wrong Origin)."""
    if urlsplit(f"//{request.host}").hostname not in LOCAL_HOSTS:
        abort(403)
    if request.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}:
        abort(403)
    if request.method == "POST" and request.headers.get("Origin") != f"http://{request.host}":
        abort(403)


def _headers(response: Response) -> Response:
    response.headers.setdefault("Content-Security-Policy",
                                "default-src 'none'; img-src 'self' blob:; style-src 'self'; script-src 'self'; form-action 'self'; "
                                "base-uri 'none'; frame-ancestors 'none'")
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"  # keeps Origin on our forms, hides us from other sites
    response.headers["Cache-Control"] = "no-store"
    return response


def _form(fields: tuple[str, ...]) -> dict[str, str]:
    lat, lon = parse_place(request.form.get("place", ""))
    values = {"lat": lat, "lon": lon, **{name: request.form.get(name, "") for name in fields}}
    return {**values, **({"light": values.get("light") or "unknown"} if "light" in fields else {})}


def _item_page(vault: Vault, record: Record, error: MediaTraceError | None = None) -> str:
    level, sentence = bottom_line(record)
    facts = {key: value for result in record.results for key, value in result["facts"].items()}
    place = facts.get("gps")
    claimed = (record.claim["lat"], record.claim["lon"])
    return render_template(
        "item.html", record=record, error=error, web=summary.web_checks(record), can_search=webfind.ready(), level=level, sentence=sentence, trail=vault.audit(record.id),
        rows=summary.comparison(record), facts=summary.readable_facts(record), advice=summary.ADVICE[level],
        own_story=summary.story(record), compared=_compared(vault, summary.ranked_matches(record)),
        links=search.by_url(record.claim["source_url"]), uploads=search.BY_UPLOAD,
        file_map=search.map_link(*place) if place else None,
        claim_map=search.map_link(*claimed) if claimed[0] is not None else None,
        pictures=[name for r in record.results for name in r["artifacts"]])


def _compared(vault: Vault, matches: list[dict]) -> list[dict]:
    """Earlier items to show beside this one, each with its own story."""
    found = [(match, vault.get(match["id"])) for match in matches]
    return [{"record": old, "how": match["how"], "story": summary.story(old)} for match, old in found if old]


def _thumbnail(path: Path) -> bytes:
    with Image.open(path) as image:
        image.draft("RGB", (THUMB_SIDE * 2, THUMB_SIDE * 2))  # fast path for large JPEGs
        small = ImageOps.exif_transpose(image).convert("RGB")
        small.thumbnail((THUMB_SIDE, THUMB_SIDE))
    buffer = io.BytesIO()
    small.save(buffer, "JPEG", quality=82)
    return buffer.getvalue()


def _sun_answer(values: dict[str, str], height: str, shadow: str) -> dict:
    claim = parse_claim(**values)
    if not claim.when or claim.lat is None:
        raise MediaTraceError("Enter a date and a place.", "place" if claim.when else "date")
    answer: dict = {"guessed_zone": None if claim.zone_known else f"{claim.when:%z}",
                    "range": sun.day_range(claim.when, claim.lat, claim.lon)}
    if claim.has_time:
        answer["now"] = sun.position(claim.when, claim.lat, claim.lon)
    if height or shadow:
        try:
            elevation = sun.shadow_elevation(float(height), float(shadow))
        except ValueError as exc:
            raise MediaTraceError("Object height and shadow length must both be numbers above zero.", "height") from exc
        windows = sun.times_for_elevation(claim.when, claim.lat, claim.lon, elevation)
        answer |= {"elevation": elevation, "windows": [(f"{a:%H:%M}", f"{b:%H:%M}") for a, b in windows]}
    return answer


def create_app(vault: Vault | None = None) -> Flask:
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = MAX_BYTES + 1024 * 1024
    vault = vault or Vault()
    app.before_request(_guard_request)
    app.after_request(_headers)

    app.jinja_env.globals.update(utc_offsets=UTC_OFFSETS, actions=LOG_ACTIONS)

    def home(error: MediaTraceError | None = None, status: int = 200):
        records = vault.recent()
        rows = [(record, *summary.short_result(record)) for record in records]
        cases = sorted({record.case_name for record in records})
        return render_template("home.html", clip_on=clip.model_path(vault.home).exists(), rows=rows, cases=cases, error=error, form=request.form), status

    def record_or_404(media_id: str) -> Record:
        return vault.get(media_id) or abort(404)

    @app.get("/")
    def index():
        return home()

    @app.post("/check")
    def check():
        upload = request.files.get("file")
        address = request.form.get("source_url", "").strip()
        has_file = bool(upload and upload.filename)
        if not has_file and not address:
            return home(MediaTraceError("Choose a file, or paste the web address of a picture.", "file"), 400)
        with tempfile.TemporaryDirectory(dir=vault.home) as folder:
            source = Path(folder) / "upload"
            try:
                claim = parse_claim(**_form(CLAIM_FIELDS))
                if has_file:
                    upload.save(source)
                name = upload.filename if has_file else webseen.download_picture(address, source)
                record = run(vault, source, name, claim, request.form.get("case", ""))
            except MediaTraceError as exc:
                return home(MediaTraceError(str(exc), "source_url") if exc.field == "page" else exc, 400)
        return redirect(url_for("item", media_id=record.id), 303)

    @app.get("/item/<media_id>")
    def item(media_id: str):
        return _item_page(vault, record_or_404(media_id))

    @app.post("/clip")
    def turn_on_clip():
        try:
            clip.install(vault.home)
            visual.index_missing(vault)
        except MediaTraceError as exc:
            return home(exc, 400)
        return redirect(url_for("index"), 303)

    @app.post("/item/<media_id>/web")
    def web_check(media_id: str):
        record = record_or_404(media_id)
        try:
            webseen.check(vault, record, request.form.get("page", ""), seen_by_eye="seen" in request.form)
        except MediaTraceError as exc:
            return _item_page(vault, record, exc), 400
        return redirect(url_for("item", media_id=media_id, _anchor="online"), 303)

    @app.post("/item/<media_id>/search")
    def web_search(media_id: str):
        record = record_or_404(media_id)
        try:
            pages = webfind.find_pages(vault, record)
        except MediaTraceError as exc:
            return _item_page(vault, record, exc), 400
        filed, failed = 0, []
        for page in pages:
            try:
                webseen.check(vault, record, page)
                filed += 1
            except MediaTraceError as exc:
                failed.append(f"{urlsplit(page).hostname}: {exc}")
        if not filed:
            text = "Google found no page with this picture." if not pages else "No page could be read. " + " ".join(failed)
            return _item_page(vault, record, MediaTraceError(text, "page")), 400
        return redirect(url_for("item", media_id=media_id, _anchor="online"), 303)

    @app.post("/item/<media_id>/pack.zip")
    def signed_pack(media_id: str):
        record = record_or_404(media_id)
        file = tempfile.SpooledTemporaryFile(PACK_MEMORY, dir=vault.home)
        try:
            pack.build(vault, record, file)
        except MediaTraceError as exc:
            file.close()
            return _item_page(vault, record, exc), 400
        file.seek(0)
        return send_file(file, "application/zip", as_attachment=True, download_name=f"mediatrace-{record.id[:8]}.zip")

    @app.get("/item/<media_id>/original")
    def original(media_id: str):
        record = record_or_404(media_id)
        if record.kind != "image":
            abort(404)
        return send_from_directory(vault.evidence_dir, f"{record.sha256}.{record.fmt}")

    @app.get("/item/<media_id>/thumb")
    def thumb(media_id: str):
        record = record_or_404(media_id)
        path = vault.picture_path(media_id, record.picture_names[0]) if record.picture_names else None
        try:
            return Response(_thumbnail(path), mimetype="image/jpeg") if path else abort(404)
        except OSError:  # damaged picture: the page shows its alt text instead
            abort(404)

    @app.get("/item/<media_id>/picture/<name>")
    def picture(media_id: str, name: str):
        record = record_or_404(media_id)
        if vault.artifact_path(record.id, name) is None:
            abort(404)
        return send_from_directory(vault.artifact_dir / record.id, name)

    @app.post("/item/<media_id>/report.<fmt>")
    def download(media_id: str, fmt: str):
        if fmt not in {"html", "json"}:
            abort(404)
        record = record_or_404(media_id)
        return Response(report.build(vault, record, fmt), mimetype="application/octet-stream",
                        headers={"Content-Disposition": f"attachment; filename=mediatrace-{record.id[:8]}.{fmt}"})

    @app.route("/sun", methods=["GET", "POST"])
    def sun_page():
        answer, error = None, None
        if request.method == "POST":
            try:
                answer = _sun_answer(_form(SUN_FIELDS), request.form.get("height", "").strip(), request.form.get("shadow", "").strip())
            except MediaTraceError as exc:
                error = exc
        return render_template("sun.html", answer=answer, error=error, form=request.form), 400 if error else 200

    @app.route("/log", methods=["GET", "POST"])
    def log_page():
        # Re-hashing a large vault is slow, so it runs only when asked.
        problems = vault.verify(request.form.get("expect_hash", "")) if request.method == "POST" else None
        return render_template("log.html", rows=vault.audit()[::-1], problems=problems)

    @app.errorhandler(413)
    def too_big(_error):
        return "File is over the size limit.", 413

    return app


def serve(port: int, open_browser: bool = True) -> None:
    address = f"http://127.0.0.1:{port}"
    app = create_app()
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    print(f"MediaTrace is running at {address}\nOnly this computer can open it. Press Ctrl+C to stop.", flush=True)
    if open_browser:
        threading.Timer(1, webbrowser.open, [address]).start()
    app.run("127.0.0.1", port, debug=False, threaded=True)
