# Lab for chapter 1.1, What Felix is for: a first durable stream.
# Run after "Running the labs" in the book's introduction: a one-broker
# cluster is up and felixctl's current context points at it.

# ANCHOR: info
felixctl stream info orders
# ANCHOR_END: info

# ANCHOR: publish
felixctl pub orders 'order-1'
felixctl pub orders 'order-2'
felixctl pub orders 'order-3'
# ANCHOR_END: publish

# ANCHOR: subscribe
felixctl sub orders --from earliest --format offsets --count 5
# ANCHOR_END: subscribe

# ANCHOR: publish-live
felixctl pub orders 'order-4'
# ANCHOR_END: publish-live
