#!/bin/sh
# Every check on the book, in one command. Run it before a pull request.
#
#   book/check.sh              # the quick checks, a few seconds
#   book/check.sh --full       # also build the site and check its links
#   book/check.sh --breakits   # also run the "Try breaking it" exercises
#                              # (slow: it compiles felix)
#   book/check.sh --labs       # also run the labs (slow: it builds felix
#                              # and starts local clusters)
#
# The quick checks, each run even if an earlier one failed:
#   check_excerpts.py    quoted felix code is still on the quoted lines
#   check_pins.py        each pinned number or default is still in felix
#   check_names.py       each test, setting, metric, error code and felixctl
#                        command the book names still exists
#   check_style.py       house rules: banned words, chapter shape, glossary links
#   check_docs_links.py  links to docs.getfelix.dev name real pages and headings
#
# It prints each check's own lines (file:line: what is wrong), then one
# PASS or FAIL line per check, and exits non-zero if any failed. Each script's
# docstring says how to read its lines and what to do about them.
#
# All of them read felix from felix-src/, checked out at the tag in
# book/FELIX_REF. --full needs zola, mdbook and mdbook-mermaid (README, "The
# book") and builds into a temporary directory, not public/.
set -u
cd "$(dirname "$0")/.."
full=0 breakits=0 labs=0
for arg in "$@"; do
  case "$arg" in
    --full) full=1 ;;
    --breakits) breakits=1 ;;
    --labs) labs=1 ;;
    *) echo "usage: book/check.sh [--full] [--breakits] [--labs]" >&2; exit 2 ;;
  esac
done

ref="$(cat book/FELIX_REF)"
if [ ! -d felix-src/.git ]; then
  echo "felix-src/ is missing. The checks compare the book with felix at $ref. Clone it:" >&2
  echo "  git clone --depth 1 --branch $ref https://github.com/GetFelix/felix felix-src" >&2
  exit 1
fi
if [ -z "${BOOK_FELIX_ANY_REF:-}" ]; then
  want="$(git -C felix-src rev-parse -q --verify "refs/tags/$ref^{commit}" || true)"
  if [ "$want" != "$(git -C felix-src rev-parse HEAD)" ]; then
    echo "felix-src/ is not at $ref (book/FELIX_REF), so every check would mislead. Check it out:" >&2
    echo "  git -C felix-src fetch --depth 1 origin tag $ref && git -C felix-src checkout $ref" >&2
    exit 1
  fi
fi

results="" failed=0
run() {
  name="$1"; shift
  echo "== $name"
  if "$@"; then
    results="$results
PASS  $name"
  else
    results="$results
FAIL  $name"
    failed=1
  fi
  echo
}

run check_excerpts python3 book/check_excerpts.py
run check_pins python3 book/check_pins.py
run check_names python3 book/check_names.py
run check_style python3 book/check_style.py
run check_docs_links python3 book/check_docs_links.py

# The site build, as .github/scripts/build.sh does it, but into a temporary
# directory so public/ is left alone.
build_site() {
  for tool in zola mdbook mdbook-mermaid; do
    command -v "$tool" >/dev/null 2>&1 || { echo "$tool is not installed (README, \"The book\")" >&2; return 1; }
  done
  out="$(mktemp -d)" || return 1
  status=0
  zola build --output-dir "$out/public" >/dev/null || status=1
  if [ $status = 0 ]; then
    rm -f "$out/public/elasticlunr.min.js"
    for d in "$out"/public/blog/*.html; do
      [ -d "$d" ] || continue
      mv "$d/index.html" "$d.flat" && rmdir "$d" && mv "$d.flat" "$d"
    done
    mdbook build book --dest-dir "$out/public/book" \
      && python3 .github/scripts/finish_book.py "$out/public" \
      && python3 .github/scripts/stamp_assets.py "$out/public" \
      && python3 .github/scripts/check_links.py "$out/public" || status=1
  fi
  rm -rf "$out"
  return $status
}

[ $full = 1 ] && run "site build and link check" build_site
[ $breakits = 1 ] && run "break-it exercises" python3 book/run_breakits.py
[ $labs = 1 ] && run "labs" python3 book/run_labs.py

echo "== summary (felix at $ref)$results"
exit $failed
