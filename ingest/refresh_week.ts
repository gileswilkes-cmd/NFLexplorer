// Weekly refresh + frozen prediction snapshot for /matchups
// (docs/MATCHUPS_REFRESH.md). Manual script, not automation.
//
// Usage (from repo root):
//   npm run refresh:week
//
// Does, in order:
//   1. git pull
//   2. re-pull the 2026 schedule (nflverse GitHub mirror) -> schedule_2026.json (scores fill in
//      for played games)
//   3. re-pull the-odds-api -> odds_2026.json
//   4. re-pull import_depth_charts(2026) + import_injuries(2026) -> rebuild
//      public/data/matchups/team_players.json (docs/MATCHUPS_INJURIES.md) —
//      current-week QB/RB starters (with injury override) and injury-status
//      flags on every spotlight player. Player-agnostic; never touches the
//      model forecast below.
//   5. re-run `ingest/build.py --leaderboards-2026` -> rebuild
//      public/data/leaderboards/season/2026.json's TEAM + QB/RB/WR/TE boards
//      season-to-date (docs/DATA_SCHEMA.md). Independent of steps 2-4 (pulls
//      its own fresh PBP), grouped here as another weekly input. Reuses the
//      exact same command and historical board functions a one-off manual
//      rebuild already used — see build_team_leaderboards_2026() /
//      build_player_leaderboards_2026() in ingest/build.py. Never touches
//      career.json, records.json, or any 2015-2025 season file.
//   5b. run ingest/build_stories.py -> public/data/matchups/stories_2026.json:
//      per game, the five ranked story angles (stakes, quarterback/injuries,
//      form, matchup, model vs market) with the standings, playoff simulation
//      and freshness stamps behind them. Reads everything steps 2-5 wrote.
//   6. write/refresh public/data/predictions/week_{N}.json for the current
//      "upcoming" week (defaultWeek(), the same rule /matchups itself uses)
//   7. print a summary of what changed and stop — nothing is committed here.
//
// The freeze rule (non-negotiable, see docs/MATCHUPS_REFRESH.md Part 2): a
// game's forecast is only ever (re)computed while it hasn't kicked off yet
// ("kicked off" = schedule_2026.json shows a score for it — this fixture
// data doesn't advance with the wall clock, so score presence is the only
// reliable signal, not the game's calendar date). Once a game has a score,
// whatever is already on file for it is carried over untouched; a played
// game with no prior snapshot is written once as `captured: false` and is
// never reconstructed later.
//
// `slate_strip` (the week's 4 divergence-sort superlatives) mirrors this at
// the WEEK level, anchored to the FIRST kickoff of the week rather than the
// last: freely recomputed while no game has kicked off, then locked at
// whatever the run that first observes a score computed. A version anchored
// to the last kickoff would blend in games that had already played, which
// isn't an ex ante claim and can't be graded as one.

import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import {
  computeGameTags,
  computeModelForecast,
  computeSlateStrip,
  computeUnitMatchups,
  computeVerdict,
  computeWeekDivergence,
  defaultWeek,
  type DivergenceTier,
  type GameTag,
  type GameWithDivergence,
  type ModelLean,
  type ScheduleDoc,
  type SlateStrip,
  type UnitRatingsDoc,
} from "@/lib/matchups";
import { oddsForGame, type OddsDoc } from "@/lib/odds";
import { gradeSnapshots, type SnapshotLite, type TrackRecordDoc } from "@/lib/trackRecord";

const REPO_ROOT = path.resolve(__dirname, "..");
const SCHEMA_VERSION = 1; // meta.json — shape unchanged, stays at 1
// predictions/week_{N}.json only — bumped because `divergence` and
// `slate_strip` are new required-shape additions to what a "captured" game
// means; a look-back reader needs to tell a pre-divergence snapshot (no
// `divergence` key, nothing to grade) from a divergence-era one by version,
// not by probing for key presence.
// 3: each game captured from now on also freezes its `stories` entry
// (ingest/build_stories.py), and the file carries `stories_method`. Fields
// that existed at 2 are unchanged, so grading of model/market/divergence is
// continuous across the bump.
const PREDICTIONS_SCHEMA_VERSION = 3;
const SEASON = 2026;

