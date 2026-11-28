# Local deployment checkpoint (2026-10-30)

**To deploy or operate UARM, follow the [README](../README.md).**

**Historical snapshot:** use `docs/configuration.md` and `.env.example` for
current machine-specific configuration and preflight. The fixed LAN address
and earlier single-run authorization text below are historical, not deployment
defaults. The default Web service remains device-free; persistent benchmark
mode is not currently enabled or physically qualified. Do not run an old
fixed-address Compose command without first setting the explicit Web bind
address and private settings in `.env`.

The legacy backup handoff at `/home/linus/.local/share/arm-uarm-migration/2026-10-30/HANDOFF-STATUS.md` declares readiness. Build independently checked exited helper/ARM containers, absence of MakeMKV/abcde processes, matching `/dev/sr0` → `/dev/sg0` sysfs and MX Brio by-id video-index0 → `/dev/video0`, and no `fuser` owners at inspection time. Shared Ollama remains running. This is not a permanent device reservation.

`sudo docker compose up -d --build web` starts only the software-only UARM UI at `http://192.168.9.119:18736`. State lives under `./state/`; no ARM media, databases, devices or Docker socket are mounted. Compose uses `network_mode: host` **only because Docker's bridge setup fails on this host**; the server binds only that host LAN address, not every interface. LAN requests require HTTP Basic authentication: username `uarm`, generated password in private ignored `state/.web-password`. Read it on the host with `cat state/.web-password`; never commit/share it. HTTP is not encrypted, so neither the password nor UI data is protected from interception on an untrusted network. Add TLS before use outside a trusted LAN. Build uses host networking to fetch Debian packages; this does not connect UARM to the old ARM network.

Production review uses ordinary cycle history: select a technically complete detained source,
correct the metadata (including movie/TV or music/audiobook classification within the same
media type), preview the full filename, and explicitly release it into `state/released/`.
The server rechecks the file hash, technical evidence, benchmark isolation and destination
collision. Benchmark runs remain review-only and cannot be published from this form.

Optional host-owned camera preview: **stop the benchmark supervisor, disable benchmark
mode and verify no camera owner or physical capture before starting this host process**.
Run `python3 -m uarm.live_camera --socket state/camera-preview.sock --camera /dev/videoN`
on the host with the qualified camera node and the approved `--width`, `--height`,
`--fps`, `--input-format`, `--rotation`, `--roi` values if different from defaults.
Do not run it in the Web container. It starts FFmpeg only for an authenticated website
viewer, at most one viewer for 20 seconds per connection, at 3 fps / 640 pixels;
no footage is retained. The browser reconnects while visible. Stop this host process
before benchmark monitoring or unrelated camera use. The Web UI pauses preview for
physical jobs and when the page is hidden. A missing host socket means preview is
unavailable, not permission to mount the camera into Web. If launched as a transient
user systemd unit, restart it after a host reboot; this change does not install a
persistent service or arm a production optical supervisor.

The image contains Debian abcde 2.9.3, cdparanoia, cd-discid, FLAC, FFmpeg/ffprobe and eject; it does **not** contain MakeMKV or a MakeMKV license. Direct software adapters in `uarm/extract.py` reject device access by default. They are not connected to the running UI. The MakeMKV adapter expects an independently installed and licensed `makemkvcon` and isolated UARM settings, not a patched ARM image. The CDDA adapter reads a physical TOC via cd-discid and extracts per-track WAV via cdparanoia, encodes FLAC with `--verify`, probes and tests it; abcde is installed for future qualified workflows, not silently invoked. MakeMKV and audio outputs remain detained if process/probe fails; tested with mock tools only.

Physical prerequisites before changing Compose: a dedicated MakeMKV key and actual tool output/stream-preservation checks, verified disc/drive matching, tested camera/tray integration (isolated adapters currently exist but are not connected to the service), verified model inference and reconciliation, restart-safe *real process* reconciliation, enough **separate UARM media space** (host had ~192 GB free at the latest inspection; recheck before use), and a user-provided test disc. No production-drive operation has been attempted. Do not enable hardware merely by adding `/dev/sr0` to this image.

Rollback: stop **only UARM** using `sudo docker compose stop web` from this directory. Leave its state intact. The backed-up legacy stack remains stopped/preserved. Restore via the verified legacy USB package instructions and only after ensuring no UARM process owns the camera or drive. Do not start both stacks against the same optical device.

MakeMKV 2.0.0 is built from official downloads using `Dockerfile.makemkv-builder` and `scripts/install-makemkv.sh` into ignored `state/tools/makemkv-2.0.0/`, never into the repository or UARM image. Rebuild the builder with `sudo docker build --network host -f Dockerfile.makemkv-builder -t uarm-makemkv-builder:2.0.0 .`, then run `sudo docker run --rm --network host --user 1000:1000 --cap-drop ALL --security-opt no-new-privileges -v "$PWD/state/tools:/tools" uarm-makemkv-builder:2.0.0`. Recorded download hashes are in `state/tools/build-2.0.0/downloads.sha256` (check from that directory using `sha256sum -c downloads.sha256`); these record what was downloaded and are **not** a vendor signature. The installed ELF and its runtime libraries were checked without opening a disc. A dedicated license/key and physical extraction have not been tested. Do not mount `state/tools` into Engram or copy its binary into UARM's image.

Engram: optional pinned v0.44.0 amd64 image via `sudo docker compose --profile engram up -d --no-deps engram`. Its upstream image hardcodes 0.0.0.0:8000 in its default command, so our Compose **overrides the command** to listen only on `127.0.0.1:18737`; never remove this override while using host networking. Only ignored `state/engram/` is mounted; no camera, drive, UARM originals, ARM media or Docker socket. Its own import can move **copies** into its library: do not stage media until privacy and path settings are verified. On this host, `/api/config` reports `enable_fingerprint_contributions=false`, `discdb_contributions_enabled=false`, `fingerprint_disclosure_accepted=false`, persisted through `PUT /api/config`. Fresh Engram state defaults fingerprint contributions ON upstream; recheck these values before any import. Engram is not a recognition-only API or a prerequisite for UARM. An AGPL-3.0 license/compatibility review is required before shipping.

`uarm/hardware.py` provides an explicitly gated foreground runner and host-only ownership checks; `uarm/real.py` serializes one drive's extraction, overlaps recognition, persists progress/probe/hash evidence and retains failed partials. Web physical start/cancel, operator-requested photo preview and manual verified video release are coded but remain **disabled in the default device-free Compose service**. With a fresh photo and two distinct configured local models the supervisor records observations, but a photo alone does not prove disc-cycle association: the hardware path does not enable automatic publication. Real audio release stays blocked pending tagging. Host CD/probe tools are now installed; the separate `uarm-rip-test:bookworm` image resolves MakeMKV's old FFmpeg ABI in a no-device linkage check. The host still lacks that ABI and no hardware use or physical rip was tested. Tray orchestration, Docker/host device qualification, restart-time process-group custody and Engram result integration remain outstanding. Consult `docs/dependencies.md` and `docs/hardware-test.md` before any separately approved device access.
