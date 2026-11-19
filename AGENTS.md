# UARM production authority and safety boundaries

The user specification is the product authority. UARM is an autonomous optical-media
appliance; production is its normal mode. The user has granted standing authorization
for routine UARM operation, development, testing and deployment on the designated
development-system optical drive `/dev/sr0`, matching generic node `/dev/sg0`,
shared host camera `/dev/video0`, and UARM-owned state and storage:
`/home/linus/projects/UARM/state/`, `/srv/uarm/detained/`, and
`/srv/uarm/released/{movies,tv,music,audiobooks}/`. This includes guarded
camera capture, tray control, extraction, recognition, verified publication,
detention, and optional private Engram integration. The Web UI may select
benchmark or diagnostic photography without repeated terminal approvals.
The same approved optical mechanism may be assigned different `/dev/srN` and
matching `/dev/sgN` nodes after reconnection; require its pinned stable serial
and the existing paired-node/ownership checks before using those new paths.

This authorization does not include the legacy ARM or Recognition Helper
installations, their databases or media, unrelated Docker services, other
devices or destinations, or reading/committing credential files. Keep
simulated test data under this repository's ignored `state/`. Never claim
software simulations qualify a physical rip. Preserve qualified device
ownership, fresh-cycle detection, snapshot and scan association, protected
working storage, technical verification, source mapping, collision protection,
privacy checks and durable failure recovery. Engram is optional for ordinary
ripping and must never access original media or a drive.

The older software-only development checkpoint and benchmark-only activation
requirements documented in historical reports are superseded for the designated
production deployment; they are not routine operator approval requirements.
