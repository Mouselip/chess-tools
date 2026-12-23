#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# Copyright (C) 2026 Tyrin R. Price
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

import argparse
import concurrent.futures
import csv
import datetime
import http.client
import json
import random
import re
import socket
import ssl
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

SCRIPT_NAME = Path(__file__).name
VERSION = "2.0.2"

API_MONTH_RE = re.compile(r"/games/(\d{4})/(\d{2})/?$")
YYYY_MM_RE = re.compile(r"^\d{4}-\d{2}$")
USER_AGENT = f"{SCRIPT_NAME}/{VERSION} (contact: local-cli)"
MAX_WORKERS = 2
REQUEST_TIMEOUT = 30
MAX_RETRIES = 4
RETRY_BACKOFF_SECONDS = 2.0
SERIAL_FALLBACK_COOLDOWN = 5.0

CLOSED_STATUS_MAP = {
    "closed:fair_play_violations": "FPV",
    "closed:abuse": "Abuse",
    "closed": "closed",
}
CATEGORIES = ["FPV", "Abuse", "closed"]
CATEGORY_SUFFIX = {
    "FPV": "fpv",
    "Abuse": "abuse",
    "closed": "closed",
}

WIN_RESULTS = {"win"}
DRAW_RESULTS = {
    "stalemate",
    "agreed",
    "repetition",
    "insufficient",
    "50move",
    "timevsinsufficient",
}
TIME_CLASSES = ["daily", "bullet", "blitz", "rapid"]

OUTCOME_TAG = {
    "W": "[WIN]",
    "D": "[DRW]",
    "L": "[LST]",
}


def _connect_ipv4(host: str, port: int, timeout: float | None) -> socket.socket:
    addr_info = socket.getaddrinfo(
        host,
        port,
        family=socket.AF_INET,
        type=socket.SOCK_STREAM,
    )
    if not addr_info:
        raise OSError(f"No IPv4 address found for {host}")
    _, _, _, _, sockaddr = addr_info[0]
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(sockaddr)
        return sock
    except Exception:
        sock.close()
        raise


class HelpOnErrorParser(argparse.ArgumentParser):
    def error(self, message: str):
        self.print_help(sys.stderr)
        sys.stderr.write(f"\n{self.prog}: error: {message}\n")
        self.exit(2)


class IPv4HTTPConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = _connect_ipv4(self.host, self.port or 80, self.timeout)


class IPv4HTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        raw_sock = _connect_ipv4(self.host, self.port or 443, self.timeout)
        try:
            ctx = self._context if self._context is not None else ssl.create_default_context()
            self.sock = ctx.wrap_socket(raw_sock, server_hostname=self.host)
        except Exception:
            raw_sock.close()
            raise


