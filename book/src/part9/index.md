# Part 9: How Felix knows it works

Most earlier chapters ended with a test and a way to break it.
No one method behind those tests shows everything, so this part goes through them and what each one can and cannot show.
When a Raft group fails in simulation, you can replay the failure exactly, because the whole group runs in one thread from a seed, with injected faults.
The cluster harness runs real processes instead, and checks the history of what clients saw.
Both of them make things go wrong through fault injection, which gets its own chapter, including where each fault enters the code.
TLA+ models check a design's rules in every state they can reach, though only within bounds.
For input nobody wrote on purpose, and for clients Felix did not write, there are fuzzing and conformance.
The last chapter is about performance numbers, including every one this book has quoted.

We recommend reading the part in order.
If you only use or run Felix, you can skip it, apart from 9.6 for the numbers.

| Chapter | The question it answers |
| --- | --- |
| [9.1 Deterministic simulation](deterministic-simulation.md) | How can a whole cluster run in one thread with a seed? |
| [9.2 History checking and the cluster harness](history-checking.md) | How does Felix catch a lost acknowledged write in a real cluster? |
| [9.3 Fault injection](fault-injection.md) | What faults does Felix inject, and where does each one enter? |
| [9.4 TLA+ models](tla-models.md) | What do the models check, and why does a counterexample change the code, not the spec? |
| [9.5 Fuzzing and conformance](fuzzing-and-conformance.md) | How is Felix tested against input nobody wrote on purpose, and against clients it did not write? |
| [9.6 Measuring performance honestly](measuring-performance.md) | What does each number mean, and how is a competitor comparison kept fair? |
