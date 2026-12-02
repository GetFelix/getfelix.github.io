# Lab for chapter 6.4, Queues: claims and the cursor: a group hands out
# records, one claim lapses, and the record comes back at attempt 2.
# Run after "Running the labs" in the book's introduction: a one-broker
# cluster is up and felixctl's current context points at it.

# ANCHOR: create
felixctl group poll orders workers --max 1 | tee probe.txt
felixctl group ack orders workers $(cut -f1 probe.txt)
# ANCHOR_END: create

# ANCHOR: publish
felixctl pub orders 'job-1'
felixctl pub orders 'job-2'
felixctl pub orders 'job-3'
# ANCHOR_END: publish

# ANCHOR: poll
felixctl group poll orders workers --max 2 --visibility-ms 3000 | tee claims.txt
# ANCHOR_END: poll

# ANCHOR: ack
felixctl group ack orders workers $(head -n 1 claims.txt | cut -f1)
# ANCHOR_END: ack

# ANCHOR: describe-claimed
felixctl group describe orders workers
# ANCHOR_END: describe-claimed

# ANCHOR: lapse
sleep 4
felixctl group describe orders workers
# ANCHOR_END: lapse

# ANCHOR: repoll
felixctl group poll orders workers --max 1 | tee repoll.txt
# ANCHOR_END: repoll

# ANCHOR: describe-final
felixctl group ack orders workers $(cut -f1 repoll.txt)
felixctl group describe orders workers
# ANCHOR_END: describe-final
