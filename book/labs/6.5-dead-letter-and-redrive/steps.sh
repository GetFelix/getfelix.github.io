# Lab for chapter 6.5, Dead letters and redrive: a record uses up its
# attempts, the group sets it aside, and an operator redrives it.
# Build and PATH as in "Running the labs" in the book's introduction, with
# FELIX_GROUP_MAX_ATTEMPTS=2 and the segment settings exported. The lab
# starts its own cluster, because felix-cluster up writes no credential
# that may redrive.

# ANCHOR: cluster
felix-cluster client-fixture --nodes 1 --out fixture.json --ca-file fixture-ca.pem
# ANCHOR_END: cluster

# ANCHOR: context
jq -r .token fixture.json > worker.jwt
jq -r .group_operator_token fixture.json > operator.jwt
felixctl context add fixture --replace --use \
  --brokers "$(jq -r '.addrs | join(",")' fixture.json)" \
  --tenant "$(jq -r .tenant_id fixture.json)" \
  --namespace "$(jq -r .namespace fixture.json)" \
  --token-file worker.jwt \
  --ca-file fixture-ca.pem
# ANCHOR_END: context

# ANCHOR: create
felixctl group poll conformance-quorum billing --max 1 | tee probe.txt
felixctl group ack conformance-quorum billing $(cut -f1 probe.txt)
# ANCHOR_END: create

# ANCHOR: publish
felixctl pub conformance-quorum 'poison'
felixctl pub conformance-quorum 'job-2'
# ANCHOR_END: publish

# ANCHOR: nack
felixctl group poll conformance-quorum billing --max 1 | tee first.txt
felixctl group nack conformance-quorum billing $(cut -f1 first.txt)
# ANCHOR_END: nack

# ANCHOR: lapse
felixctl group poll conformance-quorum billing --max 1 --visibility-ms 2000
sleep 3
felixctl group describe conformance-quorum billing
# ANCHOR_END: lapse

# ANCHOR: bound
felixctl group poll conformance-quorum billing --max 1 --visibility-ms 60000 | tee second.txt
felixctl group dead-letters ls conformance-quorum billing | tee dead.txt
felixctl group describe conformance-quorum billing
# ANCHOR_END: bound

# ANCHOR: give-up
felixctl group dead-letters add conformance-quorum billing $(cut -f1 second.txt)
felixctl group dead-letters ls conformance-quorum billing
# ANCHOR_END: give-up

# ANCHOR: refused
POISON=$(awk 'NR==2 {print $3}' dead.txt)
felixctl group dead-letters redrive conformance-quorum billing $POISON || echo "exit status $?"
# ANCHOR_END: refused

# ANCHOR: redrive
POISON=$(awk 'NR==2 {print $3}' dead.txt)
felixctl --token-file operator.jwt group dead-letters redrive conformance-quorum billing $POISON
felixctl group dead-letters ls conformance-quorum billing
felixctl group describe conformance-quorum billing
# ANCHOR_END: redrive

# ANCHOR: again
felixctl group poll conformance-quorum billing --max 1 | tee again.txt
felixctl group ack conformance-quorum billing $(cut -f1 again.txt)
felixctl group describe conformance-quorum billing
# ANCHOR_END: again

# ANCHOR: discard
JOB2=$(cut -f1 second.txt | cut -d: -f1,2)
felixctl --token-file operator.jwt group dead-letters discard conformance-quorum billing $JOB2 --yes
felixctl group dead-letters ls conformance-quorum billing
felixctl sub conformance-quorum --from earliest --format offsets --count 3
# ANCHOR_END: discard
