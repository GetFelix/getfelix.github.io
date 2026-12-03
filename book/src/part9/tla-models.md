# TLA+ models

> What do the models check, and why does a counterexample change the code, not the spec?

*Terms used here:* [Raft](../appendices/glossary.md#raft), [term](../appendices/glossary.md#term), [leader](../appendices/glossary.md#leader), [follower](../appendices/glossary.md#follower), [vote](../appendices/glossary.md#vote), [election timeout](../appendices/glossary.md#election-timeout), [lease](../appendices/glossary.md#lease), [committed](../appendices/glossary.md#committed), [idempotent producer](../appendices/glossary.md#idempotent-producer).

## The short answer

A TLA+ model is a small state machine written as maths, with a few variables, a start state, and the steps that may change them.
Next to it are the properties that must be true in every state the machine can reach.
A program called TLC visits every reachable state, within bounds the model sets, and either finds a state that breaks a property or reports that none exists.

We keep Felix's models in `docs/formal/`, one module per rule that Felix adds around Raft.
Each module comes with configurations, and some of those are **twins**, the same model with one rule turned off.
A twin must fail, with a named property, or the check fails. That proves the model can see the bug the rule prevents.

The models state what Felix promises, such as "no two brokers pass the lease check at once".
When TLC finds a way to break such a promise, we keep the promise and add a rule to the design.
The code then builds the rule, and the old behaviour stays behind as a twin that must keep failing.

## How it works

### A model is a small state machine

A test may meet a race once in a million runs.
To TLC that race is one more path to walk, because at every state any action whose conditions hold may be the next one.

TLA+ is Leslie Lamport's specification language, built on the logic he set out in [The Temporal Logic of Actions](https://lamport.azurewebsites.net/pubs/lamport-actions.pdf) (1994).
You write the machine as a TLA+ module.
It declares **variables**, which together are the state, and `Init` says what they hold at the start.
Each **action** is a formula over the current state and the next one, saying when a step may happen and what it changes.
`Next` is the choice of any one action, and `Spec` is `Init` followed by any number of `Next` steps.
What you want to be true goes in an **invariant**, a formula over one state which must hold in every state `Spec` can reach.

TLC can only visit every state if there are finitely many, so a model stays finite only by being small.
Its sizes are **constants**, set in a configuration file, a `.cfg` next to the `.tla`.
The configuration also names the invariants to check, and a `SYMMETRY` set that tells TLC that brokers `a`, `b` and `c` are interchangeable, so it checks each shape of state once.
TLC then walks every reachable state until one breaks an invariant, and there it stops and prints the path that got there, step by step.
That path is a **counterexample**, or a trace.

Time has no end, so `FelixRaftLease.tla` keeps ages, not clock readings.
An age stops growing at a value called `Old`, past which no rule can tell two ages apart, which leaves the state space finite however long a run lasts.

### What Felix models

No single module covers the whole Raft engine.
Each `FelixRaft*` module models one part of it and leaves most of Felix out, and most say what in a comment headed "Abstracted" or "Not modelled".
The table names each module, what it checks, and the main things it leaves to other modules.

| Module | What it checks | What it leaves out |
| --- | --- | --- |
| `FelixRaft` | One group on Felix's segment log: elections, the commit rule, the adapter's fsync rules, snapshots | Membership changes, the lease, lost disks |
| `FelixRaftElect` | That an election settles once a majority stays connected, with pre-vote and random timeouts | Safety, which the others check |
| `FelixRaftLease` | The leader lease of [Terms, leases and fences](../part5/terms-leases-and-fences.md) | Storage, membership, snapshots, pre-vote; an election is one step |
| `FelixRaftWritten` | Acknowledging a `Quorum` write once a majority has it written, with crashes and power cuts | Snapshots, the subscriber, the lease |
| `FelixRaftMembership` | Joint consensus and the write fence around membership entries | Storage, crashes, snapshots, the lease |
| `FelixRaftIdentity` | That a wiped or restored copy cannot vote under the id that made a promise | Purges; the log is on disk when appended |
| `FelixRaftPlacement`, `FelixRaftFirstForm`, `FelixRaftFormedSet` | Voter sets that follow the control plane's placement, first forming, lost disks | Offsets after a lost directory |
| `FelixRaftReform`, `FelixRaftRestore`, `FelixRaftRestoreRepeated` | [Re-forming a group](../part5/re-forming-a-group.md), and offsets across restores from backup | Storage is a log cut to any prefix; an election is one step |
| `FelixRaftReads`, `FelixRaftSessions` | That a read sees every write answered before it began, and that subscribers and group commits stay correct after a leader is deposed | Nothing new: they extend `FelixRaft` and add only the read and the sessions |
| `FelixRaftStreamPurge` | Purging a stream's log below a head trim, and installing a snapshot | Terms and votes: one global log |
| `FelixRaftIdempotent`, `FelixRaftBatch` | [Idempotent producers](../part4/idempotent-producers.md) across a change of leader, and batches cut by one | Disks, crashes, the lease, payloads |
| `FelixRaftCond` | Conditional publishes | Disks, crashes, snapshots, client retries |
| `FelixRaftGroups` | The consumer-group table every member folds from the log | Elections and replication, visibility timeouts |
| `FelixRaftCache` | The cache shard's state machine and its snapshots | Raft itself, reduced to one growing log |
| `FelixRaftSleep` | Sleep and wake of idle groups, deferred to a later release | Nothing here gates 0.8 |

Two modules, `FelixCrossShardCommit` and `FelixHeadTrim`, model designs that are not built at this tag.
A few others in the directory describe paths this book does not teach, and the README says which are retired.

### Twins: proving the model sees the bug

A model that passes might be right, or it might be unable to reach the state that would break it.

So we write Felix's rules as switches.
`FelixRaftIdempotent.tla` has a constant `TableFromLog`.
When it is `TRUE`, the leader reads its producer table from its own log, as the broker does.
When it is `FALSE`, the leader keeps the table in memory and starts it empty when it wins a term.
`FelixRaftIdempotent.cfg` sets it `TRUE` and must pass.
`FelixRaftIdempotentMemory.cfg` sets it `FALSE`, and must violate `NoDuplicate`: TLC must find a resend to the next leader written a second time.
That is the mistake [Idempotent producers](../part4/idempotent-producers.md#what-goes-wrong-if-you-get-this-wrong) describes.

We name a twin for the rule it drops or the bug it lets in: `FelixRaftReadsNoRound.cfg`, for example, reads without asking a majority.

You will also meet a third kind of configuration, the **witness**, whose name has `Reach` in it.
Its invariant says that something never happens, such as `NeverFinishesACut`: no batch cut by a change of leader is ever finished by a resend.
TLC must break it, because breaking it is the proof that the model reaches that case at all.

`scripts/check_tla.sh` holds every configuration to the outcome it declares, either `pass`, or `violates` and one invariant's name.
A twin that stops failing therefore fails the check, and so does a twin that fails on a different invariant.
In the script's words, a violation that quietly turned into a pass "would be a model that stopped saying anything".

```mermaid
flowchart TD
    M["FelixRaftLease.tla<br/>variables, actions, invariants"] --> P["FelixRaftLeaseRestart.cfg<br/>vote hold on"]
    M --> T["FelixRaftLeaseRestartForgets.cfg<br/>RestartForgetsWindow = TRUE"]
    P --> TLC1["TLC: every reachable state"]
    T --> TLC2["TLC: every reachable state"]
    TLC1 -->|"declared: pass"| OK1["no state breaks LeaseExclusive"]
    TLC2 -->|"declared: violates LeaseExclusive"| OK2["a trace where two brokers<br/>pass the lease check"]
```

<p class="figure-caption">One module, two configurations, two declared outcomes. Either outcome changing fails the check.</p>

### One invariant, walked through: the lease

A restart can make a follower forget a promise that a leader is still counting on.
In the lease of [Terms, leases and fences](../part5/terms-leases-and-fences.md#the-lease), a follower that takes a message from its leader promises not to vote for anyone else for one election timeout.
While a majority is still inside that promise, the leader may answer a `Leader` write from its own log.
Because that promise lives in memory, a restart loses it, so a restarted member grants no vote for one election timeout, and here is that rule in the model.

For its state, the model keeps two ages per broker: `heardAge`, how long ago it took a leader's message, and `startAge`, how long ago it started.
Per leader and follower, `ackAge` is how long ago the leader handed off the newest message that follower answered.
The lease check is `GroupLease(l)`.
It asks that `l` lead a term it has not given up, that it was not suspended less than one lease ago, and that the newest hand-off a majority has answered be younger than `Lease`.

The invariant, `LeaseExclusive`, says no two brokers pass the lease check in the same state.
Every state is one instant of real time, so this is "never two leases at once".

Three actions matter here.
`RecvApp` is a follower taking a leader's message, and it sets that follower's `heardAge` to 0.
`Restart` sets `startAge` to 0 and, with `RestartRenewsFollowed` off as in these configurations, sets `heardAge` to `Old`, so the promise is gone from memory.
`Elect` lets a candidate win a term with a majority, if every voter in it passes `MayGrant`, shown in [the code](#the-code) below.
`MayGrant` refuses inside the window (`InWindow`), and it also refuses for one election timeout after a start (`JustStarted`), unless the constant `RestartForgetsWindow` is `TRUE`.

`FelixRaftLeaseRestart.cfg` has three brokers, two terms, one restart, a lease of 2 and an election timeout of 4, and must pass.
Its twin, `FelixRaftLeaseRestartForgets.cfg`, is the same with `RestartForgetsWindow = TRUE`, and must violate `LeaseExclusive`.
In words, a trace that breaks it runs like this:

1. Broker `a` wins term 1 with `b`'s vote.
2. `a` sends `b` a heartbeat, and `b` takes it. `b` has promised `a` an election timeout.
3. `a` takes `b`'s answer. `a` and `b` are a majority, so `a`'s lease check passes.
4. `b` restarts. Its promise was in memory, and is gone.
5. `c`, which never heard `a`, stands for term 2. `b` is not in a window, and with the hold off it grants. `c` wins with `b` and itself.
6. `c` sends `b` a heartbeat, `b` takes it and answers, and `c` takes the answer. `c`'s lease check passes.

Meanwhile `a` has heard nothing of term 2, and its lease check still passes.
That makes two brokers passing at once, which breaks `LeaseExclusive`.
No clock had to tick, because a restart is enough.

```mermaid
sequenceDiagram
    participant A as a, leader of term 1
    participant B as b
    participant C as c
    A->>B: heartbeat
    B-->>A: answered: a's lease holds
    Note over B: restarts, forgets its promise
    C->>B: vote for me, term 2
    B-->>C: granted (no hold)
    C->>B: heartbeat, term 2
    B-->>C: answered: c's lease holds
    Note over A,C: a and c both pass the lease check
```

<p class="figure-caption">The trace TLC can find for FelixRaftLeaseRestartForgets.cfg, read from the model's actions.</p>

The model found this gap before the code had a rule for it.
[Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), under "The TLA+ model", lists it as issue #2307, one of six holes the first run of these modules found in the design.
We put the fix in the design and the code, not the model: it is the node layer's **vote hold**, built in `Group::open` and `Group::dispatch`.

### Keeping the model and the code together

Model checking proves the model is consistent.
It does not prove the model still describes the code, and we tie the two together in four ways, none of them automatic proof.

The first is that every configuration has a comment starting `Evidence:` that names the tests establishing what its constants assume.
`FelixRaftIdempotent.cfg` names `a_batch_resent_to_the_next_leader_is_not_written_again` and two more.
A twin that models behaviour the code does not have says `Evidence: none` and why.
`scripts/check_spec_evidence.py` fails when a cited test no longer exists, though its own docstring is plain about the limit: a test can keep its name while its assertions change.

Second, names run in both directions.
The code names the model, as when `raft/lease.rs` opens by saying its rules are the ones `FelixRaftLease.tla` checks, and the vote hold in `raft/group.rs` cites the model's `MayGrant`.
Tests name the model's switches too: `a_restarted_leader_grants_no_other_candidate` explains itself by `RestoreOwnLead` and `MayGrant`.

Third, there are review rules.
Before the pull request that builds a rule is labelled reviewed, certain configurations must pass and certain twins must still fail, and per-shard Raft's model section lists both for each rule.

The last is the pairing check, `scripts/check_spec_pairing.py`.
It fails a pull request that changes a listed code path without changing a `.tla` or `.cfg` beyond comments, unless a commit or the description carries a `Spec-Unaffected:` line saying why.
At this tag its list does not include the Raft engine's code under `raft/`, so for the models in this chapter the first three are what hold.

**Why the code changes, not the spec.**
An invariant is a promise to users, and `LeaseExclusive` is the reason a `Leader` acknowledgement means anything.
If TLC breaks it and we weaken the invariant until it passes, all we have done is make the model agree with a broken design.
So the design gains a rule, the model gains a switch for it, the code builds it, and the configuration without the rule becomes a twin that must keep failing.
The scripts record why this matters.
Once, a model went on describing a design the code no longer had.
CI pinned the resulting violation as expected for three weeks, and an issue was filed proposing work the code did not need.

A declared violation can also pin a finding the design has not yet acted on, and the script holds it to its invariant the same way.

### Running TLC

`task tla:check` runs every configuration through `scripts/check_tla.sh`, which fetches the TLA+ tools at a pinned release and checksum, v1.7.4.
It needs Java, Docker or Podman.
If you only want some configurations checked, name them:

```sh
scripts/check_tla.sh FelixRaftLeaseRestart FelixRaftLeaseRestartForgets
```

To see a trace yourself, run TLC by hand from the felix checkout, and give it a scratch directory for its state files:

```sh
java -jar target/tla/tla2tools-v1.7.4.jar -deadlock -workers auto \
  -metadir /tmp/tlc -config docs/formal/FelixRaftLeaseRestartForgets.cfg \
  docs/formal/FelixRaftLease.tla
```

Without `-metadir`, TLC writes a `states/` directory beside the spec, and the README warns that it can reach gigabytes.
`TLA_COVERAGE=1` makes the script print how often each action fired, which shows a configuration reaches what it was written for.

In CI, a pull request checks the configurations its diff can affect that take ten minutes or less, plus the ones it changes, in one shard per 30 minutes of them.
A changed configuration over 30 minutes gets a job of its own.
A push to main checks every registered configuration.
The largest run nightly with a six-hour limit.
The configurations of the unbuilt cross-shard commit design run nightly in TLC's simulation mode, which the README is careful to call sampling, not proof.

## The code

### The invariant

<!-- expect-end: \A a, b \in Servers : a # b => ~(LeaseValid(a) /\ LeaseValid(b)) -->
<!-- expect: LeaseExclusive == -->
```text
{{#include ../../../felix-src/docs/formal/FelixRaftLease.tla:1021:1022}}
```

Listing: The promise the lease makes, as one formula over a state.

What to notice:

- It names no action and no order. TLC checks it in every reachable state, whatever path led there.
- `LeaseValid` is `GroupLease` in the configurations here. It reads the same things as `Lease::admit` in the code: the term led, the age of the newest answer from a majority, the void and the suspend check.

### The rule, as a switch

<!-- expect-end: \/ HoldExemptsAny /\ StoredLeader(v) # {} -->
<!-- expect: MayGrant(v, c) == -->
```text
{{#include ../../../felix-src/docs/formal/FelixRaftLease.tla:450:460}}
```

Listing: When voter `v` may grant candidate `c` its vote, with each rule a constant that a configuration can turn off.

What to notice:

- `~InWindow(v)` is the follower's promise. `VoteInWindow` turns it off, and `FelixRaftLeaseVoteInWindow.cfg` is that twin.
- `~JustStarted(v)` is the vote hold. `RestartForgetsWindow` turns it off.
- `HoldExemptsNamed` lets the leader the stored vote names through the hold. The code does the same, once, in `Hold::lets_through`.

### The rule, in the code

This is the start of `Group::dispatch`, in `crates/server/felix-replication/src/raft/group.rs`, after the pre-vote refusal:

<!-- expect-end: } -->
<!-- expect: let held = self.holds_votes(); -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/group.rs:1684:1712}}
```

Listing: A member inside its vote hold drops vote and pre-vote requests, except a vote from the leader its stored vote names.

What to notice:

- `holds_votes` is true until `hold.until`, which `Group::open` sets one `election_max` after the start, 2 seconds by default. A member with no stored vote has promised nobody and is not held.
- The request is dropped as unreachable, not refused, and the candidate asks again at its next timeout.
- Appends and transfers call `vote_may_change` here, since openraft is about to replace the stored vote that `lets_through` reads.

### The declared outcomes

<!-- expect-end: "FelixRaftIdempotentReachHeld violates NeverHeldByLaterLeader" -->
<!-- expect: "FelixRaftIdempotent pass" -->
```bash
{{#include ../../../felix-src/scripts/check_tla.sh:396:401}}
```

Listing: The idempotent producer model's configurations, each with the outcome TLC must give.

What to notice:

- Two pass, two twins break `NoDuplicate`, and two witnesses break invariants that say "never".
- `FelixRaftIdempotentRewrite` writes a cut batch's resend whole over the pieces already held, and TLC finds a piece committed twice.

## What goes wrong if you get this wrong

**A model with no twin.**
A pass from a model that cannot reach the bad state looks exactly like a pass from a correct one.

**A twin that fails for another reason.**
If the check accepted any violation, a twin could fail on a type error or a broken invariant nobody meant to test, and still count.
That is why `check_tla.sh` matches the invariant's name.

**A model that describes code that has since changed.**
Its traces are about a design nobody runs, and a pinned "expected" violation can tell readers Felix loses data it does not lose.

**Fixing the spec to match the code.**
Editing the invariant until TLC is quiet throws away the one thing the model knew.

**Trusting the bounds too far.**
Three brokers, two terms and one restart is a small world.
A pass says no bug exists within those bounds, and nothing about a bug that needs one more term or one more restart.
And TLC checks only the model, so a broker that does something the model's actions do not describe is outside every guarantee here.

## Proving it

The vote hold has its own tests, in `crates/server/felix-replication/src/raft/tests/lease.rs`, on small groups inside one process:

```sh
cargo test -p felix-replication --features raft --lib raft::tests::lease::
```

`a_restarted_member_holds_its_vote_after_a_leaders_term` restarts a whole group and checks that the followers drop vote and pre-vote requests, then take them after one election timeout.
`a_restarted_leader_grants_no_other_candidate` checks that a restarted leader stands again at once but grants nobody else.
`a_restarted_member_holds_its_vote_after_an_election_nobody_won` checks that a vote for a candidate that never led lets nobody through.

**Try breaking it.**
In `Group::dispatch`, turn the hold off, as the twin does:

```rust,broken
let held = false;
```

Before you run it, predict what a follower that restarted a moment ago says to a candidate asking for its vote.

Run the lease tests again, and the hold tests fail.
`a_restarted_member_holds_its_vote_after_a_leaders_term` panics with `took a vote request just after it started`, for the first follower it asks.
`a_restarted_leader_grants_no_other_candidate` panics with `the old leader took` the other broker's request.
`a_restarted_learner_beside_a_sole_voter_is_held` panics with `the learner took a vote request`.
Each request reached openraft, which answered it, where the hold would have dropped it.
You have just made, in Rust, the step `RestartForgetsWindow` allows in the model.
Revert the change when you are done.

**What an operator would see.** Nothing in normal running. We have the hold so that a restart is safe whatever the Raft engine does on its own. Without it, a follower that restarted a moment ago takes a vote request while the old leader's lease may still count on it. That step is what lets two brokers pass the lease check in the model's trace.

## Further reading

- [Formal models](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/formal/README.md): every module, every configuration and its outcome, "How CI checks the models" and "Running it". Parts of this page are out of date at this release.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "The TLA+ model": what each module had to show before its rule was built, and the six rules the first run found.
- [Testing](https://docs.getfelix.dev/architecture/testing/#tla-models), "TLA+ models": how the models sit beside the other test layers. Parts of this page are out of date at this release.
- [The Temporal Logic of Actions](https://lamport.azurewebsites.net/pubs/lamport-actions.pdf), Leslie Lamport (ACM TOPLAS, 1994): the logic TLA+ is built on, in which an action is a formula over a state and the next one.
- [Specifying Systems](https://lamport.azurewebsites.net/tla/book.html), Leslie Lamport's book on TLA+.

## What comes next

A model checks every path through a small design, but it says nothing about the bytes the code is handed.
[Fuzzing and conformance](fuzzing-and-conformance.md) turns to the inputs nobody thought to send, such as malformed frames, and to whether every client and deployment behaves the same.
