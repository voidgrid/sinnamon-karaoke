#!/usr/bin/env bash
# Docker-first lint: runs the pinned ruff from its official image, so no local
# install is needed. Same version as the ruff hook in .pre-commit-config.yaml;
# rules are in ruff.toml.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

docker run --rm \
  --user "$(id -u):$(id -g)" \
  -e RUFF_NO_CACHE=true \
  -v "$ROOT":/src:ro -w /src \
  ghcr.io/astral-sh/ruff:0.17.4 \
  check .
