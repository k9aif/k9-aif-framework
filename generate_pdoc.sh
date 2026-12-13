#!/bin/bash
# Generate the API docs (docs/pydocs) from the local k9_aif_abb source. Run it from any venv:
#
#     ./generate_pdoc.sh              # builds .venv-docs the first time (a few minutes), then reuses it
#     ./generate_pdoc.sh --refresh    # rebuild .venv-docs, e.g. after a dependency change in pyproject.toml
#
# Why a separate venv: pdoc imports every module to read its docstrings, so it needs every optional SDK at once.
# CrewAI needs openai<3 and the OpenAI Agents SDK needs openai>=3, so pip will not install both into one venv
# (pyproject.toml, openai-agents extra). .venv-docs installs k9-aif[all] and then openai-agents without its
# openai pin: fine for reading docstrings, never used to run anything. The working .venv stays as it is.
#
# "./k9_aif_abb" (not "k9_aif_abb") forces pdoc to document the LOCAL source tree, not an installed k9-aif.
#
# Fails with an error when pdoc fails (before 1.39.0 it printed success anyway, and docs/pydocs went stale).

set -euo pipefail
cd "$(dirname "$0")"

DOCS_VENV=".venv-docs"
PY="${PYTHON:-python3}"

if [[ "${1:-}" == "--refresh" ]]; then
    rm -rf "$DOCS_VENV"
fi

if [[ ! -x "$DOCS_VENV/bin/pdoc" ]]; then
    echo "Building $DOCS_VENV (first run only, a few minutes)..."
    "$PY" -m venv "$DOCS_VENV"
    "$DOCS_VENV/bin/pip" install -q --upgrade pip
    "$DOCS_VENV/bin/pip" install -q -e ".[all]" pdoc prometheus_client paho-mqtt xmltodict dicttoxml pytest pytest-asyncio
    "$DOCS_VENV/bin/pip" install -q --no-deps "openai-agents>=0.24.0,<0.25"
    "$DOCS_VENV/bin/pip" install -q griffe types-requests
fi

echo "Generating docs/pydocs ..."
"$DOCS_VENV/bin/pdoc" -o docs/pydocs ./k9_aif_abb
echo "Done: docs/pydocs generated from the local source."
