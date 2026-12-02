"""Build step for the /matchups "stories" layer (docs/MATCHUPS_SPEC.md).

Output: public/data/matchups/stories_2026.json — for the upcoming week, one
structured story document per game: five ranked angles (stakes, quarterback /
injuries, form, matchup, model vs market), each with the numbers it was built
from, plus the standings, playoff simulation, form table and freshness stamps
they rest on. ingest/refresh_week.ts freezes each game's entry into
predictions/week_{N}.json before kickoff.

Everything here is derived from data already pulled by the weekly refresh:
  schedule + results   nflverse games.csv (build.import_schedules)
  unit ratings         public/data/matchups/unit_ratings.json (the 2025+2026 blend)
  market               public/data/matchups/odds_2026.json (the-odds-api)
  play-by-play         nflverse pbp 2026 (form; who actually started at QB)
  depth charts, injury report, roster status   nflverse (as build_spotlights.py)
  2026 player lines    public/data/leaderboards/season/2026.json

Nothing is guessed. Where a source has nothing (no injury report posted yet for
a team's week, no market line), the document says so in an explicit state, and
where two sources disagree the disagreement is recorded, not resolved silently.

Requires Python 3.11 (same nfl_data_py constraint as ingest/build.py). Run
after build.py --leaderboards-2026, build_matchups.py and pull_odds.mjs.

Usage:
    python build_stories.py              # writes stories_2026.json
    python build_stories.py --print      # also prints a readable report of the slate
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

import nfl_data_py as nfl
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build import DATA_DIR, FRANCHISE_MAP, fetch_pbp, fetch_players, fetch_schedules, fetch_team_desc, write_json  # noqa: E402
from build_spotlights import OUT_STATUSES, RESERVE_ROSTER_STATUSES, current_week, resolve_starter  # noqa: E402

SEASON = 2026
STORIES_SCHEMA_VERSION = 1
UNITS = ("pass_off", "run_off", "pass_def", "run_def")
UNIT_LABEL = {"pass_off": "pass offence", "run_off": "run offence", "pass_def": "pass defence", "run_def": "run defence"}

# EPA -> points, fitted walk-forward on 2016-2025 by estimate_points_calibration.py
# (2,639 games; re-run it to refresh). margin_home = hfa + a_pass * d_pass + a_run * d_run,
# where d_x = (home x_off - home x_def) - (away x_off - away x_def) in blended EPA/play,
# and results scatter around that with standard deviation sigma.
POINTS_CAL = {"hfa": 1.73, "a_pass": 19.7, "a_run": 14.6, "sigma": 13.24}

N_SIMS = 10_000

# Angle weights for a game's priority and for ranking its angles (Gate 1).
WEIGHTS = {"stakes": 0.45, "qb": 0.25, "form": 0.10, "divergence": 0.10, "matchup": 0.10}
ANGLE_ORDER = ("stakes", "qb", "form", "matchup", "divergence")  # tie-break order
# Lead tier: the top LEAD_COUNT by priority among games whose stakes angle
# scores at least LEAD_STAKES_MIN — a game with little riding on it never leads.
LEAD_COUNT = 3
LEAD_STAKES_MIN = 40
STANDARD_COUNT = 5

# How this model and the closing spread usually differ, measured on the same
# 2,639 games as POINTS_CAL (estimate_points_calibration.py prints these). In
# 53% of games both pick the same winner and the model's margin is the smaller
# one, so "the model has it closer" is the normal state, not a story: only the
# part of a gap beyond `closer_p80` counts. When they picked different winners
# (17% of games) the model's pick won 40% of the time, and siding with the
# model against the spread covered about half the time at every size of gap.
DIVERGENCE_BASELINE = {"games": 2639, "different_winner_rate": 0.167, "model_closer_rate": 0.535,
                       "closer_median": 2.0, "closer_p80": 3.9, "model_pick_wins_when_different": 0.404}
# The model rates units on season-long play and cannot see a quarterback change,
# so when a projected starter is not his team's main starter of the season the
# gap is the model's blind spot: the angle is capped at this score.
QB_BLIND_CAP = 25
QB_CHANGED_SITUATIONS = ("change", "first_start", "backup_continuing")

# Form: last-N games against the games before them, flagged only when the gap
# is at least FORM_Z standard errors (per-play EPA variance). At 2.0, about 6
# of the league's 128 units would flag by chance alone in any given week.
FORM_WINDOW = 4
FORM_MIN_PRIOR_GAMES = 4
FORM_Z = 2.0
STREAK_MIN = 4


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def r1(x: float) -> float:
    return round(float(x), 1)


def r3(x: float) -> float:
    return round(float(x), 3)


def half(x: float) -> float:
    """Round to the nearest half point (how a spread is quoted)."""
    return round(float(x) * 2) / 2


def ordinal(n: int) -> str:
    if 11 <= n % 100 <= 13:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def pct_display(p: float) -> str:
    """Playoff-style percentage for display: nearest 5, with '<1%' / '>99%' at
    the extremes and '<5%' / '>95%' where rounding would otherwise print 0 or 100."""
    v = p * 100
    if v < 1:
        return "<1%"
    if v > 99:
        return ">99%"
    rounded = int(round(v / 5) * 5)
    if rounded <= 0:
        return "<5%"
    if rounded >= 100:
        return ">95%"
    return f"{rounded}%"


def record_str(rec: dict) -> str:
    return f"{rec['w']}-{rec['l']}" + (f"-{rec['t']}" if rec["t"] else "")


def clip(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def fmt_pts(x: float) -> str:
    h = half(abs(x))
    return f"{h:g}"


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# schedule, standings
# ---------------------------------------------------------------------------

def load_schedule() -> pd.DataFrame:
    df = fetch_schedules(SEASON)
    df = df[df["game_type"] == "REG"].copy()
    df["week"] = df["week"].astype(int)
    df["played"] = df["home_score"].notna() & df["away_score"].notna()
    return df.sort_values(["week", "gameday", "gametime", "game_id"]).reset_index(drop=True)


def load_divisions(teams: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    desc = fetch_team_desc().set_index("team_abbr")
    conf = {t: desc.loc[t].team_conf for t in teams}
    div = {t: desc.loc[t].team_division for t in teams}
    return conf, div


class League:
    """Results so far, as arrays indexed by team number."""

    def __init__(self, sched: pd.DataFrame, conf: dict[str, str], div: dict[str, str]):
        self.teams = sorted(conf)
        self.ix = {t: i for i, t in enumerate(self.teams)}
        self.conf, self.div = conf, div
        n = len(self.teams)
        self.w = np.zeros(n)        # wins + half ties
        self.gp = np.zeros(n)
        self.dw, self.dgp = np.zeros(n), np.zeros(n)
        self.cw, self.cgp = np.zeros(n), np.zeros(n)
        self.h2h = np.zeros((n, n))     # h2h[a][b] = a's wins (+ half ties) over b
        self.h2h_gp = np.zeros((n, n))
        self.rec = {t: {"w": 0, "l": 0, "t": 0} for t in self.teams}
        self.div_rec = {t: {"w": 0, "l": 0, "t": 0} for t in self.teams}
        self.conf_rec = {t: {"w": 0, "l": 0, "t": 0} for t in self.teams}
        self.results: dict[str, list[dict]] = {t: [] for t in self.teams}
        self.pf = {t: 0 for t in self.teams}
        self.pa = {t: 0 for t in self.teams}

        for g in sched[sched.played].itertuples(index=False):
            hs, as_ = int(g.home_score), int(g.away_score)
            for me, opp, mine, theirs, home in ((g.home_team, g.away_team, hs, as_, True), (g.away_team, g.home_team, as_, hs, False)):
                i, j = self.ix[me], self.ix[opp]
                val = 1.0 if mine > theirs else 0.5 if mine == theirs else 0.0
                key = "w" if mine > theirs else "t" if mine == theirs else "l"
                self.w[i] += val
                self.gp[i] += 1
                self.rec[me][key] += 1
                self.pf[me] += mine
                self.pa[me] += theirs
                self.h2h[i][j] += val
                self.h2h_gp[i][j] += 1
                if div[me] == div[opp]:
                    self.dw[i] += val
                    self.dgp[i] += 1
                    self.div_rec[me][key] += 1
                if conf[me] == conf[opp]:
                    self.cw[i] += val
                    self.cgp[i] += 1
                    self.conf_rec[me][key] += 1
                self.results[me].append({"week": int(g.week), "opp": opp, "home": home, "pf": mine, "pa": theirs,
                                         "result": key.upper()})

    def streak(self, team: str) -> dict | None:
        res = self.results[team]
        if not res:
            return None
        kind = res[-1]["result"]
        n = 0
        for r in reversed(res):
            if r["result"] != kind:
                break
            n += 1
        return {"kind": kind, "length": n}


def order_teams(group: list[int], w, dw, cw, h2h_pair, rnd, use_div: bool) -> list[int]:
    """Best-to-worst order of `group` (team numbers) with the approximate
    tiebreak chain: record, then (two-team ties only) head-to-head, then
    division record (within a division only), then conference record, then a
    coin flip. `w`, `dw`, `cw` are comparable numbers per team (wins, or win
    percentages); `h2h_pair(a, b)` returns a's head-to-head margin over b
    (>0 a leads, <0 b leads, 0 level/not played); `rnd` is a random number per team."""
    by_w: dict[float, list[int]] = {}
    for t in group:
        by_w.setdefault(round(float(w[t]), 6), []).append(t)
    out: list[int] = []
    for key in sorted(by_w, reverse=True):
        tied = by_w[key]
        if len(tied) == 1:
            out.append(tied[0])
            continue
        if len(tied) == 2:
            a, b = tied
            m = h2h_pair(a, b)
            if m > 0:
                out += [a, b]
                continue
            if m < 0:
                out += [b, a]
                continue
        tied.sort(key=lambda t: ((round(float(dw[t]), 6) if use_div else 0.0), round(float(cw[t]), 6), rnd[t]), reverse=True)
        out += tied
    return out


def seed_conference(conf_teams: list[int], div_groups: list[list[int]], w, dw, cw, h2h_pair, rnd) -> tuple[list[int], list[int], list[int]]:
    """(seeds 1-7, division winners, the rest in order) for one conference."""
    winners = [order_teams(g, w, dw, cw, h2h_pair, rnd, True)[0] for g in div_groups]
    top4 = order_teams(winners, w, dw, cw, h2h_pair, rnd, False)
    rest = order_teams([t for t in conf_teams if t not in winners], w, dw, cw, h2h_pair, rnd, False)
    return top4 + rest[:3], winners, rest


# ---------------------------------------------------------------------------
# model margin + simulation
# ---------------------------------------------------------------------------

def team_nets(ratings: dict) -> dict[str, dict[str, float]]:
    out = {}
    for t, u in ratings["teams"].items():
        out[t] = {
            "pass_net": u["pass_off"]["epa"] - u["pass_def"]["epa_allowed"],
            "run_net": u["run_off"]["epa"] - u["run_def"]["epa_allowed"],
        }
    for t, v in out.items():
        v["neutral_pts"] = POINTS_CAL["a_pass"] * v["pass_net"] + POINTS_CAL["a_run"] * v["run_net"]
    return out


def model_margin(nets: dict, home: str, away: str) -> float:
    """Model's expected home margin in points."""
    return POINTS_CAL["hfa"] + nets[home]["neutral_pts"] - nets[away]["neutral_pts"]


