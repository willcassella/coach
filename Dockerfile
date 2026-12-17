FROM docker.io/library/python:3.13-alpine

# tzdata so "today" matches your local calendar day (set TZ in compose.yaml)
RUN apk add --no-cache tzdata \
 && addgroup -S coach && adduser -S -G coach -h /home/coach coach

WORKDIR /app
COPY pyproject.toml ./
COPY coach ./coach
RUN pip install --no-cache-dir . && rm -rf /root/.cache

ENV PYTHONUNBUFFERED=1 \
    GARMIN_API_KEY_FILE=/run/secrets/garmin_api_key \
    GARMIN_CALENDARS_FILE=/run/secrets/calendars \
    TRILIUM_TOKEN_FILE=/run/secrets/trilium_token

USER coach
# The coach container just stays up as the target of `docker exec -i coach coach mcp`
# (one MCP server process per Claude session), and `docker exec coach coach sync-activities ...` syncs.
CMD ["python", "-c", "import signal; signal.pause()"]
