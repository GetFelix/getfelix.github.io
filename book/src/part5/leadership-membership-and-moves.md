# Leadership, membership and moves

> How does a shard change leader, or move to another broker?

*Terms used here:* [Raft group](../appendices/glossary.md#raft-group), [leader](../appendices/glossary.md#leader), [term](../appendices/glossary.md#term), [member](../appendices/glossary.md#member), [learner](../appendices/glossary.md#learner), [membership change](../appendices/glossary.md#membership-change), [replica set](../appendices/glossary.md#replica-set), [placement](../appendices/glossary.md#placement), [copy id](../appendices/glossary.md#copy-id), [committed](../appendices/glossary.md#committed), [redirect](../appendices/glossary.md#redirect).

## The short answer

Two things about a shard can change: which member leads its Raft group, and which members are in the group.
The control plane never makes either change itself.
It writes down what it wants, and the group's leader carries it out through the group's own log.

A change of leader is a hand-over: the leader stops taking writes, waits for its successor to hold the whole log, and asks it to stand for election.
A change of members goes one member at a time.
The new copy joins as a learner, catches up, and only then gets a vote.
A swap of one voter for another passes through a step that needs a majority of the old voters and a majority of the new.
A move to another broker is those two put together.

## How it works

### What the control plane wants, and who acts on it

[The control plane](the-control-plane.md) holds two wishes for every shard.

The first is a **preferred leader**: the broker placement would like to lead the shard.
It is how leadership is kept even across brokers.

The second is the **Raft target**: the members that should vote in the group, with a **version**, the counter that rises every time the set changes.
A target names members, not brokers.
A member is one copy on one broker, named by the broker and its [copy id](storage-and-copy-identity.md), so a broker whose copy was replaced counts as a new member.

Both wishes reach every broker that holds a copy.
Only the member that leads acts on them, and it acts through a task of its own, the **driver**.
The driver looks at the leader's log and at the newest target, decides on one step, takes it, and looks again.

```mermaid
flowchart TD
    L["look at the log and the target"] --> Q{"leading?"}
    Q -->|"no"| I["idle until elected"]
    Q -->|"yes"| D["decide one step"]
    D -->|"the membership is the target"| P{"placement prefers<br/>another voter?"}
    D -->|"add a learner, change the voters,<br/>leave a joint membership"| W["write it through the log"]
    D -->|"the target leaves this leader out"| T["hand leadership over"]
    D -->|"a learner is behind,<br/>or an entry is uncommitted"| H["wait"]
    P -->|"yes, and it is safe"| T
    P -->|"no"| S["settled"]
    W --> L
    T --> H
    H --> L
```

<p class="figure-caption">The driver's loop on the member that leads. Membership work always comes before a hand-over for placement's sake.</p>

Two rules keep a stale wish from doing harm.
Every membership entry carries the version of the target it was made from, and a leader ignores a target older than the membership it holds.
And a target lasts one term: a member that wins a later election waits to be told the target again, because two members holding different old targets could otherwise hand leadership back and forth.

### Handing leadership over

Every hand-over closes a shard to writes for a moment, and placement's preferred leader is only a preference, and routing follows the real leader.
So the member that leads hands over to the preferred broker's member only when every one of these holds:

1. The membership is settled: committed, not in the middle of a change, and an entry of this term is committed.
2. The preferred broker holds a voter of the group. A learner cannot lead.
3. That voter is caught up and has answered lately, and has stayed so for 5 seconds. A broker that just restarted is still opening its copies, and may go away again.
4. Every other voter is caught up and answering too.
5. This member has led its term for 10 seconds, so a group that just elected does not elect again at once.
6. The last attempt is not still backing off, and the broker has a permit for one more hand-over.

Rule 4 is the one [The kind of system Felix is](../part1/distributed-systems-primer.md#raft-agreeing-on-the-order) promised: a group with a voter down keeps the leader it has.
The reason is that a hand-over then could leave a bare majority with no leader at all if the successor failed in the middle of it.

An operator's move is the one exception, and it goes ahead when the destination is caught up and the caught-up voters, counting the leader and the destination, are still a majority.

The hand-over itself has three steps.

```mermaid
sequenceDiagram
    participant C as Publisher
    participant A as Leader A, term 7
    participant B as Member B, preferred
    Note over A: closes the shard for term 7, and gives up its lease
    C->>A: publish
    A-->>C: refused: not ready, nothing written
    A->>B: the rest of the log
    Note over A: waits until B holds the whole log,<br/>and A has applied all of it
    A->>B: stand for election now
    B->>A: vote request, term 8
    Note over B: wins term 8, and opens it<br/>once its blank entry commits
    C->>B: the same publish, sent again
    B-->>C: acknowledged
```

<p class="figure-caption">A hand-over. The shard is closed for writes from the moment A decides until B opens the next term.</p>

First the shard closes.
The leader closes its write fence for the rest of the term, whether or not the hand-over goes through ([Terms, leases and fences](terms-leases-and-fences.md) covers the fence).
A publish that arrives now is refused as not ready, and since nothing of it was written, the client sends it again by itself.

Then the leader waits for its log to drain, until the successor holds the whole log and the leader has applied every entry itself.
A write that was already in flight is answered by its own commit during that wait, and the wait is bounded by the shortest election timeout.

Only then does it ask.
openraft tells the successor to start an election at once, without waiting out a timeout.
The other followers still hear the old leader and would normally refuse to vote against it, but they let a hand-over's election through.

A write can still end with an unknown outcome: one appended just after the leader's last check, or one still in flight when the wait runs out.
It may commit under the new leader, or be cut from the log by it, and the old leader cannot tell which.
Its publisher is told the outcome is unknown, as [Unknown outcomes and retries](../part7/unknown-outcomes.md) covers.
No write is acknowledged unless its entry committed in the term that wrote it.

### Pacing, so a group does not churn

Even a hand-over that is allowed costs that closed moment, so we ration them.

| What is bounded | The bound |
| --- | --- |
| How long the preferred voter must stay caught up first | 5 seconds. A group's first term is exempt |
| How long a leader leads before it hands on | 10 seconds. A group's first term is exempt |
| The wait after a hand-over that did not land | 30 seconds, doubling up to 10 minutes, with jitter |
| Hand-overs one broker has in flight at once | 8 |
| Hand-overs one broker starts in a second | 20 |

We exempt the first term because the broker that forms a new group wins its first term, and then hands most of those groups to the leaders placement named.
The budget turns that into a steady stream of hand-overs, not a burst.

A preferred broker that keeps failing costs little.
While it is behind or silent, rule 3 holds every hand-over back, and a hand-over that fails starts the backoff.

While a member of the set is down, placement follows the group instead.
A leader tells the control plane that it leads and placement names that broker, so `felixctl` points at the broker that serves the shard.

### Changing the members

A group's **membership** is the set of members that vote, plus its learners.
It is an entry in the group's log, so it is replicated and committed like any record.

You can't safely swap the voters in one step.
Suppose a group of `a`, `b` and `c` switched to `a`, `d` and `e` at once.
For a moment `b` and `c` are a majority of the old set and `d` and `e` a majority of the new, so two leaders could be elected in one term.

Raft's answer is **joint consensus**.
Between the old voters and the new, the group runs under a **joint membership** that holds both sets.
Every decision, an election or a commit, needs a majority of the old voters and a majority of the new.
The `majority_wrote` listing in [The kind of system Felix is](../part1/distributed-systems-primer.md#counting-a-majority) showed this: `voters` is a list of sets, and `.all(...)` needs a majority of each.
Once the joint membership is committed, a second entry leaves it for the new voters alone.

openraft writes a joint membership only when it has to.
It first asks whether every majority of the old voters shares a member with every majority of the new.
If so, as when one voter is added or one is removed, it writes the new voters as one entry.
If not, as when one voter is swapped for another, it writes the joint membership and then the entry that leaves it.
A one-entry change is safe only once the leader has committed an entry of its own term.
Without that, two leaders of different terms could each change the same committed membership, with majorities that do not meet.
openraft refuses a change before then, and Felix's leader does not ask for one.

We have the leader take the change in small steps.

1. Add the new member as a learner. A learner receives the log and takes no vote, so adding one changes no majority. [Snapshots and catching up](snapshots-and-catching-up.md) covers how a new copy gets a long log.
2. Wait until it has caught up. We don't promote a learner that is far behind: the new set's majority might need it, and commits would stall until it arrived.
3. Change the voters. openraft writes one entry, or the joint membership and then the entry that leaves it, as above.
4. Drop the voter that left. It is removed from the membership outright, never kept as a learner.

Writes go on through every step, since a membership entry and a publish both take their place in the same log.

Each step is written with two conditions: the term the leader decided in, and the log position of the membership it decided on.
If either has moved, nothing is written and the leader decides again.
A new leader that finds a joint membership in its log leaves it first, before it reads any target.
If the joint's new voters leave that leader out, it hands over to one of them instead.

The control plane changes one seat at a time: one write swaps one member for a live broker outside the set, so the set keeps its size.
When the seat is a follower's, the leader's change is a swap, and goes through a joint membership.

### When the leader's own seat moves

A leader that removed itself would lead a group it is not in, holding a lease built on a set it has left.
So we allow no exception to one rule: no membership is ever written without the leader that writes it.

A target that leaves the leader out therefore takes a longer path.
The leader adds the new members as learners, grows the voters to the target plus itself, and hands leadership to a caught-up voter the target keeps.
That voter, as the next leader, shrinks the voters to the target.
For a move of one seat, the grow adds one voter and the shrink removes one, so openraft writes each as one entry, with no joint membership.

A shard with one copy moves the same way, in two writes from the control plane.
The first grows the set to the leader and the destination.
Once the leader reports the destination's copy voting, the second names the destination alone.
We wait because the old copy holds every acknowledged record until the new one does, and a set of the destination alone any earlier would make an empty copy the whole group.

The price is that between the two writes the group has two voters, and a group of two needs both.
If the destination's broker goes down after it votes, the shard stops taking writes until that broker is back, or the group is re-formed without it.

### Who may speak in a group

Answering an outsider would let it raise a member's term, take its vote, or cut its log.
[Brokers talking to brokers](../part4/brokers-talking-to-brokers.md) showed how a peer connection is bound to one node id, but that says which broker is speaking, not that it belongs to a particular shard's group.
So each member checks for itself.
A vote, an append, a snapshot or a hand-over request is refused unless its sender is a voter or a learner of the membership this member holds, and both sets of a joint membership count.

A new, empty copy holds no membership, so it cannot know its leader.
It takes a message only from a broker the control plane says is in the group now.

That makes the control plane's view of the voters worth protecting.
It takes a group's voters only from a broker the stored target names, reporting under its own copy id.
A broker moved off the set cannot report itself back in.

### What starts a move

Every move ends as the same two wishes, and only the writer differs.

| What happened | What the control plane writes |
| --- | --- |
| Leadership is uneven | A new preferred leader, among the members |
| An operator moves the leader to a member | The same, marked as an operator's |
| An operator moves the shard to a broker outside the set | The destination takes the leader's seat, and is preferred |
| A follower's broker is draining | A swap of that member for a live broker outside the set |
| A follower's broker has been gone for the restore delay | The same swap |
| A set is short of its replication factor | One more member |
| The leader went down | A live member as preferred leader: the one the group reported electing, if there is one |

Each write is counted by a step name in `felix_shard_move_steps_total`.
A new preferred leader is `raft_leader`, an operator's move outside the set is `raft_replace`, and a member added to a short set is `raft_top_up`.

<div class="in-production">

**In production:** keep `FELIX_SHARD_RESTORE_AFTER_MS` above your longest broker restart. Its default is five minutes. See [Tuning](https://docs.getfelix.dev/deployment/scaling/#tuning).

**Why:** It is how long a follower's broker may be gone before placement replaces its copy on another broker. Set below a restart, a rolling restart copies every shard once for each broker it restarts.

</div>

An operator starts a move with `felixctl shard move orders 0 --to broker-3`, or with `POST /v1/shard-moves`, and a drain with `felixctl node drain broker-2`.
A broker also asks to be drained when it is told to stop, and keeps serving until it leads nothing.

A move is refused when the group could not carry it out:

| Refusal | Why |
| --- | --- |
| `member_down` | A member of the set is not serving, so the group may not be able to carry the change out |
| `set_unsettled` | The target for the current set is not stored yet, or the group has not formed. An earlier change is still under way |
| `not_a_member` | The destination is still a learner from an earlier change |
| `already_leader` | The destination already leads the shard |

A leader move within the set needs only a majority of the set serving.
If it has not landed in two minutes, placement gives it up: it names the member the group elected if a member is down, and the old leader again if not.

### Replacing a copy that was lost

[Recovery](../part3/recovery.md) and [When a flush fails](../part3/when-a-flush-fails.md) both ended with a copy that comes back empty under a new copy id.
[Storage and copy identity](storage-and-copy-identity.md) explains why it must.

The broker reports its new copy id to the control plane.
The control plane writes the target again, with the new id in place of the old, at the next version.
The leader then does what it does for any target: it adds the new id as a learner, waits, and swaps it for the old id.

This needs a leader, and a leader needs a majority.
A group that has lost its majority cannot change its own membership.
[Re-forming a group](re-forming-a-group.md) covers that case.

### What a client sees

A publisher sees a hand-over as a short run of retryable refusals.
The cluster client sends each publish again, and learns the new leader from the answer, as [The cluster client](../part7/the-cluster-client.md) covers.
A planned move answers no publish with a final refusal, though it can answer a few with an unknown outcome.

A subscriber on a broker that left the set is told the shard moved, and where to resume.
[Subscribing across brokers](../part7/subscribing-across-brokers.md) covers that.

A membership change with the leader staying put is invisible to clients.

### What is not built yet

At the release this edition describes:

- A removed copy keeps its directory, because nothing deletes it yet.
- A top-up passes through two voters, so a shard going from one copy to three stops taking writes if the second copy's broker goes down before the third votes.
- Publishing through a move is tested for two cases: a one-copy `Leader` stream, and a `Quorum` stream with three copies.

## Try it

This lab uses the build, `PATH` and `felixctl` context of [Running the labs](../introduction.md#running-the-labs), but starts its cluster with its own program.
`felix-cluster up` stops running placement once the cluster is up, and its token may not move or drain.

Make a crate named `move-a-shard` with these dependencies, and `src/main.rs` below:

```toml
[dependencies]
felix-cluster = { git = "https://github.com/GetFelix/felix", tag = "{{felix_ref}}" }
tokio = { version = "1", features = ["macros", "rt-multi-thread", "signal"] }
anyhow = "1"
tracing-subscriber = "0.3"
```

```rust
{{#include ../../labs/rust/src/bin/move-a-shard.rs}}
```

Build it with `cargo build --release`, with `CARGO_TARGET_DIR` set to felix's target directory, so that it lands beside `felix-broker`.
It starts three brokers and a stream `orders` with three shards, two copies each.
Run it in the first terminal where you would run `felix-cluster up`:

```sh
{{#include ../../labs/5.9-move-a-shard/steps.sh:host}}
```

Then point `felixctl` at it from the second terminal, as the setup shows, and look at the shards:

```sh
{{#include ../../labs/5.9-move-a-shard/steps.sh:before}}
```

You should see something like:

```text
{{#include ../../labs/5.9-move-a-shard/sample/before.txt}}
```

`LEADER` and `REPLICAS` together are the shard's two members.
Your brokers will differ, and `assigning` is the state a fresh cluster shows.
Pick shard 0's other member, and ask what moving leadership to it would write:

```sh
{{#include ../../labs/5.9-move-a-shard/steps.sh:dry-run}}
```

You should see something like:

```text
{{#include ../../labs/5.9-move-a-shard/sample/dry-run.txt}}
```

The step is `raft_leader`: a new preferred leader among the members, and nothing else.
Now start the move, and look two seconds later:

```sh
{{#include ../../labs/5.9-move-a-shard/steps.sh:move}}
```

You should see something like:

```text
{{#include ../../labs/5.9-move-a-shard/sample/move.txt}}
```

The control plane's record already names the destination.
In `shard moves`, `LEADER` is still the member the group reports leading, and `REASON` marks the move as an operator's.
The group's leader has the wish and has yet to carry it out.
The publish is acknowledged meanwhile.
If your hand-over has already landed, you see `no moves in progress` instead.

Wait for it to land, then ask for the same move again:

```sh
{{#include ../../labs/5.9-move-a-shard/steps.sh:landed}}
```

You should see something like:

```text
{{#include ../../labs/5.9-move-a-shard/sample/landed.txt}}
```

The refusal is `already_leader` from the table above.

Now drain the broker you moved leadership to:

```sh
{{#include ../../labs/5.9-move-a-shard/steps.sh:drain}}
```

You should see something like:

```text
{{#include ../../labs/5.9-move-a-shard/sample/drain.txt}}
```

The broker is `draining` and no longer eligible.
`placement plan` shows what placement would write next, so your rows may differ, or be gone already.
Here shard 0, which the broker leads, gets a new preferred leader.
In the other two, the plan is `raft_replace`: a swap of one member for the broker outside the set.

Wait until no shard names the broker and no group is still changing its members:

```sh
{{#include ../../labs/5.9-move-a-shard/steps.sh:drained}}
```

You should see something like:

```text
{{#include ../../labs/5.9-move-a-shard/sample/drained.txt}}
```

Every shard still has two copies, on the other two brokers.
The drained broker stays registered until you deregister it.

Look at the first terminal, where the program printed every step placement wrote.
You should see something like:

```text
{{#include ../../labs/5.9-move-a-shard/sample/host.txt}}
```

`raft_leader_landed` ends your move.
Every line is a write to the control plane's record, not a change to a group.
You may also see a swap placement made on a shard you did not touch, such as the first line here, and warnings while a new copy catches up.

Last, ask the brokers what the groups' leaders did:

```sh
{{#include ../../labs/5.9-move-a-shard/steps.sh:group-steps}}
```

You should see something like:

```text
{{#include ../../labs/5.9-move-a-shard/sample/group-steps.txt}}
```

`add_learner` is the new copy joining without a vote, and `change` is a change of voters.
`placed_transfer` is a hand-over to the preferred leader.
`transfer`, if you see it, is a leader handing over because the target left it out.
The counts include steps from the cluster's start, and vary from run to run.

Press Ctrl-C in the first terminal, then run `rm to.txt` and the setup's cleanup commands.

You never changed a group yourself.
Each command only changed what the control plane wants, and the member leading each group carried it out through the group's log, one step at a time.

## The code

### The step for a target that leaves the leader out

This is the end of `next_step`, in `crates/server/felix-replication/src/raft/membership.rs`.
By this point the target's members are all in the membership, and its learners have caught up:

<!-- expect-end: successor(view, &target.voters) -->
<!-- expect: if target.voters.contains(&view.me) { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/membership.rs:207:225}}
```

Listing: A leader the target keeps changes the voters. One the target leaves out grows the set, then hands over.

What to notice:

- `view` is everything the leader read in one look. The function reads nothing else, so a new leader or a restart resumes with nothing to reconcile.
- The first branch is the ordinary change. openraft writes it as one entry, or as a joint membership and back when it swaps a voter.
- `grown` is the target plus this leader. It is written at the membership's own version, not the target's: only a membership whose voters are the target's carries its version.
- The last line is the hand-over. `successor` picks a voter of the target that holds the leader's whole log, and waits when there is none.
- No branch returns a set without `view.me`.

### When a leader hands over for placement

This is the second half of `placed_step`, in `crates/server/felix-replication/src/raft/group/placed.rs`.
`to` is the preferred broker's voter, and `live` holds the members that answered this leader lately:

<!-- expect-end: Some(Ok(to.clone())) -->
<!-- expect: let caught_up = |member: &MemberId| { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/group/placed.rs:181:204}}
```

Listing: A hand-over for placement needs every voter caught up. An operator's needs a majority.

What to notice:

- `caught_up` asks two things of a member: that it answered lately, and that its log is within the lag threshold of the leader's.
- `Held::Lagging` is rule 3, and `Held::Degraded` is rule 4.
- `preferred.by_operator` is the exception. The majority it counts includes this leader and the destination, so those voters could elect again whether or not the hand-over lands.

### Who may report a group's voters

This is `may_report_voters`, in the control plane, in `services/felix-controlplane-service/src/model/shard/raft_target.rs`:

<!-- expect-end: } -->
<!-- expect: pub(crate) fn may_report_voters(&self, node_id: &str, voters: &BTreeMap<String, u64>) -> bool { -->
```rust
{{#include ../../../felix-src/services/felix-controlplane-service/src/model/shard/raft_target.rs:168:185}}
```

Listing: A voter report counts only from a broker the target names, under the copy it reports.

What to notice:

- `voters` maps each broker to a copy id. A reporter that is not in its own report is refused on the first line.
- With a target stored, the reporter must be a member of that target under the same copy id.
- With no target, the reporter must still be in the set, and the voters already held must name it. A broker that has left the set fails `raft_set().contains`.

## What goes wrong if you get this wrong

A leader that removes itself would go on leading a group it is not a voter of, on a lease that rests on acknowledgements from a set it has left.

Promote a learner that is behind and the new set's majority may need that member.
Every commit then waits for it to catch up, and the shard stalls for as long as that takes.

Switch the voters in one step and a majority of the old set and a majority of the new can share no member.
So each could elect a leader in the same term, and each leader could commit.

Hand over with a voter down and you have a group of three with two left.
If the successor fails during the hand-over, one member remains, and it cannot elect itself.

## Proving it

The decision has one test for each of its rules, in `crates/server/felix-replication/src/raft/tests/membership.rs`.
They build a `View` by hand and ask for the next step, so they need no group and no network:

```sh
cargo test -p felix-replication --features raft --lib raft::tests::membership::
```

`a_learner_behind_is_not_promoted` covers the wait before a promotion.
`no_change_ever_leaves_the_leader_out` tries every set of up to four members as the voters and as the target, and checks that no change it is given leaves the leader out.

The driver and the hand-over rules are tested in `raft/tests/driver.rs`, and the step writers against real groups in `raft/tests/change.rs`:

```sh
cargo test -p felix-replication --features raft --lib raft::tests::driver::
cargo test -p felix-replication --features raft --lib raft::tests::change::
```

`a_degraded_group_keeps_its_leader` is rule 4.
`an_operator_move_is_handed_over_with_a_voter_down` is its exception.

**Try breaking it.**
In `next_step`, let the leader change the voters straight to the target, whether or not the target keeps it:

```rust,broken
if true {
```

Before you run it, predict what a leader of a one-copy shard does when it is told to move.

Run the membership tests again.
Four fail:

- `a_leader_the_target_leaves_out_grows_then_transfers`
- `a_group_of_one_moves_by_growing_first`
- `a_transfer_goes_only_to_a_voter_holding_the_whole_log`
- `no_change_ever_leaves_the_leader_out`

The second answers the prediction.
The test expects the voters to grow to `a` and `b`.
The decision now asks for a membership of `b` alone, at once.
That would hand the whole group to the new copy and drop the only member that leads it.
Revert the change when you are done.

**What an operator would see.** A move that never happens. The driver checks the rule again before it writes, and the step writer checks it a third time, so the step is not written. `felix_broker_raft_membership_refusals_total` would count it under `broken`, `felix_broker_raft_membership_stuck` would rise, and the broker would log the reason as an error. The rule is checked three times because one mistake in one place should not be enough.

The rules also have a TLA+ model, `docs/formal/FelixRaftPlacement.tla`.
Its configurations each remove one rule and show the record that is lost.
[TLA+ models](../part9/tla-models.md), in Part 9, explains what such a model checks.

## Operating notes

### Drain a broker before you remove it

<div class="in-production">

**In production:** drain a broker, then wait until no shard names it as leader or as follower, before you remove it. See [Removing a broker](https://docs.getfelix.dev/deployment/scaling/#removing-a-broker).

**Why:** A drain replaces the broker's copies while it still serves. A broker that leaves without a drain runs each of its shards one copy short until the restore delay passes.

</div>

## Further reading

- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Membership", "The driver", "Leaders follow placement" and "Where a target comes from": every rule, with the model configuration behind it.
- [Control plane](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/control-plane.md), "Raft shards": what placement writes for each event, and each refusal.
- [Adding, draining and removing brokers](https://docs.getfelix.dev/deployment/scaling/) and [Moving shards](https://docs.getfelix.dev/deployment/moving-shards/): the operator's commands. Parts of both pages are out of date at this release.
- [In Search of an Understandable Consensus Algorithm](https://raft.github.io/raft.pdf), by Diego Ongaro and John Ousterhout (2014), section 6: joint consensus.

## What comes next

Every shard on a broker runs one of these groups, each with a leader to elect and followers to hear from.
[Thousands of groups per broker](thousands-of-groups.md) shows how a broker runs that many without a timer for each.
