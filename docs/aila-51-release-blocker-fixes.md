# AILA-51 release-blocker fixes — 2026-11-25

This increment addresses the two findings in the independent review of
`c816e6a`. It does **not** qualify a physical disc, resolve NUC recognition
performance, or deploy UARM. The earlier checkpoint report remains historical.

## Durable deletion and recovery

`uarm/deletion.py` replaces unlink-before-SQL with a journaled protocol:

1. Under `BEGIN IMMEDIATE`, recheck the exact source, pending request ID and
   unpublished terminal state. Persist a `manual_deletions` row containing
   original/staged paths, device/inode/size identity, actor and timestamps;
   mark the source `deleting`, retaining technical evidence and an audit.
   SQLite WAL uses explicit `synchronous=FULL`.
2. Create a no-replace hard link named `.delete-<request-id>.<extension>` in
   the same owned source directory. Sync the file and directory. The original
   name still exists. No bytes can be removed before this durable stage.
3. Commit the deletion decision and audit in SQLite. Only after that commit,
   unlink the original and staged names, checking their identities and syncing
   their directory. No directory is recursively deleted.
4. Atomically finalize `deleted`, `retained_media=false` and the completed
   actor/time audit. Technical evidence, identification, photos and history stay.

Both candidate retention paths remain journaled while cleanup is pending.
After the deletion decision commits, retention is explicitly indeterminate
(`retained_media=null`, `cleanup_pending=true`) until finalization; an interrupted
unlink does not leave a false positive claim that media is still retained.
`process_requests` resumes journaled deletions before processing new requests,
including operations whose JSON result is `attempted` or `blocked`. It does
not replay arbitrary attempted publications. An absent final JSON result is
reconstructed from the deletion journal. A replaced file, changed source state,
symlink or unknown ownership blocks cleanup rather than deleting on guesswork.
New actions and publication cannot repurpose a `deleting` source.

The three durable phases are `prepared`, `committed`, `completed`. An operation
interrupted after the final unlink but before the final SQL commit still has a
durable deletion decision; restart finalizes its retention record and audit.
The audit distinguishes requested, decision-committed and completed times.

Tests use disposable files under ignored state. They cover **19 SQLite
write/commit failure cases**, **20 filesystem/crash boundary cases**, worker
result-write loss, stale/replaced files and six real child-process `os._exit`
interruptions, including an abandoned SQLite transaction. Each case closes and
reopens state, runs recovery and checks media, retention, audit and idempotence.
These are crash/fault simulations, not a physical power-cut durability claim.

## Explicit expected-presentation manifests

`uarm/presentations.py` verifies a persisted `presentation_manifest` bound to
the cycle ID and SHA-256 of the retained scan. A complete independent inspection
or explicit human confirmation must declare:

- every expected canonical program/version, **including confirmed single
  versions**; a missing angle message never implies a single version;
- every selected source's canonical identity, label, playlist, angle, segments,
  expected duration, chapter count and original video/audio/subtitle inventory;
- source-hash-bound independent label evidence, not an angle-order guess;
- every excluded source, with evidence. An alternate of a selected playlist
  cannot be hidden as an extra or a purported duplicate.

Each source requires completed technical evidence, its source ID and verified
segment integrity. All still-detained files are checked for size and SHA-256
before any automatic publication. Stream inventories compare multiplicity,
codec, language and available quality properties; chapter counts and durations
must agree. Distinct variants of one program share the same canonical episode,
but require different files and different hash-bound frames at matching,
in-duration sample points. Labels are never inferred from angle 1 versus 2.

Unknown/localized/changed `.mpls` messages mark the scan ambiguous. Raw messages
remain retained. Manifest absence, ambiguous scan, missing expected version,
failed extraction, stale evidence, bad mapping, missing audio/subtitles or
unproven differences cause precise detention reasons.

The production policy checks the whole required set and identified episode set.
The lower-level release function also enforces the manifest, including a fresh
check under the write lock used by deletion. A model cannot bypass it by
selecting another category or calling another publication path. Confirmed
variants get independent names such as:

```
Star Trek TOS - S01E01 - OriginalVFX.mkv
Star Trek TOS - S01E01 - EnhancedVFX.mkv
```

An explicitly declared single version named `Main` preserves existing unsuffixed
filenames. The persisted manifest still records that version explicitly.
Benchmark dry-run classifications remain hypothetical and cannot move media.
The separate, deliberate manual **Publish despite warnings** action retains
the requested incomplete-rip override and audit; an ordinary correction is not
an implicit bypass of presentation completeness.

Fixture tests demonstrate successful confirmed-single and complete-pair
verification/publication, including OriginalVFX on angle **2**, plus detention
for one visible version of an expected pair, localized/changed scan messages,
bad labels/mapping, failed extraction, changed sibling bytes, missing
audio/subtitles/chapters/segments, identical files/frames and incomplete episode
coverage. All technical/frame records in these tests are synthetic.

### Remaining integration limits

There is intentionally no automatic builder that guesses a manifest from OCR
or the absence of a MakeMKV message. An authoritative full inventory must come
from independent disc/playlist inspection or a confirmed reference. Existing
unmanifested video attempts now remain detained, not silently grandfathered.
The current physical extractor does not yet establish the required segment
integrity and distinguishing-frame proofs; this increment does not fabricate
them. Physical TOS qualification and the larger workflow acceptance remain open.
The all-required-file hash checks add publication I/O; no throughput improvement
is claimed. NUC profiling remains separate and production defaults are unchanged.

## Validation results

- `python -m unittest discover -s tests -q`: **264 run, 262 passed, 2 skipped**.
- The focused deletion-recovery suite: **9 tests passed**, including the
  fault matrices and six abrupt child exits.
- `python -m scripts.test_detained_editor`: **passed** in Chromium, including
  desktop/390px portrait, host move collision, retained corrections, explicit
  publication/move and targeted deletion/history.
- JavaScript syntax and `git diff --check`: **passed**.

The full suite still emits a pre-existing unclosed SQLite connection
ResourceWarning. No NUC benchmark or physical-disc test was run in this fix
increment. Independent re-review is still required before redeployment.

## Migration and rollback

Opening state adds `manual_deletions`; existing cycle/source records are not
rewritten or deleted. No migration or service restart was run on production.

Before an eventual rollout, stop only the relevant UARM worker/Web components
at a safe idle boundary and use SQLite's backup API; retain the recorded deployed
image/worktree and existing private configuration without printing or committing
credentials. The old deployment remains `20a2b76`.

**The earlier checkpoint's “no SQL schema migration” note does not apply to
this increment.** Before rolling back to old code, finish/reconcile pending
`prepared`/`committed` deletions with this implementation, or keep the worker
stopped and preserve their journals and staged links for recovery. Old code
does not implement this journal. Never delete staging names manually to make
the board look clean, restore a stale database over new media activity, retract
released files, or touch externally collected media as part of rollback.
