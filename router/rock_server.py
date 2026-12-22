"""Рок-сервер для роутера (GL.iNet Flint 2): YouTube Live → M3U8 з ретрансляцією.

Посилання YouTube прив'язані до IP, з якого їх отримали. Тому сервер не лише отримує
посилання, а й сам качає відео і віддає його плеєру — отримання і відтворення йдуть з
однієї адреси (Proton на роутері), і грають усі канали, хоч удома, хоч у друзів.

  GET /playlist.m3u8[?key=…]   плейлист (канали з channels.txt репозиторію Rock)
  GET /live/<канал>.m3u8       найвища якість каналу (посилання переписані на /hls)
  GET /hls?u=…                 ретрансляція плейлистів і відрізків відео
  GET /smooth/<канал>.m3u8     «рівний» канал: роутер зшиває потік у суцільний (ffmpeg на роутері,
                               сервіс rock-smooth) — для LG, який зависає на стиках кліпів Vevo
  GET /                        стан каналів

Доступ: з домашньої мережі (192.168.x.x, 10.x, 127.x) — без ключа; ззовні — лише з ?key=
(ключі — у файлі /data/keys, по одному в рядку).
"""
import base64
import ipaddress
import concurrent.futures
import os
import re
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests
import yt_dlp

PORT = int(os.environ.get("PORT", "10000"))
DATA = os.environ.get("DATA_DIR", "/data")
CHANNELS_URL = os.environ.get(
    "CHANNELS_URL", "https://raw.githubusercontent.com/crux1974/Rock/main/channels.txt")
KEYS_FILE = os.path.join(DATA, "keys")
REFRESH_MARGIN = 15 * 60
FAIL_RETRY = 300  # після відмови YouTube не смикаємо його частіше, ніж раз на 5 хв
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
ALLOWED_HOSTS = ("googlevideo.com", "youtube.com", "ytimg.com", "google.com")

# Одна спільна сесія для всіх завантажень (не створюємо важкий YoutubeDL на кожен відрізок —
# саме це з'їдало пам'ять роутера)
HTTP = requests.Session()
HTTP.headers["User-Agent"] = UA
HTTP.mount("https://", requests.adapters.HTTPAdapter(pool_connections=8, pool_maxsize=16))
_cache, _fail, _locks = {}, {}, {}
_guard = threading.Lock()
_channels = {"t": 0, "list": []}

# «Рівні» канали: джерело береться через воркер Cloudflare (там канал відкривається з адреси США),
# а ffmpeg на роутері (поза контейнером) робить із нього суцільний потік без стиків між кліпами.
# Обмін з ffmpeg — через папку /smooth (на роутері /tmp/rocksmooth, у пам'яті, а не на флеші).
SMOOTH_DIR = os.environ.get("SMOOTH_DIR", "/smooth")
WORKER = "https://best.vital-shevchuk.workers.dev"
SMOOTH_LOG = []  # останні запити плеєра до «рівних» каналів — для перевірки (/smooth/log)
SMOOTH_STATE = {}  # канал → {"r": останній відданий плеєру шматочок, "t": коли}
SMOOTH = {
    "vevo-rock": WORKER + "/best?u=https%3A%2F%2Fjmp2.uk%2Fstvp-USBD3000145P&f=.m3u8",
}


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


# ---------- канали ----------
def slug(text):
    return re.sub(r"[^a-zA-Z0-9]+", "_", text).strip("_").lower() or "channel"


def parse_channels(text):
    out, seen = [], set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) == 1:
            url = parts[0]
            m = re.search(r"@([^/]+)", url)
            name, group = (m.group(1) if m else url), ""
        else:
            name, url = parts[0], parts[1]
            group = parts[2] if len(parts) > 2 else ""
        if not re.search(r"(youtube\.com|youtu\.be)/", url):
            continue
        key, n = slug(name), 2
        while key in seen:
            key, n = f"{slug(name)}_{n}", n + 1
        seen.add(key)
        out.append({"key": key, "name": name, "url": url, "group": group})
    return out


