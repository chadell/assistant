#!/bin/bash
# Build Assistant.app in ~/Applications (or in the folder given as an argument).
# Run it again if you move this project folder.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
dest="${1:-$HOME/Applications}"
app="$dest/Assistant.app"
id="local.assistant.launcher"

if [ -e "$app" ] && [ "$(plutil -extract CFBundleIdentifier raw "$app/Contents/Info.plist" 2>/dev/null)" != "$id" ]; then
  echo "$app already exists and is a different app; not replacing it." >&2
  exit 1
fi
(cd "$here/.." && uv sync --quiet)

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
new="$tmp/Assistant.app"
python3 - "$here" > "$tmp/launcher.applescript" <<'PY'
import sys
from pathlib import Path
here = Path(sys.argv[1])
path = str(here / "server.sh").replace("\\", "\\\\").replace('"', '\\"')
print((here / "launcher.applescript").read_text().replace("@SERVER_SCRIPT@", path))
PY
osacompile -s -o "$new" "$tmp/launcher.applescript"

# Icon
mkdir "$tmp/icon.iconset"
for size in 16 32 128 256 512; do
  sips -z $size $size "$here/icon.png" --out "$tmp/icon.iconset/icon_${size}x${size}.png" >/dev/null
  sips -z $((size * 2)) $((size * 2)) "$here/icon.png" --out "$tmp/icon.iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$tmp/icon.iconset" -o "$new/Contents/Resources/applet.icns"
rm -f "$new/Contents/Resources/Assets.car"
plist="$new/Contents/Info.plist"
plutil -remove CFBundleIconName "$plist" >/dev/null 2>&1 || true
plutil -replace CFBundleIconFile -string applet "$plist"
plutil -replace CFBundleIdentifier -string "$id" "$plist"
codesign --force --sign - "$new" 2>/dev/null

mkdir -p "$dest"
rm -rf "$app"
mv "$new" "$app"
echo "Created $app"
