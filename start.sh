#!/usr/bin/env bash
set -e

if [ ! -f .env ]; then
  echo "[!] .env file not found. Copy .env.example to .env and fill BOT_TOKEN & OWNER_ID."
  exit 1
fi

python3 -m bot
