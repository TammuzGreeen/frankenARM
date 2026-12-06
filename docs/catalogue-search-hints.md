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
multi-disc films exist. Edition, episodes and VFX cannot be parsed here.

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
