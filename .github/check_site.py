"""Validate the public site without requests or production credentials."""
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = set()

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)


for name in ("index.html", "smbu/index.html"):
    page = Page()
    page.feed((ROOT / name).read_text(encoding="utf-8-sig"))
    page.close()
    missing = {"html", "title", "body"} - page.tags
    if missing:
        raise SystemExit(f"{name}: missing {sorted(missing)}")

locations = ElementTree.parse(ROOT / "sitemap.xml").findall(".//{*}loc")
if not locations or any(not urlsplit(loc.text or "").hostname for loc in locations):
    raise SystemExit("Expected absolute sitemap URLs")
if "user-agent:" not in (ROOT / "robots.txt").read_text(encoding="utf-8").lower():
    raise SystemExit("Missing crawler group")
print(f"Checked two HTML pages, robots.txt and {len(locations)} sitemap URLs")
