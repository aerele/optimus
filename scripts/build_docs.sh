#!/usr/bin/env bash
# Build the docs site into site/. CI and local checks both use this script.
# First: pip install -r docs/requirements.txt
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

mkdocs build --strict
