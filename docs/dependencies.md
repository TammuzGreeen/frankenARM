# Linux dependencies and isolated video runtime

Run `bash scripts/install-linux-deps.sh` on supported Debian/Ubuntu hosts to
install `python3`, `ffmpeg` (including `ffprobe` and V4L2 capture), `flac`,
`cd-discid`, `cdparanoia`, `eject`, `psmisc` (`fuser`) and `sudo`. The script
requires preapproved noninteractive apt privileges; it does not open devices,
start containers or read media. `ldd` comes from glibc (`libc-bin`). The Python
application and software tests use only the standard library.

MakeMKV 2.0.0 is **private, separately licensed, not bundled or downloaded**.
Its binary requires `libavcodec.so.59` and `libavutil.so.57`. Ubuntu 26.04's
FFmpeg 8 does not provide these SONAMEs; do not replace system libraries or
symlink ABI-incompatible newer libraries. `Dockerfile.hardware` uses Debian
Bookworm's supported FFmpeg 5.1 libraries and keeps the private binary outside
the image. Build the opt-in test image without touching a running Web/Engram
service:

The official MakeMKV CLI reference at
<https://makemkv.com/developers/usage.txt> documents `--robot`, `--cache=size`,
`--minlength=seconds`, `--messages=-stdout`, `--progress=-same`, `info disc:N`,
`mkv disc:N title folder` and `info disc:9999` for discovery. UARM uses only
these documented robot arguments. No documented CLI option ensures a custom
output filename: the adapter verifies the one produced MKV and renames it to
its reserved detention path after successful probe. The source's
`settings.conf` and HOME remain private; do not assume an undocumented
selection-string preference preserves every source stream. Compare actual
source enumeration and output streams during physical qualification. MakeMKV
licensing cannot be proved by a linker check.

```sh
sudo docker build --network host -f Dockerfile.hardware -t uarm-rip-test:bookworm .
```

The `--network host` flag affects **build only**; Docker's bridge is broken on
this host. The image exposes no ports and contains no optical or camera nodes,
MakeMKV credentials, or private files. To verify linker compatibility without
opening a device, use an ephemeral no-network/no-device test container:

```sh
sudo docker run --rm --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges \
  --mount type=bind,src="$PWD/state/tools/makemkv-2.0.0",dst=/uarm-tools,readonly \
  -e LD_LIBRARY_PATH=/uarm-tools/lib --entrypoint /usr/bin/ldd \
  uarm-rip-test:bookworm /uarm-tools/bin/makemkvcon
```

No `not found` lines were observed in that isolated linker check. It proves
only runtime linkage, **not** drive mapping, authorization, licensing, ripping,
or a physical test. Keep first-use device mapping and handoff in
`docs/hardware-test.md` conditional on explicit authorization.
