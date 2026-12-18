#!/bin/sh
# Starts Spark. On first run it creates .env with a random Typesense API key, so there is nothing to set up by hand.
# Re-running is safe: a valid existing key is kept; an invalid one (e.g. containing "$") is replaced.
set -eu
cd "$(dirname "$0")"

valid_key() { printf '%s' "$1" | grep -Eq '^[A-Za-z0-9]{32,}$'; }

current=""
if [ -f .env ]; then
  current=$(grep -E '^TYPESENSE_API_KEY=' .env | tail -n 1 | cut -d= -f2- || true)
  current=$(printf '%s' "$current" | sed -e "s/^['\"]//" -e "s/['\"]\$//" -e 's/\r$//')
fi

if ! valid_key "$current"; then
  if command -v openssl >/dev/null 2>&1; then
    key=$(openssl rand -hex 32)
  else
    key=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
  fi
  touch .env
  grep -v '^TYPESENSE_API_KEY=' .env > .env.tmp || true
  printf 'TYPESENSE_API_KEY=%s\n' "$key" >> .env.tmp
  mv .env.tmp .env
  chmod 600 .env
  echo "[spark] generated a Typesense API key in .env"
fi

exec docker compose up -d --build "$@"
