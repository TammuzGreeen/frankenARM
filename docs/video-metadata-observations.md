# Video metadata observations (AILA-140)

This is an observation archive, **not metadata precedence or publication
verification**. The owner's 2026-12-04 decision leaves those behaviors deferred.
No catalogue lookup, media probe, network call or drive read is added.

For newly created movie/TV extraction cycles, cycle evidence contains
`video_metadata_observations` (schema 1):

- `cycle_id` and `observational_only: true` associate the report with the cycle.
- `scan` captures the actual MakeMKV disc attributes, title attribute codes and
  values, stream IDs/attributes, and existing angle/ambiguity flags. Unknown codes
  are retained, not decoded into a movie/TV identity. `reference` points to the
  existing scan directory; the raw transcript remains its `scan.txt`.
- `recognition` starts as `pending`. It then preserves each actual recognition
  result separately, with its index, supplied engine/model (null if unavailable),
  original observation including fields/raw response/errors, and any supplied
  ambiguity/uncertainty. The retained snapshot reference is provenance, not proof.
- Empty results are `unavailable`; exceptions are `error`; cancellation is
  `interrupted`. Absent values remain absent/null. No title, category, provenance
  or certainty is fabricated from a disc label, attribute code or missing field.
  Conflicting engine claims remain separate; this archive does not resolve them.

The scan portion is committed before recognition/extraction runs. Recognition
completion, failure or cancellation updates the same cycle's report through the
existing durable SQLite evidence store. Original `recognition`,
`recognition_error`, source probe evidence and scan references are unchanged.
An interrupted cycle can retain a pending report if recognition never started;
pending is not a successful observation. Existing historical cycles are not
backfilled and audio cycles do not gain this report.

## Reviewing a cycle

The existing authenticated `GET /api/cycles/<cycle-id>` endpoint returns the
report under `evidence.video_metadata_observations`. In the cycle dashboard,
expand **Raw recognition, OCR, drive identifiers and audit evidence** to see it
alongside the original evidence. No new public endpoint or export is added.
Reports have the same access/privacy scope as the existing cycle evidence:
engine responses and labels may contain private text. Do not copy production
evidence into public reports.

## Decision isolation and test evidence

Neither reconciliation, category refinement, presentation verification nor
publication uses this key as evidence. Rerip adjudication previously disclosed
the entire previous cycle's evidence; it now strips this archive from that
disclosed copy (the durable archive is untouched). It is not fed into recognition prompts, confidence,
source selection, Engram, third-engine adjudication or manual correction
suggestions. It cannot satisfy a presentation-reference requirement.

`tests/test_video_metadata.py` covers durable reopen, cycle association,
lossless raw/provenance/ambiguity retention, unavailable values, errors and
cancellation. Paired policy fixtures with/without this report compare complete
decision payloads (apart from cycle/output path), including HIGH/MEDIUM/LOW,
empty recognition and movie/TV missing-reference detention. A valid existing
reference still permits exactly the same publication, never a new one due to
observations. Coordinator tests preserve original results and selection;
hardware/Web tests check actual integration and per-cycle API availability.
All fixtures are disposable software stand-ins, not physical-rip qualification.

```sh
PYTHONPATH=. python3 -m unittest discover -s tests -p test_video_metadata.py -v
```

Local candidate validation (2026-12-05): the six focused tests passed.
Full discovery with the development host's camera dependencies and
`UARM_TEST_PASTE_DOCKER=1` ran **507 tests, OK (2 skipped)**, including the new
cycle API test and the existing disposable-container smoke tests. SQLite
ResourceWarnings remain. No production service, drive, media, NAS, archive data
or Engram configuration was changed.
