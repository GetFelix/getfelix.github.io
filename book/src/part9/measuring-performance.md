# Measuring performance honestly

> What does each number mean, and how is a competitor comparison kept fair?

*Terms used here:* [group commit](../appendices/glossary.md#group-commit), [durability](../appendices/glossary.md#durability), [consistency](../appendices/glossary.md#consistency), [fanout](../appendices/glossary.md#fanout), [binary batch](../appendices/glossary.md#binary-batch), [idle group](../appendices/glossary.md#idle-group), [release gate](../appendices/glossary.md#release-gate), [replication factor](../appendices/glossary.md#replication-factor).

## The short answer

A performance number is a claim about one machine, one workload and one setting.
Felix's performance pages state all three next to their figures.
A figure quoted elsewhere can lose them.
So this chapter says where each figure the book has quoted comes from and what it can support.

We keep the numbers honest with a few rules.
Throughput counts what publishers sent, and delivered throughput counts what subscribers received.
A batched run says nothing about how long one request takes, and a latency is a set of percentiles, quoted with the load that produced it.
We throw warm-up away, change one thing at a time, and quote the durability and consistency settings with every number.

We compare two builds on one runner, trial by trial, under a statistical rule, and for costs too small for a clock to see, a gate counts the instructions the broker executes per message.
When we compare with another system, we match on what each side promises the publisher and write every difference left over next to the ratio.

## How it works

### What each number counts

Quote delivered throughput as "throughput" at a fanout of 10 and you flatter the broker tenfold, because it is about ten times publish throughput.
One run produces several rates, and they answer different questions.
They come from the load generator, `felix-loadgen`, which drives a cluster over the network the way a client would and prints one `LOADGEN_JSON {...}` line per run for the scripts.
These are the rates its `pubsub` scenario reports:

| Field | Counts | Answers |
| --- | --- | --- |
| `publish_throughput_msg_s` | Records published, over the publish window | How fast publishers sent |
| `delivered_throughput_msg_s` | Records received by all subscribers, over the same window | How much delivery work the broker did |
| Delivered per subscriber | Delivered throughput divided by fanout | What one subscriber saw |
| `unaccounted` | Records expected at subscribers and never received | Whether the run lost anything |

A rate measured while the broker sheds load is not a valid rate, so both profiles on Felix's benchmark page require `unaccounted 0`.

### Two kinds of latency

Felix's 0.6.0 report has an in-memory run of 4 KiB batches where the p50 was 229 ms, yet the same broker answered a lone publish in under 400 µs.
Both figures are latencies, and they measure different things, which is why the benchmark harness runs two profiles.
The **latency profile** publishes one record at a time and waits for each acknowledgement, so each sample is one request's round trip.
The **throughput profile** sends batches of 64 with a fixed number in flight.

We never mix the two, because in a throughput run requests wait in line and the wait dominates.
The report uses Little's law: time in the system equals the number outstanding divided by the rate completed.
With 1.07 GB outstanding in that run and 4.40 GB/s accepted, the law predicts 244 ms, close to the 229 ms measured.
So a batched run's latency measures how much the load generator chose to keep in flight, and it tells you nothing about request latency.

We report latencies as percentiles, p50, p99 and p999, and keep the maximum beside them.
`felix-loadgen` sorts its samples and picks by rank, with no interpolation.
When we quote a percentile, the payload, batch, fanout, in-flight count, durability mode and consistency that produced it come with it.

### The rules a run follows

A 1 KiB run once appeared to do 358 MB/s and sustained 74.9 MB/s.
Its whole volume fit in the 64 MiB QUIC send window, and a run like that measures how fast buffers fill.
A batched run has to outgrow its buffers.
The matrix scales each throughput cell to at least 256 MiB of payload, capped at 500,000 records.

The other rules come up again and again in our performance docs.
The first records pay for connection setup and segment creation, so we throw warm-up away.
The matrix uses 2,000 warm-up records before 20,000 measured ones, and `felix-log-tool bench` discards 2,000 by default.
We change one variable at a time: `perf-env-ab.yml` builds one ref and runs it twice, with one environment variable different.
Each trial starts fresh, on an empty data directory, and nothing compiles during it.

Settings go with the number, and they can move it enormously.
In Felix's storage benchmark, one publisher made 492,106 appends a second under `periodic` and 253 under `on_commit`.
So a durable figure names its fsync mode (`none`, `periodic` or `on_commit`) and its consistency (`Leader` or `Quorum`).
We record the environment too: the matrix stamps each row with the host, CPU, commit and toolchain.

### The matrix

`task perf:latency-matrix` runs Felix's local benchmark matrix.
It drives `latency-demo`, a binary in `felix-broker-service` that runs a broker and its clients over real QUIC with TLS.
The workload in `scripts/perf/presets.yml` crosses fanout 1 and 10, batch 1 and 64, four payload sizes and both encodings, five trials each.

```mermaid
graph LR
    A["run_latency_matrix.py<br/>one trial per cell,<br/>stamped with a session id"] --> B["latency_demo_runs.jsonl<br/><i>append-only</i>"]
    B --> C["normalize_and_aggregate.py<br/><i>latest session only</i>"]
    C --> D["make_charts.py"]
    D --> E["render_markdown_snippets.py"]
```

The raw file keeps every run ever made on the machine, and a chart drawn from all of it would mix several code states.
That is why aggregation uses only the latest session by default.

`task perf:fast` runs a smaller version of the same pipeline: the latency half at batch 1 with JSON, and the throughput half at batch 64 with the binary batch.
We keep both encodings in the full matrix on purpose.
`latency-demo` asks for per-message acknowledgements only at batch 1 without binary, so a binary-only sweep would never measure request latency at all.

`felix-loadgen` drives everything beyond one process: the cloud sessions in `scripts/perf/cloud/`, the release gate's cells, and the instruction count below.

### Comparing two builds

A number from one run on a shared CI runner means little, because the runner itself can speed up or slow down during a job.
So we compare two builds on the same runner, alternating one trial of each per round, and flip which side goes first every round.
A change in the runner's speed then affects both sides alike.

The pull-request check, `perf-pr.yml`, runs a small subset of the matrix on the merge base and the head, and applies Welch's t-test (`scripts/perf/compare_benchmarks.py`).
A row is a regression when it is at least 3% worse with p < 0.05.
A row 10% or more worse that misses significance is marked inconclusive, not passed, because five trials with a wide spread can hide even a doubling.
We keep this check advisory, so it doesn't block a merge.

We hold a release to a stricter rule.
The release gate compares the candidate with the latest release, cell by cell: single node, three copies under `Quorum` and `Leader`, fanout 10 at 16 KiB and 64 KiB, caches, failover, groups per broker and more.
Each round gives one ratio, candidate over release, and a cell's figure is the median ratio, with an exact interval read off the sorted ratios.

```mermaid
stateDiagram-v2
    [*] --> Six: run 6 rounds
    Six --> Pass: interval clear of the bound
    Six --> Fail: interval wholly past the bound
    Six --> Twelve: undecided
    Twelve --> Pass
    Twelve --> Fail
    Twelve --> TwentyFour: undecided
    TwentyFour --> Pass
    TwentyFour --> Fail
    TwentyFour --> NotMeasured: still undecided, fails
```

Throughput must be at least 0.97 of the release, and p99 at most 1.10 of it.
A true 3% throughput regression is caught at least 98 times in 100.
Each job also pairs the release with itself.
If that A/A interval is wider than the cell's margin, the runner was not steady and the cell's verdict is void.
Each trial lasts 30 seconds, and `gate-perf.yml` runs both sides on the shipped default, `periodic` fsync every 250 ms.

### Counting instructions instead of time

A timer wake or a syscall added to every publish may cost less than 3%, and a 3% bound is as fine as a wall-clock comparison gets on a shared runner.
To catch costs like that, a second gate stops measuring time and counts instructions.

The `Instructions per message` workflow runs one durable broker under callgrind.
We use callgrind because hosted runners expose no hardware counters.
Callgrind counts the instructions the broker executes in user space.
That count barely moves with what else shares the machine: across five runs of one commit, the widest spread between runs was 1.47%, and on three different x86 CPU models the medians were within 0.62%.

The workload is fixed: 256-byte acknowledged publishes over 48 keys and 48 shards, `periodic` fsync, in two main cells.
`b1` publishes one record at a time and catches a cost added per publish.
`b64` publishes batches of 64 and catches a cost added per record inside a batch.
A third cell, `b64_mqtt_idle`, repeats `b64` with the MQTT listener on and idle, and is held to `b64` from the same run.
Each cell runs five reps, each on a fresh broker with a fresh data directory and an unmeasured warm-up, and reports its median rep.
Under callgrind the broker runs hundreds of times slower while its timers fire in real time, so we pace every cell at a fixed rate for a fixed time.
A rep that cannot hold its pace is a failed measurement, not a result.

The gate fails a cell more than 3% over `scripts/perf/ipm-baseline.toml`.
It also fails a cell more than 3% under, because a gain left out of the baseline lets a later change spend it without anyone seeing.
A baseline is the median of at least five workflow runs of one commit.
The count cannot see kernel time, or time spent waiting on the disk or the network.

### Comparing with another system

A ratio against another system can come partly from how the two sides were driven.
Felix's docs describe one competitor comparison, Felix v0.6.0 against NATS JetStream.
They flag its largest ratios, 14.8 and 9.5 times, as partly the publishers' windows rather than the servers, because Felix kept more requests in flight than `nats bench` did.

NATS ran on the same Azure broker VM and the same four load generators, with TLS, and its store on the same volume.
To see the other side at its best, NATS's stream count was tuned first, and the comparison used 48 streams to match Felix's 48 shards.
Both sides carried the same load, 64 clients and the same payloads.
The cells were interleaved, with Felix first on odd trials and NATS first on even ones, and before each cell the other system was stopped and its store removed.

Each pair of settings gives the publisher the same promise, such as an fsync before the acknowledgement.
Each row then says what still differs, and where NATS is faster, the page says so.
Core NATS has about 1.35 times Felix's throughput for fire-and-forget, and that is in the summary too.

### The numbers this book has quoted

| Figure, and chapter | Where Felix states it | Measured on | What it shows | What it does not show |
| --- | --- | --- | --- | --- |
| 895.6 and 925.8 MB/s against 645.8 MB/s ([A publish arrives](../part2/a-publish-arrives.md)) | `docs/perf-investigation-sharding-ceiling.md`, section 2 | One Azure `L8as_v4` broker (8 vCPU, 4 NVMe in RAID0), four 4-vCPU generators, 4 KiB payloads, batch 64, no acks, `on_commit`, replication factor 1 | Falling back to JSON cost about 30% of throughput, with user CPU up from 20 to 28 | Not one workload: 917 was unkeyed binary on one shard, 645.8 keyed JSON on 12. Keyed binary frames later measured 895.6 and 925.8 MB/s, two runs of one setup 3% apart |
| 253 and 14,387 appends a second ([Making it durable](../part2/making-it-durable.md)) | `docs/storage-performance.md`, "Measured results" | Mac Studio, M4 Max, APFS on internal NVMe; `felix-log-tool bench` against the log directly; 128-byte records, batch 1, `on_commit`, concurrency 1 and 64 | Group commit: concurrency 1 to 64 multiplied durable throughput 57 times | No network or replication. The 4 ms flush is this Mac's APFS `F_FULLFSYNC`, not typical NVMe; a real `fdatasync` in a Linux VM on the same Mac measured about 24 µs |
| Fanout measured at 1 and 10 ([Fanout](../part2/fanout.md)) | Benchmarks page; Pub/Sub page | M4 Max over loopback, `latency-demo` | 1 KiB at fanout 10: p50 247 µs, p99 351 µs | Anything above 10 subscribers, or a real network |
| 86% of a core per 1,000 idle members ([Thousands of groups](../part5/thousands-of-groups.md)) | `docs/per-shard-raft.md`, "One timer for every group" | openraft's own tick, on an earlier openraft pin | Why one ticker per broker replaced a timer per group | The cost of today's ticker |
| 2.8% and 1.2% of a core for 2,000 idle members (same) | `docs/per-shard-raft.md` | Linux release build, three group runtimes in one process as three brokers, RF 3, real peers, no network, groups with no stream shards behind them | The idle heartbeat cost against a 2% target, at a 1 s and a 2 s idle heartbeat; 2 s is the default | A broker with real streams and a real network |
| 22.6 s and 2,347 elections against 54.8 s and 8,872 (same) | `docs/per-shard-raft.md`, election storm table | A deterministic model on a mock clock, a disk held to 5 ms an fsync | The election bound turns a storm into about one election per group | Wall-clock time on real hardware |
| 72 against 6 messages a second (same) | `docs/per-shard-raft.md` | A unit test with 24 idle groups | Heartbeats sent together cut messages per broker | CPU or latency |
| 97, 125 and 162 MB/s ([Publishing from a client](../part7/publishing-from-a-client.md)) | Rust client docs, Publishing page, "Publisher Sharding" | An 8-vCPU broker, a 48-shard stream, 256-byte acknowledged publishes | The throughput price of dedicated shard streams | The page states no trial count or fsync mode |

When you quote one of these, remember that it supports the comparison it was measured for, on the machine it was measured on, and nothing wider.

## The code

### Two throughputs from one run

<!-- expect-end: let per_sub = delivered_throughput / common.fanout.max(1) as f64; -->
<!-- expect: let publish_throughput = total as f64 / publish_elapsed.as_secs_f64(); -->
```rust
{{#include ../../../felix-src/crates/testing/felix-loadgen/src/scenarios/pubsub.rs:277:280}}
```

Listing: The `pubsub` scenario computes publish, measured, delivered and per-subscriber rates from one run.

What to notice:

- Delivered throughput divides subscriber receipts by the publish window, so it grows with fanout while publish throughput does not.
- `measured_throughput` counts only the measured records, over the window that excludes warm-up.

### Instructions per message, less the idle broker

<!-- expect-end: }; -->
<!-- expect: let net = ir as f64 - idle_rate * secs; -->
```rust
{{#include ../../../felix-src/crates/testing/felix-cluster/tests/instructions_per_message.rs:554:572}}
```

