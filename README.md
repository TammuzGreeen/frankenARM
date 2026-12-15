# frankenARM (UARM) 0.9

**Status: 0.9, pre-release, under validation.** Not for unattended use without the
review flow: discs that are not proven safe stay in detention and need a human
decision. No production disc cycle has been qualified on every drive/disc type, and
the name stays "0.9" until validation is finished.

frankenARM (internally *UARM*, Universal Autonomous Ripping Machine) is a
single-drive optical ripping appliance built from a consumer optical drive, a
USB camera over the tray, and local vision models. Insert a disc: UARM photographs
it, closes the tray, extracts it into a detention area, identifies it from the
photo, disc metadata and (for audio CDs) MusicBrainz, publishes only what the
evidence supports, and ejects. Complete rewrite of https://github.com/TammuzGreeen/ARM-ripper-vision

## Repository layout

| Path | Contents |
| --- | --- |
| `uarm/` | Python package: supervisor, drive/tray/camera control, extraction, recognition, evidence and publication policy, Web server and API |
| `uarm/static/` | Legacy dashboard (plain JS), served at `/` and kept for rollback |
| `ui/` | New v0.4 dashboard (React + Vite + Tailwind), built into `uarm/static/ui/` and served at `/ui/` |
| `deploy/` | Production env template, deploy script, systemd units, Compose file |
| `truenas/` | Optional NAS-side puller and delayed cleanup worker (dry-run by default) |
| `scripts/`, `tools/` | Install helpers, maintenance and measurement scripts |
| `references/` | Reference masterlists (catalogue data) used for matching |
| `docs/` | Configuration, evidence workflow, requirements and operating notes (some are historical) |
| `tests/` | Python unit tests |

## Architecture

| Component | Runs as | Role |
| --- | --- | --- |
| Host supervisor (`uarm-hardware.service`) | systemd user unit | The only process that drives tray and disc; runs recognition, extraction, publication |
| Camera service (`uarm-camera-preview.service`) | systemd user unit | Owns the camera; serves preview, samples and focus over a Unix socket in `state/` |
| Web container | Docker Compose service `web` | Read-only dashboard/API; no devices and no media mounted; talks to the host only through request files in `state/` |
| Recognition providers | local Ollama (vision models), MusicBrainz for audio CDs, optional subscription CLI and third engine | Produce findings; agreement and evidence rules decide publication, ambiguity detains |
| Legacy UI (`/`) and new UI (`/ui/`) | served by the Web container | Both are shipped; the new UI is the target, the legacy one stays for rollback |

## Setup difficulties (please read)

This is not a one-command install.

- **MakeMKV.** It is built from source on the host (`Dockerfile.makemkv-builder`,
  `scripts/install-makemkv.sh`); no binaries are shipped. For Blu-ray/UHD you need
  your own MakeMKV registration or beta key, stored in a private settings file under
  `state/private/` (mode `0600`). **No key is shipped or published here** and none
  must ever be committed.
- **Drive firmware / LibreDrive.** UHD discs need a LibreDrive-capable drive and
  possibly re-flashed firmware. This is hardware-specific and at your own risk.
- **Camera.** A V4L2 camera (UVC, MJPEG, up to 4K) mounted over the tray, with
  correct rotation/ROI and focus (`UARM_CAMERA_*`). The camera must not be used by
  anything else.
- **Ollama and models.** A local Ollama with the vision models named in
  `uarm/recognition_profiles.json`; they need a lot of RAM/VRAM and minutes of CPU
  per disc. Expect many discs to stay detained on small hardware.
- **Free-space guard.** `UARM_MIN_FREE_GB` (default `50`) must be free on the
  storage; below it UARM refuses to start a cycle.
- **Docker host networking.** The Web container uses `network_mode: host` and binds
  one explicit interface (`UARM_WEB_HOST`). HTTP is unencrypted; use only on a
  trusted LAN or add TLS.
- Host packages: Python 3, FFmpeg, FLAC, `cd-discid`, `cdparanoia`, `v4l2-ctl`,
  passwordless `sudo -n` for `fuser` and `docker`, and the camera Python packages
  (`requirements-camera.txt`).

## Configuration

Copy `deploy/production.env.example` to `state/production.env` (mode `0600`) and
edit it; the template in `.env.example` documents every variable. Validate with
`python3 -m uarm.config validate --env-file deploy/production.env.example`. Never
commit `state/`, env files, the Web password file or MakeMKV settings.

## Deploy

Run when no disc is being processed; builds the Web image first, then restarts all
three services. Roll back by deploying the previous tag.

```sh
bash deploy/deploy.sh <tag>
```

The dashboard's **Release** line must say *all services on one commit*.

## Operating

Open `http://<UARM_WEB_HOST>:18736` (legacy UI) or `/ui/` (new UI) on the trusted
LAN; user `uarm`, password in `state/.web-password`. Output goes to
`/srv/uarm/detained/` (everything not proven safe) and
`/srv/uarm/released/{movies,tv,music,audiobooks}/` (published only with HIGH
evidence). Open an entry under Recent cycles or History to compare photo and findings,
correct it, and publish or delete detained titles.

## Development and tests

```sh
pip install -r requirements-camera.txt
PYTHONPATH=. python3 -m unittest discover -s tests -q
python3 -m uarm.demo --state ./state          # simulated cycle, no hardware
cd ui && npm ci && npm test && npm run build
```

Very long checkout paths can make socket tests fail (`AF_UNIX path too long`).
Further reading: `docs/configuration.md`, `docs/evidence-workflow.md`,
`docs/requirements.md`.

## License

MIT, see `LICENSE`. MakeMKV, Ollama models and other third-party software are
not included and have their own licenses.
