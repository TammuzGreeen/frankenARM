# Portable UARM configuration and preflight

1. Copy `.env.example` to `.env`. Keep `.env` private and uncommitted. Configure
   `UARM_STATE` to a private, writable location. All UARM settings are described
   in the template; environment variables override the file. Copying the
   example leaves hardware, Engram and persistent benchmarking **disabled**.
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
   two distinct installed local vision models and their reachable local Ollama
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
   `<UARM_BENCHMARK_STATE_ROOT>/private/` and run
   `python3 -m uarm.config init-makemkv` to create it empty with mode `0600`.
   Enter your separately licensed registration in that file **locally**;
   never put it in `.env`, chat, the image or Git. The runner creates a
   dedicated MakeMKV HOME and keeps its private settings out of scan/work
   directories. The initializer never overwrites an existing file. The path
   must be accessible as the runner UID in the Bookworm runtime.
5. Only when Engram is enabled, configure its loopback URL and **separate**
   staging path. Verify its persisted fingerprint/DiscDB contribution flags
   are all false; UARM rechecks before import. Default Web Compose mounts no
   devices and has hardware explicitly disabled. `docker compose config --quiet`
   validates Compose without starting any service. Set `UARM_WEB_HOST` to an
   explicit trusted interface for LAN access; Basic authentication is not TLS.

## Persistent benchmark mode

After qualifying ownership, camera custody, models, privacy, storage and
MakeMKV licensing, set `UARM_MODE=benchmark`, `UARM_HARDWARE_ENABLED=1`,
`UARM_BENCHMARK_ENABLED=1`, `UARM_BENCHMARK_AUTORUN=1`, and
`UARM_ENGRAM_ENABLED=1` in `.env`. Then explicitly run
 `python3 -m uarm.benchmark_runner enable`; `start` starts the foreground
 monitor. `status`, `inspect --run-id <id>` and `history` are read-only.
 `continue --run-id <id>` requires explicit operator inspection of the photo
 and independent model responses; it permits physical scanning of that run
 only. Mode persists in
`benchmark-mode.json`; it is not disabled when the process exits. Only an
explicit end-benchmark instruction permits the `disable` action.

 **Current blockers:** The monitor requires three stable operator-verified
 empty-tray camera samples and a distinguishable disc image on the same
 open/close transition. Only an operator inspecting the captured image and
 confirming the disc has not changed may continue; no unattended first run.
Engram
v0.44.0's staging import processes MKV video, not CD audio; its staging
cleanup cannot remove files it has organized into its library. The adapter
 reports these limitations and retains unsafe media. Synthetic JPEG inference,
 private MakeMKV settings and a host preflight have been checked, but registration
 and optical scanning are not qualified without a real disc. The actual private
 `.env` remains operator-managed; preflight overrides do not persist after
 the shell exits. See `docs/hardware-test.md`.

Run `python3 -m unittest discover -s tests -q` before any hardware change.
