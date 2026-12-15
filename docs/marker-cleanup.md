# Marker cleanup: delete released UARM sources after NAS confirmation

**Status: built and tested on disposable files; nothing installed or enabled.** Replaces the
SSH/ZFS-hold design: nothing on TrueNAS changes except the app YAML (one extra mount).
Deletion happens only on UARM, switched off by default (dry-run log).

## Flow
1. Puller (TrueNAS app, `compose.paste-markers.yaml`) copies a released file as before. After each
   poll it **re-hashes every NAS copy** against the ledger and writes
   `{"v":1,"relative_path","size","sha256"}` atomically (tmp + rename) into the UARM export
   `/srv/uarm/cleanup-markers` — for newly copied files and for files that were already present
   identically. Any size/checksum discrepancy writes no marker.
2. UARM user timer `uarm-marker-cleanup.timer` (as `uarm-owner`, every 10 min) runs
   `scripts/uarm-marker-cleanup.py`. Markers are untrusted input: strict JSON/fields, regular
   non-symlink file, name `<40 hex>.json`, path confined to `/srv/uarm/released/<category>/...`
   (no hidden/traversal parts, no symlinks anywhere on the path, source regular with 1 link).
3. It waits **7,200 s by the local clock from when it first saw the marker** (SQLite
   `~/.local/state/uarm-cleanup/markers.sqlite`; the NAS timestamp is ignored), then re-hashes the
   source and deletes only on exact size + SHA-256 match, using the existing claim/unlink primitive
   (identical to the reviewed helper code). Any doubt keeps the source. Results are recorded
   (`waiting`, `dry_run`, `retained:<reason>`, `deleted`, `already_missing`).
4. An interrupted delete leaves `/srv/uarm/released/.cleanup-pending`; every later run keeps all
   sources and reports `pending cleanup requires local recovery` (see `docs/released-cleanup.md`).

**Trust note:** the NAS can read the released export and write markers, so a compromised NAS could
forge a marker for a source it can read and cause its deletion after 2 h. This is the same trust
as the puller itself; there is no ZFS hold protecting the NAS copy in this design (your
`jellyfin` periodic snapshot task is the only fallback; music/audiobooks have none).

## Install on UARM (review first; not yet run)
```sh
# 1. marker directory + second NFS export (rw, one host, squashed to uid 1000)
sudo install -d -o uarm-owner -g uarm-owner -m 0755 /srv/uarm/cleanup-markers
echo '/srv/uarm/cleanup-markers 203.0.113.20(rw,sync,no_subtree_check,all_squash,anonuid=1000,anongid=1000,sec=sys,secure)' | sudo tee -a /etc/exports
sudo exportfs -ra && sudo exportfs -v      # media export must still be ro
# 2. deploy the code (deploy/deploy.sh <tag>) so scripts/uarm-marker-cleanup.py is in state/deployed
# 3. units (dry-run until the switch exists)
install -m 0644 deploy/cleanup-markers/uarm-marker-cleanup.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now uarm-marker-cleanup.timer
journalctl --user -u uarm-marker-cleanup.service -n 20      # dry-run log
# 4. deletion ON (later, after review):  mkdir -p ~/.config/uarm-cleanup && echo 1 > ~/.config/uarm-cleanup/delete-enabled
#    deletion OFF:                        rm ~/.config/uarm-cleanup/delete-enabled
```
TrueNAS: paste `compose.paste-markers.yaml` into the app (same `x-host-settings`, same ledger). The
puller gains `/markers` (NFS rw to `/srv/uarm/cleanup-markers`). No cron, keys, ssh, or new container.

## Remove the SSH endpoint installed earlier (not yet run)
```sh
sudo rm -f /etc/sudoers.d/uarm-cleanup && sudo visudo -c
sudo rm -f /etc/ssh/sshd_config.d/60-uarm-cleanup.conf && sudo sshd -t && sudo systemctl reload ssh
sudo userdel media-cleaner
sudo rm -f /usr/local/libexec/uarm-released-cleanup.py
sudo rmdir /var/lib/uarm-cleanup/used /var/lib/uarm-cleanup /etc/uarm-cleanup /etc/ssh/authorized_keys
rm -rf ~/uarm-cleanup-truenas
```
(`rmdir` refuses non-empty directories; `/etc/uarm-cleanup/proof.key` was never created here.)

## Tests
`python3 -m unittest tests.test_marker_cleanup` — forged/foreign/hidden/traversal/symlink paths
refused, invalid marker files refused, hash/size mismatch keeps source, delay (7,199/7,200 s, local
clock), dry-run default, interrupted delete (bytes retained, retry blocked), duplicate and stale
markers, and the embedded marker writer (marker after verified copy, for already-present identical
copies, none on discrepancy/changed NAS copy/dry-run, no rewrite, atomic). Real NFS, TrueNAS and
systemd runs are pending.
