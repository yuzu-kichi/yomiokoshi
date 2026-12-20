#!/bin/bash
# ダブルクリックで、よみおこしを止める（変換した結果は残る）
exec /bin/bash "$(dirname "$0")/install.sh" --stop
