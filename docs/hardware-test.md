# Supervised hardware test procedure — NOT yet cleared to execute

No command in this document was run against a physical device. The default
Compose Web service stays device-free; do not add device mounts or enable its
hardware environment values just to try the buttons. A fresh, separately
approved legacy-stack handoff, drive/camera ownership inspection and test disc
are required. Do not use existing media or ARM paths.

## Current deployment blockers (as observed during software development)

- `ffprobe`, `ffmpeg`, `flac`, `cd-discid`, and `cdparanoia` are now installed on
  Ubuntu 26.04. See `docs/dependencies.md` for the host package list and script.
- The host cannot link the private MakeMKV binary: it lacks Debian's
  `libavcodec.so.59` and `libavutil.so.57`. An opt-in Debian Bookworm test image
  (`uarm-rip-test:bookworm`) was built and its binary linkage checked in a
  **no-device, no-network** container. Device mapping, licensing and the
  privileged ownership check in this image have not been qualified. The image
  is not a running service; default Compose services were not changed.
- An explicitly armed Web service can take an operator-requested photo, show it
  for review, and send it to two configured distinct local models during the
  rip. The foreground runner can use an already captured snapshot by basename.
  Neither path monitors the tray or proves that the photographed disc matches
  the later physical scan. **Real output stays detained**; automatic release
  from this hardware path is disabled. Audio tagging and real audio release
  are not implemented. It is not a complete hands-off appliance yet.
- A forced kill of the supervisor may leave an orphaned helper. The next start
  checks host process names and device owners and refuses work, but this is not
  complete durable process-group custody. Recheck and resolve any owner manually.

## Only after separate authorization and runtime qualification

1. Keep legacy ARM/helper stopped. Recheck the verified backup, exact device
   identity and owner state immediately before testing, from the **host**, not
   a container PID namespace. Verify enough independent UARM-owned storage.
   Use a user-provided test disc, never existing production media. Verify host
   membership/permissions for the optical block and generic devices. The
   operator should observe and photograph the disc before closing the tray;
   automatic capture is not yet implemented.
2. Run `python3 -m unittest discover -s tests -v` from the repository. Confirm
   `command -v ffprobe flac cd-discid cdparanoia sudo fuser` resolves every
   program. For video, verify the installed binary with:

   ```sh
   LD_LIBRARY_PATH="$PWD/state/tools/makemkv-2.0.0/lib" \
     ldd "$PWD/state/tools/makemkv-2.0.0/bin/makemkvcon"
   ```

   The host check above **currently fails**; use the isolated image linker
   check in `docs/dependencies.md` instead. Never use ARM's MakeMKV key.
   Before authorized video use, supply an independently licensed UARM settings
   file under the chosen state root's `private/makemkv-settings.conf`, owned by
   the runner UID (1000) with mode `0600`. Do not put a key in chat or Git.
3. Check that the host has **exactly one** `/dev/srN` and its matching `/dev/sgN`.
   The first qualified run uses `disc:0`; the supervisor rejects multiple
   optical drives and rejects an existing optical process or a `fuser` owner.
   `sudo -n true` and `sudo -n fuser` must both be usable for the ownership
   check; a denial or unreadable process state is a hard stop. If paths differ,
   substitute only verified matching nodes below.
4. To run the **first supervised audio CD** in the foreground after all above
   conditions pass:

   ```sh
   UARM_HARDWARE_ENABLED=1 python3 -m uarm.hardware \
     --state "$PWD/state" --drive /dev/sr0 --generic /dev/sg0 \
     --category music --enable-hardware
   ```

   This scans the physical TOC, extracts one track at a time, tests/probes FLAC,
   and leaves all sources under `state/detention/<cycle>/source-<track>/`.
   The process output identifies the cycle ID. Audio publication (including
   manual real release) remains blocked until tagging is implemented and
   independently verified; these FLACs must remain detained.
5. For the **first supervised DVD/Blu-ray**, *only after* the Bookworm image,
   dedicated key, legacy-stack handoff and device mappings are qualified, use a
   new, empty, operator-owned `state/hardware-test/` tree (not the current
   Web/Engram state) with `private/makemkv-settings.conf` mode `0600`:

   ```sh
   sudo docker run --rm --network none --pid host --read-only \
     --cap-drop ALL --cap-add SETUID --cap-add SETGID \
     --cap-add DAC_READ_SEARCH --cap-add SYS_PTRACE \
     --device /dev/sr0 --device /dev/sg0 \
     --mount type=bind,src="$PWD/state/hardware-test",dst=/state \
     --mount type=bind,src="$PWD/state/tools/makemkv-2.0.0",dst=/uarm-tools,readonly \
     -e UARM_HARDWARE_ENABLED=1 uarm-rip-test:bookworm \
     --state /state --drive /dev/sr0 --generic /dev/sg0 \
     --category movie --enable-hardware \
     --makemkv /uarm-tools/bin/makemkvcon \
     --makemkv-settings /state/private/makemkv-settings.conf
   ```

   This is a **privileged, host-PID device process**, not a normal Web service.
   `sudo -n fuser` inside it needs its narrowly scoped sudoers rule and the
   listed capabilities to inspect all owners; if inspection fails, the rip must
   fail closed. Do not run the command or create device mappings without a new
   explicit authorization. Never enable hardware in default Compose.

   For TV, change `--category movie` to `--category tv`. The scan transcript
   is retained under `state/scans/`, and its path and selected/deferred titles
   are recorded in the cycle's SQLite evidence. Inspect the authenticated
   Web UI's history/detail for source state, progress and errors. To attach a
   photo, an operator may separately enable the camera for a qualified host
   Web deployment, press **Capture disc photo** while the tray is open, check
   the displayed image, then close the tray and press **Start rip**. This is
   not supported by the default device-free Compose service. For the foreground
   runner, add `--snapshot disc-<32 lowercase hex digits>.jpg` only after a
   fresh retained photo exists under `state/snapshots/`, and set
   `UARM_OLLAMA_URL`, `UARM_VISION_MODEL_1`, and `UARM_VISION_MODEL_2` to an
   authorized local endpoint and two distinct local models. Do not send photos
   to external endpoints. The photo and recognition are review evidence, not
   a proven physical cycle association. All real hardware outputs remain
   detained; the supervisor never infers episode identities. Manual **video**
   release requires a technically verified file,
   source-bound identity, a fresh filename preview, and a deliberate release.
   Failed/partial files must remain under detention for inspection.
6. To **disable hardware mode**, exit the foreground runner and unset the
   ephemeral shell setting: `unset UARM_HARDWARE_ENABLED`. The normal Compose
   Web configuration has no enabled hardware setting or device mounts.

The host video linker check in step 2 **still fails**; only the separate image
links. The image has not been exercised with a physical drive, a licensed key,
or host process ownership. Do not mount existing media or Engram/ARM paths.
These commands are **conditional procedures, not proof of physical readiness**.
