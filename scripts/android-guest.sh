#!/bin/bash
set -eu
umask 077
unset LD_PRELOAD
cd /srv
if ! command -v ffprobe >/dev/null; then
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ffmpeg
    apt-get clean
fi
if ! cmp -s requirements.txt /opt/hd/installed.txt; then
    /usr/local/bin/python -m venv /opt/hd
    /opt/hd/bin/python -m pip install --only-binary=:all: --no-cache-dir -r requirements.txt
    /opt/hd/bin/python -c 'import libtorrent,hyper.api'
    cp requirements.txt /opt/hd/installed.txt
fi
exec /opt/hd/bin/python -m hyper.android
