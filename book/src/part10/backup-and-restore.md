# Backup, restore and disaster recovery

> How do you take a backup of a cluster, and bring it back?

<!--
Draft of chapter 10.5. Not built until its SUMMARY.md entry links this file.

Start reading at:
- `docs-site/src/content/docs/deployment/backup-and-restore.md`, "Restoring a Raft cluster"
- `crates/testing/felix-cluster/tests/backup/restore.rs`

Plan:
- No longer blocked on felix #2983: at v0.8.0-preview.2 the guide restores a Raft cluster by cutting each leader's copy at the point (`felixctl data restore-point`) and re-forming each group from it (`felixctl raft reform plan --restore-point`, then `apply --accept-loss`).
- Write from the guide and the cluster test. Explain the offset gap: offsets acknowledged after the point are never given out again.
- Then write 3.2's restore section, which waited on this.
-->

## The short answer

## How it works

## The code

## What goes wrong if you get this wrong

## Proving it

## Further reading

## What comes next