class IPv4Handler(urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
    def http_open(self, req):
        return self.do_open(IPv4HTTPConnection, req)

    def https_open(self, req):
        return self.do_open(IPv4HTTPSConnection, req, context=self._context)


URL_OPENER = urllib.request.build_opener(IPv4Handler)


def write_progress(msg: str) -> None:
    if sys.stderr.isatty():
        sys.stderr.write(f"\r\x1b[K{msg}")
        sys.stderr.flush()


def clear_progress() -> None:
    if sys.stderr.isatty():
        sys.stderr.write("\r\x1b[K")
        sys.stderr.flush()


def parse_yyyy_mm(value: str, option_name: str) -> str:
    text = value.strip()
    if not YYYY_MM_RE.match(text):
        print(
            f"Error: Invalid {option_name} value '{value}'; expected YYYY-MM.",
            file=sys.stderr,
        )
        sys.exit(1)
    try:
        datetime.datetime.strptime(text, "%Y-%m")
    except ValueError:
        print(
            f"Error: Invalid {option_name} month in '{value}'; expected valid YYYY-MM.",
            file=sys.stderr,
        )
        sys.exit(1)
    return text


def fetch_json(url: str) -> tuple[dict | None, str | None]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )
    last_err: str | None = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            with URL_OPENER.open(req, timeout=REQUEST_TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            if isinstance(data, dict):
                return data, None
            return None, "non-object JSON response"
        except urllib.error.HTTPError as exc:
            last_err = f"HTTP {exc.code}"
            if exc.code == 404:
                return None, last_err
            if exc.code == 429 or 500 <= exc.code < 600:
                if attempt < MAX_RETRIES:
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    try:
                        delay = float(retry_after) if retry_after else RETRY_BACKOFF_SECONDS * attempt
                    except ValueError:
                        delay = RETRY_BACKOFF_SECONDS * attempt
                    time.sleep(max(delay, 1.0) + random.uniform(0.1, 0.75))
                    continue
            return None, last_err
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            if attempt < MAX_RETRIES:
                time.sleep((RETRY_BACKOFF_SECONDS * attempt) + random.uniform(0.1, 0.75))
                continue
            return None, last_err
    return None, last_err or "unknown error"


def archive_url_to_label(archive_url: str) -> tuple[str, str]:
    m = API_MONTH_RE.search(archive_url.strip())
    if not m:
        return archive_url.strip(), ""
    year, month = m.group(1), m.group(2)
    return f"{year}-{month}", f"{year}_{month}"


def filter_archive_urls_by_range(
    archive_urls: list[str],
    start_ym: str | None,
    stop_ym: str | None,
) -> list[str]:
    if not start_ym and not stop_ym:
        return archive_urls

    filtered: list[str] = []
    for url in archive_urls:
        label, _ = archive_url_to_label(url)
        if not YYYY_MM_RE.match(label):
            continue
        if start_ym and label < start_ym:
            continue
        if stop_ym and label > stop_ym:
            continue
        filtered.append(url)
    return filtered


def fetch_player_archive_urls(username: str) -> list[str]:
    url = f"https://api.chess.com/pub/player/{username.lower()}/games/archives"
    data, err = fetch_json(url)
    if not data:
        detail = f" ({err})" if err else ""
        print(f"Error: Failed to fetch archive list for '{username}'{detail}.", file=sys.stderr)
        sys.exit(1)

    archives = data.get("archives")
    if not isinstance(archives, list):
        print(f"Error: Unexpected archive response for '{username}'.", file=sys.stderr)
        sys.exit(1)

    return [str(u).strip() for u in archives if str(u).strip()]


def _fetch_monthly_games_one(
    archive_url: str,
) -> tuple[str, str, list[dict] | None, str | None]:
    label, played_ym = archive_url_to_label(archive_url)
    data, err = fetch_json(archive_url)
    if data is None:
        return label, played_ym, None, err or "unknown error"
    games = data.get("games")
    if not isinstance(games, list):
        return label, played_ym, None, "missing/invalid games list"
    return label, played_ym, [g for g in games if isinstance(g, dict)], None


def fetch_all_monthly_games(
    archive_urls: list[str],
    progress_verb: str = "Fetching",
) -> tuple[list[tuple[str, str, list[dict]]], list[tuple[str, str]]]:
    total = len(archive_urls)
    if not total:
        return [], []

    results_by_idx: dict[int, tuple[str, str, list[dict]]] = {}
    retry_queue: list[tuple[int, str, str]] = []
    completed = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(MAX_WORKERS, total)) as executor:
        future_to_item = {
            executor.submit(_fetch_monthly_games_one, url): (idx, url)
            for idx, url in enumerate(archive_urls)
        }
        for fut in concurrent.futures.as_completed(future_to_item):
            idx, url = future_to_item[fut]
            label, played_ym, games, err = fut.result()
            completed += 1
            write_progress(f"[{completed}/{total}] {progress_verb} {label}...")
            if games is None:
                retry_queue.append((idx, url, err or "unknown error"))
                results_by_idx[idx] = (label, played_ym, [])
            else:
                results_by_idx[idx] = (label, played_ym, games)

    failures: list[tuple[str, str]] = []
    if retry_queue:
        retry_queue.sort(key=lambda item: item[0])
        clear_progress()
        print(
            f"Retrying {len(retry_queue)} failed archive fetch(es) serially...",
            file=sys.stderr,
        )
        time.sleep(SERIAL_FALLBACK_COOLDOWN)
        for r_idx, (idx, url, _) in enumerate(retry_queue, start=1):
            label, played_ym = archive_url_to_label(url)
            write_progress(f"[serial {r_idx}/{len(retry_queue)}] Retrying {label}...")
            label, played_ym, games, err = _fetch_monthly_games_one(url)
            if games is None:
                failures.append((label, err or "unknown error"))
            else:
                results_by_idx[idx] = (label, played_ym, games)

    clear_progress()
    return [results_by_idx[i] for i in range(total)], failures


