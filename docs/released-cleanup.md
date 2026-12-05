> **Candidate update (AILA-281):** `delete-v2` (snapshot/hold proof) is implemented but
> not installed or qualified on real hardware; see `CLEANUP-INSTALL.md`. `delete-v1`
> below remains refused. The text below describes the shipped v1 safety hold.

# Released-file cleanup safety hold and legacy pending-state recovery

**Automatic deletion is unavailable in this revision. Hold 1.1.3 activation.**
The configured TrueNAS destination is mutable; no enforceable immutable
snapshot/retention backend is configured or implemented. Re-hashing immediately
before deletion, chmod, advisory locks, read-only client mounts, or a two-phase
handshake alone do not prevent another NAS writer replacing or mutating the
verified copy during source deletion.

The client retains the source and reports `cleanup skipped` after the unchanged
7,200-second eligibility delay. `CLEANUP_DRY_RUN=0` is **not an override**.
The host CLI also refuses valid legacy requests before opening/claiming media.
The legacy source-namespace primitive remains in code only for tests/recovery
analysis; it is not called by either production entry point.

No protection backend has been invented from a user-set boolean. Before any
future automatic cleanup, implement and independently review enforceable NAS
protection with a durably verified retained snapshot/copy, request-bound identity,
protection against mutation/replacement/destruction throughout commit, and
interrupted/ambiguous-completion recovery. Protection must not be released just
because a client timed out. Until then, keep every UARM source.

## Rejected legacy wire contract

SSH command must be exactly `delete-v1` (no arguments or whitespace).
Send one UTF-8 JSON object on stdin and close stdin, at most 16 KiB:

```json
{"v":1,"relative_path":"movies/2026-12-04/Title/Title.mkv","size":12345,"mtime_ns":1796371200000000000,"sha256":"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"}
```

Paths are category-prefixed, slash-separated, relative to `/srv/uarm/released`.
Categories: `movies`, `tv`, `music`, `audiobooks`. No hidden components,
traversal, empty components, backslashes, controls, symlinks or special files.
Unknown/duplicate fields, booleans as integers, and non-lowercase hashes fail.
The retained internal primitive additionally requires single-link regular files
matching exact byte size, nanosecond mtime and SHA-256, with publication's
temporary hard links already removed. These are source checks, not NAS proof.

This digest-only contract cannot prove NAS protection. A valid request now exits
**nonzero** with:

```json
{"v":1,"status":"skipped","reason":"destination_not_protected","message":"source retained; delete-v1 has no enforced NAS retention proof"}
```

Malformed/unsupported requests still return nonzero `status:error`.
There is **no** `deleted`/`already_missing` success from the current public CLI.
An older client must treat skipped as failure, not record cleanup completion.
The audit client writes no completion rows on skip and preserves confirmation.

Older deployments may have returned `deleted`/`already_missing` and left
`.cleanup-pending` after an error. Reconcile such state locally as below. The
current entry points neither create nor clear pending state.

**Retention is unchanged:** eligibility begins at least **7,200 seconds from
verified transfer confirmation**. Retries preserve that timestamp. Even an
eligible, hash-matching destination cannot authorize deletion without protection.

## Legacy source-namespace ownership and concurrency contract

The following describes the retained internal primitive and older pending state,
not an activation procedure or end-to-end NAS safety guarantee.

The helper walks from `/` with directory descriptors and `O_NOFOLLOW`, checking
every ancestor. Every directory must be owned by root or the helper's effective
UID and must **not** be group/other writable (including ACL write masks).
Files have the same owner/write restrictions. Use local Linux storage; do not
rely on network-filesystem flock/fsync semantics. Read-only NFS exports remain
appropriate for TrueNAS. Inherited ACLs and real production permissions need
local verification; the helper fails closed instead of changing them.

All helper calls serialize with an exclusive flock on the released-root inode.
After the initial verification, the helper durably records the request in a
new `.cleanup-pending` directory (owner = helper UID, mode `0700`). It atomically
renames the public entry into that private directory, then checks the captured
inode/metadata and hashes the captured file again. Only that private entry is
unlinked. A replacement installed at the public name after the claim survives.
A replacement captured by the rename instead of the verified inode is **retained
without deletion or a success response**; it may now be inside the private
directory rather than at its original name.

