# Thousands of groups per broker

> How does a broker run a Raft group for every shard it holds without drowning in timers?

*Terms used here:* [Raft group](../appendices/glossary.md#raft-group), [member](../appendices/glossary.md#member), [leader](../appendices/glossary.md#leader), [term](../appendices/glossary.md#term), [peer](../appendices/glossary.md#peer), [capability](../appendices/glossary.md#capability), [lease](../appendices/glossary.md#lease), [placement](../appendices/glossary.md#placement).

## The short answer

A broker holds a member of one Raft group for every shard placed on it, and that can be thousands.
If you ran them as the textbook describes, each member would have a heartbeat timer and an election timer of its own, and most of that work would be for shards nobody is writing to.

So we turn both of openraft's timers off and run one task per broker in their place, the **node ticker**.
It looks only at the groups whose timer could have run out, which never includes a follower that keeps hearing its leader.
Heartbeats bound for the same broker travel as one message, and an idle group sends them about eight times less often than a busy one.
When many groups lose their leader at once, the broker lets only some of them hold an election at a time, so the disk can save their votes in time.

## How it works

### What the naive way costs

With openraft's own tick on, 1,000 idle members cost 86% of a core, and Felix's design document records that as the measurement that settled the matter.

The cost comes from how Raft keeps time.
A leader sends each follower a heartbeat on a timer, and a follower starts an election when it has heard nothing for its election timeout.
So a group of three has a timer running on every member and a steady trickle of messages that carry no data.

Now multiply.
A broker that holds 2,000 members at a replication factor of 3 leads about 667 of them.
Each led group heartbeats two followers, which means the broker sends about 1,300 heartbeats in every interval and answers about as many.
Every one wakes a task, and every member has a timer firing whether or not anything changed.

Almost all of that work carries no information, because most of a cluster's shards are idle at any moment, and an idle group has nothing to say except "I am still here".
The rest of this chapter is about how we keep that message cheap for thousands of groups.

### One ticker for every group

A timer for every member is what costs, so we build every group with openraft's heartbeat timer and election timer switched off.
Left like that, a leader would never heartbeat and a follower would never stand.
One task per broker, the node ticker, does both jobs for all of them.

The ticker wakes every 50 ms.
Each group keeps one number, the time its next **timer check** is due, and the ticker runs a check only on the groups that are due:

- A leader is due when its next heartbeat is, and the check sends one.
- A follower is due when its wait for its leader could have run out. That wait restarts each time it takes a message from the leader, so a follower that keeps hearing its leader is never due, and is never checked.
- A follower whose wait did run out has its election timer turned on. openraft then picks the moment it stands, and runs the election and its retries. After that the ticker looks at it once a heartbeat, only to see whether it now leads.

```mermaid
flowchart LR
    T["node ticker,<br/>one per broker,<br/>every 50 ms"] --> D{"which groups<br/>are due?"}
    D -->|"a leader whose<br/>heartbeat is due"| H["heartbeat check"]
    D -->|"a follower whose wait<br/>for its leader ran out"| E["election timer on,<br/>if a place is free"]
    D -.->|"a follower that<br/>hears its leader"| N["not looked at"]
    H --> B["one batch per peer broker"]
    B --> P["peer broker"]
```

<p class="figure-caption">One pass of the ticker. Only the groups that are due cost anything, and the heartbeats they send leave together.</p>

Putting every group behind one task risks making that task the bottleneck, and three rules prevent it.

The first is that it checks the due groups together.
A check waits while its group's queue is full, so if the ticker asked each group in turn, one busy group would delay every group behind it.
Instead it polls all of an interval's checks at once, in its own task, and starts no task per check.

It also drops, and never queues.
A check still waiting when the next interval starts is dropped, and we lose nothing by that, because a check reads the clock when it runs and the next one does the same work.
Dropped checks are counted, in `felix_broker_raft_dropped_ticks_total`.

Finally, it does not read every group.
Reading a group's due time means touching the group, and with thousands of groups that is most of what a pass costs.
Anything other than a check that moves a due time moves it at least one heartbeat ahead, so a group found not due can safely be left alone for that long.

You pay for the interval in every timeout, because a timeout is noticed at the next pass.
A busy leader's heartbeat is due 200 ms after the last one, and the pass that finds it due comes up to 50 ms later, so a busy leader heartbeats every 250 ms.

We have the ticker visit groups in shard order, whatever order they were opened in.
That costs nothing, and it means a simulation run with one seed replays exactly, which [Deterministic simulation](../part9/deterministic-simulation.md), in Part 9, depends on.

One task for everything is also one thing to lose.
Without a ticker no leader on the broker heartbeats and no follower starts an election, and nothing else would show it.
So the runtime catches a panic in the ticker, logs it, counts it in `felix_broker_raft_ticker_restarts_total`, and starts the ticker again after one heartbeat.

### Idle groups

An idle group that heartbeats at the busy pace spends messages on saying nothing, so we slow it down.
A group is **idle** when its leader has sent no entry for 5 seconds.
An idle leader heartbeats every 2 seconds instead of every 250 ms.
The price is that you notice a dead leader of an idle group later, in 6 to 7 seconds where a busy group takes 3 to 4.

The danger in slowing a leader down is its own followers.
A follower that still expects a heartbeat every 200 ms would call a slow leader dead and depose it.
Our rule is that a follower never waits less than its leader's current pace allows, and nothing is negotiated to keep it:

- Every append and heartbeat carries the **heartbeat gap**, which is the longest the leader may now stay silent. It travels in Felix's envelope around the Raft message, in a field named `gap`.
- A follower that takes the message waits by that heartbeat gap. At the idle heartbeat gap it waits three idle intervals, plus a spread per member so that followers do not stand in the same pass.
- A leader keeps heartbeating at the short interval, while naming the idle heartbeat gap, until every follower has answered a message that named it. Only then does it slow down.
- A new entry puts the leader back at the short interval at once, and so does a publish, as it hands its batch to the group.

A lost message can therefore leave a leader fast or a follower patient.
It can never leave a slow leader with an impatient follower.

No group sleeps at this release, so an idle group is still ticked when it is due, and still heartbeats.
We designed a deeper state, in which an idle group sends nothing at all, and deferred it.
The design is kept in the Raft document under "Deferred: sleep and wake".
Nothing in it runs in 0.8.

An idle member therefore still costs something, though not much:

| Resource | What an idle member holds |
| --- | --- |
| CPU | One heartbeat every 2 seconds if it leads, nothing from the ticker if it follows |
| Memory | About 150 KB, by the runtime's own memory test |
| Open files | Six, all its log's. [Segments and the byte format](../part3/segments-and-the-byte-format.md#disk-and-open-files) lists them |
| Fsyncs | None. [Making it durable](../part2/making-it-durable.md) showed that a log with nothing new skips its flush |

### Heartbeats sent together

Sent one by one, the heartbeats of thousands of groups are thousands of separate messages, many of them headed for the same broker.
They are also ready together, because the ticker checks every due group in one pass and so hands all their heartbeats off within a moment of each other.
We wrap the transport to use that.

A heartbeat is an append with no entries.
One bound for a broker waits up to 1 ms for others bound for the same broker, and then all of them go as one message, whose answer holds one result per heartbeat, in order.
Everything else goes at once on its own, so an append that carries entries never waits.

Batching comes with four rules:

- One message holds at most 512 heartbeats. A batch that fills goes at once, and the next starts its own wait.
- Only a peer that offered the `RAFT_BEATS` capability is sent a batch, and any other gets each heartbeat alone, the bytes it always read. [Brokers talking to brokers](../part4/brokers-talking-to-brokers.md) covered capabilities.
- One group cannot hold up the rest, because the receiver hands every heartbeat to its member at once. A member still silent 50 ms after the first one answered is answered **slow**, which its leader counts as not answered, from a broker that is up.
- A read does not wait in a batch. While a read of a group waits on a round of heartbeats, that group's heartbeats go alone. [Reading safely](reading-safely.md) covers those rounds.

In Felix's own test of this, with 24 idle groups, each broker sent 72 messages a second with every heartbeat alone, and 6 with them sent together.

The 1 ms wait can only shorten a leader's lease, never lengthen it, because the lease is counted from before the wait.
[Terms, leases and fences](terms-leases-and-fences.md) has that argument.

### A commit goes on the next append

The busy path wastes a message too.
Right after a leader commits an entry, openraft sends each follower an append with no entries, whose only news is the new commit index.
When writes arrive one at a time, that is one extra message and one extra answer per follower per write.
openraft also sends a follower one append at a time, so the next write's append would wait for that answer.

So we have Felix hold a commit-only append for up to 1 ms.
If the leader's next append to that follower comes in that time, it goes instead, carrying the commit index anyway, and the held one is never sent.

```mermaid
sequenceDiagram
    participant L as Leader
    participant F as Follower
    L->>F: append entry 6, commit index 5
    F-->>L: written through 6
    Note over L: 6 commits. The commit-only append is held
    Note over L: the next write arrives within 1 ms
    L->>F: append entry 7, commit index 6
    F-->>L: written through 7, which answers both
```

<p class="figure-caption">Under load, a follower learns of each commit from the append that carries the next entry.</p>

The cost falls on a write that nothing follows, where a follower learns of the commit up to that hold later, and its subscribers and its reads wait for it.
The leader's answer to a publisher does not wait, and no member decides anything differently, since followers apply what the leader committed, only a moment later.

### Many groups electing at once

The hard case is a broker dying.
Every group it led loses its leader in the same instant, and every follower of those groups reaches its election timeout in the same second.

The cost of an election is on the disk.
A member's vote is a small file, written whole and renamed into place.
It must be synced before the member answers, which takes two fsyncs.
If a disk cannot save one round of votes inside the election timeout, the timeouts fire again, each adds more saves, and no group settles.
Felix found that 2,000 groups formed at once on a 4-vCPU machine never elected this way.

So we have each broker bound how many of its members are in an election at once.
The bound only decides when a member's election timer is turned on.
openraft still picks the moment the member stands, and the vote rules do not change, because holding a member back is the same as its timeout coming later.

- A member whose wait ran out joins a queue, and the ticker turns its timer on only while a **place** is free.
- Members of groups that were taking writes go ahead of idle ones.
- Members that come due in the same pass are ordered by a hash of the group and the member. Two brokers therefore go through their groups in different orders, and one member of a group usually wins before the others get a place.
- A member keeps its place until it leads, hears a leader or grants a vote. One that lost gives the place back and waits again at the back.

The bound starts at 64 places.
It falls, to no fewer than 8, while elections are losing and vote saves are taking several times longer than one does with the disk to itself.
It rises, to at most four times the starting figure, while elections win and the saves keep up.
A group that loses its leader alone is never held back, because a place is free.

Two more things spread an election storm out before the bound has to.
Random election timeouts spread the members of one group apart.
We also have pre-vote on, as [Terms, leases and fences](terms-leases-and-fences.md#an-election) described, so a member nobody can hear keeps its term and does not depose a healthy leader when it comes back.

After the storm, leaders are wherever elections left them, and the broker that came back leads nothing.
Moving leadership back is paced, so that it does not become a second storm.
[Leadership, membership and moves](leadership-membership-and-moves.md) covers how leaders follow placement.

### What the groups share

Any cost that is paid once per group is paid thousands of times on a full broker.
A group's Raft state is its own, but we share nearly everything under it:

- Every group's messages leave through one transport, over the broker's peer connections, and a group opens no connection.
- On a broker with eight cores or more, every group's tasks run on a few **group threads**, one per four cores, and at most eight. A group stays on its thread, so a wake between its tasks is a push onto that thread's queue and never a hop between threads.
- Flushes stay off those threads. Each log flushes on a thread of its own, so a slow fsync on one shard stalls no other group.
- Each log keeps its newest records in memory for replication to read. All the shard logs on a broker share one budget, 256 MiB by default, and idle logs give their bytes up first.

A hot group shares its thread fairly, because the thread runs its ready tasks in turn, and a task that keeps finding work gives the thread up after a bounded number of steps.

## Try it

Start a three-broker cluster with 128 shards and three copies of each, and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows, but start it with `FELIX_TEST_TIMEOUT_SCALE=6 felix-cluster up --nodes 3 --shards 128 --replication-factor 3`.
The setting gives the cluster tool six times its usual wait for the groups to form, and starting takes a minute or two.
You will stop one broker, so the steps below need `jq`, `lsof` and `curl`.

First count the groups.
Every shard is one Raft group, and with three copies on three brokers every broker holds a member of every one:

```sh
{{#include ../../labs/5.10-many-groups-one-broker/steps.sh:groups}}
```

You should see something like:

```text
{{#include ../../labs/5.10-many-groups-one-broker/sample/groups.txt}}
```

Each broker holds all 128 groups and leads about a third of them, which is the arithmetic from the start of the chapter at a small scale.
Your leader counts may differ by one.

Now leave the cluster alone and measure what these groups cost while nothing is written.
The step waits ten seconds, so that every group has gone idle, and then reads each broker process's CPU time over ten more:

```sh
{{#include ../../labs/5.10-many-groups-one-broker/steps.sh:idle-cpu}}
```

You should see something like:

```text
{{#include ../../labs/5.10-many-groups-one-broker/sample/idle-cpu.txt}}
```

Each broker spends a small share of one core on its 128 members.
Your figures depend on the machine, but you should find them small and not zero.
The reason is that the idle leaders still heartbeat, and the node ticker wakes every 50 ms to find the few groups that are due.

Now stop `broker-0` without warning.
`kill -9` gives it no time to hand anything over, so every group it led loses its leader in the same instant:

```sh
{{#include ../../labs/5.10-many-groups-one-broker/steps.sh:stop}}
```

You should see something like:

```text
{{#include ../../labs/5.10-many-groups-one-broker/sample/stop.txt}}
```

Watch the survivors recover.
Once a second, this reads which shards the control plane still shows as led by `broker-0`, and adds up the survivors' `felix_broker_raft_elections_in_flight` and `felix_broker_raft_elections_waiting`:

```sh
{{#include ../../labs/5.10-many-groups-one-broker/steps.sh:watch}}
```

You should see something like:

```text
{{#include ../../labs/5.10-many-groups-one-broker/sample/watch.txt}}
```

You will see nothing happen for the first few seconds.
Every group was idle, so its followers were waiting three idle intervals for a heartbeat, and a dead leader of an idle group is noticed in 6 to 7 seconds.
Then elections begin.
The first number after "running/waiting" is the members holding an election, and the second is the members that wait for a place.
With only 128 groups the broker never needs all 64 places, so the waiting count may stay low or zero.
The count of shards led by `broker-0` falls to zero within seconds of the first election.

Finally, ask who leads now:

```sh
{{#include ../../labs/5.10-many-groups-one-broker/steps.sh:groups-after}}
```

You should see something like:

```text
{{#include ../../labs/5.10-many-groups-one-broker/sample/groups-after.txt}}
```

`broker-0` leads nothing, and the two survivors lead every shard between them.
Each still holds a member of all 128 groups.

At no point in this run was there a timer per group.
One ticker per broker looked only at the groups that were due, never at a follower that heard its leader, so 128 idle members cost little.
When a broker died, the members of its groups waited out their timeout together, and each broker let elections start only as the places and the disk allowed.
So the shards were led again in seconds and not in a storm that never settled.
Stop the cluster with Ctrl-C as usual.

## The code

### Only the groups that are due

This is `Looks::due`, in `crates/server/felix-replication/src/raft/ticker.rs`.
`at` holds, for each group, the earliest time the ticker need read it again:

<!-- expect-end: } -->
<!-- expect: fn due(&mut self, groups: Arc<Vec<Arc<Group>>>, timers: &Timers) -> Vec<Arc<Group>> { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/ticker.rs:205:227}}
```

Listing: The pass that picks which groups get a timer check.

What to notice:

- `if now < *look { continue; }` skips a group without touching it, which on a quiet broker is what happens to nearly every group on nearly every pass.
- `group.due_at()` is the one read of the group. Because a follower that keeps hearing its leader keeps moving that time forward, it is never pushed onto `due`.
- A group found not due is not read again until its due time, or one heartbeat from now, whichever comes first. Nothing but a check can make it due sooner than that.
- The `ptr_eq` test at the top notices that a group was opened or closed. That moves the positions, so every group is read once more.

### Together, and never queued

This is `tick_all`, in the same file:

<!-- expect-end: } -->
<!-- expect: async fn tick_all(groups: &[Arc<Group>], deadline: Instant) { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/ticker.rs:264:271}}
```

