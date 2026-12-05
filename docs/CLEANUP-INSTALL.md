# Protected cleanup: install and operate (AILA-281 candidate)

**Status: built and stub-tested; independently cleared for code merge with
cleanup disabled. No installation was performed by this integration task.
Real-ZFS / TrueNAS / SSH qualification is PENDING.** Production deletion stays
off (`CLEANUP_ENABLE_DELETE: "0"`). Linus owns disposable NAS checks 2–4;
passing them does not automatically authorize production enablement.
See `docs/aila-281-integration-checks.md` for the acceptance procedure, clock
synchronization, shared-key trust boundary, snapshot retention planning and
unpruned nonce-state responsibilities. Confirm snapshot retention for
`niffler/multimedia/jellyfin-xeno` and that no job releases ZFS holds.

## How a source is deleted (all steps must succeed, otherwise the source stays)

1. Ledger row is >= 7,200 s past verified `confirmed_at`; container re-hashes the NAS copy.
2. Container writes `spool/requests/<id>.json` (untrusted input).
3. TrueNAS root script validates it, re-hashes the NAS file, takes ONE snapshot per
   dataset per run (`<dataset>@uarm-cleanup-<UTC>-<rand>`), `zfs hold uarm-cleanup`,
   verifies hold + guid, hashes the file **inside** `.zfs/snapshot/...`, writes a
   `proofs/<id>.json` (`held`, or `rejected` with a reason).
4. Container hashes the file inside its own read-only `.zfs/snapshot` view.
5. Container writes `rechecks/<id>.json` (fresh challenge). The script re-checks the
   hold exists *now* and the snapshot guid is unchanged, then writes an HMAC-signed,
   single-use `confirmations/<id>.json` (valid 600 s client-side, 900 s helper-side).
6. Container sends `delete-v2` (path, size, mtime, SHA-256 + confirmation) over SSH.
   The UARM helper verifies MAC, exact path/size/hash binding, hold tag, snapshot name
   shape, freshness, records the nonce (single use, before deleting), then runs the
   existing verified claim/unlink primitive on the UARM source.
7. Container records `deleted` in `uarm_cleanup_client_history` only on helper success.

Any attempt that ends without a `held` proof is **terminal**: the script writes a `rejected`
proof (with the snapshot name if one was created) and does not try again, so a persistent problem
(e.g. unreachable `.zfs` automount, failed hold) leaves **at most one snapshot per request, never
one per cron run**. To retry after fixing the cause, an operator deletes
`spool/requests/<id>.json` and `spool/proofs/<id>.json`; the container then files a new request.
Check `ls spool/proofs` and `zfs list -t snapshot | grep uarm-cleanup`; an unheld leftover from a
failed hold is destroyed manually by the operator.
The script never releases a hold and never destroys a snapshot. Because holds are
never released, every held snapshot pins the NAS blocks it references.
**Releasing holds is manual** (see "Hold release"), and holds accumulate until then.

## Host setup (nothing here has been run)

