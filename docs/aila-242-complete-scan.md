# Reconciled complete MakeMKV scan capture (offline candidate)

The old subprocess diagnostic list retained only 2,000 lines. Using it as
`scan.txt` silently omitted later titles and angle presentations.

`MakeMKV.scan` now streams the subprocess's original bytes into an exclusive
run-owned `scan.txt`, independently of the unchanged bounded diagnostic list.
The file is exclusive and mode 0600, flushed during capture and fsynced on
completion; on failure/cancellation, available bytes remain and fsync is
attempted without masking the original exception. Short writes are errors.
Inventory parsing reads this file, not the diagnostic list.
Subprocess failure never yields a selectable inventory.

There is **one acceptance path**: `MakeMKV.scan` calls
`parse_info(capture, require_complete=True)` and uses `IncompleteScanError`.
The separate `complete_info`/`IncompleteScan` API from `20998334` is not added.
Main's title/angle announcement accounting is retained and extended to operate
independently of bounded diagnostic storage.

Physical scan parsing requires exactly one nonnegative `TCOUNT` (at most
100,000), all declared zero-based title IDs, TINFO/duration records for every
title, strictly parseable inventory records, UTF-8, final line termination and
accounted-for explicit title/angle announcements. Missing or conflicting
announced angle mappings fail closed. Legacy `parse_info` calls remain
permissive by default for historical excerpts; `MakeMKV.scan` always uses the
strict mode. Unrecognized/localized playlist messages retain the existing
ambiguous-presentation detention behavior.

Both subprocess and strict-parser diagnostics are bounded to 2,000 lines of
8,192 characters; semantic title/angle sets and inventory scale with the bounded
title-ID space, not with repeated diagnostics. Error cleanup drains bounded
chunks rather than allocating all remaining output. Original record values
larger than the diagnostic clipping length survive in raw capture/inventory.
The existing subprocess line limit and CSV field-size limit remain protective
limits: exceeding them refuses the scan, never accepts a clipped inventory.
Bytes already captured remain; a rejected oversized line may not be retained
in full.

`scan-status.json` starts as `capturing`, `inventory_usable: false`. Only
successful capture/fsync, validation and durable status commit can return an
inventory and report `complete`. Failure/cancellation attempts an `incomplete`
status; storage errors retain their errno for upstream recovery. If storage
also prevents reporting, the previous status and available capture remain.
Status files are audit records, not an independent authorization to select or
resume a scan. A crash/ambiguous status never authorizes reuse of an inventory.

The hardware supervisor preserves an incomplete-scan reason in
`format-attempts/<scan-id>.json` and aborts before `run_real`/selection rather
than hiding it behind a generic format error or retrying the partial inventory.
The scan itself is retained for diagnosis. Existing detained media are untouched.

## Offline qualification

Run from the candidate worktree (add the installed camera dependency directory
to `PYTHONPATH` when needed):

```sh
PYTHONPATH=.:tests python3 -m unittest test_complete_scan test_scan_safeguards test_extract test_hardware test_presentation_workflow -q
```

`test_complete_scan` generates a 2,380-line executable fixture: 67 titles and
four explicit angle pairs, with every title's attributes after line 2,000.
It checks exact raw bytes including CRLF, a record longer than 8,192 characters,
and the final source-66 stream record; all title IDs, angles and clip mappings
must survive. Other fixtures cover the old 2,000-line cut, missing count,
partial last title, conflicting/missing announcements, nonzero process exit,
stall and cancellation. The supervisor regression verifies selection/extraction
is never reached and the failure reason is durable.

`test_scan_safeguards` ports all eleven `20998334` regression cases to the same
main acceptance path. It adds missing announcements despite a consistent
TCOUNT, conflicting angle declarations after diagnostic eviction, and truly
late angle declarations. It covers short-write, ENOSPC, raw fsync and durable
status-commit failure as well as cancellation/timeout. Both branches' hardware
regressions are retained: one checks the durable supervisor reason; the other
uses the actual fake-subprocess capture boundary to prove no cycle/coordinator
call or retry on partial capture.

This is inventory/capture validation, not proof of complete source streams or
physical media integrity. A successful process and counted inventory do not
establish every Blu-ray clip's fidelity, episode identity, VFX label or a full
backup. Historical truncated scans are not repaired by deployment.

## Legacy newline comparison is not raw-capture acceptance

The old writer used `'\n'.join(...)`, so even some complete-inventory retained
files lack their final newline. Do not relax raw-capture acceptance or edit
production evidence to accommodate them. An offline disposable copy with only
one LF appended can check compatibility with real record shapes/counts, but is
not proof that the original file was a complete raw capture. Keep those results
separate from as-is acceptance and from synthetic fixture tests.

Previous offline observations: retained DVD inventories declared TCOUNT 1, 10
and 20 with IDs 0, 0–9 and 0–19. The legacy originals lack final LF; the
newline-normalized copies had complete record shapes. TOS S1D1 declared 67
titles but retained only IDs 0–3, so even adding LF cannot restore completeness.
Confirm fresh raw-byte acceptance, `--minlength`/title numbering, complete angle
coverage and practical timeout/stall limits during final physical qualification.

## Local reconciled-tree results (2026-12-06)

The combined regression command above passed **65 tests**, including all five
main scan tests, all eleven ported `20998334` cases, three new semantic/late-angle
cases and both hardware boundary regressions. Full discovery with the installed
camera dependencies and `UARM_TEST_PASTE_DOCKER=1` ran **528 tests, OK (2 skipped)**,
including the existing disposable-container tests. SQLite ResourceWarnings
remain. These are local software tests, not physical qualification.

## Remaining operational steps

Review and integrate this candidate before deploying through the normal tagged
deployment procedure. No service is restarted by these changes. Before a later
physical capture, verify idle qualified ownership and free storage, load the
reviewed code, then perform a fresh empty-tray close/open and calibration as
required by the supervisor. Wait for `ready_for_disc` before asking for insertion
and require insertion confirmation in the issue thread. Retain the complete
new scan and original MPLS/CLPI control files; any full-disc backup/missing-angle
extraction is separate physical work, not qualified by these fixtures.
