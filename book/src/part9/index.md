# Part 9: How we know it works

<!-- Draft. Not built until its SUMMARY.md entry links this file. -->

Every earlier chapter ends with a test. This part is about the tools behind those tests, and the larger ones: a simulated cluster, formal models, a history checker, and honest benchmarks.

| Chapter | The question it answers |
| --- | --- |
| 9.1 Deterministic simulation | How can a whole cluster run in one thread with a seed? |
| 9.2 TLA+ models | What do the models check, and why does a counterexample change the code, not the spec? |
| 9.3 History checking and the cluster harness | How do we catch a lost acknowledged write in a real cluster? |
| 9.4 Measuring performance honestly | What does each number mean, and how is a competitor comparison kept fair? |
