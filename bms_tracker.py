"""BookMyShow ticket tracker with ntfy alerts.

Standalone companion to tracker.py (District). It shares nothing with the District
run except the ntfy sender, and keeps its own config and state file, so it cannot
change District behaviour.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from tracker import send_ntfy, validate_ntfy_topic

log = logging.getLogger("bms")

API_URL = "https://in.bookmyshow.com/api/v3/mobile/showtimes/byvenue"
IST = timezone(timedelta(hours=5, minutes=30))
# AvailStatus: 1 = available, 2 = fast filling, 3 = sold out / unavailable
OPEN_STATUSES = {"1", "2"}


class BmsCycleError(Exception):
    """Raised when one or more venue checks could not complete."""


def fetch_venue_day(venue_code: str, region_code: str, date_code: str) -> dict[str, Any]:
    from curl_cffi import requests  # imported lazily so tests need no network library

    response = requests.get(
        API_URL,
        params={
            "dateCode": date_code,
            "venueCode": venue_code,
            "regionCode": region_code,
            "appCode": "WEB",
        },
        impersonate="chrome",
        timeout=25,
    )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data.get("ShowDetails"), list):
        raise ValueError("BookMyShow showtime structure is missing")
    return data


def parse_shows(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten a venue/day response into a list of show dicts."""
    shows: list[dict[str, Any]] = []
    for detail in data.get("ShowDetails") or []:
        for event in detail.get("Event") or []:
            parent_title = event.get("EventTitle") or ""
            for child in event.get("ChildEvents") or []:
                name = child.get("EventName") or parent_title
                for st in child.get("ShowTimes") or []:
                    shows.append(
                        {
                            "sid": str(st.get("SessionId") or ""),
                            "movie": parent_title or name,
                            "label": name,
                            "dimension": child.get("EventDimension") or "",
                            "date": st.get("ShowDateCode") or "",
                            "time": st.get("ShowTime") or "",
                            "attributes": st.get("Attributes") or "",
                            "screen": st.get("ScreenName") or "",
                            "avail_status": str(st.get("AvailStatus") or ""),
                            "cutoff": str(st.get("CutOffFlag") or ""),
                        }
                    )
    return shows


def matches_movie(show: dict[str, Any], keywords: list[str]) -> bool:
    haystack = f"{show['movie']} {show['label']}".lower()
    return not keywords or any(k.lower() in haystack for k in keywords)


def is_bookable(show: dict[str, Any]) -> bool:
    return bool(show["sid"]) and show["avail_status"] in OPEN_STATUSES and show["cutoff"] != "1"


