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
import datetime
import http.client
import json
import re
import socket
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path

SCRIPT_NAME = Path(__file__).name
VERSION = "1.2.0"

API_MONTH_RE = re.compile(r"/games/(\d{4})/(\d{2})/?$")
YYYY_MM_RE = re.compile(r"^\d{4}-\d{2}$")
USER_AGENT = f"{SCRIPT_NAME}/{VERSION} (contact: local-cli)"
MAX_WORKERS = 6
REQUEST_TIMEOUT = 8
FPV_STATUS = "closed:fair_play_violations"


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


def fetch_json(url: str) -> dict | None:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )
    try:
        with URL_OPENER.open(req, timeout=REQUEST_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def load_fpv_opponents(fpv_path: Path) -> set[str]:
    if not fpv_path.is_file():
        print(f"Error: Opponent list file not found at '{fpv_path}'.", file=sys.stderr)
        sys.exit(1)

    opponents: set[str] = set()
    with fpv_path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            name = line.strip()
            if name and not name.startswith("#"):
                opponents.add(name.lower())
    return opponents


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
    data = fetch_json(url)
    if not data:
        print(f"Error: Failed to fetch archive list for '{username}'.", file=sys.stderr)
        sys.exit(1)

    archives = data.get("archives")
    if not isinstance(archives, list):
        print(f"Error: Unexpected archive response for '{username}'.", file=sys.stderr)
        sys.exit(1)

    return [str(u).strip() for u in archives if str(u).strip()]


def fetch_monthly_games_worker(
    archive_url: str,
) -> tuple[str, str, list[dict]]:
    label, played_ym = archive_url_to_label(archive_url)
    data = fetch_json(archive_url)
    if not data:
        return label, played_ym, []
    games = data.get("games")
    if not isinstance(games, list):
        return label, played_ym, []
    return label, played_ym, [g for g in games if isinstance(g, dict)]


def fetch_all_monthly_games(
    archive_urls: list[str],
    progress_verb: str = "Fetching",
) -> list[tuple[str, str, list[dict]]]:
    total = len(archive_urls)
    if not total:
        return []

    results_by_idx: dict[int, tuple[str, str, list[dict]]] = {}
    workers = min(MAX_WORKERS, total)
    completed = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        future_to_idx = {
            executor.submit(fetch_monthly_games_worker, url): idx
            for idx, url in enumerate(archive_urls)
        }
        for fut in concurrent.futures.as_completed(future_to_idx):
            idx = future_to_idx[fut]
            label, played_ym, games = fut.result()
            results_by_idx[idx] = (label, played_ym, games)
            completed += 1
            write_progress(f"[{completed}/{total}] {progress_verb} {label}...")

    clear_progress()
    return [results_by_idx[i] for i in range(total)]


def extract_opponents_from_games(
    monthly_games: list[tuple[str, str, list[dict]]],
    target_user_lower: str,
) -> set[str]:
    opponents: set[str] = set()
    for _, _, games in monthly_games:
        for game in games:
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


def is_fpv_account(opponent_lower: str) -> tuple[str, bool]:
    url = f"https://api.chess.com/pub/player/{opponent_lower}"
    data = fetch_json(url)
    if not data:
        return opponent_lower, False
    status = str(data.get("status", "")).strip().lower()
    return opponent_lower, status == FPV_STATUS


def filter_fpv_opponents(unique_opponents: set[str]) -> set[str]:
    sorted_opps = sorted(unique_opponents)
    total_opps = len(sorted_opps)
    if not total_opps:
        return set()

    fpv_set: set[str] = set()
    workers = min(MAX_WORKERS, total_opps)
    completed = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [
            executor.submit(is_fpv_account, opp_lower)
            for opp_lower in sorted_opps
        ]
        for fut in concurrent.futures.as_completed(futures):
            opp_lower, is_fpv = fut.result()
            if is_fpv:
                fpv_set.add(opp_lower)
            completed += 1
            write_progress(
                f"[{completed}/{total_opps}] Checking FPV status for unique opponent ({opp_lower})..."
            )

    clear_progress()
    return fpv_set


def is_tournament_game(game: dict) -> bool:
    tournament_val = game.get("tournament")
    if isinstance(tournament_val, str):
        return bool(tournament_val.strip())
    return bool(tournament_val)


def filter_games_for_opponents(
    games: list[dict],
    target_user_lower: str,
    fpv_set: set[str],
    tournament_only: bool = False,
) -> list[tuple[str, str, str, str, bool]]:
    hits: list[tuple[str, str, str, str, bool]] = []
    for game in games:
        white_info = game.get("white")
        black_info = game.get("black")
        if not isinstance(white_info, dict) or not isinstance(black_info, dict):
            continue

        white = str(white_info.get("username", "")).strip()
        black = str(black_info.get("username", "")).strip()
        game_url = str(game.get("url", "")).strip()
        tournament_flag = is_tournament_game(game)

        if tournament_only and not tournament_flag:
            continue

        w_lower = white.lower()
        b_lower = black.lower()
        opponent = ""

        if w_lower == target_user_lower:
            opponent = black
        elif b_lower == target_user_lower:
            opponent = white
        else:
            if w_lower in fpv_set:
                opponent = white
            elif b_lower in fpv_set:
                opponent = black

        if opponent and opponent.lower() in fpv_set:
            hits.append((opponent, white, black, game_url, tournament_flag))

    hits.sort(key=lambda item: (item[0].lower(), item[3]))
    return hits


def fetch_latest_archive_month(opponent_lower: str) -> tuple[str, str | None]:
    url = f"https://api.chess.com/pub/player/{opponent_lower}/games/archives"
    data = fetch_json(url)
    if not data:
        return opponent_lower, None

    archives = data.get("archives")
    if not isinstance(archives, list) or not archives:
        return opponent_lower, None

    last_url = str(archives[-1]).strip()
    m = API_MONTH_RE.search(last_url)
    if not m:
        return opponent_lower, None
    return opponent_lower, f"{m.group(1)}_{m.group(2)}"


def fetch_latest_archive_months(matched_opponents: list[str]) -> dict[str, str | None]:
    latest_month_by_opp: dict[str, str | None] = {}
    total_opps = len(matched_opponents)
    if not total_opps:
        return latest_month_by_opp

    workers = min(MAX_WORKERS, total_opps)
    completed = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [
            executor.submit(fetch_latest_archive_month, opp_lower)
            for opp_lower in matched_opponents
        ]
        for fut in concurrent.futures.as_completed(futures):
            opp_lower, latest_ym = fut.result()
            latest_month_by_opp[opp_lower] = latest_ym
            completed += 1
            write_progress(
                f"[{completed}/{total_opps}] Checking latest month for FPV account ({opp_lower})..."
            )

    clear_progress()
    return latest_month_by_opp


def format_player(player_name: str, opponent_lower: str, suffix: str) -> str:
    if suffix and player_name.lower() == opponent_lower:
        return f"{player_name} {suffix}"
    return player_name


def default_log_filename(username: str) -> str:
    script_stem = Path(SCRIPT_NAME).stem
    stamp = datetime.datetime.now().strftime("%y%m%d")
    return f"{script_stem}-{username}-{stamp}.log"


def main() -> None:
    print(f"{SCRIPT_NAME} v{VERSION}")

    parser = argparse.ArgumentParser(
        description="Collate FPV opponents from Chess.com monthly archives via the public API."
    )
    parser.add_argument("username", help="Target Chess.com username")
    parser.add_argument(
        "-f",
        "--fpv",
        metavar="FILE",
        help="Optional file containing opponent usernames (one per line)",
    )
    parser.add_argument(
        "--start",
        metavar="YYYY-MM",
        help="Start archive month (YYYY-MM) to download/scan",
    )
    parser.add_argument(
        "--stop",
        metavar="YYYY-MM",
        help="Stop archive month (YYYY-MM) to download/scan",
    )
    parser.add_argument(
        "-t",
        "--tournament",
        action="store_true",
        help="Collate only tournament games",
    )
    parser.add_argument(
        "-l",
        "--log",
        nargs="?",
        const="__DEFAULT__",
        default=None,
        metavar="FILE",
        help="Write clean report output to FILE (default: <script>-<username>-YYMMDD.log)",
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

    if args.fpv:
        fpv_path = Path(args.fpv)
        fpv_opponents = load_fpv_opponents(fpv_path)
        source_line = f"FPV list: {fpv_path.name} ({len(fpv_opponents)} opponents)"
        monthly_games = fetch_all_monthly_games(archive_urls, progress_verb="Scanning")
    else:
        monthly_games = fetch_all_monthly_games(archive_urls, progress_verb="Fetching")
        all_opponents = extract_opponents_from_games(monthly_games, target_user_lower)
        fpv_opponents = filter_fpv_opponents(all_opponents)
        source_line = (
            f"FPV accounts: {len(fpv_opponents)} found among "
            f"{len(all_opponents)} unique opponents from {len(archive_urls)} monthly archives"
        )

    report_lines: list[str] = [
        source_line,
        f"Found {len(archive_urls)} monthly archive(s) for '{args.username}'.",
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

    total_matches = 0
    matched_names_lower: set[str] = set()
    results_by_month: list[tuple[str, str, list[tuple[str, str, str, str, bool]]]] = []

    for label, played_ym, games in monthly_games:
        hits = filter_games_for_opponents(
            games,
            target_user_lower,
            fpv_opponents,
            tournament_only=args.tournament,
        )
        results_by_month.append((label, played_ym, hits))
        total_matches += len(hits)
        for opp, _, _, _, _ in hits:
            matched_names_lower.add(opp.lower())

    unique_matched = sorted(matched_names_lower)
    latest_month_by_opp = fetch_latest_archive_months(unique_matched)

    body_lines: list[str] = []
    for label, played_ym, hits in results_by_month:
        if not hits:
            continue
        body_lines.append(f"=== {label} ===")
        for opp, white, black, game_url, is_tournament in hits:
            opp_lower = opp.lower()
            latest_ym = latest_month_by_opp.get(opp_lower)
            active_suffix = (
                f"(last active {latest_ym})"
                if latest_ym and played_ym and latest_ym != played_ym
                else ""
            )
            white_disp = format_player(white, opp_lower, active_suffix)
            black_disp = format_player(black, opp_lower, active_suffix)

            line = f"  {white_disp} vs. {black_disp}"
            if is_tournament:
                line += " (tournament)"
            body_lines.append(line)
            if game_url:
                body_lines.append(f"    {game_url}")
        body_lines.append("")

    summary_line = (
        f"Total matched games: {total_matches} "
        f"({len(matched_names_lower)}/{len(fpv_opponents)} FPV opponents found)"
    )
    body_lines.append(summary_line)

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


if __name__ == "__main__":
    main()
