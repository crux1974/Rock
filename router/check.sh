#!/bin/sh
# Перевірка рок-сервера на роутері: curl -fsSL https://raw.githubusercontent.com/crux1974/Rock/main/router/check.sh | sh
echo "== Контейнери"; docker ps -a --format '   {{.Names}}: {{.Status}}'
echo "== Перезапусків: $(docker inspect -f '{{.RestartCount}}, код {{.State.ExitCode}}, через нестачу пам.яті: {{.State.OOMKilled}}' rock 2>/dev/null)"
echo "== Пам'ять: $(docker stats --no-stream --format '{{.MemUsage}}' rock 2>/dev/null)"
echo "== IP сервера: $(docker exec rock python3 -c "import urllib.request as u;print(u.urlopen('https://api.ipify.org',timeout=15).read().decode())" 2>&1 | tail -1)"
echo "== Канали (200 = працює, 502 = YouTube не віддав)"
for c in $(curl -s http://127.0.0.1:10000/playlist.m3u8 | grep -o '/live/[^.]*' | cut -d/ -f3); do
  printf "   %-46s %s\n" "$c" "$(curl -s -o /dev/null -m 90 -w '%{http_code}' http://127.0.0.1:10000/live/$c.m3u8)"
done
echo "== Останні помилки"; docker logs --tail 40 rock 2>&1 | grep ПОМИЛКА | tail -4 | cut -c1-170