def win_prob(margin: float) -> float:
    return 0.5 * (1 + math.erf(margin / (POINTS_CAL["sigma"] * math.sqrt(2))))


def simulate(lg: League, sched: pd.DataFrame, nets: dict, week: int) -> dict:
    """Play out every unplayed regular-season game N_SIMS times from the model
    win probabilities and seed each conference with the approximate tiebreaks."""
    rem = sched[~sched.played].reset_index(drop=True)
    n_t, n_g = len(lg.teams), len(rem)
    rng = np.random.default_rng(SEASON * 100 + week)  # fixed per week: same inputs -> same output
    home = np.array([lg.ix[t] for t in rem.home_team])
    away = np.array([lg.ix[t] for t in rem.away_team])
    p_home = np.array([win_prob(model_margin(nets, h, a)) for h, a in zip(rem.home_team, rem.away_team)])
    out = rng.random((N_SIMS, n_g)) < p_home       # True = home win (ties not simulated)
    rnd_all = rng.random((N_SIMS, n_t))

    W = np.tile(lg.w, (N_SIMS, 1))
    DW = np.tile(lg.dw, (N_SIMS, 1))
    CW = np.tile(lg.cw, (N_SIMS, 1))
    pair_games: dict[tuple[int, int], list[int]] = {}
    for j in range(n_g):
        h, a = home[j], away[j]
        hw = out[:, j].astype(float)
        W[:, h] += hw
        W[:, a] += 1 - hw
        if lg.div[lg.teams[h]] == lg.div[lg.teams[a]]:
            DW[:, h] += hw
            DW[:, a] += 1 - hw
        if lg.conf[lg.teams[h]] == lg.conf[lg.teams[a]]:
            CW[:, h] += hw
            CW[:, a] += 1 - hw
        pair_games.setdefault((min(h, a), max(h, a)), []).append(j)

    confs = sorted(set(lg.conf.values()))
    conf_teams = {c: [lg.ix[t] for t in lg.teams if lg.conf[t] == c] for c in confs}
    div_groups = {c: [[lg.ix[t] for t in lg.teams if lg.div[t] == d] for d in sorted({lg.div[t] for t in lg.teams if lg.conf[t] == c})] for c in confs}

    playoff = np.zeros((N_SIMS, n_t), dtype=bool)
    divwin = np.zeros((N_SIMS, n_t), dtype=bool)
    seed1 = np.zeros((N_SIMS, n_t), dtype=bool)
    for i in range(N_SIMS):
        w, dw, cw, rnd, o = W[i], DW[i], CW[i], rnd_all[i], out[i]

        def h2h_pair(a: int, b: int) -> float:
            m = lg.h2h[a][b] - lg.h2h[b][a]
            for j in pair_games.get((min(a, b), max(a, b)), ()):
                home_won = o[j]
                m += 1 if (home[j] == a) == bool(home_won) else -1
            return m

        for c in confs:
            seeds, winners, _ = seed_conference(conf_teams[c], div_groups[c], w, dw, cw, h2h_pair, rnd)
            playoff[i, seeds] = True
            divwin[i, winners] = True
            seed1[i, seeds[0]] = True

    res = {
        "teams": {
            t: {
                "playoff": float(playoff[:, i].mean()), "division": float(divwin[:, i].mean()),
                "seed1": float(seed1[:, i].mean()), "exp_wins": float(W[:, i].mean()),
            }
            for t, i in lg.ix.items()
        },
        "conditional": {},
    }
    # Conditional on each of this week's games: the same sims, split by who won it.
    for j in range(n_g):
        if int(rem.week[j]) != week:
            continue
        hw = out[:, j]
        entry = {}
        for team, i, mask in ((rem.home_team[j], home[j], hw), (rem.away_team[j], away[j], ~hw)):
            n_win, n_loss = int(mask.sum()), int((~mask).sum())
            entry[team] = {
                "sims_win": n_win, "sims_loss": n_loss,
                "playoff_if_win": float(playoff[mask, i].mean()) if n_win else None,
                "playoff_if_loss": float(playoff[~mask, i].mean()) if n_loss else None,
                "division_if_win": float(divwin[mask, i].mean()) if n_win else None,
                "division_if_loss": float(divwin[~mask, i].mean()) if n_loss else None,
                "seed1_if_win": float(seed1[mask, i].mean()) if n_win else None,
                "seed1_if_loss": float(seed1[~mask, i].mean()) if n_loss else None,
            }
        res["conditional"][rem.game_id[j]] = entry
    return res


# ---------------------------------------------------------------------------
# clinch / elimination that can be proved without tiebreakers
# ---------------------------------------------------------------------------

def provable_status(lg: League, sched: pd.DataFrame, week: int) -> dict[str, dict]:
    """Per team, what is already settled and what this week can settle, using
    only conditions that hold whatever the tiebreakers say:

      division clinched    wins > every division rival's best possible total
      division eliminated  best possible total < a division rival's current wins
      playoffs eliminated  division eliminated AND at least three conference
                           teams that cannot all be division winners already have
                           more wins than this team can reach
      playoffs clinched    division clinched, OR at most two other conference
                           teams can still reach this team's current wins

    These are sufficient, not necessary: a team the NFL lists as clinched or
    eliminated on tiebreakers shows as undecided here. "This week" is evaluated
    over every combination of this week's results."""
    n = len(lg.teams)
    rem_total = np.zeros(n)
    for g in sched[~sched.played].itertuples(index=False):
        rem_total[lg.ix[g.home_team]] += 1
        rem_total[lg.ix[g.away_team]] += 1
    wk = sched[(sched.week == week) & ~sched.played].reset_index(drop=True)
    n_g = len(wk)
    combos = 1 << n_g
    bits = ((np.arange(combos)[:, None] >> np.arange(n_g)) & 1).astype(float)   # 1 = home win
    cur = np.tile(lg.w, (combos, 1))
    rem = np.tile(rem_total, (combos, 1))
    plays = {}
    for j, g in enumerate(wk.itertuples(index=False)):
        h, a = lg.ix[g.home_team], lg.ix[g.away_team]
        cur[:, h] += bits[:, j]
        cur[:, a] += 1 - bits[:, j]
        rem[:, h] -= 1
        rem[:, a] -= 1
        plays[g.home_team] = (j, True)
        plays[g.away_team] = (j, False)

    def evaluate(cur_w: np.ndarray, rem_g: np.ndarray) -> dict[str, np.ndarray]:
        mx = cur_w + rem_g
        res = {k: np.zeros(cur_w.shape, dtype=bool) for k in ("div_clinched", "div_elim", "po_clinched", "po_elim")}
        for t in lg.teams:
            i = lg.ix[t]
            rivals = [lg.ix[u] for u in lg.teams if lg.div[u] == lg.div[t] and u != t]
            conf_others = [lg.ix[u] for u in lg.teams if lg.conf[u] == lg.conf[t] and u != t]
            res["div_clinched"][:, i] = cur_w[:, [i]].repeat(len(rivals), 1).__gt__(mx[:, rivals]).all(axis=1)
            res["div_elim"][:, i] = (cur_w[:, rivals] > mx[:, [i]]).any(axis=1)
            ahead = cur_w[:, conf_others] > mx[:, [i]]                      # [combos, 15]
            n_ahead = ahead.sum(axis=1)
            divs = sorted({lg.div[lg.teams[u]] for u in conf_others})
            n_divs = np.zeros(cur_w.shape[0])
            for d in divs:
                cols = [k for k, u in enumerate(conf_others) if lg.div[lg.teams[u]] == d]
                n_divs += ahead[:, cols].any(axis=1)
            res["po_elim"][:, i] = res["div_elim"][:, i] & ((n_ahead - n_divs) >= 3)
            can_reach = (mx[:, conf_others] >= cur_w[:, [i]]).sum(axis=1)
            res["po_clinched"][:, i] = res["div_clinched"][:, i] | (can_reach <= 2)
        return res

    now = evaluate(lg.w[None, :], rem_total[None, :])
    after = evaluate(cur, rem)
    out = {}
    for t in lg.teams:
        i = lg.ix[t]
        st = {k: bool(now[k][0, i]) for k in now}
        this_week = {}
        if t in plays:
            j, is_home = plays[t]
            won = bits[:, j] == (1.0 if is_home else 0.0)
            for key, label in (("div_clinched", "clinch_division"), ("po_clinched", "clinch_playoffs"),
                               ("po_elim", "eliminated"), ("div_elim", "division_eliminated")):
                if st[key]:
                    continue
                col = after[key][:, i]
                this_week[label] = {
                    "possible": bool(col.any()),
                    "with_win": bool(col[won].all()),
                    "with_loss": bool(col[~won].all()),
                }
        st["this_week"] = this_week
        st["games_remaining"] = int(rem_total[i])
        out[t] = st
    return out


