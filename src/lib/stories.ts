// Types and small formatters for the /matchups stories layer. The data is
// built by ingest/build_stories.py (public/data/matchups/stories_2026.json,
// shapes in docs/DATA_SCHEMA.md) and frozen per game into
// predictions/week_{N}.json. This module only reads it: every number and
// sentence on the page comes from those files, nothing is computed here
// beyond formatting.

export type AngleType = "stakes" | "qb" | "form" | "matchup" | "divergence";
export type Tier = "lead" | "standard" | "brief";

export interface Angle<D = unknown> {
  type: AngleType;
  score: number;
  weighted: number;
  headline: string;
  /** collapsed-card version: report text reduced to a label. Absent on stories frozen before it existed. */
  headline_short?: string;
  detail: string[];
  data: D;
}

export interface WeekOutcome { possible: boolean; with_win: boolean; with_loss: boolean }

export interface StakesTeam {
  record: string;
  division: string;
  division_rank: number;
  games_back: number;
  conference_seed_now: number;
  playoff_pct: number;
  playoff_display: string;
  division_pct: number;
  division_display: string;
  seed1_pct: number;
  playoff_if_win_display: string | null;
  playoff_if_loss_display: string | null;
  division_if_win: number | null;
  division_if_loss: number | null;
  leverage_playoff: number | null;
  sims_win: number;
  sims_loss: number;
  provable: { div_clinched: boolean; div_elim: boolean; po_clinched: boolean; po_elim: boolean };
  this_week: Record<string, WeekOutcome>;
  out_of_race: boolean;
  games_remaining: number;
  remaining: { opponents: { week: number; opp: string; home: boolean }[]; avg_opp_rating_pts: number | null; difficulty_rank?: number };
  division_record: string;
  conference_record: string;
}

export interface StakesData {
  teams: Record<string, StakesTeam>;
  both_out_of_race: boolean;
  division_game: boolean;
  this_week_flags: string[];
}

export interface PlayerStatus {
  /** "listed" | "not_listed" | "no_report_yet" | "reserve" | "left_team" — no_report_yet is NOT "healthy" */
  state: string;
  report_status: string | null;
  practice_status: string | null;
}

export interface QbTeam {
  projected: {
    expectation: string | null;
    gsis_id: string | null;
    name: string | null;
    depth_rank: number | null;
    starts_2026: number | null;
    line_2026: string | null;
    status: PlayerStatus | null;
    status_text: string | null;
    basis: string;
  };
  skipped_above: { gsis_id: string; name: string; status_text: string }[];
  season_primary: { gsis_id: string; name: string | null; starts: number; line_2026: string | null; status_text: string | null } | null;
  last_game: { week: number; gsis_id: string; name: string | null; dropbacks: number } | null;
  starts_by_qb: { gsis_id: string; name: string | null; starts: number }[];
  /** "settled" | "change" | "returning" | "first_start" | "backup_continuing" | "unknown" */
  situation: string;
  conflicts: { kind: string; text: string; settled_by: string | null }[];
}

export interface KeyPlayer {
  role: string;
  gsis_id: string;
  name: string;
  line_2026: string | null;
  status: PlayerStatus;
  status_text: string;
  in_for: string[];
}

export interface QbData {
  qb: Record<string, QbTeam>;
  key_players: Record<string, KeyPlayer[]>;
}

export interface FormSplit { epa: number; plays: number; games: number; weeks?: number[]; opps?: string[] }
export interface FormUnit {
  season: FormSplit;
  last: FormSplit | null;
  prior: FormSplit | null;
  delta: number | null;
  z: number | null;
  /** "up" always means better (for a defence: fewer EPA allowed) */
  trend: "up" | "down" | "flat" | "n/a";
}
export type UnitKey = "pass_off" | "run_off" | "pass_def" | "run_def";

export interface FormData {
  teams: Record<string, {
    last4: string;
    last4_points_diff: number;
    streak: { kind: string; length: number } | null;
    units: Partial<Record<UnitKey, FormUnit>>;
  }>;
  flagged: { team: string; unit: UnitKey; trend: "up" | "down"; z: number; delta: number }[];
  rule: string;
}

export interface MatchupRow {
  kind: "pass" | "run";
  off_team: string;
  def_team: string;
  off_epa: number;
  off_rank: number;
  def_epa_allowed: number;
  def_rank: number;
  edge_epa: number;
}
export interface MatchupData { units: MatchupRow[]; top: MatchupRow }

export interface DivergenceData {
  model_margin_home: number;
  model_favourite: string;
  model_by: number;
  model_home_win_prob: number;
  market_spread_home: number | null;
  market_favourite: string | null;
  market_by: number | null;
  market_total: number | null;
  gap_pts: number | null;
  disagree_on_winner: boolean | null;
  /** "no_line" | "different_winner" | "model_closer" | "model_bigger" */
  kind: string;
  beyond_usual_pts: number | null;
  capped_for_qb: string[];
}

