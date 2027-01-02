"""Test the web check on real false posts that fact checkers already solved.

For each case: take the lead picture of the fact check, take the links in its text, and ask MediaTrace
whether the picture was online before the date of the false post. The fact checker found the links, so this
measures confirming and dating an earlier copy. It does not measure finding one.

    python benchmarks/false_posts.py CLAIMS.jsonl OUT.jsonl --count 40 --shard 0 --shards 3

CLAIMS.jsonl comes from the public ClaimReview feed. Only addresses and results are saved, never pictures.
"""

import argparse
import json
import random
import re
import time
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from mediatrace import fetch, webdates, webseen
from mediatrace.contradictions import check_web
from mediatrace.intake import parse_claim
from mediatrace.models import MediaTraceError

SEED = 2027
ONE_DAY = timedelta(days=1)
PER_SITE = 5
MAX_LINKS = 10
CONTROL_LINKS = 3
CASE_SECONDS = 150
REUSED = re.compile(r"(^|[-/])(old|unrelated|archival|years-old|from-20\d\d|dated|recirculated|resurfaced)([-/]|$)")
FALSE = re.compile(r"false|mislead|fake|context|incorrect|wrong", re.I)
SKIP = re.compile(r"(facebook|whatsapp|linkedin|pinterest|telegram|t\.me|reddit|apple|play\.google|wa\.me|google|policies|"
                  r"sharer|intent|share|hashtag|//t\.co/|/search|\.pdf$|ifcncode|poynter)")
SOCIAL_PROFILE = re.compile(r"^https?://(www\.)?(x|twitter|instagram|tiktok|youtube)\.com/(@?[\w.]+|c/[^/]+|channel/[^/]+|user/[^/]+)/?(\?.*)?$")


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.found: list[str] = []
        self._depth = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        box = dict(attrs)
        if tag in {"nav", "footer", "header", "aside"}:
            self._depth += 1
        elif tag in {"a", "iframe"} and not self._depth:
            self.found.append(box.get("href") or box.get("src") or "")
        elif tag == "blockquote":
            self.found.append(box.get("cite") or "")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"nav", "footer", "header", "aside"} and self._depth:
            self._depth -= 1


def _site(url: str) -> str:
    return ".".join((urlsplit(url).hostname or "").split(".")[-2:])


def pick(path: Path, count: int) -> list[dict]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
    good = {row["url"]: row for row in rows if row["claimed"] and FALSE.search(row["rating"] or "") and REUSED.search(row["url"])}
    pool = [good[key] for key in sorted(good)]
    random.Random(SEED).shuffle(pool)
    chosen, used = [], {}
    for row in pool:
        site = _site(row["url"])
        if used.get(site, 0) < PER_SITE and len(chosen) < count:
            used[site] = used.get(site, 0) + 1
            chosen.append(row)
    print(f"{len(pool)} eligible, {len(chosen)} chosen from {len(used)} sites", flush=True)
    return chosen


def links(html: str, base: str) -> list[str]:
    reader = _Links()
    reader.feed(html)
    full = [urljoin(base, url.strip()) for url in reader.found if url]
    return list(dict.fromkeys(url for url in full if url.startswith("http") and _site(url) != _site(base)
                              and len(urlsplit(url).path) > 1
                              and not SKIP.search(url) and not SOCIAL_PROFILE.match(url)))[:MAX_LINKS]


def run(row: dict, other_links: list[str]) -> dict:
    began = time.monotonic()
    out = {key: row[key] for key in ("url", "claim", "claimed")} | {"pages": [], "control": []}
    answer = fetch.get(row["url"])
    html = answer.body.decode("utf8", "replace")
    page = webdates.read_page(html, answer.url)
    _, rgb = webseen._download(page.lead[0]) if page.lead else ("", None)
    if rgb is None:
        return {**out, "outcome": "no lead picture"}
    own, claim = webseen._Own([rgb]), parse_claim(row["claimed"][:10])
    todo = links(html, answer.url)
    for kind, urls in (("pages", todo), ("control", other_links[:CONTROL_LINKS])):
        for url in urls:
            if time.monotonic() - began > CASE_SECONDS:
                out["cut_short"] = True
                break
            try:
                copy, _found, notes = webseen.look(own, url)
            except MediaTraceError as exc:
                out[kind].append({"url": url, "error": str(exc)})
                continue
            level = check_web(claim, copy)[0].level
            out[kind].append({"url": url, "kind": copy.kind, "points": copy.points, "readable": copy.readable, "dates": copy.dates, "level": level, "notes": notes})
    levels = {item.get("level") for item in out["pages"]}
    # The platform proves an older date, but the picture is hidden: a person has to look.
    day = claim.when
    by_eye = any(basis == "platform" and webseen.datetime.fromisoformat(when) < day - ONE_DAY
                 for item in out["pages"] if not item.get("kind") and "readable" in item and not item["readable"]
                 for when, basis, _ in item["dates"])
    confirmed = any(item.get("kind") for item in out["pages"])
    out["outcome"] = ("contradiction" if "contradiction" in levels else "warning" if "warning" in levels
                      else "older post, needs your eye" if by_eye else "found, no earlier date" if confirmed else "not found" if todo else "no links")
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("claims", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--count", type=int, default=40)
    parser.add_argument("--shard", type=int, default=0)
    parser.add_argument("--shards", type=int, default=1)
    args = parser.parse_args()
    cases = pick(args.claims, args.count)
    with args.out.open("w", encoding="utf8") as file:
        for index in range(args.shard, len(cases), args.shards):
            try:
                neighbour = fetch.get(cases[index - 1]["url"])
                others = links(neighbour.body.decode("utf8", "replace"), neighbour.url)
            except MediaTraceError:
                others = []
            try:
                result = run(cases[index], others)
            except MediaTraceError as exc:
                result = {**cases[index], "outcome": "fact check not readable", "error": str(exc)}
            file.write(json.dumps(result) + "\n")
            file.flush()
            print(result["outcome"], cases[index]["url"], flush=True)


if __name__ == "__main__":
    main()
