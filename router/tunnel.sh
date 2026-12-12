#!/bin/sh
# Роутер: тунель до сервера kaganets, щоб друзі дивилися рок-плейлист.
# Перший раз: curl -sL best.vital-shevchuk.workers.dev/t | sh -s <код з сервера>
# Повторно (без коду) — лише перезапуск тунелю.
CODE=$(printf '%s' "$1" | tr -cd '0-9')
SRV=92.5.178.165
DOM=kaganets.pp.ua
RPORT=9130
D=/etc/rock/tunnel
KEY=$D/id
echo "rock-tunnel $(date)"
pidof dockerd >/dev/null && docker ps --format '{{.Names}}' | grep -qx rock || echo "УВАГА: рок-сервер не запущено — спершу curl -sL best.vital-shevchuk.workers.dev/r | sh"
mkdir -p $D/.ssh

echo "1) ключ роутера"
if [ ! -s $KEY ]; then
  dropbearkey -t ed25519 -f $KEY >/dev/null 2>&1 || dropbearkey -t rsa -s 2048 -f $KEY >/dev/null 2>&1
fi
PUB=$(dropbearkey -y -f $KEY 2>/dev/null | grep -E '^(ssh-|ecdsa-)' | awk '{print $1" "$2" rock@flint"}')
[ -n "$PUB" ] || { echo "ПОМИЛКА: не вдалося створити ключ"; exit 1; }
echo "   ок"

if [ -n "$CODE" ]; then
  echo "2) спарювання з сервером"
  HK=$(curl -fsS -m 20 --resolve $DOM:443:$SRV --data-urlencode "c=$CODE" --data-urlencode "k=$PUB" https://$DOM/rock-pair) \
    || { echo "ПОМИЛКА: код неправильний або застарів — запустіть команду на сервері ще раз"; exit 1; }
  case "$HK" in ssh-*|ecdsa-*) echo "$SRV $HK" > $D/.ssh/known_hosts ;; *) echo "ПОМИЛКА: дивна відповідь сервера"; exit 1 ;; esac
  echo "   ок"
fi
[ -s $D/.ssh/known_hosts ] || { echo "ПОМИЛКА: потрібен код з сервера (див. інструкцію)"; exit 1; }
chown -R 7778:7778 $D; chmod 700 $D $D/.ssh; chmod 600 $KEY $D/.ssh/known_hosts

echo "3) служба тунелю"
cat > /etc/init.d/rock-tunnel <<INIT
#!/bin/sh /etc/rc.common
START=99
USE_PROCD=1
start_service() {
	procd_open_instance
	procd_set_param command /usr/bin/dbclient -N -T -K 30 -i $KEY -R 127.0.0.1:$RPORT:127.0.0.1:10000 rocktun@$SRV
	procd_set_param env HOME=$D
	procd_set_param user rocksrv
	procd_set_param respawn 3600 15 0
	procd_set_param stderr 1
	procd_close_instance
}
INIT
chmod +x /etc/init.d/rock-tunnel
/etc/init.d/rock-tunnel enable
/etc/init.d/rock-tunnel stop 2>/dev/null; /etc/init.d/rock-tunnel start

# сторож: якщо сервер не бачить тунелю (502) — перезапуск
cat > $D/watch.sh <<W
#!/bin/sh
c=\$(curl -s -o /dev/null -m 15 -w '%{http_code}' --resolve $DOM:443:$SRV https://$DOM/rock/)
case "\$c" in 403|200) ;; *) logger -t rock-tunnel "сервер відповів \$c — перезапуск"; /etc/init.d/rock-tunnel restart ;; esac
W
chmod +x $D/watch.sh
( crontab -l 2>/dev/null | grep -v 'rock/tunnel/watch.sh'; echo "*/5 * * * * $D/watch.sh" ) | crontab -
echo "   ок"

echo "4) перевірка"
sleep 6
c=$(curl -s -o /dev/null -m 15 -w '%{http_code}' --resolve $DOM:443:$SRV https://$DOM/rock/)
K=$(grep -v '^#' /etc/rock/data/keys 2>/dev/null | head -1)
if [ "$c" = 403 ] || [ "$c" = 200 ]; then
  echo "   ТУНЕЛЬ ПРАЦЮЄ"
  echo ""
  echo "   Посилання для друзів:"
  echo "   https://$DOM/rock/playlist.m3u8?key=$K"
else
  echo "   тунель не піднявся (відповідь $c). Журнал:"
  logread | grep -iE 'dbclient|rock-tunnel' | tail -8
fi
