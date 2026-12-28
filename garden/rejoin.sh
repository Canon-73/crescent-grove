#!/bin/bash
# garden_lab: 起動し直した庭に入り直して、札を session_jump.txt と session.txt に残す
S=$(curl -s -X POST "http://127.0.0.1:8280/join?name=snow" | "$(dirname "$0")/venv/Scripts/python.exe" -c "import sys,json;print(json.load(sys.stdin)['session'])")
echo "$S" > "$(dirname "$0")/session_jump.txt"
cp "$(dirname "$0")/session_jump.txt" "$(dirname "$0")/session.txt"