This closes the public-path stat/unlink replacement race without relying on
public writers honoring flock. It does not claim protection against malicious
root or a malicious process running as the helper/publisher UID: those accounts
can access the private directory, change mount points, or mutate an already-open
inode. The private directory must be exclusively managed by this helper. Never
allow maintenance tools to touch it or mutate released inodes through open
descriptors during cleanup. Coordinate maintenance by stopping cleanup; existing
ancestors/root must not be renamed. UARM's ordinary create-only publication does
not access `.cleanup-pending`.

### Interrupted-claim recovery (local operator only)

Errors after creating the private directory intentionally leave it intact and
block **all** cleanup requests. The request journal is written and fsynced
before the rename; both directories are fsynced after the rename. A crash may
leave just a journal, or a journal plus `media`; never assume a missing public
name means the source was deleted. Retain everything for operator inspection.
**Disable client cleanup and revoke/disable its SSH access first**, wait for any
in-flight helper to finish, and coordinate with the publisher/maintenance owner.
Inspect the journal, public path and retained file without changing them. Do
not trust a successful command exit alone: notably, `mv -n` may silently skip an
occupied destination and still return zero. Do not use it as recovery evidence.
There is deliberately no automatic replay, rollback, or remote recovery command.

#### When `media` is present

1. As the verified publisher/helper account, create a **new private `0700`
   recovery directory on the same filesystem**, outside automatic transfer
   traversal. For example, use a unique case directory below the hidden
   `/srv/uarm/released/.cleanup-recovery/`. Do not reuse a case name, follow
   symlinks, or allow another writer into this directory. The filenames below
   are examples; substitute your newly created case directory.
2. Preserve retained media and its journal with GNU hard links to **explicit
   free filenames**, not a directory destination:

   ```sh
   pending=/srv/uarm/released/.cleanup-pending
   saved=/srv/uarm/released/.cleanup-recovery/CASE-UNIQUE/retained.mkv
   ln -T -- "$pending/media" "$saved"
   ln -T -- "$pending/request.json" "$saved.request.json"
   stat -c '%d:%i size=%s links=%h %n' -- "$pending/media" "$saved"
   sha256sum -- "$pending/media" "$saved"
   ```

   Use `ln -T` **without `-f`**. On GNU this fails if the destination already
   exists, including an existing directory or symlink. Stop on any failure;
   never add overwrite flags. A cross-filesystem failure also means stop, not
   fall back to moving or deleting. If no valid journal exists, preserve media
   first, keep pending intact and escalate for manual investigation.
3. Independently verify that saved and retained names are regular, non-symlink
   files with identical **device and inode**, size and SHA-256. Verify the saved
   journal is the same inode and content as the retained journal too. Re-read
   identity/metadata after hashing to reject concurrent changes. Before removing
   any pending entry, fsync the preserved files and recovery directory; keep the
   verified case record and journal. A link command's zero exit is not this
   verification.
4. Compare the retained media's digest with `request.json`'s `sha256` (also
   compare its size and nanosecond mtime with the journal). Matching bytes are
   consistent with the requested original; **a different digest means it is
   changed/unverified media, possibly the concurrent replacement**, not the
   journaled original. Preserve it nevertheless. The journal stores no inode,
   so matching content is not proof of historical inode identity or transfer.
5. Inspect the journal's public path separately. If a newer public entry exists,
   leave it untouched. Never restore over it. If restoration is appropriate,
   link from the preserved file to the exact free public filename using the
   same `ln -T` without `-f`, then verify inode and digest again. Do not put an
   unverified replacement back as though it were the transferred original.
6. Only after the saved media/journal and any public entry are reconciled with
   the TrueNAS ledger may the operator clear the **specific inspected** pending
   entries and empty pending directory, fsyncing affected directories. Never
   recursively delete a recovery directory. Keep the saved copy until the case
   is explicitly resolved; extra hard links intentionally prevent automatic
   cleanup (`links != 1`) until that disposition is decided.

