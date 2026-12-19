python3 - <<'EOF'
from pathlib import Path

path = Path.home() / "github/chess-tools/bin/chesscom-tourney-audit.py"
src = path.read_text(encoding="utf-8")

replacements = [
    ("Version:   1.0.3", "Version:   1.0.4"),
    ('VERSION = "1.0.3"', 'VERSION = "1.0.4"'),
    (
        """    parser.add_argument(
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
    )""",
        """    parser.add_argument(
        "--min-rating",
        dest="min_rating",
        type=int,
        default=None,
        help="Minimum opponent rating (default: no minimum)",
    )
    parser.add_argument(
        "--max-rating",
        dest="max_rating",
        type=int,
        default=None,
        help="Maximum opponent rating (default: no maximum)",
    )""",
    ),
    (
        """    if args.min_rating > args.max_rating:
        sys.exit(
            f"Error: --min-rating ({args.min_rating}) cannot be greater than "
            f"--max-rating ({args.max_rating})."
        )""",
        """    if (
        args.min_rating is not None
        and args.max_rating is not None
        and args.min_rating > args.max_rating
    ):
        sys.exit(
            f"Error: --min-rating ({args.min_rating}) cannot be greater than "
            f"--max-rating ({args.max_rating})."
        )""",
    ),
    (
        """            opp_rating = opp.get("rating", 0)
            if not (args.min_rating <= opp_rating <= args.max_rating):
                continue""",
        """            opp_rating = opp.get("rating", 0)
            if args.min_rating is not None and opp_rating < args.min_rating:
                continue
            if args.max_rating is not None and opp_rating > args.max_rating:
                continue""",
    ),
    (
        """    print(
        f"\\n=== {args.username} | Tournament games vs "
        f"{args.min_rating}-{args.max_rating} ==="
    )""",
        """    if args.min_rating is not None and args.max_rating is not None:
        band = f"vs {args.min_rating}-{args.max_rating}"
    elif args.min_rating is not None:
        band = f"vs {args.min_rating}+"
    elif args.max_rating is not None:
        band = f"vs <= {args.max_rating}"
    else:
        band = "vs all opponents"

    print(f"\\n=== {args.username} | Tournament games {band} ===")""",
    ),
]

for old, new in replacements:
    assert old in src, f"Anchor not found:\n{old}"
    src = src.replace(old, new, 1)

path.write_text(src, encoding="utf-8")
print(f"Patched {path} to v1.0.4")
EOF
