#!/usr/bin/env bash
# Build the deployment package: the built site plus the deploy scripts, as one tarball.
#   bash tools/package.sh [output-dir]      (default: dist/)
# On the server:  tar xzf backend-dev-learning-deploy-*.tar.gz && sudo bash backend-dev-learning/deploy/install.sh backend.ortecplus.com
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${1:-$ROOT/dist}"
mkdir -p "$OUT"
[ -f "$ROOT/site/index.html" ] || { echo "Build the site first: python3 tools/build.py"; exit 1; }
STAGE="$(mktemp -d)"; trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/backend-dev-learning"
cp -R "$ROOT/site" "$ROOT/deploy" "$STAGE/backend-dev-learning/"
cp "$ROOT/README.md" "$STAGE/backend-dev-learning/" 2>/dev/null || true
VERSION="$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || date +%Y%m%d)"
NAME="backend-dev-learning-deploy-$VERSION.tar.gz"
tar -C "$STAGE" -czf "$OUT/$NAME" backend-dev-learning
echo "$OUT/$NAME ($(du -h "$OUT/$NAME" | cut -f1))"