def classify_game(time_control: str | None) -> str | None:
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
        if estimated < 600:
            return "blitz"
        return "rapid"
    except Exception:
        return None


def get_game_time_class(game: dict) -> str | None:
    raw_tc = str(game.get("time_class", "")).strip().lower()
    if raw_tc in TIME_CLASSES:
        return raw_tc
    return classify_game(game.get("time_control"))


def map_outcome(result_code: str) -> str:
    res = result_code.strip().lower()
    if res in WIN_RESULTS:
        return "W"
    if res in DRAW_RESULTS:
        return "D"
    return "L"


def calculate_stats(games_tally: dict[str, int]) -> tuple[int, int, int, int, float, float]:
    wins = games_tally.get("W", 0)
    draws = games_tally.get("D", 0)
    losses = games_tally.get("L", 0)
    total = wins + draws + losses
    if total == 0:
        return 0, 0, 0, 0, 0.0, 0.0
    raw_score = wins + (0.5 * draws)
    score_pct = (raw_score / total) * 100.0
    return wins, draws, losses, total, raw_score, score_pct


def is_tournament_game(game: dict) -> bool:
    tournament_val = game.get("tournament")
    if isinstance(tournament_val, str):
        return bool(tournament_val.strip())
    return bool(tournament_val)


def extract_opponents_from_games(
    monthly_games: list[tuple[str, str, list[dict]]],
    target_user_lower: str,
    tournament_only: bool = False,
) -> set[str]:
    opponents: set[str] = set()
    for _, _, games in monthly_games:
        for game in games:
            if tournament_only and not is_tournament_game(game):
                continue
            white_info = game.get("white")
            black_info = game.get("black")
            if not isinstance(white_info, dict) or not isinstance(black_info, dict):
                continue
            white_user = str(white_info.get("username", "")).strip()
            black_user = str(black_info.get("username", "")).strip()
            if not white_user or not black_user:
                continue

            w_lower = white_user.lower()
            b_lower = black_user.lower()
            if w_lower == target_user_lower and b_lower != target_user_lower:
                opponents.add(b_lower)
            elif b_lower == target_user_lower and w_lower != target_user_lower:
                opponents.add(w_lower)
    return opponents


def _fetch_closed_one(opp_lower: str) -> tuple[str, str | None, str | None]:
    url = f"https://api.chess.com/pub/player/{opp_lower}"
    data, err = fetch_json(url)
    if data is None:
        return opp_lower, None, err or "unknown error"
    raw_status = str(data.get("status", "")).strip().lower()
    return opp_lower, CLOSED_STATUS_MAP.get(raw_status), None


def fetch_closed_opponents(
    unique_opponents: set[str],
) -> tuple[dict[str, str], list[tuple[str, str]]]:
    sorted_opps = sorted(unique_opponents)
    total_opps = len(sorted_opps)
    if not total_opps:
        return {}, []

    closed_by_opp: dict[str, str] = {}
    retry_opps: list[str] = []
    completed = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(MAX_WORKERS, total_opps)) as executor:
        futures = [executor.submit(_fetch_closed_one, opp_lower) for opp_lower in sorted_opps]
        for fut in concurrent.futures.as_completed(futures):
            opp_lower, category, err = fut.result()
            completed += 1
            write_progress(
                f"[{completed}/{total_opps}] Checking status for unique opponent ({opp_lower})..."
            )
            if err is not None:
                retry_opps.append(opp_lower)
            elif category:
                closed_by_opp[opp_lower] = category

    failures: list[tuple[str, str]] = []
    if retry_opps:
        retry_opps.sort()
        clear_progress()
        print(
            f"Retrying {len(retry_opps)} failed opponent status lookup(s) serially...",
            file=sys.stderr,
        )
        time.sleep(SERIAL_FALLBACK_COOLDOWN)
        for r_idx, opp_lower in enumerate(retry_opps, start=1):
            write_progress(
                f"[serial {r_idx}/{len(retry_opps)}] Retrying status ({opp_lower})..."
            )
            _, category, err = _fetch_closed_one(opp_lower)
            if err is not None:
                failures.append((opp_lower, err))
            elif category:
                closed_by_opp[opp_lower] = category

    clear_progress()
    return closed_by_opp, failures


