# Supervised hardware test procedure — NOT yet cleared to execute

No command in this document was run against a physical device. The default
Compose Web service stays device-free; do not add device mounts or enable its
hardware environment values just to try the buttons. A fresh, separately
approved legacy-stack handoff, drive/camera ownership inspection and test disc
are required. Do not use existing media or ARM paths.

## Current deployment blockers (as observed during software development)

- The host does not have `ffprobe`, `flac`, `cd-discid`, or `cdparanoia` installed.
- Host linkage of the private Debian-built MakeMKV binary reports missing
  `libavcodec.so.59` and `libavutil.so.57`; the host's current package index does
  not offer those versions. **Do not execute the video command until a qualified
  compatible runtime has been supplied.** The UARM image has the compatible
  FFmpeg runtime but the device-free Web image cannot use hardware, and its
  default container lacks the supervisor's host-visible privileged owner check.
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

   Every dependency must resolve; this check does not read a disc. Never use
   ARM's MakeMKV installation/key. Confirm an independently licensed UARM key
   through private settings, not a chat message or Git file.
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
5. For the **first supervised DVD/Blu-ray**, *only after* the MakeMKV runtime,
   dedicated key and device mappings are qualified:

   ```sh
   UARM_HARDWARE_ENABLED=1 python3 -m uarm.hardware \
     --state "$PWD/state" --drive /dev/sr0 --generic /dev/sg0 \
     --category movie --enable-hardware \
     --makemkv "$PWD/state/tools/makemkv-2.0.0/bin/makemkvcon"
   ```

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

The current host fails step 2, so these commands are **procedures, not claims of
readiness or successful physical extraction**. Do not install packages, modify
working Docker services or access a device without the appropriate approval.