#### Journal-only, empty, or incomplete pending directories

No `media` does **not** establish when the failure occurred. The helper may
have failed before claiming the file, or may have unlinked it before failing
to finish bookkeeping. Preserve a valid journal using the same no-clobber
link-and-verify procedure above, and inspect its exact public path and the
verified TrueNAS copy/ledger:

- Public file still present: it may be the untouched original or a newer
  replacement. Inspect size/mtime/hash; do not delete or overwrite it during
  recovery.
- Public file absent: this is consistent with completed deletion, but is not
  proof of it. Reconcile against the destination and audit evidence.
- Missing, partial, or invalid journal: retain the evidence and escalate; do
  not guess a source path or clear pending based only on command exit codes.

After reconciliation, explicitly authorize clearing only the inspected pending
artifacts and sync the directory changes. Until then **all retries must error**,
and operators should be alerted to repeated pending-recovery failures.

#### What a retry means after recovery

After reconciliation the **current CLI still skips** all legacy requests;
clearing pending never enables automatic deletion. In the old internal primitive
a missing public path could yield `already_missing`, which means absence, not
proof that the helper deleted it. Do not run that primitive or reinstall an older
helper as a workaround. Keep preserved recovery links and journals until their
disposition is explicitly resolved; never mark a transfer cleaned because a
recovery command returned zero.

### What the actual publisher establishes

`uarm/workflow.py:160–208` creates release directories using `mkdir` without an
explicit mode, links the detained inode to `.pending-<cycle>-<source>`, commits
the released path in SQLite, and links it to the final name with `os.link`
(no replacement). It then unlinks the detained name and pending name. Normal
completion therefore leaves one link, provided no external links exist.
Crashes can leave extra links: recovery must finish before cleanup accepts
that file. Repeated publication at an occupied final path fails, not overwrites.

The publisher does **not** chmod/chown released directories or the linked inode.
Ownership and file mode come from extraction; directory modes depend on umask
and default ACLs. See `uarm/extract.py:303–350,416–427` for tool-created outputs.
`deploy/uarm-hardware.service:6–14` is a user service with no explicit `User`,
`Group` or `UMask`; the checkout cannot prove the live service account, effective
umask, tool output modes, ACLs, mount semantics or extra hard links. In particular,
umask `0002` commonly creates group-writable paths that this helper rejects.
An `UMask=0022` service override may prevent future group-write bits, but does
not fix existing files or default ACLs and is not installed by this change.

### Read-only deployment preflight

Run locally before installation/activation; do not print environment files,
private keys or passwords. Choose an existing released-file sample:

```sh
systemctl --user show uarm-hardware.service -p MainPID -p UMask -p FragmentPath -p DropInPaths
ps -o pid,euid,egid,comm -p <MainPID>
grep '^Umask:' /proc/<MainPID>/status
namei -l /srv/uarm/released/movies/<date>/<title>/<file>.mkv
stat -c '%u:%g %a links=%h dev=%d inode=%i %n' /srv/uarm/released
stat -c '%u:%g %a links=%h dev=%d inode=%i %n' /srv/uarm/released/movies/<date>/<title>/<file>.mkv
getfacl -p /srv/uarm/released /srv/uarm/released/movies/<date>/<title>
findmnt -T /srv/uarm/released -o TARGET,SOURCE,FSTYPE,OPTIONS
git -C state/deployed rev-parse HEAD
```

Replace angle-bracket placeholders; repeat path/ACL/file inspection for each
category and all ancestors, including `/srv/uarm`. Verify UID matches the
intended sudo target, no group/other write or writable ACL masks, local Linux
filesystem with same-filesystem rename, and `links=1` on settled published
files. Inspect mode/default ACL of the private-directory parent as well.
Read the deployed `workflow.py` to confirm it matches the create-only,
pending-link lifecycle above. Check pending publications and extra links without
altering them. Do not blanket chmod/chown or clear recovery links.
Use `sshd -T -C user=media-cleaner,host=<host>,addr=<TrueNAS-IP>` and
`sudo -l -U media-cleaner` locally to inspect effective SSH/sudo restrictions
after staging configuration. These checks are not a live deletion test.
Measure large-file hashing in staging to set the client's timeout for two full
hash passes plus fsync; no production timing or permission checks were run here.

