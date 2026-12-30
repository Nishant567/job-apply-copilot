FROM python:3.12-slim

WORKDIR /app

# Install Chromium dependencies + Xvfb + fluxbox + x11vnc + noVNC + nginx for live cloud browser login
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    nginx \
    xvfb \
    fluxbox \
    x11vnc \
    novnc \
    websockify \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && playwright install chromium \
    && playwright install-deps chromium

COPY . .
RUN chmod +x /app/entrypoint.sh \
    && mkdir -p /app/data/resumes /app/data/browser_profile /var/log/nginx /var/lib/nginx /run \
    && chmod -R 777 /app/data /var/log/nginx /var/lib/nginx /run

ENV PORT=7860 DOCKER_CONTAINER=1
EXPOSE 7860

CMD ["/app/entrypoint.sh"]