export interface Freshness {
  results: { through_week: number; last_game_date: string; week_complete: boolean };
  play_by_play: { through_week: number | null };
  ratings: { basis: string | number; games_2026_range: [number, number] | null };
  odds: { pulled_at: string | null; book: string | null; games_lined: number; games: number };
  injury_report: { week_wanted: number; latest_week_in_feed: number; teams_reporting_this_week: string[]; state: "none_posted" | "partial" | "posted" };
  depth_chart: { as_of: string };
}

export interface StoryGame {
  game_id?: string;
  away?: string;
  home?: string;
  kickoff: { date: string; weekday: string; time_et: string };
  rest_days: Record<string, number | null>;
  priority: number;
  priority_rank: number;
  tier: Tier;
  nothing_on_it: boolean;
  headline: string;
  subline: string | null;
  headline_short?: string;
  subline_short?: string | null;
  subline_type?: AngleType | null;
  angles: Angle[];
  /** present on a story frozen into a prediction snapshot */
  generated_at?: string;
  freshness?: Freshness;
}

export interface PictureRow {
  team: string;
  position: number;
  in_playoff_position: boolean;
  division_leader: boolean;
  record: string;
  division: string;
  playoff_pct: number;
  division_pct: number;
  seed1_pct: number;
  exp_wins: number;
}

export interface StoriesMethod {
  points_calibration: { hfa: number; a_pass: number; a_run: number; sigma: number };
  simulation: { runs: number; tiebreaks: string; blind_spots: string };
  provable_status: string;
  form: { window: number; flag_z: number; note: string };
  weights: Record<AngleType, number>;
  tiers: { lead: number; lead_stakes_min?: number; standard: number };
  divergence?: { baseline: { games: number; different_winner_rate: number; model_closer_rate: number; closer_p80: number; model_pick_wins_when_different: number } };
}

export interface StoriesDoc {
  schema_version: number;
  season: number;
  week: number;
  generated_at: string;
  freshness: Freshness;
  method: StoriesMethod;
  slate: { lines: { label: string; game_id: string | null; game: string | null; text: string }[]; playoff_picture: Record<string, PictureRow[]> };
  games: (StoryGame & { game_id: string; away: string; home: string })[];
}

/** The parts of predictions/week_{N}.json the page reads. */
export interface SnapshotGame {
  game_id: string;
  away: string;
  home: string;
  kickoff: string;
  captured: boolean;
  ratings_basis?: string;
  model?: { favourite: string | null; lean: string; verdict: string };
  market?: { favourite: string | null; spread: number; total: number; book: string } | null;
  stories?: StoryGame | null;
}
export interface SnapshotDoc { schema_version: number; week: number; captured_at: string; games: SnapshotGame[] }

export const ANGLE_LABEL: Record<AngleType, string> = {
  stakes: "Stakes", qb: "Who's playing", form: "Form", matchup: "Matchup", divergence: "Model v market",
};
/** Expanded cards always list the angles in this fixed order. */
export const ANGLE_DISPLAY_ORDER: AngleType[] = ["stakes", "qb", "form", "matchup", "divergence"];

export const UNIT_SHORT: Record<UnitKey, string> = { pass_off: "pass O", run_off: "run O", pass_def: "pass D", run_def: "run D" };

export function angleOf<D>(story: StoryGame, type: AngleType): Angle<D> | undefined {
  return story.angles.find((a) => a.type === type) as Angle<D> | undefined;
}

/** Same display rule as build_stories.py pct_display, for the raw % in the playoff picture. */
export function pctDisplay(pct: number): string {
  if (pct < 1) return "<1%";
  if (pct > 99) return ">99%";
  const rounded = Math.round(pct / 5) * 5;
  if (rounded <= 0) return "<5%";
  if (rounded >= 100) return ">95%";
  return `${rounded}%`;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "2026-12-06" -> "6 Dec" (no Date parsing: the string is already a calendar date). */
export function shortDate(iso: string): string {
  const [, m, d] = iso.slice(0, 10).split("-").map(Number);
  return `${d} ${MONTHS[m - 1]}`;
}

/** An ISO timestamp as "1 Dec, 17:38 UTC" — UTC on purpose, so the stamp reads the same for every visitor. */
export function stampUtc(iso: string | null | undefined): string {
  if (!iso) return "n/a";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "n/a";
  const hh = String(d.getUTCHours()).padStart(2, "0");
  const mm = String(d.getUTCMinutes()).padStart(2, "0");
  return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}, ${hh}:${mm} UTC`;
}

export function kickoffText(k: StoryGame["kickoff"]): string {
  return `${k.weekday.slice(0, 3)} ${shortDate(k.date)} · ${k.time_et} ET`;
}

export function marketText(d: DivergenceData | undefined): string {
  if (!d || d.market_spread_home === null) return "no line posted";
  const side = d.market_favourite ? `${d.market_favourite} -${d.market_by}` : "pick 'em";
  return d.market_total !== null ? `${side} · O/U ${d.market_total}` : side;
}

export function modelText(d: DivergenceData): string {
  return d.model_by === 0 ? "pick 'em" : `${d.model_favourite} by ${d.model_by}`;
}

export const QB_SITUATION_CHIP: Record<string, string> = {
  change: "QB change", first_start: "first start", returning: "starter back", backup_continuing: "backup QB", unknown: "QB unknown",
};
