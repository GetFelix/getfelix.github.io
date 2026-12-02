# Lab for chapter 6.3, Counters: count something.
# Run after "Running the labs" in the book's introduction: a one-broker
# cluster is up and felixctl's current context points at it.

# ANCHOR: absent
felixctl counter get users page-views || echo "exit status $?"
# ANCHOR_END: absent

# ANCHOR: add
felixctl counter add users page-views 1
felixctl counter add users page-views 5
felixctl counter add users page-views 10
# ANCHOR_END: add

# ANCHOR: subtract
felixctl counter add users page-views -3
felixctl counter get users page-views
# ANCHOR_END: subtract

# ANCHOR: zero
felixctl counter add users page-views -13
felixctl counter get users page-views
# ANCHOR_END: zero

# ANCHOR: value
felixctl counter add users page-views 3
felixctl cache put users page-views hello
felixctl counter add users page-views 4
felixctl cache get users page-views
felixctl counter get users page-views
# ANCHOR_END: value

# ANCHOR: delete
felixctl cache del users page-views
felixctl cache get users page-views || echo "exit status $?"
felixctl counter get users page-views
# ANCHOR_END: delete

# ANCHOR: saturate
felixctl counter add users big 9223372036854775807
felixctl counter add users big 1
felixctl counter add users big -1
# ANCHOR_END: saturate