# ---------------------------------------------------------------------------
# form: per-game unit EPA from play-by-play
# ---------------------------------------------------------------------------

def load_pbp() -> pd.DataFrame:
    cols = ["season_type", "game_id", "week", "posteam", "defteam", "epa", "pass", "rush", "play_type",
            "qb_kneel", "qb_spike", "qb_dropback", "passer_player_id", "play_id"]
    pbp = fetch_pbp(SEASON)[cols]
    reg = pbp[pbp.season_type == "REG"].copy()
    reg["posteam"] = reg.posteam.replace(FRANCHISE_MAP)
    reg["defteam"] = reg.defteam.replace(FRANCHISE_MAP)
    reg["week"] = reg["week"].astype(int)
    return reg


def build_form(pbp: pd.DataFrame, lg: League) -> dict[str, dict]:
    """Per team, per unit: season-to-date EPA/play, the last FORM_WINDOW games,
    the games before those, and a trend flag. Same play filter as the ratings
    (pass/rush plays, no no_plays, kneels or spikes)."""
    plays = pbp[((pbp["pass"] == 1) | (pbp["rush"] == 1)) & (pbp.play_type != "no_play")]
    plays = plays[(plays.qb_kneel != 1) & (plays.qb_spike != 1) & plays.epa.notna()].copy()
    plays["epa2"] = plays.epa ** 2
    spec = {"pass_off": ("posteam", "defteam", "pass"), "run_off": ("posteam", "defteam", "rush"),
            "pass_def": ("defteam", "posteam", "pass"), "run_def": ("defteam", "posteam", "rush")}
    out: dict[str, dict] = {t: {} for t in lg.teams}
    for unit, (team_col, opp_col, kind) in spec.items():
        sub = plays[plays[kind] == 1]
        g = sub.groupby([team_col, "game_id"]).agg(week=("week", "first"), opp=(opp_col, "first"), n=("epa", "size"),
                                                   s=("epa", "sum"), s2=("epa2", "sum")).reset_index()
        for team, d in g.groupby(team_col):
            if team not in out:
                continue
            d = d.sort_values("week")
            games = [{"week": int(r.week), "opp": r.opp, "epa": r3(r.s / r.n), "plays": int(r.n)} for r in d.itertuples(index=False)]

            def agg(part: pd.DataFrame) -> dict | None:
                n = int(part.n.sum())
                if n == 0:
                    return None
                mean = part.s.sum() / n
                var = max(part.s2.sum() / n - mean ** 2, 0.0)
                return {"epa": mean, "plays": n, "games": len(part), "var": var}

            season = agg(d)
            entry = {"season": {"epa": r3(season["epa"]), "plays": season["plays"], "games": season["games"]},
                     "games": games, "last": None, "prior": None, "delta": None, "z": None, "trend": "n/a"}
            if len(d) >= FORM_WINDOW + FORM_MIN_PRIOR_GAMES:
                last, prior = agg(d.iloc[-FORM_WINDOW:]), agg(d.iloc[:-FORM_WINDOW])
                se = math.sqrt(last["var"] / last["plays"] + prior["var"] / prior["plays"])
                z = (last["epa"] - prior["epa"]) / se if se else 0.0
                # for a defence, allowing LESS is the improvement
                better = (z > 0) if unit.endswith("_off") else (z < 0)
                entry.update({
                    "last": {"epa": r3(last["epa"]), "plays": last["plays"], "games": last["games"],
                             "weeks": [int(x) for x in d.week.iloc[-FORM_WINDOW:]], "opps": list(d.opp.iloc[-FORM_WINDOW:])},
                    "prior": {"epa": r3(prior["epa"]), "plays": prior["plays"], "games": prior["games"]},
                    "delta": r3(last["epa"] - prior["epa"]),
                    "z": round(z, 2),
                    "trend": ("up" if better else "down") if abs(z) >= FORM_Z else "flat",
                })
            out[team][unit] = entry
    return out


# ---------------------------------------------------------------------------
# who is playing: quarterbacks, key skill players, report states
# ---------------------------------------------------------------------------

def qb_starts_from_pbp(pbp: pd.DataFrame) -> dict[str, list[dict]]:
    """team -> [{week, game_id, gsis_id, dropbacks}], the QB who took the team's
    FIRST dropback of each game (the starter), with his dropback count."""
    db = pbp[(pbp.qb_dropback == 1) & pbp.passer_player_id.notna()]
    out: dict[str, list[dict]] = {}
    for (team, gid), d in db.groupby(["posteam", "game_id"]):
        d = d.sort_values("play_id")
        starter = d.passer_player_id.iloc[0]
        counts = d.passer_player_id.value_counts()
        out.setdefault(team, []).append({
            "week": int(d.week.iloc[0]), "game_id": gid, "gsis_id": starter, "dropbacks": int(counts[starter]),
            "others": [{"gsis_id": pid, "dropbacks": int(c)} for pid, c in counts.items() if pid != starter],
        })
    for v in out.values():
        v.sort(key=lambda r: r["week"])
    return out


def load_depth_chart() -> tuple[dict, str]:
    df = nfl.import_depth_charts([SEASON])
    if df.empty:
        raise SystemExit(f"import_depth_charts([{SEASON}]) returned no rows")
    latest = df["dt"].max()
    cur = df[(df["dt"] == latest) & df["gsis_id"].notna()]
    by_key: dict = {}
    for row in cur.itertuples(index=False):
        by_key.setdefault((row.team, row.pos_abb), []).append((row.pos_rank, row.gsis_id, row.player_name))
    for entries in by_key.values():
        entries.sort(key=lambda t: t[0])
    return by_key, str(latest)


def load_injury_reports() -> pd.DataFrame:
    df = nfl.import_injuries([SEASON])
    if df.empty:
        raise SystemExit(f"import_injuries([{SEASON}]) returned no rows")
    df = df[df["game_type"] == "REG"].copy() if "game_type" in df.columns else df.copy()
    df["week"] = df["week"].astype(int)
    return df


def load_roster_status() -> tuple[dict[str, str], dict[str, str], int]:
    """(gsis_id -> roster status, gsis_id -> current team, latest week stamp)."""
    df = nfl.import_seasonal_rosters([SEASON])
    df = df[df["player_id"].notna()].sort_values("week")
    return dict(zip(df["player_id"], df["status"])), dict(zip(df["player_id"], df["team"])), int(df["week"].max())


class Availability:
    """One place that answers "what do we know about this player this week?"."""

    def __init__(self, week: int, reports: pd.DataFrame, roster_status: dict[str, str],
                 roster_team: dict[str, str], roster_week: int):
        self.week = week
        self.roster_status = roster_status
        self.roster_team = roster_team
        self.roster_week = roster_week
        cur = reports[reports.week == week]
        self.teams_reporting = sorted(cur.team.unique())
        self.cur = {r.gsis_id: r for r in cur.itertuples(index=False)}
        prev = reports[reports.week < week].sort_values("week")
        self.prev = {r.gsis_id: r for r in prev.itertuples(index=False)}   # latest earlier listing
        self.latest_report_week = int(reports.week.max())

    def status(self, gsis_id: str, team: str) -> dict:
        """state is one of:
          'reserve'        on a reserve list (IR etc.) per the roster file
          'listed'         on this week's report (status may still be None = no game designation yet)
          'not_listed'     team has posted this week's report and he is not on it
          'no_report_yet'  team has not posted a report for this week
        """
        roster = self.roster_status.get(gsis_id)
        now_team = self.roster_team.get(gsis_id)
        out = {"state": None, "week": self.week, "report_week": None, "report_status": None, "practice_status": None,
               "injury": None, "roster_status": roster, "roster_week": self.roster_week, "last_report": None,
               "current_team": now_team}
        row = self.cur.get(gsis_id)
        if now_team and now_team != team:
            out["state"] = "left_team"       # e.g. traded: his availability is no longer this team's story
            return out
        if roster in RESERVE_ROSTER_STATUSES:
            out["state"] = "reserve"
        elif row is not None:
            out.update({"state": "listed", "report_week": self.week, "report_status": row.report_status,
                        "practice_status": row.practice_status, "injury": row.report_primary_injury or row.practice_primary_injury})
        elif team in self.teams_reporting:
            out["state"] = "not_listed"
            out["report_week"] = self.week
        else:
            out["state"] = "no_report_yet"
        p = self.prev.get(gsis_id)
        # only a recent listing says anything about this week
        if p is not None and int(p.week) >= self.week - 2 and out["state"] in ("no_report_yet", "reserve"):
            out["last_report"] = {"week": int(p.week), "report_status": p.report_status,
                                  "practice_status": p.practice_status, "injury": p.report_primary_injury or p.practice_primary_injury}
        return out

    def is_out_now(self, gsis_id: str) -> bool:
        row = self.cur.get(gsis_id)
        if row is not None and row.report_status in OUT_STATUSES:
            return True
        return self.roster_status.get(gsis_id) in RESERVE_ROSTER_STATUSES


def player_lines(boards: dict) -> dict[str, dict]:
    """gsis_id -> {team, pos, games, + the 2026 season-to-date numbers} from the 2026 boards."""
    out: dict[str, dict] = {}
    wanted = {"QB": ("pass_yds", "pass_td", "epa_per_play"), "RB": ("rush_yds", "rush_td"),
              "WR": ("rec", "rec_yds", "rec_td", "targets"), "TE": ("rec", "rec_yds", "rec_td", "targets")}
    for grp, stats in wanted.items():
        for stat in stats:
            for e in boards.get(grp, {}).get(stat, {}).get("entries", []):
                p = out.setdefault(e["id"], {"name": e["name"], "team": e.get("team"), "pos": grp, "games": e.get("games")})
                p[stat] = e["value"]
                if stat in ("pass_yds", "rush_yds", "targets"):
                    p["volume"] = e.get("volume")
    return out


