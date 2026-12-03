# Configuration, startup and shutdown

> What does a broker need to start, and how does it stop without losing anything?

*Terms used here:* [control plane](../appendices/glossary.md#control-plane), [storage identity](../appendices/glossary.md#storage-identity), [run record](../appendices/glossary.md#run-record), [copy root](../appendices/glossary.md#copy-root), [drain](../appendices/glossary.md#drain), [hand-over](../appendices/glossary.md#hand-over), [placement](../appendices/glossary.md#placement), [relaxed broker](../appendices/glossary.md#relaxed-broker), [heartbeat](../appendices/glossary.md#heartbeat).

## The short answer

A broker reads its settings from `FELIX_*` environment variables, folds an optional YAML file over them, and checks the result as a whole.
If a setting is wrong alone, or wrong beside another, the broker doesn't start, and the message names the variable to change.

Startup runs in a fixed order.
The broker locks its data directory, asks the control plane what it last knew of this node, opens storage, starts its Raft members behind the copy root's gate, and binds its listeners.
Until the control plane's catalog has been applied, it accepts no client and reports no readiness.
`/live` answers while it waits, so an orchestrator doesn't restart it.

Shutdown runs against one deadline.
Readiness goes false, the broker hands the shards it leads to other brokers, finishes in-flight work and flushes every store, and only then writes "stopped" into the run record.
A `kill -9` skips all of that, and the next start has to judge the crash.

## How it works

### Where settings come from

A setting can come from two places, and we don't treat them with equal strictness.
`BrokerConfig::from_env_or_yaml` starts with the environment, where every setting has a `FELIX_*` variable and a default.
It then reads the file at `FELIX_BROKER_CONFIG`, or `/usr/local/felix/config.yml` when that variable is unset.
The file wins: each key it sets replaces the environment's value.
Last, the merged result is validated once, as a whole.

In the file, a key the broker doesn't know is an error, because the struct it parses into is marked `deny_unknown_fields`.
We can't refuse an environment variable that nothing reads in the same way, because an orchestrator may inject variables meant for other programs.
Instead, both the broker and the control plane log a warning at startup for each such `FELIX_*` name.
The warning is of the form `<name> is set and nothing reads it`, with the closest known names when there are any.
Bad values differ too: a `FELIX_QUIC_BIND` that doesn't parse stops the start, while `FELIX_SHUTDOWN_DRAIN_TIMEOUT_MS` quietly keeps its default.

To see what the broker would use, run `felix-broker --print-config`.
It loads the settings exactly as startup does, prints them as YAML with the node token redacted, and exits without binding anything.

`felix-broker --print-config` shows what the broker would use.
It loads the settings exactly as startup does, prints them as YAML with the node token redacted, and exits without binding anything.

### Settings that are refused together

Some settings are each fine alone and wrong together, so validation looks at pairs.
Among the ones it refuses:

| Refused when | What would happen otherwise |
| --- | --- |
| `event_batch_max_bytes` is above `max_frame_bytes` | Subscribers get frames larger than the broker accepts itself |
| `FELIX_IO_RUNTIME_THREADS` is too small for `FELIX_QUIC_LISTENERS` | Several listeners share one thread, and throughput does not improve |
| A cluster member has no peer mTLS | Anything that reaches `FELIX_INTERNAL_BIND` could act as a broker |
| `FELIX_NODE_TOKEN` expires and nothing can renew it | The heartbeat stops when the token expires, and the broker loses its lease |

Each message names the way out.
The peer check is lifted by `FELIX_INTERNAL_ALLOW_UNAUTHENTICATED=true`, for a network only brokers can reach.
The credential check passes once `FELIX_NODE_REFRESH_TOKEN_FILE` or `FELIX_NODE_TOKEN_FILE` is set.
Setting `FELIX_NODE_ID` makes a broker a cluster member, and each thing a member needs is its own refusal, for example:

```text
FELIX_NODE_ID is set but FELIX_CONTROLPLANE_URL is not; there is nowhere to register
```

### The startup order

A start can fail partway, and we don't want a refused broker to have opened anything it must undo.
So every check runs before the step it protects, and the order of the steps matters.
Startup is `run_with_shutdown` in `services/felix-broker-service/src/node.rs`, where the module comment says as much and each step carries a comment saying why it sits where it does.

```mermaid
flowchart TD
    A["load and validate settings"] --> B["lock the data directory"]
    B --> C["check what this build can run"]
    C --> D["bind the metrics port<br/>/live ok, /ready 503 starting"]
    D --> E["ask the control plane for this<br/>node's last registration"]
    E --> F["begin the run: judge the last one,<br/>write the run record, open storage"]
    F --> G["start the Raft members;<br/>the gate opens them in the background"]
    G --> H["bind client listeners<br/>(they wait to accept)"]
    H --> I["catalog applied,<br/>tenant keys fetched"]
    I --> J["accept clients, /ready 200,<br/>register and heartbeat"]
```

<p class="figure-caption">A durable cluster member's start. Each box waits for the one above it, except the gate, which opens members while the rest goes on.</p>

The lock comes first because a second broker on the same directory would write its own run record, and might rotate the storage id under the first.
A directory another process holds is refused at once, with a message that ends `Stop it first, or give this broker a directory of its own`.
A `RunGuard` holds the lock for the whole run, and every way out of the run goes through its `close`.
That `close` stops each task that can write under the root, closes storage, records the stop, and only then releases the lock.

Next the broker checks what this build can run.
A broker with a node id or durable storage runs its durable shards on Raft, so it is refused if the build lacks the `raft` cargo feature, or if a cluster member lacks `FELIX_INTERNAL_BIND`.

The rest of the start can take minutes, and a liveness probe that found nothing listening would restart the broker in a loop.
That is why the metrics port binds before any wait, which also means a taken port fails at once.
From here on `/live` answers `ok`, and `/ready` answers 503 with `starting: waiting for the control plane or opening storage`.

A restored copy of a data directory has to be told apart from the directory the broker last ran with.
A start does it with the control plane's record of this node's last registration, as [Storage and copy identity](../part5/storage-and-copy-identity.md#the-gate-a-directory-that-went-back-whole) explained.
So a cluster member with a data directory asks for that record before it touches storage, and keeps asking until the control plane answers.
Nothing is open yet, so if you send a stop signal here, the directory stays as it was.
`FELIX_START_WITHOUT_CONTROLPLANE`, off by default, lets a directory that qualifies start from its stored control-plane view after `FELIX_CONTROLPLANE_STARTUP_WAIT_MS` (10 seconds by default); it serves no client until it registers.

Then comes storage.
Before any store opens, the start reads the run record, decides whether the last run costs the directory its storage id, and writes "running".
Recovery follows, and it runs before any listener binds so that a log that won't open is a startup error and not a failed publish.

With storage recovered, the broker starts its shards' Raft members, and a background task opens the data root through the copy root's gate.
A root the gate holds back opens no member, and `felix_broker_raft_root_held` says so.

The client listeners bind now, so a bind failure is still a startup error.
On a durable broker they don't accept yet, because a client that already has the address would connect during recovery and be told its stream does not exist.

They are waiting for the catalog.
The catalog sync applies the control plane's snapshot of tenants, streams and caches, and fetches each tenant's signing keys for at most 5 seconds.
When that is done and every listener is bound, the accept loops start, `/ready` turns to 200, and membership registers the node and starts its heartbeat.
Registration waits until this point on purpose: placement must not route shards to a broker before it can answer.

### What readiness means

| Stage | `/live` | `/ready` |
| --- | --- | --- |
| Waiting for the control plane, or opening storage | 200 `ok` | 503 `starting: ...` |
| Listeners bound, catalog not applied yet | 200 `ok` | 503, whose body already says `draining` |
| Serving | 200 `ok` | 200 `ok` |
| A sync of a node record failed | 200 `ok` | 503, naming the record and saying to reboot the host before restarting |
| Draining | 200 `ok` | 503 `draining` |

A draining broker is working as intended, and restarting it in a loop would fix nothing, so `/live` never fails while the process runs.

### Shutdown

SIGTERM's default action kills the process, and in-flight publishes are dropped with it.
So the broker waits for SIGTERM, which is what Kubernetes, systemd and `docker stop` send, or for SIGINT.
Then `Running::drain` runs its steps in order.

<div class="in-production">

**In production:** make the `preStop` sleep, `FELIX_SHUTDOWN_HANDOFF_TIMEOUT_MS`, `FELIX_SHUTDOWN_PREDRAIN_MS` and `FELIX_SHUTDOWN_DRAIN_TIMEOUT_MS` fit together inside `terminationGracePeriodSeconds`. See [Kubernetes configuration](https://docs.getfelix.dev/deployment/graceful-shutdown/#kubernetes-configuration).

**Why:** When the grace period runs out, Kubernetes sends SIGKILL, even if the broker is in the middle of the hand-over or the drain. Its default of 30 seconds does not fit the broker's defaults once the hand-over runs.

</div>

```mermaid
sequenceDiagram
    participant O as Orchestrator
    participant B as Stopping broker
    participant CP as Control plane
    participant D as Disk
    O->>B: SIGTERM
    Note over B: /ready says draining
    B->>CP: drain this node
    Note over B: serves until it leads nothing,<br/>or the hand-over timeout
    Note over B: stop accepting, finish in-flight work
    B->>CP: deregister
    B->>D: stop Raft members, flush every store
    B->>D: run record: stopped
    Note over B: metrics server stops last
```

<p class="figure-caption">A clustered broker's drain. The hand-over has its own timeout; everything after it shares the drain deadline.</p>

1. Readiness goes false, so load balancers stop sending new clients while the broker still works.
2. The shards it leads move. The broker asks the control plane to drain it, and keeps serving while placement moves each leadership by [hand-over](../part5/leadership-membership-and-moves.md#handing-leadership-over). It checks every 100 milliseconds and stops waiting when it leads nothing, or when `FELIX_SHUTDOWN_HANDOFF_TIMEOUT_MS` (30 seconds by default) runs out. There is no hand-over at all when it leads nothing, when no other live broker exists, or when the control plane does not answer within 5 seconds, and a second SIGTERM ends the wait. Any failure falls through, and a shard still led here fails over as after a crash.
3. An optional hold-off, `FELIX_SHUTDOWN_PREDRAIN_MS`, keeps the listener admitting while load balancers notice. The broker defaults it to 0, because the Helm chart uses a `preStop` sleep instead.
4. In-flight work finishes. The listener stops admitting, and the drain waits for every connection task. The publish scheduler is tracked with them, so publishes acknowledged on enqueue are written too, and peers are served until then, so a forwarded publish is not cut off. The broker then deregisters and stops its background tasks. It waits for the credential refresh, because a refresh the control plane has answered has spent the old refresh token, and exiting before saving the new one would lock the next start out.
5. Storage closes. Raft members stop and every store is flushed, and only if all of that finished is "stopped" written into the run record.
6. Metrics stop last, which keeps `/ready` saying `draining`, and `/metrics` scrapeable, for the whole drain.

Everything after the hand-over shares one deadline, `FELIX_SHUTDOWN_DRAIN_TIMEOUT_MS`, 25 seconds by default.
Each step gets what is left when its turn comes, and a step still running at the deadline is stopped, named in a warning, and counted in `felix_drain_forced_total`.

### The clean-stop record, and what a kill leaves

The next start has to know whether it can trust what the last run left on disk.
That is the job of the clean-stop record, which is the [run record](../part5/storage-and-copy-identity.md#the-run-record-what-happened-last-time) from Part 5.
"Stopped" means everything this run acknowledged is synced, so the drain writes it only when the flush succeeded, no step that may write was cut short, and no log was poisoned during the run.

A step cut short is treated as a process crash, since the kernel's page cache still holds what the process wrote.
A failed flush or a [poisoned log](../part3/when-a-flush-fails.md) is worse, because pages may be lost, so the drain also forgets the run's boot id.
The next start then reads a relaxed crash in an unknown boot, and gives the directory a new storage id.
Steps that never write to a store, such as deregistering, may run out the clock without costing a clean stop, because a control plane that is down must not cost the directory its id.

A `kill -9` runs none of this.
Readiness never flips, nothing is handed off, and each shard the broker led waits for its group to elect a new leader.
The control plane marks the node down after 15 seconds without a heartbeat.
The kernel releases the directory lock, but the run record still says "running", and the next start judges that crash by the rules in [Storage and copy identity](../part5/storage-and-copy-identity.md#the-run-record-what-happened-last-time).

### Rolling restarts

A rolling restart stops and starts brokers one at a time, and you don't want each stop to cost a round of copying.
Each stop hands its leaderships away first, and a move to a follower that is already caught up copies nothing: it fences the shard and cuts over.

The broker's follower copies mostly stay put.
Within a drain, placement starts the leaderships' moves before any follower swap, and the stopping broker waits only until it leads nothing.
For a short while after it deregisters, while its last lease may still run, placement still treats the node as draining.
After that, placement replaces a follower on it only once `FELIX_SHARD_RESTORE_AFTER_MS`, 5 minutes by default, has passed since its last heartbeat.
So a shorter restart comes back to its groups, apart from any follower swap placement had already started in those few seconds.

The clean stop is what makes the return cheap.
Because the broker keeps its storage id, each copy keeps its copy id, rejoins as the member it was, and catches up by the entries it missed.
Had the stop been judged unsafe, every copy would rotate and every shard on the broker would be copied again.

### The control plane's own start

The control plane reads its settings the same way, with two differences.
It reads a file only when `FELIX_CONTROLPLANE_CONFIG` names one, and a refused setting stops it with a panic whose message begins `control plane config`.

To select the Raft backend, you set `FELIX_RAFT_NODE_ID`, `FELIX_RAFT_DATA_DIR` and `FELIX_RAFT_PEERS` together; with none of them, the store is in memory by default.
Any other combination is refused, because an operator who set two of three believed they had configured a group.
`FELIX_RAFT_BIND_ADDR` is then required too, for the members' peer listener.
The start is short: readiness starts false, the store and the Raft member come up, the expiry sweep and placement start (they act only on the leader), and the API listener binds.

An empty member cannot tell a first start from a lost volume by looking at itself, and a new cluster has no group yet.
So before it votes, it asks its peers:

- If a peer's log holds the group, this member catches up from it without a vote, then votes again.
- If every configured member answers and is empty, and `FELIX_RAFT_INITIAL_CLUSTER_STATE` is `new`, they form the group.
- Otherwise it waits and asks again.

The default is `existing`, which never forms a group.
A member that does not answer blocks a first start, because it may hold the data.
If its machine is lost for good before the group ever formed, you can run `felix-controlplane raft form-without`, which lets the others form without it, once.

## Try it

Start a one-broker cluster and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows.
Run the commands in a third terminal, from the directory where you ran the setup, with the same `PATH`.
Each step reads or signals the broker that `felix-cluster` started, and the later steps stop it, so use a fresh cluster.
You need `python3`, `curl` and `lsof`.

A broker takes all its settings from `FELIX_*` variables.
Read the ones the cluster gave this broker, and keep them in a file, because the restart at the end needs them:

```sh
{{#include ../../labs/10.1-start-stop-and-refuse/steps.sh:settings}}
```

You should see something like:

```text
{{#include ../../labs/10.1-start-stop-and-refuse/sample/settings.txt}}
```

Now read the broker's log, in the order it wrote it:

```sh
{{#include ../../labs/10.1-start-stop-and-refuse/steps.sh:order}}
```

You should see something like:

```text
{{#include ../../labs/10.1-start-stop-and-refuse/sample/order.txt}}
```

Storage opens, then the listeners bind, then the catalog is applied and the broker reports ready, then it accepts clients.
Only then does it register with the control plane.
That is the order in the chapter's diagram.
The first line is a new data directory getting its storage id.

Ask the probes:

```sh
{{#include ../../labs/10.1-start-stop-and-refuse/steps.sh:probes}}
```

```text
{{#include ../../labs/10.1-start-stop-and-refuse/sample/probes.txt}}
```

Both answer 200, because this broker has finished starting.
To see one that has not, start a second broker with a control plane address that nothing answers, and ask its probes while it waits:

```sh
{{#include ../../labs/10.1-start-stop-and-refuse/steps.sh:waiting}}
```

You should see:

```text
{{#include ../../labs/10.1-start-stop-and-refuse/sample/waiting.txt}}
```

`/live` answers, so an orchestrator would leave this broker alone, while `/ready` says 503 and names what it waits for.
The step then stops the broker with SIGTERM and deletes its directory.
Nothing was open yet, so there is nothing to undo.

Next, start brokers whose settings are wrong.
The first is a cluster member with nowhere to register, and the second pairs two limits that disagree:

```sh
{{#include ../../labs/10.1-start-stop-and-refuse/steps.sh:refuse}}
```

You should see:

```text
{{#include ../../labs/10.1-start-stop-and-refuse/sample/refuse.txt}}
```

Each refusal exits at once, names the setting, and says why.
The first is the message quoted in the chapter.
Neither broker bound a port or touched a directory, because validation runs before every step it protects.

Now stop the cluster's broker the way an orchestrator does, with SIGTERM, and read what it logged:

```sh
{{#include ../../labs/10.1-start-stop-and-refuse/steps.sh:stop}}
```

You should see something like:

```text
{{#include ../../labs/10.1-start-stop-and-refuse/sample/stop.txt}}
```

Readiness goes to draining first.
With no other broker to take its shards, the hand-over is skipped, and the log says so.
The drain finishes within its deadline, and the last line is the broker recording that it stopped.

Start it again with the settings you saved, and check what it says about the last run:

```sh
{{#include ../../labs/10.1-start-stop-and-refuse/steps.sh:restart}}
```

You should see something like:

```text
{{#include ../../labs/10.1-start-stop-and-refuse/sample/restart.txt}}
```

Last, stop it again and remove the files:

```sh
{{#include ../../labs/10.1-start-stop-and-refuse/steps.sh:finish}}
```

```text
{{#include ../../labs/10.1-start-stop-and-refuse/sample/finish.txt}}
```

The log records both stops.
Because the run record said "stopped", the restart did not complain about the last run, and it kept the storage id.
A `kill -9` would have left "running" in that record for the start to judge, but this lab does not show that.
Stop the cluster with Ctrl-C as usual.

## The code

### Environment, then file, then validation

`from_env_or_yaml`, in `services/felix-broker-service/src/config/file.rs`:

<!-- expect-end: Ok(config) -->
<!-- expect: let mut config = Self::from_env()?; -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/config/file.rs:19:53}}
```

Listing: The broker's settings: the environment, the file folded over it, then one validation of the whole.

What to notice:

- A missing file is fine only when nobody named it. If you point `FELIX_BROKER_CONFIG` at nothing, that is an error.
- `apply` replaces only the keys the file sets, so the environment fills in the rest.
- `validate` runs last, because a pair is wrong only once both halves are known.

### The lock, held for the whole run

From `run_with_shutdown`, in `services/felix-broker-service/src/node.rs`:

<!-- expect-end: run.close().await; -->
<!-- expect: let durable_config = DurableStorageConfig::from_env()?; -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/node.rs:102:115}}
```

Listing: The data directory is locked before anything touches it, and released only by the run guard's close.

What to notice:

- `lock_root` runs before `serve`, so no step of the start reads the directory unlocked.
- `serve` returns on a refused start as well as after a drain. Either way `run.close()` stops whatever the start had already set writing.
- The guard's deadline is the drain deadline. A close that cannot stop every writer in time keeps the lock until the process exits.

### When a stop is clean

The end of `services/felix-broker-service/src/node/shutdown.rs`:

<!-- expect-end: } -->
<!-- expect: /// Drain steps that never write to a store, so one cut short (say, by a -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/node/shutdown.rs:504:530}}
```

Listing: The steps that may run out the clock without costing a clean stop, and the test for a clean stop.

What to notice:

- `quic_connections` is not in `NO_STORE_WRITES`: a connection cut short may still have a publish being written.
- `record_clean_stop` writes the storage id the directory holds now. If the gate rotated it during the run, recording the old one would read as a crash and rotate again.
- `any_log_poisoned` is process-wide. One poisoned log denies the clean stop for the whole directory.

## What goes wrong if you get this wrong

**Handling only SIGINT.**
If the broker handled only SIGINT, SIGTERM's default action would kill the process, so every rolling update would be a crash, with in-flight publishes dropped.

**Reporting ready before the catalog is applied.**
A broker that did this would have clients routed to it while its durable streams do not exist yet.

**Failing liveness while waiting.**
Then a long recovery or a control-plane outage would get the broker restarted before it finished, over and over.

**Opening storage before asking the control plane.**
A directory restored from an old copy would then begin a run, and might vote, before anything compared it with the control plane's record.

**Recording a clean stop after a step was cut short.**
The next start would keep the storage id while acknowledged writes might never have reached the disk. That is the lost record of [Storage and copy identity](../part5/storage-and-copy-identity.md), reached through shutdown.

## Proving it

```sh
cargo test -p felix-broker-service --lib node::shutdown::
cargo test -p felix-broker-service --lib node::handoff::
cargo test -p felix-broker-service --lib node::run_guard::
cargo test -p felix-broker-service --lib config::tests::cross_field::
cargo test -p felix-controlplane-service --lib raft::join::
```

`only_a_full_flush_with_no_writer_cut_short_is_clean` checks each condition of `stopped_cleanly`, and `a_clean_stop_after_a_rotation_in_the_run_keeps_the_new_id` checks that a restart keeps an id rotated mid-run.
The hand-over's ways out are covered by `the_handoff_gives_up_at_its_timeout` and `a_second_signal_ends_the_wait`, and the run guard by `a_writer_that_does_not_stop_in_time_keeps_the_lock_and_no_clean_stop`.
`an_expiring_credential_with_no_way_to_renew_it_is_refused` covers a row of the validation table, and `an_empty_majority_does_not_form_past_a_silent_member` checks that a first start needs every control-plane member.

With real processes, `a_stopping_broker_hands_its_shard_over_under_load`, in `crates/testing/felix-cluster/tests/routing/shutdown_handoff.rs`, sends the broker binary SIGTERM under traffic and checks that every acknowledged record is delivered once and in order.

**Try breaking it.**
In `shutdown.rs`, add the connection drain to the steps that never write:

```rust,broken
const NO_STORE_WRITES: [&str; 5] = [
    "quic_connections",
```

Before you run it, predict what the next start does after a drain whose connections did not finish in time.

Run the shutdown tests again.
`only_a_full_flush_with_no_writer_cut_short_is_clean` fails with:

```text
a step still running may write after the flush
```

A connection open at the deadline may hold a publish its executor has not written, yet with this change the drain records "stopped" anyway, and the next start keeps the storage id.
Revert the change when you are done.

**What an operator would see.** A warning that the drain deadline expired with `quic_connections` unfinished, and nothing else. The restart would keep its storage id, so a copy that votes as if it held everything could be missing a record its publisher was told was stored.

## Operating notes

### Check a configuration before you roll it out

<div class="in-production">

**In production:** we recommend running `felix-broker --print-config` with the new environment and config file before a rollout. See [Seeing what is in effect](https://docs.getfelix.dev/reference/environment-variables/#seeing-what-is-in-effect).

**Why:** It loads the configuration exactly as startup does, so a file that will not parse, an unknown key or a refused combination fails there with the same message. Because nothing is bound, you can safely run it on a node that is serving.

</div>

### Form the control plane once

<div class="in-production">

**In production:** set `FELIX_RAFT_INITIAL_CLUSTER_STATE=new` for the cluster's first start only, and leave it at `existing` after that. See [Reference: every remaining variable](https://docs.getfelix.dev/reference/environment-variables/#reference-every-remaining-variable).

**Why:** With `existing`, members that lost their volumes wait for the group instead of starting an empty control plane.

</div>

## Further reading

- [Process lifecycle and graceful shutdown](https://docs.getfelix.dev/deployment/graceful-shutdown/): the drain, the hand-over, and the metrics to watch.
- [Environment variables](https://docs.getfelix.dev/reference/environment-variables/) and [Troubleshooting: the broker will not start](https://docs.getfelix.dev/reference/troubleshooting/#the-broker-will-not-start): every setting, and each startup refusal with its fix.
- [`node.rs`](https://github.com/GetFelix/felix/blob/{{felix_ref}}/services/felix-broker-service/src/node.rs): the startup order, with a comment at each step.

## What comes next

A broker that starts and stops cleanly still has to be watched while it runs.
[Observability](observability.md) covers the metrics that show whether the rules in this book are holding.
