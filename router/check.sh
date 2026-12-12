#!/bin/sh
# Перевірка рок-сервера на роутері (rock-check). Не смикає YouTube по всіх каналах — лише показує стан.
echo "== Контейнери"; docker ps -a --format '   {{.Names}}: {{.Status}}'
echo "== Перезапусків: $(docker inspect -f '{{.RestartCount}}, код {{.State.ExitCode}}, через нестачу пам.яті: {{.State.OOMKilled}}' rock 2>/dev/null)"
echo "== Пам'ять: $(docker stats --no-stream --format '{{.MemUsage}}' rock 2>/dev/null)   Вільно на роутері: $(df -m /overlay | awk 'NR==2 {print $4}') МБ"
echo "== IP сервера: $(docker exec rock python3 -c "import urllib.request as u;print(u.urlopen('https://api.ipify.org',timeout=15).read().decode())" 2>&1 | tail -1)"
echo "== Стан каналів"
curl -s -m 20 http://127.0.0.1:10000/ | tail -n +3 | cut -c1-110
echo "== Останні помилки"; docker logs --tail 60 rock 2>&1 | grep ПОМИЛКА | tail -3 | cut -c1-170
