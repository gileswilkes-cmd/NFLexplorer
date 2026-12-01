"""Build step for the weekly unit-matchup product (docs/MATCHUPS_SPEC.md).

Two outputs, both read straight by src/lib/matchups.ts (computed client-side):
  public/data/matchups/unit_ratings.json  32 teams x 4 units, blended 2025 + 2026-to-date
                                          EPA/play + 1-32 rank (see build_unit_ratings)
  public/data/matchups/schedule_2026.json the 2026 REG-season schedule, keyed by week

Requires Python 3.11 (same nfl_data_py constraint as ingest/build.py), the
existing public/data/teams/{fr}.json files (Phase 3 team data), and — for the
blend — public/data/leaderboards/season/2026.json (build.py --leaderboards-2026,
which refresh_week.ts runs first).

Usage:
    python build_matchups.py                      # blended ratings + schedule
    python build_matchups.py --pure-2025          # the old pure-2025 ratings (with 2025 SOS)
    python build_matchups.py --ratings-only --out-dir <dir>   # stage the ratings elsewhere
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build import DATA_DIR, REPO_ROOT, SCHEMA_VERSION, fetch_schedules, import_schedules, write_json  # noqa: E402

RATINGS_BASIS_SEASON = 2025   # the prior-season baseline
CURRENT_SEASON = 2026         # the season being blended in
SCHEDULE_SEASON = 2026
BLENDED_BASIS = f"{RATINGS_BASIS_SEASON}+{CURRENT_SEASON}"

UNIT_KEYS = ("run_off", "pass_off", "run_def", "pass_def")

# In-season blend: rating = w * (2026-to-date EPA) + (1 - w) * (2025 EPA), with
# w = n / (n + k), n = that team's 2026 games played. k is the number of games
# at which the two weigh equally, per unit. Estimated by ingest/estimate_blend_k.py
# from 2015-2025 history (best predictor of rest-of-season unit EPA/play from a
# season-to-date / prior-season blend, checkpoints at 4-10 games, 2016-2025
# seasons); re-run it to refresh these.
BLEND_K = {"pass_off": 5, "run_off": 8, "pass_def": 10, "run_def": 12}

# Where each unit's 2026-to-date EPA lives on the 2026 TEAM leaderboard.
BOARD_TAG = {
    "pass_off": "offense:by_play_type.pass.epa_per_play",
    "run_off": "offense:by_play_type.rush.epa_per_play",
    "pass_def": "defense:by_play_type.pass.epa_per_play_allowed",
    "run_def": "defense:by_play_type.rush.epa_per_play_allowed",
}

# A unit's SOS looks at the rank of the specific opposing unit it lined up
# against each week (docs/MATCHUPS_SOS.md) — an offence faces the opposing
# defence of the same kind, and vice versa.
OPPOSING_UNIT = {
    "run_off": "run_def", "pass_off": "pass_def",
    "run_def": "run_off", "pass_def": "pass_off",
}


def _dig(d: dict, *keys):
    for k in keys:
        if d is None:
            return None
        d = d.get(k)
    return d


def load_raw_2025() -> dict[str, dict]:
    """Each teams/{fr}.json's 2025 by_play_type EPA/play, one dict per franchise."""
    team_files = sorted(
        p for p in (DATA_DIR / "teams").glob("*.json") if p.name != "index.json"
    )
    if not team_files:
        raise SystemExit("no public/data/teams/*.json files found — run the Phase 3 team build first")

    raw: dict[str, dict] = {}
    for path in team_files:
        doc = json.loads(path.read_text(encoding="utf-8"))
        fr = doc["franchise"]
        season = next((s for s in doc["seasons"] if s["season"] == RATINGS_BASIS_SEASON), None)
        if season is None:
            print(f"  !! {fr}: no {RATINGS_BASIS_SEASON} season in teams/{fr}.json, skipped")
            continue
        raw[fr] = {
            "run_off_epa": _dig(season, "offense", "by_play_type", "rush", "epa_per_play"),
            "pass_off_epa": _dig(season, "offense", "by_play_type", "pass", "epa_per_play"),
            "run_def_epa": _dig(season, "defense", "by_play_type", "rush", "epa_per_play_allowed"),
            "pass_def_epa": _dig(season, "defense", "by_play_type", "pass", "epa_per_play_allowed"),
        }

    missing = [fr for fr, v in raw.items() if any(x is None for x in v.values())]
    if missing:
        raise SystemExit(f"missing EPA values for: {missing}")
    if len(raw) != 32:
        print(f"  !! warning: expected 32 franchises, got {len(raw)}")
    return raw


