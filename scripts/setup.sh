#!/usr/bin/env bash
# Downloads mkgmap + splitter (official builds from mkgmap.org.uk) into ./tools
# and creates the Python environment (used for contour-line generation).
set -euo pipefail
cd "$(dirname "$0")/.."
TOOLS="$PWD/tools"
mkdir -p "$TOOLS"

latest() { # $1 = page name, $2 = file prefix
  curl -fsSL "https://www.mkgmap.org.uk/download/$1.html" \
    | grep -oE "$2-r[0-9]+\.zip" | sort -t r -k2 -n | tail -1
}

fetch() { # $1 = mkgmap|splitter
  local zip; zip=$(latest "$1" "$1")
  local dir="${zip%.zip}"
  if [ -d "$TOOLS/$dir" ]; then echo "$dir already present"; else
    echo "Downloading $zip ..."
    curl -fsSL -o "$TOOLS/$zip" "https://www.mkgmap.org.uk/download/$zip"
    (cd "$TOOLS" && unzip -q "$zip" && rm "$zip")
  fi
  ln -sfn "$dir" "$TOOLS/$1"
}

command -v java >/dev/null || { echo "Java (17+) is required: brew install --cask temurin"; exit 1; }
fetch mkgmap
fetch splitter

# osmium-tool crops Geofabrik extracts (used for large areas / when Overpass is down)
if ! command -v osmium >/dev/null; then
  if command -v brew >/dev/null; then brew install osmium-tool
  else echo "NOTE: install osmium-tool (apt install osmium-tool) for large areas"; fi
fi

if command -v uv >/dev/null; then
  uv sync
else
  echo "uv not found - install it (brew install uv) to enable contour lines."
fi
echo "Setup done. Start with:  uv run python server.py"
