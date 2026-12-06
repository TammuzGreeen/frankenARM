# Production presentation-manifest authoring

## Optional TV source-order checklist

`UARM_PUBLICATION_MAPPING=source-order` (opt-in; the default is `strict` until the
physical qualification run AILA-129) permits a separate, scan-bound
`publication_checklist` for ordinary TV discs without an independent manifest.
Two distinct local engines must establish non-conflicting identity and a known
episode set matching the selected-source count. Explicit source/episode
associations take precedence; remaining sources and remaining episodes are
paired in ascending order. Entries record `mapping_basis` as
`explicit-source-mapping` or `source-order-assumption`.

The report is `accepted_assumption`, **not** `verified`, with
`independently_verified=false` and unestablished version completeness.
`Main` is an output naming default, not an independently proven cut.
Strict mode (`UARM_PUBLICATION_MAPPING=strict`, default) retains the independent-manifest
requirement. Film and audio publication policies are unchanged.

Fallback cannot replace an existing presentation manifest/recipe, resolve
conflicting identity, ignore unresolved/deferred technical sources, or accept
known playlist/angle/overlapping-selected-segment ambiguity. Count mismatches
remain detained. The entire checklist is revalidated against the retained scan,
source IDs, durations, chapters, streams and output hashes at the publication
gate, including inside its write lock. Technical, photo/scan, manual-detention,
re-rip and collision checks still apply. Historical cycles are not automatically
reassessed. Change supervisor configuration while idle for future runs.

## Optional verified TV VFX filename positions

For the confirmed TOS naming request, add an optional integer `position` to
**each source entry** of an independently verified TV manifest/reference:

```json
{"source_id": 5, "program": "S01E01", "version": "EnhancedVFX", "position": 1}
```

This is only an excerpt: the existing scan/playlist/angle/clip, canonical
identity, stream/integrity, label and frame evidence are still mandatory.
Position is not part of `identity` and never supplies an episode or VFX label.
Do not derive labels from odd/even MakeMKV title IDs, angles or output positions.

The presence of any source `position` opts the entire manifest into this
two-digit TV dual-VFX profile:

- Every source must have a non-boolean integer position, unique and exactly
  `1..N` (at most 99 sources for this two-digit profile).
- Each independently identified program must contain both `EnhancedVFX` and
  `OriginalVFX`; all entries must have explicit episode identities within one
  canonical series/season.
- Positions must follow increasing episode number, with EnhancedVFX before
  OriginalVFX. The verifier checks the supplied identities/labels; it does not
  invent them from the position. Partial, duplicate, invalid or out-of-order
  positions detain the entire required set.

For S1D1, the **new complete scan** must support an exact-disc manifest requiring
four episode pairs/eight verified outputs. Its final basenames are:

```text
01 - Star Trek TOS - S01E01 - EnhancedVFX.mkv
02 - Star Trek TOS - S01E01 - OriginalVFX.mkv
03 - Star Trek TOS - S01E02 - EnhancedVFX.mkv
04 - Star Trek TOS - S01E02 - OriginalVFX.mkv
05 - Star Trek TOS - S01E03 - EnhancedVFX.mkv
06 - Star Trek TOS - S01E03 - OriginalVFX.mkv
07 - Star Trek TOS - S01E04 - EnhancedVFX.mkv
08 - Star Trek TOS - S01E04 - OriginalVFX.mkv
```

The existing TV/date/series/season directories remain unchanged. Position is
local to the exact-disc manifest, not a new box-wide episode numbering scheme.
It changes neither extraction order nor Jellyfin display order. Jellyfin's
handling of this prefix has not been qualified.

The verified report carries position through automatic publication facts.
Verified manual correction/publication also inherits it from the manifest;
callers cannot invent/change it. Even manual warning override cannot bypass
verification of an opted-in position profile. The whole set is rechecked under
the publication write lock. Existing manifests without positions keep their
existing paths and publication requirements.

Offline coverage: `tests/test_manifest_positions.py` uses four synthetic pairs
whose source/angle order deliberately differs from episode/VFX filename order,
checks all eight final paths, legacy paths and invalid positions/identity/labels.
`tests/test_presentation_workflow.py` additionally carries positions through
approved-reference authoring, decoded-frame verification and publication using
generated media. These fixtures do not qualify the real TOS disc or grant
permission to delete its retained files. No real S1D1 manifest is authored here.

