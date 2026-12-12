# Рок-сервер для роутера (arm64). Збирається прямо на роутері скриптом router/setup.sh
FROM python:3.12-slim
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno
RUN pip install --no-cache-dir "yt-dlp[default]" bgutil-ytdlp-pot-provider
ENV HOME=/data/home PYTHONUSERBASE=/data/pyuser PYTHONUNBUFFERED=1 DATA_DIR=/data PORT=10000
WORKDIR /app
COPY rock_server.py entrypoint.sh ./
CMD ["sh", "/app/entrypoint.sh"]
