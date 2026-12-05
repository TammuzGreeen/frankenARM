#!/usr/bin/env python3
"""Generate compose.paste-cleanup.yaml from compose.paste-live-copy.yaml.

Only header comments, the uarm-cleanup service and top-level additions change;
state-init, uarm-puller, x-host-settings, the ledger volume and the read-only
NFS export are copied byte for byte (verified by tests).
usage: build_cleanup_paste_yaml.py LIVE_COPY.yaml CLEANUP_CLIENT.py OUT.yaml
"""
import sys
import textwrap

live_path, client_path, out_path = sys.argv[1:4]
live = open(live_path).read()
client = open(client_path).read()
assert "\t" not in client

head_end = live.index("x-host-settings:")
settings_end = live.index("services:\n")
cleanup_start = live.index("  uarm-cleanup:\n")
volumes_start = live.index("volumes:\n  uarm_paste_source_9302c91:")
settings = live[head_end:settings_end]
middle = live[settings_end:cleanup_start]
volumes = live[volumes_start:]

header = """\
# CLEANUP CANDIDATE (AILA-281): live copy + protected two-hour source cleanup.
# No Dockerfile, scripts, image build, .env or config file required; Docker pulls
# python:3.12-alpine. The ledger, x-host-settings, puller and read-only NFS export
# are identical to compose.paste-live-copy.yaml.
#
# SOURCE DELETION IS OFF: CLEANUP_ENABLE_DELETE is "0". With "0" the cleanup
# container only audits (no spool writes, no snapshots, no SSH, no deletion).
# Do NOT change it until the reviewer signs off AND the host steps in
# CLEANUP-INSTALL.md are done (snapshot/hold cron script, UARM helper v2, SSH key,
# pinned host key, spool directory) AND Linus confirmed snapshot retention and
# that nothing releases ZFS holds.
# Deletion needs ALL of: 7,200 s since verified copy; destination hash; a ZFS
# snapshot held by the root TrueNAS script that contains the file (re-hashed by
# this container through the read-only .zfs view); a freshly re-checked hold; and
# a signed single-use confirmation that the UARM helper verifies before unlinking.
# Real-ZFS / TrueNAS qualification: PENDING (tests used a ZFS stub).
"""

extra_settings = """\
x-cleanup-settings:
  uarm_ssh: &cleanup-host "media-cleaner@192.168.9.119"
  ssh_dir: &ssh-dir "/mnt/niffler/uarm-cleanup/ssh"
  spool: &spool-dir "/mnt/niffler/uarm-cleanup/spool"
  # Dataset ROOT mountpoints (verify each with: findmnt -n -T <dir> -o TARGET,FSTYPE).
  xeno_dataset: &xeno-dataset "/mnt/niffler/multimedia/jellyfin-xeno"
  music_dataset: &music-dataset "/mnt/niffler/multimedia/music"
  audiobooks_dataset: &audiobooks-dataset "/mnt/niffler/multimedia/audiobooks"
  # category -> where it sits inside its dataset ("" = dataset root)
  layout: &layout >-
    {"movies":{"snap_root":"/snap/xeno","subdir":"movies"},
    "tv":{"snap_root":"/snap/xeno","subdir":"tv"},
    "music":{"snap_root":"/snap/music","subdir":""},
    "audiobooks":{"snap_root":"/snap/audiobooks","subdir":""}}
"""

indented = textwrap.indent(client.replace("$", "$$"), " " * 10)  # compose interpolation
dest = "".join(f"""      - type: bind
        source: *{n}-dir
        target: /dest/{n}
        read_only: true
        bind:
          create_host_path: false
""" for n in ("movies", "tv", "music", "audiobooks"))
snap = "".join(f"""      - type: bind
        source: *{n}-dataset
        target: /snap/{t}
        read_only: true
        bind:
          create_host_path: false
""" for n, t in (("xeno", "xeno"), ("music", "music"), ("audiobooks", "audiobooks")))

services = f"""\
  ssh-tools-init:
    # One-time: installs the OpenSSH client into a named volume (needs internet).
    image: python:3.12-alpine
    user: "0:0"
    command:
      - sh
      - -c
      - apk add --no-cache --no-scripts --root /tools --initdb --keys-dir /etc/apk/keys --repositories-file /etc/apk/repositories openssh-client-default && chmod -R a+rX /tools
    volumes:
      - uarm_paste_ssh_tools:/tools
    restart: "no"

  uarm-cleanup:
    image: python:3.12-alpine
    entrypoint: ["python3", "-u", "-c"]
    command:
      - |
          print("uarm-cleanup: protected cleanup client; deletion only if CLEANUP_ENABLE_DELETE=1", flush=True)
{indented}      - --db
      - /state/transfers.sqlite
    depends_on:
      state-init:
        condition: service_completed_successfully
      ssh-tools-init:
        condition: service_completed_successfully
    user: *app-user
    group_add: [*extra-group]
    # Default bridge network: needed ONLY for SSH to UARM. Restrict egress to
    # 192.168.9.119:22 on the host firewall if possible. The puller stays on none.
    read_only: true
    tmpfs:
      - /tmp:rw,noexec,nosuid,size=16m
    configs:
      # ssh refuses to start for a uid without a passwd entry. Keep 568 in sync with app_user.
      - source: uarm_cleanup_passwd
        target: /etc/passwd
    environment:
      PYTHONDONTWRITEBYTECODE: "1"
      HOME: /tmp
      CLEANUP_ENABLE_DELETE: "0"   # <- the ONLY switch. "1" enables deletion.
      CLEANUP_INTERVAL_SECONDS: "120"
      CLEANUP_HOST: *cleanup-host
      CLEANUP_PORT: "22"
      CLEANUP_KEY: /ssh/id_ed25519
      CLEANUP_KNOWN_HOSTS: /ssh/known_hosts
      CLEANUP_SSH_BIN: /tools/usr/bin/ssh
      LD_LIBRARY_PATH: /tools/usr/lib:/tools/lib
      CLEANUP_SPOOL: /spool
      CLEANUP_LAYOUT: *layout
    volumes:
      - uarm_paste_state_9302c91:/state
      - uarm_paste_ssh_tools:/tools:ro
      - type: bind
        source: *ssh-dir
        target: /ssh
        read_only: true
        bind:
          create_host_path: false
      - type: bind
        source: *spool-dir
        target: /spool
        bind:
          create_host_path: false
      # Cleanup independently hashes the same destination paths as the puller (read-only).
{dest}      # Read-only dataset roots: the held snapshot is read through <root>/.zfs/snapshot/<name>/.
{snap}    restart: unless-stopped

configs:
  uarm_cleanup_passwd:
    content: |
      root:x:0:0:root:/root:/sbin/nologin
      uarm:x:568:568:uarm:/tmp:/sbin/nologin

"""
volumes = volumes.rstrip("\n") + "\n  uarm_paste_ssh_tools:\n"
with open(out_path, "w") as stream:
    stream.write(header + settings + extra_settings + middle + services + volumes)
