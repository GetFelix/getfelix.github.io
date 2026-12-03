# Terms, leases and fences

> How does Felix make sure two brokers never both accept writes for a shard?

*Terms used here:* [Raft](../appendices/glossary.md#raft), [term](../appendices/glossary.md#term), [leader](../appendices/glossary.md#leader), [follower](../appendices/glossary.md#follower), [committed](../appendices/glossary.md#committed), [generation-start record](../appendices/glossary.md#generation-start-record), [lease](../appendices/glossary.md#lease), [leader consistency](../appendices/glossary.md#leader-consistency), [quorum consistency](../appendices/glossary.md#quorum-consistency), [gap](../appendices/glossary.md#gap), [unknown outcome](../appendices/glossary.md#unknown-outcome).

## The short answer

Felix cannot stop two brokers from believing they lead a shard at the same moment.
What we can do is make sure only one of them can get a write committed, and that the other finds out before it promises anything.

We use three things for that.
A **term** has one leader, and a write is appended only in the term it was accepted for.
A **write fence** in the broker opens when a term's first entry commits, and closes the moment the broker's Raft member stops leading that term.
A **lease** covers the times a leader answers before a majority has confirmed anything, such as a `Leader`-consistency acknowledgement.
We keep it shorter than the time a follower waits before it will vote for anyone else.

## How it works

[The kind of system Felix is](../part1/distributed-systems-primer.md#raft-agreeing-on-the-order) gave each of these a paragraph.
This chapter gives the full version for writes, and [Reading safely](reading-safely.md), the next chapter, does the same for reads.

### An election

When a shard's leader dies, another copy has to take over, but only once the others have given up on it.
Each copy of a shard is a member of the shard's Raft group, and a member is a follower until it stops hearing a leader.
A follower stands for election only after two waits have both run out.
The first is the 2 seconds it promised its leader after that leader's last message.
The second is its own election timeout, a random time between 1 and 2 seconds.
So in a busy group a dead leader is noticed in 3 to 4 seconds.
Because part of that wait is random, the followers spread out, and usually one of them stands alone and wins.
A group with nothing to write slows its heartbeats down and waits longer, which [Thousands of groups per broker](thousands-of-groups.md) covers.

A member that has been cut off could do damage on its way back.
If it had raised its term while it could reach nobody, it would return with a higher term and depose a healthy leader for nothing.
So a member that stands does not raise its term straight away.
It first asks the others whether they would vote for it, in a round called a **pre-vote**, and raises its term only if a majority says yes.
The cut-off member therefore keeps its term, and when it is heard again it follows the leader that is there.

A member that still counts on its leader refuses a pre-vote.
One that would grant it applies Raft's election rule, which says the candidate's log must be at least as complete as the voter's own.
The voter compares everything its log has written, fsynced or not, as [Making it durable](../part2/making-it-durable.md) explained.

```mermaid
sequenceDiagram
    participant A as Broker A, leader of term 7
    participant B as Broker B
    participant C as Broker C
    Note over A: stops answering
    Note over B: hears nothing for 2 s, then its own 1 to 2 s
    B->>C: pre-vote: would you vote for me in term 8?
    C-->>B: yes: your log is as complete as mine
    B->>C: vote for me, term 8
    C-->>B: granted
    B->>C: blank entry, term 8
    C-->>B: written
    Note over B: the blank entry is committed. Term 8 is open
```

<p class="figure-caption">An election in a group of three. Broker B leads term 8 from its vote, and serves it only from the last line.</p>

### Opening a term

Winning the vote makes a member the leader of its term, but it does not make it safe to serve.

The election rule means the new leader holds every committed record.
What it doesn't yet know is which of its records are committed, because its log may end in entries the old leader wrote and never got to a majority.
Raft commits an older term's entries only together with an entry of the current term.
So the leader's first act is to append a blank entry in its own term, which Felix stores as a generation-start record.
When that entry commits, everything below it is committed too, and the leader's commit index is current.

We call that moment **opening** the term.
Something has to notice it, so each member has one small task, the **role watcher**, that watches the member's role and its vote.
It tells the broker "opened, term 8" when the member leads term 8 and the last entry it applied has term 8.
The blank entry is the first entry of a term, so by then it is committed.

The broker has one more thing to do before it serves the term.
A record committed below the point where the stream starts, and delivered after it, would reach a resuming reader twice.
So the broker first brings the stream to the committed tail of the log, which makes its next offset and its replay ring start where the log ends.
Only then does it mark the term open.

This is "the term this broker opened", the phrase [A publish arrives](../part2/a-publish-arrives.md#5-routing) relied on.
A broker serves a publish itself only when it has an open term for the shard.
Any other member forwards the publish, or says it is not ready.

### The write fence

Winning and losing terms happens inside the Raft group, yet it is the broker that takes publishes, so it needs its own record of which shards it may write, and at which term.
That record is the **write fence**.
In the code it is a map from shard to the term this broker leads, with a flag for whether that term is open.
The Raft engine opens and closes it through two calls, `opened` and `deposed`.
A shard with no open term in the map takes no write here.

The role watcher closes the fence, once, for a term it opened, when any of these happens:

| What happened | How the watcher sees it |
| --- | --- |
| Another member won a higher term | The member's vote names a higher term, or its role is no longer leader |
| A leadership transfer is starting | The engine closes the term before it asks for the transfer |
| The group stopped, as it does on a storage error | The member's core is no longer running |

You won't find a lapsed lease in the table.
A leader whose lease has run out is still the leader until Raft says otherwise, so its shard stays open.
The lease decides when a `Leader` write is answered, and when a leader may skip a read's round.
It closes nothing.

Closing the fence leaves a question about the subscribers that term had on this broker.
A batch the old term was still holding may settle as a gap, which a live subscriber would see as a drop.
So the broker ends those subscribers with a "shard moved" message, and the client follows the shard to its next leader and resumes from the log.

### A write lands only in its own term

The fence is checked when a publish is routed, but the proposal happens a moment later, from the shard's lane.
In between, the broker can be deposed and even elected again.
That is why the term travels with the batch and is checked twice more.

```mermaid
flowchart TD
    R["publish routed at term 7"] --> F{"fence: is term 7<br/>still open here?"}
    F -->|"no"| X1["refused: not leading.<br/>Nothing written, retry"]
    F -->|"yes"| P["proposed, naming term 7"]
    P --> O{"openraft: does this member<br/>lead term 7 right now?"}
    O -->|"no"| X2["refused whole.<br/>Nothing appended"]
    O -->|"yes"| W["appended at the next offsets"]
    W --> C{"what commits at<br/>those offsets?"}
    C -->|"the entries of term 7"| A["committed: acknowledged<br/>and delivered"]
    C -->|"another term's entries,<br/>or the term is lost first"| G["unknown outcome,<br/>and a gap on this broker"]
```

<p class="figure-caption">The three places a term is checked. The first two refuse before anything is written. The third decides a write that was.</p>

The second check is openraft's own.
The broker hands the batch to openraft with the term it expects, and openraft compares that with the term it leads in the same step that appends the entries.
So no election can fall between the check and the append.
A batch whose term is not the one led is refused whole, with nothing appended.

Even an appended batch can still lose.
If its leader is replaced before a majority holds it, the next leader's first append cuts it from every log, and puts its own entries at those offsets.
So it isn't enough for a publisher's wait to end when "something" commits at its offset.
The third check, at the commit, ends the wait as committed only if the entry there has the term the batch was written in.
Any other term there, or the role watcher saying the term is lost, ends it as an unknown outcome.

This is the group's side of the gap in [Claiming a place in line](../part2/claiming-a-place-in-line.md#what-happens-to-a-publish-that-gives-up).
The broker cannot deliver such a batch from memory, because a later leader may have replaced it, and the broker cannot skip it silently either, because it may yet commit.
Delivery waits for the commit in every case, so a deposed leader's uncommitted entries reach no subscriber.

### The lease

A `Leader` write is answered by the leader from its own log, before any follower has confirmed the entry.
If another member had been elected in the meantime, that answer could not be trusted, so the leader must know that no other member can have been elected yet.
The **lease** is how it knows.

A `Quorum` write needs no clock.
It is answered from the commit, or from a majority's own reports, and either way other members have spoken, in this leader's term, about this write.

A follower that takes a message from its leader promises not to vote for anyone else for 2 seconds.
The lease is the leader's side of that promise.
It counts from the moment the leader handed off the newest message that a majority has since answered.
For `FELIX_SHARD_RAFT_LEASE_MS` after that moment, 1500 by default, a majority is still inside its promise, and no election can succeed.

The two sides time this on different machines, and the lease has to end before the promise does even if their clocks run at different rates.
A broker refuses to start unless `lease * (1 + p) / (1 - p)` is at most the 2 seconds, where `p` is the most two clocks may differ in rate, 10%.
With those figures the longest lease a broker accepts is 1636 ms.
Both sides measure a length of time on a monotonic clock and never compare a time of day with each other's, so clocks that disagree about the hour do no harm.

Something can end the lease while a batch is being written, so the check runs after the batch is on the leader's log, not before, and anything that ended the lease during the write counts.
It passes only when all of these hold:

1. The broker was not suspended less than one lease ago.
2. This member leads the term the batch was written in, and is a voter in its own group.
3. A majority answered a message handed off less than one lease ago.
4. The member has not given that term up.

A group with one voter passes the third without an answer, because nobody else can be elected.
If you set the lease to `0`, the local answer is off for every group, that one included.

When the check fails, nothing is refused.
The publisher is answered where a `Quorum` publisher on the same stream would be, and the next commit renews the lease.
A `Leader` write therefore never waits longer than a `Quorum` one.

One kind of read uses the lease too: a read that could start below a head trim's floor skips its round while the lease holds, as [Reading safely](reading-safely.md) covers.

**Giving a term up.**
The leader's role reaches the check through a channel, a moment after it changes.
In that moment a leader that has just stepped down would still pass.
To close that window, each member keeps one number in memory, the highest term it has given up, and the check refuses every term at or below it.
The number is raised where the messages pass, before openraft sees them.
That happens when an append or a snapshot names a higher term, when an answer names a higher vote, when this member grants a vote, and when a transfer away from it starts.
A pre-vote raises nothing, so a candidate nobody follows does not cost a healthy leader its lease.

A restart loses that number, and a follower's promise with it.
So a restarted member that may have promised a leader before it stopped grants no vote for one election timeout.

**A suspended machine.**
A monotonic clock stops while a machine is suspended.
After it wakes, the last majority answer looks as fresh as it did before, while the followers, which kept running, may have elected someone else.
So the check also reads Linux's boot-time clock, which keeps counting through a suspend.
If the two clocks have moved apart by more than 10 ms, the broker was suspended, and the check refuses for one whole lease.
Only Linux has such a clock, so on other systems a suspend is not seen.

That catches a suspend of the machine the broker's kernel runs on.
A hypervisor pausing the virtual machine under that kernel gets past it, because both of the guest's clocks stop together, and to the broker no time has passed.
The room for error is what the inequality leaves between the end of the lease and the end of the promise: 0.15 to 0.5 seconds.
A leader paused for longer than that can acknowledge `Leader` writes that a new leader's log will replace.
No rule in the code covers this, so Felix states it as an assumption.
It is why we advise a lease of `0` on hosts that can be paused, as [The kind of system Felix is](../part1/distributed-systems-primer.md#leases-acting-without-asking) explains.

### A leader cut off from its majority

Raft does not make a leader step down because nobody answers it, so a leader cut off from its followers stays leader of its term until it hears of a higher one.
What it can do shrinks, though, in a fixed order.

| Time since a majority last answered | What stops |
| --- | --- |
| 1.5 s, the lease | `Leader` writes are no longer answered from the leader's log. They wait for a commit that cannot come |
| About 2 s | openraft takes no new write. The shard's lane asks for a heartbeat first and waits for a majority to answer it. When none does, the batch is refused whole, with nothing appended, and the client may retry |
| The publish timeout, 5 s by default | A publisher still waiting on an entry it did append is told the outcome is unknown |
| 6 s | The member ends its subscribers and refuses new ones as not ready |

Meanwhile the other members have elected a leader in a higher term, 3 to 4 seconds in.
The old leader's fence stays open until it hears of that leader.
That is safe, because every row of the table needs a majority's answer that the old leader no longer gets, and nothing it appends in that time can commit.

When the network heals, the first message from the new leader names the higher term.
The old leader gives up its lease before openraft even sees the message, becomes a follower, and the role watcher closes the fence.
The new leader's append then cuts the old leader's uncommitted entries from its log.

## Try it

Start a three-broker cluster with three copies of `orders`, and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows, but start it with `felix-cluster up --nodes 3 --replication-factor 3`.
You will stop one broker, so the steps below need `jq` and `lsof`.

Ask the brokers who leads `orders`:

```sh
{{#include ../../labs/5.4-kill-a-leader/steps.sh:leader}}
```

You should see something like:

```text
{{#include ../../labs/5.4-kill-a-leader/sample/leader.txt}}
```

Your leader may be another broker.
This table comes from the brokers, not from the control plane, and its `GENERATION` column is the shard's term.
Ignore `STATE`, which reads `assigning` on a fresh cluster.
Note the leader and the term.

Publish two records, so the shard has a log to protect:

```sh
{{#include ../../labs/5.4-kill-a-leader/steps.sh:publish-before}}
```

You should see something like:

```text
{{#include ../../labs/5.4-kill-a-leader/sample/publish-before.txt}}
```

Now stop the leader.
This script finds the leader's process by its client port and sends it `SIGSTOP`, which leaves the process in memory, with its sockets open, but answering nothing.
That is the first line of the election diagram above.
The script also writes `stopped.txt`, so that a later step can find the broker again.

```sh
{{#include ../../labs/5.4-kill-a-leader/steps.sh:stop}}
```

You should see something like:

```text
{{#include ../../labs/5.4-kill-a-leader/sample/stop.txt}}
```

Publish again.
Nothing may take the write until the other two members have waited out the old leader and elected a new one, so expect a pause of several seconds.
The first attempt may fail, because `felixctl` sent it to a broker that forwarded it to the stopped leader.
That is the forward from earlier in the chapter, and the old leader never answered it.
The loop retries until a publish succeeds.
After a failure like this the outcome of the attempt is unknown, so a retry can write a record twice.
Here that does no harm.

```sh
{{#include ../../labs/5.4-kill-a-leader/steps.sh:publish-during}}
```

You should see something like:

```text
{{#include ../../labs/5.4-kill-a-leader/sample/publish-during.txt}}
```

Publishing carried on.
Ask who leads now:

```sh
{{#include ../../labs/5.4-kill-a-leader/steps.sh:new-leader}}
```

You should see something like:

```text
{{#include ../../labs/5.4-kill-a-leader/sample/new-leader.txt}}
```

The leader is a different broker, and the term is higher.
Your term may differ from the sample, as it depends on how many elections the cluster has had, but it rose.

Now resume the old leader.
It wakes believing it still leads its old term.

```sh
{{#include ../../labs/5.4-kill-a-leader/steps.sh:resume}}
```

You should see something like:

```text
{{#include ../../labs/5.4-kill-a-leader/sample/resume.txt}}
```

The last step reads that broker's own log, and removes `stopped.txt`:

```sh
{{#include ../../labs/5.4-kill-a-leader/steps.sh:rejoin}}
```

You should see something like:

```text
{{#include ../../labs/5.4-kill-a-leader/sample/rejoin.txt}}
```

The first message from the new leader named a higher term.
So the old leader gave its term up and became a follower, as in the last paragraphs of the section on a leader cut off from its majority.
Your broker numbers and terms may differ.
About six seconds after the broker returns, placement hands leadership back to the broker it prefers, so run `felixctl topology orders` again to see the old leader lead in a term higher than 3.
That is a new term, not the old one returning.
The hand-over is the mechanism of [Handing leadership over](leadership-membership-and-moves.md#handing-leadership-over).

Each term had one leader, and the new term began only when a majority had voted for it.
The stopped broker could not have got a write committed in that time, because no majority answered it, and it learned of term 3 from the first message that reached it.
You saw the term rise and the leader change, which is what the fence and the term check rest on.

## The code

### Opening and closing

This is the start of `Leadership::observe`, in `crates/server/felix-replication/src/raft/lead.rs`.
The role watcher calls it with the term openraft says this member leads, and the term of the last entry applied:

<!-- expect-end: } -->
<!-- expect: let was = self.lead(); -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/lead.rs:104:112}}
```

Listing: The role watcher closes a term it opened, the moment this member stops leading it.

What to notice:

- `was.void` is a term a transfer started in. Filtering it out of `term` is what keeps that term closed for the rest of its life.
- `deposed` is called only when a term that was open is no longer the one led. A term that never opened closes nothing.
- The opening rule comes just after these lines: `committed == Some(term)`. An applied entry of this term means the blank entry is committed, and only then is `host.opened` called.
- Nothing here reads the lease. A lapsed lease cannot close a shard.

### The fence at the door

This is the first check in `StreamEngine::publish_to_raft`, in `services/felix-broker-service/src/shards/engine.rs`:

<!-- expect-end: } -->
<!-- expect: // A term is served only once its stream is at the committed -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/shards/engine.rs:514:520}}
```

Listing: A publish is taken only at the term it was routed at, and only while that term is open here.

`raft_term` reads the fence, which gives the term this broker has open for the shard, if any.
A refusal here comes before anything is handed to the Raft group, so the client may retry.
The comment says why this check is not enough alone, and the next listing is the answer.

### The term goes to openraft

This is the body of `write`, in `crates/server/felix-replication/src/raft/propose.rs`.
It hands one call's entries to openraft:

<!-- expect-end: raft.write_many(writes).with_option(option).await -->
<!-- expect: let option = match term { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/propose.rs:787:792}}
```

Listing: A batch is appended only if this member still leads the term the batch names.

What to notice:

- `expect_leader(term)` makes openraft compare the term inside its own loop, in the step that appends. If the broker did this check itself, there would be a gap after it.
- `write_many` takes every entry of the call as one write, so it is appended whole, at consecutive offsets, or not at all.
- A stream's batch always names the term it was routed at. A cache write gets its term when the leader stamps it, just before this call.

### The lease check

This is the body of `Lease::admit`, in `crates/server/felix-replication/src/raft/lease.rs`:

<!-- expect-end: Ok(()) -->
<!-- expect: let view = view(); -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/lease.rs:133:155}}
```

Listing: Whether a write of `term` may be acknowledged on this log alone.

What to notice:

- `view()` asks openraft first, and both clocks are read after it. A suspend that lands while openraft answers is then seen, and not passed with an answer from before it.
- `slept` is `None` while a suspend was seen less than one lease ago, and the check refuses with `WOKE`. A smaller jump is added to the answer's age.
- `view.sole` skips the majority's answer for a group of one voter, unless the lease is zero.
- The void is read last. A term given up at any point before that line is refused.
- Every refusal is a reason, not an error. The caller falls back to waiting for the commit.

## What goes wrong if you get this wrong

**Serving a term before its blank entry commits.**
A new leader's log can end in entries the old leader never committed.
If that leader served at once, it would tell readers those entries are the tail, and take a conditional publish against an offset that may be cut.

**Checking the term only at the door.**
Suppose a broker is deposed and elected again between the check and the proposal, so that a batch admitted at term 7 is written into term 9.
Its stream is not yet at term 9's committed tail, so the batch could not be delivered or acknowledged.
It would still commit, and a publisher that retried its failed publish would write the records twice.

**Counting any commit at the offset.**
If a publisher's wait ended when the commit index passed its offset, a batch cut by a new leader would be acknowledged, and the record at that offset would be someone else's.

**A lease as long as the promise.**
With no margin for clock rates, a leader on a slow clock believes its lease still runs when a follower on a fast clock is already free to vote.
Two brokers then acknowledge `Leader` writes for one shard, and one of them is going to lose its entries.

**Trusting the role alone.**
The role arrives a moment late.
So a check that asked only "am I leader?" would pass a leader that had just granted another candidate its vote, for as long as the news took to arrive.

## Proving it

The opening and closing rules are tested in `crates/server/felix-replication/src/raft/tests/commit.rs`, on small groups inside one process:

```sh
cargo test -p felix-replication --features raft --lib raft::tests::commit::
```

`a_leader_opens_only_once_its_blank_entry_commits` checks the opening rule.
`a_write_whose_index_commits_under_another_term_is_refused` checks the third term check.
`a_lapsed_lease_and_an_unconfirmed_read_do_not_close_the_shard` checks that the lease is not a fence.
In `tests/propose.rs`, `a_batch_admitted_at_an_earlier_term_is_not_written` checks the second.

The lease has a test for each of its rules, in `tests/lease.rs`:

```sh
cargo test -p felix-replication --features raft --lib raft::tests::lease::
```

`a_write_is_acknowledged_locally_inside_the_lease_and_on_commit_outside_it` cuts a leader off, and checks that it answers a write inside the lease and waits outside it, while it stays leader throughout.
`a_granted_vote_voids_the_lease_and_a_granted_pre_vote_does_not` checks what gives a term up.
`a_lease_that_can_outlast_a_followers_promise_is_refused` pins the inequality: 1636 ms is accepted and 1637 ms is not.

We also model the rules, in `docs/formal/FelixRaftLease.tla`.
The model has a configuration for each rule taken away, and each one fails.
`FelixRaftLeaseSuspendUnchecked.cfg` is the paused virtual machine.
[TLA+ models](../part9/tla-models.md), in Part 9, explains what such a model checks.

**Try breaking it.**
In `Lease::admit`, stop refusing after a suspend, and treat a refusal as no time slept:

```rust,broken
let slept = slept.unwrap_or_default();
```

Before you run it, predict what a leader that slept for five seconds says about its lease when it wakes.

Run the lease tests again.
Two fail.
`a_suspend_while_openraft_answers_refuses` suspends the broker for five seconds while openraft is answering, and expects a refusal:

```text
  left: Ok(())
 right: Err("this broker was suspended less than one lease ago")
```

`the_first_check_after_a_suspend_refuses` fails the same way on a running group of three, with `not an unknown outcome: Ok(())`.
The leader slept through more than three leases while its followers, awake all that time, had every right to elect another leader, and its first check afterwards passed.
Revert the change when you are done.

**What an operator would see.** Nothing, until a broker's host was suspended and resumed while it led a `Leader` stream. Publishers would then hold acknowledgements for records that no subscriber ever received and that the log does not have.

## Operating notes

### When writes to one shard are refused

<div class="in-production">

**In production:** when publishes to one shard fail with `shard_unavailable`, read the error's `detail.reason`, then run `felixctl inspect shard` for that shard. See [A shard is not serving, or refuses writes](https://docs.getfelix.dev/deployment/diagnosing/#a-shard-is-not-serving-or-refuses-writes).

**Why:** `shard_unavailable` is retryable, because nothing was applied, and a client that retries rides out an election. It is worth looking further only when it does not clear. A `Quorum` publish that fails with `quorum_timeout` or `leadership_lost` is different: its outcome is unknown.

</div>

## Further reading

- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Write fence, leases and read bound under Raft": when a leader opens and closes, acknowledging a write, giving the lease up, and the suspend check.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Writing through openraft": the term a batch names, and what a publisher's wait ends on.
- [Formal models](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/formal/README.md): `FelixRaftLease` and its configurations.
- [In Search of an Understandable Consensus Algorithm](https://raft.github.io/raft.pdf), by Diego Ongaro and John Ousterhout (2014): the paper that defined Raft. Section 5.4 has the election rule, and why a leader commits only entries of its own term directly.

## What comes next

Everything here was about who may write.
A reader has the same problem from the other side, since a broker that no longer leads can still hold a log, and can still answer.
[Reading safely](reading-safely.md) covers how far a broker may read, and how a follower serves a reader without serving a stale one.
