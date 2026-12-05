#!/usr/bin/env python3
"""Generate a standalone dry-run Compose file embedding reviewed 9302c91 code.

This is a maintainer tool, NOT a companion file needed on TrueNAS. Paste its
generated compose.paste-dry-run.yaml directly into the Custom App editor.
"""
import hashlib
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parent
REVIEWED = {
    "uarm_pull_client.py": "109d8f0973437311743135cc40363f7fd2f35e15af9cfa705b27aab178aca942",
    "uarm_cleanup_client.py": "f3bd9bb5276649571ef99e532d4931d9c75e5615b9bd52b65002576038236ee5",
}
HOST_DEFAULTS = {
    "MOVIES_DIR": "/mnt/niffler/multimedia/jellyfin-xeno/movies",
    "TV_DIR": "/mnt/niffler/multimedia/jellyfin-xeno/tv",
    "MUSIC_DIR": "/mnt/niffler/multimedia/music",
    "AUDIOBOOKS_DIR": "/mnt/niffler/multimedia/audiobooks",
    "UARM_NFS_ADDR": "192.168.9.119",
}
HEADER = """# Standalone first dry run: reviewed UARM 9302c91 copy + audit.
# No Dockerfile, scripts, image build, .env, SSH key, or config file required.
# Docker pulls python:3.12-alpine if it is not already available.
# VERIFY/EDIT the x-host-settings below; no old .env values are inherited.
# PULLER_DRY_RUN=1 and CLEANUP_DRY_RUN=1 are literal. Deletion is unavailable.
# Stop the old deleting workers and revoke their deletion access first.
# New volume keys deliberately avoid reusing the old ARM export/ledger.
x-host-settings:
  app_user: &app-user "568:568"
  supplementary_group: &extra-group "950"
  movies: &movies-dir "/mnt/niffler/multimedia/jellyfin-xeno/movies"
  tv: &tv-dir "/mnt/niffler/multimedia/jellyfin-xeno/tv"
  music: &music-dir "/mnt/niffler/multimedia/music"
  audiobooks: &audiobooks-dir "/mnt/niffler/multimedia/audiobooks"
  nfs_options: &nfs-options "addr=192.168.9.119,nfsvers=4,ro,hard"
  nfs_export: &nfs-export ":/srv/uarm/released"
"""


def embedded_script(filename, service):
    source = (ROOT / filename).read_bytes()
    if hashlib.sha256(source).hexdigest() != REVIEWED[filename]:
        raise ValueError(f"{filename} differs from reviewed 9302c91; review before regenerating")
    # This is only an observable launch banner, followed by the exact reviewed
    # source. Literal $ must be escaped for Compose, not expanded by a shell.
    banner = f'print("{service}: reviewed 9302c91 dry-run starting; source deletion disabled", flush=True)\n'
    program = (banner + source.decode("utf-8")).replace("$", "$$")
    return '    entrypoint: ["python3", "-u", "-c"]\n    command:\n      - |\n' + "".join(
        ("          " + line if line else "") + "\n" for line in program.splitlines())


def render():
    text = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    old_image = "    build: .\n    image: uarm-truenas-client:local\n"
    if text.count(old_image) != 2:
        raise ValueError("unexpected source Compose build layout")
    text = text.replace(old_image, "    image: python:3.12-alpine\n")
    text = text.replace("image: alpine:3.20", "image: python:3.12-alpine")
    for service, filename, old_command in (
        ("uarm-puller", "uarm_pull_client.py",
         '    command: ["/app/uarm_pull_client.py"]\n'),
        ("uarm-cleanup", "uarm_cleanup_client.py",
         '    command: ["/app/uarm_cleanup_client.py", "--db", "/state/transfers.sqlite"]\n'),
    ):
        if text.count(old_command) != 1:
            raise ValueError(f"unexpected {service} command")
        # Cleanup's original launcher supplied --db; it is still mandatory.
        embedded = embedded_script(filename, service)
        if service == "uarm-cleanup":
            embedded += "      - --db\n      - /state/transfers.sqlite\n"
        text = text.replace(old_command, embedded)
    text = text.replace('${PULLER_DRY_RUN:-1}', '1')
    text = text.replace('${CLEANUP_DRY_RUN:-1}', '1')
    for key, anchor in (("MOVIES_DIR", "movies-dir"), ("TV_DIR", "tv-dir"),
                        ("MUSIC_DIR", "music-dir"), ("AUDIOBOOKS_DIR", "audiobooks-dir")):
        text = text.replace("${" + key + ":?set " + key + "}", "*" + anchor)
    text = text.replace('"${RUN_UID:-568}:${RUN_GID:-568}"', '*app-user')
    text = text.replace('"${EXTRA_GID:-950}"', '*extra-group')
    text = text.replace(
        '["sh", "-ec", "chown ${RUN_UID:-568}:${RUN_GID:-568} /state"]',
        '["chown", *app-user, "/state"]')
    text = text.replace('"addr=${UARM_NFS_ADDR:?set UARM_NFS_ADDR},nfsvers=4,ro,hard"',
                        '*nfs-options')
    text = text.replace('":${UARM_NFS_EXPORT:-/srv/uarm/released}"', '*nfs-export')
    for key, value in (("MIN_FILE_AGE_SECONDS", "120"), ("POLL_SECONDS", "60"),
                       ("CLEANUP_INTERVAL_SECONDS", "3600")):
        text = text.replace("${" + key + ":-" + value + "}", value)
    text = text.replace("released_source", "uarm_paste_source_9302c91")
    text = text.replace("puller_state", "uarm_paste_state_9302c91")
    return HEADER + text


if __name__ == "__main__":
    sys.stdout.write(render())
