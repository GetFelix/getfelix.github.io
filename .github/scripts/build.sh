#!/bin/sh
# Builds the site into public/. Zola writes a page with path "blog/x.html" as
# blog/x.html/index.html; this turns each back into the file blog/x.html so the
# old URLs are served at the same path rather than through a redirect.
set -eu
cd "$(dirname "$0")/../.."
zola build "$@"
# Zola also writes its own copy; the site loads /assets/elasticlunr.min.js.
rm -f public/elasticlunr.min.js
for d in public/blog/*.html; do
  [ -d "$d" ] || continue
  mv "$d/index.html" "$d.flat"
  rmdir "$d"
  mv "$d.flat" "$d"
done
# The book is written after Zola, which empties public/ when it builds. Its
# chapters include code from felix checked out at book/FELIX_REF in felix-src/
# (CI clones it in pages.yml). mdBook only logs a missing include and exits 0,
# so check for the checkout here, and finish_book.py fails on any include left
# unresolved in the output.
if [ ! -d felix-src/.git ]; then
  echo "felix-src/ is missing; the book quotes felix from it. Clone it first:" >&2
  echo "  git clone --depth 1 --branch \"\$(cat book/FELIX_REF)\" https://github.com/GetFelix/felix felix-src" >&2
  exit 1
fi
mdbook build book    # writes public/book/ (build-dir in book.toml)
python3 .github/scripts/finish_book.py public
# Pages under static/ are copied as written; give their asset URLs the same
# content keys the templates compute, so a changed stylesheet is fetched again.
python3 .github/scripts/stamp_assets.py public