def stat_line(p: dict | None) -> str | None:
    if not p:
        return None
    g = p.get("games")
    gs = f" in {g} game{'s' if g != 1 else ''}" if g else ""
    if p["pos"] == "QB" and "pass_yds" in p:
        epa = f", {p['epa_per_play']:+.2f} EPA/play" if p.get("epa_per_play") is not None else ""
        return f"{int(p['pass_yds']):,} yds, {int(p.get('pass_td', 0))} TD{epa}{gs}"
    if p["pos"] == "RB" and "rush_yds" in p:
        return f"{int(p['rush_yds']):,} rush yds, {int(p.get('rush_td', 0))} TD{gs}"
    if "rec_yds" in p:
        return f"{int(p.get('rec', 0))} rec, {int(p['rec_yds']):,} yds, {int(p.get('rec_td', 0))} TD{gs}"
    return None


def _practice_short(text: str | None) -> str | None:
    if not text:
        return None
    t = text.lower()
    return "DNP" if "did not" in t else "limited" if "limited" in t else "full practice" if "full" in t else None


def _injury_short(text: str | None) -> str | None:
    if not text:
        return None
    t = str(text).lower()
    if "not injury related" in t:
        rest = t.split("-", 1)[1].strip() if "-" in t else ""
        return rest.replace(" matter", "") or "not injury related"
    return t


def short_status(st: dict) -> str:
    """The collapsed-card label for an availability state, e.g. "DNP wk 12 — personal",
    "Out wk 12 — fibula", "no wk 13 report". describe_status() is the full text."""
    def label(report_status, practice, injury, wk=None) -> str:
        head = report_status or _practice_short(practice) or "listed"
        when = f" wk {wk}" if wk is not None else ""
        inj = _injury_short(injury)
        return f"{head}{when}" + (f" — {inj}" if inj else "")

    if st["state"] == "left_team":
        return f"now with {st['current_team']}"
    if st["state"] == "reserve":
        return "on reserve"
    if st["state"] == "listed":
        return label(st["report_status"], st["practice_status"], st["injury"])
    if st["state"] == "not_listed":
        return f"not on wk {st['report_week']} report"
    last = st.get("last_report")
    if last:
        return label(last["report_status"], last["practice_status"], last["injury"], last["week"])
    if st.get("roster_status") == "INA":
        return f"inactive wk {st['roster_week']}"
    return f"no wk {st['week']} report"


def describe_status(st: dict) -> str:
    """One honest phrase for a player's availability state."""
    if st["state"] == "left_team":
        return f"now with {st['current_team']}"
    if st["state"] == "reserve":
        return "on a reserve list (IR or similar)"
    if st["state"] == "listed":
        bits = []
        if st["report_status"]:
            bits.append(st["report_status"])
        else:
            bits.append("on the report, no game designation yet")
        if st["injury"]:
            bits.append(str(st["injury"]).lower())
        if st["practice_status"]:
            bits.append(str(st["practice_status"]).replace(" in Practice", "").replace(" In Practice", "").lower())
        return ", ".join(bits)
    if st["state"] == "not_listed":
        return f"not on the week {st['report_week']} report"
    base = f"no week {st['week']} report yet"
    last = st.get("last_report")
    if last:
        bits = [last["report_status"] or "no game designation"]
        if last["injury"]:
            bits.append(str(last["injury"]).lower())
        if last["practice_status"]:
            bits.append(str(last["practice_status"]).replace(" in Practice", "").replace(" In Practice", "").lower())
        return f"{base}; week {last['week']} report: {', '.join(bits)}"
    if st.get("roster_status") == "INA":
        return f"{base}; inactive for week {st['roster_week']}"
    return base


def build_team_qb(team: str, week: int, depth: dict, avail: Availability, starts: dict[str, list[dict]],
                  names: dict[str, str], lines: dict[str, dict], feed_qb: tuple[str | None, str | None],
                  feed_last: tuple[str | None, str | None] | None) -> dict:
    hist = starts.get(team, [])
    start_counts: dict[str, int] = {}
    for s in hist:
        start_counts[s["gsis_id"]] = start_counts.get(s["gsis_id"], 0) + 1
    primary = max(start_counts, key=lambda k: (start_counts[k], -min(s["week"] for s in hist if s["gsis_id"] == k))) if start_counts else None
    last = hist[-1] if hist else None

    def nm(pid: str | None, fallback: str | None = None) -> str | None:
        return names.get(pid, fallback) if pid else fallback

    injuries_out = {gid: "Out" for gid, r in avail.cur.items() if r.report_status in OUT_STATUSES}
    resolved = resolve_starter(team, "QB", depth, injuries_out, avail.roster_status)
    chart = depth.get((team, "QB"), [])
    proj_id, proj_name, proj_rank, skipped = resolved if resolved else (None, None, None, [])
    proj_status = avail.status(proj_id, team) if proj_id else None

    conflicts: list[dict] = []
    feed_id, feed_name = feed_qb
    if feed_id and proj_id and feed_id != proj_id:
        conflicts.append({
            "kind": "projected_starter",
            "text": f"Sources disagree on {team}'s starter: the depth chart (with this week's Out/reserve players skipped) gives "
                    f"{proj_name}; the nflverse schedule feed names {nm(feed_id, feed_name)}.",
            "depth_chart": proj_name, "schedule_feed": nm(feed_id, feed_name), "settled_by": None,
        })
    if last and feed_last and feed_last[0] and feed_last[0] != last["gsis_id"]:
        conflicts.append({
            "kind": "last_starter",
            "text": f"Week {last['week']}: the schedule feed names {nm(feed_last[0], feed_last[1])} as {team}'s starter, but "
                    f"play-by-play shows {nm(last['gsis_id'])} took the first dropback ({last['dropbacks']} dropbacks). Play-by-play is used.",
            "schedule_feed": nm(feed_last[0], feed_last[1]), "play_by_play": nm(last["gsis_id"]), "settled_by": "play_by_play",
        })
    if last:
        prev_row = avail.prev.get(last["gsis_id"])
        if prev_row is not None and int(prev_row.week) == last["week"] and prev_row.report_status in OUT_STATUSES:
            conflicts.append({
                "kind": "report_vs_play_by_play",
                "text": f"Week {last['week']}: the injury report listed {nm(last['gsis_id'])} as {prev_row.report_status}, but "
                        f"play-by-play shows he started ({last['dropbacks']} dropbacks). Play-by-play is used for who played; "
                        f"treat this player's report status with caution.",
                "injury_report": prev_row.report_status, "play_by_play": "started", "settled_by": "play_by_play",
            })

    if not proj_id:
        situation = "unknown"
    elif primary is None:
        situation = "settled"
    elif proj_id == primary and (last is None or last["gsis_id"] == primary):
        situation = "settled"
    elif proj_id == primary:
        situation = "returning"            # the usual starter is back after missing the last game
    elif start_counts.get(proj_id, 0) == 0:
        situation = "first_start"          # has not started a game this season
    elif last and proj_id != last["gsis_id"]:
        situation = "change"               # different starter from last game, not the usual one
    else:
        situation = "backup_continuing"    # same man as last game, but not the season's main starter

    # A main starter back on top of the depth chart after missing the last game, with no
    # report yet for this week, is an expectation, not a confirmed start.
    expectation = None
    if situation == "returning" and proj_status and proj_status["state"] == "no_report_yet":
        expectation = "expected back — no report yet"

    return {
        "projected": {
            "expectation": expectation,
            "gsis_id": proj_id, "name": proj_name, "depth_rank": proj_rank,
            "starts_2026": start_counts.get(proj_id, 0) if proj_id else None,
            "line_2026": stat_line(lines.get(proj_id)) if proj_id else None,
            "epa_per_play_2026": lines.get(proj_id, {}).get("epa_per_play") if proj_id else None,
            "status": proj_status,
            "status_text": describe_status(proj_status) if proj_status else None,
            "status_short": short_status(proj_status) if proj_status else None,
            "basis": "depth chart rank 1" if not skipped else "depth chart, next man up",
        },
        "skipped_above": [
            {"gsis_id": gid, "name": name, "status_text": describe_status(avail.status(gid, team))} for gid, name in skipped
        ],
        "depth_chart": [{"rank": int(r), "gsis_id": gid, "name": name} for r, gid, name in chart[:3]],
        "season_primary": {"gsis_id": primary, "name": nm(primary), "starts": start_counts.get(primary, 0),
                           "line_2026": stat_line(lines.get(primary)),
                           "status_text": describe_status(avail.status(primary, team)) if primary else None,
                           "status_short": short_status(avail.status(primary, team)) if primary else None} if primary else None,
        "last_game": {"week": last["week"], "gsis_id": last["gsis_id"], "name": nm(last["gsis_id"]), "dropbacks": last["dropbacks"]} if last else None,
        "starts_by_qb": [{"gsis_id": k, "name": nm(k), "starts": v} for k, v in sorted(start_counts.items(), key=lambda kv: -kv[1])],
        "situation": situation,
        "conflicts": conflicts,
    }


def build_key_players(team: str, depth: dict, avail: Availability, lines: dict[str, dict]) -> list[dict]:
    """Lead back (depth chart) and the team's top two targets of 2026 so far."""
    out = []
    injuries_out = {gid: "Out" for gid, r in avail.cur.items() if r.report_status in OUT_STATUSES}
    rb = resolve_starter(team, "RB", depth, injuries_out, avail.roster_status)
    if rb:
        pid, name, rank, skipped = rb
        st = avail.status(pid, team)
        out.append({"role": "RB1", "gsis_id": pid, "name": name, "line_2026": stat_line(lines.get(pid)), "status": st,
                    "status_text": describe_status(st), "status_short": short_status(st), "in_for": [n for _, n in skipped]})
    rec = sorted((p for pid, p in lines.items() if p["pos"] in ("WR", "TE") and p.get("team") == team and p.get("targets")),
                 key=lambda p: -p["targets"])
    ids = {id(p): pid for pid, p in lines.items()}
    for p in rec[:2]:
        pid = ids[id(p)]
        st = avail.status(pid, team)
        out.append({"role": p["pos"], "gsis_id": pid, "name": p["name"], "targets_2026": int(p["targets"]),
                    "line_2026": stat_line(p), "status": st, "status_text": describe_status(st),
                    "status_short": short_status(st), "in_for": []})
    return out


# ---------------------------------------------------------------------------
# angles
# ---------------------------------------------------------------------------

