#!/bin/bash
# Restart the AODA Shield backend.
cd "$(dirname "$0")" || exit 1
./stop.sh
./start.sh
