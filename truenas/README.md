# TrueNAS UARM release puller and cleanup client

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
This shortcut does not continuously re-hash destinations; cleanup re-hashes
before every deletion request. A conflicting
destination is not overwritten.

The cleanup client reads that same persistent database. It waits 7,200 seconds
from the confirmed timestamp, then hashes and validates the TrueNAS destination
again before every SSH request. Missing, replaced, mutated, or mismatching
destination files defer cleanup. It sends exactly the UARM helper's `delete-v1`
request and accepts only `deleted` or `already_missing`. SSH errors and
timeouts leave the record retryable. The cleanup helper and its restricted SSH
installation/ownership contract are included at `../scripts/` and
`../docs/released-cleanup.md`.

Remote nonzero responses are logged with the helper's error class and a clear
`.cleanup-pending` recovery warning. Repeated failures go to stderr and are
visible through `docker compose logs uarm-cleanup`; alert on recurring recovery
messages and reconcile the UARM pending journal before retrying. Do not treat a
successful local command exit alone as proof that pending media was recovered.

## Configure and run

1. Copy `.env.example` to `.env`. Set the actual UARM NFS address/export, the
   four existing TrueNAS dataset paths, and an SSH configuration directory.
    Verify NFS read permissions and dataset write permissions locally. Set
    `RUN_UID`, `RUN_GID`, and `EXTRA_GID` to the verified dataset ACL identities.
    Do not
   point the source at detention, repository state, or an Engram library.
2. The SSH directory must contain `id_ed25519` (readable only by the configured
   container UID) and a pinned `known_hosts`; obtain the host key independently.
   The client enforces `StrictHostKeyChecking=yes`.
3. Build and start with both modes in dry-run:

   ```sh
   docker compose build
   docker compose up -d
   docker compose logs -f uarm-puller uarm-cleanup
   ```

   With `PULLER_DRY_RUN=1`, puller logs list candidate paths but do not copy.
   With `CLEANUP_DRY_RUN=1`, cleanup never invokes SSH. This is safe with an
    empty state volume; either worker can create the ledger tables first.
4. After confirming mounts and paths, set `PULLER_DRY_RUN=0` and recreate the
   puller to begin copying:

   ```sh
   docker compose up -d --force-recreate uarm-puller
   ```

   Verify each transfer in the TrueNAS destination and `transferred` table.
   Keep cleanup in dry-run while the UARM helper and forced SSH account are
   installed and staging-tested per `../docs/released-cleanup.md`.
5. To activate remote deletion only after staging verifies the full delay and
   request contract, set `CLEANUP_DRY_RUN=0` and recreate `uarm-cleanup`:

   ```sh
   docker compose up -d --force-recreate uarm-cleanup
   ```

   Disable cleanup by restoring `CLEANUP_DRY_RUN=1` or stopping the service;
   revoke its dedicated UARM SSH key/sudo rule to disable the server side.
   Never remove the persistent state volume as part of routine updates.

The Compose file uses named persistent state, a read-only NFS source, and
explicit bind mounts with `create_host_path: false` so missing destination paths
fail rather than silently creating host directories. Puller networking is
disabled; only the SSH cleanup worker has bridge networking.
Both workers see identical destination paths: writable in the puller and
read-only in cleanup. Cleanup has no NFS source mount; only the restricted UARM
helper can remove a released source file.

## UARM 1.1.3 integration candidate

The recovered source is the versioned attachment on AILA-278,
`uarm-truenas-complete-bundle-v2-4f2ad9a.tar.gz` (attachment
`01a24088-0e3d-768e-9397-8091d4e7d165`). This integration retains its **7,200-second**
delay and the reviewed helper byte-for-byte. It fixes missing read-only
destination mounts in cleanup, restores supplementary group configuration, and
allows cleanup to start first with empty state.

Deploy this Compose project **on TrueNAS**, not with UARM's host Compose file.
It is a separate machine/lifecycle; `deploy/deploy.sh` does not manage it.
Build from the reviewed release checkout and retain the persistent ledger when
upgrading. Do not reuse the old ARM NFS volume or ledger for UARM.

This is not evidence that Odyssey has reached the actual NAS. Before activating
cleanup or declaring the 1.1.3 prerequisite passed:

1. Complete `docs/released-cleanup.md` preflight and staged forced-SSH/sudo,
   target-filesystem, large-file timing, and interruption/recovery checks.
2. With cleanup dry-run, pull the existing Odyssey publication to the configured
   final library. Record the exact source/target paths, sizes, SHA-256 digests,
   and ledger confirmation. Confirm exactly one target copy exists.
3. Pull again and record no new copy/data transfer, unchanged target inode,
   digest, and confirmation. Cleanup must still re-hash before deletion.
4. Demonstrate failed transfer/verification preserves the source with disposable
   data on those mounts. Never damage Odyssey to exercise a failure.
5. After two real hours from confirmation, enable qualified cleanup and record
   helper success, local source absence, and the unchanged verified NAS copy.
   Do not backdate the production ledger to bypass the retention period.

Do not tag, deploy, or describe UARM 1.1.3 as qualified from fixture tests alone.

## Test

From the bundle root, run:

```sh
python3 -m unittest discover -s tests -p 'test_truenas*.py' -v
```

The expanded test command including helper recovery coverage is listed in
`TEST-RESULTS.md`. Its end-to-end fixture creates an empty ledger and disposable
source/destination, runs the real puller to copy and verify a fixture, restarts
it and checks `confirmed_at` is unchanged, then routes the real cleanup client's
request through an isolated local transport to the real helper with a fixture
root. The source survives before 7,200 seconds and only the source is removed
afterward; the TrueNAS copy remains. No production SSH, NFS, or media is touched.