def load_2026_to_date() -> tuple[dict[str, dict[str, float]], dict[str, int]]:
    """2026 season-to-date unit EPA/play and games played per team, from the
    TEAM board of leaderboards/season/2026.json (build.py --leaderboards-2026,
    which uses the same _team_season_metrics() play filter as the 2025 numbers,
    so the two are like for like). Returns ({fr: {unit: epa}}, {fr: games})."""
    path = DATA_DIR / "leaderboards" / "season" / f"{CURRENT_SEASON}.json"
    if not path.exists():
        raise SystemExit(f"{path} missing — run `python build.py --leaderboards-2026` first")
    boards = json.loads(path.read_text(encoding="utf-8")).get("boards", {}).get("TEAM", {})
    epa: dict[str, dict[str, float]] = {}
    games: dict[str, int] = {}
    for unit, tag in BOARD_TAG.items():
        if tag not in boards:
            raise SystemExit(f"{path.name}: TEAM board has no {tag!r}")
        for e in boards[tag]["entries"]:
            epa.setdefault(e["id"], {})[unit] = e["value"]
            games[e["id"]] = e["games"]
    return epa, games


def blend_weight(n: int, k: float) -> float:
    """Weight on the 2026-to-date number after n games: n / (n + k)."""
    return n / (n + k) if n > 0 else 0.0


def rank_units(metric: dict[str, dict[str, float]]) -> dict[str, dict[str, int]]:
    """unit -> {fr: rank 1-32}. Offence: higher EPA/play = better -> rank 1.
    Defence: lower EPA/play allowed = better -> rank 1 (spec: "defensive ranks
    treat lower EPA-allowed as rank 1")."""
    out = {}
    for unit in UNIT_KEYS:
        ordered = sorted(metric.items(), key=lambda kv: kv[1][unit], reverse=unit.endswith("_off"))
        out[unit] = {fr: i + 1 for i, (fr, _) in enumerate(ordered)}
    return out


def build_unit_ratings(pure_2025: bool = False) -> dict:
    """unit_ratings.json: 32 teams x 4 units of {epa | epa_allowed, rank, sos}.

    Default is the in-season blend of 2025 and 2026-to-date unit EPA/play
    (BLEND_K, blend_weight), with ranks re-derived from the blended EPA. SOS is
    parked in the blend (`sos: null`; no pill on the card): 6-8 games of 2026
    schedule is too thin for a stable SOS, and the 2025 SOS no longer describes
    the ranks it would sit next to. Proper 2026 SOS is a deferred follow-up.

    pure_2025=True reproduces the previous file (2025 EPA, 2025 SOS).
    """
    raw = load_raw_2025()
    base = {
        fr: {
            "run_off": v["run_off_epa"], "pass_off": v["pass_off_epa"],
            "run_def": v["run_def_epa"], "pass_def": v["pass_def_epa"],
        }
        for fr, v in raw.items()
    }

    if pure_2025:
        unit_ranks = rank_units(base)
        sos = build_sos(list(base.keys()), unit_ranks)
        value, season_basis, blend = base, RATINGS_BASIS_SEASON, None
    else:
        cur, games = load_2026_to_date()
        value = {}
        for fr, units in base.items():
            n = games.get(fr, 0)
            if fr not in cur or n == 0:
                print(f"  !! {fr}: no {CURRENT_SEASON} data, using pure {RATINGS_BASIS_SEASON}")
            value[fr] = {}
            for unit in UNIT_KEYS:
                w = blend_weight(n, BLEND_K[unit]) if fr in cur else 0.0
                cur_epa = cur[fr][unit] if fr in cur else 0.0
                value[fr][unit] = w * cur_epa + (1 - w) * units[unit]
        unit_ranks = rank_units(value)
        sos = None
        season_basis = BLENDED_BASIS
        blend = {
            "seasons": [RATINGS_BASIS_SEASON, CURRENT_SEASON],
            "k": dict(BLEND_K),
            "games_2026": {fr: games.get(fr, 0) for fr in sorted(base)},
            "sos": "parked",
        }

    def unit_entry(fr: str, unit: str) -> dict:
        epa_key = "epa_allowed" if unit.endswith("_def") else "epa"
        return {
            epa_key: round(value[fr][unit], 3),
            "rank": unit_ranks[unit][fr],
            "sos": None if sos is None else sos[unit][fr],
        }

    teams = {fr: {unit: unit_entry(fr, unit) for unit in UNIT_KEYS} for fr in raw}
    doc = {"schema_version": SCHEMA_VERSION, "season_basis": season_basis}
    if blend:
        doc["blend"] = blend
    doc["teams"] = teams
    return doc


