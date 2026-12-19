"""Minimal client for the official Garmin Connect Personal API (standard library only).

Auth flow (per Garmin's docs): POST the Personal API key to the token endpoint with
`Authorization: ApiKey <key>`, then call data endpoints with `Authorization: Bearer <token>`.
Tokens last ~24h and there is no refresh token, so we just request a new one.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from typing import Any

from .extract import as_list as _as_list, chunks as _chunks, date_of as _date_of, days as _days

log = logging.getLogger(__name__)

TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
USER_AGENT = "coach/1.0 (personal use)"


class GarminApiError(RuntimeError):
    def __init__(self, status: int, path: str, body: str = ""):
        super().__init__(f"Garmin API {status} for {path}: {body[:300]}")
        self.status = status
        self.path = path


class GarminPersonalApi:
    def __init__(self, api_key: str, base_url: str, request_delay: float = 0.7, timeout: float = 60):
        self._api_key = api_key
        self._base = base_url.rstrip("/")
        self._delay = request_delay
        self._timeout = timeout
        self._token: str | None = None
        self._token_time = 0.0
        self._last_call = 0.0
        self.requests = 0  # HTTP requests made to Garmin (incl. token requests and retries)

    # ---------------------------------------------------------------- auth
    def _fetch_token(self, attempts: int = 4) -> str:
        """Exchange the API key for an access token, retrying Garmin-side failures (429/5xx/network)."""
        last: GarminApiError | None = None
        for attempt in range(attempts):
            if attempt:
                wait = min(60, 5 * 3 ** (attempt - 1))  # 5s, 15s, 45s
                log.warning("Garmin token request failed (%s) - retrying in %ss", last, wait)
                time.sleep(wait)
            self.requests += 1
            req = urllib.request.Request(
                self._base + TOKEN_PATH,
                method="POST",
                data=b"",
                headers={"Authorization": f"ApiKey {self._api_key}", "Accept": "*/*", "User-Agent": USER_AGENT},
            )
            try:
                with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                    body = resp.read().decode("utf-8", "replace").strip()
                return _parse_token(body)
            except urllib.error.HTTPError as e:
                detail = _brief(e.read().decode("utf-8", "replace"))
                if e.code in (401, 403):
                    raise GarminApiError(e.code, TOKEN_PATH, "API key rejected - it may be expired or revoked. "
                                         "Create a new key in Garmin Connect settings.") from None
                last = GarminApiError(e.code, TOKEN_PATH, detail)
                if not (e.code == 429 or e.code >= 500):
                    raise last from None
            except urllib.error.URLError as e:
                last = GarminApiError(0, TOKEN_PATH, f"network error: {e.reason}")
        raise GarminApiError(last.status if last else 0, TOKEN_PATH,
                             f"still failing after {attempts} attempts ({last}). This is on Garmin's side "
                             "(e.g. a gateway timeout); try again later.") from None

    def _token_value(self) -> str:
        # Refresh well before the 24h lifetime.
        if self._token is None or time.time() - self._token_time > 20 * 3600:
            self._token = self._fetch_token()
            self._token_time = time.time()
            log.info("Obtained new Garmin access token")
        return self._token

    # ---------------------------------------------------------------- calls
    def _throttle(self) -> None:
        wait = self._delay - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.monotonic()

    def request(self, path: str, params: dict[str, Any] | None = None, raw: bool = False) -> Any:
        """GET a data endpoint. Returns decoded JSON (or bytes if raw); None means 'no data'."""
        url = self._base + path
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            url += "?" + urllib.parse.urlencode(clean, doseq=True)

        retried_auth = False
        for attempt in range(6):
            self._throttle()
            self.requests += 1
            req = urllib.request.Request(url, headers={
                "Authorization": f"Bearer {self._token_value()}",
                "Accept": "*/*",  # Garmin may answer 406 to application/json
                "User-Agent": USER_AGENT,
            })
            try:
                with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                    body = resp.read()
                    if resp.status == 204 or not body:
                        return None
                    if raw:
                        return body
                    text = body.decode("utf-8", "replace").strip()
                    if not text or text == "null":
                        return None
                    return json.loads(text)
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")
                if e.code == 401 and not retried_auth:
                    retried_auth = True
                    self._token = None
                    continue
                if e.code == 404:
                    return None
                if e.code == 429 or e.code >= 500:
                    wait = _retry_after(e, detail, default=min(60, 5 * 2 ** attempt))
                    log.warning("Garmin %s on %s - waiting %ss", e.code, path, wait)
                    time.sleep(wait)
                    continue
                raise GarminApiError(e.code, path, _brief(detail)) from None
            except urllib.error.URLError as e:
                wait = min(60, 5 * 2 ** attempt)
                log.warning("Network error on %s (%s) - retrying in %ss", path, e.reason, wait)
                time.sleep(wait)
        raise GarminApiError(0, path, "gave up after repeated retries")

    def check(self) -> None:
        """Verify the key works by obtaining a token."""
        self._token = None
        self._token_value()


def _brief(body: str) -> str:
    """Garmin's gateway errors are full HTML pages; keep just the page title, if any."""
    if "<html" in body[:500].lower() or "<!doctype" in body[:100].lower():
        import re
        m = re.search(r"<title>(.*?)</title>", body, re.I | re.S)
        return f"HTML error page: {m.group(1).strip()[:120]}" if m else "HTML error page"
    return body[:300]


