#!/bin/sh
# Рок-сервер на GL.iNet Flint 2 (GL-MT6000). Плейлист удома: http://192.168.8.1:10000/playlist.m3u8
# За замовчуванням ходить у YouTube НАПРЯМУ (домашній інтернет): адреси Proton YouTube блокує («not a bot»).
# Через Proton (як TorrServer):  curl -fsSL …/router/setup.sh | VIA_VPN=1 sh
#
# Запуск на роутері (ssh root@192.168.8.1):
#   curl -fsSL https://raw.githubusercontent.com/crux1974/Rock/main/router/setup.sh | sh
# Повторний запуск безпечний: оновлює код і перезапускає сервер.

PORT=10000
RUID=7778          # окремий користувач для рок-сервера (TorrServer має 7777)
TABLE=78           # окрема таблиця маршрутів (TorrServer має 77)
VIA_VPN=${VIA_VPN:-0}
DIR=/etc/rock
RAW=https://raw.githubusercontent.com/crux1974/Rock/main/router
say() { echo; echo "== $*"; }
die() { echo "ПОМИЛКА: $*"; exit 1; }

say "1/7 Перевірка роутера"
[ "$(uname -m)" = "aarch64" ] || die "потрібен роутер arm64 (aarch64), а тут $(uname -m)"
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  # На GL.iNet Docker зберігає образи без стиснення (драйвер vfs) — кожен шар і контейнер
  # займає повну копію. Тому прибираємо все зайве ще до перевірки місця.
  echo "   драйвер зберігання Docker: $(docker info --format '{{.Driver}}' 2>/dev/null)"
  docker rm -f bgutil rock >/dev/null 2>&1
  docker container prune -f >/dev/null 2>&1
  docker image prune -f >/dev/null 2>&1
  docker builder prune -af >/dev/null 2>&1
fi
NEED=900
command -v docker >/dev/null 2>&1 && docker image inspect rock-server >/dev/null 2>&1 && NEED=150
FREE=$(df -m /overlay 2>/dev/null | awk 'NR==2 {print $4}')
echo "   вільно після прибирання: ${FREE:-?} МБ"
if [ -n "$FREE" ] && [ "$FREE" -lt "$NEED" ]; then
  echo "   Хто займає місце:"
  du -sh /opt/docker /etc/torrserver /etc/rock /overlay/upper/root 2>/dev/null | sed 's/^/     /'
  docker system df 2>/dev/null | sed 's/^/     /'
  die "замало місця (треба ~$NEED МБ)"
fi

say "2/7 Docker"
if ! command -v dockerd >/dev/null 2>&1; then
  opkg update >/dev/null 2>&1
  opkg install dockerd docker 2>&1 | tail -3
fi
command -v dockerd >/dev/null 2>&1 || die "не вдалося встановити Docker (opkg install dockerd docker)"
/etc/init.d/dockerd enable >/dev/null 2>&1
/etc/init.d/dockerd start >/dev/null 2>&1
for i in $(seq 1 30); do docker info >/dev/null 2>&1 && break; sleep 2; done
docker info >/dev/null 2>&1 || die "Docker не запустився"
echo "   $(docker --version)"

say "3/7 Окремий користувач і маршрути"
grep -q "^rocksrv:" /etc/passwd || echo "rocksrv:x:$RUID:$RUID:rock:$DIR:/bin/false" >> /etc/passwd
grep -q "^rocksrv:" /etc/group  || echo "rocksrv:x:$RUID:" >> /etc/group
mkdir -p $DIR/data $DIR/build
/etc/init.d/rock-vpnroute stop >/dev/null 2>&1   # старий сторож маршрутів, якщо був
if [ "$VIA_VPN" != "1" ]; then
  # Напряму: увесь трафік сервера — за основною таблицею маршрутів (домашній інтернет + локальна мережа).
  # Без цього GL.iNet відправляє відповіді телефону/ТВ у тунель VPN, і плеєр «вічно вантажить».
  for P in 110 111 112; do
    while ip rule del priority $P 2>/dev/null; do :; done
    while ip -6 rule del priority $P 2>/dev/null; do :; done
  done
  ip rule help 2>&1 | grep -q uidrange || { opkg update >/dev/null 2>&1; opkg install ip-full 2>&1 | tail -1; }
  ip rule help 2>&1 | grep -q uidrange || die "ip не підтримує uidrange (opkg install ip-full)"
  cat > $DIR/vpnroute.sh <<VPN
