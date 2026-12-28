#!/usr/bin/env bash
# Build the shareable archive: dist/waybar-spotify-controls-<version>.tar.gz
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

name="waybar-spotify-controls-$(<VERSION)"
mkdir -p dist
tar --exclude=__pycache__ --owner=0 --group=0 --numeric-owner --transform "s|^|$name/|" \
    -czf "dist/$name.tar.gz" README.md VERSION install.py package.sh src tests
echo "Created dist/$name.tar.gz"
