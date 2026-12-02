// Grades the frozen weekly prediction snapshots against final scores
// (docs/MATCHUPS_SPEC.md "Track record"). Pure: ingest/refresh_week.ts calls
// it and writes public/data/predictions/track_record.json; the /matchups
// footer only reads that file.
//
// What is graded is exactly what was frozen before kickoff: the model's lean
// (rank-edge model_net), the market favourite and spread, and the divergence
// tier. Records are split by the ratings the forecast was made from
// (`ratings_basis`; absent = "2025"), so the pure-2025 model and the blended
// model each keep their own record.

import type { ScheduleDoc } from "./matchups";

export interface Tally {
  hit: number;
  n: number;
  push: number;
}

export interface BasisRecord {
  basis: string;
  weeks: number[];
  games_graded: number;
  /** picked the winner outright (games ending level are left out) */
  straight_up: { model: Tally; market: Tally };
  /** games where model and market leaned to different teams: who was right */
  different_winner: { n: number; model_right: number };
  /** taking the model's side of the divergence against the spread, by tier */
  ats: { all: Tally; hero: Tally; standard: Tally; tail: Tally };
}

export interface TrackRecordDoc {
  schema_version: number;
  season: number;
  generated_at: string;
  records: BasisRecord[];
}

interface SnapshotGameLite {
  game_id: string;
  away: string;
  home: string;
  captured: boolean;
  ratings_basis?: string;
  divergence?: {
    market_spread_home: number | null;
    divergence_z: number | null;
    tier: "hero" | "standard" | "tail";
    model_lean: string | null;
    market_lean: string | null;
  };
}

export interface SnapshotLite {
  week: number;
  games: SnapshotGameLite[];
}

const tally = (): Tally => ({ hit: 0, n: 0, push: 0 });

function emptyRecord(basis: string): BasisRecord {
  return {
    basis, weeks: [], games_graded: 0,
    straight_up: { model: tally(), market: tally() },
    different_winner: { n: 0, model_right: 0 },
    ats: { all: tally(), hero: tally(), standard: tally(), tail: tally() },
  };
}

export function gradeSnapshots(snapshots: SnapshotLite[], schedule: ScheduleDoc): BasisRecord[] {
  const finals = new Map<string, number>(); // game_id -> home margin
  for (const games of Object.values(schedule.weeks)) {
    for (const g of games) {
      if (g.home_score !== null && g.away_score !== null) finals.set(g.game_id, g.home_score - g.away_score);
    }
  }

  const byBasis = new Map<string, BasisRecord>();
  for (const snap of snapshots) {
    for (const g of snap.games) {
      const d = g.divergence;
      const margin = finals.get(g.game_id);
      if (!g.captured || !d || margin === undefined) continue;
      const basis = g.ratings_basis ?? "2025";
      let rec = byBasis.get(basis);
      if (!rec) { rec = emptyRecord(basis); byBasis.set(basis, rec); }
      rec.games_graded += 1;
      if (!rec.weeks.includes(snap.week)) rec.weeks.push(snap.week);

      const winner = margin > 0 ? g.home : margin < 0 ? g.away : null;
      if (winner) {
        if (d.model_lean) { rec.straight_up.model.n += 1; if (d.model_lean === winner) rec.straight_up.model.hit += 1; }
        if (d.market_lean) { rec.straight_up.market.n += 1; if (d.market_lean === winner) rec.straight_up.market.hit += 1; }
        if (d.model_lean && d.market_lean && d.model_lean !== d.market_lean) {
          rec.different_winner.n += 1;
          if (d.model_lean === winner) rec.different_winner.model_right += 1;
        }
      }

      if (d.divergence_z !== null && d.divergence_z !== 0 && d.market_spread_home !== null) {
        const cover = margin - d.market_spread_home; // > 0: home covered
        for (const t of [rec.ats.all, rec.ats[d.tier]]) {
          if (cover === 0) { t.push += 1; continue; }
          t.n += 1;
          if ((cover > 0) === (d.divergence_z > 0)) t.hit += 1;
        }
      }
    }
  }
  for (const rec of byBasis.values()) rec.weeks.sort((a, b) => a - b);
  return [...byBasis.values()].sort((a, b) => a.basis.localeCompare(b.basis));
}
