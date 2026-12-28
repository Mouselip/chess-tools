#!/home/tyrin/.local/share/python-global-venv/bin/python

# chesscom-archive-parser.py
# Copyright (C) 2026 Tyrin Price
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

"""
Usage:
  chesscom-archive-parser.py <chess.com_username>
  chesscom-archive-parser.py -h | --help
  chesscom-archive-parser.py -v | --version

Description:
  Downloads all PGN game archives for a specified Chess.com username, extracts
  unique opponent usernames, fetches their account details via the Chess.com public API,
  and generates categorized CSV/TXT reports.

Output Locations:
  - Game PGNs are saved in an 'archives' subdirectory within the current working directory (./archives/).
  - Generated reports, logs, and CSV/TXT files are output directly into the current working directory.

Notes:
  - Archive downloads are cached: if a monthly PGN file already exists in ./archives/, downloading is skipped.
  - All outbound HTTP/HTTPS requests are restricted strictly to IPv4.
"""

import sys
import os
import re
import socket
import datetime
import csv
import time
import random
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry
import urllib3.util.connection as urllib3_cn
import chess.pgn

__version__ = "1.3.0"
MAX_WORKERS = 2
API_MAX_ATTEMPTS = 4
_thread_local = threading.local()
HEADERS = {"User-Agent": "chesscom-archive-parser (username: mouselip; contact: tyrin@example.com)"}


def create_retry_session():
    """Creates a requests session that automatically retries network failures."""
    session = requests.Session()
    session.headers.update(HEADERS)
    retries = Retry(
        total=3,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retries)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def force_ipv4():
    """Force urllib3/requests to use IPv4 (AF_INET) exclusively."""
    def allowed_gai_family():
        return socket.AF_INET

    urllib3_cn.allowed_gai_family = allowed_gai_family


force_ipv4()


def print_usage_and_exit(code=0):
    print(__doc__.strip())
    sys.exit(code)


def validate_user_exists(username):
    """
    Verify if a Chess.com username exists before proceeding.
    Returns True if valid, False if 404 or missing profile.
    """
    api_url = f"https://api.chess.com/pub/player/{username}"
    try:
        http = session if session is not None else get_thread_session()
        resp = http.get(api_url, timeout=10)
        if resp.status_code == 404:
            return False
        resp.raise_for_status()
        return True
    except requests.RequestException:
        return False


def get_archive_urls(username):
    url = f"https://api.chess.com/pub/player/{username}/games/archives"
    try:
        resp = requests.get(url, headers=HEADERS)
        resp.raise_for_status()
        return resp.json().get("archives", [])
    except requests.RequestException as e:
        print(f"❌ HTTP error: {e}")
        return []


def download_pgn(username, archive_url, download_dir):
    date_segment = archive_url.split("/")[-2:]
    date_str = "-".join(date_segment)
    filename = f"{username}_{date_str}.pgn"
    filepath = os.path.join(download_dir, filename)

    if os.path.exists(filepath):
        print(f"✅ Already downloaded: {filename}")
        return filepath

    pgn_url = f"{archive_url}/pgn"
    try:
        resp = requests.get(pgn_url, headers=HEADERS)
        resp.raise_for_status()
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(resp.text)
        print(f"⬇️  Downloaded: {filename}")
        return filepath
    except requests.RequestException as e:
        print(f"❌ Failed to download {pgn_url}: {e}")
        return None


def extract_opponents_from_pgn_files(username, archive_dir):
    opponents = set()
    for filename in os.listdir(archive_dir):
        if not filename.endswith(".pgn"):
            continue
        filepath = os.path.join(archive_dir, filename)
        with open(filepath, "r", encoding="utf-8") as f:
            while True:
                game = chess.pgn.read_game(f)
                if game is None:
                    break
                white = game.headers.get("White", "").lower()
                black = game.headers.get("Black", "").lower()
                if white == username.lower():
                    opponents.add(black)
                elif black == username.lower():
                    opponents.add(white)
    return sorted(opponents)


