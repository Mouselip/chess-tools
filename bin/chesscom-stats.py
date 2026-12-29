#!/usr/bin/env python3
# ==============================================================================
# Script:      chesscom-stats.py
# Version:     1.3.0
# Author:      Tyrin R. Price
# Copyright:   Copyright (C) 2026 Tyrin R. Price
# License:     GNU General Public License v3.0 or later (GPL-3.0-or-later)
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# ==============================================================================

"""
Fetches player archive data directly from the Chess.com Public API and tallies
Win/Draw/Loss stats, Score (W + 0.5 * D) with Score %, player rating range
(Low and Peak), and opponent rating summaries (Average, Lowest, and Peak with
opponent names and W/L/D records) across chronological yearly totals and
All Time / YTD / 90d / 30d / 7d windows (or custom date ranges), with
optional rating-category filtering, rated-only filtering, and log file output.
"""

version = "1.3.0"

import argparse
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone

# Enforce IPv4-only name resolution for all outbound connections
_orig_getaddrinfo = socket.getaddrinfo


def _ipv4_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    return _orig_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)


socket.getaddrinfo = _ipv4_getaddrinfo

# Chess.com API requires a custom User-Agent header
HEADERS = {
    'User-Agent': "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0"
}

# Chess.com result codes mapped to outcome types
WIN_RESULTS = {'win'}
DRAW_RESULTS = {'stalemate', 'agreed', 'repetition', 'insufficient', '50move', 'timevsinsufficient'}
TIME_CLASSES = ["daily", "bullet", "blitz", "rapid"]


def fetch_json(url):
    """Utility to fetch JSON from Chess.com API with retry/rate-limit support."""
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req) as response:
            return json.loads(response.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        elif e.code == 429:
            time.sleep(2)
            return fetch_json(url)
        else:
            print(f"HTTP Error {e.code} while fetching {url}", file=sys.stderr)
            return None
    except Exception as e:
        print(f"Error fetching {url}: {e}", file=sys.stderr)
        return None


def classify_game(time_control):
    """Classify game matching the cc_archive_splitter logic."""
    tc = str(time_control).strip() if time_control else ""

    if not tc or tc in ("-", "?"):
        return None

    try:
        if tc.startswith("1/"):
            return "daily"

        if "+" in tc:
            base, inc = map(int, tc.split("+")[:2])
        else:
            base = int(tc)
            inc = 0

        estimated = base + 40 * inc

        if estimated < 180:
            return "bullet"
        elif estimated < 600:
            return "blitz"
        else:
            return "rapid"

    except Exception:
        return None


def parse_categories_arg(cat_str):
    """Parse a comma-separated list of rating categories (daily, bullet, blitz, rapid)."""
    parts = [p.strip().lower() for p in cat_str.split(",") if p.strip()]
    if not parts:
        raise argparse.ArgumentTypeError(
            "Category list cannot be empty. Valid categories: daily, bullet, blitz, rapid"
        )

    invalid = [p for p in parts if p not in TIME_CLASSES]
    if invalid:
        raise argparse.ArgumentTypeError(
            f"Invalid category '{', '.join(invalid)}'. Valid categories: daily, bullet, blitz, rapid"
        )

    # Deduplicate while preserving canonical TIME_CLASSES order
    selected = set(parts)
    return [tc for tc in TIME_CLASSES if tc in selected]


def parse_date_arg(date_str, is_end=False):
    """Parse YYYY-MM-DD into a UTC datetime at start or end of day."""
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        if is_end:
            dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
        return dt
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"Invalid date '{date_str}'. Expected format: YYYY-MM-DD"
        )


