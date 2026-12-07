#!/bin/sh
marker=/app/.restart-proc
touch "$marker"
pid=
trap 'kill "$pid" 2>/dev/null; wait "$pid"; exit 0' TERM INT
while true; do
  /app/.venv/bin/python main.py &
  pid=$!
  seen=$(stat -c %Y "$marker")
  while kill -0 "$pid" 2>/dev/null && [ "$(stat -c %Y "$marker")" = "$seen" ]; do
    sleep 1
  done
  if ! kill -0 "$pid" 2>/dev/null; then
    wait "$pid"
    exit $?
  fi
  kill "$pid"
  wait "$pid" 2>/dev/null
done
