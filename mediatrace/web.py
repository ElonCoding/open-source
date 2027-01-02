"""Local web app. Binds to this computer only and has no remote assets."""

import logging
import tempfile
import threading
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, Response, abort, redirect, render_template, request, send_from_directory, url_for

from mediatrace import report, search, sun
from mediatrace.intake import MAX_BYTES, parse_claim
from mediatrace.models import MediaTraceError
from mediatrace.pipeline import bottom_line, run
from mediatrace.vault import Record, Vault

LOCAL_HOSTS = {"127.0.0.1", "localhost"}
CLAIM_FIELDS = ("date", "time", "utc_offset", "lat", "lon", "light", "source_url", "note")
SUN_FIELDS = ("date", "time", "utc_offset", "lat", "lon")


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
                                "default-src 'none'; img-src 'self'; style-src 'self'; script-src 'self'; form-action 'self'; "
                                "base-uri 'none'; frame-ancestors 'none'")
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"  # keeps Origin on our forms, hides us from other sites
    response.headers["Cache-Control"] = "no-store"
    return response


def _form(fields: tuple[str, ...]) -> dict[str, str]:
    values = {name: request.form.get(name, "") for name in fields}
    return {**values, **({"light": values.get("light") or "unknown"} if "light" in fields else {})}


def _item_page(vault: Vault, record: Record) -> str:
    level, sentence = bottom_line(record)
    facts = {key: value for result in record.results for key, value in result["facts"].items()}
    place = facts.get("gps")
    claimed = (record.claim["lat"], record.claim["lon"])
    return render_template(
        "item.html", record=record, level=level, sentence=sentence, trail=vault.audit(record.id),
        links=search.by_url(record.claim["source_url"]), uploads=search.BY_UPLOAD,
        file_map=search.map_link(*place) if place else None,
        claim_map=search.map_link(*claimed) if claimed[0] is not None else None,
        matches=facts.get("matches", []), pictures=[name for r in record.results for name in r["artifacts"]])


def _sun_answer(values: dict[str, str], height: str, shadow: str) -> dict:
    claim = parse_claim(**values)
    if not claim.when or claim.lat is None:
        raise MediaTraceError("Enter a date and a place.")
    answer: dict = {"guessed_zone": None if claim.zone_known else f"{claim.when:%z}",
                    "range": sun.day_range(claim.when, claim.lat, claim.lon)}
    if claim.has_time:
        answer["now"] = sun.position(claim.when, claim.lat, claim.lon)
    if height or shadow:
        try:
            elevation = sun.shadow_elevation(float(height), float(shadow))
        except ValueError as exc:
            raise MediaTraceError("Object height and shadow length must both be numbers above zero.") from exc
        windows = sun.times_for_elevation(claim.when, claim.lat, claim.lon, elevation)
        answer |= {"elevation": elevation, "windows": [(f"{a:%H:%M}", f"{b:%H:%M}") for a, b in windows]}
    return answer


def create_app(vault: Vault | None = None) -> Flask:
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = MAX_BYTES + 1024 * 1024
    vault = vault or Vault()
    app.before_request(_guard_request)
    app.after_request(_headers)

    def home(error: str = "", status: int = 200):
        records = vault.recent()
        rows = [(record, *bottom_line(record)) for record in records]
        cases = sorted({record.case_name for record in records})
        return render_template("home.html", rows=rows, cases=cases, error=error, form=request.form), status

    def record_or_404(media_id: str) -> Record:
        return vault.get(media_id) or abort(404)

    @app.get("/")
    def index():
        return home()

    @app.post("/check")
    def check():
        upload = request.files.get("file")
        if not upload or not upload.filename:
            return home("Choose a picture or video first.", 400)
        with tempfile.TemporaryDirectory(dir=vault.home) as folder:
            source = Path(folder) / "upload"
            upload.save(source)
            try:
                record = run(vault, source, upload.filename, parse_claim(**_form(CLAIM_FIELDS)), request.form.get("case", ""))
            except MediaTraceError as exc:
                return home(str(exc), 400)
        return redirect(url_for("item", media_id=record.id), 303)

    @app.get("/item/<media_id>")
    def item(media_id: str):
        return _item_page(vault, record_or_404(media_id))

    @app.get("/item/<media_id>/original")
    def original(media_id: str):
        record = record_or_404(media_id)
        if record.kind != "image":
            abort(404)
        return send_from_directory(vault.evidence_dir, f"{record.sha256}.{record.fmt}")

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
        answer, error = None, ""
        if request.method == "POST":
            try:
                answer = _sun_answer(_form(SUN_FIELDS), request.form.get("height", "").strip(), request.form.get("shadow", "").strip())
            except MediaTraceError as exc:
                error = str(exc)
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
