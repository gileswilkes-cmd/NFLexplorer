"""Estimate the per-unit stabilisation constant k for the in-season ratings blend.

The matchups ratings blend a team's 2026-to-date unit EPA with its prior-season
(2025) unit EPA:

    rating = w * season_to_date + (1 - w) * prior_season,   w = n / (n + k)

where n is the team's games played this season. k is the number of games at
which the two get equal weight, and it is estimated here, per unit, from
2015-2025 history (build_matchups.py carries the result as BLEND_K):

  for every season S in 2016..2025, every team, every checkpoint n in
  CHECKPOINTS, the target is that team's rest-of-season unit EPA/play (games
  n+1..end) and the two predictors are its EPA/play over games 1..n and its
  full prior-season EPA/play. For each candidate k the blend is scored by
  squared error against the target, pooled across teams, seasons and
  checkpoints; the k with the lowest error wins.

Same play filter and unit definitions as build.py _team_season_metrics()
(REG season, pass/rush plays, no no_plays, no kneels or spikes), so the
history is like for like with both the 2025 baseline and the 2026 numbers.

Usage (reads the parquet pbp cache in ingest/.cache; no network if cached):
    python estimate_blend_k.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build import FRANCHISE_MAP, fetch_pbp  # noqa: E402

SEASONS = range(2015, 2026)        # 2015 is only ever a baseline for 2016
CHECKPOINTS = range(4, 11)         # games played: brackets the 6-8 of today's early-season state
K_GRID = np.arange(0, 121, 1.0)
UNITS = {
    "pass_off": ("posteam", "pass"),
    "run_off": ("posteam", "rush"),
    "pass_def": ("defteam", "pass"),
    "run_def": ("defteam", "rush"),
}
COLS = ["season_type", "game_id", "week", "posteam", "defteam", "epa", "pass", "rush",
        "play_type", "qb_kneel", "qb_spike"]


def load_plays(year: int) -> pd.DataFrame:
    pbp = fetch_pbp(year)[COLS]
    reg = pbp[pbp.season_type == "REG"]
    plays = reg[((reg["pass"] == 1) | (reg["rush"] == 1)) & (reg.play_type != "no_play")]
    plays = plays[(plays.qb_kneel != 1) & (plays.qb_spike != 1) & plays.epa.notna()]
    plays = plays.copy()
    plays["posteam"] = plays.posteam.replace(FRANCHISE_MAP)
    plays["defteam"] = plays.defteam.replace(FRANCHISE_MAP)
    plays["season"] = year
    return plays


def unit_frames(plays: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """unit -> per (team, season, game) [week, n_plays, epa_sum]."""
    out = {}
    for unit, (team_col, kind) in UNITS.items():
        sub = plays[plays[kind] == 1]
        g = sub.groupby([team_col, "season", "game_id"]).agg(
            week=("week", "first"), plays=("epa", "size"), epa_sum=("epa", "sum")
        ).reset_index().rename(columns={team_col: "team"})
        out[unit] = g
    return out


def build_samples(frames: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    samples = {}
    for unit, g in frames.items():
        rows = []
        prior = g.groupby(["team", "season"]).apply(
            lambda d: d.epa_sum.sum() / d.plays.sum(), include_groups=False
        ) if _supports_include_groups() else g.groupby(["team", "season"]).apply(
            lambda d: d.epa_sum.sum() / d.plays.sum()
        )
        for (team, season), d in g.groupby(["team", "season"]):
            if season == min(SEASONS) or (team, season - 1) not in prior.index:
                continue
            d = d.sort_values(["week", "game_id"]).reset_index(drop=True)
            for n in CHECKPOINTS:
                if len(d) <= n + 3:  # need a real rest-of-season sample
                    continue
                head, tail = d.iloc[:n], d.iloc[n:]
                rows.append({
                    "team": team, "season": season, "n": n,
                    "std": head.epa_sum.sum() / head.plays.sum(),
                    "prior": prior[(team, season - 1)],
                    "target": tail.epa_sum.sum() / tail.plays.sum(),
                    "tail_plays": tail.plays.sum(),
                })
        samples[unit] = pd.DataFrame(rows)
    return samples


def _supports_include_groups() -> bool:
    return tuple(int(x) for x in pd.__version__.split(".")[:2]) >= (2, 2)


def sse_for_k(s: pd.DataFrame, k: float) -> float:
    w = s.n / (s.n + k)
    pred = w * s["std"] + (1 - w) * s.prior
    return float(((pred - s.target) ** 2).mean())


def best_k(s: pd.DataFrame) -> float:
    errs = [sse_for_k(s, k) for k in K_GRID]
    return float(K_GRID[int(np.argmin(errs))])


def main() -> None:
    plays = pd.concat([load_plays(y) for y in SEASONS], ignore_index=True)
    samples = build_samples(unit_frames(plays))
    rng = np.random.default_rng(7)
    print(f"{'unit':9s} {'k':>5s} {'boot 90% (seasons)':>20s} {'MSE blend':>10s} {'MSE prior':>10s} {'MSE std':>9s}  samples")
    result = {}
    for unit, s in samples.items():
        k = best_k(s)
        seasons = sorted(s.season.unique())
        boots = []
        for _ in range(300):
            pick = rng.choice(seasons, size=len(seasons), replace=True)
            bs = pd.concat([s[s.season == y] for y in pick], ignore_index=True)
            boots.append(best_k(bs))
        lo, hi = np.percentile(boots, [5, 95])
        mse_prior = float(((s.prior - s.target) ** 2).mean())
        mse_std = float(((s["std"] - s.target) ** 2).mean())
        print(f"{unit:9s} {k:5.0f} {f'{lo:.0f}-{hi:.0f}':>20s} {sse_for_k(s, k):10.5f} {mse_prior:10.5f} {mse_std:9.5f}  {len(s)}")
        result[unit] = k
    print("\nBLEND_K =", {u: int(k) for u, k in result.items()})


if __name__ == "__main__":
    main()
