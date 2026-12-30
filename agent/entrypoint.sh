#!/bin/sh
set -eu
mkdir -p /home/agent/.trash
touch /home/agent/journal.md /home/agent/tool-log.jsonl
exec tail -f /dev/null
