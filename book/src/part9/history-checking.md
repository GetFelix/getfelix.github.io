# History checking and the cluster harness

> How does Felix catch a lost acknowledged write in a real cluster?

*Terms used here:* [quorum consistency](../appendices/glossary.md#quorum-consistency), [leader consistency](../appendices/glossary.md#leader-consistency), [unknown outcome](../appendices/glossary.md#unknown-outcome), [retry class](../appendices/glossary.md#retry-class), [idempotent producer](../appendices/glossary.md#idempotent-producer), [leader](../appendices/glossary.md#leader), [term](../appendices/glossary.md#term), [offset](../appendices/glossary.md#offset), [placement](../appendices/glossary.md#placement).

## The short answer

Felix starts real broker processes on one machine and runs clients against them while it kills, pauses and partitions brokers.
Every client operation is written down with when it started, when it ended and what it returned.
That record is the **history**.
Once the faults are healed, Felix reads every stream from its leader to the end, and a checker compares the history with that final read.
An append the broker acknowledged on a `Quorum` stream must be in the final read.
If it is not, the test fails, names the operation, and prints the seed that replays the same faults.

## How it works

### The cluster harness

The **cluster harness** is the `felix-cluster` crate.
A test calls `Cluster::start`, and the harness starts a cluster on the test's machine.
Each broker is a real process with its own ports, node identity, credential and data directory.
Brokers talk to each other over mutual TLS, as a deployment does.

The control plane is the exception.
It runs inside the test process, on a runtime of its own.
Felix's cluster-harness doc gives the reason: a broker needs a credential, and holding the control plane's store in process lets the harness mint tokens without a real identity provider.
So the control plane's router, store, placement and HTTP API are exercised, but its `main` and its own configuration are not.

The harness can also kill, pause and partition brokers, cut their power, skew their clocks and fail their flushes.
[Fault injection](fault-injection.md), the next chapter, covers how each fault is injected; this chapter is about what a test does with them.

### The trap: a prebuilt broker

The harness does not build the broker.
It looks for a `felix-broker` binary beside the test binary, in the same cargo profile directory, and runs whatever it finds there.
`cargo test -p felix-cluster` does not rebuild that binary.

This matters most for a test that should fail.
Suppose you revert a fix in the broker to watch its regression test go red.
You run `cargo test -p felix-cluster`, the test passes, and you conclude the test proves nothing.
In fact the test ran the old broker, with the fix still in it.
Felix's CLAUDE.md calls this out: a broker-side change is not in the binary until `cargo build -p felix-broker-service --bin felix-broker` runs.
`task test` is safe, because `cargo test --workspace` builds the binary first.

The harness guards one case of this itself.
An optimised broker built without the `fault-injection` feature ignores its partition file, so before writing a partition, the harness searches the binary for the partition code's refusal message, and fails the test if it is not there ([Fault injection](fault-injection.md#which-builds-carry-the-seams)).

### The campaign

A **campaign** is one run of clients and faults against a cluster.
`Campaign::run` starts three brokers and six clients.
Half of the clients publish with plain `Client::publish`, which never sends a publish again once it may have landed.
The other half use idempotent producers, which send the same batch under the same sequence up to three times until a broker answers.
They write to three single-shard `Quorum` streams, `history-0` to `history-2`, each with a copy on every broker.
Each stream is one **list** in the checker's model.
Every append writes a value no other append uses, so a value seen in a read names exactly one append.
About one operation in five is a read instead of an append.
Others put and get keys of a `Quorum` cache, and some make atomic commits.

While the clients run, the campaign's [nemesis](fault-injection.md#schedules-the-nemesis) loops:

```mermaid
sequenceDiagram
    participant N as Nemesis
    participant B as Brokers
    participant C as Clients
    C->>B: appends and reads, each recorded
    N->>N: wait 1 to 4 s
    N->>B: inject a fault, aimed at a list leader 75% of the time
    N->>N: hold 2 to 6 s
    N->>B: heal it
    N->>B: wait until every shard serves again
    Note over N,C: repeat until the duration is up
    C->>B: stop: wait up to 15 s for answers in flight
    N->>B: final read of each list from its leader
    N->>N: check the history against the final reads
```

The per-pull-request run picks from three faults: kill, pause and partition.
They never overlap, so a majority of each group is always one fault away from whole.
After every heal, the campaign waits up to 60 seconds for each shard to have a leader that takes a probe append (for the cache, answers a get), and fails the run as a liveness problem if one does not.
The control plane's placement loop runs every 500 ms throughout, so failovers happen without the test stepping them.

### Recording a history

The recorder writes one `Op` per operation: the client, the start time, the end time, and the action.
All clients read one monotonic clock, so "A ended before B started" means the same thing for every client.

An append ends in one of three outcomes:

| Outcome | Meaning | When the workload records it |
| --- | --- | --- |
| `ok` | Acknowledged | The broker answered, with the offset when it gave one |
| `fail` | Definitely not written | The broker refused with retry class `retry`, `retry_after` or `redirect` |
| `info` | Unknown | Anything else: a timeout, a lost connection, `outcome_unknown`, any idempotent producer error |

This is the split [Unknown outcomes and retries](../part7/unknown-outcomes.md) made on the client side.
Only a refusal whose retry class says the broker applied nothing is a definite failure.
An idempotent producer's error is always `info`, because an earlier send of the same batch may have landed.

A read records every `(offset, value)` pair it saw.
Reads use subscriptions, which may drop records by design, so a read with a hole in the middle is allowed.
What a read does hold has to agree with the final log.

When the duration is up, each client waits up to 15 seconds for the publishes it already sent to be answered, then stops.
Without that wait, an unknown append could land after the final read and look like a record no one wrote.
The final read starts at the list's first offset, and the campaign retries it until it reaches the tail.
The checker then requires it to have no holes, and reports a hole on a rule of its own, `incomplete-final-read`, rather than as lost writes.

### What the checker checks

`history::check` takes the history and returns a `Report` of violations.
Felix's history-checker doc numbers 22 rules.
These are the ones about lists:

| Rule | Broken when |
| --- | --- |
| 1 Lost write | An `ok` append is missing from its list's final read |
| 2 Duplicate | A value sits at two offsets |
| 3 Not a prefix | One offset holds two values, a read goes backwards, a read sees past the end of the final log, or an append acknowledged at one offset is found at another |
| 4 Real-time order | A was acknowledged before B started, both landed, and A sits after B |
| 5 Phantom | A read sees a value no append wrote, or sees it before its append started |
| 6 Failed write visible | A read sees a value whose append was a definite `fail` |
| 21 One leader per generation | Two brokers opened one shard for writes at the same generation, as their logs say |
| 22 Offset reuse | One offset is held as two records by any two observations |

Rules 1 to 3 together say that no acknowledged write is lost, no record sits at two offsets, and no offset holds two records.
Rule 4 is order within a shard: one shard is one list, and its offsets are its order.
Felix gives a reader the offset of every record, so the checker never has to guess an order.
Most rules become lookups against the final read.

Rule 21 cannot be seen by a client.
The campaign reads it from the broker logs, where a broker logs `a majority took the fence; opening the shard for writes` with the shard and the generation.
On Raft the generation in that line is the member's term.
The campaign collects these lines only when it runs the election nemesis.

Rules 7 and 20 check cache keys as single registers: no get returns a value already overwritten, and some order of a key's operations explains every answer.
Rule 8 checks that no reader sees half of an atomic commit, and rules 9 to 11 check one live subscriber per list against the final log.
Rules 12 to 19 look for cycles of "must come before" edges between appends and reads, in the style of Jepsen's Elle checker.
The campaign does not run queues or consumer groups.

### How an unknown outcome is treated

An `info` append is neither promised nor refused.
The checker lets it be absent from the final read: rule 1 looks only at `ok` appends.
It also lets it land late, so an unknown append never counts as "acknowledged before" another in rule 4.
But if it did land, it has to obey every rule about what reads see.
It must sit at one offset only, and it cannot appear before its client sent it.

A `fail` append is held to the opposite rule.
It must never appear at all.
Plain clients are the only ones that ever record a `fail`, so they are what exercise rule 6.

### The durability guarantee, through one test

[Making it durable](../part2/making-it-durable.md) promised that an acknowledged `Quorum` record survives losing a minority of its copies.
`a_fault_campaign_keeps_quorum_histories_valid` is that promise as a test.

**The nemesis.** For 45 seconds it kills, pauses or partitions one broker at a time, most often a list's leader.
Killing the leader of a three-copy group leaves two copies, a majority.
They elect a new leader, and the clients follow it.

**The history.** Each client records its appends.
An append the old leader acknowledged was committed, so a majority held it before the client heard `ok`.
An append in flight when the leader died ends `info`.
A plain client's publish that a broker refused, with a retry class saying nothing was applied, ends `fail`.

**The check.** After the heal, the final read of each list is taken from its current leader.
Rule 1 looks up every `ok` value in it.
If the acknowledgement named an offset, rule 3 also checks the value is at that offset.

The test then refuses to pass vacuously.
It requires at least 50 acknowledged appends, at least 40 appends acknowledged at a known offset and at least half of the acknowledged ones, at least 10 acknowledged cache puts and 10 answered gets, and at least one fault injected and healed.
A campaign in which nothing happened proves nothing, however valid.

None of its faults cuts power, so this test is about losing a process.
Losing power is a separate test, `a_power_loss_or_a_control_plane_crash_loses_nothing_acknowledged`.
It runs with brokers that fsync on commit and acknowledge only after the flush.

## Try it

This lab does not use the cluster from [Running the labs](../introduction.md#running-the-labs), and it does not use `felixctl`.
The campaign is a cargo test, and it starts a three-broker cluster of its own.
Run these steps from a felix checkout at {{felix_ref}}, with its Rust toolchain, and set `CHECKOUT` to the checkout's path.
The first test build takes a few minutes.

The harness runs the `felix-broker` it finds beside the test binary, and the fault seams are in a broker built with the `fault-injection` feature.
This is the trap from earlier in the chapter, so build that broker first:

```sh
{{#include ../../labs/9.2-check-a-history/steps.sh:build-broker}}
```

You should see something like:

```text
{{#include ../../labs/9.2-check-a-history/sample/build-broker.txt}}
```

Now run the campaign from earlier in the chapter.
It takes about a minute: 45 seconds of faults, then the final read and the check.
`--nocapture` lets the test print the history's summary and the checker's verdict.

```sh
{{#include ../../labs/9.2-check-a-history/steps.sh:campaign}}
```

You should see something like:

```text
{{#include ../../labs/9.2-check-a-history/sample/campaign.txt}}
```

Read the first line.
The seed is the fixed per-pull-request seed, so you can replay the same fault schedule with the `FELIX_HISTORY_SEED` it names.
The summary line is the history.
It counts appends by outcome, as the table in "Recording a history" lists them: here most were `ok`, one was a definite `fail`, and a handful were `info`.
Your counts will differ, because the interleaving depends on the scheduler.
It also counts the reads, the cache operations and the fault events the nemesis injected and healed.
A leader that is killed or paused while clients publish is why some appends end `unknown`.

Then `history is valid` is the checker's verdict.
Every `ok` append was in the final read of its list, which is rule 1, and the rules after it held too.
The test would also have failed had fewer than 50 appends been acknowledged or no fault been healed, so a valid history here is not an empty one.

A pass shows only that nothing broke.
To see the checker say that something did, run its own test for rule 1.
It builds a history by hand in which one acknowledged append is missing from the final read:

```sh
{{#include ../../labs/9.2-check-a-history/steps.sh:lost-write}}
```

You should see something like:

```text
{{#include ../../labs/9.2-check-a-history/sample/lost-write.txt}}
```

The test passes because the checker reports a lost write and no other rule, which is what it asserts.
It needs no cluster, so it runs in a second.

So the campaign did what the chapter describes.
Clients recorded every operation while faults hit the brokers, the faults were healed, and a read of each list from its leader was the standard the history was held to.
An append that was acknowledged and then lost is the one thing that read cannot hide.

## The code

### Finding the broker

<!-- expect-end: } -->
<!-- expect: pub fn built_binary(name: &str) -> Result<PathBuf> { -->
```rust
{{#include ../../../felix-src/crates/testing/felix-cluster/src/node/spawn.rs:216:228}}
```

Listing: The harness finds a broker by walking up from the test binary, and runs the first one it finds.

What to notice:

- Nothing here runs cargo or checks the binary's age. A broker built before your change is a valid answer.
- The comment above it gives the reason: the harness often runs inside a cargo invocation, and a nested one would deadlock on the build lock.
- The search stops at the target root, marked by `CACHEDIR.TAG`.

### Sorting an outcome

<!-- expect-end: } -->
<!-- expect: fn classify(err: &anyhow::Error) -> AppendOutcome { -->
```rust
{{#include ../../../felix-src/crates/testing/felix-cluster/src/history/workload.rs:826:838}}
```

Listing: A failed plain publish is a definite failure only when the broker's own retry class says nothing was applied.

What to notice:

- The default arm is `Info`. A history that marks too much as `fail` would report a landed write as rule 6, a bug in the broker that is really a bug in the recorder.
- A timeout never reaches this function. The caller records `Info` for it directly, because a publish dropped after it reached the writer still runs.

### Rule 1

<!-- expect-end: } -->
<!-- expect: fn acknowledged_appends_survive( -->
```rust
{{#include ../../../felix-src/crates/testing/felix-cluster/src/history/checker.rs:579:626}}
```

Listing: Rule 1 checks every acknowledged append against the final read, and its offset if the broker named one.

What to notice:

- The `let ... else` takes only `AppendOutcome::Ok`. That one pattern is the whole of "an unknown outcome may be absent".
- A lost write is reported with the read that last saw it, if any (`op #430 had read it at offset 97`). That separates "never stored" from "stored and later lost".
- The caller runs this only for `Quorum` lists whose final read was taken. A `Leader` list may lose an acknowledged suffix in a failover, so rule 1 does not apply to it.

## What goes wrong if you get this wrong

**Trusting a test that never ran your code.**
Felix's advice for concurrency and durability fixes is to revert the fix and watch the new test fail.
With this harness that means rebuilding the broker between the two runs, or the test is still running the fix.

**Treating every error as a failure.**
If the recorder marked a timeout `fail`, rule 6 would fire whenever the write landed anyway.
The run would blame the broker for correct behaviour.

**Treating every error as a write.**
If the checker held `info` appends to rule 1, any append lost in flight would be a violation.
The run would fail on every leader kill, and a run that always fails hides the real failures.
The exercise below does exactly this.

## Proving it

The checker's own tests build histories by hand, one violation per rule, and generate valid ones that must pass.
They need no cluster:

```sh
cargo test -p felix-cluster --lib history::checker::
```

`an_acknowledged_append_missing_from_the_final_read_is_lost` checks rule 1 is reported, and no other rule.
`a_concurrent_history_with_unknown_outcomes_is_valid` mixes overlapping appends, an unknown append that landed, one that did not, a refused one, and a read with a hole, and must pass.
`random_linearizable_histories_are_valid` generates 200 histories from a correct log, with unknown appends that land late or never, and every one must pass.
`breaking_a_valid_history_is_caught` loses, duplicates or fails one acknowledged value in such a history, and the checker must notice.

The campaign itself runs against real brokers, so build the broker first:

```sh
cargo build -p felix-broker-service --bin felix-broker --features fault-injection
cargo test -p felix-cluster --test history a_fault_campaign_keeps_quorum_histories_valid -- --nocapture
```

**Try breaking it.**
In `acknowledged_appends_survive` in `crates/testing/felix-cluster/src/history/checker.rs`, make rule 1 hold unknown appends too.
Bind the whole `outcome` in the `let ... else`, and add:

```rust,broken
let offset = match outcome {
    AppendOutcome::Ok { offset } => offset,
    AppendOutcome::Info => &None,
    AppendOutcome::Fail => continue,
};
```

Before you run the checker's tests, predict which ones fail: the ones about lost writes, or the ones about valid histories?
Run them.
The tests that build violations still pass, because a real loss is still caught.
The tests that must accept valid histories fail.
`a_concurrent_history_with_unknown_outcomes_is_valid` and `random_linearizable_histories_are_valid` print `a valid history was rejected:` followed by `1 lost-write` lines.
In the Elle tests, `random_correct_histories_have_no_cycle` and `an_unknown_append_may_be_absent_and_may_land_late` fail for the same reason: an unknown append that never landed is now a lost write.
Revert the change when you are done.

**What an operator would see.** Nothing in production, because the checker only runs in tests. A developer would see fault campaigns fail with `1 lost-write` findings for appends that ended `info`, with no broker change to explain them.

## Operating notes

### Reading a failure report

A failing run prints the seed, a summary line, each violation, and the fault timeline.
The history-checker doc shows one:

```text
seed 1234: the history broke the rules; rerun with FELIX_HISTORY_SEED=1234
1 violation(s): 1 lost-write x1
  [1 lost-write] history-2: op #412 client 0 append 377 to history-2 -> ok [20113.4ms..20131.9ms] was acknowledged but the final read (offsets 1..=164) does not have it; op #430 had read it at offset 97
fault timeline:
  18002.1ms start pause broker-2
  22950.7ms healed pause broker-2
```

Each violation names its rule, its list, the operations by index into the history, and their spans in milliseconds since the run began.
At most 25 are printed in full, and the rest are counted, because one bug tends to cause many findings of the same kind.
Then comes a dump of the cluster's state, taken while it is still up: each broker, and each shard's leader, replicas, generation and last replica report.

Put the spans next to the timeline.
Here op #412 was acknowledged at about 20.1 s, while broker-2 was paused, and a read saw it at offset 97 before it vanished.
Felix's advice: a loss whose acknowledgement arrived just before a leader was paused or partitioned points at the acknowledgement path, and a duplicate from an idempotent client points at sequence handling across a change of leader.

### Reproducing it

`FELIX_HISTORY_SEED` fixes the fault schedule and each client's choice of operation and list.
It does not fix the interleaving, which depends on the scheduler and the brokers.
A failing seed makes the failure likely to recur, not certain, so run it a few times.
A nightly failure is replayed with its seed, its nemesis and its duration, all three of which the workflow prints in the job summary:

```sh
FELIX_HISTORY_SEED=<seed> FELIX_HISTORY_NEMESIS=<nemesis> FELIX_HISTORY_DURATION_SECS=1200 \
    cargo test -p felix-cluster --test history -- --nocapture --include-ignored
```

Setting `FELIX_HISTORY_DURATION_SECS` is also what switches the main campaign from the per-pull-request faults to every fault family.

### Which jobs gate a merge

The required check on a pull request is `CI ok` in `ci.yml`.
It fails if any job it depends on failed or was cancelled.
Among them is `Cluster tests`, one job per suite: `routing`, `failures`, `history` and the rest.
Each job builds the broker with `fault-injection` before it runs a suite, so CI never meets the prebuilt-binary trap.
CI multiplies the harness's waits by `FELIX_TEST_TIMEOUT_SCALE`, set to `3`, because a shared runner is slower than a developer's machine.

So every campaign in `tests/history/` runs on every ready pull request whose changes can affect the cluster tests, and the main campaign uses the fixed seed `0x5eed_0001`.
The long runs do not gate a merge.
`history.yml` runs every night at 03:17 UTC: one job each for the `all`, `adversarial` and `metadata` nemeses, 1,200 seconds each, with a random seed per job.
A failed job uploads its output and the broker logs.

## Further reading

- [The history checker](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/history-checker.md): every rule, the compound and election nemeses, and how to read a violation. Parts of this page are out of date at this release.
- [The local cluster harness](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/cluster-harness.md): what is real and what is not, the fault API, and running the tests.
- [`tests/history/main.rs`](https://github.com/GetFelix/felix/blob/{{felix_ref}}/crates/testing/felix-cluster/tests/history/main.rs): every campaign test and what it requires before it passes.

## What comes next

This chapter used faults as tools, and treated each as a call the harness makes.
[Fault injection](fault-injection.md) looks at the faults themselves: what each one does to a broker, where it enters the code, and which builds can be told to fail.
