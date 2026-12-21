#!/bin/bash
set -euo pipefail
# Run from SLM_PZT_Receipes; target must be a new explicit archive path.
archive=${1:?New archive path required}
test ! -e "$archive"
# Prevent macOS AppleDouble metadata from becoming spurious Python hash inputs.
COPYFILE_DISABLE=1 tar --no-xattrs -czf "$archive" \
  --exclude='__pycache__' --exclude='*.pyc' \
  .dockerignore requirements-experiment.lock requirements-cloud.lock \
  requirements-baseline.lock requirements-analysis.R \
  pzt_core pzt_transfer_v2 pzt_semantic pzt_exploratory pzt_detailed pzt_experiment deploy/chart tests
shasum -a 256 "$archive"
