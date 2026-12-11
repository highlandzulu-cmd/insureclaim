#!/bin/bash
# One command: environment, database, language model, web server.
cd "$(dirname "$0")" || exit 1
PYTHON=$(command -v python3.13 || command -v python3.12 || command -v python3)
if ! .venv/bin/python -c "import flask, psycopg, sentence_transformers, pytesseract, pypdf" 2>/dev/null; then
  echo "Setting up the Python environment (first run only)…"
  rm -rf .venv && "$PYTHON" -m venv .venv && .venv/bin/python -m pip install -q -r requirements.txt || exit 1
fi
.venv/bin/python manage.py ensure || exit 1
if command -v ollama >/dev/null && ! curl -s http://127.0.0.1:11434 >/dev/null; then
  nohup ollama serve >ollama.log 2>&1 &
fi
# load the language model now so the first question is not slow
( sleep 3; curl -s http://127.0.0.1:11434/api/generate -d '{"model":"llama3.2:3b","keep_alive":"30m"}' >/dev/null 2>&1 ) &
echo "InsureClaim is at http://127.0.0.1:5050   (Ctrl+C to stop)"
IC_WARM=1 exec .venv/bin/python -m flask --app app run --port 5050
