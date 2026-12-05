# AILA-281 integration candidate and operator checks

## Local evidence (2026-12-05)

The interrupted worktree already merged `feat/aila-281-puller-integration`
(`a728537`) onto main `797189e`, producing `3d7a853`. After independent review,
local main fast-forwarded from `797189e` to the exact reviewed candidate
`1896573d2664b33e727b55a148546abb58bf0e75`, without conflict or code changes.
The recovered protected-cleanup changes match
`.work/a281/bundle` for both clients, Compose, both host helpers, the install
guide and cleanup-YAML generator. Review cleared merging with cleanup disabled,
**not production deletion or installation**. No deployment or tag was made.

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
That log and the camera-dependency path above are specific to the original
development host; neither is a portable dependency or a delivered test artifact.
It is not proof of NAS, ZFS, SSH, ACL, retention, or physical-rip qualification.

### Portable focused command

Run from the repository root (or the review bundle's extracted `source/`).
Python 3 and Docker Compose CLI are required for all rendering checks. The
container opt-in also needs `sudo -n docker` access and the
`python:3.12-alpine` image. Without that access, omit the opt-in and report the
skipped container tests; do not claim container qualification.

```sh
UARM_TEST_PASTE_DOCKER=1 python3 - <<'PY'
import unittest
loader = unittest.TestLoader()
suite = unittest.TestSuite()
for pattern in (
    "test_cleanup*.py",
    "test_released_cleanup*.py",
    "test_truenas*.py",
    "test_voyager_copy.py",
):
    suite.addTests(loader.discover("tests", pattern=pattern))
result = unittest.TextTestRunner(verbosity=2).run(suite)
raise SystemExit(not result.wasSuccessful())
PY
```

Independent review ran 93 tests successfully with 2 container tests skipped.
Its opt-in container run failed at host `runc` initialization with a sysctl
permission error, before UARM code ran; it did not independently confirm the
two container checks that passed on the development host.

## Installation references

- Copy/audit-only installation: `truenas/PASTE-DRY-RUN.md`, then
  `truenas/LIVE-COPY.md`. Keep the existing app/project, host settings and
  ledger/source volumes. Do not start a second copier or reset its ledger.
- Protected cleanup candidate: `docs/CLEANUP-INSTALL.md`. Keep
  `CLEANUP_ENABLE_DELETE: "0"` in production. Review cleared code integration
  only. Linus may qualify the reviewed flow in isolated disposable storage;
  that is not production enablement. Confirm all category dataset mappings,
  snapshot retention and that no job releases holds. Do not use the protected
  YAML as a shortcut around these prerequisites.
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
| 4: failed transfer retains source | In the isolated fixture, separately deny destination writes and inject a copy/read-back failure. Also exercise missing destination, wrong digest, missing hold, forged proof, replayed nonce, expired confirmation and interrupted cleanup. | Pass only if the original source bytes survive (or remain recoverable in the documented pending claim), no false transfer/cleanup completion appears, and retries do not duplicate or overwrite another target. Authorization rejection must create no new pending claim or nonce record (a replay's existing nonce stays recorded). An interrupted claim must retain its pending media/journal and block retries. A protected retained copy must survive cleanup interruption. |

### Operator prerequisites and retention responsibilities

- Replace the music/audiobooks **PLACEHOLDER** mappings in
  `docs/CLEANUP-INSTALL.md` using actual `findmnt` evidence; check every category's
  dataset root/subdirectory against both host config and Compose.
- Synchronize NAS and UARM clocks (for example via NTP), and verify their UTC
  offset before qualification. The helper tolerates confirmations issued at
  most 60 seconds in its future and rejects those older than 900 seconds;
  the client uses a stricter 600-second freshness limit. Clock skew or delay
  can therefore cause safe refusals. Never weaken freshness checks to work
  around clock problems.
- The NAS signer and UARM helper share an HMAC key. Compromise of the helper's
  UARM account/key can forge confirmations; this design trusts those hosts and
  their administrators. Keep the key private and access-restricted; never
  include it in reports, bundles or logs.
- Held snapshots are never automatically released or destroyed. Before any
  future production enablement, Linus must define capacity monitoring, alert
  thresholds, review cadence and who may manually release holds. Do not release
  a hold while recovery or an ambiguous deletion is outstanding; verify the
  required retained copy before deciding protection is no longer needed.
- `/var/lib/uarm-cleanup/used` has no pruning: single-use nonce files accumulate.
  Monitor its space/inodes and retain it across restarts. No automated nonce
  pruning or clearing is approved; it is replay-protection state.
- For forged, mismatched, expired or replayed authorization, assert source bytes
  unchanged and no new `.cleanup-pending` claim. Replayed nonce state already
  exists and must remain. Invalid proofs are refused before consuming a nonce.
  In contrast, a valid proof is consumed **before** source verification/claim;
  a later source mismatch may legitimately burn that nonce without deleting.
  An interruption after claim must leave `.cleanup-pending/media` and its journal
  for the documented operator recovery, never automatic cleanup.

**Production deletion remains off.** Passing disposable checks 2–4 provides
qualification evidence, not permission to flip the production flag in this
handoff. Linus owns those checks; production enablement is a later explicit
decision after reviewing the evidence and retention/operational prerequisites.

The existing Voyager-specific verifier is useful for its four named TV
episodes; it is **not** an Odyssey verifier. For any acceptance check, unknown
or missing evidence means pending/fail. Agents have no NAS access and performed
none of these NAS checks, deployments, service restarts or real-media deletions.
