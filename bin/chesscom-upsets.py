#!/usr/bin/env python3
# ==============================================================================
# Script:      chesscom-upsets.py
# Version:     1.2.0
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
Fetches player archive data directly from the Chess.com Public API and reports
games lost against lower-rated opponents where the target player had greater
than a specified Elo expected score probability (default: 75%, ~191 rating
points), including opponent membership/account status checks, tournament
indicators, chronological sorting, category/date/rated filters, and optional
log and PGN file output.
"""

version = "1.2.0"

import argparse
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request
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


def expected_score(player_rating, opp_rating):
    """Calculate standard Elo expected score probability for player vs. opponent."""
    return 1.0 / (1.0 + 10.0 ** ((opp_rating - player_rating) / 400.0))


def is_tournament_game(game):
    """Return True if the Chess.com game object belongs to a tournament."""
    if game.get("tournament"):
        return True
    pgn = game.get("pgn") or ""
    for line in pgn.splitlines():
        if line.startswith('[Event "'):
            return "tournament" in line.lower()
        if not line.startswith("["):
            break
    return False


def format_account_status(raw_status):
    """Normalize and shorten Chess.com account/membership status strings."""
    if not raw_status:
        return "unknown"

    status = str(raw_status).strip().lower()
    if status == "closed:fair_play_violations":
        return "FPV"
    if status == "closed:abuse":
        return "abuse"
    if status == "closed":
        return "self-closed"
    return status


def fetch_opponent_statuses(upsets):
    """Fetch and cache membership/account status for each unique opponent."""
    unique_opps = sorted({g['opp_username'].lower() for g in upsets if g['opp_username']})
    total = len(unique_opps)
    statuses = {}

    if total == 0:
        return statuses

    print(f"Checking membership status for {total} unique opponent(s)...")
    for idx, opp_lower in enumerate(unique_opps, 1):
        print(f"\rChecking opponent {idx}/{total}...", end="", flush=True)
        profile_url = f"https://api.chess.com/pub/player/{opp_lower}"
        profile_data = fetch_json(profile_url)
        if profile_data and 'status' in profile_data:
            statuses[opp_lower] = format_account_status(profile_data['status'])
        else:
            statuses[opp_lower] = "unknown"

    print("\nStatus check complete!\n")
    return statuses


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


def parse_prob_arg(prob_str):
    """Parse expected win/score probability threshold percentage (0 < p < 100)."""
    try:
        val = float(prob_str)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"Invalid probability '{prob_str}'. Expected a number between 0 and 100."
        )
    if val <= 0.0 or val >= 100.0:
        raise argparse.ArgumentTypeError(
            "Probability threshold must be strictly between 0 and 100."
        )
    return val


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


def build_output_filename(player, now, ext):
    """Generate an output filename using a YYMMDD timestamp and given extension."""
    return f"{player}_chesscom-upsets_{now.strftime('%y%m%d')}.{ext}"


def process_player_archives(
    player_name,
    min_prob=0.75,
    start_dt=None,
    end_dt=None,
    rated_only=False,
    allowed_classes=None,
):
    """
    Retrieves monthly archives for a player and returns upset losses where
    expected_score(player_rating, opp_rating) > min_prob.
    Returns (upset_games, display_player_name).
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

    upsets = []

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
            if res in WIN_RESULTS or res in DRAW_RESULTS:
                continue

            try:
                player_rating = int(me.get('rating'))
                opp_rating = int(opp.get('rating'))
            except (ValueError, TypeError):
                continue

            exp_prob = expected_score(player_rating, opp_rating)
            if exp_prob <= min_prob:
                continue

            upsets.append({
                'date': game_date,
                'time_class': kind,
                'player_rating': player_rating,
                'opp_username': opp.get('username') or 'Unknown',
                'opp_rating': opp_rating,
                'expected_pct': exp_prob * 100.0,
                'url': game.get('url') or '',
                'is_tournament': is_tournament_game(game),
                'pgn': (game.get('pgn') or '').strip(),
            })

    print("\nProcessing complete!\n")
    upsets.sort(key=lambda g: g['date'])
    return upsets, display_player


