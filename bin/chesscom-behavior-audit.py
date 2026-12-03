#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
chesscom-behavior-audit.py — Quantitative chess playing-tendency & behavior audit.

Copyright (C) 2026 Tyrin R. Price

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
import logging
import os
import re
import statistics
import sys
import textwrap
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional, Tuple

import chess
import chess.pgn

__version__ = "1.0.2"

PIECE_VALUES = {
    chess.PAWN: 1,
    chess.KNIGHT: 3,
    chess.BISHOP: 3,
    chess.ROOK: 5,
    chess.QUEEN: 9,
}

CLK_RE = re.compile(r"\[%clk\s+(\d+):(\d+):(\d+(?:\.\d+)?)\]")


def parse_args() -> argparse.Namespace:
    epilog = """usage examples:
  Audit all games for a player in a PGN file:
    %(prog)s -u Mouselip games.pgn

  Audit and write full log to games.log:
    %(prog)s -u Mouselip -l games.pgn
"""
    parser = argparse.ArgumentParser(
        description=(
            "Audit observable chess playing tendencies from a local PGN file "
            "(Chess.com monthly PGN archives recommended for full ECO/opening and clock telemetry)."
        ),
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "pgn_file",
        help="Path to local PGN file",
    )
    parser.add_argument(
        "-u",
        "--username",
        required=True,
        help="Target player name to match against White/Black PGN headers",
    )
    parser.add_argument(
        "-l",
        "--log",
        action="store_true",
        help="Write execution log and full report to <pgn_basename>.log",
    )
    parser.add_argument(
        "-v",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    if len(sys.argv) == 1:
        parser.print_help(sys.stderr)
        sys.exit(0)

    return parser.parse_args()


def setup_logging(pgn_path: str, enabled: bool) -> Tuple[logging.Logger, Optional[str]]:
    logger = logging.getLogger("chesscom-behavior-audit")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    if not enabled:
        logger.addHandler(logging.NullHandler())
        return logger, None

    stem = os.path.splitext(os.path.basename(pgn_path))[0]
    log_path = f"{stem}.log"
    fh = logging.FileHandler(log_path, mode="w", encoding="utf-8")
    fh.setLevel(logging.INFO)
    fh.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    )
    logger.addHandler(fh)
    return logger, log_path


def iter_pgn_file(path: str) -> Iterable[chess.pgn.Game]:
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        while True:
            game = chess.pgn.read_game(f)
            if game is None:
                break
            yield game


def parse_time_control(tc_str: str) -> Tuple[Optional[float], float]:
    """Return (initial_seconds, increment_seconds) from a PGN TimeControl header."""
    if not tc_str or tc_str in ("-", "?"):
        return None, 0.0
    if "/" in tc_str:
        return None, 0.0
    parts = tc_str.split("+")
    try:
        base = float(parts[0])
        inc = float(parts[1]) if len(parts) > 1 else 0.0
        return base, inc
    except ValueError:
        return None, 0.0


def parse_clk_seconds(comment: str) -> Optional[float]:
    if not comment:
        return None
    m = CLK_RE.search(comment)
    if not m:
        return None
    hours = int(m.group(1))
    minutes = int(m.group(2))
    seconds = float(m.group(3))
    return hours * 3600.0 + minutes * 60.0 + seconds


