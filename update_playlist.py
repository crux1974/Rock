"""Генерує streams.m3u8 з channels.txt. Запускається з GitHub Actions (.github/workflows/update.yml).

Скрипт пише rock_bundle.json (плейлист + файли каналів); workflow надсилає його у воркер Cloudflare,
який віддає плейлист лише з ключем: https://best.vital-shevchuk.workers.dev/rock.m3u8?key=…
У репозиторій плейлист більше не комітиться.
"""
import json
import os
import sys
import time
from datetime import datetime, timezone

from yt_resolver import best_quality_manifest, load_channels, resolve

# BEST_QUALITY=0 — віддавати повний набір якостей (плеєр обирає сам)
BEST_QUALITY = os.environ.get("BEST_QUALITY", "1") != "0"
BUNDLE = "rock_bundle.json"
# Адреси каналів у плейлисті; __KEY__ воркер замінює ключем того, хто відкрив плейлист
PUBLIC_BASE = os.environ.get("PUBLIC_BASE", "https://best.vital-shevchuk.workers.dev/rock/ch")


def main():
    channels = load_channels()
    if not channels:
        print("Немає каналів у channels.txt")
        return 1

    lines = ["#EXTM3U"]
    files = {}
    ok = 0
    for i, ch in enumerate(channels, 1):
        print(f"[{i}/{len(channels)}] {ch['name']} … ", end="", flush=True)
        try:
            url, expire = resolve(ch["url"], retries=1)
        except RuntimeError as e:
            print(f"ПОМИЛКА: {e}")
            lines.append(f"# {ch['name']}: недоступний ({str(e)[:120]})")
            if ok == 0 and i >= 2 and "not a bot" in str(e):
                print("Перші канали заблоковано («not a bot») — схоже, заблокована вся адреса. Зупиняюсь.")
                break
            continue
        if BEST_QUALITY:
            try:
                manifest = best_quality_manifest(url)
                files[ch["key"]] = manifest
                quality = next((l.split("RESOLUTION=")[1].split(",")[0]
                                for l in manifest.splitlines() if "RESOLUTION=" in l), "?")
                url = f"{PUBLIC_BASE}/{ch['key']}.m3u8?key=__KEY__"
            except Exception as e:
                quality = "усі (фільтр не спрацював)"
                print(f"[фільтр якості: {e}] ", end="")
        else:
            quality = "усі"
        ok += 1
        mins = int((expire - time.time()) / 60)
        print(f"OK, якість {quality} (діє ще {mins} хв)")
        grp = f' group-title="{ch["group"]}"' if ch["group"] else ""
        lines.append(f'#EXTINF:-1 tvg-id="{ch["key"]}"{grp},{ch["name"]}')
        lines.append(url)
        time.sleep(2)  # не засипати YouTube запитами

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines.append(f"# Оновлено: {now}, в ефірі {ok}/{len(channels)}")

    if ok == 0:
        # Не затираємо попередній робочий плейлист порожнім
        print("Жодного каналу не отримано — попередній плейлист у воркері лишається")
        return 1

    with open(BUNDLE, "w", encoding="utf-8") as f:
        json.dump({"playlist": "\n".join(lines) + "\n", "channels": files}, f, ensure_ascii=False)
    print(f"Готово: {ok}/{len(channels)} каналів у {BUNDLE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
