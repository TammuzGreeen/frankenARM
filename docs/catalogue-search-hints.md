# Disc-label catalogue search

For future video cycles, `video_catalogue_search` is a separate review channel,
generated alongside (not instead of) `video_metadata_observations`. It is never a
recognition observation, independent vote, confidence input, mapping recipe,
presentation/VFX identification or release authorization. No label-derived facts
are merged into recognition. Rerip adjudication history excludes both sidecars.
Existing cycles are not backfilled.

The cycle review and history show bounded CINFO 2/32 text, attribute codes,
cycle/scan/snapshot association, parsed candidate identity/season/disc,
uncertainty, filter counts, label-only leads and independently scoped leads.
Original values remain in the raw observation archive. Parsing uses full-string
grammars, not a model: controls, oversize values, paths and executable/markup
syntax are rejected. Text is displayed through DOM text nodes, never HTML.
Absent numbering is never invented. “Disc” alone does not classify TV:
multi-disc films exist. An explicit `Season 1` supports an `episodic` content
hint and can narrow catalogue search to TV references (or records with unknown
category). It never sets the recognition category or overrules an independent
movie finding; that disagreement is shown for review. Edition, episodes and VFX
cannot be parsed here.

Aliases on the same disc count as one source. Contradictory aliases disable
label filtering; independent engine/operator disagreements remain named in the
report. Engine errors do not anchor a search. Operator corrections refresh this
review channel separately and do not accept a lead or publish anything.

Status meanings:
- `search_leads`: unverified candidates in an incomplete local catalogue, even
  when exactly one remains. This is not corroboration or confirmed identity.
- `missing_reference`: no compatible local entry; not evidence against identity.
- `conflict`: actual label/label or label/independent field disagreement.
- `no_gain`: no usable parsed fields; an opaque label supplies no new identity.
- `unavailable`: archive cycle/scan/snapshot scope does not match the cycle.

Candidates are expanded disc references from the existing loader. Unknown
catalogue fields are retained, not treated as contradictions. Search is bounded
to 10,000 references and display to 100 leads; counts include undisplayed leads.
The report explicitly retains the label-only result alongside independent
scoping so an operator can understand rejected search leads.

Regression: “Star Trek Season 1: Disc 1” / `STAR_TREK_S1D1` may leave only Voyager
S1D1 in the local catalogue. Independent TOS evidence removes that lead and
reveals missing TOS S1D1 coverage, not an identity conflict. Neither outcome
changes the evidence decision. A label can suggest inspection; actual scan angle
messages, not this text, establish the presence of multiple angles. All existing
fresh-cycle, scan association, technical verification, source mapping, privacy,
collision and detention/publication gates remain unchanged.

## Sourced TOS Season 1 catalogue

`references/masterlists/tos-s01-paramount-2009.json` is a reviewable masterlist
for the **Paramount 2009 seven-disc Season 1 Blu-ray, ISBN 9781415748060**.
The source is [Ann Arbor District Library record 10289134](https://aadl.org/catalog/record/10289134),
read on 2026-12-06. It identifies the edition, season, medium and per-disc
contents independently of UARM scans. It does **not** establish that the user's
20-disc box has this pressing. No edition match is claimed from a volume label.

| Canonical review name | External catalogue disc position | Edition/source |
|---|---:|---|
| TOS S1D1 | 1 | Paramount 2009 / AADL 10289134 |
| TOS S1D2 | 2 | Paramount 2009 / AADL 10289134 |
| TOS S1D3 | 3 | Paramount 2009 / AADL 10289134 |
| TOS S1D4 | 4 | Paramount 2009 / AADL 10289134 |
| TOS S1D5 | 5 | Paramount 2009 / AADL 10289134 |
| TOS S1D6 | 6 | Paramount 2009 / AADL 10289134 |
| TOS S1D7 | 7 | Paramount 2009 / AADL 10289134 |

These are generated **canonical names**, not aliases observed on optical media.
`observed_volume_labels` is empty for every position. Catalogue contents are
descriptive lists, not episode numbers or source selectors. No source
observations, presentation recipe, trust pin or publication approval is added.

After review, the JSON can be imported with the existing masterlist Web UI
for future cycles. It is not automatically installed into live state. Importing
it alongside the measured local catalogue adds seven references: the S1D1
broad-label search then leaves **TOS and Voyager**, not a unique TOS identity.
The earlier missing-reference regression remains valid for the original
catalogue without this addition.

With an independent exact TOS finding, `review_support` shows which of series,
season, disc and category agree with the external catalogue and identifies the
observation source and external URL. Edition is compared only if independently
observed, not inferred from search uniqueness. This is descriptive corroboration
for operator review, not a change to `evidence.reconcile`, confidence or release.
No exact independent series finding means no TOS field-corroboration claim.
Generated names have no field provenance. Current-scan copies, scan-derived
references and scan-scoped mappings cannot provide this external corroboration.
Even external catalogue agreement adds **zero new observations**; repeated copies
of one catalogue do not become independent votes.