def archive_in_range(archive_url, start_dt, end_dt):
    """Check if a monthly archive URL (/YYYY/MM) overlaps [start_dt, end_dt]."""
    if not start_dt and not end_dt:
        return True

    parts = archive_url.rstrip('/').split('/')
    try:
        year = int(parts[-2])
        month = int(parts[-1])
    except (ValueError, IndexError):
        return True

    month_start = datetime(year, month, 1, tzinfo=timezone.utc)
    if month == 12:
        next_month = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        next_month = datetime(year, month + 1, 1, tzinfo=timezone.utc)
    month_end = next_month - timedelta(microseconds=1)

    if start_dt and month_end < start_dt:
        return False
    if end_dt and month_start > end_dt:
        return False
    return True


def build_log_filename(player, now):
    """Generate the log filename using a YYMMDD timestamp."""
    return f"{player}_chesscom-stats_{now.strftime('%y%m%d')}.txt"


def new_bucket():
    """Create a fresh stats bucket for a single time control."""
    return {
        'W': 0,
        'D': 0,
        'L': 0,
        'player_ratings': [],  # list of int
        'opponents': []        # list of (opp_username, opp_rating, outcome)
    }


def record_game(bucket, game):
    """Add a single parsed game to a stats bucket."""
    bucket[game['outcome']] += 1
    if game['player_rating'] is not None:
        bucket['player_ratings'].append(game['player_rating'])
    if game['opp_rating'] is not None:
        bucket['opponents'].append(
            (game['opp_username'], game['opp_rating'], game['outcome'])
        )


def calculate_stats(bucket):
    """Calculates W, D, L, Total, Raw Score (W + 0.5*D), and Score Percentage."""
    wins = bucket['W']
    draws = bucket['D']
    losses = bucket['L']
    total = wins + draws + losses

    if total == 0:
        return 0, 0, 0, 0, 0.0, 0.0

    raw_score = wins + (0.5 * draws)
    score_pct = (raw_score / total) * 100
    return wins, draws, losses, total, raw_score, score_pct


def summarize_extreme_opponents(opponents, target_rating):
    """
    For all games at target_rating, group by opponent (case-insensitive key,
    preserving latest display casing) and tally player's W/L/D against each.
    Returns (total_games_at_rating, list of (display_name, {'W': int, 'L': int, 'D': int})).
    """
    matching = [
        (name, outcome) for name, rating, outcome in opponents if rating == target_rating
    ]
    tallies = {}
    for name, outcome in matching:
        key = name.lower()
        if key not in tallies:
            tallies[key] = {'name': name, 'W': 0, 'L': 0, 'D': 0}
        tallies[key]['name'] = name
        tallies[key][outcome] += 1

    results = [(entry['name'], entry) for entry in tallies.values()]
    return len(matching), results


def format_extreme_lines(label, target_rating, opponents, label_width=20):
    """Format Opp Low or Opp Peak lines with opponent name(s) and W/L/D."""
    total_at_rating, opp_entries = summarize_extreme_opponents(opponents, target_rating)
    prefix = f"    {label} {target_rating}"
    padded_prefix = f"{prefix:<{label_width}}"
    indent_blank = " " * label_width

    lines = []
    for idx, (opp_name, rec) in enumerate(opp_entries):
        if total_at_rating == 1:
            rec_str = f"({rec['W'] and 'W' or (rec['L'] and 'L' or 'D')})"
        else:
            rec_str = f"({rec['W']}W-{rec['L']}L-{rec['D']}D)"

        lead = padded_prefix if idx == 0 else indent_blank
        lines.append(f"{lead}| {opp_name} {rec_str}")

    return lines