### A. TrueNAS (root)
```sh
install -d -m 0755 /root/uarm-cleanup
install -m 0755 uarm-snapshot-hold.py /root/uarm-cleanup/uarm-snapshot-hold.py
head -c 48 /dev/urandom | base64 -w0 > /root/uarm-cleanup/proof.key; chmod 0600 /root/uarm-cleanup/proof.key
install -d -m 0755 /mnt/niffler/uarm-cleanup /mnt/niffler/uarm-cleanup/ssh   # outside media libraries
cat > /root/uarm-cleanup/config.json <<JSON
{"spool": "/mnt/niffler/uarm-cleanup/spool",
 "key_file": "/root/uarm-cleanup/proof.key",
 "zfs": "/usr/sbin/zfs", "client_uid": 568, "client_gid": 568,
 "categories": {"movies": "/mnt/niffler/multimedia/jellyfin-xeno/movies",
                "tv": "/mnt/niffler/multimedia/jellyfin-xeno/tv",
                "music": "PLACEHOLDER: confirm with findmnt",
                "audiobooks": "PLACEHOLDER: confirm with findmnt"}}
JSON
```
`movies` and `tv` come from the verified `findmnt` output (dataset `niffler/multimedia/jellyfin-xeno`).
The `music` and `audiobooks` paths in the YAML (`/mnt/niffler/multimedia/music`, `.../audiobooks`)
are **placeholders until `findmnt` confirms them**; if music/audiobooks do not exist or lie in
another dataset, fix the config, `x-host-settings`/`x-cleanup-settings` and `CLEANUP_LAYOUT`
before enabling. Put the spool on a dataset that is **not** replaced by rollbacks (it is plain files).
TrueNAS UI -> System -> Advanced -> Cron Jobs: user `root`, every minute,
command `/usr/bin/python3 -I /root/uarm-cleanup/uarm-snapshot-hold.py /root/uarm-cleanup/config.json >> /var/log/uarm-snapshot-hold.log 2>&1`.
Verify first: `zfs list -H -o name,mountpoint` and `findmnt -n -T <dir> -o TARGET,FSTYPE`
for every category; each category dir must lie inside a dataset, and `CLEANUP_LAYOUT`/
`x-cleanup-settings` in the YAML must match (dataset root vs `subdir`).
The script itself exits non-zero with a message if the key file is not 0600/root-owned.

SSH material for the container (private key and pinned host key; never paste in an issue):
```sh
ssh-keygen -t ed25519 -N '' -C uarm-cleanup -f /mnt/niffler/uarm-cleanup/ssh/id_ed25519
ssh-keyscan -t ed25519 192.168.9.119 > /mnt/niffler/uarm-cleanup/ssh/known_hosts   # then verify the fingerprint on UARM
chown -R 568:568 /mnt/niffler/uarm-cleanup/ssh; chmod 0700 /mnt/niffler/uarm-cleanup/ssh; chmod 0600 /mnt/niffler/uarm-cleanup/ssh/id_ed25519
```

