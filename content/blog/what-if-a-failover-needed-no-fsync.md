+++
title = "What if a failover needed no fsync?"
description = "Felix's per-shard Raft pays for a failover in disk writes: two fsyncs for every vote, and a rotated identity after a power cut. What if a voter signed its vote for the next leader in advance, and a replica wrote down how far it had vouched?"
date = 2026-12-13T12:00:00
slug = "what-if-a-failover-needed-no-fsync"
path = "blog/what-if-a-failover-needed-no-fsync.html"

[taxonomies]
topics = ["replication", "durability", "architecture"]

[extra]
read_minutes = 12
card = "cards/what-if-a-failover-needed-no-fsync.svg"
+++

A broker dies and the shards it led need new leaders. In Felix every shard is its own Raft group, so a broker with 2,000 leaderships leaves 2,000 groups looking for one. Nothing is wrong with the data. The surviving brokers hold everything. What slows the recovery is the disk, because Raft requires a vote to be durable before it is given, and durable means an fsync.

This post explores two changes that would take the disk out of that path: a vote signed ahead of time, and a replica that writes down how far it has vouched so it can keep its seat after a power cut. Neither is built. Both are proposals, and both touch the part of a consensus protocol where a small mistake loses acknowledged data, so most of this post is about why they would be safe and what has to be checked before anyone writes code. The proposal is tracked in [issue #3825](https://github.com/GetFelix/felix/issues/3825).

## What a failover costs today

In Raft a node may vote once per term, and it must remember that vote across a restart. If it forgot, it could vote twice in the same term after a crash and two leaders could win. So every vote is written to disk before the answer leaves. In Felix a vote is a small ballot file per shard, written whole and renamed into place, which costs two fsyncs: one for the file and one for its directory. A candidate saves its own vote the same way, so each election costs at least four fsyncs across two disks.

When a broker dies, every group it led has members that reach their election timeout in the same second. If the disk cannot take that round of ballots within the timeout, the timeouts fire again and add more ballots. So each broker bounds how many of its members are in an election at once, 64 by default, and lets the bound grow while elections keep winning. The [per-shard Raft design page](https://github.com/GetFelix/felix/blob/main/docs/per-shard-raft.md) has a deterministic model of it: two surviving brokers, one disk each saving one vote at a time, 5 ms per fsync.

| Groups | Fsyncs per vote | Bound | All led | Elections |
|---|---|---|---|---|
| 500 | 2 | 64 | 6.9 s | 646 |
| 2,000 | 2 | 64 | 22.6 s | 2,347 |
| 2,000 | 4 | 64 | 42.7 s | 2,207 |
| 2,000 | 2 | none | 54.8 s | 8,872 |

These are modelled numbers on a mock clock, not a measured cluster. The page's own reading is that with the bound a group takes about one election, and the time to all led is the time the disks take to save two votes per group. The disk is the whole cost.

There is a second place where the disk sets the price. A broker running with `periodic` or `none` fsync does not wait for the disk before it acknowledges, and a `Quorum` stream on such a broker is acknowledged once a majority has written the entry, not synced it. That is fast, and on Linux it survives a process crash, but a power cut can take a written tail. A replica that lost a tail it had already vouched for must not keep voting as if nothing happened.

Felix's answer today is identity rotation. After a power cut on a relaxed run, the broker starts under a new storage id and every copy on its disk comes back under a new copy id that has never voted. Each copy rejoins as an empty learner and copies its shard again. It is simple and safe. It costs a lot of seats: one broker's power cut turns all its voters into learners at once. If two of three brokers lose power, every group they share has one voter left, and each stays closed and acknowledges nothing until an operator runs `plan` and `apply` to re-form it, even when no acknowledged record was lost.

## What if the votes were signed in advance?

Raft's rule is that a vote is durable before it is given. It does not say when the vote is written, only that it is written before the answer. So what if a voter wrote some votes early?

A pledge is a vote for the next term, recorded before anyone asks for it. While follower V follows leader L in term T, V durably records a pledge: term T+1, candidate S, where S is a designated successor for this group. The leader, or placement, picks S from the caught-up voters. Across all the groups one broker leads, successors are spread so that if the broker dies its leaderships split evenly over the survivors. The designation travels on the coalesced heartbeat each peer already receives.

V writes the pledges for every group on its disk in one journal, one fsync, in the background, long before any failure. When L's broker dies, S stands at once. It does not wait for a random timeout or a place in the election queue. Each voter runs Raft's ordinary up-to-date check on S's log. If S passes, V grants the vote from the pledge it already holds, with no write. One coalesced vote request per peer broker can carry every group. Instead of two fsyncs per group per vote, the election takes about the election timeout plus a round trip.

<figure class="fig ck">
      <div class="stage"><svg class="ck-svg" viewBox="0 0 460 310" role="img" aria-labelledby="pv1-t"><title id="pv1-t">Two panels. Top, today: after broker B dies, votes for each group wait in a line at one disk, two fsyncs each, 64 elections at a time, while a cat waits. Bottom, pledged: the successor cat already holds a signed pledge for term 8 from before the failure, and says: Already signed. No fsync at election time.</title><g font-size="18"><text x="12" y="22" class="cap" font-size="12">TODAY</text><g class="rough"><rect class="box" x="14" y="52" width="58" height="56" rx="4"/></g><path class="bolt" d="M46 46l-14 24h11l-6 22 20-30H45l8-16z"/><text x="43" y="126" class="m" font-size="13" text-anchor="middle">broker B</text><rect class="paper" x="96" y="74" width="26" height="32" rx="3"/><path class="lnm" d="M101 84h16M101 91h16M101 98h10"/><rect class="paper" x="126" y="76" width="26" height="32" rx="3"/><path class="lnm" d="M131 86h16M131 93h16M131 100h10"/><rect class="paper" x="156" y="74" width="26" height="32" rx="3"/><path class="lnm" d="M161 84h16M161 91h16M161 98h10"/><rect class="paper" x="186" y="76" width="26" height="32" rx="3"/><path class="lnm" d="M191 86h16M191 93h16M191 100h10"/><rect class="paper" x="216" y="74" width="26" height="32" rx="3"/><path class="lnm" d="M221 84h16M221 91h16M221 98h10"/><text x="170" y="60" class="m" font-size="13" text-anchor="middle">votes wait in line</text><g class="rough"><rect class="metal" x="264" y="64" width="70" height="52" rx="4"/></g><text x="299" y="85" class="mono" font-size="13" text-anchor="middle">disk</text><text x="299" y="104" class="mono" font-size="12" text-anchor="middle">2 fsyncs</text><path class="lnm" d="M246 92h14"/><g class="rough"><g transform="translate(352 22) scale(0.5 0.5)"><path class="tl-e" d="M84 178C114 176 122 146 108 128C99 116 104 102 114 102"/><path class="tl" d="M84 178C114 176 122 146 108 128C99 116 104 102 114 102"/><path class="cf" d="M30 80C14 108 11 160 20 188L86 188C96 160 94 110 72 80Z"/><path class="cw" d="M38 90C33 120 37 150 50 168C63 150 67 120 62 90C56 97 44 97 38 90Z"/><ellipse class="cf" cx="38" cy="187" rx="12" ry="6"/><ellipse class="cf" cx="64" cy="187" rx="12" ry="6"/><g transform="translate(0 -2)"><path class="cf" d="M20 52C19 38 24 29 31 24L27 6Q27 3 30 5L47 17Q50 16.5 53 17L70 5Q73 3 73 6L69 24C76 29 81 38 80 52C80 72 67 86 50 86C33 86 20 72 20 52Z"/><path class="ce" d="M32 21L30.5 11L41 18ZM68 21L69.5 11L59 18Z"/><path class="cw" d="M29 66C31 57 42 55 50 60C58 55 69 57 71 66C71 77 61 84 50 84C39 84 29 77 29 66Z"/><path class="cn" d="M45.5 60.5h9l-4.5 5z"/><path class="wh" d="M31 68L6 63M31 73L7 76M69 68L94 63M69 73L93 76"/><path class="cw" d="M30 45Q38 37 46 45Q38 50 30 45ZM54 45Q62 37 70 45Q62 50 54 45Z"/><circle class="cp" cx="40" cy="45" r="3.4"/><circle class="cp" cx="64" cy="45" r="3.4"/><path class="lid" d="M29 42Q38 37 47 43M53 43Q62 37 71 42"/><path class="mo" d="M43 70Q50 77 58 69"/></g></g></g><text x="392" y="122" class="m" font-size="13" text-anchor="middle">64 at a time</text><path class="lnm dash" d="M8 158H452"/><text x="12" y="182" class="cap" font-size="12">PLEDGED</text><g class="rough"><rect class="box" x="14" y="212" width="58" height="56" rx="4"/></g><path class="bolt" d="M46 206l-14 24h11l-6 22 20-30H45l8-16z"/><text x="43" y="286" class="m" font-size="13" text-anchor="middle">broker B</text><g class="rough"><rect class="paper" x="100" y="226" width="120" height="46" rx="4"/></g><text x="160" y="246" class="mono" font-size="12" text-anchor="middle">term 8: for S</text><text x="160" y="263" class="m" font-size="12" text-anchor="middle">signed in advance</text><path class="lna" d="M224 250h40"/><path class="lna" d="M257 244l7 6-7 6"/><g class="rough"><g transform="translate(284 196) scale(0.5 0.5)"><path class="tl-e" d="M84 178C114 176 122 146 108 128C99 116 104 102 114 102"/><path class="tl" d="M84 178C114 176 122 146 108 128C99 116 104 102 114 102"/><path class="cf" d="M30 80C14 108 11 160 20 188L86 188C96 160 94 110 72 80Z"/><path class="cw" d="M38 90C33 120 37 150 50 168C63 150 67 120 62 90C56 97 44 97 38 90Z"/><ellipse class="cf" cx="38" cy="187" rx="12" ry="6"/><ellipse class="cf" cx="64" cy="187" rx="12" ry="6"/><g transform="translate(0 -2)"><path class="cf" d="M20 52C19 38 24 29 31 24L27 6Q27 3 30 5L47 17Q50 16.5 53 17L70 5Q73 3 73 6L69 24C76 29 81 38 80 52C80 72 67 86 50 86C33 86 20 72 20 52Z"/><path class="ce" d="M32 21L30.5 11L41 18ZM68 21L69.5 11L59 18Z"/><path class="cw" d="M29 66C31 57 42 55 50 60C58 55 69 57 71 66C71 77 61 84 50 84C39 84 29 77 29 66Z"/><path class="cn" d="M45.5 60.5h9l-4.5 5z"/><path class="wh" d="M31 68L6 63M31 73L7 76M69 68L94 63M69 73L93 76"/><path class="cw" d="M30 45Q38 37 46 45Q38 50 30 45ZM54 45Q62 37 70 45Q62 50 54 45Z"/><circle class="cp" cx="40" cy="45" r="3.4"/><circle class="cp" cx="64" cy="45" r="3.4"/><path class="lid" d="M29 42Q38 37 47 43M53 43Q62 37 71 42"/><path class="mo" d="M43 70Q50 77 58 69"/></g></g></g><g class="rough"><path class="bubble" d="M356 214h84a12 12 0 0 1 12 12v22a12 12 0 0 1-12 12H384l-14 14 2-14H356a12 12 0 0 1-12-12v-22a12 12 0 0 1 12-12z"/></g><text x="398.0" y="244.0" class="hand" font-size="17" text-anchor="middle">Already signed.</text><text x="338" y="300" class="m" font-size="13" text-anchor="middle">no fsync at election time</text></g></svg></div>
      <figcaption><b>Figure 1</b>After a broker dies, today's votes queue at the disk. With pledges the successor already holds its votes, signed while everything was quiet.</figcaption>
    </figure>


A group whose successor died with the leader falls back to today's randomized elections with the same admission control. The pledge speeds up the common case and takes nothing away from the rest.

### Why it would be safe

Raft's safety needs two facts about voters. Each votes at most once per term, and none helps elect a leader that is missing an entry the voter helped commit. Pledges are about the first.

A pledge is not the voter's current term. V keeps accepting term T appends from L as before. When S asks for a vote in T+1, V moves to T+1 in memory and from then on refuses term T appends, as Raft requires after any vote. A vote for any other candidate in T+1 still costs a durable overwrite first, and only if V has not already granted S. So the durable record for every term names every candidate the voter granted in that term, and there is at most one.

The restart rule closes the one gap. If V crashes and comes back holding a pledge above its durable term, it cannot know whether it granted that pledge before it died. So it assumes it did. That keeps one vote per term, at the price that V now refuses term T appends, which forces the group past T. A clean shutdown voids the unused pledges in its last write, so planned restarts pay nothing.

The up-to-date check does not move. A pledge commits V to a candidate, never to a log. If S is behind V when it asks, V refuses and S cannot win with V's pledge. Leader completeness and log matching are untouched, because the proposal changes when a vote becomes durable and nothing else.

### What it costs

The cost is the restart rule. An unclean crash of a follower forces one leader change in every group that follower belongs to, because the follower has to treat its pledges as votes it gave. The change is cheap, since the successor wins on pledges, but it is a change. Pledges also add a few bytes per group to the heartbeat, and one small journal per disk.

## What if a replica wrote down how far it had vouched?

Now the power cut. The trouble with a lost tail is that the replica's vouch was real. It told the leader it had written entries up to index I, the leader counted that toward a commit and acknowledged a client, and then the power failed and the disk kept only part of it. If that replica now votes as a replica with a shorter log, it may help elect a leader that lacks an acknowledged entry.

Identity rotation prevents this by making the replica a stranger. Horizon voting prevents it by making the replica remember. Before a member reports an entry as written but not synced, it durably records a horizon H, a term and index that says it may have vouched for entries up to there. The records for every group on a disk go into one journal with one group-committed fsync, which is small, and the data segments stay unsynced.

After a power cut the member keeps its id, its stored vote, its voter status and its log prefix, with the torn tail repaired. If its recovered last log id L is below H it is in horizon mode, and three rules apply:

- It grants a vote or pre-vote only to a candidate whose last log id is at least max(L, H). It votes as if it still held everything up to the horizon.
- It never stands as a candidate, refuses `TimeoutNow` and leadership transfers, and counts toward a commit only the entries it really holds.
- It leaves horizon mode once its real log reaches H, or once it accepts entries from a leader of a later term. Then it is an ordinary voter. Nothing rotated and nothing was copied.

<figure class="fig ck">
      <div class="stage"><svg class="ck-svg" viewBox="0 0 460 330" role="img" aria-labelledby="pv2-t"><title id="pv2-t">After a power cut, a cat whose log ends at entry 6 holds a note reading horizon: term 7, index 9. Entries 7 to 9 are marked vouched for but lost. A speech bubble says: I hold entries up to 6, so I vote as if I held 9. Tags say the replica votes but never leads.</title><g font-size="18"><path class="ground" d="M8 316C120 313 300 319 452 315"/><g class="rough"><g transform="translate(10 104) scale(0.95 0.95)"><path class="tl-e" d="M84 178C114 176 122 146 108 128C99 116 104 102 114 102"/><path class="tl" d="M84 178C114 176 122 146 108 128C99 116 104 102 114 102"/><path class="cf" d="M30 80C14 108 11 160 20 188L86 188C96 160 94 110 72 80Z"/><path class="cw" d="M38 90C33 120 37 150 50 168C63 150 67 120 62 90C56 97 44 97 38 90Z"/><ellipse class="cf" cx="38" cy="187" rx="12" ry="6"/><ellipse class="cf" cx="64" cy="187" rx="12" ry="6"/><g transform="translate(0 -2)"><path class="cf" d="M20 52C19 38 24 29 31 24L27 6Q27 3 30 5L47 17Q50 16.5 53 17L70 5Q73 3 73 6L69 24C76 29 81 38 80 52C80 72 67 86 50 86C33 86 20 72 20 52Z"/><path class="ce" d="M32 21L30.5 11L41 18ZM68 21L69.5 11L59 18Z"/><path class="cw" d="M29 66C31 57 42 55 50 60C58 55 69 57 71 66C71 77 61 84 50 84C39 84 29 77 29 66Z"/><path class="cn" d="M45.5 60.5h9l-4.5 5z"/><path class="wh" d="M31 68L6 63M31 73L7 76M69 68L94 63M69 73L93 76"/><path class="cw" d="M30 45Q38 37 46 45Q38 50 30 45ZM54 45Q62 37 70 45Q62 50 54 45Z"/><circle class="cp" cx="40" cy="45" r="3.4"/><circle class="cp" cx="64" cy="45" r="3.4"/><path class="lid" d="M29 42Q38 37 47 43M53 43Q62 37 71 42"/><path class="mo" d="M43 70Q50 77 58 69"/></g></g></g><g class="rough"><path class="bubble" d="M22 6h416a12 12 0 0 1 12 12v36a12 12 0 0 1-12 12H50l-14 14 2-14H22a12 12 0 0 1-12-12v-36a12 12 0 0 1 12-12z"/></g><text x="230" y="43.0" class="hand" font-size="21" text-anchor="middle">I hold entries up to 6, so I vote as if I held 9.</text><g class="chw"><rect x="150" y="196" width="26" height="30" rx="4"/><text x="163" y="216" class="mono" font-size="14" text-anchor="middle">0</text></g><g class="chw"><rect x="180" y="196" width="26" height="30" rx="4"/><text x="193" y="216" class="mono" font-size="14" text-anchor="middle">1</text></g><g class="chw"><rect x="210" y="196" width="26" height="30" rx="4"/><text x="223" y="216" class="mono" font-size="14" text-anchor="middle">2</text></g><g class="chw"><rect x="240" y="196" width="26" height="30" rx="4"/><text x="253" y="216" class="mono" font-size="14" text-anchor="middle">3</text></g><g class="chw"><rect x="270" y="196" width="26" height="30" rx="4"/><text x="283" y="216" class="mono" font-size="14" text-anchor="middle">4</text></g><g class="chw"><rect x="300" y="196" width="26" height="30" rx="4"/><text x="313" y="216" class="mono" font-size="14" text-anchor="middle">5</text></g><g class="chw"><rect x="330" y="196" width="26" height="30" rx="4"/><text x="343" y="216" class="mono" font-size="14" text-anchor="middle">6</text></g><g class="chx"><rect x="360" y="196" width="26" height="30" rx="4"/><text x="373" y="216" class="mono" font-size="14" text-anchor="middle">7</text></g><g class="chx"><rect x="390" y="196" width="26" height="30" rx="4"/><text x="403" y="216" class="mono" font-size="14" text-anchor="middle">8</text></g><g class="chx"><rect x="420" y="196" width="26" height="30" rx="4"/><text x="433" y="216" class="mono" font-size="14" text-anchor="middle">9</text></g><text x="150" y="248" class="m" font-size="13">on disk after the power cut</text><text x="360" y="248" class="bad" font-size="13">vouched for, lost</text><path class="lna" d="M446 184V236"/><text x="446" y="178" class="a" font-size="14" text-anchor="middle">H</text><path class="lnm dash" d="M326 184V236"/><text x="326" y="178" class="m" font-size="14" text-anchor="middle">L</text><g class="rough"><rect class="paper" x="150" y="104" width="196" height="60" rx="4" transform="rotate(-2 248 134)"/></g><text x="164" y="128" class="mono" font-size="13">horizon: term 7, index 9</text><text x="164" y="150" class="m" font-size="13">written before it vouched</text><g class="okp"><rect x="362" y="112" width="84" height="26" rx="13"/><text x="404" y="130" text-anchor="middle" font-size="13">votes</text></g><g class="badp"><rect x="362" y="142" width="84" height="26" rx="13"/><text x="404" y="160" text-anchor="middle" font-size="13">never leads</text></g></g></svg></div>
      <figcaption><b>Figure 2</b>A replica that lost a tail it had vouched for keeps its seat. It votes against its horizon, not against the shorter log it woke up with, and it does not stand.</figcaption>
    </figure>


### Why it would be safe

Raft's leader-completeness proof needs one thing from a voter: it must never help elect a leader missing an entry the voter's vouch let commit. Voting against max(L, H) delivers that. An entry committed with this member's vouch has an id at or below H, so any candidate that clears the bar either holds it or, by log matching and leader completeness, was elected after a leader that did.

Not leading while short closes the other side. A member below its horizon cannot impose a log that lacks what it vouched for, and it cannot count a missing entry toward a new commit.

There is also the stale view. The leader may still believe the restarted follower holds entries it lost. Any commit the leader counted from that belief used a vouch the follower really made before the cut, and its horizon still covers it. Felix's member incarnations can also make the leader reset its view at once instead of finding the gap through append conflicts.

If every surviving member sits below some member's horizon, no candidate can win, and that is the right answer. In precise mode it means an acknowledged entry really was lost everywhere, and the group falls back to today's operator re-form, which can read the horizons as exact loss bounds.

### Precise or slack

The horizon has a price, and there are two ways to pay it. In precise mode a report waits until the journal covers its entry, so one shared tiny fsync per batch interval returns to the report path. It is small and shared by every group on the disk, but it is a wait, and it still flushes the device cache. Whether it is small enough is a question for measurement.

In slack mode each group reserves k entries ahead, sized from its recent append rate times the journal interval, so reports almost never wait. The cost moves to recovery. If a horizon was reserved ahead of what the replica really received, a surviving candidate can fall short of it even though nothing was lost, and a double fault needs a re-form. Slack also depends on the append rate, so a burst after a quiet spell can make reports wait on the journal. Choosing k is a measurement on real hardware.

## How they fit together

Both mechanisms are promises a replica makes durable ahead of time, so they share one per-disk promise journal: append-only, one record per changed group, one batched fsync per interval. A batch that moves horizons carries the new pledges too. On start the replica reads the newest pledge and the newest horizon for each group in one pass.

The two rules agree when they meet. A horizon-mode replica can still honour a pledge without an fsync, but only if the successor's last log id is at least max(L, H), so the horizon rule wins. A horizon-mode replica is never named as a successor. After an unclean stop a replica adopts its pledge as a vote it may have given and enters horizon mode if its log is short, and both rules are conservative in the same direction.

Take the case that hurts most today: a rack with two of three brokers loses power. The surviving broker's copy usually has the longest log, meets every horizon and is often already the designated successor. It wins with pledged grants from the horizon-mode replicas, with no vote fsyncs and no operator. Recovery after a double power cut would become automatic wherever the data survived on some broker.

An operator would see fewer election storms and no `elections_waiting` backlog after a broker loss. A broker that lost power would come back with its shards still voters, with no learner wave, no burst of re-copies and no membership churn in the control plane. There would be one new member state, horizon mode, with its horizon and real log end, which should be a metric and show up in `felixctl`. Re-form would stay for real loss, whole-cluster restores and wiped disks.

Pledges help every cluster, including `on_commit` ones. Horizon voting only matters where written-majority commit is on, which is relaxed brokers.

## What has to be checked first

None of this is proven, and a subtle bug here would be data loss, so the models would come first. Felix already has TLA+ models of its Raft election, its written-majority commit and its identity rotation: `FelixRaftElect`, `FelixRaftWritten` and `FelixRaftIdentity`, in `docs/formal`. The plan would extend those three on a branch of their own, with each new rule paired with a variant of the model that switches the rule off and must be caught.

That covers pledges and the restart rule, the clean-shutdown void, horizon records in precise and slack modes, the stale leader view, groups that mix strict and relaxed members, and both mechanisms together through a two-broker power cut. A rule with no failing variant might do nothing, which is why each is paired. If it went ahead, code would follow the models, pledged votes first, since they help every cluster and touch less of the storage path.

The models and the design would have to answer some questions first:

- Which wins on restart, the per-shard ballot or the journal?
- What happens when a designation change races a vote request?
- A successor that stands at once must still respect the old leader's lease.
- Whether the horizon rules can be enforced in Felix's network layer or need a patch to [openraft](https://github.com/databendlabs/openraft), which handles the vote path.
- What identity rotation protects today (copy ids, incarnations, `raft-reserved` and offset bounds), and how each of those would be kept without it.

## The simpler option

There is a simpler thing to try, and it should be tried before anything else. Save the ballots of many groups with one fsync per disk instead of two per group. That is the idea behind the shared log in [TiKV](https://github.com/tikv/tikv)'s raft-engine: many Raft groups, one write. It needs no new protocol rule, and it would cut the cost of a storm by a large factor.

What it would not give is the part that makes pledges different. A batched ballot save still happens during the election, on the critical path, and every voter still waits for it. A pledge moves the write out of the election entirely. Batching also does nothing for the power-cut path, where the cost is a rotated identity and a re-copy. It is a fair comparison point and probably the right first step. The models would show whether the harder change is worth its risk.

If you have run Raft at a few thousand groups per node, or have a view on restart rules that treat a pledge as a vote already given, the [issue](https://github.com/GetFelix/felix/issues/3825) is the place to say so.