def process_player_archives(
    player_name,
    start_dt=None,
    end_dt=None,
    rated_only=False,
    allowed_classes=None,
):
    """
    Retrieves monthly archives for a player and processes game records.
    Returns (parsed_games, display_player_name).
    """
    player_lower = player_name.lower()
    display_player = player_name
    target_classes = allowed_classes if allowed_classes is not None else TIME_CLASSES

    archives_url = f"https://api.chess.com/pub/player/{player_lower}/games/archives"
    print(f"Fetching archive index for '{player_name}'...")
    archives_data = fetch_json(archives_url)

    if not archives_data or 'archives' not in archives_data:
        print(f"Error: Player '{player_name}' not found or has no game archives.")
        sys.exit(1)

    all_urls = archives_data['archives']
    archive_urls = [u for u in all_urls if archive_in_range(u, start_dt, end_dt)]
    total_months = len(archive_urls)

    if total_months == 0:
        print("No monthly archives fall within the specified date range.\n")
        return [], display_player

    print(f"Found {total_months} matching monthly archive(s). Processing games...\n")

    parsed_games = []

    for idx, url in enumerate(archive_urls, 1):
        print(f"\rFetching month {idx}/{total_months}...", end="", flush=True)
        month_data = fetch_json(url)

        if not month_data or 'games' not in month_data:
            continue

        for game in month_data['games']:
            if rated_only and not game.get('rated', False):
                continue

            time_control = game.get('time_control')
            kind = classify_game(time_control)

            if not kind or kind not in target_classes:
                continue

            end_timestamp = game.get('end_time')
            if not end_timestamp:
                continue

            game_date = datetime.fromtimestamp(end_timestamp, tz=timezone.utc)

            if start_dt and game_date < start_dt:
                continue
            if end_dt and game_date > end_dt:
                continue

            white = game.get('white', {})
            black = game.get('black', {})

            if white.get('username', '').lower() == player_lower:
                me = white
                opp = black
            elif black.get('username', '').lower() == player_lower:
                me = black
                opp = white
            else:
                continue

            if me.get('username'):
                display_player = me['username']

            res = me.get('result', '')
            if res in WIN_RESULTS:
                outcome = 'W'
            elif res in DRAW_RESULTS:
                outcome = 'D'
            else:
                outcome = 'L'

            raw_player_rating = me.get('rating')
            try:
                player_rating = int(raw_player_rating) if raw_player_rating is not None else None
            except (ValueError, TypeError):
                player_rating = None

            opp_username = opp.get('username') or 'Unknown'
            raw_opp_rating = opp.get('rating')
            try:
                opp_rating = int(raw_opp_rating) if raw_opp_rating is not None else None
            except (ValueError, TypeError):
                opp_rating = None

            parsed_games.append({
                'date': game_date,
                'outcome': outcome,
                'time_class': kind,
                'player_rating': player_rating,
                'opp_username': opp_username,
                'opp_rating': opp_rating,
            })

    print("\nProcessing complete!\n")
    return parsed_games, display_player


