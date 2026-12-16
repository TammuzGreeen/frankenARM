# Unattended evidence workflow (2026-11-24)

Production's optical drive, paired generic node and host camera remain subject to
the pinned-serial, ownership, fresh-insertion and retained-photo gates. The serial is
read from the drive firmware through MakeMKV (see `configuration.md`); never use
the USB bridge's reported placeholder. An unknown media type or MakeMKV `CINFO:1`
video format is rechecked a bounded number of times, recorded under
`state/insertions/` or `state/format-attempts/`, and **not ripped**. A CDDA TOC
proves audio format; vision cannot select the physical rip mechanism.

The two independent configurable engines run on retained photographs (local
Ollama by default). Opt-in per-engine Claude Code/OpenCode subscription backends
are described in [subscription recognition](subscription-recognition.md).
Engine 1 supports `multimodal`, `ocr`, `ocr-text`, or `ocr-multimodal`;
Engine 2 sees only the photographs. `ocr` alone returns text without a claimed
identity. An unavailable OCR tool or model produces recorded uncertainty, not
fabricated fields. Both engines retain prompt, raw response, image hashes and
parse method; retries are bounded. Default engine choice is **not** a claim that
Benchmark V6 has selected optimal models. API third-engine credentials must
be in a private, non-Git file; subscription credentials stay client-managed.
The third engine is disabled by default, answers
blind before prior claims are disclosed, and must provide a separate explanatory
adjudication; ambiguous and unavailable answers detain.

`uarm/evidence.py` keeps each field's claim, source and conflict. `HIGH` requires
two distinct model agreements on core identity; `MEDIUM` represents partial
evidence, `LOW` a decisive contradiction. Only unique trusted anchored masterlists
can add descriptive fields, and old source IDs alone cannot map episodes. Engram
receives only verified staging **copies**, checks privacy first, and its current
subtitle-match provenance is **not independently verified**; it cannot silently
settle episode identity. An unverified matching vote, unknown episode/source
mapping, incomplete CD TOC or selected movie source, physical extraction failure,
missing snapshot/scan association or unresolved re-rip stays detained. Technically
complete individual TV sources may publish independently if their episode mapping
is proven; failed siblings remain detained.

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
Neither proves physical video/audio completeness, OCR accuracy, third-engine
provenance, optional external credentials or optical acceptance; these require
known test discs and a qualified drive. Missing third service and unproven Engram
results cause detention, not automatic publication.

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
