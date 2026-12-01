# Reading safely

> How far may a broker read, and how does it know its answer is not stale?

*Terms used here:* [Raft](../appendices/glossary.md#raft), [committed](../appendices/glossary.md#committed), [term](../appendices/glossary.md#term), [leader](../appendices/glossary.md#leader), [follower](../appendices/glossary.md#follower), [member](../appendices/glossary.md#member), [lease](../appendices/glossary.md#lease), [head trim](../appendices/glossary.md#head-trim), [floor](../appendices/glossary.md#floor), [redirect](../appendices/glossary.md#redirect), [fleet feature](../appendices/glossary.md#fleet-feature), [finalize](../appendices/glossary.md#finalize).

## The short answer

A broker reads a shard only up to what its own Raft member has applied.
An entry is applied only after it is committed, so no reader, on a leader or a follower, is ever handed a record a later leader could cut.

That bound says what is safe to read.
It does not say what is newest.
A leader that was replaced a moment ago still has a commit index, and it is out of date.
So a read that has to be current first gets a **read index**.
The leader asks a majority to confirm that it still leads, notes its commit index, and waits until it has applied that far.
A follower asks its leader for the same number, and waits until its own log has caught up to it.

## How it works

Two questions are easy to mix up.

- **How far may I read?** The answer is a position in this broker's log, and it has to be safe.
- **Is that far enough?** The answer depends on what the rest of the group has done, and it has to be fresh.

The first is the read bound.
The second is the read index.
Every reader has the first, and only some need the second.

### The read bound

A leader's log can hold entries that are not committed.
It wrote them and sent them, and a majority has not confirmed them yet.
If that leader is replaced, the new leader's first append can cut them from every log that holds them.
A reader that had been given one would hold a record that no longer exists.

So each member keeps a **read bound**: one past the last entry its state machine has applied.
Raft applies an entry only after it commits, so the bound can trail the group's commit index and can never pass it.
That holds on a follower as well as on a leader.
It is the same for every stream and every consistency setting.

Everything that reads a stream is held to it:

- Live delivery to subscribers, on every member.
- A resume from an offset, and each page of history read from the log.
- A Kafka fetch, and a consumer group's poll.
- A subscribe at `Latest`, which starts at the bound and not at the log's tail.

The bound has one refinement.
A conditional publish of several records is written as several entries, and readers must see all of them or none.
While such a batch is only partly applied, the bound stays at its first entry.

### Why the bound is not enough

Suppose broker A leads a shard, and is cut off from the others.
They elect broker B, and B commits a write and answers its client.
Broker A has heard none of this.
Its read bound is still where it was, and everything below it is committed and correct.

A client that asks A "what is this key's value?" would get an answer that was right a second ago.
Nothing A can find in its own log says otherwise.
The only way for A to learn that it was replaced is to ask the other members.

### The read index

A **read index** is the leader's commit index, taken at a moment when a majority has just confirmed that it still leads.
A reader that waits until it has applied that index sees every write committed before its read began.

Felix takes it from openraft, the Raft library, and adds two steps of its own.

```mermaid
sequenceDiagram
    participant R as Reader
    participant L as Leader's member
    participant F as Followers
    R->>L: which term is open?
    L-->>R: term 7
    R->>L: confirm a read begun in term 7
    L->>F: heartbeat, term 7
    F-->>L: a majority answers
    Note over L: still leading. Read index = the commit index,<br/>or past it, the newest write already answered
    L->>L: wait until that index is applied
    L->>L: is term 7 still open?
    L-->>R: confirmed
    R->>L: now take the value
```

<p class="figure-caption">A confirmed read. The reader takes its value last, after the member has applied everything the read could owe it.</p>

The steps, in order:

1. **Take the open term.** A term is open once its blank entry has committed, as [Terms, leases and fences](terms-leases-and-fences.md) covers. A new leader that read before that could miss what its predecessor committed.
2. **Ask a round.** The leader sends a heartbeat and waits for a majority to answer it in this term. A deposed leader cannot get that majority.
3. **Raise the index past answered writes.** [Making it durable](../part2/making-it-durable.md#when-the-publisher-is-answered) showed that a publisher can be answered before its record commits: on a written majority, or on the leader's lease. The leader remembers the newest entry it answered that way, and the read waits for it too.
4. **Wait for the apply, then check the term again.** The wait can outlast the term. A member deposed during it still applies the index, as a follower, so the term is checked once more at the end.
5. **Take the value.** Only now, from what this member has applied.

The term in step 1 is the one the read began in, not the one open when the round returns.
A broker deposed and elected again in between is open in a later term.
Its state could miss a record that the leader in between committed, so the read is refused.

A round does not use the leader's lease.
It asks for a fresh majority every time, so it rests on no clock.

### Which reads take a round

A round costs one exchange with a majority.
Felix pays it where a stale answer would be wrong, and not elsewhere.

| The read | On the leader | Why |
| --- | --- | --- |
| Live delivery to a subscriber | Nothing | It only ever moves forward along the bound |
| A subscribe at `Latest` | Nothing, then the term is checked once the subscriber is registered | A deposed leader ends its subscribers with its term |
| A resume from an offset or `Earliest`, a history page, a Kafka fetch below the tail | The lease if it holds, or else a round | It could start below a trim's floor. See below |
| A cache get, a counter read | A round, always | The answer is a value, and must be the newest |
| A consumer group's poll, a seek to `latest`, a describe | A round, always | A poll after a publish was answered must hand that record out |
| A read of a stream shard's keyed state | A round, always | The same as a cache get |

A cache read takes its round whatever consistency the cache was created with.

### Sharing rounds

A busy cache shard takes thousands of gets a second, and each cannot have a round of its own.

A group asks one round at a time.
A round confirms every read that arrived before it was asked.
A read that arrives while a round is out does not join it.
It waits for the next one, which is asked the moment the current one ends and serves everything that arrived in between.

```mermaid
sequenceDiagram
    participant A as read A
    participant B as reads B, C, D
    participant G as the group's rounds
    A->>G: arrives
    G->>G: round 1 asked
    B->>G: arrive during round 1
    G-->>A: round 1 answers A alone
    G->>G: round 2 asked
    G-->>B: round 2 answers B, C and D
```

<p class="figure-caption">Reads share rounds. A burst costs two rounds at most, however many reads are in it.</p>

The rule about a round already out is the important one.
That round's heartbeat was sent before the late read began.
A write answered between the heartbeat and the read would be missing from its answer.
Only a round asked after a read arrived can confirm it.

### When the round cannot complete

A read waits for its confirmation no longer than the longest election timeout, 2 seconds by default.

- **A majority does not answer.** One round waits about one lease, 1.5 seconds by default. The leader then asks for a heartbeat and a fresh round, which needs a majority of its own, until the bound. A heartbeat answered late does not end the read, and a leader cut off from every peer still refuses it.
- **Another member leads.** The read fails as a lost leadership.
- **The member stops, or the term closes during the wait.** The read fails the same way.

No answer from a majority is a timeout, and not a lost leadership.
It does not close the shard to writes, because nothing has said that another leader exists.

In every case the reader gets an error and never a value.
A stream read that fails this way is answered `not_ready`, which a client retries.

### Followers serve readers too

A subscription does not have to be on the shard's leader.
[Subscribing across brokers](../part7/subscribing-across-brokers.md) covered which broker a client ends up on.
This is what a follower may serve.

A follower delivers from its own log, up to its own read bound.
Its subscribers see only committed records, in the same order, at the same offsets.
They can trail the leader's subscribers by the time the follower takes to hear of a commit.

A follower serves readers only while it knows its leader.
A member cut off from its group may be reading a log the group has moved past.
So a member with no known leader refuses a new subscribe with `not_ready`, and ends the subscriptions it has.
Each is told `shard_moved` with no broker named, and its client subscribes again after the last record it received.

A leader that is deposed does the same to the subscribers of its term.
Records it had sent toward them but not seen committed may be replaced.

One case sends a reader to the leader.
A resume from an offset past the end of a follower's log is answered with a redirect, because the leader may hold records the follower has not received.

### A follower, and a trim it has not heard of

Following a log has one hazard that the read bound does not cover.

[Retention and trimming](../part3/retention-and-trimming.md) showed that a head trim is a log entry.
Once it commits, every member hides the records below its floor.
But a follower learns of a commit a little after its leader does.
For that moment the leader has answered the trim, and the follower's log does not hold it yet.
A reader that resumed on the follower from an old offset would be served records the leader had already said were gone.

So before a follower serves a read that could start below a floor, it passes a **read barrier**.
It sends its leader a `ReadIndex` message.
The leader runs the round described above and answers with the index.
The follower waits until it has applied that index, and only then reads.
Every trim answered before the read began is then in its log, with its floor in force.

```mermaid
flowchart TD
    R["a read that could start<br/>below a floor"] --> H{"this broker's member"}
    H -->|"follows a leader"| G{"raft_follower_read<br/>finalized?"}
    G -->|"no"| O["served by the leader:<br/>redirect, or not_ready"]
    G -->|"yes"| A["ask the leader for a read index,<br/>wait to apply it"]
    H -->|"leads, lease holds"| L["take its own commit index,<br/>wait to apply it"]
    H -->|"leads, no lease"| C["run a round,<br/>wait to apply it"]
    H -->|"knows no leader"| N["not_ready"]
    A --> S["serve the read"]
    L --> S
    C --> S
```

<p class="figure-caption">The read barrier in front of a resume, a history page or a fetch. Every branch that serves has first applied an index the group vouched for.</p>

A follower passes the barrier before a subscribe at `Latest` as well.
Its committed tail can sit below a floor it has not received, and the records in between would reach the subscriber live.

The leader needs the same care, for a different reason.
A leader cut off from a successor that trimmed has not heard of the trim either.
While its lease holds it may skip the round and use its own commit index.
The lease ends before any other member could have been elected, so no successor exists yet to have trimmed.
With no lease, the leader runs a round, and a deposed leader gets no majority and refuses the read.

The wait is bounded by the longest election timeout.
A follower that knows no leader, gets no answer, or does not apply the index in time refuses the read as retryable.
One more hold follows the barrier.
If the follower's log holds a trim that its commit has not yet passed, a read below that trim's floor is held for up to 5 seconds, then refused.

The `ReadIndex` message is one that an older build does not know.
So it waits for the fleet feature `raft_follower_read`.
Until that is finalized, a follower does not pass the barrier at all.
It answers these reads with a redirect to the leader when it knows one, and with `not_ready` otherwise.
A broker that runs alone has the feature from the start.

### What a consistency level promises a reader

`Quorum` and `Leader` are settings about when a writer is answered.
For a reader of a stream they change nothing: the read bound is the commit, on every member, at either level.

What differs is which answered writes can later be lost.
A `Quorum` write is answered once a majority holds it, so a reader will see it.
A `Leader` write answered on the leader's lease can be lost if that leader fails before the record commits.
A read that was waiting for that record is then refused, and never answered without it.

A read that takes a round sees every write that was answered before the read began, at either level.
That is the property the round exists for.

### Watches are not gets

A cache watch is served by any member that knows its leader, and takes no round.
It starts at that member's applied edge and follows the changes from there.
A follower that is behind can hand a watch a value older than one the client just read with a get.
The newer value is committed, and arrives as a change once the follower applies it.
[Caches and watches from a client](../part7/cache-and-watches.md#what-a-reader-can-rely-on) covers what an application may rely on.

## The code

### One round at a time

This is the loop that asks a group's rounds, in `crates/server/felix-replication/src/raft/read_rounds.rs`:

<!-- expect-end: current.send_replace(Some(answer)); -->
<!-- expect: let current = { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/read_rounds.rs:137:156}}
```

Listing: Each pass takes the reads that have arrived, asks one round, and answers them all.

What to notice:

- `pending` is the round not asked yet. Every read that arrives joins it. Taking it under the lock is what separates the reads this round may confirm from the ones that came too late.
- A read that arrives after the `take` finds no `pending` and starts a new one. It is answered by the next pass.
- When nothing is pending the task ends. An idle shard has no task asking rounds.
- A round that every reader gave up on is skipped, and one that never returns is dropped after `limit`. One stuck call cannot stop every later read.

### Confirming a read

This is the body of `Group::confirm_read`, in `crates/server/felix-replication/src/raft/group.rs`:

<!-- expect-end: Ok(()) -->
<!-- expect: let patience = Duration::from_millis(self.pace.timers.election_max); -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/group.rs:2310:2327}}
```

Listing: The read index, the wait for the apply, and the term checked once more.

What to notice:

- `deadline` is set before the round. The round and the apply share one budget, so a slow round leaves less time to apply.
- `applied_through(bound - 1, ...)` is the wait for this member's own state machine. The value the reader takes afterwards comes from that state.
- The last check is `open_term`, and not "am I still the leader". A leader that is handing its shard to another broker closes the term first, and a read must not be confirmed across that.

`confirmed_index`, a few functions down, is where the index comes from:

<!-- expect-end: } -->
<!-- expect: async fn confirmed_index(&self, term: u64) -> Result<u64, CommitError> { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/group.rs:2441:2444}}
```

Listing: The read index, raised past any write this leader already answered.

`read_index` is the round.
`answered_end` is one past the newest write of this term that a publisher was told was taken before it committed.
The larger of the two is what the reader waits for.
The same function answers a follower's `ReadIndex` message, so a follower waits for exactly what the leader would.

### The barrier in front of a stream read

This is the body of `before_read`, in `services/felix-broker-service/src/shards/raft.rs`.
The broker calls it before a read that could start below a floor:

<!-- expect-end: self.read_barrier(&key, stream, shard).await.map(|()| None) -->
<!-- expect: let key = stream_key(tenant_id, namespace, stream, shard); -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/shards/raft.rs:2406:2419}}
```