def _parse_token(body: str) -> str:
    """The token endpoint has been seen returning a JWT as plain text or inside JSON."""
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return body.strip().strip('"')
    if isinstance(data, str):
        return data.strip()
    if isinstance(data, dict):
        for k in ("access_token", "accessToken", "token", "personalApiToken"):
            if isinstance(data.get(k), str):
                return data[k]
    raise GarminApiError(0, TOKEN_PATH, f"Unrecognised token response shape: {list(data)[:10] if isinstance(data, dict) else type(data)}")


def _retry_after(err: urllib.error.HTTPError, body: str, default: float) -> float:
    header = err.headers.get("Retry-After") if err.headers else None
    if header and header.isdigit():
        return float(header)
    try:
        val = json.loads(body).get("retryInSeconds")
        if val:
            return float(val)
    except Exception:
        pass
    return default


DAILY_SUMMARY_CHUNK_DAYS = 91  # about 3 months per /usersummary-service/v2/dailysummaries request


def fetch_days(api: GarminPersonalApi, start: date, end: date) -> tuple[dict[str, dict], list[str]]:
    """Per-day raw Garmin payloads, plus a list of requests that failed."""
    days: dict[str, dict] = {d.isoformat(): {} for d in _days(start, end)}
    failures: list[str] = []

    def put(kind: str, d: str | None, payload: Any) -> None:
        if d in days and payload:
            days[d][kind] = payload

    def safe(fn):
        try:
            fn()
        except GarminApiError as e:
            log.warning("Garmin: %s", e)
            failures.append(str(e)[:200])

    for s, e in _chunks(start, end, 28):
        S, E = s.isoformat(), e.isoformat()
        safe(lambda: [put("sleep", _date_of(i, ("calendarDate",)), i) for i in _as_list(api.request(
            "/sleep-service/sleep/dailySleepSummariesByDate", {"startDate": S, "endDate": E}), "dailySleepDTOs")])
        safe(lambda: [put("hrv", _date_of(i, ("calendarDate",)), i) for i in _as_list(api.request(
            f"/hrv-service/hrv/daily/{S}/{E}"), "hrvSummaries")])
        safe(lambda: [put("weight", _date_of(i, ("summaryDate", "calendarDate", "date")), i) for i in _as_list(
            api.request(f"/weight-service/weight/range/{S}/{E}", {"includeAll": "true"}), "dailyWeightSummaries")])
        safe(lambda: [put("vo2max", _date_of(i, ("calendarDate",)), i) for i in _as_list(api.request(
            f"/metrics-service/metrics/maxmet/daily/{S}/{E}"))])
    # Daily summaries (steps, calories, heart rate, stress, Body Battery, ...). The endpoint accepts up to a
    # year, but Garmin's servers answered whole years with 500s, so it's asked for 3 months at a time.
    for s, e in _chunks(start, end, DAILY_SUMMARY_CHUNK_DAYS):
        S, E = s.isoformat(), e.isoformat()
        safe(lambda: [put("summary", _date_of(i, ("calendarDate",)), i) for i in _as_list(api.request(
            "/usersummary-service/v2/dailysummaries", {"startDate": S, "endDate": E}), "data")])
    # Fitness age only changes slowly and Garmin reports it whether or not anything was recorded, so
    # it's fetched for the last week only (i.e. by the scheduled sync), not for every day of a backfill.
    recent = date.today() - timedelta(days=6)
    for d in _days(max(start, recent), end):
        D = d.isoformat()
        safe(lambda: put("fitness_age", D, api.request(f"/fitnessage-service/fitnessage/v2/{D}")))
    return days, failures


