# AILA-281 integration candidate and operator checks

## Local evidence (2026-12-05)

The interrupted worktree already merged `feat/aila-281-puller-integration`
(`a728537`) onto main `797189e`, producing `3d7a853`. Main itself has not
received this merge. The recovered protected-cleanup changes match
`.work/a281/bundle` for both clients, Compose, both host helpers, the install
guide and cleanup-YAML generator. They are retained as a **review candidate**,
not an approved or installed deletion backend.

From the candidate worktree:

```sh
PYTHONPATH=/home/linus/projects/UARM/state/.camera-deps:. \
  UARM_TEST_PASTE_DOCKER=1 python3 -m unittest discover -s tests -q
```

Result: **500 tests run, OK, 2 skipped**. A separate focused run of
`test_cleanup*.py`, `test_released_cleanup*.py`, `test_truenas*.py` and
`test_voyager_copy.py` with the same Docker opt-in passed **93/93, no skips**.
This includes actual foreground
Docker dry-run startup and two-scan copy/verifier tests, using disposable bind
mounts under ignored `state/`, not NFS or real media. Protected cleanup runs
against a **ZFS stub** and a local helper in place of SSH. SQLite
ResourceWarnings remain. The first run failed the embedded-source digest
assertion because `docker compose config` retains escaped `$$`; the test now
normalizes those escapes before comparing the embedded Python bytes.

The full log is retained locally under `state/aila-281-resume-full-tests.log`.
It is not proof of NAS, ZFS, SSH, ACL, retention, or physical-rip qualification.

## Installation references

- Copy/audit-only installation: `truenas/PASTE-DRY-RUN.md`, then
  `truenas/LIVE-COPY.md`. Keep the existing app/project, host settings and
  ledger/source volumes. Do not start a second copier or reset its ledger.
- Protected cleanup candidate: `docs/CLEANUP-INSTALL.md`. Keep
  `CLEANUP_ENABLE_DELETE: "0"` until independent review and disposable
  real-ZFS qualification pass. Confirm all category dataset mappings, snapshot
  retention and that no job releases holds. Do not use the protected YAML as
  a shortcut around these prerequisites.
- Recovery: `docs/released-cleanup.md`. An ambiguous deletion is not success;
  preserve the held snapshot and pending journal, and stop for operator recovery.

## NAS acceptance — Linus only

Linus reported Odyssey arrived correctly (check 1). That is owner evidence,
not an independently repeated NAS verification. Checks 2–4 remain pending.
Use **disposable publications**, isolated source/destination/state and the
same reviewed code for destructive/failure checks. Never damage an existing
Odyssey file or edit production confirmation timestamps to accelerate testing.
Record the candidate SHA, configuration, file sizes/SHA-256, timestamps,
relevant ledger/history rows and worker/helper output; do not share secrets.

| Check | Procedure | Pass / fail |
|---|---|---|
| 2: repeat pull | With cleanup disabled, record the disposable source/target digests, destination inventory and inode/mtime, and ledger `confirmed_at`. Run two completed worker scans; restart the worker and repeat. | Pass only if exactly one live destination remains, bytes/inode/mtime and confirmation time are unchanged, no temporary copy remains, and the second scan never enters the copy pipeline. Duplicate, rewrite, missing receipt or unreadable scope is failure/unverifiable, not pass. |
| 3: delete only after protection | After review and host installation, use an isolated disposable ZFS dataset. Keep the original confirmation time and observe the actual 7,200-second delay. Before eligibility verify source retention. Then obtain the held snapshot, independently hash its file, verify snapshot GUID and hold, and complete the signed recheck/helper flow. | Pass only if no early delete occurs, deletion is recorded only after verified protection, and the exact held bytes survive live-file replacement and an attempted snapshot destroy. Hold/journal must survive interrupted or ambiguous completion. Record the snapshot identity and hold; never release it automatically. |
| 4: failed transfer retains source | In the isolated fixture, separately deny destination writes and inject a copy/read-back failure. Also exercise missing destination, wrong digest, missing hold and interrupted cleanup. | Pass only if the original source bytes survive (or remain recoverable in the documented pending claim), no false transfer/cleanup completion appears, and retries do not duplicate or overwrite another target. A protected retained copy must survive cleanup interruption. |

The existing Voyager-specific verifier is useful for its four named TV
episodes; it is **not** an Odyssey verifier. For any acceptance check, unknown
or missing evidence means pending/fail. Agents have no NAS access and performed
none of these NAS checks, deployments, service restarts or real-media deletions.