def channels():
    """Канали з репозиторію (оновлюються раз на 10 хв); локальна копія — якщо GitHub недоступний."""
    local = os.path.join(DATA, "channels.txt")
    if time.time() - _channels["t"] > 600:
        text = None
        try:
            r = HTTP.get(CHANNELS_URL, timeout=20)
            r.raise_for_status()
            text = r.text
            with open(local, "w", encoding="utf-8") as f:
                f.write(text)
        except Exception as e:  # noqa: BLE001
            log("channels.txt з GitHub недоступний:", e)
            if os.path.exists(local):
                text = open(local, encoding="utf-8").read()
        if text is not None:
            _channels["list"] = parse_channels(text)
            _channels["t"] = time.time()
    return _channels["list"]


# ---------- YouTube ----------
def _ydl_opts(clients=None):
    o = {"quiet": True, "no_warnings": True, "noplaylist": True, "socket_timeout": 30,
         "cachedir": os.path.join(DATA, "cache")}
    cookies = os.path.join(DATA, "cookies.txt")
    if os.path.isfile(cookies) and os.path.getsize(cookies) > 0:
        o["cookiefile"] = cookies
    if clients:
        o["extractor_args"] = {"youtube": {"player_client": clients}}
    return o


def _extract(url, clients=None):
    with yt_dlp.YoutubeDL(_ydl_opts(clients)) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info.get("is_live"):
        raise RuntimeError(f"зараз не в ефірі ({info.get('live_status')})")
    master = info.get("manifest_url") or next(
        (f["manifest_url"] for f in reversed(info.get("formats") or []) if f.get("manifest_url")), None)
    if not master:
        raise RuntimeError("немає HLS-посилання")
    m = re.search(r"expire[=/](\d+)", master)
    return master, int(m.group(1)) if m else int(time.time()) + 3600


LINKS_FILE = os.path.join(DATA, "links.json")


def save_links():
    """Посилання живуть ~6 год — зберігаємо, щоб після перезапуску не питати YouTube знову."""
    try:
        import json
        with open(LINKS_FILE + ".tmp", "w") as f:
            json.dump({k: v for k, v in _cache.items() if v[1] > time.time()}, f)
        os.replace(LINKS_FILE + ".tmp", LINKS_FILE)
    except Exception as e:  # noqa: BLE001
        log("не вдалося зберегти посилання:", e)


def load_links():
    try:
        import json
        for k, (u, e) in json.load(open(LINKS_FILE)).items():
            if e > time.time():
                _cache[k] = (u, e)
        log(f"завантажено збережених посилань: {len(_cache)}")
    except FileNotFoundError:
        pass
    except Exception as e:  # noqa: BLE001
        log("не вдалося прочитати збережені посилання:", e)


def resolve(ch):
    key = ch["key"]
    with _guard:
        lock = _locks.setdefault(key, threading.Lock())
    with lock:
        now = time.time()
        url, exp = _cache.get(key, (None, 0))
        if url and exp - now > REFRESH_MARGIN:
            return url
        ts, err = _fail.get(key, (0, None))
        if err and now - ts < FAIL_RETRY:
            if url and exp > now:
                return url
            raise RuntimeError(err)
        last = None
        for clients in (None, ["tv", "web_safari"], ["web_embedded", "mweb"]):
            try:
                url, exp = _extract(ch["url"], clients)
                _cache[key] = (url, exp)
                _fail.pop(key, None)
                save_links()
                log(f"[{key}] посилання оновлено, діє {int((exp - now) / 60)} хв")
                return url
            except Exception as e:  # noqa: BLE001
                last = str(e).replace("\n", " ")
                if "не в ефірі" in last:
                    break
        _fail[key] = (now, last)
        log(f"[{key}] ПОМИЛКА: {last}")
        raise RuntimeError(last)


# ---------- HLS ----------
_ATTR = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')


def attrs(line):
    return {k: v.strip('"') for k, v in _ATTR.findall(line.split(":", 1)[1])}


