# AILA-281 copy/audit safety revision (2026-12-04)

## Standalone-paste packaging follow-up

`compose.paste-dry-run.yaml` now embeds the exact reviewed `9302c91` Python source
with a launch banner; it has no build or companion-file dependency. Maintainer
generation checks pinned source digests and tests compare the rendered commands.
The host-settings anchors and dry-run flags do not inherit an older `.env`.

Validation from an otherwise empty directory:

- Compose render and both embedded Python compilations passed.
- All four standalone tests passed with `UARM_TEST_PASTE_DOCKER=1`, including
  actual container startup and a foreground one-shot candidate scan, not just
  syntax validation.
- Final combined regression run: **23 client/puller/Compose/paste tests,
  28 helper/recovery tests, and 18 evidence-workflow tests passed — 69 distinct
  tests**, with the opt-in container test enabled (none skipped).
- `up --no-build --wait` started state-init, puller and audit. The one-shot scan
  logged `DRY-RUN movies/Fixture/Fixture.mkv`, retained the source and produced
  no media copy. The test cleaned up only its own containers/volumes.
- Host settings and NFS were substituted with disposable local binds; the
  directory contained only the YAML. No build was performed, no registry fetch
  was exercised (cached stock Python image), and no native TrueNAS/NFS/ACL or
  Odyssey startup is claimed.

An initial harness startup attempt failed before the final test above; fixture
settings were subsequently made literal instead of relying on sudo forwarding
environment. The final standalone file likewise has explicit host anchors.
See `PASTE-DRY-RUN.md` for exact host prerequisites and original packaging evidence.

**Hold 1.1.3 activation. Automatic cleanup is NOT implemented safely for the
available mutable NAS library, so this revision never deletes a source.**
It implements the requested fail-closed fallback, not an immutable NAS backend.

## Review finding and disposition

Independent review of `79b48f2` reproduced destination corruption between the
client hash and helper unlink, leaving no intact copy. A second hash cannot
close that window. The previous report's source-only fixture did not demonstrate
protection against concurrent destination writes.

The client now logs an explicit protection-unavailable skip after two-hour
eligibility, sends no SSH request, writes no cleanup-completion record, and
retains the source. `CLEANUP_DRY_RUN=0` cannot bypass this. The public host CLI
also rejects valid `delete-v1` with nonzero `status:skipped`,
`reason:destination_not_protected`, without invoking its retained legacy
source-namespace primitive. Compose cleanup has neither credentials nor network.

No unverified boolean, chmod, advisory lock, read-only bind, or extra hash is
accepted as enforced retention. A future backend must provide a durable,
independently verified immutable retained copy, bind its identity to commit,
protect it against mutation/replacement/destruction throughout deletion, and
retain it across interrupted or ambiguous completion. None is claimed here.

### Previous ctime flake

The previous tests passed on this runtime, but independent review reported
`test_ctime_detects_restored_size_and_mtime` failing 5/6 runs on ZFS due to
indistinguishable ctime ticks. That invalidates any cross-filesystem reliability
claim for the old test. It was not a loss of retained pending bytes.

The revised test explicitly injects a changed observed ctime. A separate test
forces indistinguishable ctime and verifies the post-claim rehash rejects the
changed bytes, preserving media/journal in pending and rejecting retries. Neither
test relies on sleeping or the filesystem clock advancing.

## Recovered implementation and changes

Source: AILA-278 attachment `01a24088-0e3d-768e-9397-8091d4e7d165`,
`uarm-truenas-complete-bundle-v2-4f2ad9a.tar.gz`.
Archive SHA-256:
`3149ceb48e02be80eb5a0571d3d3940a5a9a05f9a801603f2414a2b20031b076`.

The earlier user follow-up explicitly changed cleanup from three days to
**two hours**, superseding the original script's delay. This candidate keeps
that 7,200-second delay. The source-namespace primitive is retained for legacy
recovery tests, but the public helper CLI is **intentionally changed** from
`4f2ad9a` to reject digest-only deletion.

Deployment fixes: cleanup now mounts all four destination libraries read-only
at the same paths used by the puller. Without these mounts the recovered
Compose service cannot verify its ledger targets. Both workers get the
configurable supplementary dataset group. Cleanup also bootstraps the transfer
schema, so an empty-state startup race cannot crash it before the puller starts.

