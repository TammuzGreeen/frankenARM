# TOS Seasons 2 and 3: catalogue positions and Extras

These are **2009 CBS/Paramount Blu-ray release** inventories, not proof of the
user's physical pressing, optical labels or current scanned contents. They extend
the reviewed S1 catalogue without changing recognition or publication policy.
The files under `references/masterlists/` are not imported into live state.

## Verified sources and positions

Sources read on 2026-12-06:
- [S2 CBS/Paramount announcement reproduced by TrekMovie, 2009-08-05](https://trekmovie.com/2009/08/05/full-details-on-star-trek-season-two-blu-ray-set/):
  seven discs, September 22 release, regular episodes and two D4 crossover extras.
- [AADL S2 record 10288349](https://aadl.org/catalog/record/10288349):
  Paramount 2009 Blu-ray, ISBN 9781415750582; all regular episode disc positions.
- [S3 CBS/Paramount announcement reproduced by TrekMovie, 2009-11-05](https://trekmovie.com/2009/11/05/full-details-on-star-trek-season-three-blu-ray/):
  six discs, December 15 release; all positions including D6 pilot versions.

Every position in the two JSON files was checked against these edition-specific
lists. Canonical names `TOS S2D1`–`TOS S2D7` and `TOS S3D1`–`TOS S3D6` are generated
review names. Their per-disc source/edition fields are explicit; observed label
lists remain empty.

| Disc | Regular catalogue episodes | Requested Extras |
|---|---:|---|
| S2D1 | 4 | 0 |
| S2D2 | 5 | 0 |
| S2D3 | 5 | 0 |
| S2D4 | 1: The Trouble with Tribbles | More Tribbles, More Troubles (TAS); Trials and Tribble-ations (DS9) |
| S2D5 | 4 | 0 |
| S2D6 | 4 | 0 |
| S2D7 | 3 | 0 |
| S3D1–D4 | 5 each | 0 |
| S3D5 | 4 | 0 |
| S3D6 | 0 | The Cage; The Cage (Extended Version); Where No Man Has Gone Before (The Unaired Alternate Version of the Pilot) |

This covers 26 S2 and 24 S3 regular episodes, plus the five requested Extras.
It is **not a complete bonus-feature or presentation inventory**.

## Discrepancies and limitations

- The S2 announcement misspells *Journey to Babel* as “Journal to Babel”.
  The canonical title follows AADL; the D3 position agrees.
- AADL omits the D4 bonus episodes from its regular episode listing. The release
  announcement places them under Special Features. They are separate Extras;
  *The Trouble with Tribbles* remains regular.
- The S3 announcement lists the two *Cage* edits above its Special Features
  heading and the alternate second pilot below it. All three are classified as
  Extras under the explicit operator instruction, not regular S3 episodes.
- The second pilot's full source qualifier is retained rather than shortened to
  “Unaired, Alternate Version”. Alternate/extended **edits** are not VFX variants.
  No original/remastered angle identity or complete angle count is asserted.
- The proposed Digital Bits pages returned HTTP 403. The direct Paramount S2
  page was geographically blocked. Accessible reproduced announcements were used
  instead; no unavailable source or German-edition layout is claimed verified.

## Disposable import and naming pass

`tests/test_tos_extras.py` posts both original JSON documents through the existing
`/api/masterlists/import` endpoint to disposable, ignored worktree `state/`.
Reloading preserves provenance, typed contents and version text losslessly.
`uarm.catalogue_names.preview` generates **display-only** names, also exposed in
cycle catalogue review. Examples:

```text
Episodes/TOS S2D4 - The Trouble with Tribbles.mkv
Extras/TOS S2D4 - More Tribbles, More Troubles.mkv
Extras/TOS S2D4 - Trials and Tribble-ations.mkv
Extras/TOS S3D6 - The Cage.mkv
Extras/TOS S3D6 - The Cage (Extended Version).mkv
Extras/TOS S3D6 - Where No Man Has Gone Before (The Unaired Alternate Version of the Pilot).mkv
```

No files are renamed/published by this preview. It accepts no episode numbers,
source IDs or VFX `version` fields, checks name collisions, and leaves untyped
catalogue strings `unclassified` rather than guessing. Canonical disc position
does not become episode numbering. `version_text` is descriptive edit text,
never publication's `version` field.

Imported references remain untrusted and have no source assignments, presentation
recipes or publication approvals. Catalogue order cannot assign scanned sources.
Source mapping, presentation verification, technical checks, collision protection
and release gates still require their existing independent evidence. Policy tests
confirm identical before/after assessment and continued detention for both discs.
