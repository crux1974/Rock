#!/bin/sh
# Сервіс rock-smooth: тримає ffmpeg для «рівних» каналів (/smooth/… рок-сервера), поки їх дивляться.
# Рок-сервер оновлює файл want при кожному запиті плеєра; якщо запитів немає 3 хв — ffmpeg зупиняється (щоб швидко повертатись на канал).
# ffmpeg нічого не перекодовує (-c copy), лише склеює кліпи в суцільний потік із рівним часом.
D=${SMOOTH_DIR:-/tmp/rocksmooth}
SRC=${SMOOTH_SRC:-http://127.0.0.1:10000/smooth/cat}
mkdir -p "$D"; chown 7778:7778 "$D" 2>/dev/null
# чи свіжий файл (оновлювався за останні ~3 хв); запасний варіант — find -mmin, якщо date -r немає
fresh() {
  T=$(date -r "$1" +%s 2>/dev/null)
  if [ -n "$T" ]; then [ $(( $(date +%s) - T )) -lt 180 ]; else [ -n "$(find "$1" -mmin -3 2>/dev/null)" ]; fi
}
while true; do
  for W in "$D"/*/want; do
    [ -f "$W" ] || continue
    C=$(dirname "$W"); N=$(basename "$C"); P="$C/ffmpeg.pid"
    if fresh "$W"; then
      if ! { [ -f "$P" ] && kill -0 "$(cat "$P")" 2>/dev/null; }; then
        rm -f "$C"/s*.ts "$C"/out.m3u8 "$C"/*.tmp
        nice -n 10 ffmpeg -nostdin -hide_banner -loglevel warning -f mpegts -i "$SRC/$N.ts" \
          -map 0 -c copy -f hls -hls_time 6 -hls_list_size 14 -start_number $(( $(date +%s) / 6 )) \
          -hls_flags delete_segments+omit_endlist+temp_file -hls_segment_filename "$C/s%d.ts" \
          "$C/out.m3u8" > "$C/log" 2>&1 &
        echo $! > "$P"
      fi
    elif [ -f "$P" ]; then
      kill "$(cat "$P")" 2>/dev/null; rm -f "$P" "$C"/s*.ts "$C"/out.m3u8
    fi
  done
  sleep 3
done