def find_game_url_for_opponent(opp_username, archive_dir):
    """
    Search local PGN files in archive_dir for a game involving opp_username
    and return the game's [Link] header URL, or None if not found.
    """
    target = opp_username.lower()
    for filename in sorted(os.listdir(archive_dir)):
        if not filename.endswith(".pgn"):
            continue
        filepath = os.path.join(archive_dir, filename)
        with open(filepath, "r", encoding="utf-8") as f:
            while True:
                game = chess.pgn.read_game(f)
                if game is None:
                    break
                white = game.headers.get("White", "").lower()
                black = game.headers.get("Black", "").lower()
                if white == target or black == target:
                    link = game.headers.get("Link", "").strip()
                    if link:
                        return link
    return None


def resolve_updated_username_from_game_url(session, game_url, target_username, timeout=10):
    """Queries /callback/live/game/<id> JSON pgnHeaders to recover an opponent's current username."""
    if not game_url:
        return None
    game_id = game_url.rstrip("/").split("/")[-1]
    callback_url = f"https://www.chess.com/callback/live/game/{game_id}"
    try:
        resp = session.get(callback_url, timeout=timeout)
        if resp.status_code != 200:
            return None
        payload = resp.json()
        pgn_headers = payload.get("game", {}).get("pgnHeaders", {})
        for key in ("White", "Black"):
            name = pgn_headers.get(key)
            if name and name.strip().lower() != target_username.lower():
                return name.strip().lower()
    except Exception:
        return None
    return None


def get_thread_session():
    """Returns a per-thread requests.Session for safe parallel HTTP lookups."""
    if not hasattr(_thread_local, "session"):
        _thread_local.session = create_retry_session()
    return _thread_local.session


def fetch_account_info(username, session=None):
    """
    Fetch account info for a single Chess.com username.

    Returns (info_dict, error_message, status_code)

    info_dict is None on error.
    error_message is None on success.
    status_code is an int when available, otherwise None.
    """
    api_url = f"https://api.chess.com/pub/player/{username}"
    try:
        resp = requests.get(api_url, headers=HEADERS)
        status_code = resp.status_code
        if status_code == 404:
            return None, "Not found", status_code
        resp.raise_for_status()
        data = resp.json()
        return {
            "Player_id": data.get("player_id"),
            "API_URL": api_url,
            "User_URL": f"https://www.chess.com/member/{data.get('username', username)}",
            "Username": data.get("username", ""),
            "Title": data.get("title", ""),
            "Followers": data.get("followers", 0),
            "Country": data.get("country", "").split("/")[-1],
            "Last_online": data.get("last_online", 0),
            "Joined": data.get("joined", 0),
            "Status": data.get("status", ""),
            "League": data.get("league", ""),
        }, None, status_code
    except requests.RequestException as e:
        status_code = None
        if hasattr(e, "response") and e.response is not None:
            try:
                status_code = e.response.status_code
            except Exception:
                status_code = None
        return None, str(e), status_code


def is_transient_error(status_code):
    """
    Classify errors for retry decisions.

    Transient:
      - status_code is None (network type failure)
      - status_code == 429
      - 500 <= status_code < 600

    Permanent:
      - everything else
    """
    if status_code is None:
        return True
    if status_code == 429:
        return True
    if 500 <= status_code < 600:
        return True
    return False


def fetch_with_retries(opp, reqfile, max_attempts=3):
    """
    Fetch account info for opp with bounded retries on transient errors.
    Returns (info, last_error).
    """
    attempt = 0
    success = False
    last_error = None
    info = None
    had_error = False

    while attempt < max_attempts and not success:
        attempt += 1
        info, error, status_code = fetch_account_info(opp)
        now_str = datetime.datetime.now().isoformat(timespec="seconds")

        if info is not None:
            success = True
            if had_error:
                note = "resolved_after_retry"
                reqfile.write(
                    f"{now_str}|{opp}|{attempt}|SUCCESS|{status_code}|{note}\n"
                )
            break

        last_error = error
        transient = is_transient_error(status_code)
        had_error = True

        if transient:
            note = f"transient_error:{error}"
        else:
            note = f"permanent_error:{error}"

        reqfile.write(
            f"{now_str}|{opp}|{attempt}|ERROR|{status_code}|{note}\n"
        )

        if not transient:
            break

        if attempt < max_attempts:
            sleep_seconds = 10 * attempt
            print(
                f"   transient error for {opp} (status={status_code}), "
                f"retrying in {sleep_seconds} seconds..."
            )
            time.sleep(sleep_seconds)

    if success and info is not None:
        return info, None
    return None, last_error if last_error is not None else "Unknown error"