## Legacy SSH installation reference — DO NOT ACTIVATE

No commands below have been run on production. This is historical confinement
reference only, **not permission to activate digest-only deletion**. Stop old
cleanup clients, revoke their dedicated deletion keys/sudo rules, and wait for
in-flight helpers before upgrading/reconciling. Deploying a new client does not
terminate an old server process. If installing this revised host script to
disable an old endpoint, keep it root-owned and verify a valid disposable v1
request returns nonzero `skipped` without invoking the deletion primitive.

1. Verify the actual UARM publisher Unix UID and release-tree ownership/modes.
   The examples use `uarm`; substitute the **verified** publisher account.
   Do not recursively chown/chmod live media to make a test pass.
2. Install `scripts/uarm-released-cleanup.py` as
   `/usr/local/libexec/uarm-released-cleanup.py`, root-owned, mode `0755`,
   beneath root-owned, non-writable directories. Install from the reviewed
   commit, never from a publisher-writable checkout. Python runs with `-I`
   to ignore caller environment/import paths.
3. Use a dedicated `media-cleaner` SSH login with no password, no supplementary
   media groups, no writable release access, and a valid minimal login shell
   (sshd needs it for forced commands). Lock password authentication; allow
   only its dedicated public key from the verified TrueNAS address.
4. Configure root-owned `/etc/ssh/authorized_keys/media-cleaner` via sshd
   `AuthorizedKeysFile /etc/ssh/authorized_keys/%u` for this account.
   Example single-line key entry (replace address/key):

   ```text
   from="TRUENAS_IP",restrict,command="/usr/bin/sudo -n -u uarm /usr/bin/python3 -I /usr/local/libexec/uarm-released-cleanup.py" ssh-ed25519 PUBLIC_KEY
   ```

   Add a `Match User media-cleaner` sshd block disabling password and
   keyboard-interactive authentication, forwarding, tunneling and PTY; set
   `MaxSessions 1`. Validate with `sshd -t` before any reload. Keep admin access.
   Do not give this account any unrestricted authorized keys or other sudo rules.
5. Root-owned sudoers rule, validate using `visudo -c`:

   ```text
   Defaults:media-cleaner env_keep += "SSH_ORIGINAL_COMMAND"
   media-cleaner ALL=(uarm) NOPASSWD: /usr/bin/python3 -I /usr/local/libexec/uarm-released-cleanup.py
   ```

   The command and arguments must match exactly: no wildcards, extra arguments,
   `SETENV`, root execution, or writable interpreter/script paths. The endpoint
   independently rejects argv and checks `SSH_ORIGINAL_COMMAND`.
   This narrowly runs as publisher rather than root; it still depends on the
   script and interpreter being root-owned. Do not expose a general shell as
   the publisher. Consider SSH firewall/rate limits and a dedicated sshd
   instance if this account cannot be isolated in the existing configuration.
6. Provision the private client key only on TrueNAS; pin the UARM SSH host key
   through an independently verified channel (`StrictHostKeyChecking=yes`).
   Never paste credentials into issues or the repository.
7. Test current CLI command rejection and valid-request `skipped` behavior on
   disposable data. No staging result enables the legacy digest-only protocol.
8. Use the TrueNAS client for copying and eligibility audit only. A future
   protected-commit protocol requires separate implementation and re-review.

Disable by revoking this key/removing the sudo rule and disabling client
cleanup. No helper daemon, database migration or live installation is needed.

## Isolated tests

```sh
python3 -m unittest discover -s tests -p test_released_cleanup.py -v
```

Fixtures live only in this checkout's ignored `state/`. This development
checkout has group-writable ancestors, so tests simulate trusted ownership
**only above the disposable fixture root** without chmodding existing
directories. Fixture ownership/mode, path, inode, hash, and filesystem operations
remain checked; separate tests exercise permission rejection. The installed
helper has no such bypass. These software tests do not qualify production SSH
configuration, a real transfer, or physical media.
