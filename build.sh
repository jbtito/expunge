#!/bin/sh
set -eu
cd "$(dirname "$0")"
umask 022
export SOURCE_DATE_EPOCH=1797465600
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
chmod 755 "$stage"
mkdir -p dist "$stage/usr/bin"
install -Dm644 packaging/control "$stage/DEBIAN/control"
install -Dm644 packaging/exPunge.desktop "$stage/usr/share/applications/exPunge.desktop"
install -Dm644 LICENSE "$stage/usr/share/doc/expunge/copyright"
install -Dm644 README.md "$stage/usr/share/doc/expunge/README.md"
install -Dm755 expunge.py "$stage/usr/share/expunge/expunge.py"
sed -i '1c#!/usr/bin/python3' "$stage/usr/share/expunge/expunge.py"
ln -s ../share/expunge/expunge.py "$stage/usr/bin/expunge"
python3 -B - "$stage" <<'PY'
import base64, sys
from pathlib import Path
import expunge
for size in (16,32,48,128):
    target=Path(sys.argv[1])/f"usr/share/icons/hicolor/{size}x{size}/apps/expunge.png"
    target.parent.mkdir(parents=True,exist_ok=True)
    target.write_bytes(base64.b64decode(getattr(expunge, "ICON" if size==128 else f"ICON_{size}")))
PY
desktop-file-validate "$stage/usr/share/applications/exPunge.desktop"
find "$stage" -exec touch -h -d "@$SOURCE_DATE_EPOCH" {} +
dpkg-deb --root-owner-group -Zxz --build "$stage" dist/
