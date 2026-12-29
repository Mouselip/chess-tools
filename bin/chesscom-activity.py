#!/usr/bin/env python3
# chesscom-activity.py — Analyze Chess.com monthly archive activity and dormancy gaps.
# Copyright (C) 2026 Tyrin R. Price
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

import argparse
import calendar
import datetime
import json
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

VERSION = "1.0.1"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0"
TIME_CLASSES = ("bullet", "blitz", "rapid", "daily")


def force_ipv4() -> None:
    """Restrict socket resolution to IPv4 (AF_INET) only."""
    orig_getaddrinfo = socket.getaddrinfo

    def ipv4_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        return orig_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)

    socket.getaddrinfo = ipv4_getaddrinfo


def fetch_json(url: str, retries: int = 3) -> dict:
    """Fetch JSON from Chess.com PubAPI with 429 and socket timeout retry handling."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise ValueError(f"Resource not found (404): {url}") from exc
            if exc.code == 429 and attempt < retries:
                time.sleep(2.0 * attempt)
                continue
            raise RuntimeError(f"HTTP {exc.code} fetching {url}") from exc
        except (urllib.error.URLError, TimeoutError, socket.timeout) as exc:
            if attempt < retries:
                time.sleep(2.0 * attempt)
                continue
            reason = getattr(exc, "reason", str(exc))
            raise RuntimeError(f"Network/timeout error fetching {url}: {reason}") from exc
    raise RuntimeError(f"Failed to fetch {url} after {retries} attempts")


def month_to_index(ym: str) -> int:
    """Convert 'YYYY-MM' into a linear integer month index."""
    year, month = map(int, ym.split("-"))
    return year * 12 + (month - 1)


def index_to_month(idx: int) -> str:
    """Convert a linear integer month index back into 'YYYY-MM'."""
    year = idx // 12
    month = (idx % 12) + 1
    return f"{year:04d}-{month:02d}"


def format_account_age(joined_dt: datetime.datetime, now_dt: datetime.datetime) -> str:
    """
    Calculate exact calendar years, months, and days between joined_dt and now_dt.
    Includes years if >= 1, months if > 1, and days always.
    """
    start = joined_dt.date()
    end = now_dt.date()
    if end < start:
        return "0 days"

    years = end.year - start.year
    months = end.month - start.month
    days = end.day - start.day

    if days < 0:
        months -= 1
        prev_month = end.month - 1 or 12
        prev_year = end.year if end.month > 1 else end.year - 1
        days_in_prev = calendar.monthrange(prev_year, prev_month)[1]
        days += days_in_prev

    if months < 0:
        years -= 1
        months += 12

    parts = []
    if years >= 1:
        parts.append(f"{years} year" if years == 1 else f"{years} years")
    if months > 1:
        parts.append(f"{months} months")
    parts.append(f"{days} day" if days == 1 else f"{days} days")

    return ", ".join(parts)


def format_duration(months: int) -> str:
    """Format month count with year/month breakdown when >= 12 months."""
    if months < 12:
        return f"{months} inactive months" if months != 1 else "1 inactive month"
    years, rem = divmod(months, 12)
    if rem == 0:
        return f"{months} inactive months ({years}y)"
    return f"{months} inactive months ({years}y {rem}m)"


def find_gaps(start_idx: int, end_idx: int, active_indices: set[int]) -> list[tuple[int, int, int]]:
    """
    Find contiguous ranges [gap_start, gap_end] of months NOT in active_indices
    within [start_idx, end_idx] inclusive.
    Returns list of (gap_start_idx, gap_end_idx, length_in_months).
    """
    gaps = []
    cur_start = None
    for idx in range(start_idx, end_idx + 1):
        if idx not in active_indices:
            if cur_start is None:
                cur_start = idx
        else:
            if cur_start is not None:
                gaps.append((cur_start, idx - 1, idx - cur_start))
                cur_start = None
    if cur_start is not None:
        gaps.append((cur_start, end_idx, end_idx - cur_start + 1))
    return gaps


def print_progress(current: int, total: int, label: str) -> None:
    """Render an inline terminal progress indicator on stderr."""
    width = 28
    filled = int(width * current / total) if total else width
    bar = "#" * filled + "-" * (width - filled)
    sys.stderr.write(f"\rFetching archives [{bar}] {current}/{total} ({label})")
    sys.stderr.flush()
    if current == total:
        sys.stderr.write("\n")


def main() -> int:
    print(f"chesscom-activity.py v{VERSION} | Copyright (C) 2026 Tyrin R. Price (GPL-3.0)", file=sys.stderr)

    parser = argparse.ArgumentParser(
        description="Analyze Chess.com monthly archive activity and gaps."
    )
    parser.add_argument("username", help="Chess.com username to inspect")

    if len(sys.argv) == 1:
        parser.print_help()
        return 0

    args = parser.parse_args()

    force_ipv4()

    username = args.username.strip().lower()
    encoded_user = urllib.parse.quote(username)

    try:
        profile = fetch_json(f"https://api.chess.com/pub/player/{encoded_user}")
        archives_data = fetch_json(f"https://api.chess.com/pub/player/{encoded_user}/games/archives")
    except (ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    joined_ts = profile.get("joined")
    if not joined_ts:
        print("Error: Could not determine account join date.", file=sys.stderr)
        return 1

    joined_dt = datetime.datetime.fromtimestamp(joined_ts, tz=datetime.timezone.utc)
    joined_ym = f"{joined_dt.year:04d}-{joined_dt.month:02d}"

    now_dt = datetime.datetime.now(tz=datetime.timezone.utc)
    current_ym = f"{now_dt.year:04d}-{now_dt.month:02d}"

    archive_urls: list[str] = archives_data.get("archives", [])
    monthly_counts: dict[str, dict[str, int]] = {}

    total_archives = len(archive_urls)
    for idx, url in enumerate(archive_urls, start=1):
        parts = url.rstrip("/").split("/")
        ym = f"{parts[-2]}-{parts[-1]}"
        print_progress(idx, total_archives, ym)

        try:
            month_json = fetch_json(url)
        except RuntimeError as exc:
            print(f"\nWarning: {exc}", file=sys.stderr)
            continue

        counts = {tc: 0 for tc in TIME_CLASSES}
        for game in month_json.get("games", []):
            tc = game.get("time_class")
            if tc in counts:
                counts[tc] += 1

        if sum(counts.values()) > 0:
            monthly_counts[ym] = counts

        time.sleep(0.05)

    start_idx = month_to_index(joined_ym)
    end_idx = month_to_index(current_ym)
    total_span_months = (end_idx - start_idx) + 1

    sorted_active_yms = sorted(monthly_counts.keys())
    active_indices = {month_to_index(ym) for ym in sorted_active_yms}

    totals = {tc: sum(c[tc] for c in monthly_counts.values()) for tc in TIME_CLASSES}
    played_tcs = [tc for tc in TIME_CLASSES if totals[tc] > 0]

    first_game_ym = sorted_active_yms[0] if sorted_active_yms else "None"
    last_game_ym = sorted_active_yms[-1] if sorted_active_yms else "None"
    active_month_count = len(sorted_active_yms)
    inactive_month_count = total_span_months - active_month_count
    age_str = format_account_age(joined_dt, now_dt)

    print()
    print(f"Account: {profile.get('username', username)}")
    print(f"Joined:  {joined_ym}  |  First Game: {first_game_ym}  |  Last Game: {last_game_ym}")
    print(f"Age:     {age_str} ({active_month_count} active, {inactive_month_count} inactive months)")

    overall_gaps = find_gaps(start_idx, end_idx, active_indices)
    print("\nOverall Account:")
    if not overall_gaps:
        print("  None")
    else:
        for g_start, g_end, g_len in overall_gaps:
            ongoing = " (ongoing)" if g_end == end_idx else ""
            print(f"  {index_to_month(g_start)} to {index_to_month(g_end)} : {format_duration(g_len)}{ongoing}")

    for tc in played_tcs:
        tc_active = {month_to_index(ym) for ym, c in monthly_counts.items() if c[tc] > 0}
        tc_active_count = len(tc_active)
        total_pct = round((tc_active_count / total_span_months) * 100) if total_span_months else 0
        print(f"\n{tc.capitalize()} ({totals[tc]} games):")
        tc_gaps = find_gaps(start_idx, end_idx, tc_active)
        if not tc_gaps:
            print("  None")
        else:
            for g_start, g_end, g_len in tc_gaps:
                ongoing = " (ongoing)" if g_end == end_idx else ""
                print(
                    f"  {index_to_month(g_start)} to {index_to_month(g_end)} : "
                    f"{format_duration(g_len)}{ongoing}"
                )
        print(
            f"  Active {tc.capitalize()}: {tc_active_count} of {active_month_count} active months "
            f"({total_pct}% of {total_span_months} total months)"
        )

    return 0


if __name__ == "__main__":
    sys.exit(main())
