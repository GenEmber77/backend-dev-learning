#!/usr/bin/env python3
"""Check that every internal link, image, script and video in site/ points at a file that exists,
and that in-page #anchors exist. External links are listed, not fetched.
    python3 tools/check_links.py
"""
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urldefrag, urlparse

SITE = Path(__file__).resolve().parent.parent / "site"


class Refs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs, self.ids = [], set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "id" in a:
            self.ids.add(a["id"])
        for key in ("href", "src", "poster"):
            if a.get(key):
                self.refs.append(a[key])


def main():
    pages = sorted(SITE.rglob("*.html"))
    ids, refs = {}, {}
    for p in pages:
        r = Refs()
        r.feed(p.read_text())
        ids[p.resolve()], refs[p] = r.ids, r.refs
    broken, external = [], set()
    for p, rs in refs.items():
        for ref in rs:
            if ref.startswith(("mailto:", "data:", "javascript:")):
                continue
            if urlparse(ref).scheme in ("http", "https"):
                external.add(ref)
                continue
            path, frag = urldefrag(ref)
            if p.name == "404.html" and path.startswith("/"):
                target = SITE / path.lstrip("/")
            else:
                target = (p.parent / path).resolve() if path else p.resolve()
            if not target.exists():
                broken.append(f"{p.relative_to(SITE)}: {ref}")
            elif frag and target.suffix == ".html" and frag not in ids.get(target.resolve(), set()):
                broken.append(f"{p.relative_to(SITE)}: {ref} (missing #{frag})")
    print(f"{len(pages)} pages, {sum(len(v) for v in refs.values())} references, {len(external)} external links")
    if broken:
        print("Broken:\n  " + "\n  ".join(broken))
        sys.exit(1)
    print("No broken internal links.")


if __name__ == "__main__":
    main()