def fetch_venue_shows(venue_code: str, region_code: str) -> tuple[list[str], list[dict[str, Any]]]:
    """Fetch today, then every other date BookMyShow currently has enabled."""
    today = datetime.now(IST).strftime("%Y%m%d")
    first = fetch_venue_day(venue_code, region_code, today)
    open_dates = [
        d.get("DateCode")
        for d in first.get("ShowDatesArray") or []
        if d.get("DateCode") and not d.get("isDisabled")
    ]
    shows = parse_shows(first)
    seen_ids = {s["sid"] for s in shows}
    for date_code in open_dates:
        if date_code == today:
            continue
        time.sleep(0.5)
        for s in parse_shows(fetch_venue_day(venue_code, region_code, date_code)):
            if s["sid"] not in seen_ids:
                seen_ids.add(s["sid"])
                shows.append(s)
    return open_dates, shows


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        with path.open(encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        log.warning("Could not read %s; starting with empty state", path)
        return {}


def save_state(path: Path, seen: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(seen, f, indent=2)
    tmp.replace(path)


def format_show_line(show: dict[str, Any]) -> str:
    d = show["date"]
    pretty = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else d
    extra = " | ".join(x for x in (show["dimension"], show["attributes"], show["screen"]) if x)
    status = "fast filling" if show["avail_status"] == "2" else "available"
    return f"{pretty} {show['time']} [{extra}] ({status})"


def run_check_cycle(
    config: dict[str, Any],
    seen: dict[str, Any],
    state_path: Path,
    list_current: bool = False,
) -> int:
    keywords = config.get("movie_keywords", [])
    region = config.get("region_code", "CHEN")
    ntfy_cfg = config["ntfy"]
    errors: list[str] = []
    new_count = 0

    for venue in config.get("venues", []):
        name, code = venue["name"], venue["code"]
        try:
            dates, shows = fetch_venue_shows(code, region)
        except Exception as exc:  # network, bot-block, schema change
            log.warning("%s -> fetch error: %s", name, exc)
            errors.append(f"{name}: {exc}")
            continue

        if list_current:
            print(f"\n=== {name} ({code}) ===")
            print(f"Open dates: {dates or 'None'}")
            for s in shows:
                print(f"  {s['movie']} -> {format_show_line(s)}")
            continue

        matched = [s for s in shows if matches_movie(s, keywords)]
        bookable = [s for s in matched if is_bookable(s)]
        log.info(
            "%s: %d show(s) across open dates %s, %d match(es), %d bookable",
            name, len(shows), dates or "[]", len(matched), len(bookable),
        )

        fresh = [s for s in bookable if f"{code}|{s['sid']}" not in seen]
        if not fresh:
            continue

        url = venue.get("url") or f"https://in.bookmyshow.com/cinemas/chennai/-/buytickets/{code}/"
        titles = sorted({s["movie"] for s in fresh})
        lines = [f"{s['movie']}\n{format_show_line(s)}" for s in fresh[:12]]
        if len(fresh) > 12:
            lines.append(f"...and {len(fresh) - 12} more show(s).")
        lines.append(f"\nBook now: {url}")
        try:
            send_ntfy(
                server=ntfy_cfg["server"],
                topic=ntfy_cfg["topic"],
                title=f"TICKETS OPEN: {', '.join(titles)} @ {name} (BookMyShow)",
                message="\n".join(lines),
                click_url=url,
                priority=ntfy_cfg.get("priority", "urgent"),
            )
        except Exception as exc:
            log.error("ntfy failed for %s: %s", name, exc)
            errors.append(f"{name}: ntfy failed: {exc}")
            continue
        log.info("Sent ntfy alert for %d new show(s) at %s!", len(fresh), name)
        now_iso = datetime.now().isoformat(timespec="seconds")
        for s in fresh:
            seen[f"{code}|{s['sid']}"] = {
                "venue": name, "movie": s["movie"], "date": s["date"],
                "time": s["time"], "notified_at": now_iso,
            }
        save_state(state_path, seen)
        new_count += len(fresh)

    if errors:
        raise BmsCycleError("; ".join(errors))
    return new_count


def load_config(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as f:
        config = json.load(f)
    env_topic = os.environ.get("NTFY_TOPIC", "").strip()
    if env_topic:
        config["ntfy"]["topic"] = env_topic
    return config


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    parser = argparse.ArgumentParser(description="BookMyShow ticket tracker with ntfy alerts")
    parser.add_argument("--config", default="bms_config.json")
    parser.add_argument("--once", action="store_true", help="Run one check and exit")
    parser.add_argument("--list-current", action="store_true", help="Print current shows and exit")
    args = parser.parse_args()

    config_path = Path(args.config).resolve()
    config = load_config(config_path)
    state_path = (config_path.parent / config.get("state_file", "bms_seen.json")).resolve()

    if not args.list_current:
        try:
            validate_ntfy_topic(config["ntfy"].get("topic", ""))
        except ValueError as exc:
            log.error("%s", exc)
            return 1

    seen = load_state(state_path)

    if args.list_current or args.once:
        try:
            run_check_cycle(config, seen, state_path, list_current=args.list_current)
        except BmsCycleError as exc:
            log.error("%s", exc)
            return 1
        return 0

    base = max(30, int(config.get("poll_interval_seconds", 60)))
    jitter = max(0, int(config.get("jitter_seconds", 10)))
    log.info("Watching %s on BookMyShow at %d venue(s)", config.get("movie_keywords"), len(config.get("venues", [])))
    while True:
        try:
            run_check_cycle(config, seen, state_path)
        except BmsCycleError as exc:
            log.error("%s; will retry next cycle", exc)
        time.sleep(max(15, base + random.randint(-min(jitter, base - 10), jitter)))


if __name__ == "__main__":
    sys.exit(main())
