# Supervised hardware test and persistent benchmark procedure

> **Historical development procedure, superseded for routine operation.**
> This document records the earlier operator-continued benchmark milestone.
> Production now uses the autonomous host supervisor described in
> `docs/requirements.md` and `docs/configuration.md`. Its `continue`, first-run
> approval and benchmark-only startup instructions below are not requirements
> for a fresh production disc cycle. The device-ownership, empty-tray
> qualification, source custody and physical-test cautions remain applicable.

## Operator confirmation and current qualification (2026-11-01)

The operator physically confirmed READY FOR DISC, insertion of a real disc,
webcam capture, **automatic tray closure after capture**, and transition to
waiting for disc-ready status. Automatic tray-close qualification: **PASSED
(operator-confirmed)**. This observation does not qualify automatic tray open:
**physical tray-open qualification remains pending**. A software record of an
eject/open command is not proof of the physical tray position. Benchmark mode
remains enabled until the operator explicitly disables it. Preserve the current
and historical run evidence; do not restart a live extraction to update code.

### Four-title repeat and failed eject investigation

The earlier four-title run `1b863a49766149eb9cb446fd4844ea38` and the
no-extraction run `bc041a580da942baba0bd640bfc6c88c` both scanned DVD
volume `EU_104279` on the same qualified `/dev/sr0` / `/dev/sg0` pair.
Their parsed MakeMKV title IDs, durations (2627, 2636, 2629, 2633 seconds),
chapters, byte counts and stream attributes have the same digest. This is
strong evidence for the same release/disc contents, but no verified unique
disc ContentHash was retained, so physical-media identity is not proved.
The source selector itself did not change: the earlier two TV claims yielded
category `tv`, selecting the four-title programme cluster. In the repeat,
Vision 1 said TV but Vision 2 returned `invalid episodes`, so the category
hint became `movie`; the movie branch deferred four similar-length sources.
Benchmark technical selection now uses `unknown` instead of a Vision-derived
movie/TV hint. This leaves identity unresolved while admitting the bounded,
nonduplicate programme cluster to detention; production selection is unchanged.

The prior eject record only captured that `CDROMEJECT` (Linux ioctl 0x5309)
returned for `/dev/sr0` while status was `CDS_DISC_OK` (4). There is no eject
subprocess, exit code, stdout or stderr: success from ioctl is **not** physical
opening, and the operator observed the tray closed. The original command did
not poll after the command FD closed. A guarded idle retry reproduced the
failure: status remained 4 after the ioctl returned. A second guarded,
non-forced `eject -s -m -M -v /dev/sr0` returned exit 0, reported `SCSI eject
succeeded` with no stderr and changed the drive sensor to `CDS_TRAY_OPEN` (2).
Both recovery records are retained in ignored benchmark state. This isolates
the failure to the CD-ROM ioctl path, but operator observation of the actual
tray is still pending. New automatic and manual open paths use SCSI eject only
after ownership and mount checks, then wait a bounded interval for status 2;
otherwise they report an error. A restarted host supervisor now requires a
fresh, explicit operator confirmation that the open tray is empty before
calibration. Never confirm while a disc is still on the open tray.

Additional original ARM reference documents, including Voyager drafts and
other TNG seasons, are discoverable under the sibling `ARM-ripper-vision`
project. `scripts/discover-local-masterlists.py` copies valid public local
reference documents additively, preserving original bytes and reporting
duplicates, skipped summaries, source paths and missing scan-backed evidence
in ignored `state/benchmark/masterlist-discovery.json`. The previously pinned
Recognition Helper documents retain their trusted status; other historical
documents and legacy approval flags are descriptive until separately verified.

## November 2026 physical retry and current limits

The historical preflight statements below predate the physical retry. Run
`1b863a49766149eb9cb446fd4844ea38` completed four verified TV MKVs and
Engram jobs 1–4, then removed its four detained MKVs. All four Engram imports
had unknown identities and organized copies under `/config/engram/movies`;
their present contents have **not** been verified or removed. Staging cleanup
was blocked and is not a clean benchmark outcome. The report retains the two
Vision observations and Recognition Helper camera comparison.