Local validation (2026-12-06): **51 focused presentation/publication tests
passed**. Full discovery with development-host camera dependencies and disposable
Docker tests enabled ran **539 tests, OK (2 skipped)**. Existing SQLite
ResourceWarnings remain. This is software-only evidence, not Jellyfin or physical
disc qualification.

## Independently verified presentation manifests

This increment connects the reviewed fail-closed verifier to the existing
production scan, extraction and publication coordinator. It does not deploy
UARM or qualify a physical TOS disc. Recognition benchmarking is separate;
no recognition profile defaults or model measurements were changed.

## Flow

1. The existing configured masterlist loader retains an optional
   `presentation_plan` on a reference or on each `discs[]` entry.
2. A plan is eligible only when the local file belongs to the runner user,
   is not group/world writable, and explicitly records complete independent
   inspection, its confirmer and approval for automatic use. This is **not**
   the legacy helper's `approved` flag. It does not grant another recognition
   vote or change `trusted` recognition-reference status.
3. After the qualified production scan, `hardware.rip_once` passes these
   references to `run_real`. Exactly one approved plan must match the retained
   scan's SHA-256. The authoring code reuses `presentations.manifest_inventory`
   to check all titles, expected versions, playlist/angle mappings and exclusions,
   and compares the coordinator's inventory with the actual retained scan.
4. All required presentations are selected from that explicit plan, not from
   an uncertain movie/TV guess, duration heuristic or angle order. A frozen
   `presentation_recipe` and reference-file digest remain in cycle evidence.
5. Selected files stay busy (`writing`) until optical reads **and recognition**
   have finished. Publish/delete requests cannot race output verification.
   The verifier then sequentially decodes each complete retained video/audio
   output with bounded FFmpeg threads/deadlines. It extracts PNGs at independently
   established distinguishing positions and compares native-resolution RGB24
   hashes with the approved known-footage anchors. It rechecks the media hash
   before and after verification; stored media are never reencoded.
6. Actual output hashes, frame samples and verification receipts are persisted.
   Only then is the cycle-specific `presentation_manifest` constructed. The
   existing whole-set verifier checks durations, chapters, expected original
   video/audio/subtitle inventories, genuine differences and canonical episode
   association. Production policy still requires the existing identity,
   photograph/scan association, confidence, technical and publication gates.

Unknown mappings, ambiguous scans, conflicting approvals, missing expected
titles, failed extraction, mismatched footage or missing streams remain
detained. An expected pair is never silently changed into a single version.
Good and partial outputs remain in their owned attempt directories on failure.
Failed footage comparisons retain their sampled PNGs and source-hash provenance.
Deliberate audited manual publication despite warnings remains separate.

## Reference format

Use the existing `UARM_MASTERLIST_DIR`; there is no second application, service
or database. Plans can be placed directly on a reference with `facts`, or on
the relevant `discs[]` record in the existing series masterlist format.

An abbreviated pair plan has this shape:

```json
{
  "schema_version": 1,
  "category": "tv",
  "scan_sha256": "<SHA-256 of the complete retained scan.txt>",
  "frame_hash_algorithm": "ffmpeg-rgb24-sha256-v1",
  "authority": {
    "kind": "structure-inspection",
    "reference": "<independent complete inventory / known-footage reference>",
    "confirmed_by": "<operator or verifier identity>",
    "complete_inventory": true,
    "approved_for_automatic_publication": true
  },
  "expected": [
    {"program": "S01E01", "version": "OriginalVFX"},
    {"program": "S01E01", "version": "EnhancedVFX"}
  ],
  "sources": [
    {
      "source_id": 0,
      "program": "S01E01",
      "version": "OriginalVFX",
      "playlist": "00000.mpls",
      "angle": 2,
      "segments": [1, 2, 3],
      "duration_seconds": 3000,
      "chapters": 5,
      "streams": [
        {"codec_type": "video", "codec_name": "vc1"},
        {"codec_type": "audio", "codec_name": "dts", "tags": {"language": "eng"}},
        {"codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle", "tags": {"language": "eng"}}
      ],
      "identity": {"series": "Star Trek TOS", "season": 1, "episode": 1},
      "label_evidence": {
        "kind": "known-footage",
        "reference": "<independently confirmed distinguishing footage>",
        "frame_sha256": {"120.000000": "<SHA-256 of known frame RGB24 pixels>"}
      }
    }
  ]
}
```

