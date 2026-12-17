FROM docker.io/library/python:3.13-alpine

# tzdata so "today" matches your local calendar day (set TZ in compose.yaml)
RUN apk add --no-cache tzdata \
 && addgroup -S coach && adduser -S -G coach -h /home/coach coach \
 && mkdir -p /data && chown coach:coach /data

WORKDIR /app
COPY pyproject.toml ./
COPY coach ./coach
RUN pip install --no-cache-dir . && rm -rf /root/.cache

ENV PYTHONUNBUFFERED=1 \
    GARMIN_DB_PATH=/data/garmin.db \
    GARMIN_API_KEY_FILE=/run/secrets/garmin_api_key \
    GARMIN_CALENDARS_FILE=/run/secrets/calendars \
    TRILIUM_COACH_TOKEN_FILE=/run/secrets/trilium_coach_token

USER coach
VOLUME ["/data"]
CMD ["coach", "serve"]