def enc(u):
    return base64.urlsafe_b64encode(u.encode()).decode().rstrip("=")


def dec(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)).decode()


def host_ok(u):
    h = (urllib.parse.urlparse(u).hostname or "").lower()
    return any(h == d or h.endswith("." + d) for d in ALLOWED_HOSTS)


def rewrite(text, base, prefix):
    """Робить усі посилання абсолютними й веде їх через /hls цього сервера."""
    def wrap(u):
        return prefix + enc(urllib.parse.urljoin(base, u.strip()))
    out = []
    for line in text.splitlines():
        if not line:
            out.append(line)
        elif line.startswith("#"):
            out.append(re.sub(r'URI="([^"]+)"', lambda m: f'URI="{wrap(m.group(1))}"', line))
        else:
            out.append(wrap(line))
    return "\n".join(out) + "\n"


def best_only(text):
    """Залишає в master-плейлисті тільки найвищу якість і її звук (без субтитрів)."""
    lines = text.splitlines()
    header, media, variants = [], [], []
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("#EXT-X-STREAM-INF:") and i + 1 < len(lines):
            variants.append((line, lines[i + 1]))
            i += 2
            continue
        if line.startswith("#EXT-X-MEDIA:"):
            media.append(line)
        elif re.match(r"#(EXTM3U|EXT-X-VERSION|EXT-X-INDEPENDENT-SEGMENTS)", line):
            header.append(line)
        i += 1
    if not variants:
        return text

    def score(v):
        a = attrs(v[0])
        h = int(a.get("RESOLUTION", "0x0").split("x")[-1] or 0)
        return h, float(a.get("FRAME-RATE", 0) or 0), int(a.get("BANDWIDTH", 0) or 0)

    inf, uri = max(variants, key=score)
    audio = attrs(inf).get("AUDIO")
    keep = [m for m in media if audio and attrs(m).get("TYPE") == "AUDIO" and attrs(m).get("GROUP-ID") == audio]
    inf = re.sub(r',SUBTITLES="[^"]*"', "", inf)
    return "\n".join((header or ["#EXTM3U"]) + keep + [inf, uri]) + "\n"


# ---------- доступ ----------
def keys():
    try:
        return {l.strip() for l in open(KEYS_FILE, encoding="utf-8") if l.strip() and not l.startswith("#")}
    except FileNotFoundError:
        return set()


def is_local(ip):
    try:
        a = ipaddress.ip_address(ip)
        return a.is_private or a.is_loopback
    except ValueError:
        return False


# ---------- «Рівні» канали без ffmpeg: самі зшиваємо час у шматочках MPEG-TS ----------
# На стиках кліпів Vevo час (PTS/DTS/PCR) починається спочатку. Ми зсуваємо час кожного шматочка
# так, щоб він ішов рівно за попереднім — однаковим зсувом для відео й звуку (синхрон не пливе).
TS_WRAP = 1 << 33


def _pes_times(pkt):
    """(pts, dts) з початку PES у пакеті TS, або None."""
    if not pkt[1] & 0x40:
        return None
    afc = (pkt[3] >> 4) & 3
    i = 4
    if afc & 2:
        i += 1 + pkt[4]
    if not afc & 1 or i + 14 > 188 or pkt[i:i + 3] != b"\x00\x00\x01":
        return None
    flags = pkt[i + 7] >> 6
    if not flags & 2:
        return None
    rd = lambda j: (((pkt[j] >> 1) & 7) << 30) | (pkt[j + 1] << 22) | ((pkt[j + 2] >> 1) << 15) | (pkt[j + 3] << 7) | (pkt[j + 4] >> 1)
    pts = rd(i + 9)
    dts = rd(i + 14) if flags == 3 else pts
    return pts, dts


def ts_first_dts(data):
    best = None
    for k in range(0, len(data) - 187, 188):
        t = _pes_times(data[k:k + 188])
        if t:
            best = t[1] if best is None else min(best, t[1])
            if k > 188 * 3000:
                break
    return best


