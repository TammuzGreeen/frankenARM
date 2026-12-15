#!/usr/bin/env bash
# Install host-side CD/probe/camera tools; video MakeMKV ABI is provided by
# the separately built Debian Bookworm test image, not foreign host packages.
set -euo pipefail

if [[ ! -r /etc/os-release ]]; then
  echo 'Cannot identify this Linux distribution' >&2
  exit 1
fi
. /etc/os-release
case "${ID:-}" in
  ubuntu|debian) ;;
  *) echo 'Supported package manager: Debian/Ubuntu apt only' >&2; exit 1 ;;
esac

packages=(python3 ffmpeg flac cd-discid cdparanoia eject psmisc sudo)
echo "Installing with apt: ${packages[*]}"
sudo -n apt-get update
sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${packages[@]}"
for executable in python3 ffmpeg ffprobe flac cd-discid cdparanoia eject fuser sudo; do
  command -v "$executable" >/dev/null || { echo "Missing: $executable" >&2; exit 1; }
done
echo 'Host CD, probe, and camera command dependencies installed.'
echo 'MakeMKV 2.0.0 requires libavcodec.so.59 and libavutil.so.57.'
echo 'Do not install old Debian libraries into a newer Ubuntu system or symlink newer SONAMEs.'
echo 'Build Dockerfile.hardware for the isolated Bookworm video runtime; this script does not access devices.'