The example is intentionally incomplete: the second source must also be
provided, with its own verified mapping/anchors. Placeholders are not accepted.
The example's angle ordering and stream inventory are illustrative, **not
physical TOS findings**. Do not assume angle 1 is enhanced, copy another disc's
source IDs, or build a reference solely from OCR/MakeMKV's omission of an angle.
Record every expected program/version and account for every scanned source.
Exclusions require evidence and cannot hide another presentation of a selected
playlist. Preserve all original stream multiplicities and available quality
properties (profile, channels, sample rate, dimensions and pixel format).

`capture_frame` in `uarm/presentation_authoring.py` implements the anchor
algorithm for an independently identified, retained media file: seek to the
specified position, retain a native-resolution PNG, then hash its RGB24 pixels
using FFmpeg's SHA-256 hash muxer. It never opens an optical mechanism. Label
the footage independently **before** authorizing the plan; the builder must not
learn its expected answer from the new output it is trying to identify.

Keep approved reference files runner-owned and non-group/world-writable
(for example mode `0600`). Duplicate identical plans are deduplicated;
conflicting matching plans do not select a winner. A changed scan transcript,
MakeMKV version or frame conversion can invalidate a reference and cause
detention; it does not trigger a guessed replacement mapping.

## Resources and evidence

- `UARM_PRESENTATION_VERIFY_TIMEOUT=7200`: FFmpeg verification budget per output,
  at most 21600 seconds. Ordinary filesystem hashing also incurs I/O.
- `UARM_PRESENTATION_VERIFY_THREADS=2`: CPU threads, bounded to 1–8.
- At most 200 selected presentations, eight anchors per source, native frame
  dimensions up to 4096×2160 pixels, and bounded PNG/tool output.
- Sample PNGs live under ignored
  `state/presentation-evidence/<cycle>/source-<id>/`; source and pixel/image
  hashes, algorithm, reference digest and elapsed time remain in cycle evidence.

`segments_verified` here records complete retained video/audio decoding,
scan-bound source mapping and matched footage anchors. It is **not** an
independent checksum of optical sectors or a claim of physical disc success.
Subtitle presence/codec/language are checked against the independent inventory;
full physical subtitle/branch qualification remains necessary. No real detained
or released media are used by the tests.

## Validation

`tests/test_presentation_workflow.py` drives the actual production
`hardware.rip_once → MakeMKV scan/extract adapters → run_real → authoring →
production policy → release` path. Only optical subprocess output, device
qualification, recognition and unrelated subtitle analysis are simulated.
The fixtures use real generated FFV1/PCM/subtitle media, ffprobe, full FFmpeg
decoding and native frame hashing.

The pair test creates no manifest or integrity booleans directly. The workflow
authors them, releases two byte-identical-to-input files for **one** canonical
episode, and removes their detained names:

```
Star Trek TOS - S01E01 - OriginalVFX.mkv
Star Trek TOS - S01E01 - EnhancedVFX.mkv
```

Additional fixtures cover a confirmed single version, unknown footage mapping,
missing extracted/scanned alternate, dropped original subtitles, verifier
failure, conflicting/unapproved references, reference ownership permissions and
worker/UI busy-state guards. These are software integration results, not
physical optical-media or NUC recognition qualification.

Validation on 2026-11-26:

- Focused authoring/production-workflow suite: **12 passed**.
- Full unit suite: **276 run, 274 passed, 2 skipped**.
- Chromium desktop/mobile editor fixtures and `git diff --check`: **passed**.
- A pre-existing unclosed SQLite connection ResourceWarning remains.
- No optical hardware, actual recognition inference, benchmark rerun or
  redeployment was performed.

No new SQL migration is needed for this increment. Preserve the reviewed
deletion-journal recovery/rollback requirements in
`docs/aila-51-release-blocker-fixes.md`. The tested commit still needs independent
review before redeployment.
