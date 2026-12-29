+++
title = "Not every gap is a drop"
description = "Felix used to give each record its Raft log index as its offset, so every entry Raft wrote for itself left a hole a reader could take for a lost record. This is why it started that way and why it split the two numbers."
date = 2026-12-29
slug = "not-every-gap-is-a-drop"
path = "blog/not-every-gap-is-a-drop.html"

[taxonomies]
topics = ["architecture", "replication"]

[extra]
read_minutes = 10
card = "cards/not-every-gap-is-a-drop.svg"
+++

Every event on a durable Felix stream carries an offset. A reader uses it for two things. It keeps the last one so it can resume from the next after a reconnect. And it compares one offset with the one before to see whether it missed anything.

The second use only works if you know what a gap means. [One slow subscriber shouldn't slow anyone else](/blog/one-slow-subscriber.html) treats a jump in offsets as a drop. On Raft shards that rule had exceptions, because of the way Felix first numbered records. This post is about where those gaps came from and what a reader should do with the ones left.

## One record, one entry, one number

Each shard of a durable stream is a Raft group. When Felix moved its streams onto Raft, it stored one record per Raft entry and used the entry's index as the record's offset.

That had a lot going for it. A record's offset has to be the same on every member, and Raft already guarantees that members agree on what sits at each index. With the offset equal to the index there was no second number to keep in step through crashes, torn tails and snapshot installs. A reader that resumed on a new leader asked for an index, and the index meant the same thing there.

Raft, though, writes entries no client asked for. A member that wins an election appends a blank entry in its new term, and Felix does not let it serve the shard until that entry commits. A change to the set of replicas is an entry. Felix adds a few of its own: a retention trim goes through the log so every replica cuts at the same place, consumer group state is written there, and a conditional publish that lands at the wrong offset is stored as a blank so every member agrees on what is at each index.

Each of those took an index, so each took an offset. No subscriber was sent them, no consumer group handed them out, and a Kafka fetch stepped over them. They still left holes in the numbers a reader saw.

## Patching the holes with a count

So the broker told readers which holes were empty. A delivered batch carries `skipped_before`, the number of offsets directly below its first event that hold no event. It is zero on almost every batch. For two events in a row at `previous` and `offset`, the number of events dropped is

<pre class="code" tabindex="0"><code>dropped = offset - previous - 1 - skipped_before</code></pre>

If that is zero, the gap was accounted for. If it is more, the reader missed that many records. For the first event of a subscription, count from the `start_offset` the broker reported: `offset - start_offset - skipped_before`.

<figure class="fig ck">
      <div class="stage"><svg class="ck-svg" viewBox="0 0 480 420" role="img" aria-labelledby="ow1-t"><title id="ow1-t">Two panels. Harmless: events 1041 and 1043 with a grey removed offset at 1042 between them, and a note on 1043 reading skipped_before: 1. The sum 1043 minus 1041 minus 1 minus 1 is 0, so nothing was dropped. A real drop: 1041, then a stretch of paw prints, then 1047, again with skipped_before: 1. The sum 1047 minus 1041 minus 1 minus 1 is 4, so four events were dropped. A sleeping cat sits in the corner.</title><g font-size="18"><rect class="panel-ok" x="4" y="4" width="472" height="196" rx="10"/><text x="20" y="34" class="cap" font-size="16">HARMLESS</text><g class="chw"><rect x="24" y="52" width="64" height="44" rx="5"/><text x="56" y="79.8" class="mono" text-anchor="middle" font-size="16">1041</text></g><g class="chg"><rect x="96" y="52" width="64" height="44" rx="5"/><text x="128" y="79.8" class="mono m" text-anchor="middle" font-size="16">1042</text></g><text x="128" y="114" class="a" text-anchor="middle" font-size="13">removed</text><g class="chw"><rect x="168" y="52" width="64" height="44" rx="5"/><text x="200" y="79.8" class="mono" text-anchor="middle" font-size="16">1043</text></g><g class="rough"><rect class="note" x="310" y="56" width="160" height="36" rx="5"/></g><text x="390" y="79" class="mono" text-anchor="middle" font-size="14">skipped_before: 1</text><path class="lnm" d="M310 74H236"/><text x="24" y="150" class="mono" font-size="17">1043 - 1041 - 1 - 1 = 0</text><text x="24" y="182" class="ok" font-size="16">nothing dropped: the hole was bookkeeping</text><rect class="panel-bad" x="4" y="214" width="472" height="196" rx="10"/><text x="20" y="244" class="cap" font-size="16">A REAL DROP</text><g class="chw"><rect x="24" y="262" width="64" height="44" rx="5"/><text x="56" y="289.8" class="mono" text-anchor="middle" font-size="16">1041</text></g><g class="chg"><rect x="96" y="262" width="136" height="44" rx="5"/></g><g fill="var(--faint)"><ellipse cx="112" cy="292" rx="5" ry="4"/><circle cx="106" cy="285" r="2"/><circle cx="112" cy="283" r="2"/><circle cx="118" cy="285" r="2"/></g><g fill="var(--faint)"><ellipse cx="136" cy="280" rx="5" ry="4"/><circle cx="130" cy="273" r="2"/><circle cx="136" cy="271" r="2"/><circle cx="142" cy="273" r="2"/></g><g fill="var(--faint)"><ellipse cx="160" cy="292" rx="5" ry="4"/><circle cx="154" cy="285" r="2"/><circle cx="160" cy="283" r="2"/><circle cx="166" cy="285" r="2"/></g><g fill="var(--faint)"><ellipse cx="184" cy="280" rx="5" ry="4"/><circle cx="178" cy="273" r="2"/><circle cx="184" cy="271" r="2"/><circle cx="190" cy="273" r="2"/></g><g fill="var(--faint)"><ellipse cx="208" cy="292" rx="5" ry="4"/><circle cx="202" cy="285" r="2"/><circle cx="208" cy="283" r="2"/><circle cx="214" cy="285" r="2"/></g><g class="chw"><rect x="240" y="262" width="64" height="44" rx="5"/><text x="272" y="289.8" class="mono" text-anchor="middle" font-size="16">1047</text></g><g class="rough"><rect class="note" x="310" y="266" width="160" height="36" rx="5"/></g><text x="390" y="289" class="mono" text-anchor="middle" font-size="14">skipped_before: 1</text><path class="lnm" d="M310 284H308"/><text x="24" y="360" class="mono" font-size="17">1047 - 1041 - 1 - 1 = 4</text><text x="24" y="392" class="bad" font-size="16">4 dropped: read them back from the log</text><g class="rough"><g transform="translate(404 330) scale(0.5)"><g transform="translate(0 -2)"><path class="cf" d="M20 52C19 38 24 29 31 24L27 6Q27 3 30 5L47 17Q50 16.5 53 17L70 5Q73 3 73 6L69 24C76 29 81 38 80 52C80 72 67 86 50 86C33 86 20 72 20 52Z"/><path class="ce" d="M32 21L30.5 11L41 18ZM68 21L69.5 11L59 18Z"/><path class="cw" d="M29 66C31 57 42 55 50 60C58 55 69 57 71 66C71 77 61 84 50 84C39 84 29 77 29 66Z"/><path class="cn" d="M45.5 60.5h9l-4.5 5z"/><path class="wh" d="M31 68L6 63M31 73L7 76M69 68L94 63M69 73L93 76"/><path class="hap" d="M31 45Q38 51 45 45M55 45Q62 51 69 45"/><path class="mo" d="M44 72Q50 75 56 72"/></g></g></g><text x="466" y="334" class="hand m" text-anchor="end" font-size="20">z</text><text x="452" y="320" class="hand m" text-anchor="end" font-size="17">z</text></g></svg></div>
      <figcaption><b>Figure 1</b>The same note on two different gaps. Subtract it, and whatever is left is a drop.</figcaption>
    </figure>

The leader's state machine remembered each run of empty entries it applied. A publisher reserved its place in that table before it proposed its batch, so a count it still needed could not be thrown away by the runs that applied in between. A follower delivers from its own copy of the log, and there the count is the distance from the last offset it delivered to the next record it reads. The history checker behind our fault-injection runs holds the broker to the arithmetic: in the final read of every stream, each offset has to equal the one before it, plus one, plus its `skipped_before`.

It worked, as long as every reader knew to subtract the count, and the holes were only one of the costs.

## What offset = index cost

An architecture review of the Raft storage layer ([#3359](https://github.com/GetFelix/felix/issues/3359)) counted four.

The first was the holes. Every reader needed `skipped_before` to tell bookkeeping from loss.

The second was batches. A publish of a thousand records was a thousand entries, and a leader change in the middle could commit a prefix of them. Idempotent and conditional batches marked each of their records so the broker could put the batch back together after a cut. A plain batch carried no marks, so a committed prefix of it stayed readable as data while its publisher was told the outcome was unknown.

The third was cost per record. Raft's overhead per entry was paid once for every record.

The fourth was sharing. A group's index space was one stream's offset space, so several streams could never share a group.

## Two numbers

The fix was to make a Raft entry a record batch. Its header carries the offset of its first record and how many records it holds. A record's offset and its entry's index become two numbers, and an entry that holds no record takes no offset. That covers the blank entry, a membership change, a trim and a group write. A batch commits or is cut as a whole, because it is one entry.

Keeping a second number was what offset = index had avoided, so the design keeps it without any new agreement between members. Entry `i` starts where entry `i - 1` ends:

<pre class="code" tabindex="0"><code>base(i) = base(i - 1) + count(i - 1)</code></pre>

Raft's log matching means two members that agree on entry `i - 1` agree on every entry before it, so they agree on `base(i)` too. The leader stamps the base in its append. A follower works it out for itself and refuses an append whose stamp differs, which can only be a bug. Two places set a start that is not derived: a snapshot carries the next offset after its last entry, and a re-formed group's new epoch carries the offset it starts from. [etcd](https://github.com/etcd-io/etcd) makes a similar split: its revision moves with writes to the key space, not with every Raft entry.

Sharing a group between streams needs more: each batch would have to name its stream, and each stream keep its own next offset. Splitting the numbers is the first step, and the batch header already reserves a field for the stream.

<figure class="fig ck">
      <div class="stage glow"><svg class="ck-svg" viewBox="0 0 480 340" role="img" aria-labelledby="ow2-t"><title id="ow2-t">A row of seven entries in a shard's Raft log, indexes 1 to 7. Entry 3 is grey, labelled new term, and entry 5 is grey, labelled members. Dashed lines carry the five entries that hold a record down to what a subscriber gets: offsets 1, 2, 3, 4 and 5. The grey entries take no offset. The Felix cat says: No offset, no hole.</title><g font-size="18"><text x="16" y="32" class="m" font-size="16">the shard's log, by index</text><g class="chw"><rect x="16" y="44" width="52" height="44" rx="5"/><text x="42" y="72" class="mono" text-anchor="middle" font-size="16">1</text></g><path class="lnm dash" d="M42 90V146"/><g class="chw"><rect x="16" y="150" width="52" height="40" rx="5"/><text x="42" y="176" class="mono" text-anchor="middle" font-size="16">1</text></g><g class="chw"><rect x="74" y="44" width="52" height="44" rx="5"/><text x="100" y="72" class="mono" text-anchor="middle" font-size="16">2</text></g><path class="lnm dash" d="M100 90V146"/><g class="chw"><rect x="74" y="150" width="52" height="40" rx="5"/><text x="100" y="176" class="mono" text-anchor="middle" font-size="16">2</text></g><g class="chg"><rect x="132" y="44" width="52" height="44" rx="5"/><text x="158" y="72" class="mono m" text-anchor="middle" font-size="16">3</text></g><text x="158" y="108" class="a" text-anchor="middle" font-size="14">new term</text><g class="chw"><rect x="190" y="44" width="52" height="44" rx="5"/><text x="216" y="72" class="mono" text-anchor="middle" font-size="16">4</text></g><path class="lnm dash" d="M216 90V146"/><g class="chw"><rect x="190" y="150" width="52" height="40" rx="5"/><text x="216" y="176" class="mono" text-anchor="middle" font-size="16">3</text></g><g class="chg"><rect x="248" y="44" width="52" height="44" rx="5"/><text x="274" y="72" class="mono m" text-anchor="middle" font-size="16">5</text></g><text x="274" y="108" class="a" text-anchor="middle" font-size="14">members</text><g class="chw"><rect x="306" y="44" width="52" height="44" rx="5"/><text x="332" y="72" class="mono" text-anchor="middle" font-size="16">6</text></g><path class="lnm dash" d="M332 90V146"/><g class="chw"><rect x="306" y="150" width="52" height="40" rx="5"/><text x="332" y="176" class="mono" text-anchor="middle" font-size="16">4</text></g><g class="chw"><rect x="364" y="44" width="52" height="44" rx="5"/><text x="390" y="72" class="mono" text-anchor="middle" font-size="16">7</text></g><path class="lnm dash" d="M390 90V146"/><g class="chw"><rect x="364" y="150" width="52" height="40" rx="5"/><text x="390" y="176" class="mono" text-anchor="middle" font-size="16">5</text></g><text x="16" y="248" class="m" font-size="16">what a subscriber gets</text><g class="rough"><g transform="translate(12 258) scale(0.4)"><path class="tl-e" d="M84 178C114 176 122 146 108 128C99 116 104 102 114 102"/><path class="tl" d="M84 178C114 176 122 146 108 128C99 116 104 102 114 102"/><path class="cf" d="M30 80C14 108 11 160 20 188L86 188C96 160 94 110 72 80Z"/><path class="cw" d="M38 90C33 120 37 150 50 168C63 150 67 120 62 90C56 97 44 97 38 90Z"/><ellipse class="cf" cx="38" cy="187" rx="12" ry="6"/><ellipse class="cf" cx="64" cy="187" rx="12" ry="6"/><path class="tl-e" d="M70 104C88 104 100 96 108 80" style="stroke-width:16"/><path class="tl" d="M70 104C88 104 100 96 108 80" style="stroke-width:11"/><circle class="cf" cx="109" cy="77" r="8"/><g transform="translate(0 -2)"><path class="cf" d="M20 52C19 38 24 29 31 24L27 6Q27 3 30 5L47 17Q50 16.5 53 17L70 5Q73 3 73 6L69 24C76 29 81 38 80 52C80 72 67 86 50 86C33 86 20 72 20 52Z"/><path class="ce" d="M32 21L30.5 11L41 18ZM68 21L69.5 11L59 18Z"/><path class="cw" d="M29 66C31 57 42 55 50 60C58 55 69 57 71 66C71 77 61 84 50 84C39 84 29 77 29 66Z"/><path class="cn" d="M45.5 60.5h9l-4.5 5z"/><path class="wh" d="M31 68L6 63M31 73L7 76M69 68L94 63M69 73L93 76"/><path class="hap" d="M31 47Q38 39 45 47M55 47Q62 39 69 47"/><path class="mo" d="M42 70Q50 79 58 70"/></g></g></g><g class="rough"><path class="bubble" d="M92 266h362a12 12 0 0 1 12 12v24a12 12 0 0 1-12 12H92a12 12 0 0 1-12-12v-4l-14 8 14-20v-8a12 12 0 0 1 12-12z"/></g><text x="273" y="298" class="hand" text-anchor="middle" font-size="21">No offset, no hole.</text></g></svg></div>
      <figcaption><b>Figure 2</b>A new leader's blank entry and a membership change each take an index and no offset. The subscriber sees five consecutive offsets.</figcaption>
    </figure>

Logs that already existed keep their numbers. Once every broker in a cluster can read the new rule, each stream shard's leader appends one marker entry. Entries below the first marker take one offset each, as they always did. From the marker on, an entry takes one offset per record it holds, and the marker takes none. The rule comes from the log, never from the cluster's setting, because members learn the setting at different moments and a check at apply time would number one entry two ways. A subscriber sees no jump where the rule changes. The [Raft batch entries design](https://github.com/GetFelix/felix/blob/main/docs/raft-batch-entries-design.md) has the details.

## Where the risk went

Keeping the numbers apart moved the risk to the places that set a start. A group that loses its majority can be re-formed from a surviving copy, and the new epoch has to start above every offset an earlier epoch may have handed out. While offsets were indexes, one bound in indexes covered both. With batch entries it does not. A copy on relaxed fsync can count an entry of 1000 records before its fsync and then lose it to a power cut, and a bound kept in indexes would leave room for one offset where 1000 were handed out. So every bound a re-form uses got an offset form, the reservation a copy syncs before it counts an entry covers offsets as well as indexes, and the epoch starts at the highest offset any bound gives.

The TLA+ models showed why one of those bounds has to stay. Take three brokers. One is declared dead, the leader commits a record, and the group re-forms on the other two. The dead broker comes back with its old copy, both copies from the new epoch are then declared dead, and the next re-form can read only the returned copy. Without the bound from earlier epochs' first offsets, that epoch starts below a record the previous one served (the checker finds it at depth 14). With the bound it passes.

## The gaps that are left

Past a shard's marker, consecutive records in an epoch have consecutive offsets, and no entry Raft writes for itself shows up as a gap. Gaps still happen, though, and each one has a cause the broker knows.

Retention and trims remove records from the head of the log. A reader that starts below the new head, or a consumer group that was behind when retention ran, finds offsets that hold nothing any more. Entries from below a shard's marker still hold their offsets, and they are never delivered either.

A re-form leaves a jump. The copy a group re-forms from may not hold records the control plane saw committed, and those offsets are gone. Above them, the new epoch starts past every offset an earlier epoch may have handed out, including offsets nobody saw committed but a copy might have counted before a power cut.

The first kind is routine. The second means acknowledged records were lost, or might have been, and a reader needs to tell the two apart. So `skipped_before` kept its name and got a different job. Past a shard's marker it no longer counts Raft entries. It counts offsets the broker settled without delivering, and every count comes with a reason: `skip_reason` on event batches, `skipped_reason` on group records and cache events.

| Reason | What the skipped offsets were |
| --- | --- |
| `removed` | Records retention or a trim removed before the reader got there, or entries the broker never delivers, such as a shard's own entries below its marker |
| `lost_in_reform` | Offsets the control plane saw committed in a re-form's range, which the copy the group re-formed from did not hold. Acknowledged records were lost |
| `skipped_by_reform` | The rest of the re-form's jump. Nobody saw these committed, but a copy may have counted a record there before a power cut |

<figure class="fig ck">
      <div class="stage"><svg class="ck-svg" viewBox="0 0 480 360" role="img" aria-labelledby="ow3-t"><title id="ow3-t">Two panels. Retention or a trim: events at offsets 100 and 101, then offsets 102 to 104 in grey labelled removed, then an event at 105 with a note reading skipped_before 3, removed. A re-form: an event at 200, then offsets 201 to 203 in grey labelled lost_in_reform, offsets 204 and 205 in grey labelled skipped_by_reform, then an event at 206 with a note reading skipped_before 5, lost_in_reform.</title><g font-size="18"><rect class="panel" x="4" y="4" width="472" height="164" rx="10"/><text x="20" y="34" class="cap" font-size="16">RETENTION OR A TRIM</text><g class="chw"><rect x="24" y="56" width="64" height="44" rx="5"/><text x="56" y="84" class="mono" text-anchor="middle" font-size="16">100</text></g><g class="chw"><rect x="96" y="56" width="64" height="44" rx="5"/><text x="128" y="84" class="mono" text-anchor="middle" font-size="16">101</text></g><g class="chg"><rect x="168" y="56" width="136" height="44" rx="5"/><text x="236" y="84" class="mono m" text-anchor="middle" font-size="14">102 to 104</text></g><g class="chw"><rect x="312" y="56" width="64" height="44" rx="5"/><text x="344" y="84" class="mono" text-anchor="middle" font-size="16">105</text></g><text x="236" y="120" class="a" text-anchor="middle" font-size="13">removed</text><g class="rough"><rect class="note" x="244" y="130" width="220" height="26" rx="4"/></g><text x="354" y="147.5" class="mono" text-anchor="middle" font-size="12">skipped_before: 3, removed</text><rect class="panel" x="4" y="182" width="472" height="172" rx="10"/><text x="20" y="212" class="cap" font-size="16">A RE-FORM</text><g class="chw"><rect x="24" y="234" width="56" height="44" rx="5"/><text x="52" y="262" class="mono" text-anchor="middle" font-size="15">200</text></g><g class="chg"><rect x="88" y="234" width="112" height="44" rx="5"/><text x="144" y="262" class="mono m" text-anchor="middle" font-size="14">201 to 203</text></g><g class="chg"><rect x="208" y="234" width="88" height="44" rx="5"/><text x="252" y="262" class="mono m" text-anchor="middle" font-size="14">204, 205</text></g><g class="chw"><rect x="304" y="234" width="56" height="44" rx="5"/><text x="332" y="262" class="mono" text-anchor="middle" font-size="15">206</text></g><text x="144" y="298" class="bad" text-anchor="middle" font-size="13">lost_in_reform</text><text x="252" y="298" class="a" text-anchor="middle" font-size="13">skipped_by_reform</text><g class="rough"><rect class="note" x="196" y="312" width="268" height="26" rx="4"/></g><text x="330" y="329.5" class="mono" text-anchor="middle" font-size="12">skipped_before: 5, lost_in_reform</text></g></svg></div>
      <figcaption><b>Figure 3</b>One count can cover runs with different reasons. The batch carries the most serious one: <code>lost_in_reform</code>, then <code>skipped_by_reform</code>, then <code>removed</code>.</figcaption>
    </figure>

A reader that meets a code it does not recognise reports it as `unknown`, never as `removed`. A later release can then add a reason without ending every subscription, and without a loss being filed under the harmless label.

A subscriber whose queue on the broker overflows does lose records, but on a durable stream it never sees them as a gap. Its subscription ends at the first dropped batch with `subscription_lagged`, naming the offset to resume from. That covers the case offsets cannot, a drop with nothing published after it, where there is no next event to show the gap.

## When the count is off, it is off one way

There are a few places where the number is not exact. Each of them makes a reader see a drop that did not happen, and none of them hides one that did.

The runs of empty entries below a marker are counted in memory. After a member restarts or installs a snapshot, the first record above that point can be told too few, by the offsets just under it. The reader sees a small drop.

A leader that loses its term in the middle of a publish cannot tell whether that batch committed. It does not deliver it, and its live subscribers see those offsets as a drop. The log knows the answer. A reader that goes back to it gets the records if they committed and nothing if they did not.

The reason follows the same rule. When one count covers two reasons, the batch carries the more serious one: `lost_in_reform`, then `skipped_by_reform`, then `removed`. For an older re-form planned before the control plane recorded where the lost range ends, the whole jump reads as `skipped_by_reform`, a possible loss rather than a confirmed one.

What the broker must never do is report more skipped offsets than there were, or a milder reason than the truth, because either would pass off a real loss as bookkeeping. The history checker fails a run if a record sits in the final log at an offset a subscriber was told held no event.

## What a client should do with a gap

Subtract `skipped_before` every time and count what is left. Then look at the reason.

For `removed`, there is nothing to recover. The records are gone, or were never events.

For `lost_in_reform`, acknowledged records are gone from this stream, and no reader can fetch them back. Treat it as data loss: report the skipped range as containing lost records, since one count carries the most serious reason of the runs it covers, and rebuild anything downstream that assumed it saw every record.

For `skipped_by_reform`, treat it as a possible loss. Most of the time the range held nothing, but a copy may have counted a record there before a power cut, so a client that cannot tolerate a missed record should handle it like `lost_in_reform`. Handle `unknown` the same way until you know what the new reason means.

For a drop the count does not cover, the records are in the log. Subscribe again from `previous + 1` and read forward, keeping only offsets you have not seen. If the drop was one of the false ones above, nothing new comes back before `offset`, and all it cost was one extra read. After `subscription_lagged`, resume from the offset it names, or from just after the last event you handled.

Do not do arithmetic across offsets. `last - first + 1` is not a record count on a shard that has been trimmed or re-formed. If you need one, count the events. Kafka readers already step over offsets taken by transaction markers and by compaction.

The Rust, Python, TypeScript, C and .NET clients expose `skipped_before` and its reason on their event types. Cache watches are different: offsets on a watch are sparse by design, because other keys' changes use them up, so a gap there is never a drop signal and `cache_watch_lagged` is.

The wire format for the count and the reasons is in the [protocol docs](https://github.com/GetFelix/felix/blob/main/docs/protocol.md#offsets-that-hold-no-event), and the overflow policies that cause real drops are in the [broker configuration docs](https://github.com/GetFelix/felix/blob/main/docs/broker-config.md).