def main() -> int:
    script_name = os.path.basename(__file__)
    print(f"{script_name} {version}")

    parser = argparse.ArgumentParser(
        description="Fetch Chess.com archives and tally WDL, Score, and rating stats."
    )
    parser.add_argument("player", help="Chess.com username")
    parser.add_argument(
        "-c",
        "--category",
        type=parse_categories_arg,
        default=None,
        metavar="CATEGORIES",
        help="Comma-separated rating categories to include (daily,bullet,blitz,rapid)",
    )
    parser.add_argument(
        "--start",
        type=lambda s: parse_date_arg(s, is_end=False),
        help="Start date inclusive (YYYY-MM-DD, UTC)",
    )
    parser.add_argument(
        "--end",
        type=lambda s: parse_date_arg(s, is_end=True),
        help="End date inclusive (YYYY-MM-DD, UTC)",
    )
    parser.add_argument(
        "--days",
        type=int,
        help="Limit analysis to the last N days (UTC)",
    )
    parser.add_argument(
        "-r",
        "--rated",
        action="store_true",
        help="Include rated games only",
    )
    parser.add_argument(
        "-l",
        "--log",
        action="store_true",
        help="Save report to a log file (<player>_chesscom-stats_<YYMMDD>.txt)",
    )
    parser.add_argument(
        "-v", "--version", action="version", version=f"%(prog)s {version}"
    )

    if len(sys.argv) == 1:
        parser.print_help(sys.stderr)
        return 1

    args = parser.parse_args()

    if args.days is not None and (args.start is not None or args.end is not None):
        parser.error("--days cannot be combined with --start or --end.")
    if args.days is not None and args.days <= 0:
        parser.error("--days must be a positive integer.")

    now = datetime.now(timezone.utc)
    start_dt = args.start
    end_dt = args.end
    custom_range = False

    if args.days is not None:
        start_dt = now - timedelta(days=args.days)
        end_dt = now
        custom_range = True
    elif start_dt is not None or end_dt is not None:
        custom_range = True

    if start_dt and end_dt and start_dt > end_dt:
        parser.error("--start date cannot be after --end date.")

    player = args.player.strip()
    if not player:
        parser.error("player username cannot be empty.")

    allowed_classes = args.category if args.category is not None else TIME_CLASSES

    games, display_player = process_player_archives(
        player,
        start_dt=start_dt,
        end_dt=end_dt,
        rated_only=args.rated,
        allowed_classes=allowed_classes,
    )

    if not games:
        print(f"No games found for player '{player}'.")
        return 0

    # Format layout widths
    W_CLASS = 18
    W_WIN = 6
    W_DRAW = 6
    W_LOSS = 6
    W_TOT = 8
    W_SCORE = 16
    TOTAL_WIDTH = W_CLASS + W_WIN + W_DRAW + W_LOSS + W_TOT + W_SCORE + 15

    player_rating_label = f"    {display_player} Rating:"
    LABEL_COL = max(19, len(player_rating_label) + 1)

    filter_notes = []
    if args.category is not None:
        filter_notes.append(", ".join(c.capitalize() for c in allowed_classes))
    if args.rated:
        filter_notes.append("Rated Only")
    filter_tag = f" ({'; '.join(filter_notes)})" if filter_notes else ""

    report_lines = [
        "=" * TOTAL_WIDTH,
        f"  CHESS.COM STATS SUMMARY FOR: {display_player}{filter_tag}",
        "=" * TOTAL_WIDTH,
    ]

    def build_section(section_label, tc_dict):
        active_classes = [
            tc for tc in allowed_classes
            if (tc_dict[tc]['W'] + tc_dict[tc]['D'] + tc_dict[tc]['L']) > 0
        ]
        if not active_classes:
            return []

        lines = [
            "",
            section_label,
            "-" * TOTAL_WIDTH,
            (
                f"{'':<{W_CLASS}} | {'Win':>{W_WIN}} | {'Draw':>{W_DRAW}} | "
                f"{'Loss':>{W_LOSS}} | {'Total':>{W_TOT}} | {'Score (%)':>{W_SCORE}}"
            ),
            "-" * TOTAL_WIDTH,
        ]

        for tc in active_classes:
            bucket = tc_dict[tc]
            w, d, l, total, score, score_pct = calculate_stats(bucket)
            score_str = f"{score:.1f} ({score_pct:.1f}%)"
            lines.append(
                f"  {tc.capitalize():<{W_CLASS - 2}} | {w:>{W_WIN}} | {d:>{W_DRAW}} | "
                f"{l:>{W_LOSS}} | {total:>{W_TOT}} | {score_str:>{W_SCORE}}"
            )

            p_ratings = bucket['player_ratings']
            if p_ratings:
                p_low = min(p_ratings)
                p_peak = max(p_ratings)
                lines.append(f"{player_rating_label:<{LABEL_COL}}| Low: {p_low} | Peak: {p_peak}")
            else:
                lines.append(f"{player_rating_label:<{LABEL_COL}}| N/A")

            opponents = bucket['opponents']
            if opponents:
                ratings = [r for _, r, _ in opponents]
                low_rating = min(ratings)
                peak_rating = max(ratings)
                avg_rating = round(sum(ratings) / len(ratings))

                lines.append(f"    Opp Avg:  {avg_rating}")
                lines.extend(
                    format_extreme_lines("Opp Low:", low_rating, opponents, LABEL_COL)
                )
                lines.extend(
                    format_extreme_lines("Opp Peak:", peak_rating, opponents, LABEL_COL)
                )
            else:
                lines.append(f"{'    Opp Rating:':<{LABEL_COL}}| N/A")

        return lines

    if custom_range:
        if args.days is not None:
            range_label = (
                f"Last {args.days} Days "
                f"({start_dt.strftime('%Y-%m-%d')} to {end_dt.strftime('%Y-%m-%d')} UTC)"
            )
        else:
            s_str = start_dt.strftime('%Y-%m-%d') if start_dt else "Beginning"
            e_str = end_dt.strftime('%Y-%m-%d') if end_dt else "Present"
            range_label = f"Date Range: {s_str} to {e_str} (UTC)"

        range_stats = {tc: new_bucket() for tc in allowed_classes}
        yearly_stats = defaultdict(lambda: {tc: new_bucket() for tc in allowed_classes})

        for game in games:
            tc = game['time_class']
            record_game(range_stats[tc], game)
            record_game(yearly_stats[game['date'].year][tc], game)

        if len(yearly_stats) > 1:
            report_lines.extend([
                "",
                "=" * TOTAL_WIDTH,
                "  YEARLY BREAKDOWN (WITHIN RANGE)",
                "=" * TOTAL_WIDTH,
            ])
            for year in sorted(yearly_stats.keys()):
                report_lines.extend(build_section(str(year), yearly_stats[year]))

            report_lines.extend([
                "",
                "",
                "=" * TOTAL_WIDTH,
                "  RANGE SUMMARY",
                "=" * TOTAL_WIDTH,
            ])

        report_lines.extend(build_section(range_label, range_stats))
    else:
        d7 = now - timedelta(days=7)
        d30 = now - timedelta(days=30)
        d90 = now - timedelta(days=90)
        ytd_start = datetime(now.year, 1, 1, tzinfo=timezone.utc)

        timeframes = ["All Time", "Year to Date", "90 Days", "30 Days", "7 Days"]
        stats = {tf: {tc: new_bucket() for tc in allowed_classes} for tf in timeframes}
        stats["Yearly"] = defaultdict(lambda: {tc: new_bucket() for tc in allowed_classes})

        for game in games:
            gdate = game['date']
            tc = game['time_class']
            year = gdate.year

            record_game(stats["All Time"][tc], game)
            if gdate >= ytd_start:
                record_game(stats["Year to Date"][tc], game)
            if gdate >= d90:
                record_game(stats["90 Days"][tc], game)
            if gdate >= d30:
                record_game(stats["30 Days"][tc], game)
            if gdate >= d7:
                record_game(stats["7 Days"][tc], game)

            record_game(stats["Yearly"][year][tc], game)

        if stats["Yearly"]:
            report_lines.extend([
                "",
                "=" * TOTAL_WIDTH,
                "  YEARLY BREAKDOWN",
                "=" * TOTAL_WIDTH,
            ])

            for year in sorted(stats["Yearly"].keys()):
                report_lines.extend(build_section(str(year), stats["Yearly"][year]))

        report_lines.extend([
            "",
            "",
            "=" * TOTAL_WIDTH,
            "  CUMULATIVE & ROLLING SUMMARIES",
            "=" * TOTAL_WIDTH,
        ])

        for window in timeframes:
            report_lines.extend(build_section(window, stats[window]))

    report_text = "\n".join(report_lines) + "\n"
    print("\n" + report_text)

    if args.log:
        log_filename = build_log_filename(display_player, now)
        try:
            with open(log_filename, "w", encoding="utf-8") as f:
                f.write(report_text)
            print(f"Log saved to: {log_filename}")
        except OSError as e:
            print(f"Error saving log to '{log_filename}': {e}", file=sys.stderr)
            return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