Listing: A rep's count subtracts what an idle broker executes over the same time, then divides by acknowledged messages.

What to notice:

- `idle_rate` is counted on the same fresh broker, after its warm-up and before the load starts, over 20 idle seconds.
- A count that is not positive after the subtraction fails the rep instead of reporting nonsense.

### Measuring an outage from the right moment

<!-- expect-end: caught_up_ms, -->
<!-- expect: /// Measure from the kill instant the harness recorded, not from the longest -->
```rust
{{#include ../../../felix-src/crates/testing/felix-loadgen/src/scenarios/failover.rs:32:50}}
```

Listing: The `failover` scenario times an outage from the instant the harness killed the leader.

What to notice:

- The start is the kill the harness recorded, passed in, not inferred from the acknowledgements.
- A stall before the kill is ordinary noise. Measuring from the longest silence would report it as the outage.
- Recovery for a subscriber is a delivery of a record published after the outage, not any delivery.

## What goes wrong if you get this wrong

Felix's own docs record what each broken rule cost it.

The 1 KiB run that fit inside the send window reported 358 MB/s and sustained 74.9 MB/s.
A placement setting measured +27% that way, but once re-measured it came to +1%, within noise, and we leave it off by default.

Before a path-MTU fix, about one run in three landed five to six times low.
An average would have hidden that as a slightly lower number, while the spread across trials exposed it.