def angle(kind: str, score: float, headline: str, detail: list[str], data: dict, short: str | None = None) -> dict:
    """`headline` is the full sentence (expanded card); `headline_short` is what the
    collapsed card shows — the same fact with report text reduced to a label."""
    return {"type": kind, "score": round(clip(score)), "weighted": round(clip(score) * WEIGHTS[kind], 1),
            "headline": headline, "headline_short": short or headline, "detail": detail, "data": data}


def team_stakes_block(t: str, lg: League, sim: dict, cond: dict, prov: dict, standing: dict) -> dict:
    s, c, p = sim["teams"][t], cond[t], prov[t]
    eliminated = p["po_elim"]
    dead = eliminated or s["playoff"] < 0.01
    lev = None if c["playoff_if_win"] is None or c["playoff_if_loss"] is None else c["playoff_if_win"] - c["playoff_if_loss"]
    dlev = None if c["division_if_win"] is None or c["division_if_loss"] is None else c["division_if_win"] - c["division_if_loss"]
    slev = None if c["seed1_if_win"] is None or c["seed1_if_loss"] is None else c["seed1_if_win"] - c["seed1_if_loss"]
    return {
        "record": record_str(lg.rec[t]), "division": lg.div[t], "division_rank": standing["division_rank"],
        "games_back": standing["games_back"], "conference_seed_now": standing["seed_now"],
        "playoff_pct": r1(s["playoff"] * 100), "playoff_display": "eliminated" if eliminated else pct_display(s["playoff"]),
        "division_pct": r1(s["division"] * 100), "division_display": pct_display(s["division"]),
        "seed1_pct": r1(s["seed1"] * 100),
        "playoff_if_win": None if c["playoff_if_win"] is None else r1(c["playoff_if_win"] * 100),
        "playoff_if_loss": None if c["playoff_if_loss"] is None else r1(c["playoff_if_loss"] * 100),
        "playoff_if_win_display": None if c["playoff_if_win"] is None else pct_display(c["playoff_if_win"]),
        "playoff_if_loss_display": None if c["playoff_if_loss"] is None else pct_display(c["playoff_if_loss"]),
        "division_if_win": None if c["division_if_win"] is None else r1(c["division_if_win"] * 100),
        "division_if_loss": None if c["division_if_loss"] is None else r1(c["division_if_loss"] * 100),
        "leverage_playoff": None if lev is None else r1(lev * 100),
        "leverage_division": None if dlev is None else r1(dlev * 100),
        "leverage_seed1": None if slev is None else r1(slev * 100),
        "sims_win": c["sims_win"], "sims_loss": c["sims_loss"],
        "provable": {k: p[k] for k in ("div_clinched", "div_elim", "po_clinched", "po_elim")},
        "this_week": p["this_week"],
        "out_of_race": dead,
        "games_remaining": p["games_remaining"],
    }


def stakes_angle(g, lg: League, blocks: dict[str, dict], draft_order: dict[str, str]) -> dict:
    a, h = g.away_team, g.home_team
    ba, bh = blocks[a], blocks[h]
    detail: list[str] = []

    def lev(b: dict, key: str) -> float:
        return abs(b[key]) if b[key] is not None else 0.0

    week_flags = []
    live_flags = 0      # a formality for a team already under 1% does not raise the stakes
    for t, b in ((a, ba), (h, bh)):
        tw = b["this_week"]
        n_before = len(week_flags)
        if tw.get("clinch_division", {}).get("with_win"):
            week_flags.append(f"{t} clinch the {b['division']} with a win.")
        elif tw.get("clinch_division", {}).get("possible"):
            week_flags.append(f"{t} can clinch the {b['division']} this week (needs a win and other results).")
        elif tw.get("clinch_playoffs", {}).get("with_win"):
            week_flags.append(f"{t} clinch a playoff place with a win.")
        elif tw.get("clinch_playoffs", {}).get("possible"):
            week_flags.append(f"{t} can clinch a playoff place this week (needs other results).")
        if tw.get("eliminated", {}).get("with_loss"):
            week_flags.append(f"{t} are eliminated with a loss.")
        elif tw.get("eliminated", {}).get("possible"):
            week_flags.append(f"{t} can be eliminated this week (a loss plus other results).")
        if len(week_flags) > n_before and not b["out_of_race"]:
            live_flags += 1

    score = 1.2 * (lev(ba, "leverage_playoff") + lev(bh, "leverage_playoff")) \
        + 0.4 * (lev(ba, "leverage_division") + lev(bh, "leverage_division")) \
        + 0.4 * (lev(ba, "leverage_seed1") + lev(bh, "leverage_seed1")) \
        + (15 if live_flags else 0)

    def swing_sentence(t: str, b: dict) -> str | None:
        if b["provable"]["po_elim"]:
            return f"{t} ({b['record']}) are eliminated."
        if b["out_of_race"]:
            return f"{t} ({b['record']}) are under 1% to make the playoffs."
        if b["provable"]["po_clinched"]:
            extra = f" Top seed: {pct_display(b['seed1_pct'] / 100)}." if b["seed1_pct"] >= 5 else ""
            return f"{t} ({b['record']}) have clinched a playoff place." + extra
        if b["playoff_if_win"] is None or b["playoff_if_loss"] is None:
            return f"{t} ({b['record']}): playoffs {b['playoff_display']}."
        return (f"{t} ({b['record']}) playoffs: {b['playoff_if_win_display']} with a win, "
                f"{b['playoff_if_loss_display']} with a loss (now {b['playoff_display']}).")

    both_dead = ba["out_of_race"] and bh["out_of_race"]
    if both_dead:
        def gone(b: dict) -> str:
            return "eliminated" if b["provable"]["po_elim"] else "under 1% to make the playoffs"
        if gone(ba) == gone(bh):
            headline = f"Nothing on it: {a} ({ba['record']}) and {h} ({bh['record']}) are both {gone(ba)}."
        else:
            headline = f"Nothing on it: {a} ({ba['record']}) are {gone(ba)}, {h} ({bh['record']}) {gone(bh)}."
        detail.append(f"Draft order as it stands (record only, ties not broken): {a} {draft_order[a]}, {h} {draft_order[h]}.")
        score = 0
    else:
        # lead with the team whose playoff chances move most
        lead, lb, other, ob = (a, ba, h, bh) if lev(ba, "leverage_playoff") >= lev(bh, "leverage_playoff") else (h, bh, a, ba)
        div_game = lg.div[a] == lg.div[h]
        top2 = div_game and {ba["division_rank"], bh["division_rank"]} == {1, 2}
        if top2:
            first, fb, second, sb = (a, ba, h, bh) if ba["division_rank"] == 1 else (h, bh, a, ba)
            gb = sb["games_back"]
            gap = "level on record" if gb == 0 else f"{gb:g} game{'s' if gb != 1 else ''} clear"
            headline = (f"{fb['division']} first v second: {first} ({fb['record']}) are {gap} of {second} ({sb['record']}). "
                        f"Division title: {first} {fb['division_display']}, {second} {sb['division_display']}.")
            detail.append(swing_sentence(lead, lb))
        elif lev(lb, "leverage_playoff") >= 5:
            headline = swing_sentence(lead, lb)
        elif max(lev(ba, "leverage_division"), lev(bh, "leverage_division")) >= 5:
            t, b = (a, ba) if lev(ba, "leverage_division") >= lev(bh, "leverage_division") else (h, bh)
            headline = (f"{t} ({b['record']}) {b['division']} title: {pct_display(b['division_if_win'] / 100)} with a win, "
                        f"{pct_display(b['division_if_loss'] / 100)} with a loss.")
        elif max(lev(ba, "leverage_seed1"), lev(bh, "leverage_seed1")) >= 5:
            t, b = (a, ba) if lev(ba, "leverage_seed1") >= lev(bh, "leverage_seed1") else (h, bh)
            headline = f"{t} ({b['record']}) are playing for the top seed: now {pct_display(b['seed1_pct'] / 100)}."
        else:
            headline = f"Little riding on it: {swing_sentence(a, ba)} {swing_sentence(h, bh)}"
        o = swing_sentence(other, ob)
        if o and o not in headline:
            detail.append(o)
        if div_game and not top2:
            detail.append(f"Division game ({ba['division']}).")
    for f in week_flags:
        detail.append(f)
    return angle("stakes", score, headline, [d for d in detail if d],
                 {"teams": {a: ba, h: bh}, "both_out_of_race": both_dead, "division_game": lg.div[a] == lg.div[h],
                  "this_week_flags": week_flags})


QB_SITUATION_SCORE = {"first_start": 95, "change": 90, "returning": 85, "backup_continuing": 55, "settled": 0, "unknown": 40}
# News about a team that is out of the race counts for half (both the QB and the form angle).
OUT_OF_RACE_FACTOR = 0.5