#!/bin/sh
while true; do
  ip rule show | grep -q "uidrange $RUID-$RUID lookup main" || ip rule add uidrange $RUID-$RUID lookup main priority 110
  ip -6 rule show | grep -q "uidrange $RUID-$RUID lookup main" || ip -6 rule add uidrange $RUID-$RUID lookup main priority 110
  sleep 20
done
VPN
  chmod +x $DIR/vpnroute.sh
  ip route flush table $TABLE 2>/dev/null
  ROUTE_MODE="НАПРЯМУ через домашній інтернет"
else
  if ! ip rule help 2>&1 | grep -q uidrange; then
    opkg update >/dev/null 2>&1; opkg install ip-full 2>&1 | tail -1
  fi
  ip rule help 2>&1 | grep -q uidrange || die "ip не підтримує uidrange (opkg install ip-full)"
  cat > $DIR/vpnroute.sh <<VPN
#!/bin/sh
while true; do
  WG=\$(ls /sys/class/net 2>/dev/null | grep -E '^wg' | head -1)
  ip rule show | grep -q "uidrange $RUID-$RUID lookup main suppress_prefixlength 0" || ip rule add uidrange $RUID-$RUID lookup main suppress_prefixlength 0 priority 110
  ip rule show | grep -q "uidrange $RUID-$RUID lookup $TABLE" || ip rule add uidrange $RUID-$RUID lookup $TABLE priority 111
  ip rule show | grep -q "uidrange $RUID-$RUID prohibit" || ip rule add uidrange $RUID-$RUID prohibit priority 112
  ip -6 rule show | grep -q "uidrange $RUID-$RUID prohibit" || ip -6 rule add uidrange $RUID-$RUID prohibit priority 110
  if [ -n "\$WG" ] && [ "\$(cat /sys/class/net/\$WG/operstate 2>/dev/null)" != "down" ]; then
    ip route show table $TABLE | grep -q "dev \$WG" || { ip route flush table $TABLE; ip route add default dev \$WG table $TABLE; }
  else
    ip route flush table $TABLE 2>/dev/null
  fi
  sleep 15
done
VPN
  chmod +x $DIR/vpnroute.sh
  WG=$(ls /sys/class/net 2>/dev/null | grep -E '^wg' | head -1)
  [ -n "$WG" ] && echo "   VPN-інтерфейс: $WG" || echo "   УВАГА: WireGuard (Proton) зараз не підключений — сервер чекатиме на VPN"
  ROUTE_MODE="лише через VPN"
fi
cat > /etc/init.d/rock-vpnroute <<SVC
#!/bin/sh /etc/rc.common
START=98
USE_PROCD=1
start_service() {
procd_open_instance
procd_set_param command $DIR/vpnroute.sh
procd_set_param respawn
procd_close_instance
}
SVC
chmod +x /etc/init.d/rock-vpnroute
/etc/init.d/rock-vpnroute enable
/etc/init.d/rock-vpnroute stop >/dev/null 2>&1; /etc/init.d/rock-vpnroute start
sleep 3
WG=$(ls /sys/class/net 2>/dev/null | grep -E '^wg' | head -1)
echo "   режим: $ROUTE_MODE"

say "4/7 Код сервера"
for f in Dockerfile entrypoint.sh rock_server.py smooth.sh; do
  curl -fsSL "$RAW/$f?$(date +%s)" -o "$DIR/build/$f" || die "не вдалося завантажити $f"
done
curl -fsSL "$RAW/check.sh?$(date +%s)" -o /usr/bin/rock-check && chmod +x /usr/bin/rock-check
[ -s $DIR/data/keys ] || { echo "# ключі для друзів, по одному в рядку" > $DIR/data/keys; cut -c1-8 /proc/sys/kernel/random/uuid >> $DIR/data/keys; }
chown -R $RUID:$RUID $DIR/data
echo "   готово"

# «Рівні» канали (/smooth/…): ffmpeg на роутері склеює кліпи Vevo в суцільний потік для LG
if ! command -v ffmpeg >/dev/null 2>&1; then
  opkg update >/dev/null 2>&1
  opkg install ffmpeg 2>&1 | tail -2
