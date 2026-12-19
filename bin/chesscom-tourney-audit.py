#!/usr/bin/env python3
"""
chesscom-tourney-audit.py - Audit a Chess.com player's tournament game results
against a specified opponent rating band via the Chess.com Published-Data API.

Version:   1.0.0
Copyright: (C) 2026 Tyrin R. Price (Mouselip)
License:   GNU General Public License v3.0 or later (GPL-3.0-or-later)

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""

import argparse
import json
import sys
import urllib.request
from urllib.error import HTTPError, URLError

VERSION = "1.0.0"
USER_AGENT = (
    f"chesscom-tourney-audit/{VERSION} (https://github.com/Mouselip/chess-tools)"
)

LOSS_RESULTS = {
    "checkmated",
    "timeout",
    "resigned",
    "abandoned",
    "lose",
    "kingofthehill",
    "threecheck",
    "bughousepartnerlose",
}


def fetch_json(url: str) -> dict:
    """Fetch JSON data from the Chess.com Published-Data API."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))#!/usr/bin/env python3
"""
chesscom-tourney-audit.py - Audit a Chess.com player's tournament game results
against a specified opponent rating band via the Chess.com Published-Data API.

Version:   1.0.0
Copyright: (C) 2026 Tyrin R. Price (Mouselip)
License:   GNU General Public License v3.0 or later (GPL-3.0-or-later)

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""

import argparse
import json
import sys
import urllib.request
from urllib.error import HTTPError, URLError

VERSION = "1.0.0"
USER_AGENT = (
    f"chesscom-tourney-audit/{VERSION} (https://github.com/Mouselip/chess-tools)"
)

LOSS_RESULTS = {
    "checkmated",
    "timeout",
    "resigned",
    "abandoned",
    "lose",
    "kingofthehill",
    "threecheck",
    "bughousepartnerlose",
}


def fetch_json(url: str) -> dict:
    """Fetch JSON data from the Chess.com Published-Data API."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_result(result_str: str) -> str:
    """Normalize a player's PubAPI result string to W, L, or D."""
    if result_str == "win":
        return "W"
    if result_str in LOSS_RESULTS:
        return "L"
    return "D"


def format_outcome(
    target_user: str, opp_user: str, res: str, my_result: str, opp_result: str
) -> str:
    """Return an explicit human-readable outcome showing who caused the result."""
    if res == "W":
        return f"{opp_user} {opp_result}"
    if res == "L":
        return f"{target_user} {my_result}"
    return f"draw ({my_result})"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chesscom-tourney-audit.py",
        description=(
            "Audit a Chess.com player's tournament W/L/D record against opponents "
            "within a given rating band using the Chess.com PubAPI."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  chesscom-tourney-audit.py akiuara\n"
            "  chesscom-tourney-audit.py akiuara --min-rating 900 --max-rating 1200\n"
            "  chesscom-tourney-audit.py akiuara --min-rating 900 --max-rating 1200 --months 6\n"
            "  chesscom-tourney-audit.py akiuara --show 25\n"
            "  chesscom-tourney-audit.py akiuara --show 0\n"
        ),
    )
    parser.add_argument("username", help="Target Chess.com username")
    parser.add_argument(
        "--min-rating",
        dest="min_rating",
        type=int,
        default=900,
        help="Minimum opponent rating (default: 900)",
    )
    parser.add_argument(
        "--max-rating",
        dest="max_rating",
        type=int,
        default=1200,
        help="Maximum opponent rating (default: 1200)",
    )
    parser.add_argument(
        "--months",
        type=int,
        default=0,
        help="Limit to the most recent N monthly archives (default: 0 = all available)",
    )
    parser.add_argument(
        "--show",
        type=int,
        default=None,
        help="Limit displayed individual games to the most recent N (default: show all; 0 = summary only)",
    )
    parser.add_argument(
        "-v",
        "--version",
        action="version",
        version=f"%(prog)s {VERSION}",
    )
    return parser