Listing: Every due group's check is polled at once, until the next interval starts.

What to notice:

- `FuturesUnordered` polls all the checks in this one task. Nothing is spawned, and no check waits for another.
- `timeout_at(deadline, ...)` drops whatever has not finished when the next interval begins. `deadline` is one interval from now.

### A heartbeat joins a batch, an append does not

This is the first decision in `Beats::send`, in `crates/server/felix-replication/src/raft/beats.rs`:

<!-- expect-end: } -->
<!-- expect: if !is_beat(&request) || request.beat.alone { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/beats.rs:134:136}}
```

Listing: Anything that is not a heartbeat, and a heartbeat a read waits on, goes at once on its own.

`is_beat` is true for an append with no entries.
`request.beat.alone` is set while a read of the group is waiting.
Everything past this line is the batch: the heartbeat is added to the one open for its broker, and a batch that reaches 512 goes without waiting out its 1 ms.

### Places in an election

This is `Elections::admit`, in `ticker.rs`.
The ticker calls it once a pass, after it has queued the members whose wait ran out:

<!-- expect-end: } -->
<!-- expect: fn admit(&mut self, now: u64) { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/ticker.rs:606:635}}
```

Listing: Members are let into an election only while a place is free and the disk is keeping up.

What to notice:

- `self.held` is the members whose election is under way, and `self.limit` is the number of places now. The loop stops when they meet.
- The second stop is the disk. `saves.drain` estimates how long the vote saves already queued would take, and no member is let in while that is over a quarter of the shortest election timeout. One member is always let in when none is held.
- `urgent` is the queue of members whose groups were taking writes. It is emptied first.
- `member.arm(since)` turns on openraft's election timer. A member that has heard a leader in the meantime returns `false`, and takes no place.