def qb_angle(g, qbs: dict[str, dict], keys: dict[str, list[dict]], dead: set[str]) -> dict:
    a, h = g.away_team, g.home_team
    notes: list[tuple[float, str, str]] = []      # (score, full sentence, collapsed-card version)
    for t in (a, h):
        n_start = len(notes)
        q = qbs[t]
        p, sit, prim, last = q["projected"], q["situation"], q["season_primary"], q["last_game"]
        base = QB_SITUATION_SCORE[sit]
        name = p["name"] or "unknown"
        starts = p["starts_2026"]
        st = p["status"] or {}
        n_starts = f"{starts} start{'s' if starts != 1 else ''}"
        if sit == "first_start":
            why = f" {prim['name']} ({prim['starts']} starts): {prim['status_text']}." if prim else ""
            why_s = f" {prim['name']}: {prim['status_short']}." if prim else ""
            notes.append((base, f"{t}: {name} is in line for his first start of 2026.{why}",
                          f"{t}: {name} in line for his first start of 2026.{why_s}"))
        elif sit == "change":
            other = prim and prim["gsis_id"] not in (p["gsis_id"], last["gsis_id"])
            notes.append((base, f"{t}: {name} ({n_starts}) is projected to start; {last['name']} started week {last['week']}."
                                + (f" Usual starter {prim['name']}: {prim['status_text']}." if other else ""),
                          f"{t}: {name} ({n_starts}) projected to start; {last['name']} started wk {last['week']}."
                          + (f" {prim['name']}: {prim['status_short']}." if other else "")))
        elif sit == "returning":
            lr = st.get("last_report")
            why = f" (week {lr['week']} report: {lr['report_status'] or 'no game designation'}{', ' + str(lr['injury']).lower() if lr['injury'] else ''})" if lr else ""
            if p["expectation"]:
                notes.append((base, f"{t}: {name} ({n_starts}) expected back — no week {g.week} report yet. He is back on top of the "
                                    f"depth chart after missing week {last['week']}{why}; {last['name']} started that game.",
                              f"{t}: {name} expected back — no report yet ({p['status_short']})."))
            else:
                notes.append((base, f"{t}: {name} ({n_starts}) is back on top of the depth chart ({p['status_text']}); "
                                    f"{last['name']} started week {last['week']}.",
                              f"{t}: {name} back on top of the depth chart ({p['status_short']})."))
        elif sit == "backup_continuing":
            # old news after a few starts
            base = base if starts <= 2 else 30
            notes.append((base, f"{t}: {name} is projected to start again ({n_starts} this season). "
                                f"{prim['name']} ({prim['starts']} starts): {prim['status_text']}.",
                          f"{t}: {name} projected again ({n_starts}). {prim['name']}: {prim['status_short']}."))
        elif sit == "unknown":
            notes.append((base, f"{t}: no quarterback on the current depth chart.", f"{t}: no quarterback on the depth chart."))
        # availability of the projected starter
        rs = st.get("report_status")
        if rs in ("Questionable", "Doubtful"):
            notes.append(({"Doubtful": 75, "Questionable": 55}[rs], f"{t}: {name} is {rs} ({p['status_text']}).",
                          f"{t}: {name} — {p['status_short']}."))
        elif st.get("state") == "listed" and st.get("practice_status") and "Did Not" in st["practice_status"]:
            notes.append((45, f"{t}: {name} did not practise ({p['status_text']}).", f"{t}: {name} — {p['status_short']}."))
        elif sit != "returning" and st.get("state") == "no_report_yet" and st.get("last_report") and st["last_report"]["report_status"] in ("Out", "Doubtful", "Questionable"):
            lr = st["last_report"]
            notes.append((50, f"{t}: {name} was {lr['report_status']} on the week {lr['week']} report; no week {g.week} report yet.",
                          f"{t}: {name} — {p['status_short']}; no wk {g.week} report yet."))
        for c in q["conflicts"]:
            short = (f"{t} QB: sources disagree ({c['depth_chart']} v {c['schedule_feed']})." if c["kind"] == "projected_starter"
                     else f"{t} QB, last game: settled against play-by-play.")
            notes.append((35 if c["settled_by"] else 55, c["text"], short))
        for kp in keys[t]:
            ks = kp["status"]
            if ks["state"] == "reserve" or ks.get("report_status") in ("Out", "Doubtful"):
                notes.append((25, f"{t}: {kp['name']} ({kp['role']}, {kp['line_2026'] or 'no 2026 line'}) — {kp['status_text']}.",
                              f"{t}: {kp['name']} ({kp['role']}) — {kp['status_short']}."))
            elif ks.get("report_status") == "Questionable":
                notes.append((12, f"{t}: {kp['name']} ({kp['role']}) is Questionable.", f"{t}: {kp['name']} ({kp['role']}) — {kp['status_short']}."))
        if t in dead:
            notes[n_start:] = [(sc * OUT_OF_RACE_FACTOR, full, short) for sc, full, short in notes[n_start:]]
    notes.sort(key=lambda n: -n[0])
    if not notes:
        top = 0.0
        pa, ph = qbs[a]["projected"], qbs[h]["projected"]
        headline = short = f"Both regular starters projected: {pa['name']} ({a}) and {ph['name']} ({h})."
        detail = []
    else:
        top = notes[0][0] + sum(min(n[0], 40) * 0.25 for n in notes[1:3])
        headline, short = notes[0][1], notes[0][2]
        detail = [n[1] for n in notes[1:]]
    waiting = [t for t in (a, h) if (qbs[t]["projected"]["status"] or {}).get("state") == "no_report_yet"]
    if waiting:
        who = "either team" if len(waiting) == 2 else waiting[0]
        detail.append(f"No week {g.week} injury report posted yet for {who} — availability is from the depth chart and roster status only.")
    return angle("qb", top, headline, detail, {"qb": {a: qbs[a], h: qbs[h]}, "key_players": {a: keys[a], h: keys[h]}}, short)


def form_angle(g, lg: League, form: dict[str, dict], dead: set[str]) -> dict:
    a, h = g.away_team, g.home_team
    notes: list[tuple[float, str, str]] = []
    flagged = []
    for t in (a, h):
        n_start = len(notes)
        for u in UNITS:
            f = form[t].get(u)
            if not f or f["z"] is None:
                continue
            if f["trend"] in ("up", "down"):
                wk = f["last"]["weeks"]
                verb = "improving" if f["trend"] == "up" else "slipping"
                allowed = " allowed" if u.endswith("_def") else ""
                notes.append((clip((abs(f["z"]) - 1) * 40, 0, 90),
                              f"{t} {UNIT_LABEL[u]} {verb}: {f['last']['epa']:+.3f} EPA/play{allowed} over the last {f['last']['games']} "
                              f"(weeks {wk[0]}-{wk[-1]}, {f['last']['plays']} plays) against {f['prior']['epa']:+.3f} in the {f['prior']['games']} before.",
                              f"{t} {UNIT_LABEL[u]} {verb} over the last {f['last']['games']}: {f['last']['epa']:+.2f} EPA/play{allowed}, from {f['prior']['epa']:+.2f}."))
                flagged.append({"team": t, "unit": u, "trend": f["trend"], "z": f["z"], "delta": f["delta"]})
        s = lg.streak(t)
        if s and s["length"] >= STREAK_MIN and s["kind"] in ("W", "L"):
            txt = f"{t} have {'won' if s['kind'] == 'W' else 'lost'} {s['length']} in a row."
            notes.append((30 + 10 * (s["length"] - STREAK_MIN), txt, txt))
        if t in dead:
            notes[n_start:] = [(sc * OUT_OF_RACE_FACTOR, tx, sh) for sc, tx, sh in notes[n_start:]]
    notes.sort(key=lambda n: -n[0])
    if notes:
        score = notes[0][0] + sum(n[0] * 0.3 for n in notes[1:3])
        headline, short, detail = notes[0][1], notes[0][2], [n[1] for n in notes[1:]]
    else:
        score, detail = 0.0, []
        headline = short = "No unit on either side has moved clearly off its season level over the last four games."
    summary = {}
    for t in (a, h):
        last4 = lg.results[t][-FORM_WINDOW:]
        summary[t] = {
            "last4": "".join(r["result"] for r in last4),
            "last4_points_diff": sum(r["pf"] - r["pa"] for r in last4),
            "streak": lg.streak(t),
            "units": {u: {k: form[t][u][k] for k in ("season", "last", "prior", "delta", "z", "trend")} for u in UNITS if u in form[t]},
        }
    return angle("form", score, headline, detail, {"teams": summary, "flagged": flagged,
                                                  "rule": f"last {FORM_WINDOW} games v the games before, flagged at |z| >= {FORM_Z}"}, short)


def matchup_angle(g, ratings: dict, league_means: dict[str, float]) -> dict:
    a, h = g.away_team, g.home_team
    rows = []
    for off, dfn in ((a, h), (h, a)):
        for kind in ("pass", "run"):
            o = ratings["teams"][off][f"{kind}_off"]
            d = ratings["teams"][dfn][f"{kind}_def"]
            # expected EPA/play of this offence against this defence, relative to a league-average pairing
            edge = (o["epa"] - league_means[f"{kind}_off"]) + (d["epa_allowed"] - league_means[f"{kind}_def"])
            rows.append({"kind": kind, "off_team": off, "def_team": dfn, "off_epa": o["epa"], "off_rank": o["rank"],
                         "def_epa_allowed": d["epa_allowed"], "def_rank": d["rank"], "edge_epa": r3(edge)})
    top = max(rows, key=lambda r: abs(r["edge_epa"]))
    who = "offence" if top["edge_epa"] > 0 else "defence"
    headline = (f"{top['off_team']} {top['kind']} offence ({ordinal(top['off_rank'])}, {top['off_epa']:+.3f} EPA/play) v "
                f"{top['def_team']} {top['kind']} defence ({ordinal(top['def_rank'])}, {top['def_epa_allowed']:+.3f} allowed): "
                f"the biggest gap in this game, in the {who}'s favour.")
    detail = [f"{r['off_team']} {r['kind']} O {ordinal(r['off_rank'])} v {r['def_team']} {r['kind']} D {ordinal(r['def_rank'])}: "
              f"{r['edge_epa']:+.3f} EPA/play v an average pairing." for r in rows if r is not top]
    short = (f"{top['off_team']} {top['kind']} offence ({ordinal(top['off_rank'])}) v {top['def_team']} {top['kind']} defence "
             f"({ordinal(top['def_rank'])}): the biggest gap here, favouring the {who}.")
    return angle("matchup", abs(top["edge_epa"]) / 0.25 * 100, headline, detail, {"units": rows, "top": top}, short)


