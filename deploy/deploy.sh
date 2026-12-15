#!/usr/bin/env bash
# Deploy supervisor, camera and web from one tag. Restarts services: run only
# while no disc is being processed.
set -euo pipefail

tag=${1:?usage: deploy/deploy.sh <tag>}
root=$HOME/projects/UARM
checkout=$root/state/deployed
env_file=$root/state/production.env
units=$HOME/.config/systemd/user

[[ -f $env_file && $(stat -c %a "$env_file") == 600 ]] || {
    echo "missing $env_file with mode 0600" >&2; exit 1; }
[[ -z $(git -C "$checkout" status --porcelain) ]] || {
    echo "$checkout has uncommitted changes; refusing to deploy" >&2; exit 1; }
commit=$(git -C "$checkout" rev-parse --verify "refs/tags/$tag^{commit}")
if [[ -e $root/state/runtime/cycle-active.json || -e $root/state/benchmark/cycle-active.json ]]; then
    echo "a disc cycle is marked active; resolve it before deploying" >&2; exit 1
fi

compose=(sudo env "UARM_BUILD_COMMIT=$commit" docker compose
    --env-file "$env_file" -f "$checkout/compose.yaml" -f "$checkout/deploy/compose.production.yaml")

# Until services restart, any failure puts the checkout back.
previous=$(git -C "$checkout" rev-parse HEAD)
trap 'git -C "$checkout" checkout --quiet --detach "$previous"' ERR
git -C "$checkout" checkout --quiet --detach "$commit"
(cd "$checkout" && python3 -B -m uarm.config validate --hardware --env-file "$env_file")
# Host networking is required to fetch packages on this machine.
sudo docker build --network host --build-arg "UARM_BUILD_COMMIT=$commit" \
    --build-arg "UARM_BUILD_TAG=$tag" -t "uarm-web:$commit" "$checkout"
trap - ERR

install -m 0644 "$checkout"/deploy/uarm-*.service "$units/"
systemctl --user daemon-reload
systemctl --user restart uarm-camera-preview.service uarm-hardware.service
"${compose[@]}" --profile ollama-bridge up -d --no-deps --no-build web ollama-bridge
echo "deployed $tag ($commit); confirm 'all services on one commit' on the dashboard"
