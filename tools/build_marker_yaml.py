#!/usr/bin/env python3
"""Build compose.paste-markers.yaml: the copy-only live-copy YAML + marker writer + one mount.

State-init, x-host-settings, the ledger volume and the read-only NFS export stay
as in compose.paste-live-copy.yaml. No cleanup container, no network, no SSH.
usage: build_marker_yaml.py [OUT]
"""
import sys
import textwrap
from pathlib import Path

base = Path(__file__).resolve().parent.parent / "deploy/cleanup-markers"
live = (base / "compose.paste-live-copy.yaml").read_text()
writer = (base / "marker_writer.py").read_text()
logger = (base / "poll_logger.py").read_text()
out = Path(sys.argv[1]) if len(sys.argv) > 1 else base / "compose.paste-markers.yaml"

# 0. drop the audit-only uarm-cleanup service (re-hashes every NAS copy hourly, deletes nothing)
cut = live.index("  uarm-cleanup:\n")
tail = live.index("volumes:\n  uarm_paste_source_9302c91:")
assert cut < tail and live.count("  uarm-cleanup:\n") == 1
live = live[:cut].rstrip("\n") + "\n\n" + live[tail:]
# 1. embedded code: drop the Voyager qualification observer; install marker writer + neutral poll line
start = live.index('          """Poll receipts for the live-copy check')
end_marker = "          install_poll_observer(globals())\n"
assert live.count(end_marker) == 1 and start < live.index(end_marker)
end = live.index(end_marker) + len(end_marker)
writer_block = textwrap.indent(writer.replace("$", "$$"), " " * 10)
logger_block = textwrap.indent(logger.replace("$", "$$"), " " * 10)
live = (live[:start] + writer_block + "\n" + logger_block + "\n"
        "          install_marker_writer(globals())\n"
        "          install_poll_logger(globals())\n" + live[end:])
assert "EPISODES" not in live and "voyager" not in live.lower().replace("star trek voyager", "")
# 2. puller: marker mount + env
needle = "      MIN_FILE_AGE_SECONDS: \"120\"\n      POLL_SECONDS: \"60\"\n"
assert live.count(needle) == 1
live = live.replace(needle, needle + "      UARM_MARKER_DIR: /markers\n")
needle = "      - uarm_paste_state_9302c91:/state\n      - type: bind\n        source: *movies-dir\n        target: /dest/movies\n        bind:"
assert live.count(needle) == 1
live = live.replace(needle, needle.replace("      - type: bind", "      - uarm_paste_markers:/markers\n      - type: bind", 1))
# 3. top-level volume (NFS rw marker export only)
live = live.rstrip("\n") + """
  uarm_paste_markers:
    driver: local
    driver_opts:
      type: nfs
      o: "addr=192.168.9.119,nfsvers=4,rw,hard"
      device: ":/srv/uarm/cleanup-markers"
"""
header = """\
# MARKER CLEANUP (AILA-281): live copy + cleanup markers. NO cleanup container,
# no SSH, no extra network, nothing else changes on TrueNAS. The old audit-only
# uarm-cleanup service is removed (it re-hashed every NAS copy each hour).
# Identical to compose.paste-live-copy.yaml except: (1) after each poll the puller
# re-hashes each NAS copy and writes a small JSON marker (path, size, sha256) to the
# UARM export /srv/uarm/cleanup-markers (a SECOND NFS export, rw, only for this NAS);
# (2) one extra mount /markers. The media export stays read-only.
# Deletion happens ONLY on UARM, by a UARM timer, after 2 h and its own re-hash.
"""
out.write_text(header + live)
