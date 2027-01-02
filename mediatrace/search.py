"""Reverse-search links. They only open when the analyst clicks: nothing is sent automatically."""

from urllib.parse import quote

BY_URL = (
    ("Google Lens", "https://lens.google.com/uploadbyurl?url={}"),
    ("Yandex Images", "https://yandex.com/images/search?rpt=imageview&url={}"),
    ("Bing Visual Search", "https://www.bing.com/images/search?view=detailv2&iss=sbi&q=imgurl:{}"),
    ("TinEye", "https://tineye.com/search?url={}"),
)
ARCHIVE = ("Wayback Machine", "https://web.archive.org/web/*/{}")
BY_UPLOAD = (("Google Images", "https://images.google.com/"), ("Yandex Images", "https://yandex.com/images/"),
             ("Bing Images", "https://www.bing.com/images"), ("TinEye", "https://tineye.com/"))


def by_url(url: str) -> list[tuple[str, str]]:
    return [(name, pattern.format(quote(url, safe=""))) for name, pattern in BY_URL] + [
        (ARCHIVE[0], ARCHIVE[1].format(quote(url, safe=":/")))] if url else []


def map_link(lat: float, lon: float) -> str:
    return f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=15/{lat}/{lon}"
