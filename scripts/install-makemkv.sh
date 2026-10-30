#!/usr/bin/env bash
# Private, independently built MakeMKV from official makemkv.com tarballs.
# Never puts the proprietary binary or a license key in a UARM Git/image layer.
set -euo pipefail
version=2.0.0
root=/tools
work="$root/build-$version"
target="$root/makemkv-$version"
mkdir -p "$work" "$target"
cd "$work"
: > "$work/downloads.sha256.tmp"
for part in oss bin; do
    archive="makemkv-$part-$version.tar.gz"
    if [ ! -s "$archive" ]; then
        curl -fSL --retry 3 --max-time 300 "https://www.makemkv.com/download/$archive" -o "$archive.tmp"
        mv "$archive.tmp" "$archive"
    fi
    sha256sum "$archive" >> "$work/downloads.sha256.tmp"
    if [ ! -d "makemkv-$part-$version" ]; then
        tar xzf "$archive" "makemkv-$part-$version"
    fi
done
mv "$work/downloads.sha256.tmp" "$work/downloads.sha256"
sha256sum -c "$work/downloads.sha256"
cd "$work/makemkv-oss-$version"
./configure --prefix="$target" --disable-gui
make -j2
# DESTDIR avoids the upstream system-wide ldconfig target; copy only the
# privately staged files into /tools, never into the container's /usr or /etc.
make install DESTDIR="$work/stage"
cp -a "$work/stage$target/." "$target/"
cd "$work/makemkv-bin-$version"
# MakeMKV's binary Makefile requires acceptance of its own EULA. This
# installation is for this host only; it must never be redistributed in UARM.
mkdir -p tmp
printf 'accepted\n' > tmp/eula_accepted
make install PREFIX="$target"
printf '%s\n' "$version" > "$target/.installed-version"
test -x "$target/bin/makemkvcon"
printf 'MakeMKV %s installed privately at %s\n' "$version" "$target"
