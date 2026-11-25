# AILA-51 implementation checkpoint — 2026-11-25

**Partial implementation, not deployment acceptance.** Independent review must
precede redeployment, as requested in the current Lead handoff. Production was
not switched or restarted. No original optical media was read or extracted.

## Recovery and isolation

Recovered commit `20a2b76c5afc96baf9437e2631593f28ed720d82` from
`feature/evidence-workflow`. The existing deployed worktree runs that commit.
The main worktree contains unrelated uncommitted camera/focus/benchmark work;
it was preserved, not absorbed, reset or committed. This checkpoint is on
`feature/aila-51-integrated`, in a separate worktree under ignored `state/`.

## Implemented and tested

- Editable `uarm/recognition_profiles.json`: `current-nuc`, `gpu-performance`,
  `gpu-qwen-alternative`. Explicit environment settings override profile values.
  Profile selection remains opt-in; existing production configuration is unchanged.
- GLM-OCR Q8 → compact, normalized, deduplicated OCR → MiniCPM-V 2.6 Q8;
  Bonsai 9B receives only photographs and its independent prompt. Original
  observations and raw OCR remain separate from compact prompt text. Completed
  OCR is persisted under state even if a subsequent inference fails. Coordinates
  are explicitly unknown, not invented.
- CPU profile requests four threads, CPU-only placement, bounded deadlines,
  zero retries and `keep_alive=0`. Successful requests run sequentially. After
  Engine 1 failure, Engine 2 is not started because remote completion is uncertain.
- MakeMKV scan retains explicit playlist/angle-to-title message associations.
  Selection preserves all explicitly exposed angles independently and no longer
  treats equal coarse segment/stream lists as verified duplicates. Multi-angle
  sources remain detained pending labeling, association and branch verification.
- Responsive review panel, photograph link, separate immutable drive-format facts,
  expandable raw/field evidence, best-observation prefill, retained drafts,
  explicit incomplete-rip warning, repeat-click disabling and host-result checking.
  Host queue acknowledgement no longer discards corrections before a move succeeds.
- Host-side pending-action rejection, exact request-ID validation, transactional
  stale-state rechecking for deletion, and actor/time/no-retained-media audit.
  Manual detention may supersede a queued action. Existing source hashes,
  records and evidence remain after deletion.

Validation:

```
python -m unittest discover -s tests -q
# 235 tests run, OK, 2 skipped (233 passed)
python -m scripts.test_detained_editor
# Chromium: PASS at 1280px desktop and 390px portrait
node --check uarm/static/app.js
git diff --check
```

The browser fixture tests prefill, narrow-screen overflow, draft preservation,
override cancellation/confirmation, host-side collision, retry with a corrected
title, successful publication/move, targeted deletion and retained history.
All media are synthetic, under ignored state. Test dependencies were installed
in a dedicated state-local virtual environment. Chromium's missing accessibility
and X composite/damage libraries were installed without restarting services.
The unit suite still emits an unclosed SQLite connection ResourceWarning.

## Actual NUC measurements — failure, not qualification

Host: Intel Core i7-10710U, six physical cores / twelve logical CPUs,
32,041,720 KiB RAM (~30.56 GiB). Existing swap use was already ~1.1 GiB.
Used one retained V6 original high-resolution photograph through the existing
UARM loopback Ollama bridge. No physical drive or camera operation.

1. Initial 4096-token profile failed in 10.61 seconds: the upstream Bonsai
   runner reported 4791 input tokens exceeding its context. This motivated an
   explicit increase to 8192, not a silent model substitution.
2. At 8192: **360.23 seconds, no successful recognition pair**. Engine 1
   timed out at its 120-second OCR deadline, so MiniCPM was not reached;
   Engine 2 timed out at 240 seconds. This run preceded the fail-fast fix above.
   Minimum sampled host MemAvailable: 19,840,888 KiB (~18.92 GiB).
   Maximum total swap used: 1,147,680 KiB (~1.09 GiB), mostly pre-existing.
   Sampling is host-wide at 0.5 seconds, not model RSS or a cgroup memory limit.

Raw reports are retained in ignored state and attached to the issue handoff.
These failed runs **do not establish practical latency, absence of transient
swap I/O, or that the complete pair fits safely in 32 GB**. No smaller model
configuration has been qualified or substituted.