def divergence_angle(g, nets: dict, odds: dict | None, qb_changed: list[tuple[str, str]]) -> dict:
    """Model margin v market spread, in points. Scored on (1) the two picking
    different winners and (2) a gap beyond how they usually differ
    (DIVERGENCE_BASELINE); capped when a quarterback change explains it."""
    a, h = g.away_team, g.home_team
    m = model_margin(nets, h, a)
    model_fav = h if m > 0 else a
    data = {"model_margin_home": r1(m), "model_favourite": model_fav, "model_by": half(abs(m)),
            "model_home_win_prob": round(win_prob(m), 3), "market_spread_home": None, "market_favourite": None,
            "market_by": None, "market_total": None, "gap_pts": None, "disagree_on_winner": None,
            "kind": "no_line", "beyond_usual_pts": None, "capped_for_qb": [], "baseline": DIVERGENCE_BASELINE}
    model_txt = "Model: pick 'em" if half(abs(m)) == 0 else f"Model: {model_fav} by {fmt_pts(m)}"
    if not odds:
        return angle("divergence", 0, f"{model_txt}. No market line posted.", [], data)
    spread_home = 0.0 if odds["favorite"] is None else (odds["spread"] if odds["favorite"] == h else -odds["spread"])
    gap = m - spread_home
    market_txt = f"market: {odds['favorite']} by {odds['spread']:g}" if odds["favorite"] else "market: pick 'em"
    # a model margin under half a point is a pick 'em, not a pick against the market
    disagree = odds["favorite"] is not None and abs(m) >= 0.5 and (m > 0) != (spread_home > 0)
    detail = []
    if disagree:
        kind, beyond = "different_winner", abs(gap)
        score = 40 + 7.5 * abs(gap)
        tail = f"they pick different winners ({fmt_pts(gap)} pts apart)"
        detail.append(f"In 2016-2025 the two picked different winners in {DIVERGENCE_BASELINE['different_winner_rate']:.0%} of games; "
                      f"the model's pick won {DIVERGENCE_BASELINE['model_pick_wins_when_different']:.0%} of those.")
    elif abs(m) < abs(spread_home):
        kind = "model_closer"
        beyond = max(0.0, abs(gap) - DIVERGENCE_BASELINE["closer_p80"])
        score = beyond / 6 * 60
        if beyond > 0:
            tail = (f"the model has it {fmt_pts(gap)} pts closer, more than its usual gap "
                    f"(it is within {DIVERGENCE_BASELINE['closer_p80']:g} four times in five)")
        else:
            tail = "the model has it closer, as it does in over half of all games — nothing unusual"
    else:
        kind, beyond = "model_bigger", abs(gap)
        score = abs(gap) / 8 * 80
        tail = "no real difference" if abs(gap) < 1 else f"unusually, the model makes {model_fav} the bigger favourite, by {fmt_pts(gap)} pts"
    if qb_changed:
        if score > QB_BLIND_CAP:
            score = QB_BLIND_CAP
        who = " and ".join(f"{t} ({name})" for t, name in qb_changed)
        detail.insert(0, f"Read this gap as the model's blind spot, not a call: {who} "
                         f"{'is' if len(qb_changed) == 1 else 'are'} not the season's main starter, and the model cannot see quarterback changes.")
    data.update({"market_spread_home": spread_home, "market_favourite": odds["favorite"], "market_by": odds["spread"],
                 "market_total": odds["total"], "gap_pts": r1(gap), "disagree_on_winner": disagree, "kind": kind,
                 "beyond_usual_pts": r1(beyond), "capped_for_qb": [t for t, _ in qb_changed]})
    return angle("divergence", score, f"{model_txt}; {market_txt} — {tail}.", detail, data)


# ---------------------------------------------------------------------------
# assembly
# ---------------------------------------------------------------------------

def current_standings(lg: League, sim: dict) -> tuple[dict[str, dict], dict[str, list[dict]]]:
    """Per-team standing facts and each conference's current order."""
    with np.errstate(invalid="ignore", divide="ignore"):
        wp = np.where(lg.gp > 0, lg.w / lg.gp, 0.0)
        dp = np.where(lg.dgp > 0, lg.dw / lg.dgp, 0.0)
        cp = np.where(lg.cgp > 0, lg.cw / lg.cgp, 0.0)
    rnd = np.zeros(len(lg.teams))   # no coin flips in the current table: remaining ties stay in name order

    def h2h_pair(a: int, b: int) -> float:
        return lg.h2h[a][b] - lg.h2h[b][a]

    standing: dict[str, dict] = {}
    picture: dict[str, list[dict]] = {}
    for c in sorted(set(lg.conf.values())):
        conf_teams = [lg.ix[t] for t in lg.teams if lg.conf[t] == c]
        groups = []
        for d in sorted({lg.div[t] for t in lg.teams if lg.conf[t] == c}):
            grp = order_teams([lg.ix[t] for t in lg.teams if lg.div[t] == d], wp, dp, cp, h2h_pair, rnd, True)
            groups.append(grp)
            lead = grp[0]
            for rank, i in enumerate(grp, 1):
                gb = ((lg.w[lead] - lg.w[i]) + ((lg.gp[i] - lg.w[i]) - (lg.gp[lead] - lg.w[lead]))) / 2
                standing[lg.teams[i]] = {"division_rank": rank, "games_back": float(gb)}
        seeds, _, rest = seed_conference(conf_teams, groups, wp, dp, cp, h2h_pair, rnd)
        order = seeds[:4] + rest
        rows = []
        for pos, i in enumerate(order, 1):
            t = lg.teams[i]
            standing[t]["seed_now"] = pos
            rows.append({"team": t, "position": pos, "in_playoff_position": pos <= 7, "division_leader": pos <= 4,
                         "record": record_str(lg.rec[t]), "division": lg.div[t],
                         "playoff_pct": r1(sim["teams"][t]["playoff"] * 100), "division_pct": r1(sim["teams"][t]["division"] * 100),
                         "seed1_pct": r1(sim["teams"][t]["seed1"] * 100), "exp_wins": r1(sim["teams"][t]["exp_wins"])})
        picture[c] = rows
    return standing, picture


def draft_order_now(lg: League) -> dict[str, str]:
    """Reverse standings by win percentage only; teams level on record share a range."""
    wp = {t: (lg.w[lg.ix[t]] / lg.gp[lg.ix[t]] if lg.gp[lg.ix[t]] else 0.0) for t in lg.teams}
    order = sorted(lg.teams, key=lambda t: wp[t])
    out = {}
    for t in lg.teams:
        better = sum(1 for u in order if wp[u] < wp[t] - 1e-9)
        same = sum(1 for u in order if abs(wp[u] - wp[t]) <= 1e-9)
        out[t] = ordinal(better + 1) if same == 1 else f"{ordinal(better + 1)}-{ordinal(better + same)}"
    return out


def remaining_schedule(lg: League, sched: pd.DataFrame, nets: dict) -> dict[str, dict]:
    mean_pts = float(np.mean([v["neutral_pts"] for v in nets.values()]))
    out = {}
    for t in lg.teams:
        rem = sched[~sched.played & ((sched.home_team == t) | (sched.away_team == t))]
        opps = [{"week": int(r.week), "opp": r.away_team if r.home_team == t else r.home_team, "home": r.home_team == t} for r in rem.itertuples(index=False)]
        strength = float(np.mean([nets[o["opp"]]["neutral_pts"] - mean_pts for o in opps])) if opps else None
        out[t] = {"opponents": opps, "avg_opp_rating_pts": None if strength is None else r1(strength)}
    ranked = sorted((t for t in out if out[t]["avg_opp_rating_pts"] is not None), key=lambda t: -out[t]["avg_opp_rating_pts"])
    for i, t in enumerate(ranked, 1):
        out[t]["difficulty_rank"] = i   # 1 = hardest remaining schedule
    return out