### B. UARM host (root)
**Publisher account: `linus`** (verified: `/srv/uarm`, `/srv/uarm/released` and the released
files are owned by `linus`; there is no `uarm` user). The helper runs as that account via sudo.
Follow `docs/released-cleanup.md` "Legacy SSH installation reference" steps 1-6 for the
`media-cleaner` account, root-owned helper path, sshd `Match` block and sudoers, **substituting
`linus` for the examples' `uarm`**:
```text
# /etc/ssh/authorized_keys/media-cleaner  (single line)
from="<TRUENAS_IP>",restrict,command="/usr/bin/sudo -n -u linus /usr/bin/python3 -I /usr/local/libexec/uarm-released-cleanup.py" ssh-ed25519 <PUBLIC KEY>

# /etc/sudoers.d/uarm-cleanup   (validate with visudo -c)
Defaults:media-cleaner env_keep += "SSH_ORIGINAL_COMMAND"
media-cleaner ALL=(linus) NOPASSWD: /usr/bin/python3 -I /usr/local/libexec/uarm-released-cleanup.py
```
Install `scripts/uarm-released-cleanup.py` (helper v2) root-owned 0755 as before.
Copy **the same** HMAC key to UARM, readable only by `linus` (the helper requires a regular
file owned by root or the helper's user, mode with no group/other bits):
```sh
install -d -m 0755 /etc/uarm-cleanup
install -o linus -g linus -m 0600 /dev/stdin /etc/uarm-cleanup/proof.key   # paste the key; do not echo it
install -d -o linus -g linus -m 0700 /var/lib/uarm-cleanup/used
```
The forced command accepts exactly `delete-v1` (always `skipped`) and `delete-v2`.
Stop/revoke any older cleanup client key first. The publisher account can read the HMAC
key; that is the same trust level as the helper itself.

**Permissions the helper requires** (it refuses, and keeps the source, otherwise): every
directory and file from `/` down must be owned by root or `linus` and **not group/other
writable**. Two parts:

1. *Going forward (in the UARM code, no host action):* the publisher now creates release
   directories `0755` regardless of umask and clears group/other write bits on the file it
   publishes (`uarm/workflow.py`), and `deploy/uarm-hardware.service` sets `UMask=0022`
   (a `systemctl --user daemon-reload` and service restart apply it). Verify on a new
   publish: `namei -l <released file>`.
2. *One-time for the existing released tree (run as `linus`, no chown):*
```sh
find /srv/uarm/released -xdev -type d -perm /022 -exec chmod go-w {} +
find /srv/uarm/released -xdev -type f -perm /022 -exec chmod go-w {} +
find /srv/uarm/released -xdev \( -type d -o -type f \) -perm /022 | wc -l   # expect 0
```
Run it when no publish is in progress. It only removes group/other write bits (files
become e.g. `0644`, directories `0755`); Jellyfin/other readers keep read access via the
existing group/other read bits. Re-check with `stat -c '%U:%G %a %n' /srv /srv/uarm /srv/uarm/released`
(these are `root 755`, `linus 750`, `linus 750` today: acceptable).

### C. Compose
Paste `compose.paste-cleanup.yaml` (flag off). Check `x-cleanup-settings` paths, and that
uid `568` in `configs.uarm_cleanup_passwd` equals `app_user`. First start installs the
OpenSSH client into a volume (internet needed once). Audit-only operation can run
indefinitely; no snapshot, spool write or SSH happens while the flag is "0".

### D. Disposable qualification versus production enablement
Production stays at `CLEANUP_ENABLE_DELETE: "0"`. After review and the host
prerequisites, Linus can test deletion using an **isolated disposable**
source/destination dataset, ledger, spool and helper/nonce configuration.
Only in that isolated setup, change `CLEANUP_ENABLE_DELETE` to `"1"` and recreate
its cleanup service: `docker compose up -d --force-recreate uarm-cleanup`.
Do not point a qualification run at production libraries or real publications.
Follow checks 2–4 in `docs/aila-281-integration-checks.md`.

Any later production enablement requires an explicit decision after the NAS
evidence, category mappings, clock sync, retention plan and capacity monitoring
are accepted. Code merge and disposable qualification alone do not enable it.
To disable an enabled instance: set the flag back to `"0"`, recreate its cleanup
service, and revoke its SSH key. Preserve holds, pending recovery and nonce state.

## Hold release (manual, operator only)
`zfs holds -r niffler/multimedia/jellyfin-xeno` lists holds tagged `uarm-cleanup`.
Release (`zfs release uarm-cleanup <snapshot>`) only after you decide the NAS copy no
longer needs this protection. No automation does this. Retention policy interplay:
a periodic snapshot task with retention does NOT release user holds; destroying a held
snapshot fails until released.

## Recovery
An interrupted deletion leaves the UARM `.cleanup-pending` directory; every later
request is refused until an operator recovers it (`docs/released-cleanup.md`). The held
snapshot and NAS copy are unaffected. A refused request burns its confirmation; the
container rotates its recheck and obtains a new one on the next pass (no source touched).

## Pending real-environment checks
- `.zfs/snapshot/<name>` reachable through the container's read-only bind of the dataset
  root (ZFS automount through a bind mount; may need `snapdir=visible` or rslave propagation).
- `apk --root` OpenSSH install + `LD_LIBRARY_PATH` + `configs` passwd override on TrueNAS' Docker/Compose.
- `zfs hold/holds/get guid` output formats on TrueNAS; hold on the actual dataset.
- Music/audiobooks dataset layout. SSH forced command + sudo rule on UARM. Large-file timings (`CLEANUP_SSH_TIMEOUT`).
