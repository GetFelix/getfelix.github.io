# Lab for chapter 10.1, Configuration, startup and shutdown: read a broker's
# startup order from its log, ask its readiness probe, start a broker that
# cannot reach the control plane, start two that are refused, then stop the
# cluster's broker with SIGTERM and start it again. Run after "Running the
# labs" in the book's introduction, with a one-broker cluster.

# ANCHOR: settings
ADDR=$(jq -r '.nodes[0].client_addr' "${TMPDIR:-/tmp}/felix-cluster.json")
PID=$(lsof -nP -t -a -c felix-broker -iUDP@"$ADDR")
ps eww -p $PID | tr ' ' '\n' | grep -E "^FELIX_" | grep -v "^FELIX_CLI_" > broker.env
cut -d= -f1 broker.env | sort
# ANCHOR_END: settings

# ANCHOR: order
D=$(ls -d "${TMPDIR:-/tmp}"/.tmp*/broker-0)
sed -E 's/\x1b\[[0-9;]*m//g' $D/broker.log \
  | sed -E 's/^[^ ]+ +[A-Z]+ //; s/ (path|config|root|addr|ca|advertise_addr)=.*//' \
  | grep -E 'storage_identity|node::storage|broker started|listener started|reporting ready|accepting|registered with' \
  | cut -c1-100
# ANCHOR_END: order

# ANCHOR: probes
M=$(jq -r '.nodes[0].metrics_addr' "${TMPDIR:-/tmp}/felix-cluster.json")
curl -s -w "  <- /live %{http_code}\n" http://$M/live
curl -s -w "  <- /ready %{http_code}\n" http://$M/ready
# ANCHOR_END: probes

# ANCHOR: waiting
port() { python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])'; }
W=127.0.0.1:$(port)
mkdir waiting
env $(grep -E '^FELIX_(INTERNAL_TLS|NODE_TOKEN_FILE)' broker.env) \
  FELIX_NODE_ID=waiting FELIX_NODE_ADVERTISE_ADDR=127.0.0.1:$(port) \
  FELIX_INTERNAL_BIND=127.0.0.1:$(port) FELIX_QUIC_BIND=127.0.0.1:$(port) \
  FELIX_BROKER_METRICS_BIND=$W FELIX_DURABLE_STORAGE_DIR=$PWD/waiting/storage \
  FELIX_CONTROLPLANE_URL=http://127.0.0.1:9 \
  felix-broker > waiting/broker.log 2>&1 &
WPID=$!
sleep 3
curl -s -w "  <- /live %{http_code}\n" http://$W/live
curl -s -w "  <- /ready %{http_code}\n" http://$W/ready
kill -TERM $WPID
wait $WPID
rm -r waiting
# ANCHOR_END: waiting

# ANCHOR: refuse
env -i PATH="$PATH" FELIX_NODE_ID=broker-x FELIX_NODE_ADVERTISE_ADDR=127.0.0.1:7000 felix-broker || echo "exit code $?"
env -i PATH="$PATH" FELIX_MAX_FRAME_BYTES=1000000 FELIX_EVENT_BATCH_MAX_BYTES=2000000 felix-broker || echo "exit code $?"
# ANCHOR_END: refuse

# ANCHOR: stop
D=$(ls -d "${TMPDIR:-/tmp}"/.tmp*/broker-0)
ADDR=$(jq -r '.nodes[0].client_addr' "${TMPDIR:-/tmp}/felix-cluster.json")
PID=$(lsof -nP -t -a -c felix-broker -iUDP@"$ADDR")
xxd -p $D/storage/storage-id > storage-id.before
kill -TERM $PID
while lsof -nP -t -a -c felix-broker -iUDP@"$ADDR" > /dev/null; do sleep 0.2; done
sed -E 's/\x1b\[[0-9;]*m//g' $D/broker.log | sed -E 's/^[^ ]+ +[A-Z]+ //' \
  | grep -E 'termination|draining|handing|deregistered|drain complete|broker stopped' \
  | cut -c1-120
# ANCHOR_END: stop

# ANCHOR: restart
D=$(ls -d "${TMPDIR:-/tmp}"/.tmp*/broker-0)
env $(cat broker.env) felix-broker >> $D/broker.log 2>&1 &
sleep 4
if sed -E 's/\x1b\[[0-9;]*m//g' $D/broker.log | sed -n '/broker stopped/,$p' \
    | grep -qE 'did not stop cleanly|older than the node|no storage id'; then
  echo "the start complains about the last run"
else
  echo "the start has nothing to say about the last run"
fi
xxd -p $D/storage/storage-id | cmp - storage-id.before && echo "same storage id"
sed -E 's/\x1b\[[0-9;]*m//g' $D/broker.log | sed -E 's/^[^ ]+ +[A-Z]+ //' \
  | sed -n '/broker stopped/,$p' | grep -E 'registered with' | sed -E 's/ advertise_addr=.*//'
M=$(jq -r '.nodes[0].metrics_addr' "${TMPDIR:-/tmp}/felix-cluster.json")
curl -s -w "  <- /ready %{http_code}\n" http://$M/ready
# ANCHOR_END: restart

# ANCHOR: finish
D=$(ls -d "${TMPDIR:-/tmp}"/.tmp*/broker-0)
ADDR=$(jq -r '.nodes[0].client_addr' "${TMPDIR:-/tmp}/felix-cluster.json")
kill -TERM $(lsof -nP -t -a -c felix-broker -iUDP@"$ADDR")
while lsof -nP -t -a -c felix-broker -iUDP@"$ADDR" > /dev/null; do sleep 0.2; done
echo "stops in the log: $(grep -c 'broker stopped' $D/broker.log)"
rm storage-id.before broker.env
# ANCHOR_END: finish