def build() -> dict:
    week = current_week()
    sched = load_schedule()
    teams = sorted(set(sched.home_team) | set(sched.away_team))
    conf, div = load_divisions(teams)
    lg = League(sched, conf, div)

    ratings = read_json(DATA_DIR / "matchups" / "unit_ratings.json")
    odds_doc = read_json(DATA_DIR / "matchups" / "odds_2026.json")
    boards = read_json(DATA_DIR / "leaderboards" / "season" / f"{SEASON}.json")["boards"]
    odds_by_id = {g["game_id"]: g.get("odds") for g in odds_doc["weeks"].get(str(week), [])}
    nets = team_nets(ratings)
    league_means = {
        "pass_off": float(np.mean([u["pass_off"]["epa"] for u in ratings["teams"].values()])),
        "run_off": float(np.mean([u["run_off"]["epa"] for u in ratings["teams"].values()])),
        "pass_def": float(np.mean([u["pass_def"]["epa_allowed"] for u in ratings["teams"].values()])),
        "run_def": float(np.mean([u["run_def"]["epa_allowed"] for u in ratings["teams"].values()])),
    }

    print(f"Week {week}: simulating the rest of the season ({N_SIMS:,} runs)...")
    sim = simulate(lg, sched, nets, week)
    prov = provable_status(lg, sched, week)
    standing, picture = current_standings(lg, sim)
    draft = draft_order_now(lg)
    rem_sched = remaining_schedule(lg, sched, nets)

    print("Play-by-play: form and quarterback starts...")
    pbp = load_pbp()
    form = build_form(pbp, lg)
    starts = qb_starts_from_pbp(pbp)
    pbp_weeks = sorted(int(w) for w in pbp.week.unique())

    print("Depth charts, injury reports, roster status...")
    depth, depth_dt = load_depth_chart()
    reports = load_injury_reports()
    roster_status, roster_team, roster_week = load_roster_status()
    avail = Availability(week, reports, roster_status, roster_team, roster_week)
    players = fetch_players()
    names = dict(zip(players["gsis_id"], players["display_name"]))
    lines = player_lines(boards)

    slate = sched[sched.week == week]
    prev_feed: dict[str, tuple] = {}
    for g in sched[sched.played].itertuples(index=False):
        prev_feed[g.home_team] = (g.home_qb_id if isinstance(g.home_qb_id, str) else None, g.home_qb_name if isinstance(g.home_qb_name, str) else None, int(g.week))
        prev_feed[g.away_team] = (g.away_qb_id if isinstance(g.away_qb_id, str) else None, g.away_qb_name if isinstance(g.away_qb_name, str) else None, int(g.week))

    games = []
    for g in slate.itertuples(index=False):
        a, h = g.away_team, g.home_team
        cond = sim["conditional"].get(g.game_id)
        if cond is None:      # already played: no ex ante story to write
            continue
        qbs, keys = {}, {}
        for t, fid, fname in ((a, g.away_qb_id, g.away_qb_name), (h, g.home_qb_id, g.home_qb_name)):
            last = starts.get(t, [])[-1] if starts.get(t) else None
            pf = prev_feed.get(t)
            feed_last = (pf[0], pf[1]) if pf and last and pf[2] == last["week"] else None
            qbs[t] = build_team_qb(t, week, depth, avail, starts, names, lines,
                                   (fid if isinstance(fid, str) else None, fname if isinstance(fname, str) else None), feed_last)
            keys[t] = build_key_players(t, depth, avail, lines)
        blocks = {t: team_stakes_block(t, lg, sim, cond, prov, standing[t]) for t in (a, h)}
        for t in (a, h):
            blocks[t]["remaining"] = rem_sched[t]
            blocks[t]["division_record"] = record_str(lg.div_rec[t])
            blocks[t]["conference_record"] = record_str(lg.conf_rec[t])
        dead_teams = {t for t in (a, h) if blocks[t]["out_of_race"]}
        ang_q = qb_angle(g, qbs, keys, dead_teams)
        angles = [
            stakes_angle(g, lg, blocks, draft),
            ang_q,
            form_angle(g, lg, form, dead_teams),
            matchup_angle(g, ratings, league_means),
            divergence_angle(g, nets, odds_by_id.get(g.game_id),
                             [(t, qbs[t]["projected"]["name"]) for t in (a, h) if qbs[t]["situation"] in QB_CHANGED_SITUATIONS]),
        ]
        angles.sort(key=lambda x: (-x["weighted"], ANGLE_ORDER.index(x["type"])))
        priority = round(sum(x["weighted"] for x in angles), 1)
        dead = next(x for x in angles if x["type"] == "stakes")["data"]["both_out_of_race"]
        live = [x for x in angles if x["score"] > 0]
        if dead:
            # Amendment (c): say plainly there is nothing on it; other angles follow, never invented.
            stakes = next(x for x in angles if x["type"] == "stakes")
            angles = [stakes] + [x for x in angles if x is not stakes]
            lead_a, sub_a = stakes, (live[0] if live else None)
        else:
            lead_a = angles[0]
            sub_a = angles[1] if len(angles) > 1 and angles[1]["score"] > 0 else None
        headline, subline = lead_a["headline"], (sub_a["headline"] if sub_a else None)
        games.append({
            "game_id": g.game_id, "away": a, "home": h,
            "kickoff": {"date": g.gameday, "weekday": g.weekday, "time_et": g.gametime},
            "rest_days": {a: None if pd.isna(g.away_rest) else int(g.away_rest), h: None if pd.isna(g.home_rest) else int(g.home_rest)},
            "priority": priority, "tier": None, "nothing_on_it": dead,
            "headline": headline, "subline": subline,
            "headline_short": lead_a["headline_short"], "subline_short": sub_a["headline_short"] if sub_a else None,
            "subline_type": sub_a["type"] if sub_a else None,
            "angles": angles,
        })

    by_priority = sorted(games, key=lambda x: -x["priority"])

    def stakes_score(gm: dict) -> int:
        return next(x["score"] for x in gm["angles"] if x["type"] == "stakes")

    leads = [gm for gm in by_priority if not gm["nothing_on_it"] and stakes_score(gm) >= LEAD_STAKES_MIN][:LEAD_COUNT]
    others = [gm for gm in by_priority if gm not in leads]
    standards = [gm for gm in others if not gm["nothing_on_it"]][:STANDARD_COUNT]
    for gm in games:
        gm["tier"] = "lead" if gm in leads else "standard" if gm in standards else "brief"
    # display order: tier first, priority within the tier
    tier_pos = {"lead": 0, "standard": 1, "brief": 2}
    ranked = sorted(games, key=lambda x: (tier_pos[x["tier"]], -x["priority"]))
    for i, gm in enumerate(ranked):
        gm["priority_rank"] = i + 1

    def best(kind: str):
        cands = [(next(x for x in gm["angles"] if x["type"] == kind), gm) for gm in ranked]
        cands = [c for c in cands if c[0]["score"] > 0]
        return max(cands, key=lambda c: c[0]["score"]) if cands else None

    slate_lines = []
    for label, kind in (("Biggest stakes", "stakes"), ("Quarterback watch", "qb"), ("Form", "form"), ("Model v market", "divergence")):
        b = best(kind)
        if b:
            slate_lines.append({"label": label, "game_id": b[1]["game_id"], "game": f"{b[1]['away']} @ {b[1]['home']}", "text": b[0]["headline_short"]})
    dead_games = [f"{gm['away']} @ {gm['home']}" for gm in ranked if gm["nothing_on_it"]]
    if dead_games:
        slate_lines.append({"label": "Nothing on it", "game_id": None, "game": None, "text": ", ".join(dead_games)})

    last_final = sched[sched.played]
    wk_played = sched[sched.week == int(last_final.week.max())]
    odds_lined = sum(1 for v in odds_by_id.values() if v)
    doc = {
        "schema_version": STORIES_SCHEMA_VERSION,
        "season": SEASON,
        "week": week,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "freshness": {
            "results": {"through_week": int(last_final.week.max()), "last_game_date": str(last_final.gameday.max()),
                        "week_complete": bool(wk_played.played.all()), "games_final": int(len(last_final))},
            "play_by_play": {"through_week": pbp_weeks[-1] if pbp_weeks else None,
                             "games_in_latest_week": int(pbp[pbp.week == pbp_weeks[-1]].game_id.nunique()) if pbp_weeks else 0},
            "ratings": {"basis": ratings["season_basis"], "games_2026_range": [min(ratings["blend"]["games_2026"].values()), max(ratings["blend"]["games_2026"].values())] if ratings.get("blend") else None},
            "odds": {"pulled_at": odds_doc.get("generated_at"), "book": odds_doc.get("book"), "games_lined": odds_lined, "games": len(slate)},
            "injury_report": {"week_wanted": week, "latest_week_in_feed": avail.latest_report_week,
                              "teams_reporting_this_week": avail.teams_reporting,
                              "state": "none_posted" if not avail.teams_reporting else "partial" if len(avail.teams_reporting) < len(set(slate.home_team) | set(slate.away_team)) else "posted",
                              "note": "The feed carries no timestamp; a report is identified by its week only."},
            "depth_chart": {"as_of": depth_dt},
            "roster_status": {"latest_week_stamp": roster_week},
        },
        "method": {
            "points_calibration": POINTS_CAL,
            "simulation": {"runs": N_SIMS, "seed": SEASON * 100 + week,
                           "tiebreaks": "record, then head-to-head (two-team ties only), division record (within a division), conference record, coin flip. "
                                        "Common games, strength of victory/schedule and points are not applied.",
                           "blind_spots": "Team ratings are unit-level and season-long: no quarterback changes, injuries or rest."},
            "provable_status": "Clinched/eliminated only where it holds without tiebreakers; official scenarios are not computed.",
            "form": {"window": FORM_WINDOW, "min_prior_games": FORM_MIN_PRIOR_GAMES, "flag_z": FORM_Z,
                     "note": "Not opponent-adjusted. About 6 of 128 units would flag by chance in a given week."},
            "weights": WEIGHTS, "tiers": {"lead": LEAD_COUNT, "lead_stakes_min": LEAD_STAKES_MIN, "standard": STANDARD_COUNT},
            "divergence": {"baseline": DIVERGENCE_BASELINE, "qb_blind_cap": QB_BLIND_CAP,
                           "note": "Scored on different winners and on a gap beyond the usual; capped when a projected "
                                   "starter is not the season's main starter."},
            "out_of_race_factor": OUT_OF_RACE_FACTOR,
        },
        "slate": {"lines": slate_lines, "playoff_picture": picture},
        "games": ranked,
    }
    return doc


# ---------------------------------------------------------------------------
# readable report (Gate 1)
# ---------------------------------------------------------------------------

def print_report(doc: dict) -> None:
    f = doc["freshness"]
    print(f"\n===== WEEK {doc['week']} STORIES — generated {doc['generated_at']} =====")
    print(f"results through week {f['results']['through_week']} ({f['results']['last_game_date']}, complete={f['results']['week_complete']}) | "
          f"pbp through week {f['play_by_play']['through_week']} ({f['play_by_play']['games_in_latest_week']} games) | ratings {f['ratings']['basis']} "
          f"games {f['ratings']['games_2026_range']} | odds {f['odds']['pulled_at']} ({f['odds']['games_lined']}/{f['odds']['games']}) | "
          f"injury report: {f['injury_report']['state']} (latest week in feed {f['injury_report']['latest_week_in_feed']}) | depth chart {f['depth_chart']['as_of']}")
    print("\n-- slate --")
    for ln in doc["slate"]["lines"]:
        print(f"  {ln['label'].upper():18s} {(ln['game'] or ''):12s} {ln['text']}")
    for c, rows in doc["slate"]["playoff_picture"].items():
        print(f"\n-- {c} (current order; playoff % / division % / exp wins) --")
        for r in rows:
            mark = "*" if r["division_leader"] else " " if r["in_playoff_position"] else "-"
            print(f"  {r['position']:2d}{mark} {r['team']:3s} {r['record']:7s} {pct_display(r['playoff_pct'] / 100):>5s}  div {pct_display(r['division_pct'] / 100):>5s}  {r['exp_wins']:4.1f}w")
    print("\n-- games, in story order --")
    for gm in doc["games"]:
        k = gm["kickoff"]
        print(f"\n#{gm['priority_rank']} [{gm['tier'].upper()}] {gm['away']} @ {gm['home']}  {k['weekday']} {k['date']} {k['time_et']} ET  priority {gm['priority']}")
        print(f"   HEADLINE: {gm['headline_short']}")
        if gm["subline_short"]:
            print(f"   SUBLINE : {gm['subline_short']}")
        for x in gm["angles"]:
            print(f"   - {x['type']:10s} score {x['score']:3d} (weighted {x['weighted']:4.1f})  {x['headline']}")
            for d in x["detail"]:
                print(f"         · {d}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--print", action="store_true", help="print a readable report of the slate")
    args = ap.parse_args()
    doc = build()
    out = DATA_DIR / "matchups" / f"stories_{SEASON}.json"
    write_json(out, doc)
    print(f"  wrote {out.name} ({len(doc['games'])} games)")
    if args.print:
        print_report(doc)


if __name__ == "__main__":
    main()