## What goes wrong if you get this wrong

**A timer per group.**
Thousands of timers fire whether or not anything changed, and each wakes a task.
An idle cluster then spends a core or more on keeping itself alive, and every shard you add costs CPU before it takes a write.

**Asking each group in turn.**
One group with a full queue holds up the check of every group behind it.
Their heartbeats go out late and their followers time out, so a busy shard has caused elections on idle ones.

**Slowing the leader before its followers know.**
A follower still waiting at the short pace hears nothing for a second and stands.
Every idle group would depose its leader a few seconds after going idle, over and over.

**Batching an append that carries entries.**
The wait would be added to every write.
Only a message with nothing to deliver can afford to wait for company.

**No bound on elections.**
Members that cannot get their vote saved in time stand again, and each new round queues more saves.
Felix's model of 2,000 groups losing their leader on a disk that takes 5 ms an fsync shows the difference: 22.6 seconds and 2,347 elections with the bound, 54.8 seconds and 8,872 elections without it.

## Proving it

The election bound has unit tests against members that only count, and a deterministic model of a storm.
Both are under `crates/server/felix-replication/src/raft/ticker/`:

```sh
cargo test -p felix-replication --features raft --lib raft::ticker::
```

`at_most_the_limit_stand_at_once` brings ten members due under a bound of three, and checks that three stand and the next goes in only when an election ends.
`members_of_busy_groups_go_first` checks the order of the two queues.
`two_thousand_groups_elect_once_each_after_a_broker_dies` runs the real bound on two brokers whose 2,000 groups all lost their leader to the third.
It uses a mock clock and one disk per broker that saves one vote at a time, and holds the result to 30 seconds, a low term, and about one election per group.