Listing: A follower waits for its fleet, a leader's tail read goes through, and everything else passes the barrier.

What to notice:

- A shard with no member here returns at once. There is nothing to read, and the caller redirects.
- `OnLeader` is the answer before `raft_follower_read` is finalized. The subscribe handler turns it into a redirect.
- A leader's tail subscribe returns its term and takes no round. The caller checks that term again once the subscriber is registered, and drops the subscriber if the broker was deposed in between.

## What goes wrong if you get this wrong

**Serving past the commit.**
A subscriber is handed offset 41 from a leader's uncommitted tail.
The leader is replaced, and the new leader writes a different record at 41.
The subscriber holds a record no log has, and a reader that resumes from the log sees another.

**Answering a get from a deposed leader.**
Without the round, broker A in the example above answers with the old value.
The client had already been told by broker B that its write was stored.
It reads its own write back and does not find it.

**Stopping at the commit index.**
On a relaxed broker a `Quorum` publish is answered once a majority has written it, before it commits.
A read bounded by the commit index alone would run a perfect round and still miss that record.
The client was told the write was taken, and a read that began afterwards does not show it.
The exercise below makes this change.

**Letting a late read join a round already out.**
The round's heartbeat left before the read began.
A write answered in between is not covered, and the read is confirmed without it.
Batching reads invites exactly this, and it is why a late read waits for the next round.

