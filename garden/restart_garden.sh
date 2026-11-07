#!/bin/bash
# garden: 庭（8280）を起動し直す。庭は見張り役（タスク CrescentGrove_Garden）が動かしているので、見張り役に頼んで起動し直してもらう
# 試しのときは GARDEN_DEBUG=1 bash restart_garden.sh（確かめ用の行動 Debug* が通る）。付けなければ本番と同じ。
# 起動の印が出るまで待ってから戻る（裏で走らせなくてよい）。そのあと wait_garden.sh で入り直す
# 柚月の Crescent Grove（8080）には触らない
if [ "$GARDEN_DEBUG" = "1" ]; then MODE=debug; else MODE=; fi
G="$(cd "$(dirname "$0")" && pwd)"
PYTHONIOENCODING=utf-8 exec "$G/venv/Scripts/python.exe" "$G/garden_ctl.py" restart $MODE
