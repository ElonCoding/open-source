"""Guarded web reads. Only public addresses, small answers and a fixed time limit."""

import contextlib
import http.client
import ipaddress
import socket
import ssl
import threading
import time
import zlib
from dataclasses import dataclass
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from mediatrace.models import MediaTraceError

AGENT = "Mozilla/5.0 (compatible; MediaTrace)"  # names the program, never the user
PAGE_BYTES = 6 * 1024 * 1024
PICTURE_BYTES = 20 * 1024 * 1024
PORTS = {80, 443}
MAX_REDIRECTS = 5
STEP_SECONDS = 15
TOTAL_SECONDS = 30
CHUNK = 64 * 1024
NAT64 = ipaddress.ip_network("64:ff9b::/96")


@dataclass(frozen=True)
class Answer:
    url: str  # after redirects
    kind: str
    body: bytes


def _public(address: str) -> bool:
    """False for this computer, the home network and cloud metadata services."""
    ip = ipaddress.ip_address(address.partition("%")[0])
    if ip.version == 6:
        inner = ip.ipv4_mapped or ip.sixtofour or (ipaddress.ip_address(int(ip) & 0xFFFFFFFF) if ip in NAT64 else None)
        if inner:
            return _public(str(inner))
        if ip.teredo:
            return False
    return ip.is_global and not ip.is_multicast


def _connect(address: tuple[str, int], timeout: float, _source: object = None) -> socket.socket:
    """Check the very address that is used, so a DNS answer cannot change between check and use."""
    found = socket.getaddrinfo(*address, type=socket.SOCK_STREAM)
    if not found or not all(_public(item[4][0]) for item in found):
        raise MediaTraceError("That address is not on the public web.", "page")
    last: OSError | None = None
    for family, kind, protocol, _name, target in found:
        sock = socket.socket(family, kind, protocol)
        sock.settimeout(timeout)
        try:
            sock.connect(target)
            return sock
        except OSError as exc:
            sock.close()
            last = exc
    raise last or OSError("no address")


def clean_url(url: str) -> str:
    try:
        parts = urlsplit(url.strip())
        port = parts.port or (443 if parts.scheme == "https" else 80)
        host = (parts.hostname or "").encode("idna").decode()
    except (ValueError, UnicodeError) as exc:
        raise MediaTraceError("That web address is not valid.", "page") from exc
    if parts.scheme not in {"http", "https"} or not host or port not in PORTS or parts.username or parts.password:
        raise MediaTraceError("Use a normal web address that starts with https://.", "page")
    netloc = f"[{host}]" if ":" in host else host
    return urlunsplit((parts.scheme, netloc if parts.port is None else f"{netloc}:{port}",
                       quote(parts.path or "/", safe="/%:@!$&'()*+,;=~-._"), quote(parts.query, safe="=&%/?:@!$'()*+,;~-._"), ""))


def _unpack(body: bytes, encoding: str, limit: int) -> bytes:
    if encoding not in {"gzip", "deflate"}:
        return body
    try:
        made = zlib.decompressobj(zlib.MAX_WBITS | 32).decompress(body, limit + 1)
    except zlib.error as exc:
        raise MediaTraceError("The site sent a damaged answer.", "page") from exc
    if len(made) > limit:
        raise MediaTraceError("The answer from that site is too large.", "page")
    return made


def _once(url: str, limit: int, deadline: float) -> tuple[int, str, Answer]:
    parts = urlsplit(url)
    secure = parts.scheme == "https"
    options = {"context": ssl.create_default_context()} if secure else {}
    link = (http.client.HTTPSConnection if secure else http.client.HTTPConnection)(
        parts.hostname, parts.port or (443 if secure else 80), timeout=STEP_SECONDS, **options)
    link._create_connection = _connect
    watchdog = threading.Timer(max(0.1, deadline - time.monotonic()), _cut, [link])
    watchdog.daemon = True
    watchdog.start()
    try:
        link.request("GET", urlunsplit(("", "", parts.path, parts.query, "")),
                     headers={"User-Agent": AGENT, "Accept": "*/*", "Accept-Encoding": "gzip", "Accept-Language": "en"})
        reply = link.getresponse()
        body = bytearray()
        while 300 > reply.status >= 200 and (piece := reply.read1(CHUNK)):
            body += piece
            if len(body) > limit:
                raise MediaTraceError("The answer from that site is too large.", "page")
            if time.monotonic() > deadline:
                raise MediaTraceError("That site took too long.", "page")
        kind = (reply.headers.get_content_type() or "").lower()
        return reply.status, reply.headers.get("Location", ""), Answer(
            url, kind, _unpack(bytes(body), reply.headers.get("Content-Encoding", "").lower(), limit))
    finally:
        watchdog.cancel()
        link.close()


def _join(base: str, target: str) -> str:
    try:
        return urljoin(base, target)
    except ValueError as exc:
        raise MediaTraceError("That site sent a broken redirect.", "page") from exc


def _cut(link: http.client.HTTPConnection) -> None:
    """Ends a connection that drips data to hold us forever."""
    with contextlib.suppress(OSError, AttributeError):
        link.sock.shutdown(socket.SHUT_RDWR)


def get(url: str, limit: int = PAGE_BYTES) -> Answer:
    """Read one address. Every redirect is checked again."""
    deadline = time.monotonic() + TOTAL_SECONDS
    current = clean_url(url)
    try:
        for _ in range(MAX_REDIRECTS + 1):
            status, target, answer = _once(current, limit, deadline)
            if status in {301, 302, 303, 307, 308} and target:
                current = clean_url(_join(current, target))
                continue
            if not 200 <= status < 300:
                raise MediaTraceError(f"{urlsplit(current).hostname} refused the request (code {status}).", "page")
            return answer
    except (OSError, http.client.HTTPException, UnicodeError) as exc:
        raise MediaTraceError(f"Could not read {urlsplit(current).hostname}. Check the address and your connection.", "page") from exc
    raise MediaTraceError("That address redirects too many times.", "page")
