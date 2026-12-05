# Complete MakeMKV scan capture (offline candidate)

The old subprocess diagnostic list retained only 2,000 lines. Using it as
`scan.txt` silently omitted later titles and angle presentations.

`MakeMKV.scan` now streams the subprocess's original bytes into an exclusive
run-owned `scan.txt`, independently of the unchanged bounded diagnostic list.
The file is flushed during capture and fsynced on completion, failure or
cancellation. Inventory parsing reads this file, not the diagnostic list.
Subprocess failure never yields a selectable inventory.

Physical scan parsing requires exactly one nonnegative `TCOUNT`, all declared
zero-based title IDs, valid title durations, parseable inventory records and
accounted-for explicit title/angle announcements. Missing or conflicting
announced angle mappings fail closed. Legacy `parse_info` calls remain
permissive by default for historical excerpts; `MakeMKV.scan` always uses the
strict mode. Unrecognized/localized playlist messages retain the existing
ambiguous-presentation detention behavior.

The hardware supervisor preserves an incomplete-scan reason in
`format-attempts/<scan-id>.json` and aborts before `run_real`/selection rather
than hiding it behind a generic format error or retrying the partial inventory.
The scan itself is retained for diagnosis. Existing detained media are untouched.

## Offline qualification

Run from the candidate worktree (add the installed camera dependency directory
to `PYTHONPATH` when needed):

```sh
PYTHONPATH=.:tests python3 -m unittest test_complete_scan test_extract test_hardware test_presentation_workflow -q
```

`test_complete_scan` generates a 2,380-line executable fixture: 67 titles and
four explicit angle pairs, with every title's attributes after line 2,000.
It checks exact raw bytes including CRLF, a record longer than 8,192 characters,
and the final source-66 stream record; all title IDs, angles and clip mappings
must survive. Other fixtures cover the old 2,000-line cut, missing count,
partial last title, conflicting/missing announcements, nonzero process exit,
stall and cancellation. The supervisor regression verifies selection/extraction
is never reached and the failure reason is durable.

This is inventory/capture validation, not proof of complete source streams or
physical media integrity. A successful process and counted inventory do not
establish every Blu-ray clip's fidelity, episode identity, VFX label or a full
backup. Historical truncated scans are not repaired by deployment.

## Remaining operational steps

Review and integrate this candidate before deploying through the normal tagged
deployment procedure. No service is restarted by these changes. Before a later
physical capture, verify idle qualified ownership and free storage, load the
reviewed code, then perform a fresh empty-tray close/open and calibration as
required by the supervisor. Wait for `ready_for_disc` before asking for insertion
and require insertion confirmation in the issue thread. Retain the complete
new scan and original MPLS/CLPI control files; any full-disc backup/missing-angle
extraction is separate physical work, not qualified by these fixtures.
