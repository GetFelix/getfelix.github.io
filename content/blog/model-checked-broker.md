+++
title = "How Felix finds its bugs before you do"
description = "Felix cuts the power on its own storage from a seed, keeps a broken twin beside each TLA+ model, has a second reader try to break each change, and treats a flaky test as a bug report. This post gives a real case from each, and the rule that ties them together."
date = 2026-12-18
slug = "model-checked-broker"
path = "blog/model-checked-broker.html"

[taxonomies]
topics = ["testing", "durability", "replication"]

[extra]
read_minutes = 10
card = "cards/model-checked-broker.svg"
+++

A power cut hits a Felix broker. The disk had written some pages of the newest log segment and not others: it lost one page in the middle and kept a later one. That is allowed, because a kernel can write dirty pages back in any order. When the broker came back up, it found a frame with a bad checksum followed by bytes that looked fine, decided the log was corrupt in the middle, and refused to start.

A seeded test found it first, by cutting the power on purpose, once per seed, over and over. This post covers four ways Felix tries to find bugs before anyone else does, with real cases from each, and one rule that runs through all of them: a check that cannot fail proves nothing.

## Pulling the plug from a seed

Felix's storage tests can run on an in-memory file system. Every file in it holds two copies of its bytes: what the page cache holds, which is what reads see, and what the last flush made durable. Directories keep the same pair for their entries. At any point a test can ask what a power cut would leave behind. A file keeps its flushed bytes plus whichever unflushed pages a seeded generator lets through, in any order, each whole, missing, or torn on a 512-byte sector. That is what the kernel is allowed to do. An unflushed rename comes back entirely or not at all. The same seed always gives the same cut, so a failure replays exactly.

Felix's rule for its logs is that a torn tail is repaired and damage in the middle is fatal. A broker that refuses to start is better than one that drops records it acknowledged. The rule only works if recovery can tell the two apart.

### A lost page in front of a kept one

Raft groups in Felix keep their entries in a frame log. The record log, which the control plane's metadata log uses, has a durable mark: a small file, written after each sync, that says how far the synced bytes reach. The frame log had no mark. Recovery could not tell bytes past the last sync from bytes in the middle of the log, so it treated any bad frame followed by good-looking bytes as interior corruption ([#3591](https://github.com/GetFelix/felix/issues/3591)).

