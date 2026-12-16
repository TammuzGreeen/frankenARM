# Unattended evidence workflow (2026-11-24)

Production's optical drive, paired generic node and host camera remain subject to
the pinned-serial, ownership, fresh-insertion and retained-photo gates. The serial is
read from the drive firmware through MakeMKV (see `configuration.md`); never use
the USB bridge's reported placeholder. An unknown media type or MakeMKV `CINFO:1`
video format is rechecked a bounded number of times, recorded under
`state/insertions/` or `state/format-attempts/`, and **not ripped**. A CDDA TOC
proves audio format; vision cannot select the physical rip mechanism.

### Recognition and identity acceptance (AILA-396, UARM 1.2)

**One primary local engine.** The routine second engine is gone; its old keys
are deprecated and ignored, and historical Engine 2 results stay in the audit
view only. The primary engine (`current-nuc`: `qwen3.5:9b-q4_K_M`, thinking on)
runs Workflow E: stage A sees the original photograph only; stage B gets the
photograph, stage A's findings and an independent GLM-OCR transcription and may
verify, correct or supplement. Both stages, the OCR text and the merge report
(confirmed / added / corrected / contradicted) are kept. A stage B value replaces
a stage A value only when the OCR text literally supports it and does not
support stage A; a decisive disagreement otherwise stays a contradiction. The
same model twice is one vote, never two.

`uarm/evidence.py` decides deterministically, per field, with provenance:

| Tier | Meaning | Sources |
|---|---|---|
| authoritative | operator | manual identification and publication (separate audited path) |
| supported | independent evidence | primary reading literally present in GLM-OCR text or the disc's own metadata; disc metadata (`Star Trek Season 1: Disc 6`, `STAR_TREK_S1D6`); exact-disc masterlist; strong Engram match; blind-confirmed fallback answer |
| suggestion | not corroborated | an unsupported model reading, a descriptive masterlist, a weak Engram match, a fallback answer changed after disclosure |

For each field the highest tier wins; a lower-tier disagreement is recorded as
*overruled*. Disagreement within the highest tier, or between suggestions only,
is a contradiction. `HIGH` needs every mandatory field (TV: series, season, disc
or episodes; film: title and drive format; music: album, artist; audiobook:
book, author, disc when multi-disc) at *supported*, the category consistent with
the drive format (CD = music/audiobook; DVD/Blu-ray/UHD = film/TV; a supported
season or episode on a "film" is a TV-versus-film contradiction), a working
primary result and no decisive contradiction. Model self-confidence is never
evidence. `MEDIUM` = complete or partial but not sufficiently supported; `LOW` =
decisive contradiction.

**Engram** (`UARM_ENGRAM_ENABLED`, on demand, TV only) is content evidence for
series, season and episode, and the file-to-episode mapping. It runs only where
it can still help (missing/unsupported series, season or episodes, a
contradiction, or an unmapped source). It never establishes a disc number; film
title matches stay suggestions. A match is *strong* (identity support and an
automatic mapping) only with confidence >= `UARM_ENGRAM_MAPPING_THRESHOLD`
(0.85, not a calibrated probability), at least 6 of 10 sampled chunks for the
same episode, no competing runner-up, external reference subtitles, series and
season consistent with the accepted identity and no other playlist mapped to
the same episode. Anything less is a proposal for the operator. Results from
"Verify with Engram" (AILA-378) count as recorded evidence too.

