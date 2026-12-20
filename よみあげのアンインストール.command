#!/bin/bash
# ダブルクリックで、よみおこしを取り除く（変換した結果を消すかは聞く）
exec /bin/bash "$(dirname "$0")/install.sh" --uninstall
