# Milestone A checkpoint — 2026-10-29

## Implemented
Independent local Git repository, isolated simulation-only Compose profile, SQLite disc cycles and source decisions, MakeMKV `-r info` transcript parser, conservative technical title selector, protected per-cycle synthetic detention, source-bound minimum identity path generation, simulated concurrent recognition/extraction, collision-safe same-filesystem publication into a **simulation-only** tree, interrupted-state reconciliation and partial-failure preservation. This is an initial model, not an appliance or an actual extraction backend.

## Tested
18 Python standard-library unit tests pass; simulated demo executes. Tests include four categories, recognition-first/rip-first ordering, Play All, duplicate playlists, ambiguous cuts, collisions, interruption, failed partial output and real-release refusal of simulated content. All media bytes are synthetic. No real MakeMKV, abcde, camera, optical drive, model, MusicBrainz or Engram test.

## Running
No persistent UARM service; one-shot simulated demo only. No Docker invocation was made (socket access denied). Existing deployment was not changed.

## Reviewer assessment
Initial review found missing source binding and technical release gate, plus ambiguous Play All selection; these were addressed. Follow-up identified deferred-source and recognition persistence gaps, now addressed in this prototype. Four similarly sized titles without segments remain a provisional *technical TV extraction* heuristic (allowed by the product requirements), not verified episode identities; unknown combined-structure ambiguity is deferred. Movie version remains optional for a uniquely selected feature; comparable cuts are deferred. Filesystem race hardening, real probe provenance and comprehensive recovery remain required before production.

## Dependencies / limitations
Simulation requires Python 3.10+ standard library; Dockerfile uses Python 3.12.7 base tag (not digest-locked; do not claim reproducible image). No actual runtime extraction dependency is wired. See `audit.md` for external component/license boundaries. Existing ARM Neu and recognition-helper source/deployment remain unchanged; Docker runtime versions were not verified.

## Next milestone
Implement a device-disabled injectable process runner with recorded MakeMKV transcripts and mocked per-title extraction; add process timeout, failure/incomplete preservation and probe validation. Then add separately tested CDDA TOC/FLAC adapter. Drive use is prohibited without explicit separate approval.
