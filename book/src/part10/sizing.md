# Sizing and capacity

> How big should a broker be, and how many shards can it hold?

*Terms used here:* [shard](../appendices/glossary.md#shard), [replication factor](../appendices/glossary.md#replication-factor), [member](../appendices/glossary.md#member), [active segment](../appendices/glossary.md#active-segment), [sealed segment](../appendices/glossary.md#sealed-segment), [replay ring](../appendices/glossary.md#replay-ring), [overflow policy](../appendices/glossary.md#overflow-policy), [atomic commit](../appendices/glossary.md#atomic-commit), [snapshot](../appendices/glossary.md#snapshot), [failure domain](../appendices/glossary.md#failure-domain), [placement](../appendices/glossary.md#placement).

## The short answer

A broker is sized by the shard copies it holds and the traffic through them.
Count the copies first: every shard of every stream, cache and counter, times its replication factor, spread over the brokers.
Then each resource follows from a mechanism an earlier chapter explained.
Disk is each shard's retention bound plus one segment.
Memory is a set of bounded holders, most of which you can cap broker-wide, plus every cache shard's table.
Open files are six per shard, plus a fixed cache of sealed segments and a reserve for sockets.
CPU and network follow the publish rate for some work and the delivery rate for the rest.
Felix gives the formulas, and publishes few measured numbers to put in them, so measure your own traffic before you buy hardware.

## How it works

Every rule below comes from a chapter you have read.
This chapter collects them, gives the arithmetic, and works one cluster through it.

```mermaid
flowchart LR
    S["shards x replication factor<br/>/ brokers"] --> C["shard copies<br/>on a broker"]
    C --> F["open files:<br/>6 per copy"]
    C --> D["disk: retention bound<br/>+ one segment, per copy"]
    C --> M["memory: rings, Raft tails,<br/>cache tables, members"]
    I["publish rate"] --> D
    I --> N["CPU and network"]
    O["subscribers and<br/>deliveries"] --> M
    O --> N
```

<p class="figure-caption">The inputs on the left are yours. The copy count drives most of what a broker holds.</p>

### Shard copies on a broker

A broker holds a copy of a shard whether it leads it or follows it, and whether or not anyone writes to it.
So the first number is the copies per broker:

```text
copies on a broker  ~  sum over streams of (shards x replication factor) / brokers
```

Cache and counter shards open a log each and count here too.
The spread is even only when placement can make it so.
Each broker has a ceiling, `max_shards`, which the control plane treats as unbounded unless you set it; placement refuses a move past it with `at_capacity`.

How many shards a stream should have is a separate question, answered in [The kind of system Felix is](../part1/distributed-systems-primer.md#choosing-a-routing-key-and-a-shard-count).
A stream's shard count is fixed when it is created.
Give it at least as many shards as brokers you expect to lead it, and a few times that to leave room to grow.

### Disk

[Retention and trimming](../part3/retention-and-trimming.md) showed that retention deletes whole sealed segments and never the active one.
So a shard's log on one broker settles near its retention bound, and can hold up to one more segment:

```text
shard log on disk  ~  retention bound + FELIX_DURABLE_SEGMENT_BYTES
retention bound    =  FELIX_DURABLE_RETENTION_BYTES,
                      or the shard's ingest bytes/s x FELIX_DURABLE_RETENTION_SECONDS
broker disk        ~  sum over copies on the broker of (shard log on disk)
```

`FELIX_DURABLE_SEGMENT_BYTES` is 256 MiB by default.
Retention runs every 60 seconds by default, so usage overshoots between passes.
With neither retention setting, a log is never trimmed and grows without bound.
Take the ingest figure from `rate(felix_storage_append_bytes_total[5m])`, which counts encoded bytes with their record headers.

One kind of stream breaks the formula.
[Atomic commits and keyed state](../part6/atomic-commits-and-keyed-state.md) showed that a stream holding any commit takes no head trim: a client's trim is refused with `stream_has_commits`, and so is retention's.
Its log only grows, so size its disk as its ingest rate times the life of the cluster.

Leave room for copies on the move too.
A move, a restore or a drain builds a whole copy of a shard on another broker, so every broker needs room for a few shard logs; [Scaling and moving shards](scaling-and-moving-shards.md) covers when that happens.

### Memory

<div class="in-production">

**In production:** set the broker-wide totals `FELIX_SUB_QUEUE_MAX_BYTES_TOTAL` and `FELIX_REPLAY_RING_MAX_BYTES_TOTAL`, then size the memory limit above the sum of every holder. See [Memory](https://docs.getfelix.dev/deployment/production/#memory).

**Why:** The defaults favour throughput, and several are per subscriber or per stream shard, so the worst case multiplies by a count you do not control. A bound that fires shows up as counted drops, never as an out-of-memory kill.

</div>

Everything that holds record bytes in memory has a bound.
Some are per subscriber or per shard, and the table gives the worst case for each:

| What holds memory | Chapter | Worst case at the defaults | Broker-wide cap |
| --- | --- | --- | --- |
| Subscriber queues | [Fanout](../part2/fanout.md) | 128 MiB per subscriber, plus 256 MiB of writer lanes per connection | `FELIX_SUB_QUEUE_MAX_BYTES_TOTAL`, unset |
| Replay rings | [Subscribing](../part2/subscribing.md) | 1024 records, within 64 MiB, per stream shard copy | `FELIX_REPLAY_RING_MAX_BYTES_TOTAL`, unset |
| Raft tail caches | [Thousands of groups per broker](../part5/thousands-of-groups.md) | 4 MiB applied, or 64 MiB still to apply, per log | 256 MiB, a constant |
| Publishes in flight | none; Felix's docs | 64 MiB shared by every connection, `FELIX_BROKER_PUBLISH_INFLIGHT_BYTES` | the same setting |
| Cache shard tables | [Caches](../part6/caches.md) | a little under 1 GiB of snapshot bytes per cache shard copy | none |
| Idle Raft members | [Thousands of groups per broker](../part5/thousands-of-groups.md) | under 160 KB of heap each | none |

**Subscriber queues** drop under the default overflow policy, `DropNew`.
A full queue costs its own subscriber a batch, counted in `felix_sub_queue_byte_dropped_total`, and nobody else waits.
The total caps the queues and the writer lanes together.

**Replay rings** give up records when their bound is reached.
That costs a resuming reader replay depth and never affects live delivery.
A follower copy delivers to its own subscribers through the same ring, so count a ring for every stream shard copy, not only for leaders.

**Raft tail caches** share one budget per broker, `TailBudget::DEFAULT_LIMIT_BYTES`.
It is not a setting at this release.
The limit is soft: an eviction pass empties idle logs first, and a log whose lock is busy is passed over until the next pass.

**Cache shard tables** are the row to plan for.
[Caches](../part6/caches.md) showed that every member holds its whole table in memory, so a cache shard costs this on every broker that holds a copy.
The bound is 1 GiB less a sixteenth, about 960 MiB, counted in the bytes a snapshot would write.
A put past it is answered `cache_full`, and nothing frees a counter at 0.8, so a shard filled with counters stays full.
The bound counts snapshot bytes, not heap bytes, and Felix publishes no ratio between them.

### Open files

[Segments and the byte format](../part3/segments-and-the-byte-format.md#disk-and-open-files) listed the six files a shard's log keeps open: the active segment three times, its index, its durable mark and its directory.
Sealed segments that were read stay open too, in one cache for the whole broker, which [Indexes and the read path](../part3/indexes-and-the-read-path.md#the-sealed-segment-cache) described.
`FELIX_DURABLE_MAX_OPEN_SEALED_SEGMENTS` sizes it, 1,024 by default.
The broker holds the cache to a quarter of its open-file limit, and keeps back 1,024 files for sockets and the runtime:

```text
shards that fit  =  (open-file limit - 1,024 - sealed-segment cache) / 6
```

At start, the broker raises its soft limit to the hard limit, reports the result as `felix_broker_open_file_limit`, and warns if the limit holds fewer than 2,000 shards.
To hold 2,000 shards with the default cache, the hard limit must be at least 14,048.
A limit of 65,536 holds 10,581.
A shard past the limit is not served.
The broker logs "shard could not open: the open-file limit is exhausted", keeps serving every shard it already holds, and tries again on its next pass.

### CPU and network

[Fanout](../part2/fanout.md) gave the rule for CPU: a batch is encoded once and the frame shared, so encoding follows the publish rate.
Writing the frames follows delivered messages, and TLS encrypts every byte once per subscriber on the way out.
Compare `felix_tenant_published_messages_total` with `felix_tenant_delivered_messages_total` for your real fanout ratio.

Two pieces of the broker set how many cores it can use.
A QUIC endpoint's driver is a single task, so a broker binds `FELIX_QUIC_LISTENERS` listeners; unset, that is half its cores, at least 1 and at most 4.
On a broker with eight cores or more, the Raft groups run on one group thread per four cores, at most eight.

A leader ships every record to each follower.
So the network out of a broker is roughly:

```text
network out  ~  payload bytes it delivers
              + (replication factor - 1) x bytes published to the shards it leads
```

Size the network card for that, not for the publish rate alone.

### Replication factor and zones

A `Quorum` stream needs a majority of its copies.
Replication factor 3 keeps writing with one broker down, and 5 with two.
Factor 2 gains nothing on `Quorum`, since its majority is both copies.
Factor 1 is one disk, and losing it loses the shard.

Each copy also costs a whole share of disk, open files and, for a cache, memory.
So the replication factor multiplies every per-copy line above.

Placement spreads a shard's copies over **failure domains**.
A broker's domain is the zone it registered with `FELIX_NODE_ZONE`, and a broker with no zone is a domain of its own.
Run at least as many zones as the replication factor, or one zone's outage can take a majority.
`felix_shards_zone_unspread` counts shards whose copies share a zone although live brokers in other zones could hold them.

### A worked example

Three brokers in three zones run three things, all at replication factor 3:

- `orders`: 12 shards (four times the brokers, as the shard-count rule suggests), 1.2 MiB/s of encoded ingest in all, retention 24 hours.
- `ledger`: 2 shards with atomic commits, 0.05 MiB/s in all.
- `profiles`: a cache with 4 shards.

With three brokers and three copies, every broker holds a copy of every shard: 12 + 2 + 4 = 18 copies.

**Disk.**
An `orders` shard takes 0.1 MiB/s, so its bound is 0.1 x 86,400 = 8,640 MiB, and 8,896 MiB with one segment.
Twelve copies are 106,752 MiB, about 104 GiB.
Room for two shard logs in flight adds about 17 GiB.
Each `ledger` copy grows 0.025 x 86,400 = 2,160 MiB a day and is never trimmed, so its two copies add about 4.2 GiB a day, about 1.5 TiB a year.
Felix's docs give no disk formula for a cache shard, so measure `profiles` on a test broker.

**Memory.**
With `FELIX_SUB_QUEUE_MAX_BYTES_TOTAL` at 2 GiB, the subscriber queues and lanes take at most 2,048 MiB, however many subscribers connect.
Without it, 300 subscriptions could pin 300 x 128 MiB, 37.5 GiB, before their lanes.
Fourteen stream shard rings take up to 14 x 64 MiB = 896 MiB.
The Raft tails take about 256 MiB, and publishes in flight 64 MiB.
The four cache copies are the largest line: 4 x 960 MiB = 3,840 MiB if `profiles` fills.
Eighteen idle members are under 3 MB.
That is about 7,100 MiB of bounded holders.
The rest of the process is not in any formula, so measure a broker under load and set the limit above both.

**Open files.**
18 x 6 + 1,024 + 1,024 = 2,156.
The broker still warns below 14,048, so set the hard limit higher than that anyway.

**Network.**
Each broker leads about a third of `orders`, so 0.4 MiB/s arrives at it as leader and 2 x 0.4 = 0.8 MiB/s leaves for followers.
If five subscribers each read all of `orders`, spread evenly, each broker delivers 2 MiB/s more.

### What Felix has not measured

Felix publishes few measured sizing numbers, because they depend on payload size, fanout and the device under the log.
At this release:

- There is no measured memory cost per cache entry. The bound is in snapshot bytes.
- The hardware bands in Felix's performance guide are labelled illustrative, not measured.
- What a Raft member keeps after a burst of writes is reported by a nightly run with no bound, and Felix's design document quotes no figure for it yet.
- Idle members are measured: a test in CI fails if one takes more than 160 KB of heap, and Felix's design document reports 1.2% of a core per broker at the default 2 s idle heartbeat, for three brokers' group runtimes in one process with no network, against a target of under 2% at 2,000 members.
- Durable storage is measured on one machine, a Mac Studio with NVMe, in `docs/storage-performance.md`. There `on_commit` costs about 4 ms per device flush, shared by concurrent publishers.

## The code

### Six files a shard

<!-- expect-end: pub const FDS_PER_SHARD_LOG: usize = 6; -->
<!-- expect: /// The files a shard's log keeps open while it is not being read: the active -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/log.rs:364:372}}
```

Listing: `FDS_PER_SHARD_LOG`, the open files each shard's log costs.

What to notice:

- A log without Raft holds one fewer file. The budget takes the larger of the two, so the count never comes out short.
- Sealed segments are not counted per shard. They are a fixed cost per broker, which is why the formula subtracts the cache once.

### How many shards fit

<!-- expect-end: } -->
<!-- expect: /// The shards a broker can hold under `limit` open files, with a sealed -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/node/open_files.rs:80:87}}
```

Listing: `shards_within`, the open-file formula the start-up warning uses.

What to notice:

- `SOCKET_RESERVE` is 1,024, and comes off first.
- `sealed_slots` is the cache after it was held to a quarter of the limit, not the configured value.
- `saturating_sub` makes a limit at or below the reserve hold no shards rather than wrapping. That is the case on a default soft limit of 1,024, which is why the broker raises it.

### The cache bound

<!-- expect-end: } -->
<!-- expect: impl Bound { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/cache/size.rs:34:41}}
```

Listing: A cache shard's size bound, the snapshot cap less a sixteenth.

What to notice:

- `cap` is `MAX_SNAPSHOT_BYTES`, `1 << 30`. A member takes no snapshot bigger than that, so the table must fit under it.
- The sixteenth left over, 64 MiB, holds producers' floors and kept answers, which the bound does not count.
- Earlier in the file, a value counts `4 + key + 8 + 8 + 4 + value` bytes. A 16-byte key with a 200-byte value is 240 bytes, so a full shard holds about 4.19 million of them.

### The Raft tail budget

<!-- expect-end: pub const DEFAULT_LIMIT_BYTES: u64 = 256 << 20; -->
<!-- expect: /// The limit of [`Self::process`]. 64 logs can each hold 4 MiB of -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/raft_log/tail_cache.rs:65:68}}
```

Listing: The one tail budget every Raft log on a broker shares.

What to notice:

- The comment is the sizing argument: 256 MiB is a quarter of a 1 GB memory target for a broker's Raft groups, at 2,000 groups.
- It is a constant, so you count it, not tune it.

## What goes wrong if you get this wrong

**Sizing disk for the bytes published.**
`felix_storage_append_bytes_total` counts record headers, so payload rates understate the log.
Leaving out the segment per shard understates it further on many small shards.
[When a flush fails](../part3/when-a-flush-fails.md) showed that a full disk can leave part of a batch in the file.

**Forgetting a stream that never trims.**
A stream with atomic commits grows for ever, whatever its retention says.
It fills its brokers on a schedule you can compute in advance.

**Leaving the broker-wide memory caps unset.**
Each subscriber's 128 MiB is safe alone.
Hundreds of slow subscribers together are not, and without the total the first sign is the kernel killing the broker.
With it, the first sign is a counted drop.

**Counting a cache shard once.**
Every copy holds the whole table.
A cache with four shards at replication factor 3 can need over 11 GiB across the cluster.

## Proving it

The open-file formula has its own tests, in `services/felix-broker-service/src/node/open_files/tests.rs`:

```sh
cargo test -p felix-broker-service --lib node::open_files::
```

`the_configured_cache_comes_off_the_shard_estimate` checks that 13,024 files hold exactly 2,000 shards with no cache.
`a_common_hard_limit_holds_the_gates_shards` checks that systemd's default hard limit, 524,288, holds more than 50,000.
`the_cache_is_held_to_a_quarter_of_the_limit` checks the clamp.

The tail budget's tests, such as `many_logs_over_the_budget_stay_under_it` and `idle_logs_are_emptied_before_a_busy_one_loses_any`, are behind the `raft` feature:

```sh
cargo test -p felix-storage --features raft --lib raft_log::tail_cache::
```

The cache bound's, such as `a_write_past_the_bound_answers_full_on_every_member_alike` and `members_agree_on_full_answers_under_random_writes`, are too:

```sh
cargo test -p felix-replication --features raft --lib raft::cache::
```

**Try breaking it.**
In `shards_within`, count five files a shard, as a log without Raft would hold:

```rust,broken
        / (FDS_PER_SHARD_LOG as u64 - 1)
```

Before you run it, predict which of the four tests notice, and why the others do not.
Run the open-file tests again.
One fails, `the_configured_cache_comes_off_the_shard_estimate`, with `left: 2400` and `right: 2000`: 12,000 files over five is 2,400.
The others still pass.
A soft limit of 1,024 holds no shards whatever the divisor, the systemd limit holds more than 50,000 either way, and the clamp does not use the divisor.
Revert the change when you are done.

**What an operator would see.**
A broker with a limit of 13,024 and the default cache would believe it holds 2,195 shards and stay silent at start, where it has room for 1,829.
Placement could then give it 2,100 shards, and the last 270 or so would fail to open with "the open-file limit is exhausted", while `felix_broker_shard_open_file_limit_total` climbed.

## Operating notes

### Set the hard open-file limit

<div class="in-production">

**In production:** set the hard open-file limit, for example `LimitNOFILE=1048576` in a systemd unit, and watch `felix_broker_open_file_limit`. See [Open files](https://docs.getfelix.dev/deployment/production/#open-files).

**Why:** Most Linux systems start a process with a soft limit of 1,024 and a much higher hard limit. The broker raises its soft limit to the hard one, so the hard limit is the one that decides how many shards it can open.

</div>

### Run as many zones as copies

<div class="in-production">

**In production:** set `FELIX_NODE_ZONE` on every broker, run at least as many zones as the replication factor, and use replication factor 3 for `Quorum` streams. See [Replication factor and zones](https://docs.getfelix.dev/deployment/production/#replication-factor-and-zones).

**Why:** Placement puts a shard's copies in different zones only when it knows the zones. With fewer zones than copies, one zone's outage can take a majority.

</div>

## Further reading

- [Running in production](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs-site/src/content/docs/deployment/production.md), "Sizing a broker" and "Choosing durability": the formulas this chapter uses. Parts of this page are out of date at this release.
- [Choosing a configuration](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs-site/src/content/docs/deployment/choosing-a-configuration.md), "Production default": a full set of settings for a three-zone cluster.
- [Durable storage performance](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/storage-performance.md), "Measured results" and "Operating envelope": what each fsync mode costs, on named hardware.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "The groups-per-broker gate": the idle member measurements.
- [Observability](observability.md): the metrics this chapter names.

## What comes next

This ends Part 10, and with it the mechanisms: one record's path, the storage engine, the wire, Raft across many brokers, the projections, the clients, security, how Felix is tested, and the settings and sums that run it in production.
The appendices come next, for looking things up.
[The design rules](../closing/design-rules.md), the epilogue after them, closes the book by naming the few rules all of those chapters kept applying.