def main() -> None:
    parser = build_parser()
    if len(sys.argv) == 1:
        parser.print_help()
        sys.exit(0)

    args = parser.parse_args()
    target_user = args.username.lower()

    if args.min_rating > args.max_rating:
        sys.exit(
            f"Error: --min-rating ({args.min_rating}) cannot be greater than "
            f"--max-rating ({args.max_rating})."
        )
    if args.show is not None and args.show < 0:
        sys.exit(f"Error: --show ({args.show}) cannot be negative.")
    if args.months < 0:
        sys.exit(f"Error: --months ({args.months}) cannot be negative.")

    try:
        archives_data = fetch_json(
            f"https://api.chess.com/pub/player/{target_user}/games/archives"
        )
        archives = archives_data.get("archives", [])
    except (HTTPError, URLError) as e:
        sys.exit(f"Failed to fetch archives for {args.username}: {e}")

    if args.months > 0:
        archives = archives[-args.months:]

    stats = {
        "all": {"W": 0, "L": 0, "D": 0},
        "bullet": {"W": 0, "L": 0, "D": 0},
        "blitz": {"W": 0, "L": 0, "D": 0},
        "rapid": {"W": 0, "L": 0, "D": 0},
        "daily": {"W": 0, "L": 0, "D": 0},
    }
    matches = []

    for url in archives:
        try:
            games = fetch_json(url).get("games", [])
        except (HTTPError, URLError) as e:
            print(f"Warning: skipping {url}: {e}", file=sys.stderr)
            continue

        for g in games:
            if "tournament" not in g:
                continue

            white = g.get("white", {})
            black = g.get("black", {})

            if white.get("username", "").lower() == target_user:
                me, opp = white, black
            elif black.get("username", "").lower() == target_user:
                me, opp = black, white
            else:
                continue

            opp_rating = opp.get("rating", 0)
            if not (args.min_rating <= opp_rating <= args.max_rating):
                continue

            my_res_raw = me.get("result", "")
            opp_res_raw = opp.get("result", "")
            res = get_result(my_res_raw)
            tc = g.get("time_class", "other")

            stats["all"][res] += 1
            if tc in stats:
                stats[tc][res] += 1

            opp_name = opp.get("username", "?")
            matches.append(
                {
                    "url": g.get("url", ""),
                    "tourn": g.get("tournament", "").rstrip("/").split("/")[-1],
                    "tc": tc,
                    "my_r": me.get("rating", 0),
                    "opp": opp_name,
                    "opp_r": opp_rating,
                    "res": res,
                    "outcome": format_outcome(
                        args.username, opp_name, res, my_res_raw, opp_res_raw
                    ),
                }
            )

    print(
        f"\n=== {args.username} | Tournament games vs "
        f"{args.min_rating}-{args.max_rating} ==="
    )
    for k, v in stats.items():
        total = v["W"] + v["L"] + v["D"]
        if total == 0:
            continue
        score = (v["W"] + 0.5 * v["D"]) / total * 100
        print(
            f"  {k.capitalize():<7}: {total:3d} games | "
            f"W:{v['W']:3d}  L:{v['L']:3d}  D:{v['D']:3d}  | Score: {score:5.1f}%"
        )

    if not matches:
        print("\nNo matching tournament games found.")
        return

    if args.show == 0:
        return

    display_games = matches if args.show is None else matches[-args.show:]
    if args.show is None or args.show >= len(matches):
        header = f"\n--- All {len(matches)} matching tournament games ---"
    else:
        header = (
            f"\n--- Most recent {len(display_games)} of {len(matches)} "
            f"matching tournament games ---"
        )

    print(header)
    for m in display_games:
        print(
            f"  [{m['res']}] {m['tc']:<6} | {m['tourn']:<26} | "
            f"{m['my_r']} vs {m['opp']} ({m['opp_r']}) | "
            f"{m['outcome']} | {m['url']}"
        )


if __name__ == "__main__":
    main()


def get_result(result_str: str) -> str:
    """Normalize a player's PubAPI result string to W, L, or D."""
    if result_str == "win":
        return "W"
    if result_str in LOSS_RESULTS:
        return "L"
    return "D"


def format_outcome(
    target_user: str, opp_user: str, res: str, my_result: str, opp_result: str
) -> str:
    """Return an explicit human-readable outcome showing who caused the result."""
    if res == "W":
        return f"{opp_user} {opp_result}"
    if res == "L":
        return f"{target_user} {my_result}"
    return f"draw ({my_result})"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chesscom-tourney-audit.py",
        description=(
            "Audit a Chess.com player's tournament W/L/D record against opponents "
            "within a given rating band using the Chess.com PubAPI."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  chesscom-tourney-audit.py akiuara\n"
            "  chesscom-tourney-audit.py akiuara --min-rating 900 --max-rating 1200\n"
            "  chesscom-tourney-audit.py akiuara --min-rating 900 --max-rating 1200 --months 6\n"
            "  chesscom-tourney-audit.py akiuara --show 25\n"
            "  chesscom-tourney-audit.py akiuara --show 0\n"
        ),
    )
    parser.add_argument("username", help="Target Chess.com username")
    parser.add_argument(
        "--min-rating",
        dest="min_rating",
        type=int,
        default=900,
        help="Minimum opponent rating (default: 900)",
    )
    parser.add_argument(
        "--max-rating",
        dest="max_rating",
        type=int,
        default=1200,
        help="Maximum opponent rating (default: 1200)",
    )
    parser.add_argument(
        "--months",
        type=int,
        default=0,
        help="Limit to the most recent N monthly archives (default: 0 = all available)",
    )
    parser.add_argument(
        "--show",
        type=int,
        default=None,
        help="Limit displayed individual games to the most recent N (default: show all; 0 = summary only)",
    )
    parser.add_argument(
        "-v",
        "--version",
        action="version",
        version=f"%(prog)s {VERSION}",
    )
    return parser


