# Observability

> Which metrics tell you the rules in this book are holding?

*Terms used here:* [broker](../appendices/glossary.md#broker), [tenant](../appendices/glossary.md#tenant), [group commit](../appendices/glossary.md#group-commit), [overflow policy](../appendices/glossary.md#overflow-policy), [Raft group](../appendices/glossary.md#raft-group), [poisoned log](../appendices/glossary.md#poisoned-log), [lease](../appendices/glossary.md#lease), [drain](../appendices/glossary.md#drain), [shard](../appendices/glossary.md#shard).

## The short answer

A broker serves Prometheus text at `/metrics` on a plain HTTP listener of its own, beside the `/live` and `/ready` probes.
Every metric name starts with `felix_`, and most rules in this book have a counter that moves when the rule is under pressure: subscriber drops, failed flushes, stopped Raft copies, a lapsed lease.
Labels are kept small on purpose.
The one label that grows with your users, `tenant`, is capped at 100 values per broker, and tenants past the cap share one `_overflow` series.
Logs go to stdout through `tracing`, written by a thread of their own so a slow disk cannot stall the broker.
Traces leave the process only if you set an OTLP endpoint.
Felix ships a Grafana dashboard and a Prometheus rule file in `deploy/observability/`, and the alerts in it are the signals worth waking someone for.

## How it works

### What a broker reports, and where

A running broker reports through three channels: metrics, logs and traces.
A **metric** is a named number the process keeps and a scraper reads.
A counter only goes up, a gauge goes up and down, and a histogram records a distribution of values.
A **label** is a key and value attached to a metric, and each distinct set of label values is a separate **series** that the scraper stores.

The broker builds its observability once, at start, in `init_observability`.
That installs a Prometheus recorder for the `metrics` crate, a `tracing` subscriber for logs, and an OpenTelemetry layer when an endpoint is configured.
Code anywhere in the broker then records with the `metrics` macros, and the recorder holds the values until something renders them.

```mermaid
flowchart LR
    subgraph broker["Broker process"]
      code["publish path, storage,<br/>Raft groups, subscribers"]
      rec["Prometheus recorder"]
      up["upkeep thread<br/>every 5 s"]
      lw["log writer thread"]
      otel["OTLP exporter<br/>(only if configured)"]
      code -->|"metrics::counter! etc."| rec
      up -->|"fold samples"| rec
      code -->|"tracing events"| lw
      code -->|"spans"| otel
    end
    rec -->|"GET /metrics"| prom["Prometheus"]
    prom --> rules["alert rules"]
    prom --> dash["Grafana dashboard"]
    lw --> stdout["stdout"]
    otel --> coll["collector"]
```

<p class="figure-caption">Where a broker's signals go. Metrics wait in the recorder until Prometheus asks for them, logs leave through their own thread, and spans leave only when an exporter is configured.</p>

The listener is set by `FELIX_BROKER_METRICS_BIND`, `0.0.0.0:8080` by default, and serves `/metrics`, `/live`, `/ready` and `/backup/offsets`.
The control plane has its own listener, set by `FELIX_CONTROLPLANE_METRICS_BIND`, with the same default.
The listener has no authentication.
So it carries counts and listings, and nothing that changes state.
Anything that needs a principal goes over the client listener instead, which is why `felixctl inspect` is a separate tool (see below).

<div class="in-production">

**In production:** let only Prometheus and your operators reach the broker metrics port, TCP `8080`. See the network exposure table in the [hardening checklist](https://docs.getfelix.dev/deployment/production/#hardening-checklist).

**Why:** the port is plain HTTP with no authentication, and what it serves names tenants and streams.

</div>

### Names and families

Names follow the Prometheus conventions.
`_total` marks a counter, and `_seconds`, `_ms` and `_ns` give the unit.
The word after `felix` says where the number comes from: broker machinery (`felix_broker_lease_held`), the segment store (`felix_storage_sync_total`), subscriber queues (`felix_sub_queue_len`), per-tenant traffic (`felix_tenant_published_messages_total`), and for the control plane often a plain noun (`felix_shards_under_replicated`).
Storage series are process-wide, not per stream.

The table maps each part of the book to the series that moves when its rule is under strain.
The [Metrics reference](https://docs.getfelix.dev/reference/metrics/) has every name.

| Part of the book | Series | What a change means |
| --- | --- | --- |
| [A publish arrives](../part2/a-publish-arrives.md) | `felix_publish_requests_total{result}` | Requests by outcome. A batch is one request. A refused publish is counted twice at this release, as `unroutable` and as `error` ([#3534](https://github.com/GetFelix/felix/issues/3534)). |
| [Claiming a place in line](../part2/claiming-a-place-in-line.md) | `felix_broker_publish_claim_jobs` | Publishes folded into one claim. Near 1 means lanes are not backing up. |
| [Making it durable](../part2/making-it-durable.md) | `felix_storage_sync_duration_seconds`, `felix_storage_sync_batch_appends` | Time in one flush, and records one flush made durable: the group-commit fan-in. |
| [Fanout](../part2/fanout.md), [Slow consumers](../part7/slow-consumers.md) | `felix_sub_queue_dropped_total`, `felix_sub_queue_byte_dropped_total{bound}`, `felix_sub_egress_bytes` | Records the overflow policy dropped, and bytes waiting to be written. |
| [Subscribing](../part2/subscribing.md) | `felix_subscription_lagged_total`, `felix_replay_ring_bytes` | Subscriptions told where to resume, and the history held for them. |
| [When a flush fails](../part3/when-a-flush-fails.md) | `felix_storage_sync_failures_total`, `felix_broker_raft_shards_stopped_on_storage_error` | Failed flushes, and Raft copies stopped by one. |
| [Retention and trimming](../part3/retention-and-trimming.md) | `felix_storage_retention_failures_total`, `felix_storage_full_total` | Retention that cannot run, and writes refused on a full disk. |
| [A Raft group on the segment store](../part5/a-raft-group-on-the-segment-store.md) | `felix_storage_raft_log_slow_calls_total{call}` | Log calls slower than a heartbeat. |
| [Leadership, membership and moves](../part5/leadership-membership-and-moves.md) | `felix_broker_raft_shards_led`, `felix_broker_raft_shards_off_placement`, `felix_broker_raft_membership_stuck` | Groups led here, groups whose voters differ from placement, and membership targets that cannot be reached. |
| [Snapshots and catching up](../part5/snapshots-and-catching-up.md) | `felix_shards_under_replicated`, `felix_broker_raft_snapshot_unsendable_total` | Shards short of copies, and snapshots too big to send. |
| [Cache watches](../part6/cache-watches.md) | `felix_cache_watch_lagged_total`, `felix_cache_watch_queue_bytes` | Watches that fell behind, and the bytes queued for them. |
| [Queues](../part6/queues.md) | `felix_group_polls_capped_total` | Group polls held short by the in-flight cap. |

One family is easy to misread.
`felix_storage_sync_batch_appends` is recorded only when the log runs `OnCommit`, the fsync mode that answers a write after its flush.
Under the other modes a write is answered before the flush, so the fan-in would mean nothing, and the series does not exist.

### Counters appear on first use

The `metrics` crate creates a series the first time it is touched.
A counter like `felix_storage_sync_failures_total` therefore does not exist until the first failure, and its first sample is already 1.
`increase()` over that series reports 0, because Prometheus has no earlier sample to subtract.
The shipped alerts handle this by adding a clause that is true for a series that did not exist a window ago:

```promql
increase(felix_storage_sync_failures_total[5m]) > 0
  or (felix_storage_sync_failures_total unless felix_storage_sync_failures_total offset 5m)
```

Write your own counter alerts the same way, or the first event in a broker's life goes unseen.

### Cardinality: the tenant cap

**Cardinality** is the number of series a metric has.
Every distinct label value is a series that both the broker's recorder and the scraper keep for good, so a label that grows without bound is a memory leak in two processes.

Felix keeps labels to small, fixed sets.
`result`, `reason`, `call`, `bound`, `boundary` and `phase` each take a handful of values the code names; `felix_broker_shard_phase` is bounded at six series.
No series a default build records is labelled by stream, shard or connection.

The `tenant` label is the exception, because the number of tenants is yours.
The first `FELIX_TENANT_METRICS_MAX` tenants a broker sees, 100 by default, get their own label.
After that, every new tenant is counted under the label `_overflow`, and `felix_tenant_metrics_overflow_total` counts each recording that went there.
A tenant keeps its label once it has one, and labels are never removed.

```mermaid
flowchart TD
    A["record for tenant T"] --> B{"T already labelled?"}
    B -->|yes| C["series tenant=T"]
    B -->|no| D{"labelled set full?"}
    D -->|no| E["add T to the set"] --> C
    D -->|yes| F["series tenant=_overflow<br/>overflow_total += 1"]
```

<p class="figure-caption">The tenant cap. A tenant gets its own series only while the labelled set has room, and once labelled it keeps that series.</p>

The cap is per broker, and the set fills in the order tenants arrive.
Two brokers may label different tenants, and a tenant that is `_overflow` on one may have its own series on another.

### Histograms, and summaries by default

The Prometheus exporter renders a histogram as a **summary** unless told otherwise.
A summary reports quantiles that the broker computes, as series with a `quantile` label.
It has no `_bucket` series, so `histogram_quantile` cannot use it, and two brokers' quantiles cannot be averaged.
The shipped dashboard reads `quantile="0.99"` and shows the worst broker.

Felix asks for real buckets on three series only, where a cluster-wide distribution matters: `felix_broker_shard_move_seconds`, `felix_broker_shard_switchover_seconds` and `felix_broker_shard_move_hold_seconds`.
Their bounds are set in code, from 5 ms to 30 s for a switch-over and from 100 ms to an hour for a move, which includes the copy.

The exporter keeps every raw sample until it renders or runs upkeep.
A broker nobody scrapes would hold one `f64` per sample for as long as it ran.
So the broker starts a plain thread, `felix-metrics-upkeep`, that folds samples into summaries every five seconds, scraped or not.
It is a thread, not a task, so it keeps draining while the async runtime is saturated.

### Logs

Felix logs through `tracing`.
The filter comes from `RUST_LOG`; when that is unset or does not parse, a service logs at `info`.
Lines are structured key-value events, so a line carries fields such as the tenant and the error beside its message.
There is no JSON output mode.

A broker's runtime worker never writes a log line itself.
When stdout is a file, a write can wait a second or more on the filesystem journal, and a runtime worker stuck there stalls every task behind it, the lease heartbeat included.
So the subscriber hands each line to a bounded queue of 16,384 lines, and a thread called `felix-log-writer` drains it.
No line is dropped: a full queue makes the logging thread wait.
The queue is flushed on a clean exit and from the panic hook, which waits at most 5 s so a dead disk cannot keep a panicking process alive.
Only a process killed outright, by `SIGKILL` or the OOM killer, loses the lines still queued.

The book has already quoted a few lines you should know on sight:

- At start, one line says what runs the durable stream shards, such as `durable stream shards run on Raft`.
- A Raft log call slower than a heartbeat is logged as a warning, at most every 10 s per log, as [A Raft group on the segment store](../part5/a-raft-group-on-the-segment-store.md) describes.
- A peer refused for its Raft layout is logged about once a minute, naming both ranges ([Brokers talking to brokers](../part4/brokers-talking-to-brokers.md)).
- A retention pass that cannot trim logs a warning when its reason changes ([Retention and trimming](../part3/retention-and-trimming.md)).
- A poisoned log names its full shard in the log, where the probe body names only the tenant ([When a flush fails](../part3/when-a-flush-fails.md)).

### Probes

`/live` and `/ready` are covered stage by stage in [Configuration, startup and shutdown](configuration-and-lifecycle.md).
In short, `/live` answers `ok` for the whole life of the process.
`/ready` is 503 while the broker starts, while it drains, and when a sync of one of the broker's own node records has failed.
A poisoned Raft log does not fail `/ready`, because its group stops that one copy and the broker's other shards keep serving.
That copy shows up in `felix_broker_raft_shards_stopped_on_storage_error` instead, which is why that gauge has its own alert.

### Traces and per-stage timings

Tracing export is off unless `OTEL_EXPORTER_OTLP_ENDPOINT` or `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` is set to a non-empty value.
With one, the broker adds a `tracing-opentelemetry` layer that exports spans over OTLP gRPC, tagged with `service.name` and, from the environment, `service.instance.id`, the Kubernetes cluster, namespace and pod, the cloud region and the deployment environment.

Per-stage timings are a profiling tool, not production metrics.
They exist only in a build with the `telemetry` feature.
In a default build, the shims in `felix-broker`'s `telemetry.rs` compile every timing call to nothing, so the publish path pays nothing.
That same feature gates a set of hot-path series, such as `felix_publish_latency_ms` and the ingress queue counters.
On a default build those series never appear, and the dashboard's p99 publish latency panel stays empty.

### The shipped dashboard and alerts

`deploy/observability/grafana/felix-dashboard.json` has rows for traffic, subscribers, durability, group commit, replication and leadership, storage and retention, and the control plane.
`deploy/observability/prometheus/felix-alerts.yaml` is a plain rule file; the Helm chart renders the same rules as a `PrometheusRule` when `prometheusRule.enabled` is set.
A script, `scripts/check_observability_assets.py`, fails CI when either file queries a metric the code does not register, or when the chart's copy differs.

These are the signals to alert on, each tied to the chapter that explains the rule behind it:

| Alert | Fires on | Rule it guards |
| --- | --- | --- |
| `FelixStorageSyncFailures` | `felix_storage_sync_failures_total` rose | A failed flush poisons the log: [When a flush fails](../part3/when-a-flush-fails.md) |
| `FelixRaftShardStopped` | `felix_broker_raft_shards_stopped_on_storage_error > 0` for 15 minutes | A stopped copy is in no majority: [When a flush fails](../part3/when-a-flush-fails.md) |
| `FelixStorageFull` | `felix_storage_full_total` rose | Retention bounds the disk: [Retention and trimming](../part3/retention-and-trimming.md) |
| `FelixShardsUnderReplicated` | `felix_shards_under_replicated > 0` for 15 minutes | Copies are restored: [Snapshots and catching up](../part5/snapshots-and-catching-up.md) |
| `FelixBrokerLeaseLost` | `felix_broker_lease_held == 0` for 2 minutes | A broker serves only while it holds its lease: [The control plane](../part5/the-control-plane.md) |
| `FelixBrokerHeartbeatStale` | `felix_broker_heartbeat_age_seconds > 10` for 1 minute | Liveness, with a default expiry of 15 s; move the threshold if you change `FELIX_NODE_EXPIRY_TIMEOUT_MS`: [The control plane](../part5/the-control-plane.md) |
| `FelixSubscriberDrops` | drops for 10 minutes | The overflow policy never slows a publisher: [Fanout](../part2/fanout.md) |
| `FelixAckedPublishesDropped` | `felix_broker_acked_publishes_dropped_total` rose | Acknowledging on enqueue can lose a record: [A publish arrives](../part2/a-publish-arrives.md) |
| `FelixDrainForced` | `felix_drain_forced_total` rose | A drain that ran out of time dropped work: [Configuration, startup and shutdown](configuration-and-lifecycle.md) |

`felix_broker_lease_held` needs an alert of its own.
A broker that is up, answers `/ready`, and holds no lease is serving nothing, and from every other signal it looks like a healthy idle broker.

### Live introspection with `felixctl inspect`

Metrics are counts, so they cannot say which shard or which subscription.
`felixctl inspect shard` asks every broker that holds a shard for its own view of it, and `felixctl inspect subs` asks each broker for the subscriptions it serves, at most 1000 per page.
Both go over the authenticated client listener and need a token allowed `node.view` on `cluster:*`, because their answers name principals and shards across every tenant.
[Diagnosing and inspecting](diagnosing.md) shows how to read them on a failing cluster.

## Try it

Start a one-broker cluster and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows, but run `export FELIX_DURABLE_FSYNC_MODE=on_commit` before `felix-cluster up`, so that the group-commit fan-in is recorded.

First ask the broker's metrics listener, whose address is in the session file, for both probes:

```sh
{{#include ../../labs/10.2-read-the-metrics/steps.sh:probes}}
```

You should see something like:

```text
{{#include ../../labs/10.2-read-the-metrics/sample/probes.txt}}
```

Neither request carried a token, because the listener has no authentication.
`/ready` answers 200 because the broker has finished starting and is not draining.

Publish three records and read them back:

```sh
{{#include ../../labs/10.2-read-the-metrics/steps.sh:traffic}}
```

You should see something like:

```text
{{#include ../../labs/10.2-read-the-metrics/sample/traffic.txt}}
```

The fourth record, listed first, is the probe that `felix-cluster` published while it started.

Now scrape `/metrics` and keep the publish and delivery counters:

```sh
{{#include ../../labs/10.2-read-the-metrics/steps.sh:counters}}
```

You should see something like:

```text
{{#include ../../labs/10.2-read-the-metrics/sample/counters.txt}}
```

The tenant counters say that `t1` published four messages and one subscriber received four.
`result="ok"` counts four requests, one for each publish.
The `error` and `unroutable` series come from `felix-cluster` retrying its probe before the shard could be served.
Each refused attempt is counted under both labels, so do not add the `result` series up to get a request total.
Their count varies from run to run, and they may be missing.

One publisher that waits for each acknowledgement gives group commit little to group.
Run eight at once, each publishing 50 records:

```sh
{{#include ../../labs/10.2-read-the-metrics/steps.sh:load}}
```

You should see something like:

```text
{{#include ../../labs/10.2-read-the-metrics/sample/load.txt}}
```

Then read the two histograms for the write path:

```sh
{{#include ../../labs/10.2-read-the-metrics/steps.sh:group-commit}}
```

You should see something like:

```text
{{#include ../../labs/10.2-read-the-metrics/sample/group-commit.txt}}
```

Both are summaries: `quantile` series with a `_sum` and a `_count`.
Divide `sum` by `count` to get an average.
In this run, 139 flushes covered 410 records, about three records per flush.
Storage series are process-wide, so the sum includes more than the records you published.
`felix_broker_publish_claim_jobs` counted 404 publishes in 355 claims, so most claims held one publish and a few held several.
Your numbers will differ with the speed of your disk.

Look at the Raft groups and the lease:

```sh
{{#include ../../labs/10.2-read-the-metrics/steps.sh:raft}}
```

You should see something like:

```text
{{#include ../../labs/10.2-read-the-metrics/sample/raft.txt}}
```

The broker leads two Raft groups, one for the shard of `orders` and one for the shard of the cache `users`.
No copy is stopped on a storage error, none differs from placement, and the broker holds its lease.

Last, count the series behind four names:

```sh
{{#include ../../labs/10.2-read-the-metrics/steps.sh:absent}}
```

You should see something like:

```text
{{#include ../../labs/10.2-read-the-metrics/sample/absent.txt}}
```

`felix_storage_sync_total` exists because the broker has flushed.
`felix_storage_sync_failures_total` does not exist, not even at zero, because no flush has failed: counters appear on first use.
`felix_publish_latency_ms` needs a build with the `telemetry` feature.
`felix_storage_sync_batch_appends` has no `_bucket` series, because Felix asks for buckets on the three shard-move histograms only.

You have watched the rules from this book as numbers: publishes and deliveries counted by tenant, concurrent writes sharing flushes, and Raft copies that are all running.
You have also seen why an alert on a failure counter must allow for a series that was not there before.

## The code

The exporter builder is where Felix chooses buckets over summaries:

<!-- expect-end: .expect("histogram buckets are non-empty") -->
<!-- expect: PrometheusBuilder::new() -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/observability.rs:385:402}}
```

Listing: Three shard-move series get explicit buckets; every other histogram stays a summary.

What to notice:

- The matcher is `Matcher::Full`, an exact name, so a new histogram does not get buckets by accident.
- The bucket bounds live beside the metric names in their own modules, so the code that records a value also owns its scale.

The upkeep thread is a plain loop:

<!-- expect-end: }); -->
<!-- expect: let spawned = std::thread::Builder::new() -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/observability.rs:366:373}}
```

Listing: A named OS thread folds raw histogram samples every period, for ever.

What to notice:

- It never touches the async runtime, so a saturated runtime cannot stop it.
- If the thread fails to start, the broker logs a warning that samples will accumulate, and carries on.

The tenant cap is one method:

<!-- expect-end: } -->
<!-- expect: /// `tenant`'s label: its own id while fewer than `max` tenants hold one, -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/observability/tenants.rs:203:231}}
```

Listing: A tenant gets its own label while the set has room, and `_overflow` after.

What to notice:

- The common case, a tenant already labelled, takes only the read lock.
- The size check is made twice, under the read lock and again under the write lock, so two threads racing for the last slot cannot both take it.
- An overflow tenant is not remembered. The set holds at most `max` entries, and that set is the bound.
- The publish path does not call this for every record. `PublishedCache` resolves a tenant's counters once per identity, keeps up to eight, and records with two atomic adds.

## What goes wrong if you get this wrong

**An unbounded label.**
Without the cap, a broker serving many tenants grows one series per tenant per family.
The scraper's memory grows with it, and a query across all tenants slows down.
A per-connection label would be worse, which is why those series exist only in telemetry builds.

**No upkeep.**
A broker that Prometheus never scrapes, such as one whose scrape job is misnamed, would hold every histogram sample it ever recorded.
That is a slow leak on a hot path, and it shows up as memory, not as a metric.

**Logging on the runtime.**
A worker blocked on a journal write delays the lease heartbeat queued behind it.
Enough of that and the broker loses its lease, its shards stop being served, and the log line that would explain it is the one still waiting to be written.

**Alerts on `increase()` alone.**
The first sync failure in a broker's life creates the counter at 1, and `increase()` sees nothing.
The `unless ... offset` clause is what makes that first failure page someone.

## Proving it

The observability tests live in `felix-broker-service`:

- `tenants_past_the_cap_share_the_overflow_label`, `a_cap_of_zero_labels_nobody`, `overflow_tenants_are_counted_on_every_publish_through_a_cached_handle` and `a_cached_overflow_tenant_is_labelled_once_the_cap_has_room`, in `observability/tenants/tests.rs`, check the cap.
- `installing_the_recorder_starts_histogram_upkeep` checks that installing the recorder starts the upkeep thread, on the path test and production builds share.
- `serve_metrics_endpoints_respond`, `a_poisoned_raft_log_leaves_the_broker_ready` and `a_failed_node_record_makes_the_broker_not_ready` check the listener and the probe bodies.
- `a_full_queue_waits_instead_of_dropping` and `a_panic_flushes_the_queue_before_it_is_reported`, in `observability/log_writer/tests.rs`, check the log writer.
- `otlp_export_is_off_without_an_endpoint` checks that tracing stays local by default.

```sh
cargo test -p felix-broker-service --lib observability::
```

The dashboard and rules have their own checks: `python3 scripts/check_observability_assets.py`, and `promtool test rules` against `deploy/observability/prometheus/felix-alerts.test.yaml`.

**Try breaking it.**
In `TenantLabels::label`, find the line that remembers a new tenant, `labelled.insert(Arc::clone(&label));`, and replace it with a line that forgets it:

```rust,broken
let _ = &mut labelled;
```

Every tenant still gets its own id as its label, so every count is still right.
Before you run it, predict which tests notice, and what they print.

```sh
cargo test -p felix-broker-service --lib observability::tenants::
```

Three fail:

- `tenants_past_the_cap_share_the_overflow_label` stops at the third tenant with a cap of two: `left: "c"`, `right: "_overflow"`.
- `overflow_tenants_are_counted_on_every_publish_through_a_cached_handle` expects 6 messages under `_overflow` and finds none.
- `a_cached_overflow_tenant_is_labelled_once_the_cap_has_room` expects one recording under `_overflow` and finds none.

`publishes_and_deliveries_are_counted_by_tenant` and `a_cap_of_zero_labels_nobody` still pass.
The counts are correct, and a cap of zero needs no remembered tenants.
Only a test that asks how many series exist can see the leak.
Revert the change when you are done.

**What an operator would see.**
Nothing on the broker's dashboard.
`felix_tenant_metrics_overflow_total` would stay at zero however many tenants arrived, and the scraper's series count and memory would climb with every new tenant until Prometheus ran short of memory.

## Operating notes

### Load the dashboard and the rules before you need them

<div class="in-production">

**In production:** import the dashboard and load the alert rules, with a route to whoever is on call. See the [hardening checklist](https://docs.getfelix.dev/deployment/production/#hardening-checklist).

**Why:** the checklist puts them beside backups and upgrade procedures as part of being ready to run Felix, not something to add after the first incident.

</div>

### Raise the tenant cap deliberately

If `felix_tenant_metrics_overflow_total` rises, the broker has seen more than `FELIX_TENANT_METRICS_MAX` tenants.
Raise it only as far as your Prometheus can hold up to nine series per tenant per broker; tenants already labelled keep their labels either way.
See [Environment variables](https://docs.getfelix.dev/reference/environment-variables/#connection-limits-and-tenant-quotas).

## Further reading

- [Observability](https://docs.getfelix.dev/features/observability/): the signals grouped by question, example queries, the dashboard and the alert table. Parts of this page are out of date at this release.
- [Metrics reference](https://docs.getfelix.dev/reference/metrics/): every metric, with type, labels and meaning. Parts of this page are out of date at this release.
- [`deploy/observability/`](https://github.com/GetFelix/felix/blob/{{felix_ref}}/deploy/observability/README.md): the dashboard, the rule file and its `promtool` tests.

## What comes next

The metrics say that a rule is under pressure, and roughly where.
They cannot say which shard, which member or which subscription.
[Diagnosing and inspecting](diagnosing.md) takes over from there: the tools that answer for one shard, and what to run for each kind of failure.
