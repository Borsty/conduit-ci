#!/bin/sh
# Role of the conduit-ci image: "agent"/"provision" → SDK, absolute paths, sh and python as given, the rest → server.py.
case "$1" in
  agent|provision) exec python -m conduit "$@" ;;
  sh|python|python3|/*) exec "$@" ;;
  *) exec python /app/server.py "$@" ;;
esac