The ticker is tested on running groups, and the heartbeat batch both on its own and on running groups:

```sh
cargo test -p felix-replication --features raft --lib only_a_group_whose_timer_is_due_is_ticked
cargo test -p felix-replication --features raft --lib beats::
```

`only_a_group_whose_timer_is_due_is_ticked` checks that a leader is checked once per heartbeat and a follower that hears it never.
`idle_groups_cost_a_broker_fewer_messages_with_heartbeats_together` is the measurement quoted above.

**Try breaking it.**
In `Elections::admit`, take the bound off, so that every member whose wait ran out is let in at once:

```rust,broken
loop {
```

That line replaces `while self.held.len() < self.limit {`.
Before you run it, predict whether the 2,000 groups still all get a leader, and how long it takes.

Run the ticker tests again.
Eight tests fail, most of them the bound's own.
`at_most_the_limit_stand_at_once` stops at its first assertion, with all ten members standing where three should:

```text
  left: [9, 8, 7, 6, 5, 4, 3, 2, 1, 0]
 right: [2, 1, 0]
```

`two_thousand_groups_elect_once_each_after_a_broker_dies` fails too.
Every group does get a leader in the end, which is why this is a performance bug and not a safety one.
Getting there takes far longer than 30 seconds, and several times the elections, because rounds lose faster than the disk can save their votes.
Revert the change when you are done.

