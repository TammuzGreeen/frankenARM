# Portable UARM configuration and preflight

For the current unattended evidence decisions, dated release layout and manual
host requests, see [evidence-workflow.md](evidence-workflow.md). Historical
deployment checkpoints do not override those production gates.

1. Copy `.env.example` to `.env`. Keep `.env` private and uncommitted. Configure
   `UARM_STATE` to a private, writable location. All UARM settings are described
   in the template; environment variables override the file. Copying the
   example leaves Web device access **disabled**. In v1.3, automatic Engram
   TV evidence is enabled by default; `UARM_ENGRAM_ENABLED=0` opts out.
   The normal operating mode is production; the independent host service in
   `deploy/uarm-hardware.service` supplies the required qualified device and
   storage settings via ignored `state/production.env`.
2. Validate without opening devices: `python3 -m uarm.config validate`, then
   `python3 -m uarm.config preflight`. Exit status 2 means invalid or missing
   configuration; exit status 1 means a failed check. For explicit hardware
   qualification, use `python3 -m uarm.config preflight --hardware --models`:
   this probes the configured local Ollama `/api/tags`, reads device metadata,
   checks runner permissions and runs host `sudo -n fuser` owner inspection.
   It does **not** open the drive or camera. This is not an inference test or a
   reservation of the devices. Do not use it from a container with a private
   PID namespace.
3. In `.env`, set the UARM-specific qualified drive/generic/camera nodes,
   the primary local vision model (plus `UARM_OCR_MODEL` for Workflow E) and its
   reachable local Ollama
    endpoint (`127.0.0.1:18738` only when the optional bridge is deployed).
    Set `UARM_OLLAMA_UPSTREAM` and `UARM_OLLAMA_DOCKER_NETWORK` to the
    verified existing private Ollama service and network before starting
    `docker compose --profile ollama-bridge up -d ollama-bridge`. Configure
    `UARM_MODEL_TIMEOUT` for the real local model latency and the camera's
    rotation, ROI and empty-tray settling interval. Set the MakeMKV 2.0.0 executable/install paths only after its
   binary and private libraries have been installed. The Ubuntu host lacks
   compatible FFmpeg 5 SONAMEs; use the separate Bookworm runtime rather than
    changing system libraries. Set `UARM_MAKEMKV_RUNTIME=bookworm-container`
    and build `UARM_MAKEMKV_IMAGE` from `Dockerfile.hardware`. Do not copy
    ARM's MakeMKV key or settings.
4. Set `UARM_MAKEMKV_SETTINGS` to an absolute file under
   `<UARM_STATE>/private/` and run
   `python3 -m uarm.config init-makemkv` to create it empty with mode `0600`.
   Enter your separately licensed registration in that file **locally**;
   never put it in `.env`, chat, the image or Git. The runner creates a
   dedicated MakeMKV HOME and keeps its private settings out of scan/work
   directories. The initializer never overwrites an existing file. The path
   must be accessible as the runner UID in the Bookworm runtime.
   UARM sets MakeMKV's data folder (`app_DataDir`) itself to
   `<MakeMKV HOME>/.MakeMKV/data`; any `app_DataDir` line in the settings file
   is replaced in UARM's private copy (not when `UARM_MAKEMKV_SETTINGS` is that
   copy itself, `<HOME>/.MakeMKV/settings.conf`; keep it separate). MakeMKV's
   files there are reset to owner-only after every run.

   **AACS keys (hashed keys).** `makemkvcon` 2.0.0 on Linux does not download
   MakeMKV's hashed-key (HK) data by itself; the desktop GUI does. A newer
   AACS disc then fails with *AACS key unknown: MakeMKV has no hashed-key (HK)
   data for this disc* (MakeMKV `MSG:3303`) and nothing is ripped. To fix it,
   open the disc once in desktop MakeMKV, copy `_private_data.tar` from the
   desktop's **data folder** (Windows default: `C:\Users\<user>\Videos`, not
   `%USERPROFILE%\.MakeMKV`, whose copy holds no keys) and run, while no rip is
   in progress:

   ```
   python3 -m uarm.config import-makemkv-keys --env-file state/production.env --file <path>/_private_data.tar
   ```

   The archive is checked (plain tar, flat file names, at least one
   `hkd_*.bin`), the current copy is kept as `_private_data.tar.bak-<UTC time>`
   and the new one is installed with mode `0600`; only the newest three
   backups are kept. Keep the archive private;
   it never belongs in Git, chat or the image.
