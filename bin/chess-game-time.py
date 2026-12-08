#!/usr/bin/env python3
"""
chess-game-time.py - Calculate elapsed chess game duration from clock values or a PGN file.

Copyright (C) 2026 Tyrin R. Price
License: GPL-3.0-or-later
Version: 1.1.0
"""

import argparse
import os
import re
import sys

__version__ = "1.1.0"

HEADER_RE = re.compile(r'^\[(\w+)\s+"(.*)"\]$')
CLK_RE = re.compile(r'\[%clk\s+([0-9:.]+)\]')


def parse_clock(clock_str: str) -> float:
    """Parse a clock string (SS, MM:SS, or HH:MM:SS, with optional decimals) into seconds."""
    parts = clock_str.strip().split(":")
    try:
        values = [float(p) for p in parts]
    except ValueError as exc:
        raise ValueError(f"Invalid clock format: '{clock_str}'") from exc

    if len(values) == 1:
        return values[0]
    if len(values) == 2:
        minutes, seconds = values
        return minutes * 60 + seconds
    if len(values) == 3:
        hours, minutes, seconds = values
        return hours * 3600 + minutes * 60 + seconds
    raise ValueError(f"Invalid clock format: '{clock_str}'")


def format_hhmmss(total_seconds: float) -> str:
    """Format seconds into HH:MM:SS (rounding to nearest whole second)."""
    rounded = round(total_seconds)
    sign = "-" if rounded < 0 else ""
    rounded = abs(rounded)
    hours, rem = divmod(rounded, 3600)
    minutes, seconds = divmod(rem, 60)
    return f"{sign}{hours:02d}:{minutes:02d}:{seconds:02d}"


def calc_elapsed(
    base_sec: float,
    inc_sec: float,
    white_moves: int,
    black_moves: int,
    white_rem: float,
    black_rem: float,
) -> tuple[float, float, float]:
    """Return (white_spent, black_spent, total_elapsed) in seconds."""
    white_spent = (base_sec + white_moves * inc_sec) - white_rem
    black_spent = (base_sec + black_moves * inc_sec) - black_rem
    return white_spent, black_spent, white_spent + black_spent


def parse_time_control(tc_str: str) -> tuple[float, float] | None:
    """Parse PGN TimeControl tag ('base+inc' or 'base') into (base_sec, inc_sec)."""
    if not tc_str or tc_str in ("-", "?", "*"):
        return None
    stage = tc_str.split(":")[0]
    if "+" in stage:
        base_part, inc_part = stage.split("+", 1)
    else:
        base_part, inc_part = stage, "0"
    try:
        return float(base_part), float(inc_part)
    except ValueError:
        return None


def iter_pgn_games(pgn_path: str):
    """Yield (headers_dict, movetext_str) for each game in a PGN file."""
    headers: dict[str, str] = {}
    moves_lines: list[str] = []
    in_movetext = False

    with open(pgn_path, "r", encoding="utf-8", errors="replace") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line:
                if in_movetext and moves_lines:
                    yield headers, " ".join(moves_lines)
                    headers = {}
                    moves_lines = []
                    in_movetext = False
                elif headers:
                    in_movetext = True
                continue

            m = HEADER_RE.match(line)
            if m and not in_movetext:
                headers[m.group(1)] = m.group(2)
            else:
                in_movetext = True
                moves_lines.append(line)

    if headers or moves_lines:
        yield headers, " ".join(moves_lines)


def run_pgn(pgn_path: str) -> int:
    try:
        games = list(iter_pgn_games(pgn_path))
    except OSError as exc:
        print(f"Error reading PGN: {exc}", file=sys.stderr)
        return 1

    if not games:
        print("No games found in PGN.", file=sys.stderr)
        return 1

    total_all = 0.0
    counted = 0

    for idx, (headers, movetext) in enumerate(games, start=1):
        tc = parse_time_control(headers.get("TimeControl", ""))
        clocks = CLK_RE.findall(movetext)
        if tc is None or len(clocks) < 2:
            continue

        base_sec, inc_sec = tc
        white_clocks = clocks[0::2]
        black_clocks = clocks[1::2]

        white_moves = len(white_clocks)
        black_moves = len(black_clocks)
        white_rem = parse_clock(white_clocks[-1])
        black_rem = parse_clock(black_clocks[-1])

        w_spent, b_spent, elapsed = calc_elapsed(
            base_sec, inc_sec, white_moves, black_moves, white_rem, black_rem
        )
        total_all += elapsed
        counted += 1

        white_name = headers.get("White", "?")
        black_name = headers.get("Black", "?")
        tc_label = headers.get("TimeControl", "?")
        print(
            f"Game {idx}: {white_name} vs {black_name} [{tc_label}] | "
            f"W: {format_hhmmss(w_spent)} ({white_moves}m) | "
            f"B: {format_hhmmss(b_spent)} ({black_moves}m) | "
            f"Elapsed: {format_hhmmss(elapsed)}"
        )

    if counted == 0:
        print("No games with valid TimeControl and clock data found.", file=sys.stderr)
        return 1

    if counted > 1:
        print(f"\nTotal across {counted} games: {format_hhmmss(total_all)}")

    return 0


def run_interactive() -> int:
    try:
        base_minutes = float(input("Base time in minutes: ").strip())
        increment_sec = float(input("Increment in seconds: ").strip())
        white_moves = int(input("White # moves: ").strip())
        black_moves = int(input("Black # moves: ").strip())
        white_clock_str = input("Clock for White at end of game (MM:SS or HH:MM:SS): ").strip()
        black_clock_str = input("Clock for Black at end of game (MM:SS or HH:MM:SS): ").strip()

        white_rem = parse_clock(white_clock_str)
        black_rem = parse_clock(black_clock_str)
    except (ValueError, EOFError, KeyboardInterrupt) as exc:
        print(f"\nError: {exc}", file=sys.stderr)
        return 1

    w_spent, b_spent, elapsed = calc_elapsed(
        base_minutes * 60.0, increment_sec, white_moves, black_moves, white_rem, black_rem
    )

    print()
    print(f"White spent:  {format_hhmmss(w_spent)}")
    print(f"Black spent:  {format_hhmmss(b_spent)}")
    print(f"Elapsed time: {format_hhmmss(elapsed)}")

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Calculate elapsed chess game duration from clocks or a PGN file."
    )
    parser.add_argument("-p", "--pgn", metavar="FILE", help="PGN file to analyze")
    parser.add_argument(
        "-v", "--version", action="version", version=f"%(prog)s {__version__}"
    )
    args = parser.parse_args()

    print(f"{os.path.basename(__file__)} v{__version__}")

    if args.pgn:
        return run_pgn(args.pgn)
    return run_interactive()


if __name__ == "__main__":
    sys.exit(main())
