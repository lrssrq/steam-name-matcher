FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DATABASE=/data/steam_names.db

WORKDIR /app

RUN groupadd --system app \
    && useradd --system --gid app --uid 10001 --create-home app \
    && mkdir -p /data \
    && chown -R app:app /data

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=app:app . .

USER app
EXPOSE 5000

# Default command is the internal API. Compose overrides it with worker.py for
# the single writer service; web never receives a published Python port.
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
  CMD python -c "import db; ok, reason = db.readiness(); print(reason); raise SystemExit(0 if ok else 1)"

CMD ["sh", "start.sh"]
