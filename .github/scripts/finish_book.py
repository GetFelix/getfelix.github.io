"""Checks and finishes the book mdBook wrote into <site>/book/:

- Fails if a page still holds an unresolved `{{#include ...}}` or
  `{{felix_ref}}`. mdBook logs an include it cannot read and exits 0, leaving
  the directive in the page as text, so without this check a chapter whose
  felix source was missing would ship with its code excerpts blank.
- Lists its pages in <site>/sitemap.xml, which Zola wrote without them. The
  print page and the table-of-contents frame are noindex and stay out, and so
  does the book's 404.
- Points the search box's aria-describedby at the id mdBook 0.5.4 actually
  gives the results header ("mdbook-searchresults-header"); its template still
  names the old "searchresults-header".

Usage: finish_book.py [built-site-dir]   (default: public)
"""

import re
import sys
from pathlib import Path

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parents[2] / "public").resolve()
BOOK = ROOT / "book"
BASE = "https://getfelix.dev"
if not (BOOK / "index.html").exists():
    sys.exit("%s has no book; run mdbook build book first" % BOOK)

UNRESOLVED = re.compile(r"\{\{(?:#include|#rustdoc_include|felix_ref)\b[^}]*\}\}")

entries = []
unresolved = []
for page in sorted(BOOK.rglob("*.html")):
    html = page.read_text(encoding="utf-8")
    for found in UNRESOLVED.findall(html):
        unresolved.append("%s: %s" % (page.relative_to(ROOT).as_posix(), found))
    fixed = html.replace('aria-describedby="searchresults-header"', 'aria-describedby="mdbook-searchresults-header"')
    if fixed != html:
        page.write_text(fixed, encoding="utf-8")
    name = page.relative_to(ROOT).as_posix()
    if name == "book/404.html" or '<meta name="robots" content="noindex">' in fixed:
        continue
    path = "/" + (name[: -len("index.html")] if name.endswith("index.html") else name)
    entries.append("  <url>\n    <loc>%s%s</loc>\n  </url>\n" % (BASE, path))

if unresolved:
    for line in unresolved:
        print(line, file=sys.stderr)
    sys.exit(
        "the book has %d unresolved include(s); is felix-src/ checked out at book/FELIX_REF?"
        % len(unresolved)
    )

sitemap = ROOT / "sitemap.xml"
xml = sitemap.read_text(encoding="utf-8")
if "<loc>%s/book/</loc>" % BASE not in xml:
    xml = xml.replace("</urlset>", "".join(entries) + "</urlset>")
    sitemap.write_text(xml, encoding="utf-8")
print("added %d book page(s) to sitemap.xml" % len(entries))
