# TrueNAS UARM release puller and cleanup client

**1.1.3 activation is on hold. This revision is copy + audit only.**
The configured NAS destination is an ordinary mutable library: a verified hash,
a read-only container bind, chmod, and advisory flock cannot protect it from
other NAS writers. No enforceable snapshot/retention backend is available here.
Therefore **sources are retained**, even with `CLEANUP_DRY_RUN=0`. There is no
override flag. The updated host CLI also rejects digest-only `delete-v1`.

This is a fresh-install replacement bundle: it contains the release puller, its
SQLite ledger bootstrap, the two-hour cleanup client, Compose configuration,
and isolated end-to-end tests. An empty `puller_state` volume is supported.
The source is mounted read-only from `/srv/uarm/released`; the puller never
deletes or modifies UARM files.

The puller recursively copies eligible regular media files under the four
category directories, preserving category-relative paths. It writes through a
temporary file in the destination directory, verifies the source stayed stable,
publishes without overwriting an existing name, and re-hashes the published
destination. **Only after verification** does it commit a UTC `confirmed_at`
value in `/state/transfers.sqlite`. On restart, its metadata/size fast path skips
already recorded copies without transferring data or resetting confirmation.
This shortcut does not continuously re-hash destinations; the cleanup audit
re-hashes eligible destinations. A conflicting
destination is not overwritten.

The cleanup client reads that same persistent database. It waits 7,200 seconds
from the confirmed timestamp, then hashes and validates the TrueNAS destination
again for audit. Missing or corrupt destinations are deferred. Even an intact
destination yields `cleanup skipped: ... NAS destination has no enforced
immutable snapshot/retention backend; source retained; no delete-v1 sent`.
Skipped rows are not marked cleaned and `confirmed_at` is never reset. The
two-hour eligibility delay is unchanged, not bypassed.

Logs are visible through `docker compose logs uarm-cleanup`. Prior versions may
have left `.cleanup-pending` on UARM: follow the explicit local recovery guide
in `../docs/released-cleanup.md`, never clear it automatically. No new claims
or remote deletions are initiated by this revision.

## Configure and run

**Live copy requested after the successful NAS dry run:** use
`compose.paste-live-copy.yaml` and the single command block in
`verify-voyager-command.sh`, following `LIVE-COPY.md`. This preserves the
existing UARM source/ledger volume keys, enables copying, and adds two-poll
evidence. Cleanup remains disabled. Keep your verified `x-host-settings` values.

**Pasting into TrueNAS without companion files:** use
`compose.paste-dry-run.yaml` instead of the build-based `compose.yaml` below.
It embeds the reviewed `9302c91` code, needs only a stock Python image, and fixes
both dry-run flags on for this first check. See `PASTE-DRY-RUN.md` for the
original-paste explanation, host settings and actual validation limits.

1. Copy `.env.example` to `.env`. Set the actual UARM NFS address/export, the
   four existing TrueNAS dataset paths.
    Verify NFS read permissions and dataset write permissions locally. Set
    `RUN_UID`, `RUN_GID`, and `EXTRA_GID` to the verified dataset ACL identities.
    Do not
   point the source at detention, repository state, or an Engram library.
2. No SSH keys, SSH directory, or cleanup network are needed. Build and start
   with both modes in dry-run from the extracted bundle's `truenas/` directory:

   ```sh
   docker compose build
   docker compose up -d
   docker compose logs -f uarm-puller uarm-cleanup
   ```

   With `PULLER_DRY_RUN=1`, puller logs list candidate paths but do not copy.
    Neither cleanup mode invokes SSH. This is safe with an
    empty state volume; either worker can create the ledger tables first.
3. After confirming mounts and paths, set `PULLER_DRY_RUN=0` and recreate the
   puller to begin copying:

   ```sh
   docker compose up -d --force-recreate uarm-puller
   ```

   Verify each transfer in the TrueNAS destination and `transferred` table.
    Cleanup remains audit-only. Do not install/activate an older helper or client
    to bypass the hold. Stop the old cleanup container and revoke its deletion
    key/sudo rule before any upgrade; replacing only this client's config does
    not stop an already running old client. No production services were changed
    by development of this revision.
    Never remove the persistent state volume as part of routine updates.

The Compose file uses named persistent state, a read-only NFS source, and
explicit bind mounts with `create_host_path: false` so missing destination paths
fail rather than silently creating host directories. Both workers have networking
disabled and cleanup has no credentials mounted.
Both workers see identical destination paths: writable in the puller and
read-only in cleanup. Cleanup has no NFS source mount.

## UARM 1.1.3 integration candidate

The recovered source is the versioned attachment on AILA-278,
`uarm-truenas-complete-bundle-v2-4f2ad9a.tar.gz` (attachment
`01a24088-0e3d-768e-9397-8091d4e7d165`). This integration retains its **7,200-second**
delay. This revision **supersedes the unsafe automatic-deletion candidate
`79b48f2`**; its host CLI now refuses `delete-v1`. It fixes missing read-only
destination mounts in cleanup, restores supplementary group configuration, and
allows cleanup to start first with empty state.

Deploy this Compose project **on TrueNAS**, not with UARM's host Compose file.
It is a separate machine/lifecycle; `deploy/deploy.sh` does not manage it.
Build from the reviewed release checkout and retain the persistent ledger when
upgrading. Do not reuse the old ARM NFS volume or ledger for UARM.

This is not evidence that Odyssey has reached the actual NAS. Before activating
cleanup or declaring the 1.1.3 prerequisite passed:

1. Implement and independently qualify an enforceable NAS protection backend.
   It must create and durably retain an independently verified immutable
   snapshot/copy, bind its identity to the request, prevent destruction or
   modification through commit and interrupted/ambiguous completion, and support
   explicit no-clobber recovery. An unvalidated `protected=true` flag or another
   hash is not a backend. Without this, automatic cleanup remains unavailable.
2. With cleanup dry-run, pull the existing Odyssey publication to the configured
   final library. Record the exact source/target paths, sizes, SHA-256 digests,
   and ledger confirmation. Confirm exactly one target copy exists.
3. Pull again and record no new copy/data transfer, unchanged target inode,
   digest, and confirmation.
4. Demonstrate failed transfer/verification preserves the source with disposable
   data on those mounts. Never damage Odyssey to exercise a failure.
5. Only after a future protected commit implementation passes re-review, perform
   the full two-hour staging and live acceptance cycle. Do not backdate the
   production ledger to bypass retention. This revision cannot pass source
   deletion acceptance and must not be presented as doing so.

Do not tag, deploy, or describe UARM 1.1.3 as qualified from fixture tests alone.

## Test

From the bundle root, run:

```sh
python3 -m unittest discover -s tests -p 'test_truenas*.py' -v
```

The expanded test command including helper recovery coverage is listed in
`TEST-RESULTS.md`. Its end-to-end fixture creates an empty ledger and disposable
source/destination, runs the real puller to copy and verify a fixture, restarts
it and checks `confirmed_at` is unchanged, then audits at 7,199 and 7,200 seconds.
No request is sent, and the source survives both. Destination mutation and
replacement after validation also retain the intact source. Interrupted transfer
ledger commit retains both copies and retry recovers without duplication.
No production SSH, NFS, or media is touched.