def _fetch_latest_archive_one(opp_lower: str) -> tuple[str, str | None, str | None]:
    url = f"https://api.chess.com/pub/player/{opp_lower}/games/archives"
    data, err = fetch_json(url)
    if data is None:
        return opp_lower, None, err or "unknown error"
    archives = data.get("archives")
    if not isinstance(archives, list) or not archives:
        return opp_lower, None, None
    last_url = str(archives[-1]).strip()
    m = API_MONTH_RE.search(last_url)
    return opp_lower, (f"{m.group(1)}_{m.group(2)}" if m else None), None


def fetch_latest_archive_months(
    matched_opponents: list[str],
) -> tuple[dict[str, str | None], list[tuple[str, str]]]:
    latest_month_by_opp: dict[str, str | None] = {}
    total_opps = len(matched_opponents)
    if not total_opps:
        return latest_month_by_opp, []

    retry_opps: list[str] = []
    completed = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(MAX_WORKERS, total_opps)) as executor:
        futures = [
            executor.submit(_fetch_latest_archive_one, opp_lower)
            for opp_lower in matched_opponents
        ]
        for fut in concurrent.futures.as_completed(futures):
            opp_lower, latest_ym, err = fut.result()
            completed += 1
            write_progress(
                f"[{completed}/{total_opps}] Checking latest month for closed account ({opp_lower})..."
            )
            if err is not None:
                retry_opps.append(opp_lower)
                latest_month_by_opp[opp_lower] = None
            else:
                latest_month_by_opp[opp_lower] = latest_ym

    failures: list[tuple[str, str]] = []
    if retry_opps:
        retry_opps.sort()
        clear_progress()
        print(
            f"Retrying {len(retry_opps)} failed latest-active lookup(s) serially...",
            file=sys.stderr,
        )
        time.sleep(SERIAL_FALLBACK_COOLDOWN)
        for r_idx, opp_lower in enumerate(retry_opps, start=1):
            write_progress(
                f"[serial {r_idx}/{len(retry_opps)}] Retrying latest month ({opp_lower})..."
            )
            _, latest_ym, err = _fetch_latest_archive_one(opp_lower)
            if err is not None:
                failures.append((opp_lower, err))
            else:
                latest_month_by_opp[opp_lower] = latest_ym

    clear_progress()
    return latest_month_by_opp, failures


def format_player(player_name: str, opponent_lower: str, suffix: str) -> str:
    if suffix and player_name.lower() == opponent_lower:
        return f"{player_name} {suffix}"
    return player_name


def format_wdl_section(section_label: str, tc_dict: dict[str, dict[str, int]]) -> list[str]:
    w_class = 18
    w_win = 6
    w_draw = 6
    w_loss = 6
    w_tot = 8
    w_score = 16
    total_width = w_class + w_win + w_draw + w_loss + w_tot + w_score + 15

    active_classes = [tc for tc in TIME_CLASSES if sum(tc_dict[tc].values()) > 0]
    if not active_classes:
        return []

    lines = [
        "",
        section_label,
        "-" * total_width,
        f"{'':<{w_class}} | {'Win':>{w_win}} | {'Draw':>{w_draw}} | {'Loss':>{w_loss}} | {'Total':>{w_tot}} | {'Score (%)':>{w_score}}",
        "-" * total_width,
    ]

    combined = {"W": 0, "D": 0, "L": 0}
    for tc in active_classes:
        w, d, l, total, score, score_pct = calculate_stats(tc_dict[tc])
        combined["W"] += w
        combined["D"] += d
        combined["L"] += l
        score_str = f"{score:.1f} ({score_pct:.1f}%)"
        lines.append(
            f"  {tc.capitalize():<{w_class - 2}} | {w:>{w_win}} | {d:>{w_draw}} | {l:>{w_loss}} | {total:>{w_tot}} | {score_str:>{w_score}}"
        )

    cw, cd, cl, ctotal, cscore, cscore_pct = calculate_stats(combined)
    cscore_str = f"{cscore:.1f} ({cscore_pct:.1f}%)"
    lines.append("-" * total_width)
    lines.append(
        f"  {'Total':<{w_class - 2}} | {cw:>{w_win}} | {cd:>{w_draw}} | {cl:>{w_loss}} | {ctotal:>{w_tot}} | {cscore_str:>{w_score}}"
    )
    return lines