def ts_end(data, first):
    """Кінець шматочка: найпізніший PTS (відносно first, з урахуванням переходу через 2^33) + кадр."""
    end = 0
    for k in range(0, len(data) - 187, 188):
        if data[k + 1] & 0x40:
            t = _pes_times(data[k:k + 188])
            if t:
                end = max(end, (t[0] - first) % TS_WRAP if (t[0] - first) % TS_WRAP < TS_WRAP // 2 else 0)
    return (first + end + 3003) % TS_WRAP


def ts_shift(data, off):
    """Зсунути PTS/DTS/PCR усіх пакетів на off (у 90 кГц)."""
    b = bytearray(data)
    off %= TS_WRAP
    def wr(j, v, mark):
        v = (v + off) % TS_WRAP
        b[j] = (mark << 4) | (((v >> 30) & 7) << 1) | 1
        b[j + 1] = (v >> 22) & 0xFF
        b[j + 2] = (((v >> 15) & 0x7F) << 1) | 1
        b[j + 3] = (v >> 7) & 0xFF
        b[j + 4] = ((v & 0x7F) << 1) | 1
    for k in range(0, len(b) - 187, 188):
        if b[k] != 0x47:
            continue
        afc = (b[k + 3] >> 4) & 3
        i = k + 4
        if afc & 2:
            alen = b[k + 4]
            if alen and b[k + 5] & 0x10 and alen >= 7:  # PCR
                j = k + 6
                base = (b[j] << 25) | (b[j + 1] << 17) | (b[j + 2] << 9) | (b[j + 3] << 1) | (b[j + 4] >> 7)
                base = (base + off) % TS_WRAP
                b[j] = (base >> 25) & 0xFF; b[j + 1] = (base >> 17) & 0xFF
                b[j + 2] = (base >> 9) & 0xFF; b[j + 3] = (base >> 1) & 0xFF
                b[j + 4] = ((base & 1) << 7) | (b[j + 4] & 0x7F)
            i += 1 + alen
        if not (b[k + 1] & 0x40) or not afc & 1 or i + 14 > k + 188 or b[i:i + 3] != b"\x00\x00\x01":
            continue
        flags = b[i + 7] >> 6
        rd = lambda j: (((b[j] >> 1) & 7) << 30) | (b[j + 1] << 22) | ((b[j + 2] >> 1) << 15) | (b[j + 3] << 7) | (b[j + 4] >> 1)
        if flags & 2:
            wr(i + 9, rd(i + 9), 3 if flags == 3 else 2)
        if flags == 3:
            wr(i + 14, rd(i + 14), 1)
    return bytes(b)


class Smoother:
    """Тримає канал, поки його дивляться: бере шматочки (через воркер, з адреси США), впізнає їх
    за вмістом (номери в різних сесіях Samsung зсунуті), вирівнює час і складає в пам'ять."""

    def __init__(self, name, src):
        self.name, self.src = name, src
        self.segs = []          # [(номер, тривалість, байти)]
        self.want = time.time()
        self.lock = threading.Lock()
        self.num = int(time.time() // 6)
        self.thread = None

    def touch(self):
        self.want = time.time()
        # телевізор шле кілька запитів одночасно — без замка запускалося два потоки, і шматочки
        # дублювалися (звук накладався, відео смикалось)
        with SMOOTH_START:
            if not self.thread or not self.thread.is_alive():
                self.thread = threading.Thread(target=self.run, daemon=True)
                self.thread.start()

    @staticmethod
    def key(u):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(u).query).get("u")
        p = urllib.parse.urlparse(q[0] if q else u).path
        p = p.split("/seg/", 1)[1] if "/seg/" in p else p
        return re.sub(r"_\d+kbps", "", p)  # той самий шматок в іншій якості — той самий шматок

    def run(self):
        log(f"smooth {self.name}: старт")
        last, sent, nxt, off = None, [], None, 0
        with self.lock:
            self.segs = []
        while time.time() - self.want < 90:
            try:
                r = HTTP.get(self.src, timeout=20)
                r.raise_for_status()
                items, dur = [], 6.0
                for l in r.text.splitlines():
                    if l.startswith("#EXTINF:"):
                        dur = float(l[8:].split(",")[0] or 6)
                    elif l.strip() and not l.startswith("#"):
                        u = urllib.parse.urljoin(r.url, l.strip())
                        items.append((self.key(u), u, dur))
            except Exception as e:  # noqa: BLE001
                log("smooth: плейлист", e)
                time.sleep(3)
                continue
            keys = [x[0] for x in items]
            if last is None:
                todo = items[-4:]
            elif last in keys:
                todo = items[keys.index(last) + 1:]
            else:
                todo = items[-3:]
            todo = [x for x in todo if x[0] not in sent]
            if not todo:
                time.sleep(2)
                continue
            for k, u, dur in todo:
                try:
                    data = HTTP.get(u, timeout=30).content
                except Exception as e:  # noqa: BLE001
                    log("smooth: шматочок", e)
                    continue
                last = k
                sent = (sent + [k])[-60:]
                first = ts_first_dts(data)
                if first is None:
                    continue
                if nxt is not None:
                    d = ((first + off - nxt + TS_WRAP // 2) % TS_WRAP) - TS_WRAP // 2
                    if abs(d) > 90000:  # стик кліпів (стрибок понад 1 с) — новий зсув
                        off = nxt - first
                # наступний шматочок має початися там, де реально закінчився цей (звук і відео),
                # а не за тривалістю з плейлиста — інакше на стику кліпів звук накладається
                nxt = (ts_end(data, first) + off) % TS_WRAP
                data = ts_shift(data, off) if off % TS_WRAP else data
                with self.lock:
                    self.num += 1
                    self.segs = (self.segs + [(self.num, dur, data)])[-14:]
        log(f"smooth {self.name}: стоп (не дивляться)")
        with self.lock:
            self.segs = []


SMOOTHERS = {}
SMOOTH_START = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code, body, ctype="text/plain; charset=utf-8"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        if self.command != "HEAD":
            t0 = time.time()
            self.wfile.write(data)
            if "/smooth/" in self.path and "/smooth/cat" not in self.path:
                SMOOTH_LOG.append(f"{time.strftime('%H:%M:%S')} {self.client_address[0]} {code} "
                                  f"{self.path.split('?')[0].rsplit('/', 1)[-1]} {len(data) // 1024}KB "
                                  f"віддав за {time.time() - t0:.1f}с")
                del SMOOTH_LOG[:-60]

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        p = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(p.query)
        key = (q.get("key") or [""])[0]
        path = p.path
        # Ключ можна вказати і в самій адресі: /<ключ>/playlist.m3u — для сайтів, що не люблять «?key=»
        pk = ""
        m = re.fullmatch(r"/([0-9a-f]{6,32})(/.*)", path)
        if m and m.group(1) in keys():
            key, pk, path = m.group(1), "/" + m.group(1), m.group(2)
        client = self.client_address[0]
        loop = ipaddress.ip_address(client).is_loopback
        # запити через тунель з kaganets приходять з 127.0.0.1 і з позначкою X-Rock-Remote — для них ключ обов'язковий
        remote = loop and bool(self.headers.get("X-Rock-Remote"))
        fwd = self.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
        if fwd and loop:  # довіряємо лише проксі на самому роутері
            client = fwd
        if (remote or not is_local(client)) and key not in keys():
            return self._send(403, "Forbidden\n")
        ks = f"&key={urllib.parse.quote(key)}" if key and not pk else ""
        host = self.headers.get("Host", f"192.168.8.1:{PORT}")
        scheme = self.headers.get("X-Forwarded-Proto", "http") if loop else "http"
        prefix = self.headers.get("X-Forwarded-Prefix", "") if loop else ""
        if not re.fullmatch(r"(/[\w-]+)?", prefix):
            prefix = ""
        base = f"{scheme}://{host}{prefix}{pk}"
        try:
            if path in ("/playlist.m3u8", "/playlist.m3u"):
                return self.playlist(base, ks)
            m = re.fullmatch(r"/live/([\w-]+)\.m3u8?", path)
            if m:
                return self.live(m.group(1), base, ks)
            if path == "/hls":
                return self.hls((q.get("u") or [""])[0], base, ks)
            if path.startswith("/smooth/"):
                return self.smooth(path, q, base, ks, loop and not remote)
            if path == "/":
                return self.status()
            return self._send(404, "not found\n")
        except (BrokenPipeError, ConnectionResetError):
            pass

    def playlist(self, base, ks):
        out = ["#EXTM3U"]
        for ch in channels():
            grp = f' group-title="{ch["group"]}"' if ch["group"] else ""
            out.append(f'#EXTINF:-1 tvg-id="{ch["key"]}"{grp},{ch["name"]}')
            out.append(f"{base}/live/{ch['key']}.m3u8" + (ks.replace("&", "?", 1) if ks else ""))
        self._send(200, "\n".join(out) + "\n", "application/vnd.apple.mpegurl")

    def live(self, k, base, ks):
        ch = next((c for c in channels() if c["key"] == k), None)
        if not ch:
            return self._send(404, "unknown channel\n")
        try:
            master = resolve(ch)
            r = HTTP.get(master, timeout=20)
            r.raise_for_status()
            text, real = r.text, r.url
        except Exception as e:  # noqa: BLE001
            return self._send(502, f"Не вдалося отримати трансляцію: {e}\n")
        body = rewrite(best_only(text), real, f"{base}/hls?{ks.lstrip('&')}&u=" if ks else f"{base}/hls?u=")
        self._send(200, body, "application/vnd.apple.mpegurl")

    def hls(self, token, base, ks):
        try:
            url = dec(token)
        except Exception:  # noqa: BLE001
            return self._send(400, "bad url\n")
        if not url.startswith("https://") or not host_ok(url):
            return self._send(400, "not allowed\n")
        try:
            resp = HTTP.get(url, timeout=20, stream=True)
        except Exception:  # noqa: BLE001
            return self._send(502, "upstream error\n")
        if resp.status_code != 200:
            resp.close()
            return self._send(resp.status_code if 400 <= resp.status_code < 600 else 502, "upstream error\n")
        ctype = resp.headers.get("Content-Type", "")
        it = resp.iter_content(65536)
        first = next(it, b"")
        # Плейлист чи відео — визначаємо за вмістом (у посиланнях на відрізки YouTube теж є «playlist/index.m3u8»)
        if "mpegurl" in ctype.lower() or first.lstrip().startswith(b"#EXTM3U"):
            text = (first + b"".join(it)).decode("utf-8", "replace")
            resp.close()
            prefix = f"{base}/hls?{ks.lstrip('&')}&u=" if ks else f"{base}/hls?u="
            return self._send(200, rewrite(text, resp.url, prefix), "application/vnd.apple.mpegurl")
        # відрізок відео — пересилаємо потоком, не тримаючи в пам'яті
        try:
            self.send_response(200)
            self.send_header("Content-Type", ctype or "video/mp2t")
            length = resp.headers.get("Content-Length")
            if length:
                self.send_header("Content-Length", length)
            else:
                self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command == "HEAD":
                return
            import itertools
            for chunk in itertools.chain([first], it):
                if not chunk:
                    continue
                if length:
                    self.wfile.write(chunk)
                else:
                    self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
            if not length:
                self.wfile.write(b"0\r\n\r\n")
        finally:
            resp.close()

    def smooth(self, path, q, base, ks, own):
        # для ffmpeg на самому роутері: джерело з переписаними на нас відрізками
        m = re.fullmatch(r"/smooth/src/([\w-]+)\.m3u8", path)
        if m:
            if not own or m.group(1) not in SMOOTH:
                return self._send(403, "Forbidden\n")
            try:
                r = HTTP.get(SMOOTH[m.group(1)], timeout=20)
                r.raise_for_status()
            except Exception as e:  # noqa: BLE001
                return self._send(502, f"upstream error: {e}\n")
            out = [f"http://127.0.0.1:{PORT}/smooth/seg/{enc(urllib.parse.urljoin(r.url, l.strip()))}.ts"
                   if l.strip() and not l.startswith("#") else l for l in r.text.splitlines()]
            return self._send(200, "\n".join(out) + "\n", "application/vnd.apple.mpegurl")
        # для ffmpeg: суцільний потік MPEG-TS — відрізки підряд, без плейлиста (стара ffmpeg 4.3 на роутері
        # погано читає HLS, а звичайний потік TS читає добре і сама вирівнює час на стиках кліпів)
        m = re.fullmatch(r"/smooth/cat/([\w-]+)\.ts", path)
        if m:
            if not own or m.group(1) not in SMOOTH:
                return self._send(403, "Forbidden\n")
            return self.cat(SMOOTH[m.group(1)])
        m = re.fullmatch(r"/smooth/seg/([\w-]+)\.ts", path)
        if m:
            if not own:
                return self._send(403, "Forbidden\n")
            try:
                url = dec(m.group(1))
            except Exception:  # noqa: BLE001
                return self._send(400, "bad url\n")
            h = (urllib.parse.urlparse(url).hostname or "").lower()
            if not (url.startswith(WORKER + "/") or h.endswith(".akamaized.net") or h.endswith(".cloudfront.net")):
                return self._send(400, "not allowed\n")
            try:
                r = HTTP.get(url, timeout=30)
            except Exception:  # noqa: BLE001
                return self._send(502, "upstream error\n")
            return self._send(r.status_code, r.content, r.headers.get("Content-Type", "video/mp2t"))
        if path == "/smooth/log":
            st = {k: v["r"] for k, v in SMOOTH_STATE.items()}
            have = {k: [x[0] for x in v.segs] for k, v in SMOOTHERS.items()}
            return self._send(200, "\n".join(SMOOTH_LOG[-40:]) + f"\nвіддано до: {st}\nє в пам'яті: {have}\n")
        # для плеєра: рівний плейлист і шматочки з пам'яті рок-сервера
        m = re.fullmatch(r"/smooth/([\w-]+)(?:\.m3u8?|/s(\d+)\.ts)", path)
        if not m or m.group(1) not in SMOOTH:
            return self._send(404, "not found\n")
        name = m.group(1)
        with SMOOTH_START:
            sm = SMOOTHERS.get(name) or SMOOTHERS.setdefault(name, Smoother(name, SMOOTH[name]))
        sm.touch()
        if m.group(2):
            n = int(m.group(2))
            with sm.lock:
                data = next((x[2] for x in sm.segs if x[0] == n), None)
            return self._send(200, data, "video/mp2t") if data else self._send(404, "segment gone\n")
        # Запас для LG: його плеєр стрибає на найновіший шматочок у плейлисті і грає «впритул»,
        # тож будь-яка затримка — зависання. Тому на старті показуємо плейлист на 3 шматочки старіший,
        # а потім поступово (не частіше ніж раз на 3 с) додаємо решту — у телевізора набирається
        # запас ~18 с, і нерівна подача шматочків уже не помітна.
        segs = []
        for _ in range(80):  # перший запуск: чекаємо 5 шматочків (~20 с)
            with sm.lock:
                segs = [(x[0], x[1]) for x in sm.segs]
            if len(segs) >= 5 or (name in SMOOTH_STATE and segs):
                break
            time.sleep(0.5)
        else:
            return self._send(503, "Канал запускається, спробуйте ще раз за хвилину\n")
        with SMOOTH_START:  # кілька одночасних запитів не мають рахувати видачу двічі
            nums = [x[0] for x in segs]
            now = time.time()
            st = SMOOTH_STATE.get(name)
            if not st or st["r"] < nums[0] - 1 or st["r"] > nums[-1]:
                st = SMOOTH_STATE[name] = {"r": nums[max(0, len(nums) - 4)], "t": now}
            st["r"] = max(st["r"], nums[0])
            while st["r"] < nums[-1]:
                step = 3.0
                if now - st["t"] < step:
                    break
                st["r"] += 1
                st["t"] = max(st["t"] + step, now - step)
        shown = [x for x in segs if x[0] <= st["r"]][-8:]
        tail = ks.replace("&", "?", 1) if ks else ""
        out = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:7", f"#EXT-X-MEDIA-SEQUENCE:{shown[0][0]}"]
        for n, dur in shown:
            out += [f"#EXTINF:{dur:.3f},", f"{base}/smooth/{name}/s{n}.ts{tail}"]
        return self._send(200, "\n".join(out) + "\n", "application/vnd.apple.mpegurl")

    def cat(self, src):
        self.send_response(200)
        self.send_header("Content-Type", "video/mp2t")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        # Кожен запит до воркера — нова сесія Samsung, а номери відрізків у різних сесіях можуть
        # не збігатися (зсув на 1–2 відрізки → повтор або пропуск шматка кліпу). Тому відрізки
        # розпізнаємо за їхнім вмістом — шляхом після /seg/ у справжній адресі, однаковим у всіх сесіях.
        def key(u):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(u).query).get("u")
            real = q[0] if q else u
            p = urllib.parse.urlparse(real).path
            return p.split("/seg/", 1)[1] if "/seg/" in p else p
        last, idle, sent = None, 0, []
        while idle < 60:  # хвилину без нових відрізків — кінець (ffmpeg перезапуститься сам)
            try:
                r = HTTP.get(src, timeout=20)
                r.raise_for_status()
                segs = [urllib.parse.urljoin(r.url, l.strip()) for l in r.text.splitlines()
                        if l.strip() and not l.startswith("#")]
            except Exception as e:  # noqa: BLE001
                log("smooth: плейлист", e)
                time.sleep(3)
                idle += 3
                continue
            keys = [key(u) for u in segs]
            if last is None:
                new = list(range(max(0, len(segs) - 3), len(segs)))
            elif last in keys:
                new = list(range(keys.index(last) + 1, len(segs)))
            else:  # останнього надісланого вже немає у вікні — беремо ще не надіслані з кінця
                new = [i for i in range(max(0, len(segs) - 3), len(segs)) if keys[i] not in sent]
            new = [i for i in new if keys[i] not in sent]
            if not new:
                time.sleep(2)
                idle += 2
                continue
            idle = 0
            for i in new:
                try:
                    data = HTTP.get(segs[i], timeout=30).content
                except Exception as e:  # noqa: BLE001
                    log("smooth: відрізок", e)
                    data = b""
                last = keys[i]
                sent = (sent + [last])[-50:]
                if data:
                    self.wfile.write(data)  # ffmpeg відключився — BrokenPipe, виходимо
                    self.wfile.flush()

    def status(self):
        now = time.time()
        rows = [f"Рок-сервер працює. yt-dlp {yt_dlp.version.__version__}", ""]
        for ch in channels():
            url, exp = _cache.get(ch["key"], (None, 0))
            _, err = _fail.get(ch["key"], (0, None))
            st = (f"OK, посилання діє ще {int((exp - now) / 60)} хв" if url and exp > now
                  else f"ПОМИЛКА: {err}" if err else "ще не відкривався")
            rows.append(f"{ch['name'][:44]:<44} {st}")
        self._send(200, "\n".join(rows) + "\n")

    def log_message(self, fmt, *args):
        line = args[0] if args else ""
        code = str(args[1]) if len(args) > 1 else ""
        # відрізки відео не логуємо (їх сотні), крім помилок
        if ("/hls?" not in line and "/smooth/" not in line) or not code.startswith("2"):
            log(self.client_address[0], (fmt % args)[:160])


if __name__ == "__main__":
    os.makedirs(os.path.join(DATA, "cache"), exist_ok=True)
    load_links()
    log(f"рок-сервер на :{PORT}, yt-dlp {yt_dlp.version.__version__}")
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
