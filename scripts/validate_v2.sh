#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
python -m compileall -q .
pytest -q
echo "V2 compile and pure logic tests passed."