def build_wdl_report_lines(
    username: str,
    wdl_by_category: dict[str, dict[str, dict[str, int]]],
    overall_wdl: dict[str, dict[str, int]],
) -> list[str]:
    total_width = 18 + 6 + 6 + 6 + 8 + 16 + 15
    lines: list[str] = [
        "",
        "=" * total_width,
        f"  WDL SUMMARY VS. CLOSED ACCOUNTS FOR: {username}",
        "=" * total_width,
    ]
    for cat in CATEGORIES:
        lines.extend(format_wdl_section(cat, wdl_by_category[cat]))
    lines.extend(format_wdl_section("All Closed (Combined)", overall_wdl))
    return lines


def write_category_csvs(
    username: str,
    opp_stats: dict[str, dict],
    closed_by_opp: dict[str, str],
    latest_month_by_opp: dict[str, str | None],
) -> list[Path]:
    script_stem = Path(SCRIPT_NAME).stem
    stamp = datetime.datetime.now().strftime("%y%m%d")
    checked_date = datetime.date.today().isoformat()
    fieldnames = [
        "opponent",
        "status",
        "wins",
        "draws",
        "losses",
        "total",
        "score",
        "score_pct",
        "first_played",
        "last_played",
        "last_active",
        "checked_date",
    ]

    written_paths: list[Path] = []
    for cat in CATEGORIES:
        cat_opps = sorted(
            opp for opp in opp_stats.keys() if closed_by_opp.get(opp) == cat
        )
        if not cat_opps:
            continue

        csv_path = Path(f"{script_stem}-{username}-{stamp}-{CATEGORY_SUFFIX[cat]}.csv")
        with csv_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            for opp_lower in cat_opps:
                entry = opp_stats[opp_lower]
                w, d, l, total, score, score_pct = calculate_stats(entry)
                writer.writerow(
                    {
                        "opponent": entry["opponent"],
                        "status": cat,
                        "wins": w,
                        "draws": d,
                        "losses": l,
                        "total": total,
                        "score": f"{score:.1f}",
                        "score_pct": f"{score_pct:.1f}",
                        "first_played": entry["first_played"],
                        "last_played": entry["last_played"],
                        "last_active": latest_month_by_opp.get(opp_lower) or "",
                        "checked_date": checked_date,
                    }
                )
        written_paths.append(csv_path)

    return written_paths


def default_log_filename(username: str) -> str:
    script_stem = Path(SCRIPT_NAME).stem
    stamp = datetime.datetime.now().strftime("%y%m%d")
    return f"{script_stem}-{username}-{stamp}.log"


