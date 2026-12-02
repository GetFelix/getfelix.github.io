#!/bin/sh
# Moves the book to a new felix tag and says what to reread.
#
#   book/bump.sh v0.8.0
#
# What it does, in order:
#   1. refuses to start if anything under book/ is uncommitted, so the bump
#      is a change of its own and can be thrown away with `git restore book`;
#   2. fetches the tag into felix-src/ (one commit);
#   3. runs affected.py from the current FELIX_REF to the new tag and saves
#      the worklist to book/bump-worklist.txt (gitignored; delete it when
#      done);
#   4. checks felix-src/ out at the new tag and writes book/FELIX_REF;
#   5. runs book/check.sh, which now fails on every excerpt, pin, name and
#      docs link the new release broke.
#
# It never commits. Work down the worklist and the check failures, then
# commit FELIX_REF with the chapter fixes in one pull request.
set -eu
cd "$(dirname "$0")/.."
if [ $# -ne 1 ]; then
  echo "usage: book/bump.sh NEW_TAG   (the current tag is $(cat book/FELIX_REF))" >&2
  exit 2
fi
new="$1"
old="$(cat book/FELIX_REF)"
worklist=book/bump-worklist.txt

if [ "$new" = "$old" ]; then
  echo "book/FELIX_REF is already $new" >&2
  exit 1
fi
if [ -n "$(git status --porcelain -- book)" ]; then
  echo "There are uncommitted changes under book/. Commit them or put them aside first:" >&2
  git status --short -- book | head -20 >&2
  exit 1
fi
if [ ! -d felix-src/.git ]; then
  echo "felix-src/ is missing. Clone felix at the current tag first:" >&2
  echo "  git clone --depth 1 --branch $old https://github.com/GetFelix/felix felix-src" >&2
  exit 1
fi
if [ -n "$(git -C felix-src status --porcelain --untracked-files=no)" ]; then
  echo "felix-src/ has local changes (a break-it patch left applied?). Revert them first:" >&2
  echo "  git -C felix-src checkout -- ." >&2
  exit 1
fi

echo "Fetching $new into felix-src/ ..."
git -C felix-src fetch --quiet --depth 1 origin tag "$new" || {
  echo "felix has no tag $new" >&2
  exit 1
}

# Before the checkout: the worklist compares the chapters, which describe
# $old, with what $new changed under them.
python3 book/affected.py "$old" "$new" > "$worklist"

git -C felix-src checkout --quiet "$new"
printf '%s\n' "$new" > book/FELIX_REF

status=0
book/check.sh || status=$?

cat <<EOF

felix-src/ and book/FELIX_REF are now at $new (were $old). Nothing is committed.

What to do next:
  1. Read $worklist, top down. "REREAD FULLY" chapters first: the
     code they quote changed, so reread the whole chapter against the new
     code. For "CHECK THESE" chapters, check only the lines listed.
  2. Fix every line book/check.sh printed above. For a moved excerpt the
     worklist gives the new line range; reread the listing and its "What to
     notice" before changing the numbers. For a failed pin, correct the
     sentence, then the pin.
  3. Run: python3 book/run_breakits.py   (slow; it compiles felix) and
     correct any exercise whose predicted failure changed.
     Then run: python3 book/run_labs.py   (slow; it builds felix and starts
     local clusters) and fix any lab whose command or output changed: its
     steps.sh, lab.toml patterns and sample/ files, then the chapter's prose.
  4. grep -rl "Revisit before" book/src   lists chapters with a
     coming-change box. If $new contains the change, rewrite the chapter
     and remove the box and the comment.
  5. Run book/check.sh --full until it passes, delete $worklist,
     and commit book/ in one pull request.

To undo the bump:
  git restore book/FELIX_REF && rm -f $worklist && git -C felix-src checkout $old
EOF
exit $status
