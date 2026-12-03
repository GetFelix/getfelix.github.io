# Part 1: The model

Before the code, a way to think about Felix.
This part says what Felix is for, and the kind of distributed system it is.
It then shows the idea the rest of the book returns to: one kind of log, read in many ways.
It ends with a map of the code, so that later parts can point at a crate and you know where you are.

Read this part first.
The later parts assume its vocabulary: shards, terms, majorities, leases and projections.
If you already know Raft and quorum systems, skim chapter 1.2 for how Felix uses them, and read the rest.

Watch for seven rules that recur from Part 2 on:

1. **Refuse what you cannot interpret:** stop at an unknown part.
2. **Never guess about acknowledged data:** in doubt, assume it was acknowledged.
3. **Decide and hand over in one step:** do both under one lock, or in one turn.
4. **Derived state is never trusted:** anything rebuilt from the log is a hint.
5. **A slow party pays for itself:** one slow reader does not slow the rest.
6. **Share the expensive step:** one caller does the costly work for many.
7. **Test the rule, not only the outcome:** count what the rule promises.

[The design rules](../closing/design-rules.md), the epilogue after the appendices, gathers where each was applied.

| Chapter | The question it answers |
| --- | --- |
| [1.1 What Felix is for](what-felix-is-for.md) | What problem does Felix solve, and what does a running cluster look like? |
| [1.2 The kind of system Felix is](distributed-systems-primer.md) | What kind of distributed system is Felix, and which ideas from the field does the book lean on? |
| [1.3 Keys and shards](keys-and-shards.md) | How does a record find its shard, and why must the mapping from key to shard be chosen when a stream is created? |
| [1.4 One kind of log, many semantics](one-log.md) | How can a stream, a cache and a queue all be built from the same kind of log? |
| [1.5 A map of the code](code-map.md) | Which crate owns which behaviour, and why is the broker logic separate from the process? |