Engram's supported `/api/config` reports no TMDB credential (`tmdb_configured`
false). Configure its private TMDB Read Access Token in Engram's own Settings;
never add it to UARM source or reports. An initial supported `PUT /api/config`
to move future output to the separate `/media/movies` and `/media/tv` mounts
returned HTTP 422 because those **empty, UARM-dedicated** directories were
root-owned and not writable by Engram's application UID. After changing only
those two directory owners, the supported request returned HTTP 200. A fresh
GET confirmed the isolated paths and unchanged privacy flags. **Do not delete**
historical organized copies under `/config/engram/`; they predate this change.
Future benchmark-only output deletion requires an exact run ID, cycle/source,
terminal job/title, staging origin, dedicated `/media` destination, matching
manifest bytes/hash, non-symlink/non-hardlinked regular file, and unchanged
inode immediately before unlink. Ambiguity leaves a recorded residual.
No physical import has yet qualified this new path/cleanup behavior. Engram
video category is now passed as a scan-derived hint, not an independent
title/episode match. Disc subtitles alone never qualify independent matching.

`UARM_TRAY_AUTO=1` is the **host-supervisor-only** default (set `0` to disable). When active,
the monitor validates the retained disc JPEG and drive ownership before one
automatic close. After all selected extractor subprocesses return, the host
runner rechecks ownership before one eject, without waiting for Engram. If
either check fails it records an error and leaves manual intervention available.
Web manual commands queue for the host supervisor; a Web container never
opens a device. Explicit `UARM_TRAY_AUTO=0` in a private configuration overrides
this default; check that setting before expecting automatic motion. The supervisor
must be restarted while idle to load a new setting; restarting it loses
empty-tray calibration and never reuses a closed disc as a fresh cycle.

To check the running LAN Web authentication without reading a password file,
run `python3 scripts/check-web-auth.py --allow-http-lan` in a trusted local
terminal. It prompts with no echo and prints only the HTTP status and a
success flag. HTTP Basic on the trusted LAN remains unencrypted; add TLS for
untrusted networks. The script does not follow redirects or use proxies.

## Recognition Helper references and TheDiscDB

`python3 scripts/import-helper-masterlists.py` copies exactly two pinned,
non-synthetic source documents from the sibling Recognition Helper repository
into ignored `state/benchmark/masterlists/`; re-running it compares bytes and
never overwrites changed UARM files or separate run-scoped manual reviews. The
TOS draft covers one disc without episode assignments. The TNG season-2
reference covers three discs; its historical ordinal rule and packaging text
are retained **descriptively**, not promoted to verified current MakeMKV
source/episode mappings. No Voyager reference was present in that repository.
Original metadata, provenance, aliases, printed disc identifiers and rules
are kept in the imported JSON and lossless ZIP export. Only exact pinned bytes
are marked trusted; Web-imported JSON/YAML remains unverified. For a trusted
match, one model must name the canonical series or a specific alias *and*
claim the same season/disc, without conflicting observations or competing
references. A generic `Star Trek` claim alone is not an exact series match.
Policy B still requires an explicit, non-conflicting source-to-episode mapping,
technical verification, and operator photo-to-scan attestation. Vision never
infers episode mapping from source order.

Engram v0.44.0 reads TheDiscDB through GraphQL and its supported exporter
generates v1.1 contribution files for completed jobs with a real **MakeMKV
ContentHash (MD5)**. Its OpenAPI exposes no masterlist write/import endpoint.
The authenticated Web action therefore generates only a local, provenance-
labelled `uarm-thediscdb-handoff-v1` report. A v1.1-shaped `disc_data` payload
is included only when a trusted reference has that verified ContentHash and
explicit title-index/episode associations. Existing imported references have
neither, so their errors and missing associations are exported instead. UARM
never posts these records to TheDiscDB, writes Engram's database, or treats
masterlist-derived results as independently discovered Engram evidence.

