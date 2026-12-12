#!/bin/sh
# Сервер Oracle (kaganets.pp.ua): приймає тунель від домашнього роутера,
# щоб друзі дивилися рок-плейлист за адресою https://kaganets.pp.ua/rock/playlist.m3u8?key=…
# Відео з YouTube качає роутер (домашня адреса), сервер лише передає байти.
# Запуск: curl -sL best.vital-shevchuk.workers.dev/o | sudo sh
PORT=9130   # сюди роутер прокидає свій :10000 (лише 127.0.0.1)
PAIR=9131   # тимчасове спарювання з роутером
SNIP=/etc/caddy/polish.caddy
[ "$(id -u)" = 0 ] || { echo "Запустіть через sudo"; exit 1; }

echo "1) користувач rocktun (без входу, тільки тунель)"
id rocktun >/dev/null 2>&1 || useradd -r -m -d /home/rocktun -s /usr/sbin/nologin rocktun
install -d -m 700 -o rocktun -g rocktun /home/rocktun/.ssh
touch /home/rocktun/.ssh/authorized_keys
chown rocktun:rocktun /home/rocktun/.ssh/authorized_keys; chmod 600 /home/rocktun/.ssh/authorized_keys
if grep -qiE '^[[:space:]]*AllowUsers' /etc/ssh/sshd_config /etc/ssh/sshd_config.d/*.conf 2>/dev/null; then
  echo "   УВАГА: у налаштуваннях ssh є AllowUsers — додайте туди rocktun"
fi

echo "2) ssh: обрив тунелю помічається за ~1,5 хв"
F=/etc/ssh/sshd_config.d/10-rock.conf
if grep -qE '^[[:space:]]*Include[[:space:]]+/etc/ssh/sshd_config.d' /etc/ssh/sshd_config && [ ! -f $F ]; then
  printf 'ClientAliveInterval 30\nClientAliveCountMax 3\n' > $F
  if sshd -t 2>/dev/null; then systemctl reload ssh 2>/dev/null || systemctl reload sshd; echo "   ок"; else rm -f $F; echo "   пропущено"; fi
else
  echo "   ок"
fi

echo "3) Caddy: /rock/ → роутер"
touch "$SNIP"
if ! grep -q 'rock-pair' "$SNIP"; then
  cp "$SNIP" "$SNIP.bak-rock"
  cat >> "$SNIP" <<CADDY
handle_path /rock/* {
	reverse_proxy 127.0.0.1:$PORT {
		header_up X-Forwarded-Prefix /rock
		header_up X-Rock-Remote 1
		flush_interval -1
	}
}
handle /rock-pair {
	reverse_proxy 127.0.0.1:$PAIR
}
CADDY
  if caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1; then
    systemctl reload caddy && echo "   ок"
  else
    echo "   ПОМИЛКА в конфігурації Caddy — повертаю як було"; cp "$SNIP.bak-rock" "$SNIP"; exit 1
  fi
else
  echo "   вже є"
fi
grep -q "import $SNIP" /etc/caddy/Caddyfile || echo "   УВАГА: $SNIP не підключено в Caddyfile"

echo "4) код для роутера (діє 15 хв)"
cat > /opt/rock-pair.py <<'PY'
import re, sys, urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
CODE, PORT, LPORT = sys.argv[1], int(sys.argv[2]), sys.argv[3]
AK = "/home/rocktun/.ssh/authorized_keys"
state = {"bad": 0, "done": False}
class H(BaseHTTPRequestHandler):
    def reply(self, code, text):
        b = text.encode(); self.send_response(code)
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_POST(self):
        n = min(int(self.headers.get("Content-Length") or 0), 8192)
        q = urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8", "replace"))
        if q.get("c", [""])[0] != CODE:
            state["bad"] += 1; state["done"] = state["bad"] >= 5
            return self.reply(403, "bad code\n")
        k = q.get("k", [""])[0].strip()
        if not re.fullmatch(r"(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp\d+) [A-Za-z0-9+/=]+( [\w@.:-]+)?", k):
            return self.reply(400, "bad key\n")
        with open(AK, "w") as f:
            f.write(f'restrict,port-forwarding,permitlisten="127.0.0.1:{LPORT}",permitopen="127.0.0.1:9",command="/bin/false" {k}\n')
        hk = " ".join(open("/etc/ssh/ssh_host_ed25519_key.pub").read().split()[:2])
        state["done"] = True
        self.reply(200, hk + "\n")
    def log_message(self, *a): pass
s = HTTPServer(("127.0.0.1", PORT), H)
while not state["done"]:
    s.handle_request()
PY
CODE=$(tr -dc 0-9 </dev/urandom | head -c 6)
systemctl stop rock-pair 2>/dev/null; systemctl reset-failed rock-pair 2>/dev/null
systemd-run --quiet --unit rock-pair --property=RuntimeMaxSec=900 /usr/bin/python3 /opt/rock-pair.py "$CODE" $PAIR $PORT
echo ""
echo "   КОД: $CODE"
echo ""
echo "   Тепер на роутері наберіть:"
echo "   curl -sL best.vital-shevchuk.workers.dev/t | sh -s $CODE"