const SCHEDULE_PATH = path.join(REPO_ROOT, "public/data/matchups/schedule_2026.json");
const ODDS_PATH = path.join(REPO_ROOT, "public/data/matchups/odds_2026.json");
const RATINGS_PATH = path.join(REPO_ROOT, "public/data/matchups/unit_ratings.json");
const PREDICTIONS_DIR = path.join(REPO_ROOT, "public/data/predictions");
const PREDICTIONS_META_PATH = path.join(PREDICTIONS_DIR, "meta.json");
const LEADERBOARDS_2026_PATH = path.join(REPO_ROOT, "public/data/leaderboards/season/2026.json");
const STORIES_PATH = path.join(REPO_ROOT, "public/data/matchups/stories_2026.json");
const TRACK_RECORD_PATH = path.join(PREDICTIONS_DIR, "track_record.json");

function run(cmd: string, args: string[], label: string): void {
  console.log(`\n> ${label}`);
  execFileSync(cmd, args, { cwd: REPO_ROOT, stdio: "inherit" });
}

function pythonExe(): string {
  const venvPy = process.platform === "win32"
    ? path.join(REPO_ROOT, "ingest", ".venv", "Scripts", "python.exe")
    : path.join(REPO_ROOT, "ingest", ".venv", "bin", "python");
  if (existsSync(venvPy)) return venvPy;
  return process.platform === "win32" ? "python" : "python3";
}

function readJson<T>(p: string): T | null {
  return existsSync(p) ? (JSON.parse(readFileSync(p, "utf-8")) as T) : null;
}

function writeJson(p: string, obj: unknown): void {
  mkdirSync(path.dirname(p), { recursive: true });
  writeFileSync(p, JSON.stringify(obj) + "\n", "utf-8");
}

// ---- Part 1 step-by-step diffing (for the "what changed" report) ---------

function diffSchedule(before: ScheduleDoc | null, after: ScheduleDoc): string[] {
  const lines: string[] = [];
  for (const [week, games] of Object.entries(after.weeks)) {
    for (const g of games) {
      const prev = before?.weeks[week]?.find((x) => x.game_id === g.game_id);
      const wasPlayed = prev ? prev.home_score !== null : false;
      const nowPlayed = g.home_score !== null;
      if (!wasPlayed && nowPlayed) {
        lines.push(`  wk${week} ${g.game_id}: newly final — ${g.away} ${g.away_score}, ${g.home} ${g.home_score}`);
      }
    }
  }
  return lines;
}

/** Per-week counts plus the individually interesting lines (new or moved) —
 *  a line simply getting pulled (book no longer posting it) is common and
 *  not worth a line each, but is still counted so a week's coverage
 *  collapsing to 0 is visible. */
function diffOdds(before: OddsDoc | null, after: OddsDoc): string[] {
  const lines: string[] = [];
  for (const [week, games] of Object.entries(after.weeks)) {
    let gained = 0;
    let lost = 0;
    let moved = 0;
    const details: string[] = [];
    for (const g of games) {
      const prev = before?.weeks[week]?.find((x) => x.game_id === g.game_id);
      const prevOdds = prev?.odds ?? null;
      const nowOdds = g.odds ?? null;
      const prevStr = JSON.stringify(prevOdds);
      const nowStr = JSON.stringify(nowOdds);
      if (prevStr === nowStr) continue;
      if (!prevOdds && nowOdds) {
        gained += 1;
        details.push(`    + ${g.game_id}: ${nowStr}`);
      } else if (prevOdds && !nowOdds) {
        lost += 1;
      } else {
        moved += 1;
        details.push(`    ~ ${g.game_id}: ${prevStr} -> ${nowStr}`);
      }
    }
    if (gained || lost || moved) {
      lines.push(`  wk${week}: ${gained} new line(s), ${lost} pulled, ${moved} moved`);
      lines.push(...details);
    }
  }
  return lines;
}