def build_sos(franchises: list[str], unit_ranks: dict[str, dict[str, int]]) -> dict[str, dict[str, dict]]:
    """(Pure-2025 mode only; parked in the blend.) For each team's each unit,
    the avg raw rank of the opposing units it
    faced in its 2025 REG-season games (docs/MATCHUPS_SOS.md) — one pass over
    the already-computed raw ranks, not circular. Classified into terciles
    per unit type: lowest third of avg-opponent-rank = "tough" (faced strong
    units), highest third = "soft" (faced weak units), middle = "neutral".
    """
    sched = fetch_schedules(RATINGS_BASIS_SEASON)
    reg = sched[sched["game_type"] == "REG"]

    opponents: dict[str, list[str]] = {fr: [] for fr in franchises}
    fr_set = set(franchises)
    for r in reg.itertuples():
        home, away = r.home_team, r.away_team
        if home in fr_set and away in fr_set:
            opponents[home].append(away)
            opponents[away].append(home)

    missing = [fr for fr, opps in opponents.items() if not opps]
    if missing:
        raise SystemExit(f"no {RATINGS_BASIS_SEASON} REG opponents found for: {missing}")

    avg_opp_rank: dict[str, dict[str, float]] = {}
    for unit in UNIT_KEYS:
        opp_unit_ranks = unit_ranks[OPPOSING_UNIT[unit]]
        avg_opp_rank[unit] = {
            fr: sum(opp_unit_ranks[opp] for opp in opponents[fr]) / len(opponents[fr])
            for fr in franchises
        }

    sos: dict[str, dict[str, dict]] = {}
    for unit in UNIT_KEYS:
        ordered = sorted(avg_opp_rank[unit].items(), key=lambda kv: kv[1])
        n = len(ordered)
        tough_cut = n // 3
        soft_cut = n - n // 3
        sos[unit] = {}
        for i, (fr, avg_rank) in enumerate(ordered):
            classification = "tough" if i < tough_cut else "soft" if i >= soft_cut else "neutral"
            sos[unit][fr] = {"avg_opponent_rank": round(avg_rank, 1), "classification": classification}

    return sos


def build_schedule() -> dict:
    """import_schedules(2026) -> weeks keyed by REG-season week number.
    Uses build.import_schedules (the nflverse GitHub mirror), not
    nfl_data_py's, whose source URL is dead."""
    df = import_schedules([SCHEDULE_SEASON])
    df = df[df["game_type"] == "REG"]
    if df.empty:
        raise SystemExit(
            f"import_schedules({SCHEDULE_SEASON}) returned no REG rows — "
            "the 2026 schedule is not published yet, product is blocked"
        )

    weeks: dict[str, list[dict]] = {}
    for _, row in df.sort_values(["week", "gameday", "game_id"]).iterrows():
        wk = str(int(row["week"]))
        weeks.setdefault(wk, []).append({
            "game_id": row["game_id"],
            "away": row["away_team"],
            "home": row["home_team"],
            "date": row["gameday"],
            "away_score": None if pd.isna(row["away_score"]) else int(row["away_score"]),
            "home_score": None if pd.isna(row["home_score"]) else int(row["home_score"]),
        })

    return {"schema_version": SCHEMA_VERSION, "season": SCHEDULE_SEASON, "weeks": weeks}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pure-2025", action="store_true", help="write the old pure-2025 ratings (with 2025 SOS)")
    ap.add_argument("--ratings-only", action="store_true", help="skip the schedule pull")
    ap.add_argument("--out-dir", type=Path, default=DATA_DIR / "matchups", help="output directory (default public/data/matchups)")
    args = ap.parse_args()
    out_dir: Path = args.out_dir

    schedule_doc = None
    if not args.ratings_only:
        print(f"Checking import_schedules({SCHEDULE_SEASON})...")
        schedule_doc = build_schedule()
        n_games = sum(len(g) for g in schedule_doc["weeks"].values())
        n_weeks = len(schedule_doc["weeks"])
        print(f"  OK: {n_games} REG games across {n_weeks} weeks")

    if args.pure_2025:
        print("Building unit_ratings.json from 2025 team data (pure)...")
    else:
        print(f"Building unit_ratings.json: {BLENDED_BASIS} blend, k={BLEND_K}...")
    ratings_doc = build_unit_ratings(pure_2025=args.pure_2025)
    print(f"  {len(ratings_doc['teams'])} franchises rated")

    rpath = out_dir / "unit_ratings.json"
    write_json(rpath, ratings_doc)
    print(f"  wrote {rpath}")

    if schedule_doc is not None:
        spath = out_dir / "schedule_2026.json"
        write_json(spath, schedule_doc)
        print(f"  wrote {spath}")


if __name__ == "__main__":
    main()