5. Optional local verification model (AILA-394): `UARM_VERIFY_MODEL` names an
   Ollama tag, and `UARM_VERIFY_ENABLED=1` turns it on (default `0`). It needs
   `UARM_OLLAMA_URL`. The production example uses `qwen3.5:9b-q4_K_M`, which is
   already installed locally. Engram names no preferred local model, so this
   choice was made by the operator. Enabling it does not change recognition
   decisions.
6. Engram defaults to `http://127.0.0.1:18737` and a **separate** staging path
   under `<UARM_STATE>/engram/staging` when that key is unset. Templates declare
   the staging path explicitly; adjust it with the host state root. Compose
   uses `/state/engram/staging`, the container view of the same directory.
   Start/configure the optional `engram` Compose profile before using evidence.
   Enabling evidence does not bypass availability or privacy checks.
   Verify its persisted fingerprint/DiscDB contribution flags
   are all false; UARM rechecks before import.
   `UARM_ENGRAM_VERIFY=1` (independent of `UARM_ENGRAM_ENABLED`) enables only the
   operator's **Verify with Engram** action on a TV cycle's disc-contents view.
   The host supervisor copies one verified angle per main playlist into
   `UARM_ENGRAM_STAGING` as `<stage>/<Series> Season <N>/<file>` (Engram reads
   the series and season from that folder), imports it with
   `destination_mode: in_place`, records Engram's episode as
   `engram_verification`, then deletes the stage before the next playlist. A
   copy is staged only when the disk keeps `UARM_MIN_FREE_GB` free afterwards.
   Published files are read in place and never changed. Engram's answer is
   shown as agree / disagree / no match; a disagreement blocks the one-click
   confirmation until the operator confirms again with an explicit override.
   It never publishes. Engram's import also remembers the last import path and
   mode as its own import-dialog defaults. Default Web Compose mounts no
   devices and has hardware explicitly disabled. `docker compose config --quiet`
   validates Compose without starting any service. Set `UARM_WEB_HOST` to an
   explicit trusted interface for LAN access; Basic authentication is not TLS.

## Recognition model roles (AILA-396)

| Role | Keys | Default |
|---|---|---|
| `primary_recognition` | `UARM_PRIMARY_RECOGNITION_MODEL` (or `UARM_VISION_MODEL_1`), `UARM_ENGINE_1_PIPELINE`, `UARM_PRIMARY_THINKING` | profile `current-nuc`: `qwen3.5:9b-q4_K_M`, `workflow-e`, thinking on |
| `ocr_enrichment` | `UARM_OCR_ENRICHMENT`, `UARM_OCR_MODEL`, `UARM_OCR_TIMEOUT` | on, `glm-ocr:q8_0` |
| `engram_evidence` | `UARM_ENGRAM_ENABLED`, `UARM_ENGRAM_MAPPING_THRESHOLD` | on (explicit `0` opts out), 0.85 |
| `identity_fallback` | `UARM_IDENTITY_FALLBACK_PROVIDER/MODEL/URL/API_KEY_FILE` (old `UARM_THIRD_*` / `UARM_ENGINE_3_*` still work) | `none` |