The release gate's fanout cell exists because a regression raised p50 and p99 four to seven times at 64 KiB, batch 64, fanout 10, with throughput unchanged.
A gate on throughput alone passed it.

If you mix the profiles, a batched run's p99 of tens of milliseconds, which is queueing the generator chose, gets read as request latency.
That makes a broker that answers in a third of a millisecond look a hundred times slower.

## Proving it

The load generator's measurement rules have unit tests that need no broker:

- `measures_from_the_kill_and_not_the_last_ack` and `a_stall_before_the_kill_is_not_the_outage` pin the failover timing.
- `offsets_that_hold_no_event_are_not_drops` keeps an offset that holds no record from counting as a drop.
- `a_short_read_records_no_latency` keeps a resume that stopped early out of the latency samples.

```sh
cargo test -p felix-loadgen --lib
```

The instruction count's harness tests its own rules, `a_paced_rep_that_fell_behind_is_a_failed_measurement` and `a_cell_is_reported_by_its_median_rep`, without valgrind:

```sh
cargo test -p felix-cluster --test instructions_per_message
```

The gate's comparison script, `ipm_gate.py`, has Python tests of its own, for the tolerance, the five-run baseline and a cell that goes missing:

```sh
python3 -m unittest discover -s scripts/perf -p 'test_ipm_gate.py'
```