// Minimal shape for leaderboards/season/2026.json — only what this diff
// summary reads (games-played range per group), not the full Board/BoardEntry
// contract from src/lib/types.ts (deliberately not imported here; this file
// only ever reports on the leaderboards doc, never constructs one — that
// stays entirely inside ingest/build.py, per the "no reimplementation" rule).
interface LeaderboardsDocLite {
  boards: Record<string, Record<string, { entries: { games?: number }[] }>>;
}

/** min/max `games` across every entry in every board of one group (TEAM,
 *  QB, RB, WR, TE) — a cheap proxy for "did the season actually advance",
 *  cheaper than diffing every stat value. null when the group has no board
 *  at all (e.g. before the very first --leaderboards-2026 run ever wrote
 *  the file). */
function gamesRange(doc: LeaderboardsDocLite | null, group: string): [number, number] | null {
  const boards = doc?.boards[group];
  if (!boards) return null;
  let min = Infinity;
  let max = -Infinity;
  for (const board of Object.values(boards)) {
    for (const e of board.entries) {
      if (e.games === undefined) continue;
      if (e.games < min) min = e.games;
      if (e.games > max) max = e.games;
    }
  }
  return min === Infinity ? null : [min, max];
}

function diffLeaderboards(before: LeaderboardsDocLite | null, after: LeaderboardsDocLite): string[] {
  return ["TEAM", "QB", "RB", "WR", "TE"].map((grp) => {
    const b = gamesRange(before, grp);
    const a = gamesRange(after, grp);
    const bStr = b ? `${b[0]}-${b[1]}` : "none yet";
    const aStr = a ? `${a[0]}-${a[1]}` : "MISSING";
    return `  ${grp}: games-played range ${bStr} -> ${aStr}`;
  });
}

// ---- Part 2: the frozen prediction snapshot -------------------------------

interface PredictionModel {
  favourite: string | null;
  lean: ModelLean;
  margin_est: number;
  tags: GameTag[];
  verdict: string;
}

interface PredictionMarket {
  favourite: string | null;
  spread: number;
  total: number;
  book: string;
}

// Model-vs-market divergence at capture time (docs/... divergence sort) — the
// look-back page grades the divergence CALL, so this needs to freeze exactly
// what the card showed pre-kickoff, same as model/market above, not be
// reconstructable later from a moving market line.
interface PredictionDivergence {
  model_net: number;
  market_spread_home: number | null;
  model_z: number | null;
  market_z: number | null;
  divergence_z: number | null;
  tier: DivergenceTier;
  model_lean: string | null;
  market_lean: string | null;
}

interface PredictionGame {
  game_id: string;
  away: string;
  home: string;
  kickoff: string;
  model?: PredictionModel;
  market?: PredictionMarket | null;
  divergence?: PredictionDivergence;
  /** Which ratings file this game's forecast was computed from, stamped at
   *  capture: "2025" (pure prior season) or "blend-2025-2026". Absent on
   *  every game frozen before the stamp existed (weeks 1-12 of 2026) — those
   *  are all the pure-2025 model, so a reader treats absent as "2025". Lets
   *  the track record be split by model without guessing from dates. */
  ratings_basis?: string;
  /** The game's story entry from stories_2026.json as it stood at capture
   *  (schema 3+): ranked angles with their supporting numbers, plus when it
   *  was generated and how fresh each input was. Frozen with the rest of the
   *  game at kickoff so a later look-back can grade the story calls (playoff
   *  swing, projected quarterback, form flags, points gap) against what
   *  happened. null when the stories build had no entry for this game; absent
   *  on games frozen before schema 3. */
  stories?: FrozenStory | null;
  captured: boolean;
}

/** Only the parts of stories_2026.json this script touches; the angle
 *  payloads are passed through untouched (build_stories.py owns their shape,
 *  documented in docs/DATA_SCHEMA.md). */
export interface StoriesDoc {
  schema_version: number;
  week: number;
  generated_at: string;
  freshness: unknown;
  method: unknown;
  games: (StoryGame & { game_id: string })[];
}

interface StoryGame {
  priority: number;
  priority_rank: number;
  tier: string;
  nothing_on_it: boolean;
  headline: string;
  subline: string | null;
  kickoff: unknown;
  rest_days: unknown;
  angles: unknown[];
}

