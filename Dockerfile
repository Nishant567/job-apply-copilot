FROM python:3.12-slim

WORKDIR /app

# Install Chromium dependencies for Playwright & clean container operation
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && playwright install chromium \
    && playwright install-deps chromium

COPY . .

ENV PORT=7860
ENV HOST=0.0.0.0
EXPOSE 7860

CMD ["python", "run.py", "--no-browser"]
