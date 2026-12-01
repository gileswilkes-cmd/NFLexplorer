"""Estimate the EPA -> points calibration behind the matchups points margin and
the playoff simulation (ingest/build_stories.py carries the result as
POINTS_CAL).

Model, home-oriented:

    margin = HFA + A_PASS * d_pass + A_RUN * d_run + noise,  noise ~ N(0, SIGMA)

    d_pass = (home pass_off - home pass_def) - (away pass_off - away pass_def)
    d_run  = (home run_off  - home run_def)  - (away run_off  - away run_def)

where every unit number is the SAME in-season blend build_matchups.py writes
(rating = w * season-to-date + (1 - w) * prior season, w = n / (n + k), BLEND_K)
— but computed walk-forward: for each 2016-2025 regular-season game, each
team's ratings use only its games played BEFORE that game. So the fit is an
honest ex ante one (no game is predicted from ratings that already contain
it), and the residual SIGMA is the real spread of results around the estimate.

Neutral-site games are kept and get HFA like any other (a handful per season;
the pbp `location` column is not carried through the cache columns used here).

The printout also scores the fitted margin against the closing spread carried
in nflverse pbp (`spread_line`, home-oriented) on the same games, so the
write-up can say plainly how far behind the market this model is.

Usage (reads the parquet pbp cache in ingest/.cache; no network if cached):
    python estimate_points_calibration.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build import FRANCHISE_MAP, fetch_pbp  # noqa: E402
from build_matchups import BLEND_K, blend_weight  # noqa: E402
from estimate_blend_k import load_plays, unit_frames  # noqa: E402

SEASONS = range(2015, 2026)   # 2015 is only ever the prior for 2016
MIN_WEEK = 1                  # week 1 is pure prior-season, as the live model is in week 1


def game_results(year: int) -> pd.DataFrame:
    pbp = fetch_pbp(year)[["season_type", "game_id", "week", "home_team", "away_team",
                           "home_score", "away_score", "spread_line"]]
    g = pbp[pbp.season_type == "REG"].groupby("game_id").first().reset_index()
    g["home_team"] = g.home_team.replace(FRANCHISE_MAP)
    g["away_team"] = g.away_team.replace(FRANCHISE_MAP)
    g["season"] = year
    g["margin"] = g.home_score - g.away_score
    return g


def walk_forward_ratings(frames: dict[str, pd.DataFrame]) -> dict[tuple, dict[str, float]]:
    """(team, season, game_id) -> {unit: blended EPA/play using only earlier games}."""
    out: dict[tuple, dict[str, float]] = {}
    for unit, g in frames.items():
        k = BLEND_K[unit]
        season_tot = g.groupby(["team", "season"]).agg(p=("plays", "sum"), e=("epa_sum", "sum"))
        prior = (season_tot.e / season_tot.p).to_dict()
        for (team, season), d in g.groupby(["team", "season"]):
            if (team, season - 1) not in prior:
                continue
            base = prior[(team, season - 1)]
            d = d.sort_values(["week", "game_id"])
            plays = epa = 0.0
            for n, row in enumerate(d.itertuples(index=False)):
                w = blend_weight(n, k)
                std = epa / plays if plays else 0.0
                out.setdefault((team, season, row.game_id), {})[unit] = w * std + (1 - w) * base
                plays += row.plays
                epa += row.epa_sum
    return out


def main() -> None:
    plays = pd.concat([load_plays(y) for y in SEASONS], ignore_index=True)
    ratings = walk_forward_ratings(unit_frames(plays))
    games = pd.concat([game_results(y) for y in SEASONS if y > min(SEASONS)], ignore_index=True)

    rows = []
    for g in games.itertuples(index=False):
        h = ratings.get((g.home_team, g.season, g.game_id))
        a = ratings.get((g.away_team, g.season, g.game_id))
        if not h or not a or len(h) < 4 or len(a) < 4 or g.week < MIN_WEEK or pd.isna(g.margin):
            continue
        rows.append({
            "season": g.season, "week": g.week, "margin": float(g.margin),
            "d_pass": (h["pass_off"] - h["pass_def"]) - (a["pass_off"] - a["pass_def"]),
            "d_run": (h["run_off"] - h["run_def"]) - (a["run_off"] - a["run_def"]),
            "spread": float(g.spread_line) if not pd.isna(g.spread_line) else np.nan,
        })
    df = pd.DataFrame(rows)
    X = np.column_stack([np.ones(len(df)), df.d_pass, df.d_run])
    beta, *_ = np.linalg.lstsq(X, df.margin.values, rcond=None)
    pred = X @ beta
    resid = df.margin.values - pred
    sigma = float(resid.std(ddof=3))
    r2 = 1 - resid.var() / df.margin.var()

    print(f"games: {len(df)}  seasons {df.season.min()}-{df.season.max()}")
    print(f"HFA={beta[0]:.2f}  A_PASS={beta[1]:.1f}  A_RUN={beta[2]:.1f}  SIGMA={sigma:.2f}  R2={r2:.3f}")

    # leave-one-season-out stability of the coefficients
    print("leave-one-season-out:")
    for s in sorted(df.season.unique()):
        m = df.season != s
        b, *_ = np.linalg.lstsq(X[m.values], df.margin.values[m.values], rcond=None)
        oos = df.margin.values[~m.values] - X[~m.values] @ b
        print(f"  without {s}: HFA={b[0]:.2f} A_PASS={b[1]:.1f} A_RUN={b[2]:.1f}  held-out RMSE={np.sqrt((oos ** 2).mean()):.2f}")

    sp = df.spread.notna().values
    won = np.sign(df.margin.values[sp])
    decided = won != 0
    print(f"vs closing spread on {sp.sum()} games:")
    print(f"  RMSE  model {np.sqrt((resid[sp] ** 2).mean()):.2f}   market {np.sqrt(((df.margin.values[sp] - df.spread.values[sp]) ** 2).mean()):.2f}")
    print(f"  winner picked  model {(np.sign(pred[sp])[decided] == won[decided]).mean():.3f}   market {(np.sign(df.spread.values[sp])[decided] == won[decided]).mean():.3f}")
    print(f"  corr(model margin, spread) = {np.corrcoef(pred[sp], df.spread.values[sp])[0, 1]:.3f}")
    print(f"  sd of model margin {pred.std():.2f}   sd of spread {df.spread.values[sp].std():.2f}")
    # How model and market usually differ — the baseline the divergence angle
    # is scored against (build_stories.py DIVERGENCE_BASELINE). "Closer" = both
    # pick the same side and the model's margin is the smaller one.
    m, s = pred[sp], df.spread.values[sp]
    same = np.sign(m) == np.sign(s)
    closer = same & (np.abs(m) < np.abs(s))
    comp = (np.abs(s) - np.abs(m))[closer]
    print("model v closing spread, how they usually differ:")
    print(f"  different winner {(~same).mean():.3f}   same winner, model closer to pick 'em {closer.mean():.3f}   "
          f"same winner, model bigger {(same & ~closer).mean():.3f}")
    print(f"  when the model is closer: median gap {np.median(comp):.2f}, 80th pct {np.percentile(comp, 80):.2f}, 90th pct {np.percentile(comp, 90):.2f}")
    print(f"  sd of (model - spread) {np.std(m - s):.2f}")
    # does siding with the model against the spread pay, by size of gap?
    cover = df.margin.values[sp] - s
    for lo, hi in ((0, 2), (2, 4), (4, 6), (6, 99)):
        k = (np.abs(m - s) >= lo) & (np.abs(m - s) < hi) & (cover != 0)
        print(f"  gap {lo}-{hi}: n={k.sum()}  model side covers {((np.sign(m - s) == np.sign(cover))[k]).mean():.3f}")
    kd = (~same) & (won != 0)
    print(f"  different winner: n={kd.sum()}  model's pick wins {((np.sign(m) == won)[kd]).mean():.3f}")

    print(f"\nPOINTS_CAL ={{'hfa': {beta[0]:.2f}, 'a_pass': {beta[1]:.1f}, 'a_run': {beta[2]:.1f}, 'sigma': {sigma:.2f}}}")


if __name__ == "__main__":
    main()