**Identity fallback** (`UARM_IDENTITY_FALLBACK_*`, formerly the third engine;
`none` by default, no paid API is called unless configured) runs at most once per
cycle and only when the evidence above is insufficient. It answers blind first
(photograph plus the drive's format constraint), that answer is saved, then it
sees the primary stages, OCR, disc metadata, masterlist and Engram findings and
reconciles field by field with a written reason. Only fields it kept from its
blind answer count as *supported*. If it is required but unavailable, the disc
stays detained; if it is not required, its absence blocks nothing.

UARM alone publishes. Automatic publication additionally needs the drive-proven
format, complete technical verification, a complete and unambiguous
source-to-episode/track mapping and presentation manifest, no manual detention
and no published-re-rip restriction. A missing snapshot/scan association or an
unverified source stays detained. Technically complete individual TV sources may
publish independently if their mapping is proven; failed siblings remain detained.

`tools/replay_policy.py` replays recorded production cycles through any policy
checkout on a copied database with publication stubbed and recorded
presentation reports, and compares two runs against the operator's actions.

If production can select no video title at all, every deferred title of at least
10 minutes is extracted as `technical_fallback` and always stays detained. With
more than 12 such titles, or too little free space for their reported sizes plus
the reserve, none is extracted and the source plan states why.

Normal production releases are stored below
`/srv/uarm/released/{movies,tv,music,audiobooks}/...` (no date folder; naming
rules are in the README). Existing older, dated releases remain in place. Final names are exclusively linked,
never replaced. Interrupted committed releases retain a pending link; recovery
removes it only when the final path is confirmed to be the same inode. If an
external publication helper may have moved the file, the pending link remains
for manual review rather than being republished.

The device-free Web UI may record an explicit detention, corrected identity,
publication override or file-delete request. Host supervision processes these
requests; Web never mounts production files. Corrections require technical
completion; explicit publish may override verification failure with the original
technical evidence in the durable audit. Deletion applies only to an exact
unpublished, cycle-owned detained file and leaves history. Manual requests are
marked attempted before acting and are never blindly replayed after a crash.
Historical benchmark and synthetic releases do **not** qualify physical media.

Software qualification: `PYTHONPATH=state/.camera-deps:. python3 -m unittest
discover -s tests -q` and the synthetic lifecycle in `tests/test_evidence_workflow.py`.
Neither proves physical video/audio completeness, OCR accuracy, fallback
provenance, optional external credentials or optical acceptance; these require
known test discs and a qualified drive. A required but missing fallback and weak
Engram results cause detention, not automatic publication.

## Partial re-rip of a re-inserted disc (AILA-395)

A disc whose earlier cycle ended in review with failed titles can be re-inserted
to read only what is missing. The earlier cycle is named by the operator
(Web UI job details, "Re-rip failed titles", which arms a one-shot request for
the next inserted disc for 60 minutes; `POST /api/rerip/arm`, or
`uarm.hardware --rerip-of CYCLE`), or found by the existing photo-and-structure
re-insert detection.

Reuse is strict. The scan inventory (source IDs, durations, segments), drive disc
metadata, disc format, media kind, source selection and detention root must be
identical; a video disc without drive disc metadata on either side is never
reused, and an audio CD is reused only when the operator named the cycle (track
lengths alone do not identify a disc). In addition the earlier cycle must have no published, deleted or unfinished
output. Any difference reads the whole disc again and records why in
`partial_rerip.reason`.

Each reusable output (complete, verified, no pending manual action other than
detain) is hard-linked into the new cycle and its SHA-256 and size are measured
again against the earlier verification. A missing, changed or unlinkable output
is read again instead. Records:

- new cycle `partial_rerip`: `of`, `status` (`partial`/`full`), `reused`, `read_again` with reasons;
- each reused source's evidence `reused_from` (cycle, source, path, sha256, bytes, check time);
  the production policy repeats it as `reused_from` in `policy_source_N`;
- earlier cycle `superseded_by`. Its rows and files are otherwise untouched, but
  `workflow.release` refuses to publish a reused output from it (publish from the
  later cycle), and the UI marks it superseded.

The armed request is consumed by the next insertion even if that insertion fails
before reading; re-arm in that case. Consumed and expired requests are kept under
`rerip-requests/<id>.json` with the insertion ID.

Policy treats the new cycle as a re-rip (`rerip_of`), so the existing re-rip rules
(additional verification; manual publication if anything was published before) apply.