**What an operator would see.** After a broker died, `felix_broker_raft_elections_in_flight` would jump to the number of groups it led, and terms would climb.
The shards it led would stay unavailable for most of a minute where they should be back in seconds.

Felix also measures the whole of this chapter on real brokers.
Its performance matrix has a cell, `rf3-idle-tput`, that runs a busy workload on three brokers beside 2,000 idle groups, and gates on the busy shards' throughput, acknowledgement latency and CPU per message.
Idle groups that cost the busy ones anything fail it.
A nightly job measures idle CPU and memory at up to 5,000 members a broker.
Felix's design document records where that stands against our target of under 2% of a core for 2,000 idle members.
Its last recorded run, a Linux release build with three brokers' group runtimes in one process, RF 3, real peers, no network and no stream shards behind the groups, measured 2.8% at a 1-second idle heartbeat, and 1.2% at 2 seconds, the default.
About nine tenths of that cost was inside openraft, and a tenth in Felix's ticker and envelope.
[Measuring performance honestly](../part9/measuring-performance.md), in Part 9, covers how those cells are run.

## Operating notes

### Watch elections after a broker is lost

<div class="in-production">

**In production:** we recommend you leave `FELIX_SHARD_RAFT_ELECTIONS_AT_ONCE` at its default of 64, and watch `felix_broker_raft_elections_waiting` after a broker fails. See the [metrics reference](https://docs.getfelix.dev/reference/metrics/) and the [environment variable reference](https://docs.getfelix.dev/reference/environment-variables/).

**Why:** The broker already lowers the limit when its vote saves are slow and raises it when elections win. If many members wait for a long time, the groups here lost their leaders together and the disk is slow to take the votes, so the disk is what you should look at.

</div>

### Size a broker by the shards it holds

Every shard a broker holds is a member, whether it leads it or not, and whether or not anyone writes to it, so size for all of them.
Count six open files and about 150 KB of memory for each, before any record is held.
[Segments and the byte format](../part3/segments-and-the-byte-format.md#disk-and-open-files) has Felix's advice on the open-file limit.
Each broker also has a ceiling, `max_shards`, and placement refuses to put more on it with `at_capacity`.

## Further reading

- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "One timer for every group", "Idle groups", "Many groups electing at once", "Group threads", "Heartbeats sent together" and "A commit goes on the next append": the design, with the test behind each rule.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "The groups-per-broker gate": what is measured, and the numbers so far.
- [Raft parity](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/perf-raft-parity.md): the performance matrix and its `rf3-idle-tput` cell.
- [Open files](https://docs.getfelix.dev/deployment/production/#open-files): the descriptors a broker needs for the shards it holds.

## What comes next

This is the end of Part 5, which built a shard's replication up from one log to a group of brokers that agree on it.
It also showed what it takes to run thousands of those groups on one broker.
Part 6, [Projections](../part6/index.md), returns to what is read from those logs: caches, queues, counters and atomic commits, each as one more reading of a replicated log.
