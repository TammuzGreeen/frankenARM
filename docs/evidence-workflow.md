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
