# Verified released-file cleanup (not installed by default)

This Linux/Python 3 standard-library SSH endpoint removes **only the UARM
released copy** after TrueNAS verifies its own copy. It does not touch UARM's
database, detention, original media, Engram, or legacy ARM. It never removes
directories. Production publication history may outlive the released file.

## Wire contract

SSH command must be exactly `delete-v1` (no arguments or whitespace).
Send one UTF-8 JSON object on stdin and close stdin, at most 16 KiB:

```json
{"v":1,"relative_path":"movies/2026-12-04/Title/Title.mkv","size":12345,"mtime_ns":1796371200000000000,"sha256":"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"}
```

Paths are category-prefixed, slash-separated, relative to `/srv/uarm/released`.
Categories: `movies`, `tv`, `music`, `audiobooks`. No hidden components,
traversal, empty components, backslashes, controls, symlinks or special files.
Unknown/duplicate fields, booleans as integers, and non-lowercase hashes fail.
Single-link regular files must match exact byte size, nanosecond mtime and
SHA-256. Publication's temporary hard links must already have been removed.

Exit 0 returns one JSON object: `{"v":1,"status":"deleted"}` or
`{"v":1,"status":"already_missing"}`. A missing descendant is a successful,
idempotent retry, not proof this endpoint previously deleted it. Missing root,
unsafe traversal, permission errors, mismatches and other failures exit nonzero
with `status: error`; never treat those as cleanup success. SSH failures can
produce no JSON. If unlink succeeds but directory fsync fails or the connection
breaks, retry the same request; `already_missing` completes recovery.

**TrueNAS owns retention:** wait at least **7,200 seconds from verified transfer
confirmation**, preserve that timestamp across retries, and revalidate the
destination's identity, size and SHA-256 immediately before every real request.
The host cannot establish destination health or the timer from this protocol.
A compromised cleanup key can request deletion of any matching released file;
it cannot be made proof-of-transfer by hashing alone. Dry-run means the client
does not call this endpoint; there is deliberately no pretend-delete response.

## Required ownership and concurrency contract

The helper walks from `/` with directory descriptors and `O_NOFOLLOW`, checking
every ancestor. Every directory must be owned by root or the helper's effective
UID and must **not** be group/other writable (including ACL write masks).
Files have the same owner/write restrictions. Use local Linux storage; do not
rely on network-filesystem flock/fsync semantics. Read-only NFS exports remain
appropriate for TrueNAS. Inherited ACLs and real production permissions need
local verification; the helper fails closed instead of changing them.

All helper calls serialize with an exclusive flock on the released-root inode.
Descriptor-relative reads and unlink, inode/ctime checks, and directory-chain
checks reject replacements detected during hashing.

**Important limit:** Linux/POSIX does not provide conditional unlink by inode.
Trusted local writers (root and the UARM publisher UID) must never rewrite,
rename, replace, hard-link, chmod, or remove an existing released file or its
ancestors during cleanup. UARM's normal create-only publication of new names
is compatible, once temporary publication hard links are gone. Any maintenance
tool which mutates existing releases must take the same exclusive directory
flock first and must not rename the released root or its ancestors. Otherwise
stop SSH cleanup before maintenance. This is a deployment prerequisite, not a
claim that the final stat/unlink race is solved by Python. Ownership checks
exclude untrusted writers; root/publisher remain trusted. Do not activate if
this immutability/coordination policy cannot be guaranteed.

## Least-privilege SSH installation (manual, after independent review)

No commands below have been run on production. Do not enable client cleanup yet.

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
7. First run isolated unit tests. On a staging host/tree, verify SSH rejection of
   shell/other commands, forwarding and PTY; verify successful disposable-file
   deletion and retry, wrong hashes, and permissions. This implementation uses a
   fixed production root: staging installation requires a reviewed staging copy,
   not a client-provided root argument. Do not test by deleting production media.
8. Integrate the reviewed TrueNAS client, first copying with cleanup disabled,
   then client-side cleanup dry-run. Confirm the full two-hour delay and
   destination revalidation before explicitly enabling deletion.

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