def fetch_activities(api: GarminPersonalApi, start: date, end: date) -> list[dict]:
    out, offset = [], 0
    while True:
        page = _as_list(api.request("/activitylist-service/activities/search/activities", {
            "start": offset, "limit": 100, "startDate": start.isoformat(), "endDate": end.isoformat()}))
        out += [a for a in page if a.get("activityId") is not None]
        if len(page) < 100:
            return out
        offset += 100


# --- Activity type hierarchy -----------------------------------------------------------------------
# Each activity summary carries its own typeId, typeKey and parentTypeId. A parent is named when an
# activity of that type is in the same pull, or by this table of Garmin's top-level categories (the
# Personal API's type-list endpoints don't include IDs or parents). A parent ID found in neither is
# reported, so it can be added here.
ROOT_TYPE_ID = 17  # "all": every type's ancestor, so it says nothing and is left out of the chain
GARMIN_CATEGORIES: dict[int, str] = {
    17: "all", 1: "running", 2: "cycling", 3: "hiking", 4: "other", 9: "walking", 26: "swimming",
    29: "fitness_equipment", 144: "diving", 165: "winter_sports", 219: "racket_sports", 228: "water_sports",
}


def type_index(activities: list[dict]) -> dict[int, tuple[str, int | None]]:
    """typeId -> (typeKey, parentTypeId), from the categories table and the activities themselves."""
    index: dict[int, tuple[str, int | None]] = {
        tid: (key, None if tid == ROOT_TYPE_ID else ROOT_TYPE_ID) for tid, key in GARMIN_CATEGORIES.items()}
    for a in activities:
        t = a.get("activityType") if isinstance(a.get("activityType"), dict) else {}
        if isinstance(t.get("typeId"), int) and t.get("typeKey"):
            index[t["typeId"]] = (str(t["typeKey"]).strip().lower(), t.get("parentTypeId"))
    return index


def type_chain(activity: dict, index: dict[int, tuple[str, int | None]], unknown: set[int] | None = None) -> list[str]:
    """The activity's type and its parent types, most specific first (trail_running, running).
    Parent IDs that `index` can't name are added to `unknown`."""
    t = activity.get("activityType") if isinstance(activity.get("activityType"), dict) else {}
    key = str(t.get("typeKey") or "").strip().lower()
    out = [key] if key else []
    parent = t.get("parentTypeId")
    while out and parent and parent != ROOT_TYPE_ID and len(out) < 5:
        if parent not in index:
            if unknown is not None:
                unknown.add(parent)
            break
        key, parent = index[parent]
        if key in out:
            break
        out.append(key)
    return out