**Try breaking it.**
In `analyze`, in `crates/testing/felix-loadgen/src/scenarios/failover.rs`, add a line after the one that finds the first acknowledgement after the kill.
It moves the start of the outage back to the last acknowledgement before the kill:

```rust,broken
let kill_ms = acks.iter().rev().find(|(_, ms)| *ms <= kill_ms).map_or(kill_ms, |(_, ms)| *ms);
```

Before you run the tests, predict which of the four failover tests notice, and by how much the reported outage changes.

Two fail.
`measures_from_the_kill_and_not_the_last_ack` has acknowledgements up to 100 ms and a kill at 120 ms, so the outage now starts 20 ms early: it reports 500 ms to the first commit where 480 ms is right.
`a_stall_before_the_kill_is_not_the_outage` prints `left: 300.0` and `right: 299.5`.
Half a millisecond looks harmless, but the error is the gap between the last acknowledgement and the kill, which grows with how idle the stream was.
The other two failover tests still pass.
Revert the change when you are done.

**What an operator would see.**
Failover times would look a little worse than they are on busy streams and much worse on quiet ones.
A release compared on failover time could then fail for a stream's publishing rate rather than for the broker.

## Further reading

- [Benchmarks](https://docs.getfelix.dev/features/benchmarks/): the harness, its methodology, the transport settings that matter, and comparing with other systems.
- [0.6.0 performance report](https://docs.getfelix.dev/features/v060-performance/#how-to-read-the-numbers): how to read the numbers, the two kinds of latency, and the NATS JetStream comparison.
- [Durable storage performance](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/storage-performance.md): what durability costs, with the methodology notes.
- [Real-network performance suite](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/perf-real-network.md): why loopback numbers say nothing about a deployment.
- [The release gate](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/release-gate.md), section 3, "Perf cells": the paired rule and every cell. Parts of this page are out of date at this release.
- [CONTRIBUTING.md](https://github.com/GetFelix/felix/blob/{{felix_ref}}/CONTRIBUTING.md): the instructions-per-message gate, what it can see, and how to refresh its baseline.

## What comes next

This ends Part 9.
Part 10, [Running it](../part10/index.md), is about operating a Felix cluster: configuration, startup and shutdown, observability, diagnosis, upgrades, scaling and moving shards, backup and restore, and sizing.