**A follower that reads without asking.**
The leader answers a trim to offset 100.
A subscriber resumes on a follower at offset 40, and the follower has not applied the trim.
It serves 40 to 99, which the leader has already said are gone.
Two brokers have given different answers about the same range of one log.

## Proving it

The sharing rule has unit tests of its own, with rounds the test answers by hand:

```sh
cargo test -p felix-replication --features raft --lib raft::read_rounds::
```

`a_read_that_arrives_during_a_round_waits_for_the_next_one` gives each round its own number as its answer.
A read that arrives during round 1 must be answered 2.
`reads_that_arrive_during_one_round_share_the_next` sends 64 reads during one round, and checks that they cost one more round and not 64.

The rest are tested on small Raft groups that run inside one process:

```sh
cargo test -p felix-replication --features raft --lib raft::tests::read::
cargo test -p felix-replication --features raft --lib raft::tests::deliver::a_read_
```

`a_read_with_no_majority_fails_at_its_bound` cuts the leader off and checks that the read is refused in time.
`a_read_confirmed_after_a_majority_answer_sees_the_write_or_is_refused` holds the followers' flushes, so that a publish is answered on a written majority and cannot commit.
A read confirmed then must either fail or show the record.

The follower's barrier is tested in the broker service, in `services/felix-broker-service/src/shards/raft/tests/trim.rs`.
`a_follower_without_the_trim_is_not_read_below_it_after_the_answer` is the hazard from this chapter, and `a_follower_leaves_offset_reads_to_the_leader_until_raft_follower_read` is the fleet feature's gate.