fi
if command -v ffmpeg >/dev/null 2>&1; then
  cp $DIR/build/smooth.sh $DIR/smooth.sh && chmod +x $DIR/smooth.sh
  cat > /etc/init.d/rock-smooth <<SVC
#!/bin/sh /etc/rc.common
START=97
USE_PROCD=1
start_service() {
procd_open_instance
procd_set_param command $DIR/smooth.sh
procd_set_param respawn
procd_close_instance
}
SVC
  chmod +x /etc/init.d/rock-smooth
  /etc/init.d/rock-smooth enable
  /etc/init.d/rock-smooth stop >/dev/null 2>&1; pkill -f "ffmpeg.*smooth" 2>/dev/null; /etc/init.d/rock-smooth start
  echo "   ffmpeg є, сервіс rock-smooth запущено"
else
  echo "   УВАГА: ffmpeg не встановився — «рівний» Vevo Rock працювати не буде"
fi
mkdir -p /tmp/rocksmooth && chown $RUID:$RUID /tmp/rocksmooth

say "5/7 Образ"
SUM=$(cat $DIR/build/Dockerfile $DIR/build/entrypoint.sh | md5sum | cut -c1-12)
# образ, зібраний до появи цієї перевірки, вважаємо актуальним (Dockerfile відтоді не мінявся)
docker image inspect rock-server >/dev/null 2>&1 && [ ! -f $DIR/image.sum ] && echo "$SUM" > $DIR/image.sum
if docker image inspect rock-server >/dev/null 2>&1 && [ "$(cat $DIR/image.sum 2>/dev/null)" = "$SUM" ]; then
  echo "   образ уже є, перезбирати не треба"
else
  docker image rm rock-server >/dev/null 2>&1
  docker build --network host -q -t rock-server $DIR/build >/dev/null || die "не вдалося зібрати образ"
  echo "$SUM" > $DIR/image.sum
  docker image prune -f >/dev/null 2>&1
  docker builder prune -af >/dev/null 2>&1
  echo "   образ rock-server зібрано"
fi

say "6/7 Запуск"
docker rm -f bgutil rock >/dev/null 2>&1
# Генератор PO-токенів: без нього YouTube швидко починає питати «not a bot» навіть з домашньої адреси.
# Вимкнути: POT=0 перед sh у команді встановлення.
if [ "${POT:-1}" = "1" ]; then
  docker run -d --name bgutil --restart always --network host --user $RUID:$RUID \
    --init brainicism/bgutil-ytdlp-pot-provider >/dev/null 2>&1 \
    || echo "   (генератор PO-токенів не запустився — працюю без нього)"
fi
docker run -d --name rock --restart always --memory 768m --network host --user $RUID:$RUID \
  -e PORT=$PORT -v $DIR/data:/data -v /tmp/rocksmooth:/smooth -v $DIR/build/rock_server.py:/app/rock_server.py:ro rock-server >/dev/null || die "сервер не запустився"
# щодня о 5:00 перезапуск — свіжий yt-dlp
grep -q "docker restart rock" /etc/crontabs/root 2>/dev/null || echo "0 5 * * * docker restart rock >/dev/null 2>&1" >> /etc/crontabs/root
/etc/init.d/cron restart >/dev/null 2>&1

say "7/7 Перевірка"
for i in $(seq 1 40); do curl -fs -m 5 "http://127.0.0.1:$PORT/" >/dev/null 2>&1 && break; sleep 3; done
if curl -fs -m 5 "http://127.0.0.1:$PORT/" >/dev/null 2>&1; then
  echo "   сервер відповідає ✔"
else
  echo "   сервер ще не відповідає. Журнал:"; docker logs --tail 20 rock 2>&1 | sed 's/^/   /'
fi
echo
echo "ГОТОВО. Плейлист удома:  http://192.168.8.1:$PORT/playlist.m3u8"
echo "Стан каналів:           http://192.168.8.1:$PORT/"
echo "Vevo Rock для LG:       http://192.168.8.1:$PORT/smooth/vevo-rock.m3u8"
echo "Ключ для друзів:        $(grep -v '^#' $DIR/data/keys | head -1)"
echo "Перевірка каналів:      rock-check"
echo "Вільно на роутері:      $(df -m /overlay | awk 'NR==2 {print $4}') МБ"