interface FrozenStory extends StoryGame {
  generated_at: string;
  freshness: unknown;
}

/** unit_ratings.json's season_basis as the snapshot stamp: 2025 -> "2025",
 *  "2025+2026" -> "blend-2025-2026". */
export function ratingsBasisStamp(ratingsDoc: UnitRatingsDoc): string {
  const b = ratingsDoc.season_basis;
  return typeof b === "number" ? String(b) : `blend-${b.split("+").join("-")}`;
}

interface PredictionSlateSuperlative {
  game_id: string;
  away: string;
  home: string;
  value: number;
}

interface PredictionUnitMismatch extends PredictionSlateSuperlative {
  kind: string;
  off_team: string;
  def_team: string;
  off_rank: number;
  def_rank: number;
}

interface PredictionSlateStrip {
  top_divergence: PredictionSlateSuperlative | null;
  sharpest_unit_mismatch: PredictionUnitMismatch | null;
  highest_market_total: PredictionSlateSuperlative | null;
  lowest_market_total: PredictionSlateSuperlative | null;
}

interface PredictionDoc {
  schema_version: number;
  season: number;
  week: number;
  captured_at: string;
  games: PredictionGame[];
  slate_strip?: PredictionSlateStrip;
  /** stories_2026.json's `method` block (calibration, simulation settings,
   *  weights) as of the last run that still had an unplayed game (schema 3+). */
  stories_method?: unknown;
}

function toPredictionDivergence(d: GameWithDivergence["divergence"]): PredictionDivergence {
  return {
    model_net: d.modelNet, market_spread_home: d.marketSpreadHome, model_z: d.modelZ, market_z: d.marketZ,
    divergence_z: d.divergenceZ, tier: d.tier, model_lean: d.modelLean, market_lean: d.marketLean,
  };
}

function toPredictionSlateStrip(strip: SlateStrip): PredictionSlateStrip {
  return {
    top_divergence: strip.topDivergence
      ? { game_id: strip.topDivergence.gameId, away: strip.topDivergence.away, home: strip.topDivergence.home, value: strip.topDivergence.value }
      : null,
    sharpest_unit_mismatch: strip.sharpestUnitMismatch
      ? {
          game_id: strip.sharpestUnitMismatch.gameId, away: strip.sharpestUnitMismatch.away, home: strip.sharpestUnitMismatch.home,
          value: strip.sharpestUnitMismatch.value, kind: strip.sharpestUnitMismatch.kind,
          off_team: strip.sharpestUnitMismatch.offTeam, def_team: strip.sharpestUnitMismatch.defTeam,
          off_rank: strip.sharpestUnitMismatch.offRank, def_rank: strip.sharpestUnitMismatch.defRank,
        }
      : null,
    highest_market_total: strip.highestMarketTotal
      ? { game_id: strip.highestMarketTotal.gameId, away: strip.highestMarketTotal.away, home: strip.highestMarketTotal.home, value: strip.highestMarketTotal.value }
      : null,
    lowest_market_total: strip.lowestMarketTotal
      ? { game_id: strip.lowestMarketTotal.gameId, away: strip.lowestMarketTotal.away, home: strip.lowestMarketTotal.home, value: strip.lowestMarketTotal.value }
      : null,
  };
}