**Try breaking it.**
In `confirmed_index`, leave the read index where the round put it:

```rust,broken
Ok(bound)
```

Before you run it, predict which kind of publish a read will now miss.

Run the last command again.
Two tests fail.
`a_read_confirmed_after_a_majority_answer_sees_the_write_or_is_refused` reports a read that was confirmed while the record was still unapplied:

```text
a read confirmed below an answered write: Ok(()), bound 3
```

The offset in the message varies.
`a_read_is_refused_if_the_shard_closes_while_it_waits_for_the_apply` fails earlier, with `the read did not wait for the apply`.
The round itself was correct both times: a majority confirmed the leader, and the commit index was right.
The record was above it, already answered to its publisher.
Revert the change when you are done.

**What an operator would see.** Nothing on the broker. On brokers that do not fsync on commit, a client would now and then publish a record, be told it was taken, and then find a consumer group's poll or a state read that did not include it.

Felix also checks these rules in TLA+.
`docs/formal/FelixRaftReads.tla` states the property `NoStaleRead`: every write acknowledged before a read began is in its answer.
It has a twin for each step this chapter described.
`FelixRaftReadsNoRound` skips the majority, `FelixRaftReadsNoBlankBarrier` reads before the term has opened, and `FelixRaftReadsSkipsAnswered` is the exercise above.
The model checker finds a stale read in each.
`docs/formal/FelixHeadTrim.tla` does the same for the barrier, with `FelixHeadTrimFollowerNoReadIndex`, `FelixHeadTrimLeaderNoReadIndex` and `FelixHeadTrimTailNoReadIndex`.
*TLA+ models*, in Part 9, explains what such a model checks.

