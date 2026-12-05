# Live Voyager copy handoff (source deletion still disabled)

This supersedes the proposed isolated trial: Linus requested copying the actual
published media. No live NAS copy was performed from this development runtime.
The UARM NFS export stays read-only and unchanged.

## Exact TrueNAS steps

1. Edit the existing **puller** Custom App, not a second app. Keep a copy of its
   current YAML. Paste `compose.paste-live-copy.yaml` as the replacement.
2. Keep the **existing `x-host-settings` values** from the verified deployment.
   The provided defaults are the same as the prior paste; do not reset any local
   edits. The source volume stays `uarm_paste_source_9302c91` and the ledger volume
   stays `uarm_paste_state_9302c91`. Keep the same app name/project so Docker keeps
   those volumes. Do not remove volumes, use `down -v`, or reset the ledger.
3. This replacement sets **only the puller's `PULLER_DRY_RUN` to `"0"`** and adds
   poll evidence around the reviewed scanner. Cleanup stays `"1"`, audit-only,
   with no SSH/network. No Dockerfile, script files or `.env` are needed on NAS.
4. Save/redeploy that existing app. It can copy **all eligible UARM publications**,
   presently the four Voyager episodes, and any subsequently published media.
   A full copy/read-back may take minutes. Verify NAS free space and destination
   ACLs before starting; unrelated pre-existing files are never overwritten.
5. In **Workloads → uarm-puller → Logs**, wait for two consecutive completed
   `VOYAGER_POLL` lines. The second should say `copy_attempts=0 dry_run=0`. The
   normal interval is 60 seconds *after* completing the previous scan.
6. Open **TrueNAS host Shell**. Copy/paste the **entire contents** of
   `verify-voyager-command.sh` as one command block. This runs read-only Python
   inside the existing `ix-puller-uarm-puller-1` container. If the app name was
   changed, substitute its actual puller container name on the first line only.
   There are no companion files to install and no cleanup command.

Send the final line, normally:

```text
VOYAGER_COPY_PASS episodes=4 sha256_match=4 live_tv_copies_each=1 polls=1,2 second_copy_attempts=0 rewrites=0 sources_retained=4 preexisting_targets=0 cleanup=DISABLED
```

Poll numbers and `preexisting_targets` can differ. `preexisting_targets>0`
explicitly reports previously present copies; it is not proof that this run
created them. The initial poll is not required to perform a transfer.

`VOYAGER_COPY_UNVERIFIABLE` is **not a pass**. Send that line and the relevant
`pull deferred`/`VOYAGER_UNVERIFIABLE` log. Missing evidence, conflicts, unreadable
paths, stale process receipts, symlinks, in-progress parts, missing ledger rows,
same-sized corruption, or duplicate contents never get a false success.

## What the proof covers

The original reviewed `9302c91` scanner/copy functions are unchanged. A wrapper
counts entry into the copy pipeline and atomically retains the last two real
worker-poll receipts in `/state/voyager-copy-polls-v1.json`. It records the
running process identity, completed paths, pre-existing targets, source/target
inode/size/mtime/ctime, and season-file inventory. It changes no transfer row or
confirmation time and has no deletion functionality.

The verifier requires consecutive, copy-enabled, complete polls from the
currently running worker. It requires zero copy attempts on the second poll and
unchanged source/target metadata and season inventory. It independently hashes
all four current sources and targets, checks their exact ledger mappings, and
searches the accessible live TV tree for same-size, checksum-identical regular
files, including differently named duplicates. `.zfs` snapshot views are excluded
from live-library duplication. Unreadable/symlinked scope is unverifiable.

This checks file copies and retries, **not immutable retention or deletion**.
Other concurrent writers can still change mutable NAS files afterward. The
verifier never calls `scan_once`, copies files, or deletes files. Hashing large
remuxes over NFS can take minutes. If a new publication is copied during the
second observed poll, the result is unverifiable; use two subsequent quiet polls.

## Cleanup: supported next mechanism, not enabled

An enforceable candidate on TrueNAS is a **read-only ZFS snapshot with a durable
`zfs hold`**. Snapshot bytes survive modification/removal of the live library
file; the hold blocks snapshot destruction (`EBUSY`) until explicitly released.
Ordinary chmod, read-only client binds, advisory locks, extra hashes, and a
digest-only `delete-v1` request are not substitutes.

The future workflow must verify the held snapshot's exact file digest, pin its
dataset/snapshot identity and hold tag in durable transfer/recovery records,
and require at least **7,200 seconds from the original verified confirmation**.
Only a restricted NAS-side retention service—not an arbitrary protection flag—
can attest protection to a revised source cleanup endpoint. Keep the hold across
source deletion, timeout, interruption, or ambiguous commit; never auto-release
it because a client lost its connection. NAS administrators and underlying
storage remain trusted; an administrator capable of releasing holds can defeat
that policy.

**NAS information still needed:** the ZFS dataset owning the TV destination and
its periodic snapshot retention/pruning policy. On TrueNAS, this read-only command
identifies the dataset/mount (use the actual destination if locally changed):

```sh
findmnt -n -T /mnt/niffler/multimedia/jellyfin-xeno/tv -o SOURCE,FSTYPE,TARGET
```

Please also give the dataset's **Periodic Snapshot Task lifetime** and whether a
custom pruner releases holds. We have no authorized NAS execution connection or
ZFS test dataset here. No actual ZFS hold or protected source deletion has been
qualified. Before enabling cleanup, qualify on a disposable NAS dataset:

- held snapshot checksum remains intact after live-file overwrite/removal;
- snapshot destroy is rejected while held;
- 7,199 seconds retains the source; 7,200 seconds permits only a protected commit;
- interruption before/after source deletion retains the held copy and journal;
- missing snapshot/hold, wrong digest, and failed verification retain the source.

Existing disposable tests qualify only the current two-hour eligibility and
source-retaining fallback. They do **not** qualify this future NAS backend.
The public helper therefore continues to reject deletion.

Official mechanism references:
- https://openzfs.github.io/openzfs-docs/man/master/8/zfs-snapshot.8.html
- https://openzfs.github.io/openzfs-docs/man/master/8/zfs-hold.8.html
