#!/usr/bin/env bash
# Install the four non-LangChain frameworks for the dynamic pipeline adapters.
# Run on a machine WITH network (the sandboxed session cannot install packages).
# Pin to the submodule commits analyzed in the paper where possible; otherwise install the
# nearest release and RECORD the exact version (like hookguard did for langchain-core 0.3.75).
#
#   LlamaIndex       4ff728f0e4813  (2025-09-06)  -> llama-index-core (+ mock LLM/embeddings)
#   Semantic Kernel  0ec81c8a14cee  (2025-09-05)  -> semantic-kernel (python)
#   AutoGPT          b97f097c9dbf9  (2025-09-05)  -> forge, from classic/ (not on PyPI; install from source)
#   CrewAI           1a96ed7b00193  (2025-09-05)  -> crewai
#
# Use a SEPARATE venv per framework if dependency trees conflict (CrewAI/litellm are heavy).
set -euo pipefail
PY="${PY:-python3.13}"
VENV="${VENV:-.venv-frameworks}"

$PY -m venv "$VENV"
# shellcheck disable=SC1091
source "$VENV/bin/activate"
python -m pip install -U pip

# --- LlamaIndex (needed: core + mock LLM/embedding live in core) ---
pip install "llama-index-core"            # then: pip index versions llama-index-core; pin to the 2025-09 line

# --- Semantic Kernel ---
pip install "semantic-kernel"             # record the resolved version

# --- CrewAI (pulls litellm + many deps; consider its own venv) ---
pip install "crewai"                      # record the resolved version

# --- AutoGPT forge: not a normal PyPI package at this pin; install from the pinned source ---
# git clone https://github.com/Significant-Gravitas/AutoGPT && cd AutoGPT && git checkout b97f097
# pip install -e classic/forge

pip freeze > "$VENV/versions.txt"
echo "Installed. Versions recorded in $VENV/versions.txt -- copy the four framework versions into"
echo "pipeline/results/REPRODUCTION.md and the paper's reproducibility note."
