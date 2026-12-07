# UARM — Universal Autonomous Ripping Machine

UARM is a single-drive optical ripping appliance: insert a disc, and it
photographs it, closes the tray, extracts it into detention, publishes only what
the evidence supports, and ejects.

**Qualification status:** the production workflow has automated tests, but **no
production disc cycle has been qualified on the physical drive**. Software tests
do not qualify a rip. The physical qualification run is the UARM 1.0 release gate.

## What runs

| Service | How it runs | Role |
| --- | --- | --- |
| `uarm-hardware.service` | systemd user unit | Only process that drives the tray and disc; recognition, extraction, publication, Web requests |
| `uarm-camera-preview.service` | systemd user unit | Owns the camera; serves preview, samples and focus settings over `state/camera-preview.sock` |
| `uarm-local-web-1` | Docker Compose service `web` | LAN dashboard; no devices and no production media mounted |

All three are deployed from one tag in the checkout `state/deployed`. Both user
units start at boot (user lingering must be enabled). `benchmark_runner` is the
historical module name of the production supervisor.

Host prerequisites, none of which come from the tag: Python 3 with the camera
packages in `state/.camera-deps` (`requirements-camera.txt`), FFmpeg, FLAC,
`cd-discid`, `cdparanoia`, `v4l2-ctl`, passwordless `sudo -n` for `fuser` and
`docker`, MakeMKV under `state/tools/`, the `uarm-rip-test:bookworm` image
(`Dockerfile.hardware`), and a local Ollama reachable on `127.0.0.1:18738`
(Compose profile `ollama-bridge`). See `docs/configuration.md`.

## Configuration

`state/production.env` (mode `0600`) is the only production configuration; start
from `deploy/production.env.example`. MakeMKV registration lives in
`state/private/makemkv-settings.conf` (mode `0600`) and its home in
`state/private/makemkv-home`. Never commit either, or the Web password.

- `UARM_RECOGNITION_PROFILE=current-nuc` selects the models and runtime settings
  in `uarm/recognition_profiles.json`: Qwen3.5 9B and MiniCPM-V 8B, one photo
  each, one after the other. In the 2026-11-26 NUC benchmark (nine discs) this
  pair published nothing and published nothing wrongly, at about 10 minutes per
  disc; it was **not** recommended for unattended publication. Expect discs to
  stay detained. Extraction does not wait for recognition.
- `UARM_METADATA_PROVIDER=musicbrainz` sends an audio CD's disc ID to
  musicbrainz.org. When every matching release agrees with the disc's track
  layout and with each other, that identity is authoritative: the vision models
  are skipped and the disc publishes automatically. Otherwise it is handled as
  before. Wrong database entries are the remaining risk.
- Engram and the third engine are disabled.
- `UARM_MAKEMKV_NETWORK=bridge` lets MakeMKV go online while it scans and
  extracts, which it needs for keys of newly released Blu-rays; it may send disc
  data (including the drive serial) to its developer. The container then reaches
  the internet and the LAN, but not the host's loopback services. It sees only
  the run's work folder and the MakeMKV home. `none` keeps it offline.
- Supervisor status, tray and insertion records live in `state/runtime/`,
  retained photos in `state/snapshots/` and references in `state/masterlists/`.
- There is no benchmark mode. Earlier data under `state/benchmark*/` is only
  history; nothing reads it.

## Deploy

Run when no disc is being processed. The script refuses a modified deployment
checkout, builds the Web image first, then restarts all three services.

```sh
cd ~/projects/UARM          # main checkout; the script switches state/deployed
bash deploy/deploy.sh <tag>
```

Verify:

```sh
git -C state/deployed status --short          # prints nothing
systemctl --user status uarm-hardware uarm-camera-preview
journalctl --user -u uarm-hardware | grep uarm_startup | tail -1
cat state/runtime/monitor-status.json       # software, recognition_profile, engram_enabled
```

The dashboard's **Release** line must say *all services on one commit*.
To roll back, deploy the previous tag.

### Published-file puller (1.1.3 integration candidate)

`truenas/compose.yaml` supplies the separate TrueNAS puller and delayed cleanup
worker. It reads only UARM releases, preserves library paths, records verified
copies, and audits cleanup eligibility after two hours. **Source deletion is
unavailable without enforced NAS copy protection; this candidate retains sources
and holds 1.1.3 activation.** Both workers
default to dry-run. See `truenas/README.md` and `docs/released-cleanup.md` for
setup, safety checks, recovery, and the outstanding live Odyssey acceptance
case. The host deploy script does not install or activate this NAS project.

## Operate

Open `http://192.168.9.119:18736` (`UARM_WEB_HOST`) on the trusted LAN. User
`uarm`; the password is in `state/.web-password`. HTTP is unencrypted, so use it
only on a trusted network. With `127.0.0.1` the dashboard is reachable only from
the host and asks for no password.

1. With the tray **empty**, open it and wait for `ready_for_disc`. If the tray was
   already open at startup, close it empty and reopen it.
2. Insert one disc and leave the tray open. UARM photographs it and closes the tray.
3. Wait. The drive determines the format; UARM extracts into detention and ejects.
   The cycle also finishes recognition (about 10 minutes of CPU time in the
   benchmark) before UARM accepts the next disc.
4. Remove the disc, **close the tray empty and reopen it** before the next disc.

Output:

- `/srv/uarm/detained/` — everything not proven safe to publish.
- `/srv/uarm/released/{movies,tv,music,audiobooks}/` — published only
  with HIGH evidence (an authoritative audio catalogue match, or two-engine
  agreement) and complete technical evidence.

Release paths are copied unchanged into the media library, so they carry no
date folder. In names, `:` becomes ` - ` and repeated spaces are merged. A
series, title, artist, album, book or version that differs from an earlier
release only in case or punctuation reuses the earlier spelling. UARM cannot see
the NAS library: pin the spelling of a folder created elsewhere in
`uarm/library_names.json`, which takes precedence over release history.

Open an entry under **Recent cycles** or **History** to see the disc photograph
beside the engine findings, save a correction (this publishes nothing), and
publish or delete each detained title; the supervisor performs the request. Camera focus is under **Settings** (continuous
autofocus by default). The dataset tab suspends disc monitoring while in use.

## Troubleshooting

| Dashboard / status | Action |
| --- | --- |
| Waiting for optical drive | Reconnect the approved drive; read `recovery` in the status. UARM waits until MakeMKV reports the pinned drive serial. |
| NOTHING WAS EXTRACTED / EXTRACTION FAILED | Read the reason under **Disc monitor → Last disc**; MakeMKV warnings are included. Full extraction output is in `state/extraction-logs/`. |
| blocked | Read `error` / `recovery` in the status; `journalctl --user -u uarm-hardware`. |
| previous active cycle requires recovery | A cycle was interrupted; inspect `state/runtime/cycle-active.json` and that run's records before removing the marker. |
| SERVICES DIFFER OR UNVERIFIED | Redeploy one tag; check each service is running. |

Do not remove media, databases or detained files to clear an error.

## Development

```sh
PYTHONPATH=state/.camera-deps:. python3 -m unittest discover -s tests -q
python3 -m uarm.config validate --env-file deploy/production.env.example
python3 -m uarm.demo --state ./state          # simulated cycle, no hardware
```

Tests need `numpy`/OpenCV (`requirements-camera.txt`). Very long checkout paths
can make socket tests fail with `AF_UNIX path too long`.

Further reading: `docs/configuration.md`, `docs/evidence-workflow.md`,
`docs/requirements.md`, `AGENTS.md` (authority and safety boundaries). Other
files in `docs/` include historical checkpoints.
