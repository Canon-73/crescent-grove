#!/bin/bash
G="$(cd "$(dirname "$0")" && pwd)"
# garden: 起動し直した庭が写しを終えるのを待ち、入り直す（rejoin.sh）。Lua のエラーがあれば見せる
for i in $(seq 1 90); do
  if grep -q "=== Garden ===" "$G/garden.log" 2>/dev/null; then break; fi
  sleep 1
done
sleep 4
grep -n "rror\|\[garden\]" "$G/garden.log" | head -5
bash "$G/rejoin.sh"
