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

- `UARM_RECOGNITION_PROFILE=current-nuc` selects the models in
  `uarm/recognition_profiles.json`. **On the CPU-only NUC this profile timed out
  without identifying the recorded test photo.** Expect discs to stay detained
  until recognition is measured to work. Extraction does not depend on it.
- Engram and the third engine are disabled.
- Runtime status, tray records and cycle snapshots of the supervisor are still
  written below `state/benchmark/` (a historical path, not configuration).
- The Web **Benchmark mode** switch is not supported with this configuration:
  a benchmark rip is refused because MakeMKV settings are no longer under
  `state/benchmark/private/`. Leave it off.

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
cat state/benchmark/monitor-status.json       # software, recognition_profile, engram_enabled
```

The dashboard's **Release** line must say *all services on one commit*.
To roll back, deploy the previous tag.

## Operate

Open `http://<UARM_WEB_HOST>:18736`. With `127.0.0.1` the dashboard is reachable
only from the host itself (or through an SSH tunnel) and asks for no password.
Set a trusted LAN address to expose it; it then requires user `uarm` and the
password in `state/.web-password`. HTTP is unencrypted.

1. With the tray **empty**, open it and wait for `ready_for_disc`. If the tray was
   already open at startup, close it empty and reopen it.
2. Insert one disc and leave the tray open. UARM photographs it and closes the tray.
3. Wait. The drive determines the format; UARM extracts into detention and ejects.
4. Remove the disc, **close the tray empty and reopen it** before the next disc.

Output:

- `/srv/uarm/detained/` — everything not proven safe to publish.
- `/srv/uarm/released/{movies,tv,music,audiobooks}/YYYY-MM-DD/` — published only
  with HIGH two-engine agreement and complete technical evidence.

Detained items are corrected, published or deleted from the Web job detail; the
supervisor performs the request. Camera focus is under **Settings** (continuous
autofocus by default). The dataset tab suspends disc monitoring while in use.

## Troubleshooting

| Dashboard / status | Action |
| --- | --- |
| Waiting for optical drive | Reconnect the approved drive. A bridge that hides its serial keeps UARM waiting. |
| blocked | Read `error` / `recovery` in the status; `journalctl --user -u uarm-hardware`. |
| reconciliation_required | An earlier cycle was interrupted; inspect the listed run IDs before inserting a disc. |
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