<figure class="fig ck">
      <div class="stage"><svg class="ck-svg" viewBox="0 0 480 330" role="img" aria-labelledby="mc1-t"><title id="mc1-t">A power cut on the newest segment of a frame log. Pages 1 and 2 were synced, and the durable mark sits after page 2. Of the unsynced pages, page 3 was lost, page 4 reached the disk and page 5 was lost. Without a mark, recovery sees a bad frame followed by good bytes and refuses to open. With the mark, everything past it is an unfinished write, so recovery cuts it and opens.</title><g font-size="18"><g class="rough"><g transform="translate(14 8) scale(0.62)"><path class="tl-e" d="M84 178C114 176 122 146 108 128C99 116 104 102 114 102"/><path class="tl" d="M84 178C114 176 122 146 108 128C99 116 104 102 114 102"/><path class="cf" d="M30 80C14 108 11 160 20 188L86 188C96 160 94 110 72 80Z"/><path class="cw" d="M38 90C33 120 37 150 50 168C63 150 67 120 62 90C56 97 44 97 38 90Z"/><ellipse class="cf" cx="38" cy="187" rx="12" ry="6"/><ellipse class="cf" cx="64" cy="187" rx="12" ry="6"/><path class="cf" d="M20 52C19 38 24 29 31 24L27 6Q27 3 30 5L47 17Q50 16.5 53 17L70 5Q73 3 73 6L69 24C76 29 81 38 80 52C80 72 67 86 50 86C33 86 20 72 20 52Z"/><path class="ce" d="M32 21L30.5 11L41 18ZM68 21L69.5 11L59 18Z"/><path class="cw" d="M29 66C31 57 42 55 50 60C58 55 69 57 71 66C71 77 61 84 50 84C39 84 29 77 29 66Z"/><path class="cn" d="M45.5 60.5h9l-4.5 5z"/><path class="wh" d="M31 68L6 63M31 73L7 76M69 68L94 63M69 73L93 76"/><path class="hap" d="M31 47Q38 39 45 47M55 47Q62 39 69 47"/><path class="mo" d="M42 70Q50 79 58 70"/></g></g><path class="lna" d="M76 104C100 104 104 70 128 70"/><g class="rough"><rect class="metal" x="128" y="56" width="34" height="28" rx="4"/></g><path class="ln" d="M162 64h12M162 76h12"/><path class="bolt" d="M196 34l-14 30h12l-8 26 24-34h-12l8-22z"/><g class="rough"><rect class="note" x="240" y="18" width="222" height="70" rx="6" transform="rotate(-2 351 53)"/></g><g transform="rotate(-2 351 53)"><text x="351" y="48" class="hand" text-anchor="middle" font-size="22">cut at a seeded step,</text><text x="351" y="76" class="hand a" text-anchor="middle" font-size="22">keep any pages</text></g><text x="24" y="150" class="cap" font-size="14">NEWEST SEGMENT</text><g class="chw"><rect x="24" y="162" width="72" height="58" rx="5"/><text x="60" y="186" text-anchor="middle" font-size="15" class="mono">p1</text><text x="60" y="208" text-anchor="middle" font-size="13">synced</text></g><g class="chw"><rect x="106" y="162" width="72" height="58" rx="5"/><text x="142" y="186" text-anchor="middle" font-size="15" class="mono">p2</text><text x="142" y="208" text-anchor="middle" font-size="13">synced</text></g><g class="chg"><rect x="194" y="162" width="72" height="58" rx="5"/><text x="230" y="186" text-anchor="middle" font-size="15" class="mono">p3</text><text x="230" y="208" text-anchor="middle" font-size="13">lost</text></g><g class="chr"><rect x="276" y="162" width="72" height="58" rx="5"/><text x="312" y="186" text-anchor="middle" font-size="15" class="mono">p4</text><text x="312" y="208" text-anchor="middle" font-size="13">landed</text></g><g class="chg"><rect x="358" y="162" width="72" height="58" rx="5"/><text x="394" y="186" text-anchor="middle" font-size="15" class="mono">p5</text><text x="394" y="208" text-anchor="middle" font-size="13">lost</text></g><path class="lna" d="M186 148V236"/><text x="186" y="254" text-anchor="middle" font-size="13" class="mono a">mark</text><g class="badp"><rect x="24" y="272" width="212" height="38" rx="19"/><text x="130" y="296" text-anchor="middle" font-size="14" class="mono">no mark: refuse to open</text></g><g class="okp"><rect x="248" y="272" width="212" height="38" rx="19"/><text x="354" y="296" text-anchor="middle" font-size="14" class="mono">mark: cut the tail, open</text></g></g></svg></div>
      <figcaption><b>Figure 1</b>A lost page in front of a kept one. Without a mark, the bad frame at p3 looks like damage in the middle of the log. With one, everything past the last sync is an unfinished write.</figcaption>
    </figure>

The fix gave the frame log its own mark, `frames.mark`, with the same rules as the record log's ([PR #3593](https://github.com/GetFelix/felix/pull/3593)). It is written only after the sync it describes returns, so after a power cut it can lag behind the synced bytes but never run ahead of them. A truncation that cuts below it moves it back before anything is appended past the cut. At open, damage past the mark is an unfinished write and gets cut. Damage before it still refuses the open. Under `on_commit` fsync a record is acknowledged only after a sync covers it, so the repair never cuts an acknowledged record.

A power-cut test over random seeds can pass because no seed happened to produce the bad case. The new tests count the seeds that did, and fail if there were none:

```rust
assert!(
    reordered > 0,
    "{name}: no seed lost a page and kept a later one"
);
```

### A copy that did not match its source