No model is hard-wired: V12 may select other primary or fallback models through
these keys or a profile. `UARM_VISION_MODEL_2` and `UARM_ENGINE_2_*` are
deprecated: they still parse, are ignored, and an explicit value is reported at
supervisor start (`deprecated_configuration`). The fallback providers are
`claude-code` (installed Claude Code client with its own sign-in; check that your
plan's terms allow unattended use), `opencode` with `openai/<model>`, an
`openai-compatible` HTTPS endpoint with a private key file (a paid API), or a
stronger self-hosted `ollama` model. With thinking on, Workflow E takes two
primary passes plus OCR; `current-nuc` allows 1500 s per pass, so
`UARM_OLLAMA_BRIDGE_TIMEOUT` must be larger (1800 in the production example).

Identity support is field-specific. OCR/metadata title grounding requires the
complete title line (explicit trailing season/disc labels are allowed); a
franchise prefix is not a match. Two OCR-supported contradictory stage readings
remain unresolved. A blind fallback field is supported only if independently
grounded or corroborated by the primary reading of the same complete value;
repeating its own blind answer alone is insufficient.

Automatic Engram attempts and the cycle's fallback attempt are persisted before
execution. Reassessment does not repeat imports or paid inference, including
after a crash or an unavailable result. Fallback reuse requires matching photo
content and evidence; changed inputs or an interrupted attempt require manual
review rather than an automatic retry. Engram can itself establish identity,
but its mapping must also agree with explicit/presentation episode assignments.

## Disc safety

A drive hardware error reported by MakeMKV, a reader that stops responding, or a
drive that disappears ends all reading of that disc. So does
`UARM_DISC_READ_TIMEOUT` (default 4 h, counted from the start of the scan).
Remaining titles are marked failed without being read, one guarded eject is
attempted (with `UARM_TRAY_AUTO=1`) and the dashboard's last-disc report starts
with a warning. Titles already verified are kept. Medium errors (scratches) fail
only their own title.

`UARM_VIDEO_READ_SPEED` and `UARM_CD_READ_SPEED` optionally cap the read speed
(default `0`: no cap). The video value is passed to `eject -x` in CD multiples;
if the drive refuses it, the disc is not read. Firmware or MakeMKV may override
an accepted value, so measure the effect on the actual drive. A cap lowers the
risk of breaking a damaged disc; it does not make a cracked disc safe.

## Production host service

Keep `compose.yaml` device-free. Install `deploy/production.env.example` as
ignored `state/production.env` (mode `0600`); it is the only environment file the
host supervisor reads, and `deploy/deploy.sh <tag>` deploys supervisor, camera
and Web from that tag (see the README). `UARM_RECOGNITION_PROFILE` selects the
local vision models; explicit model or timeout values override the profile, so do
not repeat them. The file and MakeMKV settings under `state/private/` never belong
in Git or the Web image. The host service checks the designated drive, shared
camera, local models, MakeMKV and writable same-filesystem production storage
before monitoring. A missing required dependency prevents monitoring and reports
a specific error in `state/runtime/monitor-status.json` while the service
retries. Every status report names the running commit, recognition profile and
whether Engram is enabled.
When the approved optical drive is disconnected the host service stays alive,
reports **Waiting for optical drive**, and retries without manual activation.
`UARM_DRIVE_SERIAL` pins the firmware serial of the approved drive, an
HL-DT-ST BD-RE BU40N (firmware 1.05), which replaced the failed ASUS BW-16D1HT.
Read the serial from the `DRV:` line of `makemkvcon -r info disc:9999`
(last word of the drive name) and set it; the old ASUS serial no longer matches.
The BU40N cannot close its tray by command (`CDROMCLOSETRAY` and SCSI
START STOP UNIT load are rejected); when the guarded close fails the monitor
reports `tray_manual_close` and waits for the operator to push the tray in.
The older drive's JMicron JMS578 USB bridge reported the
placeholder `0123456789ABCDEF` to udev and does not pass SCSI VPD pages
`0x80`/`0x83` through, so the serial is read from the drive list of
`makemkvcon -r info disc:9999`, run in the device-limited
`UARM_MAKEMKV_IMAGE` container (`sudo -n docker`, no network). This check
therefore requires `UARM_MAKEMKV_RUNTIME=bookworm-container` and
`UARM_MAKEMKV_INSTALL`, and a USB-attached drive. It runs only on an owner-free
drive under the hardware lease. A confirmation is held in memory for the current
node names and USB attachment; replugging or restarting the supervisor repeats
it. Reconnecting under different `/dev/srN` and matching `/dev/sgN` names is
supported. The resolver then reruns the original host owner and paired-device
preflight and starts a fresh empty-tray cycle. If the serial is unavailable or
differs, it waits fail-closed and retries; a matching model or the bridge
serial is never sufficient. Software tests cannot verify reconnection or a
physical rip.

Production detention is `/srv/uarm/detained`; release is
`/srv/uarm/released/{movies,tv,music,audiobooks}`. Only the host supervisor
touches the drive; the Bookworm MakeMKV adapter mounts working state, detained
video and the private executable, never the publication library. An empty
close followed by a fresh empty opening is required on startup and after
diagnostic photography. Do not insert a disc during calibration. The dataset tab
suspends the hardware monitor and stores images and ground truth under
`state/benchmark-v3-webcam/` (a historical directory name).

`docs/hardware-test.md` describes a historical supervised checkpoint, not the
production procedure. Software tests do not qualify a physical rip.

Run `python3 -m unittest discover -s tests -q` before any hardware change.
