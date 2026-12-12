#!/usr/bin/env python3
"""District.in ticket tracker for specific theatres with instant ntfy mobile alerts."""

from __future__ import annotations

import argparse
import gzip
import html as html_lib
import json
import logging
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

NEXT_DATA_RE = re.compile(
    r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL
)
CINEMA_LINK_RE = re.compile(
    r'<a[^>]+href="(https://www\.district\.in/movies/[^"]+-CD\d+)"[^>]*>(.*?)</a>',
    re.DOTALL,
)
FIRST_SPAN_RE = re.compile(r"<span[^>]*>(.*?)</span>", re.DOTALL)

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
    "Accept-Encoding": "gzip",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("ticket-tracker")


def load_config(config_path: Path) -> dict[str, Any]:
    """Load JSON configuration from disk and apply optional NTFY_* env overrides."""
    with config_path.open("r", encoding="utf-8") as f:
        cfg = json.load(f)

    ntfy = cfg.setdefault("ntfy", {})
    env_topic = os.environ.get("NTFY_TOPIC", "").strip()
    env_server = os.environ.get("NTFY_SERVER", "").strip()
    if env_topic:
        ntfy["topic"] = env_topic
    elif isinstance(ntfy.get("topic"), str):
        ntfy["topic"] = ntfy["topic"].strip()
    if env_server:
        ntfy["server"] = env_server

    return cfg


def load_seen_state(state_path: Path) -> dict[str, dict[str, Any]]:
    """Load already-notified show IDs from disk."""
    if not state_path.exists():
        return {}
    try:
        with state_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception as exc:
        log.warning("Could not read state file %s (%s); starting fresh.", state_path, exc)
        return {}