export function buildPredictionSnapshot(
  week: string,
  scheduleDoc: ScheduleDoc,
  ratingsDoc: UnitRatingsDoc,
  oddsDoc: OddsDoc | null,
  existing: PredictionDoc | null,
  storiesDoc: StoriesDoc | null = null
): { doc: PredictionDoc; summary: string[] } {
  if (storiesDoc && String(storiesDoc.week) !== week) {
    throw new Error(`stories_2026.json is for week ${storiesDoc.week}, snapshot is for week ${week}`);
  }
  const storyByGameId = new Map((storiesDoc?.games ?? []).map((s) => [s.game_id, s]));
  const games = scheduleDoc.weeks[week] ?? [];
  const summary: string[] = [];
  const ratingsBasis = ratingsBasisStamp(ratingsDoc);

  // Computed once for the whole slate — divergence (unlike model/market
  // above) is inherently a slate-relative quantity (z-scored against every
  // other game this week), so it can't be recomputed one game at a time the
  // way the rest of this function does.
  const weekDivergence = computeWeekDivergence(week, scheduleDoc, ratingsDoc, oddsDoc);
  const divergenceByGameId = new Map(weekDivergence.map((gm) => [gm.game.game_id, gm.divergence]));

  const outGames: PredictionGame[] = games.map((g) => {
    const played = g.away_score !== null && g.home_score !== null;
    const prior = existing?.games.find((x) => x.game_id === g.game_id) ?? null;

    if (played) {
      if (prior) {
        summary.push(`  ${g.game_id}: kicked off — snapshot frozen as-is (captured=${prior.captured})`);
        return prior;
      }
      summary.push(`  ${g.game_id}: already played, no prior snapshot -> captured:false (not back-filled)`);
      return { game_id: g.game_id, away: g.away, home: g.home, kickoff: g.date, captured: false };
    }

    // Not yet kicked off: (re)compute the live forecast — this is always a
    // fresh read, never a merge with `prior`, so a moving market line always
    // wins right up to kickoff.
    const matchups = computeUnitMatchups(g, ratingsDoc.teams);
    const tags = computeGameTags(matchups, g.home, g.away);
    const verdict = computeVerdict(matchups, tags, g.home, g.away);
    const forecast = computeModelForecast(matchups, g.home, g.away);
    const divergence = divergenceByGameId.get(g.game_id);
    if (!divergence) throw new Error(`computeWeekDivergence produced no entry for ${g.game_id}`);

    const odds = oddsForGame(oddsDoc, week, g.game_id);
    const market: PredictionMarket | null = odds
      ? { favourite: odds.favorite, spread: odds.spread, total: odds.total, book: oddsDoc!.book }
      : null;

    const story = storyByGameId.get(g.game_id);
    const frozenStory: FrozenStory | null = story && storiesDoc
      ? {
          generated_at: storiesDoc.generated_at, freshness: storiesDoc.freshness,
          priority: story.priority, priority_rank: story.priority_rank, tier: story.tier,
          nothing_on_it: story.nothing_on_it, headline: story.headline, subline: story.subline,
          kickoff: story.kickoff, rest_days: story.rest_days, angles: story.angles,
        }
      : null;

    const verb = prior ? "refreshed" : "captured";
    const marketDesc = market ? (market.favourite ?? "pick'em") : "no line posted";
    summary.push(
      `  ${g.game_id}: ${verb} — model favours ${forecast.favourite ?? "neither (even)"}, market favours ${marketDesc}, ` +
      `divergence tier=${divergence.tier}${divergence.divergenceZ !== null ? ` (z=${divergence.divergenceZ.toFixed(2)})` : ""}` +
      (frozenStory ? `, story #${frozenStory.priority_rank} [${frozenStory.tier}]` : ", NO STORY ENTRY")
    );

    return {
      game_id: g.game_id,
      away: g.away,
      home: g.home,
      kickoff: g.date,
      model: { favourite: forecast.favourite, lean: forecast.lean, margin_est: forecast.marginEst, tags, verdict },
      market,
      divergence: toPredictionDivergence(divergence),
      ratings_basis: ratingsBasis,
      stories: frozenStory,
      captured: true,
    };
  });

  // Slate strip freezes at the FIRST kickoff of the week, not the last — the
  // week-level mirror of the per-game freeze rule above. Before any game has
  // kicked off, every game's divergence is still ex ante, so recompute fresh
  // each run (a moving market line keeps winning, same as model/market
  // above). The run that first observes any score locks it in at whatever it
  // computed that run (the best available "at first kickoff" read, since
  // this only runs when invoked, not continuously) — a version anchored to
  // the LAST kickoff would mix in games that had already played by then,
  // which isn't an ex ante claim and can't be graded as one.
  const anyPlayed = games.some((g) => g.away_score !== null && g.home_score !== null);
  const slateStrip = anyPlayed && existing?.slate_strip
    ? existing.slate_strip
    : toPredictionSlateStrip(computeSlateStrip(weekDivergence, oddsDoc, week));

  return {
    doc: {
      schema_version: PREDICTIONS_SCHEMA_VERSION,
      season: SEASON,
      week: Number(week),
      captured_at: new Date().toISOString(),
      games: outGames,
      slate_strip: slateStrip,
      // Same rule as the games: free to move while anything is unplayed.
      stories_method: games.some((g) => g.away_score === null || g.home_score === null) && storiesDoc
        ? storiesDoc.method
        : existing?.stories_method,
    },
    summary,
  };
}

