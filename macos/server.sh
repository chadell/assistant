#!/bin/bash
# Used by the Dock app. Starts the assistant unless it is already running, waits until
# it answers, and prints the new process id (0 if it was already running) and the URL.
cd "$(dirname "$0")/.." || exit 1
log="$HOME/Library/Logs/assistant.log"

if ! port=$(.venv/bin/python -c 'from assistant.config import load_config; print(load_config().port)' 2>"$log"); then
  echo "Could not read the settings. See $log" >&2
  exit 1
fi
url="http://127.0.0.1:$port"
ready() { curl -s --max-time 2 "$url/" | grep -q '· Assistant</title>'; }

if ready; then
  echo "0 $url"
  exit
fi
nohup .venv/bin/assistant >"$log" 2>&1 </dev/null &
pid=$!
for _ in {1..60}; do
  kill -0 "$pid" 2>/dev/null || break
  # Only count our own process: another program could hold the port.
  if [ "$(lsof -t -nP -iTCP:"$port" -sTCP:LISTEN)" = "$pid" ] && ready; then
    echo "$pid $url"
    exit
  fi
  sleep 0.25
done
kill "$pid" 2>/dev/null
echo "The assistant did not start. Is port $port in use? See $log" >&2
exit 1