## TOS evidence and limitations

The supplied Paramount announcement returned a geographic-access block.
The supplied MakeMKV threads were read:

- <https://forum.makemkv.com/forum/viewtopic.php?t=980> contains historical
  explicit `00000.mpls (angle 1)` / `(angle 2)` → separate title IDs.
  This supports two independently extracted presentations sharing segments,
  not two canonical episodes or a universal original/enhanced angle ordering.
- <https://forum.makemkv.com/forum/viewtopic.php?t=24031> discusses as-broadcast
  versus new-effects versions and corrupt online folder backups. It is not
  evidence that the installed release has the same extraction issue.
- <https://forum.makemkv.com/forum/viewtopic.php?t=17786> reports old 1.12.3
  failures and stream-selection pitfalls. No downgrade was performed.

The private installed MakeMKV 2.0.0 binary was invoked **without devices,
credentials or network** in its existing Bookworm runtime. `--help` is not a
recognized flag (exit 1), but usage confirms `mkv <source> <title id>
<destination folder>`. UARM already extracts by individual title ID without
reencoding. No dedicated CLI angle switch was demonstrated. No BDMV structure
inspection command was found in `/usr/bin`. No current TOS scan, `.mpls`/
CLPI parse, distinguishing footage, stream-preservation measurement or
physical angle extraction has been obtained.

## Remaining work before full independent acceptance and redeployment

- Make recognition finish on this NUC: investigate selected crops/downscaling,
  cancellation through the bridge, memory admission/hard limits, cross-process
  scheduling and measured smaller alternatives if necessary. The GPU profiles
  are configuration candidates, not GPU benchmarks or independent GPU placement.
- Wire reusable episode/presentation manifests through extraction, Engram and
  publication. Current angle handling deliberately detains; it does not yet
  prove OriginalVFX/EnhancedVFX labels, completeness of each required variant,
  chapters, branch-point samples, identical-file deduplication or all original
  audio/subtitle streams. Unknown/localized angle messages are not inferred.
- Finish dated detention directories and their compatibility/recovery migration.
  Existing dated production release directories remain unchanged.
- Complete UI coverage for full-resolution originals/crops, per-field structured
  evidence instead of JSON disclosures, TV episode ranges/disc and all edition
  fields, sticky mobile actions, keyboard/touch audit and the sub-minute target.
- Expand integrated race/crash/variant tests, run a clean build, make consistent
  state backups, then review and redeploy. This checkpoint is not a claim that
  the issue's complete acceptance criteria are delivered.

## Rollback procedure for the eventual reviewed rollout

Nothing from this checkpoint is deployed; immediate rollback is unnecessary.
The unchanged Web endpoint is host-local `http://127.0.0.1:18736`; this is not
an announcement of a newly deployed editor or LAN reachability.
The unchanged status API responds; UARM Web, bridge, Engram, hardware supervisor
and camera preview are running. Production currently reports “Waiting for
optical drive” and “optical drive serial not confirmed; refusing unmatched
mechanism”; Web reports vision “not configured”. No drive identity check was
bypassed and no service was restarted to conceal these blockers.

Before a future rollout:

1. Record current UARM image ID and preserve it with a rollback tag; retain the
   clean deployed worktree at `20a2b76`. Keep existing private settings in place;
   never commit, print or distribute credential files.
2. Stop only `uarm-hardware.service` and the UARM Compose `web` service, after
   confirming no active rip/host request. Do not stop the camera, Engram, shared
   Ollama or unrelated stacks merely for this rollout.
3. Use SQLite's online backup API for `state/uarm.db`; retain source-path/media
   inventories and the non-secret deployment configuration. Never copy only a
   live SQLite main file while ignoring its WAL.
4. Switch deployment configuration to the reviewed candidate with the same
   UARM state/media roots, build Web, start it with `--no-deps`, then start
   the hardware supervisor. Verify both health and actual recognition profile.

If health or guarded fixture checks fail, stop only these two UARM components,
restore their recorded worktree/image/configuration, then restart and verify
health. This checkpoint adds no SQL schema migration, so retain the current
database and accumulated records; **do not overwrite it with a stale backup
after processing new media**. Never undo publication, touch externally collected
files, or delete a detained attempt as part of rollback.