## Persistent benchmark status (software-only; not physically qualified)

The designated `/dev/sr0`, `/dev/sg0`, and `/dev/video0` nodes were found,
but no physical disc has been scanned or ripped. Benchmark mode is **not
enabled**. Host `sudo -n fuser` found no owner at inspection; this is not an
exclusive reservation. The host runner has a camera-specific ACL and a
matching udev rule. Host MakeMKV still lacks `libavcodec.so.59` and
`libavutil.so.57`; Bookworm with private `LD_LIBRARY_PATH` links the full
binary dependency chain. A no-device MakeMKV robot invocation returned
`Failed to initialize`; registration and device mapping are **not** qualified.
The official public beta key (end of November 2026) is stored only in ignored
private settings, not in the repository.

Recognition Helper runs Ollama at `http://ollama:11434` in its Docker network,
not at host port 11434. The optional UARM-owned bridge joins only that network,
binds `127.0.0.1:18738`, and forwards just `/api/tags` and `/api/chat`.
Both installed models `qwen3-vl:30b-a3b-instruct-q4_K_M` and
`qwen2.5vl:7b-q8_0` completed real inference on a **synthetic JPEG**;
neither has recognized a real disc image. Configure URL, network, models,
timeout and optional prompt file through `.env`; never assume this bridge is
available on a different deployment.

The opt-in foreground monitor is `python3 -m uarm.benchmark_runner` with
actions `enable`, `start`, `status`, `inspect`, `continue`, `history`, `disable`.
Only an explicit operator instruction to end benchmarking permits `disable`.
`enable` requires `UARM_HARDWARE_ENABLED=1`,
`UARM_BENCHMARK_ENABLED=1`, `UARM_BENCHMARK_AUTORUN=1` and complete configuration but does not open
devices; `start` additionally requires two distinct local models. Engram is
optional; its adapter refuses imports unless privacy flags are verified disabled.
Before running video, provide a separately licensed private settings file at
`state/benchmark/private/makemkv-settings.conf` (0600, runner-owned); never
reuse ARM's key. Configure its path in `.env` and the private
binary with `--makemkv`. Use only the qualified host process namespace, camera,
drive and isolated benchmark/Engram storage; default Compose is device-free.

The monitor requires a fresh empty opening (an already-open tray at supervisor
startup does not calibrate). After settling it automatically calibrates from
ten stable usable frames, then waits for 16 stable disc-present frames; two
retained full-resolution originals, two crops and exact model inputs precede
automatic close. The operator inserts only after `ready_for_disc`, leaving the
tray open until capture/closure. No routine empty-view or recognition approval
button is required. On failure, manually close and reopen empty, as in
Recognition Helper. Vision starts after closure and overlaps the subsequent
optical scan; uncertain model results do not prevent technically eligible
detained extraction. A software photo/scan association permits hypothetical
benchmark policy evaluation but **never** authorizes production publication.
Legacy `inspect`/`continue` endpoints can only address already-pending old
checkpoints; they are not part of new routine cycles. After post-rip eject,
`awaiting_empty_tray_reset` forbids camera calibration while the ejected disc
may still be on the tray. Remove the disc, physically close the tray empty,
then reopen it for a fresh calibration. Reclosing a disc does not reset the gate.

The authenticated Web dashboard has a persistent benchmark-mode toggle. It
only changes the mode marker; it does not start a host monitor or open devices.
Start the separately qualified host supervisor as described above. Disabling
mode while a recognized run is active is refused; a stopped monitor will observe
the disabled marker before starting another run. The benchmark inventory panel
reads the active run's scan plan and progress without opening media: it labels
selected, deferred and skipped sources and displays the fixed `DETAINED_` output
name. An operator can save a run/source-scoped **review-only** filename suggestion
after entering complete metadata. This annotation is not used by Vision,
Engram, extraction, the publication policy or cleanup; it never renames or
publishes a benchmark file. Missing source-mapped identity is not guessed.
Engram's staging-cleanup API does not
remove copies already organized into its library. Audio imports are presently
ineligible in the adapter. In both cases, retain files unless terminal results
and run ownership are proved; report residuals. These limitations must be
resolved before treating the monitor as a complete automatic benchmark service.

