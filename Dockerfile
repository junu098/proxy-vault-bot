# Stage 1: Build static Go proxy checker binary (zero external deps)
FROM golang:1.23-alpine AS go-builder
WORKDIR /build
COPY checker_go/go.mod checker_go/main.go ./
RUN CGO_ENABLED=0 GOOS=linux go build -ldflags="-s -w" -o /out/proxy-checker .

# Stage 2: Lean Python runtime with pre-baked IP ranges & GeoIP MMDBs
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    GO_CHECKER_BIN=/app/bin/proxy-checker

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libc-dev \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY --from=go-builder /out/proxy-checker /app/bin/proxy-checker
RUN chmod +x /app/bin/proxy-checker

COPY . .

# Always download fresh GeoLite2 MMDBs, FireHOL, Spamhaus DROP, Tor exits, AWS, GCP & Cloudflare CIDRs on every redeploy
ARG IP_REFRESH_CACHE_BUST=1
RUN mkdir -p data/geoip logs templates && \
    python3 -c "\
import asyncio, sys; \
from checker_pkg import ensure_mmdb_readers, GEOIP_DIR; \
asyncio.run(ensure_mmdb_readers(force_refresh=True)); \
files = {f.name: f.stat().st_size for f in sorted(GEOIP_DIR.iterdir())}; \
print('Pre-baked IP assets:', files); \
missing = [n for n in ('GeoLite2-Country.mmdb', 'GeoLite2-ASN.mmdb') if files.get(n, 0) < 100_000]; \
missing and print('WARNING: Missing/small GeoIP assets:', missing, file=sys.stderr)"

EXPOSE 8000

CMD ["python3", "bot.py"]
