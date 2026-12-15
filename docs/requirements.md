# UARM requirements and boundaries

The November 24, 2026 evidence-driven workflow specification updates the
October 29 requirements. This short operational index does not supersede it;
see [evidence-workflow.md](evidence-workflow.md) for current behavior and
remaining physical acceptance requirements.

- Independent ripper for movie, TV, music CD and audiobook/audio drama, without ARM or Engram at runtime.
- Capture disc snapshots before closing tray; then run recognition and technical scanning/extraction concurrently when safe. Extract all selected video streams; FLAC for audio. Optical access requires separate authorization.
- Persist source IDs, scan/TOC evidence, provenance and per-source states. All output starts `DETAINED_`; process exit and technical verification precede collision-safe release. Ambiguities, incomplete files and unresolved contradictions remain detained. Partial release is permitted.
- Minimum release fields: movie title and selected version; TV series, season, episode numbers and supported mapping; music artist, album and track numbers; audiobook author, book, disc/part and track numbers. Missing optional titles/years do not block.
- Two independent configurable local visual models; optional budgeted external fallback. Partial compatible evidence may be combined; no mandatory masterlist. Optional Engram only receives copies of finalized video and returns evidence, not media or drive ownership.
- UARM is an autonomous optical-media appliance. Production is the default:
  the host supervisor starts at boot, observes a fresh empty-tray opening,
  calibrates and photographs an inserted disc, closes the tray, overlaps local
  recognition with technically justified scanning and extraction, ejects after
  optical reads finish, and independently publishes verified, sufficiently
  identified files or detains unresolved files. No routine terminal command or
  operator continuation is required. The Web benchmark checkbox selects an
  isolated detain/Engram/guarded-cleanup cycle; diagnostic dataset photography
  suspends ripping and requires a fresh cycle after exit.
- The user has authorized routine implementation, tests, deployment and normal
  operation on the designated `/dev/sr0` + `/dev/sg0` drive and `/dev/video0`
  shared camera, using UARM `state/`, `/srv/uarm/detained` and
  `/srv/uarm/released/{movies,tv,music,audiobooks}`. Preserve the approved
  mechanism's identity across Linux optical node renumbering; do not authorize
  another drive just because it occupies the old device path. Keep hardware
  ownership, filesystem, identification, technical verification, privacy,
  collision and recovery gates. Keep Web device-free and legacy ARM/Recognition
  Helper untouched. Engram is optional and only receives eligible verified
  video copies; it never owns originals or a drive.
- The original software-only rule was a temporary development restriction,
  not a ban on this authorized production deployment. Automated tests never
  establish physical qualification; the first real disc cycle still requires
  observation and reporting of actual results.
