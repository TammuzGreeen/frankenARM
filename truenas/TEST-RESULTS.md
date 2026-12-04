# AILA-281 disposable integration test result (2026-12-04)

## Recovered implementation and changes

Source: AILA-278 attachment `01a24088-0e3d-768e-9397-8091d4e7d165`,
`uarm-truenas-complete-bundle-v2-4f2ad9a.tar.gz`.
Archive SHA-256:
`3149ceb48e02be80eb5a0571d3d3940a5a9a05f9a801603f2414a2b20031b076`.

The earlier user follow-up explicitly changed cleanup from three days to
**two hours**, superseding the original script's delay. This candidate keeps
that 7,200-second delay and the helper byte-identical to reviewed `4f2ad9a`
(SHA-256 `cac923cc49c4ec7dbea7b64976ef1f42db769e6b2dd6d6ce5d0b882735614e99`).

Deployment fixes: cleanup now mounts all four destination libraries read-only
at the same paths used by the puller. Without these mounts the recovered
Compose service cannot verify its ledger targets. Both workers get the
configurable supplementary dataset group. Cleanup also bootstraps the transfer
schema, so an empty-state startup race cannot crash it before the puller starts.

Commands run from the bundle root:

```text
python3 -m unittest discover -s tests -p 'test*cleanup*.py' -v
python3 -m unittest discover -s tests -p 'test_truenas*.py' -v
python3 -m unittest discover -s tests -p 'test_evidence_workflow.py' -v
docker compose --env-file truenas/.env.example -f truenas/compose.yaml config --format json
git diff 4f2ad9a --exit-code -- scripts/uarm-released-cleanup.py
```

Results: first command **33 passed**, second **16 passed** (8 overlap:
**41 distinct helper/client/puller/Compose tests**). Evidence-workflow regressions:
**18 passed**, with one existing unclosed-SQLite ResourceWarning. Rendered Compose
configuration validation and helper byte-identity check also succeeded.
The bundled `scripts/uarm-released-cleanup.py` is byte-identical to helper
revision `4f2ad9a`; the recovery guide includes correction `e0711d4`.

The end-to-end case (`test_real_puller_restart_and_cleanup_share_empty_ledger`)
starts with a newly created empty SQLite file and disposable directories. It runs
the production puller implementation to copy a fixture media file, verifies the
published bytes, restarts the puller and confirms the stored `confirmed_at` is
unchanged. A second call is instrumented to fail if the copy pipeline is entered:
it succeeds without copying. Exactly one media target remains, its inode/mtime
and SHA-256 are unchanged, and no temporary copy remains.
It then invokes the production cleanup client through an isolated
local transport into the real helper with a disposable released-root override:
at 7,199 seconds no request occurs and the source remains; at 7,200 seconds the
client sends `delete-v1` with `v`, `relative_path`, `size`, `mtime_ns`, and the
verified lowercase SHA-256 digest. The helper removes only the source, the
TrueNAS destination remains intact, and the client records completion in that
same database.

Other client tests cover the timer boundary and retry preservation,
missing/changed destinations, dry-run, rollback-journal multi-row ledger writes,
timeout continuation/retry, and repeated pending-recovery error visibility. The
helper tests cover path, identity, permissions, concurrency, no-clobber
recovery, retry, and failure cases. All client fixtures are created under the
repository's ignored `state/` and disposed after each test; no production NFS,
SSH endpoint, credentials, or media were used.

New failure regressions exercise the real copy pipeline with failed hard-link
delivery and failed destination checksum verification: neither commits a
transfer, neither becomes cleanup-eligible, and source bytes survive. Missing
targets, same-size destination corruption, and conflicting existing targets also
prevent deletion. A retry after failed verification accepts the intact existing
target without duplicating it. All four categories repeat without copying or
resetting their confirmation. The rendered Compose regression checks matching
destination paths, read-only cleanup binds, shared ledger, default dry-run,
supplementary group, and disabled puller networking.

## Still required before activation

- Actual Odyssey acceptance is **not passed**. A read-only check on this runtime
  found `/srv/uarm/released/movies/` empty and no `*Odyssey*`/`*odyssey*` path under
  `/srv/uarm/released/`. No configured TrueNAS execution endpoint was available
  for checking the final server copy. Locate the intended publication and NAS
  deployment before the live acceptance case; fixture results do not prove
  Odyssey was transferred, retained, or cleaned up.
- Read-only host preflight from `docs/released-cleanup.md`: actual publisher UID,
  umask, ownership, ACLs, ancestor modes, settled file link count, and local
  filesystem semantics.
- Staging verification of the deployed helper, forced SSH command, sudo
  restrictions, crash recovery, and retry behavior.
- Run helper tests and a two-hour staging cycle on the target filesystem;
  investigate filesystem-specific timestamp/ctime behavior and time two hashes
  of a representative large file against the client's SSH timeout.
- Verify the actual TrueNAS NFS export and destination ACLs. Cleanup remains
  dry-run until all checks pass and activation is explicitly configured.