Commands run from the bundle root:

```text
python3 -m unittest discover -s tests -p 'test_released_cleanup*.py' -v
python3 -m unittest discover -s tests -p 'test_truenas*.py' -v
python3 -m unittest discover -s tests -p 'test_evidence_workflow.py' -q
```

Original safety-revision results at `9302c91` (before the four packaging tests):
**28 helper/recovery tests**, **19 client/puller/rendered-Compose tests**,
and **18 evidence-workflow regressions passed**: **65 distinct tests**.
The Compose regression invokes `docker compose config --format json` using only
the committed example settings; it does not start containers.

Additional foreground stability run: the changed-ctime, indistinguishable-ctime,
and interrupted-claim recovery tests each ran 20 times: **60/60 passed**.
No clock sleeps, production paths, or credentials were used.

The end-to-end case (`test_real_puller_restart_and_cleanup_share_empty_ledger`)
starts with a newly created empty SQLite file and disposable directories. It runs
the production puller implementation to copy a fixture media file, verifies the
published bytes, restarts the puller and confirms the stored `confirmed_at` is
unchanged. A second call is instrumented to fail if the copy pipeline is entered:
it succeeds without copying. Exactly one media target remains, its inode/mtime
and SHA-256 are unchanged, and no temporary copy remains.
It then invokes the real cleanup client at 7,199 and 7,200 seconds: no request
occurs before eligibility; at eligibility it emits the explicit protection skip.
The source and destination remain byte-intact, confirmation is unchanged, and
there is no completion row. This deliberately replaces the unsafe old fixture
that deleted the source after a single destination validation.

Other client tests cover the timer boundary and retry preservation,
missing/changed destinations, dry-run, multiple eligible rows, direct-call
fail-closed enforcement, and repeated protection-skip visibility. The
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
resetting their confirmation.

New adversarial regressions:

- Rewrite the destination with same-sized different bytes **after successful
  validation**: no SSH, no completion, intact original source retained.
- Atomically replace the destination **after successful validation**: same
  fail-closed result; the original source survives.
- Interrupt the transfer ledger commit after destination publication: both
  source and target survive; retry records the existing intact target without
  duplicating it or replacing its inode.
- Interrupt the legacy helper immediately after its atomic claim: source bytes
  survive in `.cleanup-pending/media` with the request journal. Retry is blocked.
  Recovery to an occupied newer public name fails without clobbering; a hard
  link to a free recovery name preserves the verified inode and digest.
- A valid old wire request to the revised public CLI returns nonzero skipped
  without calling the deletion primitive or creating pending state.

The rendered Compose regression checks matching
destination paths, read-only cleanup binds, shared ledger, default dry-run,
supplementary group, disabled networking on both workers, and no SSH mount.

## Still required before activation

- Actual Odyssey acceptance is **not passed**. A read-only check on this runtime
  found `/srv/uarm/released/movies/` empty and no `*Odyssey*`/`*odyssey*` path under
  `/srv/uarm/released/`. No configured TrueNAS execution endpoint was available
  for checking the final server copy. Locate the intended publication and NAS
  deployment before the live acceptance case; fixture results do not prove
  Odyssey was transferred, retained, or cleaned up.
- First implement and independently qualify an enforceable NAS protected-copy
  commit/recovery backend. **No amount of staging the current digest-only
  protocol enables source deletion.** Current behavior is copy + audit only.
- Read-only host preflight from `docs/released-cleanup.md`: actual publisher UID,
  umask, ownership, ACLs, ancestor modes, settled file link count, and local
  filesystem semantics.
- Stop/revoke older cleanup endpoints before deployment of any replacement.
  Follow the explicit operator-only pending recovery procedure; never clear a
  journal or pending file automatically, or equate absence with successful copy.
- Run target-filesystem tests and a two-hour staging cycle. No live NAS, SSH,
  permissions changes, original media, release tagging, or deployment occurred.
- Verify the actual TrueNAS NFS export and destination ACLs. Automatic cleanup
  and 1.1.3 activation remain on hold.
