#!/bin/bash
cd "$(dirname "$0")" || exit 1
mkdir -p logs

exec ./.venv/bin/python checkin.py "$@"
