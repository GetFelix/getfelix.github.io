# Lab for chapter 2.5, Subscribing: resume from an offset.
# Run after "Running the labs" in the book's introduction: a one-broker
# cluster is up and felixctl's current context points at it.
# The steps share state through files in the directory they run in.

# ANCHOR: publish
for i in 1 2 3 4 5 6; do felixctl pub orders "r$i"; done
# ANCHOR_END: publish

# ANCHOR: pick-start
felixctl sub orders --from earliest --format offsets --count 4 | tail -1 | cut -f2 | tee start
# ANCHOR_END: pick-start

# ANCHOR: subscribe
felixctl sub orders --from "$(cat start)" --format offsets --count 5 | tee seen
# ANCHOR_END: subscribe

# ANCHOR: publish-live
felixctl pub orders 'r7'
# ANCHOR_END: publish-live

# ANCHOR: publish-away
felixctl pub orders 'r8'
felixctl pub orders 'r9'
# ANCHOR_END: publish-away

# ANCHOR: resume
felixctl sub orders --from "$(( $(tail -1 seen | cut -f2) + 1 ))" --format offsets --count 2
# ANCHOR_END: resume

# ANCHOR: past-tail
felixctl sub orders --from 1000000 --count 1 || echo "exit status $?"
# ANCHOR_END: past-tail

# ANCHOR: below-start
felixctl sub orders --from 0 --format offsets --count 1
# ANCHOR_END: below-start