def format_seconds(sec: float) -> str:
    sec = max(0.0, sec)
    mins = int(sec // 60)
    rem = sec - mins * 60
    if mins > 0:
        return f"{mins}:{rem:04.1f}"
    return f"{rem:.1f}s"


ECO_FALLBACK_NAMES: Dict[str, str] = {
    "A00": "Uncommon Opening",
    "A04": "Reti Opening",
    "A10": "English Opening",
    "A20": "English Opening: Reversed Sicilian",
    "A40": "Queen's Pawn Game",
    "A45": "Indian Defense",
    "B00": "King's Pawn Opening",
    "B01": "Scandinavian Defense",
    "B02": "Alekhine's Defense",
    "B06": "Modern Defense",
    "B07": "Pirc Defense",
    "B10": "Caro-Kann Defense",
    "B12": "Caro-Kann Defense: Advance Variation",
    "B20": "Sicilian Defense",
    "B21": "Sicilian Defense: Grand Prix / Smith-Morra",
    "B22": "Sicilian Defense: Alapin Variation",
    "B23": "Sicilian Defense: Closed",
    "B30": "Sicilian Defense: Old Sicilian",
    "B40": "Sicilian Defense: French Variation",
    "B50": "Sicilian Defense",
    "B70": "Sicilian Defense: Dragon Variation",
    "B80": "Sicilian Defense: Scheveningen Variation",
    "B90": "Sicilian Defense: Najdorf Variation",
    "C00": "French Defense",
    "C02": "French Defense: Advance Variation",
    "C10": "French Defense: Rubinstein / Classical",
    "C20": "King's Pawn Game",
    "C40": "King's Knight Opening",
    "C42": "Petrov's Defense",
    "C44": "King's Pawn Game: Scotch / Ponziani",
    "C45": "Scotch Game",
    "C50": "Italian Game",
    "C55": "Italian Game: Two Knights Defense",
    "C60": "Ruy Lopez",
    "C65": "Ruy Lopez: Berlin Defense",
    "D00": "Queen's Pawn Game",
    "D02": "London System / Queen's Pawn",
    "D06": "Queen's Gambit",
    "D10": "Slav Defense",
    "D20": "Queen's Gambit Accepted",
    "D30": "Queen's Gambit Declined",
    "D37": "Queen's Gambit Declined: Classical",
    "E00": "Catalan / Indian Defense",
    "E60": "King's Indian Defense",
    "E61": "King's Indian Defense",
    "E70": "King's Indian Defense",
    "E80": "King's Indian Defense: Samisch",
    "E90": "King's Indian Defense: Classical",
}

DOTTED_MOVE_RE = re.compile(r"\.{3}\d+\..*$")
MOVE_SLUG_RE = re.compile(
    r"-(?:with-\d+.*|\d+(?:\.{1,3}.*)?|O-O(?:-O)?.*|[KQRBN]?[a-h]?[1-8]?x?[a-h][1-8].*)$"
)
WORD_FIXES = {
    "Kings": "King's",
    "Queens": "Queen's",
    "Alekhines": "Alekhine's",
    "Petrovs": "Petrov's",
    "Philidors": "Philidor's",
    "Benonis": "Benoni's",
    "Birds": "Bird's",
    "Larsens": "Larsen's",
    "Nimzowitschs": "Nimzowitsch's",
    "Tarraschs": "Tarrasch's",
    "Owens": "Owen's",
    "Vans": "Van's",
    "OKelly": "O'Kelly",
}
PHRASE_FIXES = (
    ("Van t ", "Van 't "),
    ("Caro Kann", "Caro-Kann"),
    ("Mieses Kotrc", "Mieses-Kotrc"),
    ("Milner Barry", "Milner-Barry"),
    ("Max Lange", "Max-Lange"),
    ("Two Knights", "Two-Knights"),
    ("7.O O", "7.O-O"),
)


def normalize_eco(eco_raw: str) -> str:
    eco = eco_raw.strip().upper()
    if len(eco) >= 3 and eco[0] in "ABCDE" and eco[1:3].isdigit():
        return eco[:3]
    return "UNK"


def extract_opening_name(headers: chess.pgn.Headers, eco_code: str) -> str:
    opening_hdr = headers.get("Opening", "").strip()
    if opening_hdr and opening_hdr not in ("?", "-"):
        return opening_hdr

    eco_url = headers.get("ECOUrl", "").strip()
    if "/openings/" in eco_url:
        slug = eco_url.split("/openings/", 1)[1].split("?", 1)[0].strip("/")
        slug = DOTTED_MOVE_RE.sub("", slug)
        slug = MOVE_SLUG_RE.sub("", slug)
        words = [w for w in slug.split("-") if w]
        if words:
            cleaned = " ".join(WORD_FIXES.get(w, w) for w in words)
            for old, new in PHRASE_FIXES:
                cleaned = cleaned.replace(old, new)
            return cleaned

    return ECO_FALLBACK_NAMES.get(eco_code, "Unknown Opening")


def resolve_eco_names(records: List[Dict]) -> Dict[str, str]:
    """Map each ECO code to its most frequent opening name in the record set."""
    counts: Dict[str, Counter] = defaultdict(Counter)
    for r in records:
        eco = r.get("eco", "UNK").upper()
        op = r.get("opening")
        if eco != "UNK" and op and op != "Unknown Opening":
            counts[eco][op] += 1

    resolved: Dict[str, str] = {}
    for eco, c in counts.items():
        resolved[eco] = c.most_common(1)[0][0]
    for eco, fallback in ECO_FALLBACK_NAMES.items():
        resolved.setdefault(eco, fallback)
    return resolved


def format_eco_with_name(
    eco: str, eco_names: Dict[str, str], max_name_len: Optional[int] = None
) -> str:
    name = eco_names.get(eco.upper())
    if not name or name == "Unknown Opening":
        return eco.upper()
    if max_name_len is not None and len(name) > max_name_len:
        name = name[: max_name_len - 3].rstrip() + "..."
    return f"{eco.upper()}: {name}"


def possessive(name: str) -> str:
    return f"{name}'" if name.endswith(("s", "S")) else f"{name}'s"


def cap_first(text: str) -> str:
    return text[0].upper() + text[1:] if text else text


def material_score(board: chess.Board, color: chess.Color) -> int:
    total = 0
    for piece_type, val in PIECE_VALUES.items():
        total += len(board.pieces(piece_type, color)) * val
    return total


def classify_endgame_type(board: chess.Board) -> str:
    """Classify the non-king piece structure of an endgame board."""
    wq = len(board.pieces(chess.QUEEN, chess.WHITE))
    bq = len(board.pieces(chess.QUEEN, chess.BLACK))
    wr = len(board.pieces(chess.ROOK, chess.WHITE))
    br = len(board.pieces(chess.ROOK, chess.BLACK))
    wb = board.pieces(chess.BISHOP, chess.WHITE)
    bb = board.pieces(chess.BISHOP, chess.BLACK)
    wn = len(board.pieces(chess.KNIGHT, chess.WHITE))
    bn = len(board.pieces(chess.KNIGHT, chess.BLACK))

    q_tot = wq + bq
    r_tot = wr + br
    b_tot = len(wb) + len(bb)
    n_tot = wn + bn
    minor_tot = b_tot + n_tot

    if q_tot == 0 and r_tot == 0 and minor_tot == 0:
        return "K+P"
    if q_tot > 0 and r_tot == 0 and minor_tot == 0:
        return "Q+P"
    if q_tot > 0 and r_tot == 0 and minor_tot > 0:
        return "Q+Minor"
    if q_tot == 0 and r_tot > 0 and minor_tot == 0:
        return "R+P"
    if q_tot == 0 and r_tot > 0 and minor_tot > 0:
        return "R+Minor"
    if q_tot == 0 and r_tot == 0:
        if len(wb) == 1 and len(bb) == 1 and n_tot == 0:
            w_sq = next(iter(wb))
            b_sq = next(iter(bb))
            w_is_light = (chess.square_file(w_sq) + chess.square_rank(w_sq)) % 2 == 1
            b_is_light = (chess.square_file(b_sq) + chess.square_rank(b_sq)) % 2 == 1
            return "B vs B (Same)" if w_is_light == b_is_light else "B vs B (Opp)"
        if wn == 1 and bn == 1 and b_tot == 0:
            return "N vs N"
        if (len(wb) == 1 and bn == 1 and len(bb) == 0 and wn == 0) or (
            len(bb) == 1 and wn == 1 and len(wb) == 0 and bn == 0
        ):
            return "B vs N"
        return "Multi-Minor"
    return "Imbalanced"


def classify_center_at_move_15(board: chess.Board) -> str:
    """Classify pawn structure on central files (c, d, e) at full move 15."""
    locked_pairs = 0
    for file_idx in (2, 3, 4):  # c, d, e files
        for rank_idx in range(1, 6):
            w_sq = chess.square(file_idx, rank_idx)
            b_sq = chess.square(file_idx, rank_idx + 1)
            if (
                board.piece_at(w_sq) == chess.Piece(chess.PAWN, chess.WHITE)
                and board.piece_at(b_sq) == chess.Piece(chess.PAWN, chess.BLACK)
            ):
                locked_pairs += 1

    open_central_files = 0
    for file_idx in (3, 4):  # d, e files
        has_pawn = any(
            board.piece_type_at(chess.square(file_idx, r)) == chess.PAWN
            for r in range(1, 7)
        )
        if not has_pawn:
            open_central_files += 1

    if locked_pairs >= 2:
        return "Closed"
    if open_central_files >= 1:
        return "Open"
    return "Semi-Open"


def analyze_game(
    game: chess.pgn.Game, target_user: str
) -> Tuple[Optional[Dict], Optional[str]]:
    headers = game.headers
    white = headers.get("White", "").strip()
    black = headers.get("Black", "").strip()
    target_lower = target_user.lower()

    if white.lower() == target_lower:
        user_color = chess.WHITE
        matched_name = white
    elif black.lower() == target_lower:
        user_color = chess.BLACK
        matched_name = black
    else:
        return None, "username_mismatch"

    result_str = headers.get("Result", "*")
    if result_str == "1-0":
        outcome = "W" if user_color == chess.WHITE else "L"
    elif result_str == "0-1":
        outcome = "W" if user_color == chess.BLACK else "L"
    elif result_str == "1/2-1/2":
        outcome = "D"
    else:
        return None, f"unfinished_result:{result_str}"

    eco_code = normalize_eco(headers.get("ECO", ""))
    opening_name = extract_opening_name(headers, eco_code)
    termination = headers.get("Termination", "").lower()
    is_timeout = "time" in termination
    won_on_time = outcome == "W" and is_timeout
    lost_on_time = outcome == "L" and is_timeout

    tc_base, tc_inc = parse_time_control(headers.get("TimeControl", ""))

    board = game.board()
    total_user_moves = 0
    forcing_user_moves = 0
    queen_trade_move: Optional[int] = None
    user_initiated_queen_trade = False

    user_castle_side: Optional[str] = None
    opp_castle_side: Optional[str] = None
    early_center_push = False  # d, e files beyond 4th rank <= 15
    early_flank_push = False   # c, f files beyond 4th rank <= 15
    early_wing_push = False    # a, b, g, h files beyond 4th rank <= 15

    down_material_streak = 0
    max_down_streak = 0
    up_material_streak = 0
    max_up_streak = 0

    endgame_reached = False
    endgame_entry_move: Optional[int] = None
    endgame_entry_type: Optional[str] = None
    endgame_final_type: Optional[str] = None
    center_type = "Ended (<15 moves)"

    # Clock tracking
    prev_user_clk: Optional[float] = tc_base
    user_move_times: List[float] = []
    user_open_times: List[float] = []
    user_mid_times: List[float] = []
    user_min_clk: Optional[float] = None
    opp_min_clk: Optional[float] = None
    user_last_clk: Optional[float] = None
    user_clk_m20: Optional[float] = None
    opp_clk_m20: Optional[float] = None
    has_clocks = False

    node = game
    while node.variations:
        next_node = node.variation(0)
        move = next_node.move
        mover = board.turn
        full_move = board.fullmove_number
        queens_before = len(board.pieces(chess.QUEEN, chess.WHITE)) + len(
            board.pieces(chess.QUEEN, chess.BLACK)
        )

        is_cap = board.is_capture(move)
        gives_chk = board.gives_check(move)
        is_k_castle = board.is_kingside_castling(move)
        is_q_castle = board.is_queenside_castling(move)

        moved_piece = board.piece_at(move.from_square)
        clk_sec = parse_clk_seconds(next_node.comment)

        if mover == user_color:
            total_user_moves += 1
            if is_cap or gives_chk:
                forcing_user_moves += 1
            if is_k_castle:
                user_castle_side = "K"
            elif is_q_castle:
                user_castle_side = "Q"

            if (
                full_move <= 15
                and moved_piece is not None
                and moved_piece.piece_type == chess.PAWN
            ):
                to_file = chess.square_file(move.to_square)
                to_rank = chess.square_rank(move.to_square)
                crossed_midline = (user_color == chess.WHITE and to_rank >= 4) or (
                    user_color == chess.BLACK and to_rank <= 3
                )
                if crossed_midline:
                    if to_file in (3, 4):  # d, e files
                        early_center_push = True
                    elif to_file in (2, 5):  # c, f files
                        early_flank_push = True
                    elif to_file in (0, 1, 6, 7):  # a, b, g, h files
                        early_wing_push = True

            if clk_sec is not None:
                has_clocks = True
                user_last_clk = clk_sec
                if user_min_clk is None or clk_sec < user_min_clk:
                    user_min_clk = clk_sec
                if full_move == 20:
                    user_clk_m20 = clk_sec
                if prev_user_clk is not None:
                    if full_move == 1 and tc_base is not None:
                        spent = max(0.0, tc_base - clk_sec)
                    else:
                        spent = max(0.0, prev_user_clk + tc_inc - clk_sec)
                    user_move_times.append(spent)
                    if full_move <= 10:
                        user_open_times.append(spent)
                    elif full_move <= 25:
                        user_mid_times.append(spent)
                prev_user_clk = clk_sec
        else:
            if is_k_castle:
                opp_castle_side = "K"
            elif is_q_castle:
                opp_castle_side = "Q"

            if clk_sec is not None:
                has_clocks = True
                if opp_min_clk is None or clk_sec < opp_min_clk:
                    opp_min_clk = clk_sec
                if full_move == 20:
                    opp_clk_m20 = clk_sec

        board.push(move)
        node = next_node

        queens_after = len(board.pieces(chess.QUEEN, chess.WHITE)) + len(
            board.pieces(chess.QUEEN, chess.BLACK)
        )
        if queens_before > 0 and queens_after == 0 and queen_trade_move is None:
            queen_trade_move = full_move
            if mover == user_color:
                user_initiated_queen_trade = True

        if full_move == 15 and mover == chess.BLACK:
            center_type = classify_center_at_move_15(board)

        if mover == chess.BLACK:
            user_mat = material_score(board, user_color)
            opp_mat = material_score(board, not user_color)
            diff = user_mat - opp_mat

            if diff <= -1:
                down_material_streak += 1
                max_down_streak = max(max_down_streak, down_material_streak)
            else:
                down_material_streak = 0

            if diff >= 1:
                up_material_streak += 1
                max_up_streak = max(max_up_streak, up_material_streak)
            else:
                up_material_streak = 0

            if not endgame_reached and user_mat <= 14 and opp_mat <= 14:
                endgame_reached = True
                endgame_entry_move = full_move
                endgame_entry_type = classify_endgame_type(board)

    # Check final board state in case the game ended on White's move in an endgame
    user_final_mat = material_score(board, user_color)
    opp_final_mat = material_score(board, not user_color)
    if not endgame_reached and user_final_mat <= 14 and opp_final_mat <= 14:
        endgame_reached = True
        endgame_entry_move = board.fullmove_number
        endgame_entry_type = classify_endgame_type(board)

    if endgame_reached:
        endgame_final_type = classify_endgame_type(board)

    full_moves = board.fullmove_number

    if user_castle_side and opp_castle_side:
        castle_relation = (
            "Same-Side" if user_castle_side == opp_castle_side else "Opposite-Side"
        )
    else:
        castle_relation = "Uncastled/Mixed"

    clock_edge_m20: Optional[str] = None
    if user_clk_m20 is not None and opp_clk_m20 is not None:
        diff_m20 = user_clk_m20 - opp_clk_m20
        if diff_m20 >= 15.0:
            clock_edge_m20 = "Ahead"
        elif diff_m20 <= -15.0:
            clock_edge_m20 = "Behind"
        else:
            clock_edge_m20 = "Even"

    return {
        "matched_name": matched_name,
        "color": "White" if user_color == chess.WHITE else "Black",
        "eco": eco_code,
        "opening": opening_name,
        "outcome": outcome,
        "won_on_time": won_on_time,
        "lost_on_time": lost_on_time,
        "is_timeout": is_timeout,
        "full_moves": full_moves,
        "forcing_ratio": (
            forcing_user_moves / total_user_moves if total_user_moves else 0.0
        ),
        "queen_trade_move": queen_trade_move,
        "user_initiated_q_trade": user_initiated_queen_trade,
        "castle_relation": castle_relation,
        "early_center_push": early_center_push,
        "early_flank_push": early_flank_push,
        "early_wing_push": early_wing_push,
        "down_pawn_10_moves": max_down_streak >= 10,
        "up_pawn_10_moves": max_up_streak >= 10,
        "endgame_reached": endgame_reached,
        "endgame_entry_move": endgame_entry_move,
        "endgame_entry_type": endgame_entry_type,
        "endgame_final_type": endgame_final_type,
        "center_type": center_type,
        "has_clocks": has_clocks,
        "tc_base": tc_base,
        "avg_move_time": (
            statistics.mean(user_move_times) if user_move_times else None
        ),
        "avg_open_time": (
            statistics.mean(user_open_times) if user_open_times else None
        ),
        "avg_mid_time": (
            statistics.mean(user_mid_times) if user_mid_times else None
        ),
        "user_time_trouble": (
            user_min_clk is not None and user_min_clk < 60.0
        ),
        "opp_time_trouble": (
            opp_min_clk is not None and opp_min_clk < 60.0
        ),
        "user_last_clk": user_last_clk,
        "clock_edge_m20": clock_edge_m20,
    }, None


def pct(num: int, den: int) -> str:
    return f"{(100.0 * num / den):5.1f}%" if den > 0 else "  N/A "


def wdl_summary(records: List[Dict]) -> Tuple[int, int, int, float]:
    w = sum(1 for r in records if r["outcome"] == "W")
    d = sum(1 for r in records if r["outcome"] == "D")
    l = sum(1 for r in records if r["outcome"] == "L")
    total = len(records)
    score = ((w + 0.5 * d) / total * 100.0) if total else 0.0
    return w, d, l, score


def clamp_score(val: float) -> int:
    return max(0, min(100, round(val)))


def render_endgame_type_breakdown(
    eg_games: List[Dict], key: str, header_label: str
) -> List[str]:
    """Render a breakdown table for endgame types at entry or finish."""
    lines: List[str] = [f"  {header_label}:"]
    total_eg = len(eg_games)
    buckets: Dict[str, List[Dict]] = defaultdict(list)
    for r in eg_games:
        eg_type = r.get(key)
        if eg_type:
            buckets[eg_type].append(r)

    major: List[Tuple[str, List[Dict]]] = []
    other_recs: List[Dict] = []
    for eg_type, recs in buckets.items():
        if len(recs) >= 5:
            major.append((eg_type, recs))
        else:
            other_recs.extend(recs)

    major.sort(key=lambda x: len(x[1]), reverse=True)
    for eg_type, recs in major:
        ew, ed, el, escore = wdl_summary(recs)
        lines.append(
            f"    - {eg_type:<18}: {len(recs):3d} games ({pct(len(recs), total_eg)}) | "
            f"W-D-L {ew:2d}-{ed:2d}-{el:2d} ({escore:5.1f}%)"
        )

    if other_recs:
        ow, od, ol, oscore = wdl_summary(other_recs)
        lines.append(
            f"    - {'Other (<5 games)':<18}: {len(other_recs):3d} games ({pct(len(other_recs), total_eg)}) | "
            f"W-D-L {ow:2d}-{od:2d}-{ol:2d} ({oscore:5.1f}%)"
        )

    return lines


def find_eco_drivers_for_subset(
    subset_recs: List[Dict],
    baseline_score: float,
    positive: bool,
    eco_names: Dict[str, str],
    min_games: int = 10,
) -> List[str]:
    """Identify White/Black ECO codes inside a subset that drive wins or losses."""
    grouped: Dict[Tuple[str, str], List[Dict]] = defaultdict(list)
    for r in subset_recs:
        if r["eco"] != "UNK":
            grouped[(r["color"], r["eco"].upper())].append(r)

    drivers: List[Tuple[float, str]] = []
    for (color, eco), recs in grouped.items():
        if len(recs) < min_games:
            continue
        sc = wdl_summary(recs)[3]
        delta = sc - baseline_score
        eco_lbl = format_eco_with_name(eco, eco_names)
        if positive and delta >= 3.0:
            impact = delta * len(recs)
            drivers.append((impact, f"{color} {eco_lbl}: {sc:.1f}% ({len(recs)} games)"))
        elif not positive and delta <= -3.0:
            impact = delta * len(recs)
            drivers.append((impact, f"{color} {eco_lbl}: {sc:.1f}% ({len(recs)} games)"))

    drivers.sort(key=lambda x: x[0], reverse=positive)
    return [item[1] for item in drivers[:3]]


def synthesize_repertoire(
    records: List[Dict],
    baseline_score: float,
    username: str,
    eco_names: Dict[str, str],
) -> List[str]:
    """Synthesize color balance, repertoire concentration, and top/bottom ECOs."""
    lines: List[str] = []
    user_poss = possessive(username)
    w_recs = [r for r in records if r["color"] == "White"]
    b_recs = [r for r in records if r["color"] == "Black"]

    if w_recs and b_recs:
        w_score = wdl_summary(w_recs)[3]
        b_score = wdl_summary(b_recs)[3]
        gap = w_score - b_score
        if gap >= 4.0:
            lines.append(
                f"Color Balance: White ({w_score:.1f}%) outperforms Black ({b_score:.1f}%) "
                f"by {gap:.1f} percentage points—{user_poss} overall score is carried by White "
                f"and held back by Black."
            )
        elif gap <= -4.0:
            lines.append(
                f"Color Balance: Black ({b_score:.1f}%) outperforms White ({w_score:.1f}%) "
                f"by {abs(gap):.1f} percentage points—{user_poss} Black repertoire out-scores "
                f"{user_poss} White openings."
            )
        else:
            lines.append(
                f"Color Balance: {cap_first(user_poss)} results are well balanced between White ({w_score:.1f}%) "
                f"and Black ({b_score:.1f}%)."
            )

    # Repertoire concentration (top 3 ECO share vs <5 games scatter)
    conc_parts: List[str] = []
    for color_label, c_recs in (("White", w_recs), ("Black", b_recs)):
        if len(c_recs) < 10:
            continue
        eco_counts = Counter(r["eco"].upper() for r in c_recs if r["eco"] != "UNK")
        top3 = eco_counts.most_common(3)
        top3_games = sum(cnt for _, cnt in top3)
        top3_pct = 100.0 * top3_games / len(c_recs)
        rare_games = sum(cnt for _, cnt in eco_counts.items() if cnt < 5)
        rare_pct = 100.0 * rare_games / len(c_recs)
        top3_names = ", ".join(
            format_eco_with_name(eco, eco_names) for eco, _ in top3
        )

        if top3_pct >= 35.0:
            conc_parts.append(
                f"as {color_label}, {user_poss} top 3 systems ({top3_names}) cover {top3_pct:.0f}% "
                f"of games ({rare_pct:.0f}% in rare lines <5 games)"
            )
        else:
            conc_parts.append(
                f"as {color_label}, {user_poss} games scatter widely (top 3 {top3_names} cover only "
                f"{top3_pct:.0f}%, with {rare_pct:.0f}% in rare lines <5 games)"
            )

    if conc_parts:
        lines.append("Repertoire Focus: " + cap_first("; ".join(conc_parts)) + ".")

    # Top positive ECO weapons & biggest negative ECO drags (relative to color average)
    eco_weapons: List[Tuple[float, str]] = []
    eco_drags: List[Tuple[float, str]] = []

    for color_label, c_recs in (("White", w_recs), ("Black", b_recs)):
        if not c_recs:
            continue
        c_base = wdl_summary(c_recs)[3]
        by_eco: Dict[str, List[Dict]] = defaultdict(list)
        for r in c_recs:
            if r["eco"] != "UNK":
                by_eco[r["eco"].upper()].append(r)

        for eco_code, e_recs in by_eco.items():
            if len(e_recs) < 10:
                continue
            e_score = wdl_summary(e_recs)[3]
            delta_vs_color = e_score - c_base
            impact = delta_vs_color * len(e_recs)
            eco_lbl = format_eco_with_name(eco_code, eco_names)
            label = f"{color_label} {eco_lbl}: {e_score:.1f}% ({len(e_recs)} games)"
            if delta_vs_color >= 3.0 and e_score >= baseline_score:
                eco_weapons.append((impact, label))
            elif delta_vs_color <= -4.0:
                eco_drags.append((impact, label))

    eco_weapons.sort(key=lambda x: x[0], reverse=True)
    eco_drags.sort(key=lambda x: x[0])

    if eco_weapons:
        lines.append(
            "Top ECO Weapons:\n"
            + "\n".join(f"  - {item[1]}" for item in eco_weapons[:3])
        )
    if eco_drags:
        lines.append(
            "Biggest ECO Drags (vs. Color Avg):\n"
            + "\n".join(f"  - {item[1]}" for item in eco_drags[:3])
        )

    return lines


def build_narrative_synthesis(
    records: List[Dict],
    baseline_score: float,
    username: str,
    eco_names: Dict[str, str],
) -> Dict:
    total = len(records)
    user_cap = cap_first(username)
    user_poss = possessive(username)
    med_len = statistics.median(r["full_moves"] for r in records)
    forcing_pct = statistics.mean(r["forcing_ratio"] for r in records) * 100.0

    q_trades = [r for r in records if r["queen_trade_move"] is not None]
    q_trade_rate = (len(q_trades) / total) * 100.0
    early_q_rate = (
        sum(1 for r in q_trades if r["queen_trade_move"] <= 15) / total
    ) * 100.0
    user_q_init_rate = (
        (sum(1 for r in q_trades if r["user_initiated_q_trade"]) / len(q_trades))
        * 100.0
        if q_trades
        else 50.0
    )

    center_rate = (sum(1 for r in records if r["early_center_push"]) / total) * 100.0
    flank_rate = (sum(1 for r in records if r["early_flank_push"]) / total) * 100.0
    wing_rate = (sum(1 for r in records if r["early_wing_push"]) / total) * 100.0
    opp_castle_rate = (
        sum(1 for r in records if r["castle_relation"] == "Opposite-Side") / total
    ) * 100.0

    down_games = [r for r in records if r["down_pawn_10_moves"]]
    up_games = [r for r in records if r["up_pawn_10_moves"]]
    eg_games = [r for r in records if r["endgame_reached"]]

    up_rate = (len(up_games) / total) * 100.0
    down_rate = (len(down_games) / total) * 100.0
    up_score = wdl_summary(up_games)[3] if up_games else baseline_score
    down_score = wdl_summary(down_games)[3] if down_games else 25.0
    eg_rate = (len(eg_games) / total) * 100.0

    # Score the 5 independent dimensions (0-100, 50 = neutral)
    volatility_idx = clamp_score(
        50.0
        + (wing_rate - 10.0) * 1.6
        + (opp_castle_rate - 10.0) * 1.5
        + (50.0 - q_trade_rate) * 0.6
        + (forcing_pct - 25.5) * 2.5
    )

    material_idx = clamp_score(
        50.0
        + (up_rate - down_rate) * 2.0
        + (up_score - 65.0) * 1.2
        - (down_score - 27.0) * 1.0
    )

    short_recs = [r for r in records if r["center_type"] == "Ended (<15 moves)"]
    short_score = wdl_summary(short_recs)[3] if short_recs else baseline_score
    time_idx = clamp_score(
        50.0
        + (34.0 - med_len) * 3.0
        + (wing_rate - 10.0) * 1.0
        + (short_score - baseline_score) * 0.8
    )

    initiative_idx = clamp_score(
        50.0 + (forcing_pct - 25.5) * 5.0 + (user_q_init_rate - 50.0) * 1.2
    )

    space_idx = clamp_score(
        50.0
        + (center_rate - 42.0) * 1.0
        + (flank_rate - 25.0) * 0.6
        + (wing_rate - 10.0) * 1.2
    )

    endgame_tendency = (eg_rate - 33.0) * 1.2 + (early_q_rate - 15.0) * 1.0

    # Determine overall archetype label and plain-English definition
    if volatility_idx >= 60 and initiative_idx >= 58 and endgame_tendency < 5:
        archetype = "Tactical / Attacking Fighter"
        archetype_desc = (
            f"{user_cap} looks for direct attacks, keeps queens on the board, and resolves "
            f"games through forcing sequences rather than slow maneuvering."
        )
    elif space_idx >= 58 and volatility_idx >= 55 and material_idx >= 55:
        archetype = "Dynamic Territorial Converter"
        archetype_desc = (
            f"{user_cap} grabs space early in the opening, creates asymmetric middlegame "
            f"tension, and converts concrete material advantages cleanly rather than "
            f"gambling on speculative sacrifices."
        )
    elif space_idx >= 58 and initiative_idx <= 45 and volatility_idx <= 48:
        archetype = "Positional Space Constrictor"
        archetype_desc = (
            f"{user_cap} claims territory methodically, restricts the opponent's counterplay, "
            f"and wins through gradual positional pressure."
        )
    elif material_idx <= 42 and (initiative_idx >= 56 or time_idx >= 56):
        archetype = "Initiative / Compensation Player"
        archetype_desc = (
            f"{user_cap} willingly sacrifices pawns or material for rapid development, "
            f"open lines, and attacking momentum."
        )
    elif endgame_tendency >= 10 and volatility_idx <= 52:
        archetype = "Simplifier / Endgame Grinder"
        archetype_desc = (
            f"{user_cap} trades queens and heavy pieces early to steer games into technical "
            f"endgames and out-maneuver opponents."
        )
    elif material_idx >= 58 and 42 <= volatility_idx <= 58:
        archetype = "Pragmatic Material Converter"
        archetype_desc = (
            f"{user_cap} avoids unnecessary risk, wins tangible material solidly, and closes "
            f"out games efficiently once ahead."
        )
    elif space_idx <= 44 and initiative_idx <= 46 and material_idx >= 52:
        archetype = "Compact Counterattacker"
        archetype_desc = (
            f"{user_cap} keeps a tight, solid setup early, absorbs opponent aggression, and "
            f"punishes overextension on the counterattack."
        )
    else:
        archetype = "Universal / All-Terrain Fighter"
        archetype_desc = (
            f"{user_cap} adapts to the demands of the position without leaning heavily on "
            f"a single structural or tactical habit."
        )

    # Plain-English breakdown of the 4 classical elements, risk posture, and clock
    notes: List[str] = []

    if space_idx >= 58:
        notes.append(
            f"Space: {user_cap} actively claims territory early, pushing pawns beyond "
            f"the 4th rank across the center (d/e: {center_rate:.0f}%), flanks "
            f"(c/f: {flank_rate:.0f}%), and wings (a/b/g/h: {wing_rate:.0f}%)."
        )
    elif space_idx <= 42:
        notes.append(
            f"Space: {user_cap} favors compact, flexible setups, keeping pawns back early "
            f"(d/e: {center_rate:.0f}%, c/f: {flank_rate:.0f}%, a/b/g/h: {wing_rate:.0f}% "
            f"beyond the 4th rank) to counterattack later."
        )
    else:
        notes.append(
            f"Space: {user_cap} takes a balanced approach to territory (beyond 4th rank "
            f"by move 15—d/e: {center_rate:.0f}%, c/f: {flank_rate:.0f}%, "
            f"a/b/g/h: {wing_rate:.0f}%)."
        )

    if material_idx >= 58:
        notes.append(
            f"Material: {user_cap} is material-grounded—rarely falling behind in pawns "
            f"({down_rate:.0f}% of games) and converting a +1 pawn lead at {up_score:.1f}%."
        )
    elif material_idx <= 42:
        notes.append(
            f"Material: {user_cap} is willing to play down material ({down_rate:.0f}% of games) "
            f"in exchange for activity and counterplay (scoring {down_score:.1f}% when behind)."
        )
    else:
        notes.append(
            f"Material: {user_cap} treats material pragmatically, converting +1 pawn leads at "
            f"{up_score:.1f}% while holding {down_score:.1f}% when behind."
        )

    if time_idx >= 58:
        notes.append(
            f"Time & Phase: {user_cap} plays for middlegame resolution (median game {med_len:.1f} moves; "
            f"only {eg_rate:.0f}% reach an endgame) and punishes slow opening play early."
        )
    elif time_idx <= 42:
        notes.append(
            f"Time & Phase: {user_cap} is patient in longer struggles (median game {med_len:.1f} moves; "
            f"{eg_rate:.0f}% reach an endgame) and avoids rushing the middlegame."
        )
    else:
        notes.append(
            f"Time & Phase: {cap_first(user_poss)} games run a moderate {med_len:.1f} moves (median), "
            f"with {eg_rate:.0f}% reaching an endgame."
        )

    if initiative_idx >= 58 and volatility_idx >= 56:
        notes.append(
            f"Initiative & Risk: {user_cap} leans sharp and proactive ({forcing_pct:.1f}% forcing "
            f"moves) and initiates {user_q_init_rate:.0f}% of queen trades on {user_poss} own terms."
        )
    elif initiative_idx <= 42 and volatility_idx <= 44:
        notes.append(
            f"Initiative & Risk: {user_cap} plays solidly and reactively ({forcing_pct:.1f}% forcing "
            f"moves), letting opponents overcommit before striking back."
        )
    else:
        notes.append(
            f"Initiative & Risk: {user_cap} balances sharp tension with control ({forcing_pct:.1f}% "
            f"forcing moves; initiating {user_q_init_rate:.0f}% of final queen captures)."
        )

    # Clock management note
    won_to = sum(1 for r in records if r["won_on_time"])
    lost_to = sum(1 for r in records if r["lost_on_time"])
    clk_games = [r for r in records if r["has_clocks"]]

    if clk_games:
        user_tt = [r for r in clk_games if r["user_time_trouble"]]
        opp_tt = [r for r in clk_games if r["opp_time_trouble"]]
        user_tt_rate = (len(user_tt) / len(clk_games)) * 100.0
        opp_tt_rate = (len(opp_tt) / len(clk_games)) * 100.0

        non_to_losses = [
            r
            for r in clk_games
            if r["outcome"] == "L"
            and not r["lost_on_time"]
            and r["user_last_clk"] is not None
            and r["tc_base"] is not None
            and r["tc_base"] > 0
        ]
        unspent_ratio = (
            statistics.mean(r["user_last_clk"] / r["tc_base"] for r in non_to_losses)
            * 100.0
            if non_to_losses
            else None
        )

        clk_parts = [f"Timeout balance is {won_to}W-{lost_to}L"]
        if lost_to > won_to * 1.3 and lost_to >= 5:
            clk_parts.append(
                f"{username} loses significantly more games on time than {username} wins"
            )
        elif won_to > lost_to * 1.3 and won_to >= 5:
            clk_parts.append(f"{username} turns clock pressure into a net weapon")
        else:
            clk_parts.append("timeout wins and losses roughly balance out")

        if user_tt_rate >= 20.0:
            tt_sc = wdl_summary(user_tt)[3]
            clk_parts.append(
                f"{username} enters severe time trouble (<1:00) in {user_tt_rate:.0f}% of games "
                f"(scoring {tt_sc:.1f}% there)"
            )
        elif opp_tt_rate > user_tt_rate + 5.0:
            opp_tt_sc = wdl_summary(opp_tt)[3]
            clk_parts.append(
                f"{username} paces faster than opponents, putting them under 1:00 in "
                f"{opp_tt_rate:.0f}% of games vs. {user_tt_rate:.0f}% for {username} "
                f"(scoring {opp_tt_sc:.1f}% when they scramble)"
            )

        if unspent_ratio is not None and unspent_ratio >= 45.0:
            clk_parts.append(
                f"note that in non-timeout losses {username} still has an average of "
                f"{unspent_ratio:.0f}% of starting clock left, suggesting room to "
                f"spend more calculation time at critical moments"
            )

        notes.append("Clock Management: " + "; ".join(clk_parts) + ".")
    elif won_to > 0 or lost_to > 0:
        notes.append(
            f"Clock Management: Timeout balance is {won_to}W-{lost_to}L "
            f"(per-move clock tags not present in PGN)."
        )

    # Repertoire & ECO synthesis
    repertoire_notes = synthesize_repertoire(records, baseline_score, username, eco_names)

    # Plain-English Strengths & Weaknesses (ranked by weighted impact vs baseline)
    descriptions = {
        "Center: Semi-Open": "Semi-open centers (asymmetric pawn structures)",
        "Center: Open": "Wide-open centers (both d- and e-files cleared)",
        "Center: Closed": "Locked closed centers",
        "Center: Ended (<15 moves)": "Early opening battles (games ending under 15 moves)",
        "Castling: Same-Side": "Same-side castling middlegames",
        "Castling: Opposite-Side": "Opposite-side castling races",
        "Castling: Uncastled/Mixed": "Positions where one side delays castling",
        "Phase: Endgame (<=14 mat)": "Simplified endgames (14 or fewer material points)",
        "Clock: User < 1:00": f"Games where {username} drops under 1:00 on the clock",
        "Clock: Opponent < 1:00": "Games where the opponent drops under 1:00",
    }

    candidates: List[Tuple[str, int, float, float, List[str]]] = []
    for label_prefix, key in [
        ("Center", "center_type"),
        ("Castling", "castle_relation"),
    ]:
        buckets: Dict[str, List[Dict]] = defaultdict(list)
        for r in records:
            buckets[r[key]].append(r)
        for b_name, b_recs in buckets.items():
            if len(b_recs) < max(10, int(total * 0.05)):
                continue
            b_score = wdl_summary(b_recs)[3]
            delta = b_score - baseline_score
            impact = delta * (len(b_recs) / total)
            raw_key = f"{label_prefix}: {b_name}"
            eco_drivers = (
                find_eco_drivers_for_subset(
                    b_recs, baseline_score, positive=(delta > 0), eco_names=eco_names, min_games=10
                )
                if abs(delta) >= 1.0
                else []
            )
            candidates.append(
                (
                    descriptions.get(raw_key, raw_key),
                    len(b_recs),
                    b_score,
                    impact,
                    eco_drivers,
                )
            )

    # Evaluate specific Endgame Entry types (>=10 games) first; only fall back to
    # the generic "Simplified endgames" bucket if no specific subtype qualifies.
    eg_subtype_candidates: List[Tuple[str, int, float, float, List[str]]] = []
    eg_entry_buckets: Dict[str, List[Dict]] = defaultdict(list)
    for r in eg_games:
        if r["endgame_entry_type"]:
            eg_entry_buckets[r["endgame_entry_type"]].append(r)
    for eg_type, e_recs in eg_entry_buckets.items():
        if len(e_recs) < 10:
            continue
        e_score = wdl_summary(e_recs)[3]
        delta = e_score - baseline_score
        impact = delta * (len(e_recs) / total)
        if abs(impact) > 0.25:
            eco_drivers = (
                find_eco_drivers_for_subset(
                    e_recs, baseline_score, positive=(delta > 0), eco_names=eco_names, min_games=10
                )
                if abs(delta) >= 1.0
                else []
            )
            eg_subtype_candidates.append(
                (
                    f"{eg_type} endgames (at entry)",
                    len(e_recs),
                    e_score,
                    impact,
                    eco_drivers,
                )
            )

    if eg_subtype_candidates:
        candidates.extend(eg_subtype_candidates)
    elif len(eg_games) >= max(10, int(total * 0.05)):
        eg_score = wdl_summary(eg_games)[3]
        delta = eg_score - baseline_score
        impact = delta * (len(eg_games) / total)
        eco_drivers = (
            find_eco_drivers_for_subset(
                eg_games, baseline_score, positive=(delta > 0), eco_names=eco_names, min_games=10
            )
            if abs(delta) >= 1.0
            else []
        )
        candidates.append(
            (
                descriptions["Phase: Endgame (<=14 mat)"],
                len(eg_games),
                eg_score,
                impact,
                eco_drivers,
            )
        )

    if clk_games:
        user_tt = [r for r in clk_games if r["user_time_trouble"]]
        if len(user_tt) >= max(10, int(len(clk_games) * 0.05)):
            tt_score = wdl_summary(user_tt)[3]
            delta = tt_score - baseline_score
            impact = delta * (len(user_tt) / total)
            eco_drivers = (
                find_eco_drivers_for_subset(
                    user_tt, baseline_score, positive=(delta > 0), eco_names=eco_names, min_games=10
                )
                if abs(delta) >= 1.0
                else []
            )
            candidates.append(
                (
                    descriptions["Clock: User < 1:00"],
                    len(user_tt),
                    tt_score,
                    impact,
                    eco_drivers,
                )
            )

        opp_tt = [r for r in clk_games if r["opp_time_trouble"]]
        if len(opp_tt) >= max(10, int(len(clk_games) * 0.05)):
            opp_tt_score = wdl_summary(opp_tt)[3]
            delta = opp_tt_score - baseline_score
            impact = delta * (len(opp_tt) / total)
            eco_drivers = (
                find_eco_drivers_for_subset(
                    opp_tt, baseline_score, positive=(delta > 0), eco_names=eco_names, min_games=10
                )
                if abs(delta) >= 1.0
                else []
            )
            candidates.append(
                (
                    descriptions["Clock: Opponent < 1:00"],
                    len(opp_tt),
                    opp_tt_score,
                    impact,
                    eco_drivers,
                )
            )

    strengths = sorted(
        [c for c in candidates if c[3] > 0.25], key=lambda x: x[3], reverse=True
    )[:3]
    weaknesses = sorted([c for c in candidates if c[3] < -0.25], key=lambda x: x[3])[
        :3
    ]

    return {
        "archetype": archetype,
        "archetype_desc": archetype_desc,
        "notes": notes,
        "repertoire_notes": repertoire_notes,
        "strengths": strengths,
        "weaknesses": weaknesses,
    }


def render_report(records: List[Dict], fallback_username: str) -> str:
    total = len(records)
    if total == 0:
        return "No matching games found."

    name_counts = Counter(r["matched_name"] for r in records if r.get("matched_name"))
    username = name_counts.most_common(1)[0][0] if name_counts else fallback_username

    eco_names = resolve_eco_names(records)
    lines: List[str] = []
    w, d, l, score = wdl_summary(records)
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    lines.append("=" * 74)
    lines.append(f"CHESS BEHAVIOR AUDIT: {username} (v{__version__})")
    lines.append(f"Generated: {now_str} | Sample: {total} games")
    lines.append(f"Overall W/D/L: {w}-{d}-{l} (Score: {score:.1f}%)")
    lines.append("=" * 74)

    # 1. Opening Summary by ECO (White vs. Black)
    lines.append("\n[1] OPENING SUMMARY BY ECO (WHITE VS. BLACK, >=5 GAMES)")
    for color_label in ("White", "Black"):
        c_recs = [r for r in records if r["color"] == color_label]
        if not c_recs:
            continue
        cw, cd, cl, cscore = wdl_summary(c_recs)
        lines.append(
            f"  As {color_label} ({len(c_recs)} games | W-D-L {cw}-{cd}-{cl}, Score: {cscore:.1f}%):"
        )

        eco_buckets: Dict[str, List[Dict]] = defaultdict(list)
        for r in c_recs:
            eco_buckets[r["eco"].upper()].append(r)

        major_ecos = []
        other_recs: List[Dict] = []
        for eco_code, e_recs in eco_buckets.items():
            if len(e_recs) >= 5 and eco_code != "UNK":
                major_ecos.append((eco_code.upper(), e_recs))
            else:
                other_recs.extend(e_recs)

        major_ecos.sort(key=lambda x: len(x[1]), reverse=True)
        for eco_code, e_recs in major_ecos:
            eco_lbl = format_eco_with_name(eco_code, eco_names)
            ew, ed, el, escore = wdl_summary(e_recs)
            c_counts = Counter(r["center_type"] for r in e_recs)
            top_center, top_cnt = c_counts.most_common(1)[0]
            top_center_pct = 100.0 * top_cnt / len(e_recs)
            lines.append(f"    - {eco_lbl}")
            lines.append(
                f"        {len(e_recs):3d} games ({pct(len(e_recs), len(c_recs))}) | "
                f"W-D-L {ew:2d}-{ed:2d}-{el:2d} ({escore:5.1f}%) | "
                f"Center: {top_center} ({top_center_pct:.0f}%)"
            )

        if other_recs:
            ow, od, ol, oscore = wdl_summary(other_recs)
            c_counts = Counter(r["center_type"] for r in other_recs)
            top_center, top_cnt = c_counts.most_common(1)[0]
            top_center_pct = 100.0 * top_cnt / len(other_recs)
            lines.append("    - Other (<5 games)")
            lines.append(
                f"        {len(other_recs):3d} games ({pct(len(other_recs), len(c_recs))}) | "
                f"W-D-L {ow:2d}-{od:2d}-{ol:2d} ({oscore:5.1f}%) | "
                f"Center: {top_center} ({top_center_pct:.0f}%)"
            )

    # 2. Opening & Middlegame Pace, Space & Simplification
    med_len = statistics.median(r["full_moves"] for r in records)
    forcing_avg = statistics.mean(r["forcing_ratio"] for r in records) * 100.0

    q_trades = [r for r in records if r["queen_trade_move"] is not None]
    early_q = [r for r in q_trades if r["queen_trade_move"] <= 15]
    user_q_init = sum(1 for r in q_trades if r["user_initiated_q_trade"])
    avg_q_move = (
        statistics.mean(r["queen_trade_move"] for r in q_trades) if q_trades else 0.0
    )

    center_pushes = sum(1 for r in records if r["early_center_push"])
    flank_pushes = sum(1 for r in records if r["early_flank_push"])
    wing_pushes = sum(1 for r in records if r["early_wing_push"])

    lines.append("\n[2] OPENING & MIDDLEGAME PACE, SPACE & SIMPLIFICATION")
    lines.append(
        f"  Median Game Length                       : {med_len:.1f} full moves"
    )
    lines.append(
        f"  Forcing-Move Ratio                       : {forcing_avg:.1f}% (captures + checks)"
    )
    lines.append(
        f"  Queens Traded                            : {len(q_trades)}/{total} games ({pct(len(q_trades), total).strip()}), avg move {avg_q_move:.1f}"
    )
    lines.append(
        f"  Early Queen Trade (<=15 moves)           : {len(early_q)}/{total} games ({pct(len(early_q), total).strip()})"
    )
    if q_trades:
        lines.append(
            f"  Initiated Queen Trades                   : {user_q_init}/{len(q_trades)} ({pct(user_q_init, len(q_trades)).strip()})"
        )
    lines.append(
        f"  Early Center Push (d/e beyond 4th rank)  : {center_pushes}/{total} games ({pct(center_pushes, total).strip()})"
    )
    lines.append(
        f"  Early Flank Push  (c/f beyond 4th rank)  : {flank_pushes}/{total} games ({pct(flank_pushes, total).strip()})"
    )
    lines.append(
        f"  Early Wing Push (a/b/g/h beyond 4th rank): {wing_pushes}/{total} games ({pct(wing_pushes, total).strip()})"
    )

    # 3. Middlegame Structure & Initiative
    lines.append("\n[3] MIDDLEGAME STRUCTURE & INITIATIVE")
    for label, key in [
        ("Castling Alignment", "castle_relation"),
        ("Move-15 Center", "center_type"),
    ]:
        buckets: Dict[str, List[Dict]] = defaultdict(list)
        for r in records:
            buckets[r[key]].append(r)
        lines.append(f"  {label}:")
        for b_name, b_recs in sorted(
            buckets.items(), key=lambda x: len(x[1]), reverse=True
        ):
            bw, bd, bl, bscore = wdl_summary(b_recs)
            b_force = statistics.mean(r["forcing_ratio"] for r in b_recs) * 100.0
            lines.append(
                f"    - {b_name:<18}: {len(b_recs):3d} games ({pct(len(b_recs), total)}) | "
                f"W-D-L {bw:2d}-{bd:2d}-{bl:2d} ({bscore:5.1f}%) | Forcing {b_force:4.1f}%"
            )

    down_games = [r for r in records if r["down_pawn_10_moves"]]
    up_games = [r for r in records if r["up_pawn_10_moves"]]

    lines.append("  Sustained Material Imbalance:")
    if down_games:
        dw, dd, dl, dscore = wdl_summary(down_games)
        lines.append(
            f"    - Down >=1 Pawn (>=10 moves): {len(down_games):3d} games ({pct(len(down_games), total)}) | "
            f"W-D-L {dw:2d}-{dd:2d}-{dl:2d} ({dscore:5.1f}%)"
        )
    else:
        lines.append("    - Down >=1 Pawn (>=10 moves):   0 games")

    if up_games:
        uw, ud, ul, uscore = wdl_summary(up_games)
        lines.append(
            f"    - Up   >=1 Pawn (>=10 moves): {len(up_games):3d} games ({pct(len(up_games), total)}) | "
            f"W-D-L {uw:2d}-{ud:2d}-{ul:2d} ({uscore:5.1f}%)"
        )
    else:
        lines.append("    - Up   >=1 Pawn (>=10 moves):   0 games")

    # 4. Endgame Conversion & Endgame Types
    eg_games = [r for r in records if r["endgame_reached"]]

    lines.append("\n[4] ENDGAME CONVERSION & ENDGAME TYPES (<=14 MATERIAL)")
    if eg_games:
        ew, ed, el, escore = wdl_summary(eg_games)
        avg_eg = statistics.mean(
            r["endgame_entry_move"] for r in eg_games if r["endgame_entry_move"]
        )
        lines.append(
            f"  Reached Endgame (<=14 material): {len(eg_games):3d}/{total} games ({pct(len(eg_games), total).strip()}), "
            f"avg entry move {avg_eg:.1f} | W-D-L {ew:2d}-{ed:2d}-{el:2d} (Score: {escore:5.1f}%)"
        )
        lines.extend(
            render_endgame_type_breakdown(
                eg_games, "endgame_entry_type", "Endgame Types at Entry (>=5 games)"
            )
        )
        lines.extend(
            render_endgame_type_breakdown(
                eg_games, "endgame_final_type", "Endgame Types at Finish (>=5 games)"
            )
        )
    else:
        lines.append("  Reached Endgame (<=14 material):   0 games")

    # 5. Clock Management & Timeouts
    won_to = sum(1 for r in records if r["won_on_time"])
    lost_to = sum(1 for r in records if r["lost_on_time"])
    clk_games = [r for r in records if r["has_clocks"]]

    non_to_lbl = "Avg Clock Left (Non-Timeout Losses)"
    clk_lbl_w = max(len(non_to_lbl) + 2, len(f"{username} Clock < 1:00") + 2)
    lines.append("\n[5] CLOCK MANAGEMENT & TIMEOUTS")
    lines.append(
        f"  {'Games Won on Time':<{clk_lbl_w}}: {won_to:3d}/{w} wins ({pct(won_to, w).strip()})"
    )
    lines.append(
        f"  {'Games Lost on Time':<{clk_lbl_w}}: {lost_to:3d}/{l} losses ({pct(lost_to, l).strip()})"
    )

    if clk_games:
        move_avgs = [
            r["avg_move_time"] for r in clk_games if r["avg_move_time"] is not None
        ]
        open_avgs = [
            r["avg_open_time"] for r in clk_games if r["avg_open_time"] is not None
        ]
        mid_avgs = [
            r["avg_mid_time"] for r in clk_games if r["avg_mid_time"] is not None
        ]
        if move_avgs:
            open_str = f"{statistics.mean(open_avgs):.1f}s" if open_avgs else "N/A"
            mid_str = f"{statistics.mean(mid_avgs):.1f}s" if mid_avgs else "N/A"
            lines.append(
                f"  {'Avg Move Time':<{clk_lbl_w}}: {statistics.mean(move_avgs):.1f}s overall across {len(clk_games)} games "
                f"(Moves 1-10: {open_str} | Moves 11-25: {mid_str})"
            )

        user_tt = [r for r in clk_games if r["user_time_trouble"]]
        opp_tt = [r for r in clk_games if r["opp_time_trouble"]]

        user_tt_lbl = f"{username} Clock < 1:00"
        if user_tt:
            utw, utd, utl, utscore = wdl_summary(user_tt)
            lines.append(
                f"  {user_tt_lbl:<{clk_lbl_w}}: {len(user_tt):3d}/{len(clk_games)} ({pct(len(user_tt), len(clk_games)).strip()}) | "
                f"W-D-L {utw:2d}-{utd:2d}-{utl:2d} (Score: {utscore:5.1f}%)"
            )
        else:
            lines.append(
                f"  {user_tt_lbl:<{clk_lbl_w}}:   0/{len(clk_games)} (  0.0%)"
            )

        if opp_tt:
            otw, otd, otl, otscore = wdl_summary(opp_tt)
            lines.append(
                f"  {'Opponent Clock < 1:00':<{clk_lbl_w}}: {len(opp_tt):3d}/{len(clk_games)} ({pct(len(opp_tt), len(clk_games)).strip()}) | "
                f"W-D-L {otw:2d}-{otd:2d}-{otl:2d} (Score: {otscore:5.1f}%)"
            )
        else:
            lines.append(
                f"  {'Opponent Clock < 1:00':<{clk_lbl_w}}:   0/{len(clk_games)} (  0.0%)"
            )

        m20_games = [r for r in clk_games if r["clock_edge_m20"] is not None]
        if m20_games:
            lines.append("  Move-20 Clock Balance (+/- 15s):")
            for state in ("Ahead", "Even", "Behind"):
                st_recs = [r for r in m20_games if r["clock_edge_m20"] == state]
                if not st_recs:
                    continue
                sw, sd, sl, sscore = wdl_summary(st_recs)
                lines.append(
                    f"    - {state:<16}: {len(st_recs):3d} games ({pct(len(st_recs), len(m20_games))}) | "
                    f"W-D-L {sw:2d}-{sd:2d}-{sl:2d} ({sscore:5.1f}%)"
                )

        non_to_losses = [
            r["user_last_clk"]
            for r in clk_games
            if r["outcome"] == "L"
            and not r["lost_on_time"]
            and r["user_last_clk"] is not None
        ]
        if non_to_losses:
            lines.append(
                f"  {non_to_lbl:<{clk_lbl_w}}: {format_seconds(statistics.mean(non_to_losses))} "
                f"(median {format_seconds(statistics.median(non_to_losses))})"
            )
    else:
        lines.append(
            f"  {'Per-Move Clock Telemetry':<{clk_lbl_w}}: No [%clk] annotations found in PGN."
        )

    # 6. Plain-English Behavioral Synthesis
    syn = build_narrative_synthesis(records, score, username, eco_names)
    lines.append("\n[6] BEHAVIORAL SYNTHESIS (PLAIN-ENGLISH SUMMARY)")
    lines.append(f"  Overall Style: {syn['archetype']}")
    for line in textwrap.wrap(syn["archetype_desc"], width=70):
        lines.append(f"    {line}")

    lines.append(f"\n  How {username} Plays the Core Elements:")
    for note in syn["notes"]:
        wrapped = textwrap.wrap(note, width=70, subsequent_indent="    ")
        for line in wrapped:
            lines.append(f"    {line}")

    if syn["repertoire_notes"]:
        lines.append("\n  Repertoire & Color Balance:")
        for r_note in syn["repertoire_notes"]:
            if "\n" in r_note:
                for raw_line in r_note.splitlines():
                    lines.append(f"    {raw_line}")
            else:
                wrapped = textwrap.wrap(r_note, width=70, subsequent_indent="    ")
                for line in wrapped:
                    lines.append(f"    {line}")

    if syn["strengths"]:
        lines.append(f"\n  Where {username} Scores Best (vs. Baseline):")
        for desc, cnt, sc, _, eco_drivers in syn["strengths"]:
            lines.append(
                f"    + {desc}: {sc:.1f}% ({sc - score:+.1f}% across {cnt} games)"
            )
            if eco_drivers:
                lines.append("        Main ECO drivers:")
                for drv in eco_drivers:
                    lines.append(f"          - {drv}")

    if syn["weaknesses"]:
        lines.append(f"\n  Where {username} Gives Back Points (vs. Baseline):")
        for desc, cnt, sc, _, eco_drivers in syn["weaknesses"]:
            lines.append(
                f"    - {desc}: {sc:.1f}% ({sc - score:+.1f}% across {cnt} games)"
            )
            if eco_drivers:
                lines.append("        Main ECO drivers:")
                for drv in eco_drivers:
                    lines.append(f"          - {drv}")

    lines.append("=" * 74)
    return "\n".join(lines)


def main() -> int:
    args = parse_args()
    logger, log_path = setup_logging(args.pgn_file, args.log)

    logger.info(
        "Starting chesscom-behavior-audit v%s | user=%s | pgn=%s",
        __version__,
        args.username,
        args.pgn_file,
    )

    records: List[Dict] = []
    scanned = 0
    skipped: Counter = Counter()
    show_progress = sys.stderr.isatty()
    last_progress_time = time.monotonic()

    try:
        for game in iter_pgn_file(args.pgn_file):
            scanned += 1
            rec, skip_reason = analyze_game(game, args.username)
            if rec is not None:
                records.append(rec)
            elif skip_reason:
                skipped[skip_reason] += 1

            if show_progress:
                now = time.monotonic()
                if now - last_progress_time >= 0.25:
                    sys.stderr.write(
                        f"\rScanning games: {scanned:,} scanned ({len(records):,} matched)..."
                    )
                    sys.stderr.flush()
                    last_progress_time = now
    except OSError as exc:
        if show_progress:
            sys.stderr.write("\r\033[K")
            sys.stderr.flush()
        logger.error("File error reading %s: %s", args.pgn_file, exc)
        print(f"File error: {exc}", file=sys.stderr)
        return 1

    if show_progress:
        sys.stderr.write("\r\033[K")
        sys.stderr.flush()

    logger.info(
        "PGN scan complete | total_games=%d | matched=%d | skipped=%d (%s)",
        scanned,
        len(records),
        sum(skipped.values()),
        dict(skipped) if skipped else "none",
    )

    report = render_report(records, args.username)
    print(report)

    if log_path is not None:
        logger.info("Full Audit Report:\n%s", report)
        logger.info("Audit finished successfully. Log saved to %s", log_path)

    return 0


if __name__ == "__main__":
    sys.exit(main())