/** Merge (never replace) the set of weeks a snapshot exists for — the same
 *  bug class as the parked meta.json fix in ingest/build.py: a run that only
 *  touches this week's file must not drop earlier weeks from the index. */
function mergeWeeksCaptured(week: number): void {
  const existing = readJson<{ weeks_captured?: number[] }>(PREDICTIONS_META_PATH);
  const weeks = new Set<number>(existing?.weeks_captured ?? []);
  weeks.add(week);
  writeJson(PREDICTIONS_META_PATH, {
    schema_version: SCHEMA_VERSION,
    season: SEASON,
    generated_at: new Date().toISOString(),
    weeks_captured: [...weeks].sort((a, b) => a - b),
  });
}

/** Re-grade every frozen snapshot against the final scores on file and write
 *  predictions/track_record.json (the /matchups footer). Rebuilt from scratch
 *  each run — it is a pure function of the snapshots and the schedule, and
 *  reads the snapshots only, never changes them. */
function writeTrackRecord(schedule: ScheduleDoc): string[] {
  const meta = readJson<{ weeks_captured?: number[] }>(PREDICTIONS_META_PATH);
  const snapshots: SnapshotLite[] = [];
  for (const wk of meta?.weeks_captured ?? []) {
    const snap = readJson<SnapshotLite>(path.join(PREDICTIONS_DIR, `week_${wk}.json`));
    if (snap) snapshots.push(snap);
  }
  const doc: TrackRecordDoc = {
    schema_version: 1, season: SEASON, generated_at: new Date().toISOString(),
    records: gradeSnapshots(snapshots, schedule),
  };
  writeJson(TRACK_RECORD_PATH, doc);
  return doc.records.map((r) =>
    `  ${r.basis}: ${r.games_graded} games (weeks ${r.weeks[0]}-${r.weeks[r.weeks.length - 1]}) — ` +
    `winner model ${r.straight_up.model.hit}/${r.straight_up.model.n}, market ${r.straight_up.market.hit}/${r.straight_up.market.n}; ` +
    `different winner: model right ${r.different_winner.model_right}/${r.different_winner.n}; ` +
    `ATS ${r.ats.all.hit}/${r.ats.all.n} (hero ${r.ats.hero.hit}/${r.ats.hero.n}, standard ${r.ats.standard.hit}/${r.ats.standard.n}, tail ${r.ats.tail.hit}/${r.ats.tail.n})`
  );
}