## Operating notes

Felix's production advice on this chapter's topics, kept here so it does not interrupt the explanation.

### Finalize `raft_follower_read` after an upgrade

<div class="in-production">

**In production:** once every broker runs a release that has it, finalize `raft_follower_read`. A new cluster starts with it finalized. See [Upgrades](https://docs.getfelix.dev/deployment/upgrades/#raft_follower_read).

**Why:** Until it is finalized, a follower sends every resume from an offset to the shard's leader, so the leader serves all of a shard's catch-up reads. Afterwards a follower serves them itself, once it has applied a read index its leader gave it.

</div>

## Further reading

- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Reads", "Head trims" and "Subscribing": the read bound, the round, the barrier and what each kind of subscribe waits for.
- [Formal models](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/formal/README.md): `FelixRaftReads` and `FelixHeadTrim`, with what each configuration checks.
- [Upgrades](https://docs.getfelix.dev/deployment/upgrades/#raft_follower_read): the fleet feature a follower's reads wait for.
- [Semantics](https://docs.getfelix.dev/architecture/semantics/): what a reader is promised at each consistency level.

## What comes next

A follower can serve a reader only as far as its own log goes.
[Snapshots and catching up](snapshots-and-catching-up.md) covers a member whose log is far behind, or starts above what it needs: how the leader brings it up to date without the entries it has already dropped.
