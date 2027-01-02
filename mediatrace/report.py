"""Self-contained HTML and JSON reports. Their hashes go into the audit log."""

import base64
import hashlib
import json
from pathlib import Path

from jinja2 import Environment, PackageLoader, select_autoescape

from mediatrace import __version__, summary
from mediatrace.models import now_iso
from mediatrace.pipeline import bottom_line
from mediatrace.vault import Record, Vault

MAX_PICTURES = 12


def _pictures(vault: Vault, record: Record) -> list[tuple[str, str]]:
    names = [name for result in record.results for name in result["artifacts"]][:MAX_PICTURES]
    found = []
    for name in names:
        if path := vault.artifact_path(record.id, name):
            kind = "jpeg" if path.suffix == ".jpg" else "png"
            found.append((name, f"data:image/{kind};base64,{base64.b64encode(path.read_bytes()).decode()}"))
    return found


def build(vault: Vault, record: Record, fmt: str) -> bytes:
    level, sentence = bottom_line(record)
    trail = vault.audit(record.id)
    meta = {"tool": f"MediaTrace {__version__}", "made_at": now_iso(), "summary": sentence}
    if fmt == "json":
        body = {**meta, "media": {**vars(record)}, "custody": trail}
        content = json.dumps(body, indent=2, ensure_ascii=False).encode()
    else:
        env = Environment(loader=PackageLoader("mediatrace"), autoescape=select_autoescape(["html"]))
        content = env.get_template("report.html").render(
            record=record, level=level, trail=trail, rows=summary.comparison(record), web=summary.web_checks(record), pictures=_pictures(vault, record), **meta).encode()
    vault.log("report", {"media": record.id, "format": fmt, "sha256": hashlib.sha256(content).hexdigest()})
    return content


def is_logged(vault: Vault, path: Path) -> bool:
    """Was this exact report file produced by this vault?"""
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return any(json.loads(row["detail"]).get("sha256") == digest for row in vault.audit() if row["action"] == "report")
