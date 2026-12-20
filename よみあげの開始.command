#!/bin/bash
# ダブルクリックで、よみおこしを起動する（初回は準備から始める）
exec /bin/bash "$(dirname "$0")/install.sh" --start
