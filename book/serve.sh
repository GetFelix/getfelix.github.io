#!/bin/sh
# Serves the book locally and rebuilds it when a chapter changes.
#
#   book/serve.sh          # http://127.0.0.1:3939/
#   book/serve.sh 4000     # another port
#
# The chapters include code from felix-src/, checked out at book/FELIX_REF.
# This clones it if it is missing, and stops if it is at another tag, because
# mdBook only logs a missing or moved include and serves the page without it.
set -eu
cd "$(dirname "$0")/.."
port="${1:-3939}"
ref="$(cat book/FELIX_REF)"

for tool in mdbook mdbook-mermaid; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "$tool is not installed; see \"The book\" in README.md for the versions CI pins" >&2
    exit 1
  fi
done

if [ ! -d felix-src/.git ]; then
  echo "felix-src/ is missing; cloning felix at $ref"
  git clone --depth 1 --branch "$ref" https://github.com/GetFelix/felix felix-src
fi

want="$(git -C felix-src rev-parse -q --verify "refs/tags/$ref^{commit}" || true)"
have="$(git -C felix-src rev-parse HEAD)"
if [ "$want" != "$have" ]; then
  echo "felix-src/ is not at $ref (book/FELIX_REF). Check it out first:" >&2
  echo "  git -C felix-src fetch --depth 1 origin tag $ref && git -C felix-src checkout $ref" >&2
  exit 1
fi

# Report excerpts that have drifted, but serve anyway so the page can be read.
python3 book/check_excerpts.py || echo "(serving anyway; fix the excerpts above)" >&2

echo "Serving the book at http://127.0.0.1:$port/ (Ctrl-C to stop)"
exec mdbook serve book -n 127.0.0.1 -p "$port"
