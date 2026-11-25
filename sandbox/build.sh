#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TAG="${1:-sapper-lab-solver:v1}"

docker build -t "$TAG" -f "$SCRIPT_DIR/Dockerfile" "$SCRIPT_DIR"
IMG_ID="$(docker image inspect -f '{{.Id}}' "$TAG")"
echo "BUILT $TAG $IMG_ID"