def main() -> None:
    print(f"{SCRIPT_NAME} v{VERSION}")

    parser = HelpOnErrorParser(
        description=(
            "Collate games against closed Chess.com accounts (FPV, Abuse, closed) "
            "from monthly archives via the public API."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            f"  {SCRIPT_NAME} <username>\n"
            f"  {SCRIPT_NAME} <username> --start 2025-01 --stop 2026-12 -w\n"
            f"  {SCRIPT_NAME} <username> -g -w -l --csv\n"
            f"  {SCRIPT_NAME} <username> -t -w --csv\n"
            "\n"
            "tracked closure categories:\n"
            "  FPV    closed:fair_play_violations\n"
            "  Abuse  closed:abuse\n"
            "  closed closed (no reason specified)"
        ),
    )
    parser.add_argument(
        "username",
        help="Target Chess.com username to scan.",
    )
    parser.add_argument(
        "--start",
        metavar="YYYY-MM",
        help="Only scan archives from this month onward (inclusive, e.g., 2025-01).",
    )
    parser.add_argument(
        "--stop",
        metavar="YYYY-MM",
        help="Only scan archives up to this month (inclusive, e.g., 2026-12).",
    )
    parser.add_argument(
        "-t",
        "--tournament",
        action="store_true",
        help="Include only tournament games in the summary, game list, WDL tables, and CSVs.",
    )
    parser.add_argument(
        "-g",
        "--games",
        action="store_true",
        help="Print the chronological game-by-game list with closure tags and URLs.",
    )
    parser.add_argument(
        "-w",
        "--wdl",
        action="store_true",
        help=(
            "Append WDL/score summary tables by time class for each closure category "
            "(and tag game lines with [WIN]/[DRW]/[LST] if -g/--games is set)."
        ),
    )
    parser.add_argument(
        "--csv",
        action="store_true",
        help=(
            "Export matched closed opponents to up to three CSV files: "
            "<script>-<username>-YYMMDD-{fpv,abuse,closed}.csv "
            "(empty categories are skipped)."
        ),
    )
    parser.add_argument(
        "-l",
        "--log",
        nargs="?",
        const="__DEFAULT__",
        default=None,
        metavar="FILE",
        help=(
            "Write the full text report to FILE. "
            "If FILE is omitted, defaults to <script>-<username>-YYMMDD.log."
        ),
    )
    args = parser.parse_args()

    start_ym = parse_yyyy_mm(args.start, "--start") if args.start is not None else None
    stop_ym = parse_yyyy_mm(args.stop, "--stop") if args.stop is not None else None

    if start_ym and stop_ym and start_ym > stop_ym:
        print(
            f"Error: --start ({start_ym}) cannot be later than --stop ({stop_ym}).",
            file=sys.stderr,
        )
        sys.exit(1)

    target_user_lower = args.username.lower()
    all_archive_urls = fetch_player_archive_urls(args.username)
    archive_urls = filter_archive_urls_by_range(all_archive_urls, start_ym, stop_ym)
    monthly_games, archive_failures = fetch_all_monthly_games(
        archive_urls,
        progress_verb="Fetching",
    )

    all_opponents = extract_opponents_from_games(
        monthly_games,
        target_user_lower,
        tournament_only=args.tournament,
    )
    closed_by_opp, profile_failures = fetch_closed_opponents(all_opponents)

    report_lines: list[str] = [
        (
            f"Closed accounts: {len(closed_by_opp)} found among "
            f"{len(all_opponents)} unique opponents from {len(archive_urls)} monthly archive(s)"
        ),
        f"Target user: {args.username}",
    ]
    if start_ym and stop_ym:
        report_lines.append(f"Range: {start_ym} to {stop_ym}")
    elif start_ym:
        report_lines.append(f"Range: from {start_ym}")
    elif stop_ym:
        report_lines.append(f"Range: up to {stop_ym}")
    if args.tournament:
        report_lines.append("Filter: tournament games only")
    report_lines.append("")

    for line in report_lines:
        print(line)

    matched_games_count = {cat: 0 for cat in CATEGORIES}
    matched_opps_by_cat: dict[str, set[str]] = {cat: set() for cat in CATEGORIES}
    opp_stats: dict[str, dict] = {}
    results_by_month: list[
        tuple[str, str, list[tuple[str, str, str, str, str, bool, str | None, str | None]]]
    ] = []

    wdl_by_category: dict[str, dict[str, dict[str, int]]] = {
        cat: {tc: defaultdict(int) for tc in TIME_CLASSES} for cat in CATEGORIES
    }
    overall_wdl: dict[str, dict[str, int]] = {tc: defaultdict(int) for tc in TIME_CLASSES}

    for label, played_ym, games in monthly_games:
        month_hits: list[tuple[str, str, str, str, str, bool, str | None, str | None]] = []
        for game in games:
            tournament_flag = is_tournament_game(game)
            if args.tournament and not tournament_flag:
                continue

            white_info = game.get("white")
            black_info = game.get("black")
            if not isinstance(white_info, dict) or not isinstance(black_info, dict):
                continue

            white = str(white_info.get("username", "")).strip()
            black = str(black_info.get("username", "")).strip()
            if not white or not black:
                continue

            w_lower = white.lower()
            b_lower = black.lower()
            if w_lower == target_user_lower and b_lower != target_user_lower:
                opp_name = black
                opp_lower = b_lower
                outcome = map_outcome(str(white_info.get("result", "")))
            elif b_lower == target_user_lower and w_lower != target_user_lower:
                opp_name = white
                opp_lower = w_lower
                outcome = map_outcome(str(black_info.get("result", "")))
            else:
                continue

            category = closed_by_opp.get(opp_lower)
            if not category:
                continue

            game_url = str(game.get("url", "")).strip()
            time_class = get_game_time_class(game)
            matched_games_count[category] += 1
            matched_opps_by_cat[category].add(opp_lower)

            if args.wdl and time_class in TIME_CLASSES:
                wdl_by_category[category][time_class][outcome] += 1
                overall_wdl[time_class][outcome] += 1

            entry = opp_stats.get(opp_lower)
            if entry is None:
                entry = {
                    "opponent": opp_name,
                    "W": 0,
                    "D": 0,
                    "L": 0,
                    "first_played": label if YYYY_MM_RE.match(label) else "",
                    "last_played": label if YYYY_MM_RE.match(label) else "",
                }
                opp_stats[opp_lower] = entry
            entry[outcome] += 1
            if YYYY_MM_RE.match(label):
                if not entry["first_played"] or label < entry["first_played"]:
                    entry["first_played"] = label
                if not entry["last_played"] or label > entry["last_played"]:
                    entry["last_played"] = label

            month_hits.append(
                (opp_name, category, white, black, game_url, tournament_flag, outcome, time_class)
            )

        month_hits.sort(key=lambda item: (item[0].lower(), item[4]))
        results_by_month.append((label, played_ym, month_hits))

    latest_month_by_opp: dict[str, str | None] = {}
    latest_failures: list[tuple[str, str]] = []
    if (args.games or args.csv) and opp_stats:
        latest_month_by_opp, latest_failures = fetch_latest_archive_months(
            sorted(opp_stats.keys())
        )

    body_lines: list[str] = []

    if args.games:
        for label, played_ym, hits in results_by_month:
            if not hits:
                continue
            body_lines.append(f"=== {label} ===")
            for opp_name, category, white, black, game_url, is_tournament, outcome, _ in hits:
                opp_lower = opp_name.lower()
                latest_ym = latest_month_by_opp.get(opp_lower)
                active_suffix = (
                    f"(last active {latest_ym})"
                    if latest_ym and played_ym and latest_ym != played_ym
                    else ""
                )
                white_disp = format_player(white, opp_lower, active_suffix)
                black_disp = format_player(black, opp_lower, active_suffix)

                wdl_prefix = f"{OUTCOME_TAG[outcome]} " if args.wdl and outcome else ""
                line = f"  {wdl_prefix}[{category}] {white_disp} vs. {black_disp}"
                if is_tournament:
                    line += " (tournament)"
                body_lines.append(line)
                if game_url:
                    body_lines.append(f"    {game_url}")
            body_lines.append("")

    body_lines.append("Closure Summary:")
    total_games = 0
    total_opps = 0
    for cat in CATEGORIES:
        g_count = matched_games_count[cat]
        o_count = len(matched_opps_by_cat[cat])
        total_games += g_count
        total_opps += o_count
        body_lines.append(f"  {cat:<6}: {g_count:>6} game(s) ({o_count:>5} unique opponent(s))")
    body_lines.append(f"  {'Total':<6}: {total_games:>6} game(s) ({total_opps:>5} unique opponent(s))")

    if archive_failures or profile_failures or latest_failures:
        body_lines.append("")
        body_lines.append("API Lookup Warnings:")
        if archive_failures:
            body_lines.append(f"  Failed archive month fetches: {len(archive_failures)}")
            for label, err in archive_failures:
                body_lines.append(f"    {label}: {err}")
        if profile_failures:
            body_lines.append(f"  Failed opponent status lookups: {len(profile_failures)}")
            for opp, err in profile_failures:
                body_lines.append(f"    {opp}: {err}")
        if latest_failures:
            body_lines.append(f"  Failed latest-active archive lookups: {len(latest_failures)}")
            for opp, err in latest_failures:
                body_lines.append(f"    {opp}: {err}")

    if args.wdl:
        body_lines.extend(build_wdl_report_lines(args.username, wdl_by_category, overall_wdl))

    for line in body_lines:
        print(line)

    if args.log is not None:
        log_name = (
            default_log_filename(args.username)
            if args.log == "__DEFAULT__"
            else args.log
        )
        log_path = Path(log_name)
        full_report = [f"{SCRIPT_NAME} v{VERSION}", *report_lines, *body_lines]
        log_path.write_text("\n".join(full_report) + "\n", encoding="utf-8")
        print(f"Report written to {log_path}")

    if args.csv:
        written = write_category_csvs(
            args.username,
            opp_stats,
            closed_by_opp,
            latest_month_by_opp,
        )
        if written:
            for path in written:
                print(f"CSV written to {path}")
        else:
            print("No closed opponents matched; no CSV files created.")


if __name__ == "__main__":
    main()