def write_account_to_csvs(opp, info, writer, writer_fpv, writer_abuse, writer_self, errfile):
    """Write a fetched account dict to the main CSV and appropriate closed CSV."""
    writer.writerow(info)
    status = str(info.get("Status", "")).strip().lower()
    if status == "closed:fair_play_violations":
        writer_fpv.writerow(info)
    elif status == "closed:abuse":
        writer_abuse.writerow(info)
    elif status == "closed":
        writer_self.writerow(info)
    elif status.startswith("closed"):
        print(f"⚠️  Unmatched closed status for {opp}: '{status}'")
        errfile.write(f"{opp}: unmatched closed status '{status}'\n")


def main():
    if len(sys.argv) == 2 and sys.argv[1] in ("-v", "--version"):
        print(f"chesscom-archive-parser v{__version__}")
        sys.exit(0)

    if len(sys.argv) != 2 or sys.argv[1] in ("-h", "--help"):
        print_usage_and_exit(
            code=0 if len(sys.argv) == 2 and sys.argv[1] in ("-h", "--help") else 1
        )

    print(f"chesscom-archive-parser v{__version__}")

    username = sys.argv[1].strip().lower()

    # Early validation check before touch/creation of any local files/dirs
    print(f"🔍 Validating Chess.com user '{username}'...")
    if not validate_user_exists(username):
        print(f"❌ Error: Chess.com username '{username}' does not exist.")
        sys.exit(1)

    cwd = os.getcwd()
    archive_dir = os.path.join(cwd, "archives")

    print(f"ℹ️  Report output location: {cwd}")
    print(f"ℹ️  PGN archives directory:  {archive_dir}")

    timestamp = datetime.datetime.now().strftime("%y%m%d%H%M")
    opponents_file = f"{timestamp}-opponents.txt"
    data_file = f"{timestamp}-opp-data.csv"
    error_log = f"{timestamp}-error.log"
    request_log = f"{timestamp}-requests.log"
    fpv_file = f"{timestamp}-fpv.csv"
    abuse_file = f"{timestamp}-abuse.csv"
    self_file = f"{timestamp}-self.csv"

    os.makedirs(archive_dir, exist_ok=True)

    print(f"\n📁 Downloading Chess.com archives for '{username}' to: {archive_dir}")
    archive_urls = get_archive_urls(username)
    for url in archive_urls:
        download_pgn(username, url, archive_dir)

    print("\n👥 Extracting opponent usernames...")
    opponents = extract_opponents_from_pgn_files(username, archive_dir)
    resolved_opponents = set()
    written_usernames = set()

    session = create_retry_session()
    print("\n🌐 Fetching account info from Chess.com API...")
    with open(data_file, "w", newline="") as csvfile, \
         open(fpv_file, "w", newline="") as fpv_csv, \
         open(abuse_file, "w", newline="") as abuse_csv, \
         open(self_file, "w", newline="") as self_csv, \
         open(error_log, "w") as errfile, \
         open(request_log, "w") as reqfile:

        fieldnames = [
            "Player_id",
            "API_URL",
            "User_URL",
            "Username",
            "Title",
            "Followers",
            "Country",
            "Last_online",
            "Joined",
            "Status",
            "League",
        ]
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
        writer_fpv = csv.DictWriter(fpv_csv, fieldnames=fieldnames)
        writer_abuse = csv.DictWriter(abuse_csv, fieldnames=fieldnames)
        writer_self = csv.DictWriter(self_csv, fieldnames=fieldnames)

        writer.writeheader()
        writer_fpv.writeheader()
        writer_abuse.writeheader()
        writer_self.writeheader()

        # request_log header
        reqfile.write("timestamp|username|attempt|result|status_code|note\n")

        def handle_account_result(opp, info, last_error):
            if info is not None:
                resolved_opponents.add(opp)
                if opp not in written_usernames:
                    write_account_to_csvs(
                        opp, info, writer, writer_fpv, writer_abuse, writer_self, errfile
                    )
                    written_usernames.add(opp)
                return

            print(f"\n⚠️  Failed to fetch {opp}: {last_error}")
            if last_error == "Not found":
                game_url = find_game_url_for_opponent(opp, archive_dir)
                if game_url:
                    print(f"   🔗 Game URL for {opp}: {game_url}")
                    new_opp = resolve_updated_username_from_game_url(session, game_url, username)
                    if new_opp and new_opp != opp:
                        print(f"   🔄 Resolved updated username for {opp}: {new_opp}")
                        errfile.write(
                            f"{opp}: {last_error} | Game URL: {game_url} | Updated username: {new_opp}\n"
                        )
                        resolved_opponents.add(new_opp)
                        if new_opp not in written_usernames:
                            print(f"   🌐 Fetching updated username: {new_opp}")
                            new_info, new_error = fetch_with_retries(new_opp, reqfile)
                            if new_info is not None:
                                write_account_to_csvs(
                                    new_opp, new_info, writer, writer_fpv, writer_abuse, writer_self, errfile
                                )
                                written_usernames.add(new_opp)
                            else:
                                print(f"   ⚠️  Failed to fetch updated username {new_opp}: {new_error}")
                                errfile.write(
                                    f"{new_opp} (resolved from {opp}): {new_error} | Game URL: {game_url}\n"
                                )
                    else:
                        print(f"   ⚠️  Could not resolve updated username from {game_url}")
                        errfile.write(
                            f"{opp}: {last_error} | Game URL: {game_url} | Updated username: unresolved\n"
                        )
                        resolved_opponents.add(opp)
                else:
                    print(f"   ⚠️  No game URL found in archives for {opp}")
                    errfile.write(
                        f"{opp}: {last_error} | Game URL: not found in archives | Updated username: unresolved\n"
                    )
                    resolved_opponents.add(opp)
            else:
                errfile.write(f"{opp}: {last_error}\n")
                resolved_opponents.add(opp)

        total = len(opponents)
        failed_queue = []

        # Pass 1: 2-worker parallel HTTP lookups
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            futures = {executor.submit(fetch_account_info, opp): opp for opp in opponents}
            for idx, future in enumerate(as_completed(futures), start=1):
                opp = futures[future]
                info, error, status_code = future.result()
                print(f"\r[Pass 1: {idx}/{total}] {opp:25}", end="")
                sys.stdout.flush()
                if info is not None:
                    handle_account_result(opp, info, None)
                elif is_transient_error(status_code):
                    failed_queue.append((opp, error, status_code))
                else:
                    now_str = datetime.datetime.now().isoformat(timespec='seconds')
                    reqfile.write(f"{now_str}|{opp}|1|ERROR|{status_code}|permanent_error:{error}\n")
                    handle_account_result(opp, None, error)

        # Pass 2: serial fallback on main thread for transient errors
        if failed_queue:
            print(f"\n\nRetrying {len(failed_queue)} transient failure(s) serially...")
            for idx, (opp, _, _) in enumerate(failed_queue, start=1):
                print(f"\r[Pass 2: {idx}/{len(failed_queue)}] {opp:25}", end="")
                sys.stdout.flush()
                info, last_error = fetch_with_retries(opp, reqfile, max_attempts=API_MAX_ATTEMPTS)
                handle_account_result(opp, info, last_error)
                time.sleep(0.3)
        print("")

    with open(opponents_file, "w") as f:
        for opp in sorted(resolved_opponents):
            f.write(f"{opp}\n")
    print(f"\n✅ Saved updated opponents to {opponents_file}")
    print(f"✅ Account data saved to {data_file}")
    print(f"📄 Errors logged to {error_log}")
    print(f"📄 Request attempts logged to {request_log}")
    print(f"📄 FPV accounts saved to {fpv_file}")
    print(f"📄 Abuse accounts saved to {abuse_file}")
    print(f"📄 Closed (self) accounts saved to {self_file}")

    def extract_usernames_from_csv(csv_path, txt_path):
        with open(csv_path, newline="") as csvfile, open(txt_path, "w") as txtfile:
            reader = csv.DictReader(csvfile)
            for row in reader:
                txtfile.write(f"{row['Username'].lower()}\n")

    extract_usernames_from_csv(fpv_file, f"{timestamp}-fpv.txt")
    extract_usernames_from_csv(abuse_file, f"{timestamp}-abuse.txt")
    extract_usernames_from_csv(self_file, f"{timestamp}-self.txt")

    print(f"📄 FPV usernames saved to {timestamp}-fpv.txt")
    print(f"📄 Abuse usernames saved to {timestamp}-abuse.txt")
    print(f"📄 Self usernames saved to {timestamp}-self.txt")


if __name__ == "__main__":
    main()