function main(): void {
  console.log("=== /matchups weekly refresh (docs/MATCHUPS_REFRESH.md) ===");

  run("git", ["pull"], "git pull");

  // 2026 season-to-date leaderboards (TEAM + QB/RB/WR/TE). Runs FIRST because
  // build_matchups.py (below) blends the TEAM board's 2026 unit EPA into
  // unit_ratings.json, so the board must already reflect this run's games. It
  // pulls its own fresh PBP via process_season(2026)/_team_season_metrics(2026)
  // and is the EXACT command a one-off manual rebuild already used
  // (build_team_leaderboards_2026() / build_player_leaderboards_2026() in
  // ingest/build.py) — no new computation, and it never touches
  // career.json/records.json/any 2015-2025 season file, only
  // leaderboards/season/2026.json.
  const leaderboardsBefore = readJson<LeaderboardsDocLite>(LEADERBOARDS_2026_PATH);
  run(
    pythonExe(),
    [path.join(REPO_ROOT, "ingest", "build.py"), "--leaderboards-2026"],
    "refresh 2026 leaderboards (TEAM + QB/RB/WR/TE season-to-date boards)"
  );
  const leaderboardsAfter = readJson<LeaderboardsDocLite>(LEADERBOARDS_2026_PATH);
  if (!leaderboardsAfter) {
    throw new Error("leaderboards/season/2026.json missing after `build.py --leaderboards-2026` ran");
  }

  const scheduleBefore = readJson<ScheduleDoc>(SCHEDULE_PATH);
  run(pythonExe(), [path.join(REPO_ROOT, "ingest", "build_matchups.py")], "refresh schedule + scores (import_schedules) and blended unit ratings");
  const scheduleAfter = readJson<ScheduleDoc>(SCHEDULE_PATH);
  if (!scheduleAfter) throw new Error("schedule_2026.json missing after build_matchups.py ran");

  const oddsBefore = readJson<OddsDoc>(ODDS_PATH);
  run("node", ["--env-file=.env.local", path.join(REPO_ROOT, "ingest", "pull_odds.mjs")], "refresh odds (the-odds-api)");
  const oddsAfter = readJson<OddsDoc>(ODDS_PATH);
  if (!oddsAfter) throw new Error("odds_2026.json missing after pull_odds.mjs ran");

  // Depth charts + injuries change weekly like schedule/odds, so this is a
  // weekly-refresh input, not a one-off build step — it runs after the
  // schedule refresh above (starter resolution reads schedule_2026.json to
  // find the current week) but doesn't touch predictions/model logic at all.
  run(
    pythonExe(),
    [path.join(REPO_ROOT, "ingest", "build_spotlights.py")],
    "refresh depth charts + injuries, rebuild spotlights (team_players.json)"
  );

  // Last of the inputs: reads the schedule, ratings, odds and 2026 boards
  // written above, plus its own play-by-play / depth-chart / injury pulls.
  run(
    pythonExe(),
    [path.join(REPO_ROOT, "ingest", "build_stories.py")],
    "build the per-game stories (standings, playoff simulation, form, quarterbacks, ranked angles)"
  );
  const storiesDoc = readJson<StoriesDoc>(STORIES_PATH);
  if (!storiesDoc) throw new Error("stories_2026.json missing after build_stories.py ran");

  const ratingsDoc = readJson<UnitRatingsDoc>(RATINGS_PATH);
  if (!ratingsDoc) throw new Error("unit_ratings.json missing");

  const week = defaultWeek(scheduleAfter);
  const predPath = path.join(PREDICTIONS_DIR, `week_${week}.json`);
  const existingPred = readJson<PredictionDoc>(predPath);

  const { doc: predDoc, summary: predSummary } = buildPredictionSnapshot(
    week, scheduleAfter, ratingsDoc, oddsAfter, existingPred, storiesDoc
  );
  writeJson(predPath, predDoc);
  mergeWeeksCaptured(Number(week));
  const trackSummary = writeTrackRecord(scheduleAfter);

  console.log("\n=== Schedule: newly-final games this run ===");
  const schedDiff = diffSchedule(scheduleBefore, scheduleAfter);
  console.log(schedDiff.length ? schedDiff.join("\n") : "  none");

  console.log("\n=== Odds: lines that changed this run ===");
  const oddsDiff = diffOdds(oddsBefore, oddsAfter);
  console.log(oddsDiff.length ? oddsDiff.join("\n") : "  none");

  console.log("\n=== Leaderboards: games-played range per group (leaderboards/season/2026.json) ===");
  console.log(diffLeaderboards(leaderboardsBefore, leaderboardsAfter).join("\n"));

  console.log(`\n=== Prediction snapshot: week ${week} (${path.relative(REPO_ROOT, predPath)}) ===`);
  console.log(predSummary.join("\n"));

  console.log("\n=== Track record (predictions/track_record.json) ===");
  console.log(trackSummary.length ? trackSummary.join("\n") : "  nothing graded yet");

  console.log(
    "\nDone. Nothing committed — review with `git status` / `git diff`, then commit and push yourself."
  );
}

// Guard so this only runs when executed directly (`npm run refresh:week`),
// not when another script imports buildPredictionSnapshot etc. for testing —
// this pipeline hits a live, quota-limited API and must never run as a
// side effect of an import.
if (require.main === module) {
  main();
}
