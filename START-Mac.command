#!/bin/bash
# Double-click to start InsureClaim. Needs Docker Desktop.
cd "$(dirname "$0")" || exit 1
export PATH="$PATH:/usr/local/bin:/opt/homebrew/bin:/Applications/Docker.app/Contents/Resources/bin"
PORT=${PORT:-5050}
finish() { echo; read -r -p "Press Return to close this window."; exit "$1"; }

if ! command -v docker >/dev/null; then
  echo "Docker Desktop is not installed. Get it from https://www.docker.com/products/docker-desktop/ then double-click this file again."
  finish 1
fi
if ! docker info >/dev/null 2>&1; then
  echo "Starting Docker Desktop..."
  open -a Docker 2>/dev/null
  for _ in $(seq 1 60); do docker info >/dev/null 2>&1 && break; sleep 2; done
  docker info >/dev/null 2>&1 || { echo "Docker is not ready. Open Docker Desktop, finish its setup, then try again."; finish 1; }
fi

if command -v ollama >/dev/null; then
  curl -s http://127.0.0.1:11434 >/dev/null || { open -a Ollama 2>/dev/null; sleep 5; }
  ollama list 2>/dev/null | grep -q "llama3.2:3b" || { echo "Downloading the AI model (2 GB, first time only)..."; ollama pull llama3.2:3b; }
else
  echo "Ollama is not installed: everything works, but the Ask page shows policy clauses instead of written answers."
fi

echo "Starting InsureClaim. The first time takes several minutes; after that, seconds."
docker compose up -d --build || { echo "Could not start. Send a photo of this window to the team."; finish 1; }
for _ in $(seq 1 90); do
  if curl -fs -o /dev/null "http://127.0.0.1:$PORT/login"; then
    echo; echo "InsureClaim is ready: http://127.0.0.1:$PORT"
    open "http://127.0.0.1:$PORT"
    finish 0
  fi
  sleep 2
done
echo "It did not start in time. Last messages:"; docker compose logs --tail 20
finish 1