def save_seen_state(state_path: Path, seen: dict[str, dict[str, Any]]) -> None:
    """Persist notified show IDs atomically."""
    tmp_path = state_path.with_suffix(".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(seen, f, indent=2, ensure_ascii=False)
    tmp_path.replace(state_path)


def fetch_html(url: str, timeout: int = 20) -> str:
    """Fetch a page as UTF-8 HTML, transparently handling gzip encoding."""
    req = urllib.request.Request(url, headers=DEFAULT_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding", "").lower() == "gzip":
            raw = gzip.decompress(raw)
        return raw.decode("utf-8", errors="replace")


def fetch_next_data(url: str, timeout: int = 20) -> dict[str, Any]:
    """Fetch a District cinema page and parse its embedded __NEXT_DATA__ JSON."""
    html = fetch_html(url, timeout=timeout)
    match = NEXT_DATA_RE.search(html)
    if not match:
        raise ValueError(f"__NEXT_DATA__ script tag not found at {url}")
    return json.loads(match.group(1))


def parse_server_state(next_data: dict[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
    """Extract available sessionDates and flat showtime records from __NEXT_DATA__."""
    page_props = next_data.get("props", {}).get("pageProps", {})
    server_state = page_props.get("data", {}).get("serverState", {})

    session_dates: list[str] = []
    shows: list[dict[str, Any]] = []

    for state_entry in server_state.values():
        if not isinstance(state_entry, dict):
            continue

        dates = state_entry.get("data", {}).get("sessionDates") or []
        for d in dates:
            if d not in session_dates:
                session_dates.append(d)

        for movie_block in state_entry.get("arrangedSessions") or []:
            movie_data = movie_block.get("data") or {}
            movie_name = (
                movie_block.get("entityName")
                or movie_data.get("label")
                or movie_data.get("name")
                or "Unknown Movie"
            )
            for session in movie_block.get("sessions") or []:
                show_date = session.get("showDate") or ""
                show_time = session.get("showTimeText") or session.get("showTimeLocal") or ""
                premium = (session.get("premiumLabel") or "").strip()
                screen_fmt = (session.get("scrnFmt") or "").strip()
                lang = (session.get("lang") or session.get("languageLabel") or "").strip()
                sid = str(session.get("sid") or f"{movie_name}|{show_date}|{show_time}|{premium}")
                shows.append(
                    {
                        "sid": sid,
                        "movie": movie_name,
                        "date": show_date,
                        "time": show_time,
                        "lang": lang,
                        "screen_format": screen_fmt,
                        "premium": premium,
                        "audi": session.get("audi") or "",
                        "avail": session.get("avail"),
                        "total": session.get("total"),
                        "seat_status": session.get("seatStatus") or "",
                    }
                )

    return session_dates, shows


def with_fromdate(url: str, date_str: str) -> str:
    """Attach or replace the `fromdate` query parameter on a District cinema URL."""
    parts = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qs(parts.query)
    query["fromdate"] = [date_str]
    new_query = urllib.parse.urlencode(query, doseq=True)
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, new_query, parts.fragment)
    )


def fetch_all_theatre_shows(
    theatre_url: str, extra_dates: list[str]
) -> tuple[list[str], list[dict[str, Any]]]:
    """Fetch base page plus any additional sessionDates or target_dates."""
    base_data = fetch_next_data(theatre_url)
    session_dates, shows = parse_server_state(base_data)

    seen_sids = {s["sid"] for s in shows}
    already_loaded_dates = {s["date"] for s in shows if s["date"]}

    dates_to_fetch: list[str] = []
    for d in list(session_dates) + list(extra_dates):
        if d and d not in already_loaded_dates and d not in dates_to_fetch:
            dates_to_fetch.append(d)

    for d in dates_to_fetch:
        time.sleep(0.35)
        dated_url = with_fromdate(theatre_url, d)
        dated_data = fetch_next_data(dated_url)
        more_dates, more_shows = parse_server_state(dated_data)
        for md in more_dates:
            if md not in session_dates:
                session_dates.append(md)
        for s in more_shows:
            if s["sid"] not in seen_sids:
                seen_sids.add(s["sid"])
                shows.append(s)

    return session_dates, shows


def matches_filters(
    show: dict[str, Any], movie_keywords: list[str], format_keywords: list[str]
) -> bool:
    """Check whether a show matches configured movie and optional format keywords."""
    movie_lower = show["movie"].lower()
    if movie_keywords and not any(kw.lower() in movie_lower for kw in movie_keywords):
        return False

    if format_keywords:
        fmt_haystack = " ".join(
            [show.get("premium", ""), show.get("screen_format", ""), show.get("audi", "")]
        ).lower()
        if not any(fk.lower() in fmt_haystack for fk in format_keywords):
            return False

    return True


def send_ntfy(
    server: str,
    topic: str,
    title: str,
    message: str,
    click_url: str,
    priority: str = "urgent",
    tags: str = "ticket,rotating_light",
) -> None:
    """Send a push notification via ntfy."""
    endpoint = f"{server.rstrip('/')}/{urllib.parse.quote(topic)}"
    headers = {
        "Title": title.encode("ascii", "ignore").decode("ascii") or "Ticket Alert",
        "Priority": priority,
        "Tags": tags,
        "Click": click_url,
        "Content-Type": "text/plain; charset=utf-8",
    }
    req = urllib.request.Request(
        endpoint,
        data=message.encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        if resp.status >= 400:
            raise RuntimeError(f"ntfy returned HTTP {resp.status}")


def format_show_line(show: dict[str, Any]) -> str:
    """Format a single showtime into a compact readable line."""
    tags = [x for x in [show["lang"], show["screen_format"], show["premium"]] if x]
    tag_str = f" [{' | '.join(tags)}]" if tags else ""
    avail = (
        f" ({show['avail']}/{show['total']} avail)"
        if show.get("avail") is not None and show.get("total") is not None
        else ""
    )
    return f"• {show['date']} {show['time']}{tag_str}{avail}"


def extract_cinema_name(anchor_html: str) -> str:
    """Extract a clean cinema name from a District directory anchor tag."""
    span_match = FIRST_SPAN_RE.search(anchor_html)
    raw = span_match.group(1) if span_match else re.sub(r"<[^>]+>", " ", anchor_html)
    return re.sub(r"\s+", " ", html_lib.unescape(raw)).strip()


def discover_theatres(
    rules: list[dict[str, Any]],
    known_urls: set[str],
    seen: dict[str, dict[str, Any]],
    state_path: Path,
    ntfy_cfg: dict[str, Any],
    movie_keywords: list[str],
    list_current: bool = False,
) -> list[dict[str, str]]:
    """Scan District city cinema directory pages for newly listed theatres."""
    discovered: list[dict[str, str]] = []
    if not rules:
        return discovered

    by_dir: dict[str, list[dict[str, Any]]] = {}
    for rule in rules:
        dir_url = rule.get("directory_url", "").strip()
        if dir_url:
            by_dir.setdefault(dir_url, []).append(rule)

    for dir_url, dir_rules in by_dir.items():
        try:
            html = fetch_html(dir_url, timeout=25)
        except Exception as exc:
            log.warning("Directory %s -> fetch error: %s", dir_url, exc)
            continue

        entries: list[tuple[str, str]] = []
        seen_hrefs: set[str] = set()
        for href, inner in CINEMA_LINK_RE.findall(html):
            if href not in seen_hrefs:
                seen_hrefs.add(href)
                entries.append((href, extract_cinema_name(inner)))

        for rule in dir_rules:
            rule_name = rule.get("name", "Discovered Theatre")
            all_kws = [k.lower() for k in rule.get("match_all_keywords", []) if k]
            any_kws = [k.lower() for k in rule.get("match_any_keywords", []) if k]
            excl_kws = [k.lower() for k in rule.get("exclude_keywords", []) if k]
            matches: list[tuple[str, str]] = []

            for href, cname in entries:
                hay = f"{href} {cname}".lower()
                if all_kws and not all(k in hay for k in all_kws):
                    continue
                if any_kws and not any(k in hay for k in any_kws):
                    continue
                if excl_kws and any(k in hay for k in excl_kws):
                    continue
                matches.append((href, cname))

            if not matches:
                if list_current:
                    print(f"\n=== {rule_name} (Auto-Discovery) ===")
                    print(f"  Not yet listed on {dir_url} ({len(entries)} cinemas scanned).")
                else:
                    log.info(
                        "%s (auto-discovery): not yet listed on District (%d Chennai cinemas scanned)",
                        rule_name,
                        len(entries),
                    )
                continue

            for href, cname in matches:
                if href not in known_urls:
                    known_urls.add(href)
                    discovered.append({"name": cname, "url": href})

                listed_key = f"theatre_listed|{href}"
                if not list_current and rule.get("notify_when_listed") and listed_key not in seen:
                    try:
                        send_ntfy(
                            server=ntfy_cfg["server"],
                            topic=ntfy_cfg["topic"],
                            title=f"NEW THEATRE LIVE: {cname}",
                            message=(
                                f"{cname} just went live on District!\n"
                                f"Now tracking it automatically for {movie_keywords}.\n\n"
                                f"Open: {href}"
                            ),
                            click_url=href,
                            priority=ntfy_cfg.get("priority", "urgent"),
                            tags="movie_camera,tada",
                        )
                        seen[listed_key] = {
                            "theatre": cname,
                            "url": href,
                            "notified_at": datetime.now().isoformat(timespec="seconds"),
                        }
                        save_seen_state(state_path, seen)
                        log.info("Sent ntfy alert for newly listed theatre: %s", cname)
                    except Exception as exc:
                        log.error("Failed to send new-theatre alert for %s: %s", cname, exc)

    return discovered


def run_check_cycle(
    config: dict[str, Any],
    seen: dict[str, dict[str, Any]],
    state_path: Path,
    list_current: bool = False,
) -> int:
    """Check all configured theatres once and notify on newly discovered matches."""
    ntfy_cfg = config["ntfy"]
    movie_keywords = config.get("movie_keywords", [])
    format_keywords = config.get("format_keywords", [])
    target_dates = config.get("target_dates", [])
    new_matches_count = 0

    theatres = list(config.get("theatres", []))
    known_urls = {t["url"] for t in theatres if t.get("url")}
    discovered = discover_theatres(
        config.get("theatre_discovery", []),
        known_urls,
        seen,
        state_path,
        ntfy_cfg,
        movie_keywords,
        list_current=list_current,
    )
    theatres.extend(discovered)

    for theatre in theatres:
        name = theatre["name"]
        url = theatre["url"]
        try:
            session_dates, shows = fetch_all_theatre_shows(url, target_dates)
        except urllib.error.HTTPError as exc:
            log.warning("%s -> HTTP %s (%s)", name, exc.code, exc.reason)
            continue
        except Exception as exc:
            log.warning("%s -> fetch error: %s", name, exc)
            continue

        if list_current:
            print(f"\n=== {name} ===")
            print(f"Available dates: {session_dates or 'None listed yet'}")
            if not shows:
                print("  No shows currently listed.")
            else:
                for s in shows:
                    print(f"  {s['movie']} -> {format_show_line(s)}")
            continue

        matched = [s for s in shows if matches_filters(s, movie_keywords, format_keywords)]
        log.info(
            "%s: %d total show(s) across dates %s, %d match(es)",
            name,
            len(shows),
            session_dates or "[]",
            len(matched),
        )

        fresh_shows: list[dict[str, Any]] = []
        for s in matched:
            unique_key = f"{url}|{s['sid']}"
            if unique_key not in seen:
                fresh_shows.append(s)

        if fresh_shows:
            new_matches_count += len(fresh_shows)
            movie_titles = sorted({s["movie"] for s in fresh_shows})
            title = f"TICKETS OPEN: {', '.join(movie_titles)} @ {name}"
            lines = [f"{s['movie']}\n{format_show_line(s)}" for s in fresh_shows[:12]]
            if len(fresh_shows) > 12:
                lines.append(f"...and {len(fresh_shows) - 12} more show(s).")
            lines.append(f"\nBook now: {url}")
            body = "\n".join(lines)

            try:
                send_ntfy(
                    server=ntfy_cfg["server"],
                    topic=ntfy_cfg["topic"],
                    title=title,
                    message=body,
                    click_url=url,
                    priority=ntfy_cfg.get("priority", "urgent"),
                )
                log.info("Sent ntfy alert for %d new show(s) at %s!", len(fresh_shows), name)
                now_iso = datetime.now().isoformat(timespec="seconds")
                for s in fresh_shows:
                    seen[f"{url}|{s['sid']}"] = {
                        "theatre": name,
                        "movie": s["movie"],
                        "date": s["date"],
                        "time": s["time"],
                        "premium": s["premium"],
                        "notified_at": now_iso,
                    }
                save_seen_state(state_path, seen)
            except Exception as exc:
                log.error("Failed to send ntfy alert for %s: %s", name, exc)

    return new_matches_count


def main() -> int:
    parser = argparse.ArgumentParser(description="District.in Ticket Tracker with ntfy alerts")
    parser.add_argument(
        "--config",
        default="config.json",
        help="Path to config JSON (default: config.json)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single check cycle and exit",
    )
    parser.add_argument(
        "--list-current",
        action="store_true",
        help="Print all currently listed shows at configured theatres and exit",
    )
    parser.add_argument(
        "--test-notify",
        action="store_true",
        help="Send a test ntfy push notification to your phone and exit",
    )
    args = parser.parse_args()

    config_path = Path(args.config).resolve()
    config = load_config(config_path)
    state_path = (config_path.parent / config.get("state_file", "seen_shows.json")).resolve()
    ntfy_cfg = config["ntfy"]

    if args.test_notify:
        sample_url = config["theatres"][0]["url"] if config.get("theatres") else "https://www.district.in"
        send_ntfy(
            server=ntfy_cfg["server"],
            topic=ntfy_cfg["topic"],
            title="Ticket Tracker Test Alert",
            message=(
                f"ntfy is connected! Watching for {config.get('movie_keywords')} "
                f"at {len(config.get('theatres', []))} theatre(s)."
            ),
            click_url=sample_url,
            priority=ntfy_cfg.get("priority", "urgent"),
            tags="white_check_mark,ticket",
        )
        log.info("Test notification sent to %s/%s", ntfy_cfg["server"], ntfy_cfg["topic"])
        return 0

    seen = load_seen_state(state_path)

    if args.list_current:
        run_check_cycle(config, seen, state_path, list_current=True)
        return 0

    if args.once:
        run_check_cycle(config, seen, state_path)
        return 0

    base_interval = max(15, int(config.get("poll_interval_seconds", 45)))
    jitter = max(0, int(config.get("jitter_seconds", 10)))

    log.info(
        "Started watching %s across %d theatre(s). ntfy topic: %s/%s",
        config.get("movie_keywords"),
        len(config.get("theatres", [])),
        ntfy_cfg["server"],
        ntfy_cfg["topic"],
    )

    while True:
        run_check_cycle(config, seen, state_path)
        sleep_for = base_interval + random.randint(-min(jitter, base_interval - 10), jitter)
        time.sleep(max(10, sleep_for))


if __name__ == "__main__":
    sys.exit(main())