`history` reads small persisted run reports only; `report.json`, `cleanup.json`,
and `error.json` are stored under `state/benchmark/runs/<run-id>/`. A pending
cleanup journal or an incomplete run needs manual review; never sweep these
folders or share them with production/ARM media.

**Host supervisor + Bookworm MakeMKV:** The previous whole-supervisor container
failed closed: even with a host PID namespace, container `fuser` cannot inspect
all host `/proc/*/fd` entries. Never ignore its stderr or broaden to
`--privileged`. Configure `UARM_MAKEMKV_RUNTIME=bookworm-container`,
`UARM_MAKEMKV_IMAGE=uarm-rip-test:bookworm` and the private installation under
ignored `state/tools/`. The unprivileged UARM supervisor must run on the
**host**, where `sudo -n fuser` can inspect owners. Only each MakeMKV scan or
rip is run in a new, device-limited Bookworm container; source paths are
mapped from the isolated benchmark directory. The helper checks the exact
run-labelled container before stopping it after cancellation.

The one-camera ACL was granted to the host runner for the individually verified
capture-index0 device. A machine-specific udev rule reapplies that ACL on
replug; it does not grant access to every video device. Real UARM host capture
with configured rotation/ROI returned a JPEG and a 4096-byte grayscale frame.
This is **not** proof that a disc image is correctly calibrated.
The camera originally auto-negotiated 640×480 YUYV and enlarged that image to
1280 pixels after ROI cropping, blurring label text. Following Recognition
Helper's verified camera settings, the **next monitor start** now explicitly
requests 3840×2160 MJPEG at 15 fps before cropping. The current in-flight
photograph is unchanged; do not restart recognition to change camera quality.

After updating private `.env` and passing the host preflight, start the
**foreground, supervised** monitor (no automatic ripping on insertion):

```sh
python3 -m uarm.config preflight --hardware --models
python3 -m uarm.benchmark_runner enable
python3 -m uarm.benchmark_runner start
```

Leave the opened tray **empty** for calibration, then insert the designated
test disc and close the tray. In another terminal, run
`python3 -m uarm.benchmark_runner status`; when `awaiting_operator` appears,
use `inspect --run-id <run-id>` to see the photo path and independent evidence.
Examine the actual JPEG and identify the disc physically. Only then run
`python3 -m uarm.benchmark_runner continue --run-id <run-id>` (or the Web UI
checkpoint). That operator decision associates the photographed disc with
the subsequent scan. If the disc is removed before continuation, the run
blocks. Stopping the foreground monitor does **not** disable the persistent
benchmark marker; a restart never resumes a stale pending insertion.

## Remaining physical qualifications

- No optical-media scan, registration acceptance or extraction has succeeded.
  Leave those statuses **unqualified** until a real disc is inserted and the
  operator explicitly continues after photo inspection.
- Host `fuser`, UARM's state lease, and device-limited Bookworm containers
  prevent cooperating UARM jobs, but are not an OS-enforced exclusive claim
  against arbitrary unrelated host processes. Never kill an unrelated owner.
- Engram v0.44.0 staging accepts MKV, not audio CD imports. Its manual SRT
  preview/commit route is for already-identified TV episodes and cannot accept
  disc-derived SRT as independent recognition evidence. UARM records text
  subtitle streams and extracts bounded SRT diagnostics; PGS and other image
  subtitles are metadata-only without qualified OCR. Never claim subtitle-led
  Engram identification from those extracted files. Engram may retain copies
  in an organized library that UARM cannot safely delete; report residuals.
- The default Compose Web service has no device mapping. Its checkpoint page
  is only available after redeploy, with access to the same benchmark state as
  the host supervisor. CLI inspection remains available independently.
