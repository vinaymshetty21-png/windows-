#!/usr/bin/env bash
# macOS: double-click.  Linux: run ./"Start QC Interface.command"
cd "$(dirname "$0")"
PY=$(command -v python3 || command -v python)
if [ -z "$PY" ]; then
  echo "Python 3.9+ is not installed. Get it from https://www.python.org/downloads/"
  read -r -p "Press Enter to close..."; exit 1
fi
"$PY" launcher.py "$@"
status=$?
[ $status -ne 0 ] && read -r -p "Press Enter to close..."
exit $status
