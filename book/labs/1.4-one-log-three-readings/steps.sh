# Lab for chapter 1.4, One kind of log, many semantics: one stream read two
# ways at once, then a cache.
# Run after "Running the labs" in the book's introduction: a one-broker
# cluster is up and felixctl's current context points at it.

# ANCHOR: publish
felixctl pub orders 'job-1'
felixctl pub orders 'job-2'
felixctl pub orders 'job-3'
# ANCHOR_END: publish

# ANCHOR: subscribe
felixctl sub orders --from earliest --format offsets --count 4
# ANCHOR_END: subscribe

# ANCHOR: poll
felixctl group poll orders workers --max 10 | tee claims.txt
# ANCHOR_END: poll

# ANCHOR: describe-claimed
felixctl group describe orders workers
# ANCHOR_END: describe-claimed

# ANCHOR: ack
felixctl group ack orders workers $(cut -f1 claims.txt)
# ANCHOR_END: ack

# ANCHOR: describe-acked
felixctl group describe orders workers
# ANCHOR_END: describe-acked

# ANCHOR: put
felixctl cache put users alice 'v1'
felixctl cache put users alice 'v2'
# ANCHOR_END: put

# ANCHOR: get
felixctl cache get users alice
# ANCHOR_END: get
