#!/bin/sh
# Свіжий yt-dlp при кожному старті (у /data/pyuser — він має перевагу над вбудованим)
mkdir -p "$HOME" "$PYTHONUSERBASE"
pip install --user --no-cache-dir -q -U "yt-dlp[default]" bgutil-ytdlp-pot-provider 2>&1 | tail -1 \
  || echo "не вдалося оновити yt-dlp — працюю з вбудованим"
exec python /app/rock_server.py