The second bug showed up in CI on a pull request that had nothing to do with it ([#3594](https://github.com/GetFelix/felix/issues/3594)). A power-cut test for frame copies, `a_power_cut_leaves_the_copy_whole_or_absent`, failed once. A frame copy clones a closed log into a new directory, and the property is in the test's name: after a cut, the destination is either absent or a complete copy. Here it existed and opened with a different first index than the source.

The copy reads from a closed store, and closing is supposed to stop everything that writes to it. Old segment files are removed in the background, though, and `close` did not wait for removals already in flight. A removal could unlink a file after `close` returned, while the copy was reading the directory. The fix makes `close` wait for every in-flight directory change and keeps new ones from starting ([PR #3602](https://github.com/GetFelix/felix/pull/3602)). With the fix reverted, the new tests fail three times out of three.

In that run the difference fell below the log's purge point, so no live entry differed. A different cut could have changed entries a replica move depends on, which is why a single failure on an unrelated branch was treated as a bug.

## A model with a twin that must fail

The file system tests run real code. For the protocol above the code, Felix writes [TLA+](https://github.com/tlaplus/tlaplus) models and checks them with TLC, the model checker that ships with the language. TLC tries every order of steps a small model allows and checks a rule in every state it reaches. When a rule breaks, it prints the steps that broke it.

A pass on its own is weak evidence. A model can be too loose, or a rule can be one that nothing ever breaks, and TLC will report success either way. So the rules that matter come with twins: the same model with one guard taken out, which must fail. Each configuration CI checks is registered in `scripts/check_tla.sh` with the outcome it must produce, and a twin that starts passing fails the build:

```bash
"violates "*)
  invariant="${expect#violates }"
  # `violates liveness` expects a temporal property to fail; an action
  # property is named as an invariant is.
  pattern="(Invariant|Action property) $invariant is violated"
  if [ "$invariant" = liveness ]; then pattern="Temporal properties were violated"; fi
  if ! grep -qE "$pattern" <<<"$output"; then
    echo "   FAIL: expected TLC to violate $invariant"
```

More configurations are registered to fail than to pass. [An earlier post](/blog/checking-nothing.html) covers the times a passing check turned out to be checking nothing.

<figure class="fig ck">
      <div class="stage"><svg class="ck-svg" viewBox="0 0 480 292" role="img" aria-labelledby="mc2-t"><title id="mc2-t">A model and its twin. The model, SameIdGhost, checked in CI at two terms, has member incarnations on and must pass. The twin, SameIdGhostUnchecked, is the same model with incarnations off, and must violate AckedSurvive. If the twin ever passes, CI fails.</title><g font-size="18"><text x="24" y="30" class="cap" font-size="14">MODEL</text><text x="256" y="30" class="cap" font-size="14">TWIN</text><rect class="boxa" x="24" y="44" width="200" height="86" rx="8"/><text x="124" y="74" text-anchor="middle" font-size="14" class="mono a">SameIdGhost</text><text x="124" y="98" text-anchor="middle" font-size="14">incarnations on</text><text x="124" y="118" text-anchor="middle" font-size="13" class="m">guard kept</text><rect class="box" x="256" y="44" width="200" height="86" rx="8"/><text x="356" y="74" text-anchor="middle" font-size="14" class="mono">SameIdGhostUnchecked</text><text x="356" y="98" text-anchor="middle" font-size="14">incarnations off</text><text x="356" y="118" text-anchor="middle" font-size="13" class="m">guard removed</text><path class="lna" d="M124 134V158"/><path class="lna" d="M118 152l6 6 6-6"/><path class="lnb" d="M356 134V158"/><path class="lnb" d="M350 152l6 6 6-6"/><g class="okp"><rect x="24" y="164" width="200" height="36" rx="18"/><text x="124" y="187" text-anchor="middle" font-size="14" class="mono">must pass</text></g><g class="badp"><rect x="256" y="164" width="200" height="36" rx="18"/><text x="356" y="187" text-anchor="middle" font-size="14" class="mono">violates AckedSurvive</text></g><g class="rough"><rect class="note" x="96" y="222" width="288" height="52" rx="6" transform="rotate(1.5 240 248)"/></g><text x="240" y="256" class="hand" text-anchor="middle" font-size="22" transform="rotate(1.5 240 248)">twin passes? CI goes red</text></g></svg></div>
      <figcaption><b>Figure 2</b>A model and its twin. The pass means something only because the twin, one guard short, still finds the lost write.</figcaption>
    </figure>

### The member that came back under the same name

The control plane keeps its metadata in a Raft group, and its members were known by node id alone. If a member's disk was wiped and it rejoined under the same id, an old process of that member, still running with its old log and vote, could not be told apart from the new one. Two processes speaking for one member can elect two leaders, or leave a committed entry on fewer than a majority ([#2911](https://github.com/GetFelix/felix/issues/2911)).

The fix gives each member an incarnation, and every Raft message names the incarnation it is sent to and the one it is sent from ([PR #3596](https://github.com/GetFelix/felix/pull/3596)). The model, `FelixRaftPlacementSameIdGhost`, puts the old process in a spare slot under the same id. The full model runs for hours, so CI checks it at two terms, `FelixRaftPlacementSameIdGhostTwoTerms`, which must pass. Two twins sit beside it, and each must violate `AckedSurvive`, the rule that an acknowledged write survives:

- `SameIdGhostUnchecked` turns incarnations off. Its header says the code does not use this design and the twin exists to show why.
- `SameIdGhostClaimCounts` lets the rejoining member answer appends before its claim to the slot has committed. Its header names the test that holds that guard in the code, `a_claimant_answers_no_leader_until_its_claim_commits`.

That header ties the model to the code: if someone deletes the guard in the broker, the test named next to the twin fails.

### Fix the code, not the model

When TLC prints a counterexample, Felix fixes the code, or pins the violation with a twin and an issue that tracks it. Nobody edits the model until it agrees with the code or the docs.

Consumer groups show how that goes. Consumer group claims are held by the leader under a visibility lease, and the model for that design found a way the broker answered an ack wrongly ([#3595](https://github.com/GetFelix/felix/issues/3595)). A record is handed out and dead-lettered, and the group's cursor moves past it. An ack of that record is then treated as a duplicate and answered OK, with nothing written. A later redrive hands the record out again. The consumer was told it was settled and gets it a second time, which breaks `AckedStaysSettled`.

The issue traced the same path through four functions in the broker. The fix changes the code so an ack of a dead letter is refused instead of silently discarded. The model describes the new rule, and `FelixRaftGroupsAckDeadLetter`, the old behavior, stays registered as a twin that must violate `AckedStaysSettled`.

## A second reader who tries to break it

Some changes are not covered by any model or simulation. Token lifetimes in the control plane are one example. For those, the defense is a review whose job is to find a way the change breaks something.

[PR #3601](https://github.com/GetFelix/felix/pull/3601) fixed a real problem: a Felix token exchanged from a short-lived ID token could outlive it, and its refresh chain never ended, because every rotation gave the replacement a fresh 30 days. The first version of the fix made every refresh chain keep its first expiry.

Review turned up two problems before merge. A broker's node credential is also a refresh chain, with no ID token behind it, renewed for as long as the broker runs. A fixed end would have dropped every broker out of the cluster once its first refresh token ran out, 30 days later under the default setting. The change now gives a fixed end only to chains created by a token exchange.

The second problem was in the upgrade path. The new field is written only once every control-plane member runs a version that understands it, and the check for that read a cache local to the process. A member that has not answered since a restart counts as zero there. A control plane restarted while a peer was down would then store new chains without their end, and strip the end from fixed chains as it rotated them. The check now reads the group's agreed level once and uses it for the whole write. The first would have surfaced a month after a deploy, and the second only after a restart with a peer down.

## A flaky test is a bug report

A test that fails once and passes on retry is easy to wave off. In Felix's experience intermittent failures have often been real bugs, so a flake is treated as a bug report until someone shows what actually happened. [An earlier post](/blog/before-you-loosen-the-timeout.html) has more cases. The two here turned out to be test bugs.

### A delivery that only looked lost

A test proves that a subscriber catching up from the log and rejoining the live stream sees each offset exactly once. It timed out once in CI, which could have meant a lost delivery at the rejoin ([#3604](https://github.com/GetFelix/felix/issues/3604)). Looping it reproduced the failure three to five times in 2,000 runs. In every failing run the reader had already seen offsets 0 through 10, once each and in order, and was waiting for 11, with the clock at 5.011 seconds after about 50 microseconds of real time.

The test runs on Tokio's paused clock, which jumps ahead whenever the runtime has nothing to do. The log's appends run on a thread of their own, which Tokio cannot see. While the test waited for an append, the runtime looked idle, so the clock jumped straight to the reader's five-second deadline. The fix is in the test only ([PR #3606](https://github.com/GetFelix/felix/pull/3606)): a helper keeps a blocking task in flight until the append returns, and a blocking task in flight stops the clock from jumping.

```rust
async fn clock_held<T>(work: impl std::future::Future<Output = T>) -> T {
    let (done, wait) = std::sync::mpsc::channel::<()>();
    let held = tokio::task::spawn_blocking(move || {
        let _ = wait.recv();
    });
    let out = work.await;
    drop(done);
    held.await.expect("held");
    out
}
```

The helper has its own test, which waits 20 ms on a plain thread against a 5-second timer and fails if the helper does nothing. After the fix: no failures in 4,000 runs.

### A test that never tested its name

`a_roll_during_an_fsync_keeps_the_bound_at_what_it_covered` failed once with "the sync never reached its fsync" ([#3608](https://github.com/GetFelix/felix/issues/3608)). It was a race in the setup. The segment had already rolled before the test held fsyncs, and a roll starts a flush of its own. When that flush got there first, the test's explicit sync had nothing left to do. So even on the runs where it passed, the test never rolled a segment during a held fsync, which is the one thing its name promises. A 200 ms delay before the hold made the old test fail every time. The fix starts from a state where the roll has to happen during the hold, and asserts that it has not happened yet ([PR #3609](https://github.com/GetFelix/felix/pull/3609)).

In both cases the timeout stayed where it was. Raising it would have hidden the first problem and done nothing for the second.

## Revert the fix and watch the test fail

One rule shows up in every case above: a regression test that passes without the fix proves nothing. For concurrency and durability fixes, the fix is reverted, the new test is run and seen to fail, and then the fix goes back in. Each pull request says what it saw:

- Without the mark, all three power-cut tests and the unit test fail. Without the truncation rewind, the truncation test fails.
- With the copy fix reverted, the new tests fail three times out of three.
- Each part of the token fix has a test that fails with that part reverted.
- The clock helper's test fails when the helper does nothing. The roll test's old version fails every time with the delay added.

The trap is a test that still passes because it is not running what you think. Felix's cluster tests start a prebuilt broker binary, and running only that crate's tests does not rebuild it. Revert a fix in the broker, run the cluster test, and it passes, because it is still running the old binary with the fix in it. The broker has to be rebuilt before the revert means anything.

## What none of this covers

The in-memory file system follows the kernel's rules for what a power cut may leave, and it allows more outcomes than a journaling file system does. A bug in a real file system or in the kernel is outside it. TLC is exhaustive only inside the small bounds a model sets. Review catches what the reviewer thinks to look for. Felix also runs real broker processes over real disks and QUIC with faults injected ([cluster harness](https://github.com/GetFelix/felix/blob/main/docs/cluster-harness.md), [history checker](https://github.com/GetFelix/felix/blob/main/docs/history-checker.md)), and those runs sample far fewer schedules.

## Try it

You need Docker, or Podman with the `docker-compose` provider. This runs a control plane, a broker and development credentials, from the [quickstart](https://docs.getfelix.dev/getting-started/quickstart/):

<pre class="code" data-lang="Shell" tabindex="0"><code><span class="tok-f">curl</span> -fsSLO https://raw.githubusercontent.com/GetFelix/felix/main/compose.yaml
<span class="tok-f">docker</span> compose up -d
<span class="tok-f">docker</span> compose logs felix-dev-ready</code></pre>

The last command prints the connection settings. Then subscribe in one terminal and publish from another:

<pre class="code" data-lang="Shell" tabindex="0"><code><span class="tok-f">docker</span> compose run --rm felixctl sub orders
<span class="tok-f">docker</span> compose run --rm felixctl pub orders <span class="tok-s">'hello'</span></code></pre>

Felix is an open-source replicated log written in Rust. The models are in [`docs/formal/`](https://github.com/GetFelix/felix/tree/main/docs/formal), with a README that says what each configuration must do. Pick a small twin such as `FelixRaftGroupsAckDeadLetter`, put its guard back, and watch it pass. Then take the guard out of the code and watch the test named in its header fail.
