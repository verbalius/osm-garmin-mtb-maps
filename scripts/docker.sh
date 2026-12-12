#!/usr/bin/env bash
# Build the Docker image and run the map builder at http://localhost:8765.
#
#   ./scripts/docker.sh              build, then run (Ctrl+C stops it)
#   ./scripts/docker.sh --no-build   run the image built last time
#   PORT=9000 ./scripts/docker.sh    use another port
#
# The image is built for this machine's CPU (arm64 on Apple Silicon), even when DOCKER_DEFAULT_PLATFORM
# says otherwise: an emulated image runs several times slower. PLATFORM=linux/amd64 forces one.
#
# Downloads are kept in the "gmb-cache" Docker volume, built maps in ./output (OUTPUT=dir to change).
set -euo pipefail

cd "$(dirname "$0")/.."
IMAGE="${IMAGE:-osm-garmin-mtb-maps}"
PORT="${PORT:-8765}"
OUTPUT="${OUTPUT:-$PWD/output}"
case "$(uname -m)" in
  arm64|aarch64) native=linux/arm64 ;;
  *)             native=linux/amd64 ;;
esac
PLATFORM="${PLATFORM:-$native}"

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is not installed: see https://docs.docker.com/get-docker/" >&2
  exit 1
fi

if [[ "${1:-}" != "--no-build" ]]; then
  commit="$(git rev-parse --short HEAD 2>/dev/null || true)"
  date="$(git log -1 --format=%cs 2>/dev/null || true)"
  echo "Building $IMAGE ${commit:+($commit) }for $PLATFORM…"
  docker build --platform "$PLATFORM" -t "$IMAGE" --build-arg APP_COMMIT="$commit" --build-arg APP_DATE="$date" .
fi

mkdir -p "$OUTPUT"
tty=(); [[ -t 0 ]] && tty=(-it)
echo "Starting on http://localhost:$PORT (Ctrl+C stops it)"
exec docker run --rm ${tty[@]+"${tty[@]}"} --init --platform "$PLATFORM" \
  -p "$PORT:8765" \
  -v gmb-cache:/app/cache \
  -v "$OUTPUT:/app/output" \
  "$IMAGE"