def main() -> None:
    parser = build_parser()
    if len(sys.argv) == 1:
        parser.print_help()
        sys.exit(0)

    args = parser.parse_args()
    target_user = args.username.lower()

    if args.min_rating > args.max_rating:
        sys.exit(
            f"Error: --min-rating ({args.min_rating}) cannot be greater than "
            f"--max-rating ({args.max_rating})."
        )
    if args.show is not None and args.show < 0:
        sys.exit(f"Error: --show ({args.show}) cannot be negative.")
    if args.months < 0:
        sys.exit(f"Error: --months ({args.months}) cannot be negative.")

    try:
        archives_data = fetch_json(
            f"https://api.chess.com/pub/player/{target_user}/games/archives"
        )
        archives = archives_data.get("archives", [])
    except (HTTPError, URLError) as e:
        sys.exit(f"Failed to fetch archives for {args.username}: {e}")

    if args.months > 0:
        archives = archives[-args.months:]

    stats = {
        "all": {"W": 0, "L": 0, "D": 0},
        "bullet": {"W": 0, "L": 0, "D": 0},
        "blitz": {"W": 0, "L": 0, "D": 0},
        "rapid": {"W": 0, "L": 0, "D": 0},
        "daily": {"W": 0, "L": 0, "D": 0},
    }
    matches = []

    for url in archives:
        try:
            games = fetch_json(url).get("games", [])
        except (HTTPError, URLError) as e:
            print(f"Warning: skipping {url}: {e}", file=sys.stderr)
            continue

        for g in games:
            if "tournament" not in g:
                continue

            white = g.get("white", {})
            black = g.get("black", {})

            if white.get("username", "").lower() == target_user:
                me, opp = white, black
            elif black.get("username", "").lower() == target_user:
                me, opp = black, white
            else:
                continue

            opp_rating = opp.get("rating", 0)
            if not (args.min_rating <= opp_rating <= args.max_rating):
                continue

            my_res_raw = me.get("result", "")
            opp_res_raw = opp.get("result", "")
            res = get_result(my_res_raw)
            tc = g.get("time_class", "other")

            stats["all"][res] += 1
            if tc in stats:
                stats[tc][res] += 1

            opp_name = opp.get("username", "?")
            matches.append(
                {
                    "url": g.get("url", ""),
                    "tourn": g.get("tournament", "").rstrip("/").split("/")[-1],
                    "tc": tc,
                    "my_r": me.get("rating", 0),
                    "opp": opp_name,
                    "opp_r": opp_rating,
                    "res": res,
                    "outcome": format_outcome(
                        args.username, opp_name, res, my_res_raw, opp_res_raw
                    ),
                }
            )

    print(
        f"\n=== {args.username} | Tournament games vs "
        f"{args.min_rating}-{args.max_rating} ==="
    )
    for k, v in stats.items():
        total = v["W"] + v["L"] + v["D"]
        if total == 0:
            continue
        score = (v["W"] + 0.5 * v["D"]) / total * 100
        print(
            f"  {k.capitalize():<7}: {total:3d} games | "
            f"W:{v['W']:3d}  L:{v['L']:3d}  D:{v['D']:3d}  | Score: {score:5.1f}%"
        )

    if not matches:
        print("\nNo matching tournament games found.")
        return

    if args.show == 0:
        return

    display_games = matches if args.show is None else matches[-args.show:]
    if args.show is None or args.show >= len(matches):
        header = f"\n--- All {len(matches)} matching tournament games ---"
    else:
        header = (
            f"\n--- Most recent {len(display_games)} of {len(matches)} "
            f"matching tournament games ---"
        )

    print(header)
    for m in display_games:
        print(
            f"  [{m['res']}] {m['tc']:<6} | {m['tourn']:<26} | "
            f"{m['my_r']} vs {m['opp']} ({m['opp_r']}) | "
            f"{m['outcome']} | {m['url']}"
        )


if __name__ == "__main__":
    main()