def main() -> int:
    script_name = os.path.basename(__file__)
    print(f"{script_name} {version}")

    parser = argparse.ArgumentParser(
        description="List Chess.com losses where expected score probability exceeded a threshold."
    )
    parser.add_argument("player", help="Chess.com username")
    parser.add_argument(
        "-p",
        "--min-prob",
        type=parse_prob_arg,
        default=75.0,
        metavar="PCT",
        help="Minimum expected score percentage threshold (default: 75.0)",
    )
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
        help="Save report to a log file (<player>_chesscom-upsets_<YYMMDD>.txt)",
    )
    parser.add_argument(
        "-g",
        "--pgn",
        action="store_true",
        help="Save matched upset games to a PGN file (<player>_chesscom-upsets_<YYMMDD>.pgn)",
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
    min_prob_ratio = args.min_prob / 100.0

    upsets, display_player = process_player_archives(
        player,
        min_prob=min_prob_ratio,
        start_dt=start_dt,
        end_dt=end_dt,
        rated_only=args.rated,
        allowed_classes=allowed_classes,
    )

    if not upsets:
        print(
            f"No upset losses found for '{display_player}' above {args.min_prob:.1f}% expected score."
        )
        return 0

    opp_statuses = fetch_opponent_statuses(upsets)
    for g in upsets:
        g['status'] = opp_statuses.get(g['opp_username'].lower(), "unknown")

    # Dynamic column widths
    W_DATE = 12
    W_CAT = 8
    W_PRAT = max(len(display_player), 6)
    W_ORAT = 7
    W_EXP = 7
    W_OPP = max(max(len(g['opp_username']) for g in upsets), 8)
    W_STAT = max(max(len(g['status']) for g in upsets), 6)
    W_URL = max(max(len(g['url']) for g in upsets), 8)
    W_TOURN = 1

    header = (
        f"  {'Date (UTC)':<{W_DATE}} | {'Category':<{W_CAT}} | "
        f"{display_player:>{W_PRAT}} | {'Opp Rtg':>{W_ORAT}} | "
        f"{'Exp %':>{W_EXP}} | {'Opponent':<{W_OPP}} | "
        f"{'Status':<{W_STAT}} | {'Game URL':<{W_URL}} | {'T':<{W_TOURN}}"
    )
    TOTAL_WIDTH = len(header)

    filter_notes = [f"Exp > {args.min_prob:.1f}%"]
    if args.category is not None:
        filter_notes.append(", ".join(c.capitalize() for c in allowed_classes))
    if args.rated:
        filter_notes.append("Rated Only")
    if custom_range:
        if args.days is not None:
            filter_notes.append(f"Last {args.days}d")
        else:
            s_str = start_dt.strftime('%Y-%m-%d') if start_dt else "Beginning"
            e_str = end_dt.strftime('%Y-%m-%d') if end_dt else "Present"
            filter_notes.append(f"{s_str} to {e_str}")

    report_lines = [
        "=" * TOTAL_WIDTH,
        f"  CHESS.COM UPSET LOSSES FOR: {display_player} ({'; '.join(filter_notes)})",
        f"  Total Upset Losses: {len(upsets)}",
        "=" * TOTAL_WIDTH,
        "",
        header,
        "-" * TOTAL_WIDTH,
    ]

    for g in upsets:
        date_str = g['date'].strftime("%Y-%m-%d")
        cat_str = g['time_class'].capitalize()
        exp_str = f"{g['expected_pct']:.1f}%"
        tourn_str = "T" if g['is_tournament'] else ""
        report_lines.append(
            f"  {date_str:<{W_DATE}} | {cat_str:<{W_CAT}} | "
            f"{g['player_rating']:>{W_PRAT}} | {g['opp_rating']:>{W_ORAT}} | "
            f"{exp_str:>{W_EXP}} | {g['opp_username']:<{W_OPP}} | "
            f"{g['status']:<{W_STAT}} | {g['url']:<{W_URL}} | {tourn_str:<{W_TOURN}}"
        )

    report_text = "\n".join(report_lines) + "\n"
    print("\n" + report_text)

    if args.log:
        log_filename = build_output_filename(display_player, now, "txt")
        try:
            with open(log_filename, "w", encoding="utf-8") as f:
                f.write(report_text)
            print(f"Log saved to: {log_filename}")
        except OSError as e:
            print(f"Error saving log to '{log_filename}': {e}", file=sys.stderr)
            return 1

    if args.pgn:
        pgn_entries = [g['pgn'] for g in upsets if g['pgn']]
        if not pgn_entries:
            print("Warning: No PGN data available for the matched games.", file=sys.stderr)
        else:
            pgn_filename = build_output_filename(display_player, now, "pgn")
            try:
                with open(pgn_filename, "w", encoding="utf-8") as f:
                    f.write("\n\n".join(pgn_entries) + "\n")
                print(f"PGN saved to: {pgn_filename} ({len(pgn_entries)} game(s))")
            except OSError as e:
                print(f"Error saving PGN to '{pgn_filename}': {e}", file=sys.stderr)
                return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
