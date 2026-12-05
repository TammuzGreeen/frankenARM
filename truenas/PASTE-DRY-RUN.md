# One-file TrueNAS dry run

Use **only `compose.paste-dry-run.yaml`** for the paste workflow. Copy its entire
contents into the TrueNAS Custom App YAML editor. No Dockerfile, Python files,
`.env`, SSH keys, build context, or prebuilt UARM image is required. The generator
and other repository files are maintainer tools, not deployment prerequisites.

## What the original did

AILA-278's captured original user paste used `image: python:3.12-alpine` and
embedded its Python in the YAML: the puller used `python3 -u -c`, while cleanup
used a shell command, `apk` installation of its SSH client, and inline Python.
Thus it could start after a paste: Docker fetched the base image and executed
the embedded code; it did **not** build a local application image.

The original raw paste was not supplied as a separate attachment. The earliest
complete *replacement* attachment, `uarm-truenas-complete-bundle.tar.gz`
(`01a2407c-9e2f-7924-a71c-19189597e554`), and the later v2 archive instead contain
`build: .` plus separate Dockerfile/scripts. Those are different packaging,
not evidence that the original needed companion files. Both archive Compose
files were inspected; no historical startup was re-run.

This standalone file restores inline packaging with the exact two reviewed
`9302c91` scripts, plus an observable launch banner. No packages are installed at
startup; all three services use stock `python:3.12-alpine`. The command runs
Python directly, without a shell interpreting the Python source.

## Host settings to verify before starting

Edit the `x-host-settings` block at the very top of the file if necessary:

- `app_user`: actual UID:GID permitted to read UARM releases and access the NAS
  datasets; the original supplied `568:568`.
- `supplementary_group`: actual extra dataset group; original value `950`.
- `movies`, `tv`, `music`, `audiobooks`: the four existing destination datasets.
  The original `/mnt/niffler/...` paths are prefilled, not newly verified.
- `nfs_options`: the UARM NFS server address (`192.168.9.119` is prefilled),
  NFSv4 read-only mount options, host NFS support, routing/firewall/access.
- `nfs_export`: the client-visible export for UARM releases, prefilled
  `:/srv/uarm/released`. Check any NFSv4 pseudoroot mapping. Never use legacy ARM,
  detention, state, or an Engram library.

The host must be able to fetch `python:3.12-alpine` if it is not already cached.
Container networking being disabled does not prevent the Docker daemon pulling
images or mounting the NFS volume. Existing paths and ACLs must be valid; bind
mounts use `create_host_path: false`.

No old `.env` values are read into this standalone configuration. Both dry-run
values are literal `"1"` and the two-hour eligibility delay is unchanged.
New UARM-specific volume keys deliberately avoid reusing the old ARM export or
ledger. Preserve these new state volumes across subsequent updates.

**Before starting:** stop the old puller and cleanup workers/timers and revoke
their deletion SSH key/forced command/sudo rule. New configuration does not stop
an already running old deletion process. This development did not change those
production components.

## First checks

In the TrueNAS app logs, or `docker compose logs --tail=100 uarm-puller uarm-cleanup`,
expect:

```text
uarm-puller: reviewed 9302c91 dry-run starting; source deletion disabled
uarm-cleanup: reviewed 9302c91 dry-run starting; source deletion disabled
DRY-RUN movies/<date>/<title>/<file>.mkv
```

The launch banner proves the embedded process started, not that NFS/ACLs or
Odyssey have passed acceptance. A candidate line requires an eligible published
file. If there are no candidates, the worker can stay running without such a
line; report that or the actual startup error. The poll interval is 60 seconds,
and file minimum age 120 seconds.

The first dry run initializes its ledger and may create empty destination
directories; it does not copy media or delete sources. Even if someone later
edits cleanup's dry-run flag off, reviewed `9302c91` remains audit-only and never
sends a deletion request. Automatic deletion and 1.1.3 activation remain blocked.

## Validation performed

- Rendered from a newly created project directory containing **only one YAML
  file**, with no `.env`, scripts or Dockerfile.
- Compiled both rendered Python commands and checked their source bytes against
  `9302c91`. Tested that an old environment cannot override paths or dry-run.
- Actually started all three containers with `up --no-build --wait`, then ran
  the exact embedded puller command foreground with `--once`. The fixture logged
  `DRY-RUN movies/Fixture/Fixture.mkv`; source bytes remained intact and no media
  target appeared. Test containers and test-only volumes were removed afterward.
- The runtime smoke test replaced **only host settings and NFS storage with
  disposable local binds under ignored `state/`**. It used the cached image
  `python@sha256:c5ba3deef00c7758561a0f03c26f44f10589263d40e732b8748e0d1f38f6dd89`.
  No image build was needed or performed. Registry download, actual NFS, native
  TrueNAS startup/ACLs, and Odyssey were **not tested**.

Reproduce the foreground container smoke test:

```sh
UARM_TEST_PASTE_DOCKER=1 python3 -m unittest discover -s tests -p test_truenas_paste.py -v
```

It uses `sudo -n docker` only for a randomly named disposable UARM test project.
