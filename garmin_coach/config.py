"""Runtime settings, all overridable with environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


@dataclass(frozen=True)
class Settings:
    db_path: Path = Path(os.environ.get("GARMIN_DB_PATH", "/data/garmin.db"))
    api_key_file: Path = Path(os.environ.get("GARMIN_API_KEY_FILE", "/run/secrets/garmin_api_key"))
    base_url: str = os.environ.get("GARMIN_BASE_URL", "https://personal.connectapi.garmin.com").rstrip("/")
    profile_path: Path = Path(os.environ.get("ATHLETE_PROFILE_PATH", "/config/athlete_profile.md"))
    profile_url_file: Path = Path(os.environ.get("ATHLETE_PROFILE_URL_FILE", "/run/secrets/athlete_profile"))
    calendars_file: Path = Path(os.environ.get("GARMIN_CALENDARS_FILE", "/run/secrets/calendars"))
    backfill_days: int = _int("GARMIN_BACKFILL_DAYS", 365)
    resync_days: int = _int("GARMIN_RESYNC_DAYS", 7)
    sync_interval_hours: float = _float("GARMIN_SYNC_INTERVAL_HOURS", 6)
    request_delay: float = _float("GARMIN_REQUEST_DELAY", 0.7)

    # --- Trilium publishing (garmin-sync) -------------------------------------------
    trilium_url: str = os.environ.get("TRILIUM_URL", "").rstrip("/")
    trilium_sync_token_file: Path = Path(os.environ.get("TRILIUM_SYNC_TOKEN_FILE", "/run/secrets/trilium_sync_token"))
    fitness_root_id: str = os.environ.get("FITNESS_ROOT_NOTE_ID", "").strip()
    day_template_id: str = os.environ.get("FITNESS_DAY_TEMPLATE_ID", "").strip()
    activity_template_id: str = os.environ.get("FITNESS_ACTIVITY_TEMPLATE_ID", "").strip()  # fallback
    activity_templates_id: str = os.environ.get("FITNESS_ACTIVITY_TEMPLATES_NOTE_ID", "").strip()
    display_units: str = os.environ.get("DISPLAY_UNITS", "imperial").strip().lower()
    publish_interval_minutes: float = _float("PUBLISH_INTERVAL_MINUTES", 60)
    publish_resync_days: int = _int("PUBLISH_RESYNC_DAYS", 3)
    publish_initial_days: int = _int("PUBLISH_INITIAL_DAYS", 7)

    def trilium_token(self, path: Path) -> str:
        if not self.trilium_url:
            raise RuntimeError("TRILIUM_URL is not set (see .env).")
        if path.is_file() and path.read_text().strip():
            return path.read_text().strip()
        raise RuntimeError(f"No Trilium ETAPI token in {path} (see README: garmin-sync).")

    def api_key(self) -> str:
        """Read the Personal API key. A file (Docker secret) is preferred over an env var."""
        if self.api_key_file.is_file():
            key = self.api_key_file.read_text().strip()
            if key:
                return key
        key = os.environ.get("GARMIN_API_KEY", "").strip()
        if key:
            return key
        raise RuntimeError(
            f"No Garmin Personal API key found. Put it in {self.api_key_file} "
            "(see README: 'Add your API key')."
        )


settings = Settings()
