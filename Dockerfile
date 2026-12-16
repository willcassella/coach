FROM docker.io/library/python:3.13-alpine

# tzdata so "today" matches your local calendar day (set TZ in compose.yaml)
RUN apk add --no-cache tzdata \
 && addgroup -S coach && adduser -S -G coach -h /home/coach coach \
 && mkdir -p /data /config && chown coach:coach /data

WORKDIR /app
COPY pyproject.toml ./
COPY garmin_coach ./garmin_coach
RUN pip install --no-cache-dir . && rm -rf /root/.cache

ENV PYTHONUNBUFFERED=1 \
    GARMIN_DB_PATH=/data/garmin.db \
    GARMIN_API_KEY_FILE=/run/secrets/garmin_api_key \
    ATHLETE_PROFILE_PATH=/config/athlete_profile.md \
    GARMIN_CALENDARS_FILE=/run/secrets/calendars \
    ATHLETE_PROFILE_URL_FILE=/run/secrets/athlete_profile

USER coach
VOLUME ["/data"]
CMD ["garmin-coach", "serve"]
