#!/usr/bin/env bash
# Build the docs site into site/. CI and local checks both use this script.
# First: pip install -r docs/requirements.txt
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

# The Playground uses the real pill CSS. The copy is not committed.
cp optimus/public/css/floating_widget.css docs/playground/floating_widget.css

mkdocs build --strict
