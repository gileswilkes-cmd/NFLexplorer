"use client";

import { useState } from "react";
import Link from "next/link";
import {
  ANGLE_DISPLAY_ORDER, ANGLE_LABEL, QB_SITUATION_CHIP, UNIT_SHORT, angleOf, kickoffText, marketText, modelText, stampUtc,
  type Angle, type AngleType, type DivergenceData, type FormData, type MatchupData, type QbData, type StakesData,
  type StoryGame, type UnitKey,
} from "@/lib/stories";
import type { TeamIndexEntry } from "@/lib/types";

type TeamMeta = Record<string, TeamIndexEntry>;

export interface FinalScore { away: number; home: number }

const ordinal = (n: number) => {
  const r = n % 100;
  if (r >= 11 && r <= 13) return `${n}th`;
  return `${n}${["th", "st", "nd", "rd"][n % 10] ?? "th"}`;
};
const signed = (v: number, dp = 3) => (v > 0 ? "+" : "") + v.toFixed(dp);

function TeamTag({ code, record, meta, big }: { code: string; record?: string; meta: TeamMeta; big: boolean }) {
  const t = meta[code];
  return (
    <Link
      href={`/teams/${code}`}
      onClick={(e) => e.stopPropagation()}
      className="inline-flex items-baseline gap-1.5 hover:underline decoration-hairline underline-offset-4"
      title={t?.name ?? code}
    >
      <span className="h-2.5 w-2.5 shrink-0 self-center rounded-full border border-ink-muted" style={{ background: t?.colors?.primary ?? "var(--hairline)" }} />
      <span className={big ? "text-[19px] font-semibold" : "text-[15px] font-semibold"}>{code}</span>
      {record && <span className="tabular text-xs text-ink-muted">{record}</span>}
    </Link>
  );
}

type ChipTone = "plain" | "up" | "down" | "warn";

function Chip({ tone = "plain", children }: { tone?: ChipTone; children: React.ReactNode }) {
  const style =
    tone === "up" ? { background: "var(--tier-hi-bg)", color: "var(--tier-hi-fg)" }
    : tone === "down" || tone === "warn" ? { background: "var(--tier-lo-bg)", color: "var(--tier-lo-fg)" }
    : undefined;
  return (
    <span
      className={`inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-medium ${style ? "" : "border border-hairline text-ink-secondary"}`}
      style={style}
    >
      {children}
    </span>
  );
}

function AngleTag({ type }: { type: AngleType }) {
  return <span className="mr-1.5 text-[11px] font-semibold uppercase tracking-wide text-ink-muted">{ANGLE_LABEL[type]}</span>;
}

/** The at-a-glance chips under the headline: one per fact worth a second look. */
function chipsFor(story: StoryGame, away: string, home: string): { key: string; tone: ChipTone; text: string }[] {
  const out: { key: string; tone: ChipTone; text: string }[] = [];
  const stakes = angleOf<StakesData>(story, "stakes")?.data;
  const qb = angleOf<QbData>(story, "qb")?.data;
  const form = angleOf<FormData>(story, "form")?.data;
  const div = angleOf<DivergenceData>(story, "divergence")?.data;

  for (const t of [away, home]) {
    const s = stakes?.teams[t];
    if (s) out.push({ key: `po-${t}`, tone: "plain", text: `${t} playoffs ${s.playoff_display}` });
  }
  for (const t of [away, home]) {
    const q = qb?.qb[t];
    if (!q) continue;
    if (q.projected.expectation) out.push({ key: `qbx-${t}`, tone: "warn", text: `${t}: ${q.projected.name} expected back — no report yet` });
    else if (q.situation !== "settled") out.push({ key: `qb-${t}`, tone: "warn", text: `${t} ${QB_SITUATION_CHIP[q.situation] ?? q.situation}: ${q.projected.name ?? "n/a"}` });
    if (q.conflicts.some((c) => c.settled_by === null)) out.push({ key: `qbc-${t}`, tone: "warn", text: `${t} QB: sources disagree` });
  }
  for (const f of form?.flagged ?? []) {
    out.push({ key: `f-${f.team}-${f.unit}`, tone: f.trend, text: `${f.team} ${UNIT_SHORT[f.unit]} ${f.trend === "up" ? "▲" : "▼"} last 4` });
  }
  if (div && div.kind === "different_winner" && div.capped_for_qb.length === 0) {
    out.push({ key: "div", tone: "plain", text: `model picks ${div.model_favourite}, market ${div.market_favourite}` });
  }
  return out;
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex gap-2">
      <span className="w-24 shrink-0 text-ink-muted">{label}</span>
      <span className="min-w-0 text-ink-secondary">{children}</span>
    </div>
  );
}

function StakesDetail({ data, teams }: { data: StakesData; teams: string[] }) {
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
      {teams.map((t) => {
        const s = data.teams[t];
        if (!s) return null;
        return (
          <div key={t} className="flex flex-col gap-0.5 text-xs">
            <p className="font-medium text-ink-secondary">{t} · {s.record} · {ordinal(s.division_rank)} in {s.division}{s.games_back > 0 ? `, ${s.games_back} back` : ""}</p>
            <Row label="Playoffs">
              {s.playoff_display}
              {!s.out_of_race && s.playoff_if_win_display && s.playoff_if_loss_display && (
                <> · win {s.playoff_if_win_display} · loss {s.playoff_if_loss_display}</>
              )}
            </Row>
            <Row label="Division">{s.division_display} · top seed {s.seed1_pct < 1 ? "<1%" : `${Math.round(s.seed1_pct)}%`}</Row>
            <Row label="Records">division {s.division_record} · conference {s.conference_record} · conference position {ordinal(s.conference_seed_now)}</Row>
            <Row label="Still to play">
              {s.remaining.opponents.map((o) => `${o.home ? "" : "@"}${o.opp}`).join(", ") || "n/a"}
              {s.remaining.difficulty_rank ? ` · ${ordinal(s.remaining.difficulty_rank)}-hardest run-in` : ""}
            </Row>
          </div>
        );
      })}
    </div>
  );
}

function QbDetail({ data, teams }: { data: QbData; teams: string[] }) {
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
      {teams.map((t) => {
        const q = data.qb[t];
        if (!q) return null;
        const p = q.projected;
        return (
          <div key={t} className="flex flex-col gap-0.5 text-xs">
            <p className="font-medium text-ink-secondary">{t}</p>
            <Row label="Projected QB">
              {p.gsis_id ? (
                <Link href={`/players/${p.gsis_id}`} onClick={(e) => e.stopPropagation()} className="font-medium text-foreground hover:underline decoration-hairline underline-offset-4">
                  {p.name}
                </Link>
              ) : "n/a"}
              {" "}· {p.starts_2026 ?? 0} start{p.starts_2026 === 1 ? "" : "s"} in 2026 · {p.basis}
            </Row>
            <Row label="2026 so far">{p.line_2026 ?? "n/a"}</Row>
            <Row label="Status">{p.expectation ?? p.status_text ?? "n/a"}</Row>
            {q.season_primary && q.season_primary.gsis_id !== p.gsis_id && (
              <Row label="Main starter">{q.season_primary.name} · {q.season_primary.starts} starts · {q.season_primary.status_text ?? "n/a"}</Row>
            )}
            {q.conflicts.map((c) => (
              <p key={c.text} className="mt-1 rounded px-2 py-1" style={{ background: "var(--tier-lo-bg)", color: "var(--tier-lo-fg)" }}>
                {c.settled_by ? "Settled against play-by-play: " : "Sources disagree: "}{c.text}
              </p>
            ))}
            {(data.key_players[t] ?? []).map((k) => (
              <Row key={k.gsis_id} label={k.role}>
                <Link href={`/players/${k.gsis_id}`} onClick={(e) => e.stopPropagation()} className="font-medium text-foreground hover:underline decoration-hairline underline-offset-4">
                  {k.name}
                </Link>
                {" "}· {k.line_2026 ?? "no 2026 line"} · {k.status_text}
              </Row>
            ))}
          </div>
        );
      })}
    </div>
  );
}

const UNIT_KEYS: UnitKey[] = ["pass_off", "run_off", "pass_def", "run_def"];

function FormDetail({ data, teams }: { data: FormData; teams: string[] }) {
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
      {teams.map((t) => {
        const f = data.teams[t];
        if (!f) return null;
        return (
          <div key={t} className="text-xs">
            <p className="mb-1 font-medium text-ink-secondary">
              {t} · last {f.last4.length}: <span className="tabular">{f.last4.split("").join(" ")}</span> · points {f.last4_points_diff >= 0 ? "+" : ""}{f.last4_points_diff}
            </p>
            <table className="tabular w-full">
              <thead>
                <tr className="text-left text-ink-muted">
                  <th className="font-normal">EPA/play</th><th className="font-normal">season</th><th className="font-normal">last 4</th><th className="font-normal">before</th><th />
                </tr>
              </thead>
              <tbody>
                {UNIT_KEYS.map((u) => {
                  const x = f.units[u];
                  if (!x) return null;
                  return (
                    <tr key={u} className="text-ink-secondary">
                      <td>{UNIT_SHORT[u]}</td>
                      <td>{signed(x.season.epa)}</td>
                      <td>{x.last ? signed(x.last.epa) : "n/a"}</td>
                      <td>{x.prior ? signed(x.prior.epa) : "n/a"}</td>
                      <td>
                        {x.trend === "up" && <span style={{ color: "var(--tier-hi-fg)" }}>▲ better</span>}
                        {x.trend === "down" && <span style={{ color: "var(--tier-lo-fg)" }}>▼ worse</span>}
                        {x.trend === "n/a" && <span className="text-ink-muted">too few games</span>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        );
      })}
      <p className="text-[11px] text-ink-muted sm:col-span-2">
        For a defence the figure is EPA allowed, so lower is better. Flag rule: {data.rule}. Not adjusted for opponent.
      </p>
    </div>
  );
}

function MatchupDetail({ data }: { data: MatchupData }) {
  return (
    <ul className="tabular grid grid-cols-1 gap-0.5 text-xs text-ink-secondary sm:grid-cols-2">
      {data.units.map((r) => (
        <li key={`${r.off_team}-${r.kind}`}>
          {r.off_team} {r.kind} O {ordinal(r.off_rank)} ({signed(r.off_epa)}) v {r.def_team} {r.kind} D {ordinal(r.def_rank)} ({signed(r.def_epa_allowed)}):{" "}
          <span className="font-medium">{signed(r.edge_epa)}</span>
        </li>
      ))}
      <li className="text-[11px] text-ink-muted sm:col-span-2">Blended 2025 + 2026 EPA/play; the last figure is against a league-average pairing.</li>
    </ul>
  );
}

function DivergenceDetail({ data }: { data: DivergenceData }) {
  return (
    <div className="flex flex-col gap-0.5 text-xs">
      <Row label="Model">{modelText(data)} · home win {Math.round(data.model_home_win_prob * 100)}%</Row>
      <Row label="Market">{marketText(data)}</Row>
      {data.gap_pts !== null && <Row label="Gap">{Math.abs(data.gap_pts).toFixed(1)} pts{data.beyond_usual_pts !== null && data.kind === "model_closer" ? ` (${data.beyond_usual_pts.toFixed(1)} beyond the usual)` : ""}</Row>}
    </div>
  );
}

function AngleBlock({ angle, teams }: { angle: Angle; teams: string[] }) {
  return (
    <section className="border-t border-hairline pt-3">
      <p className="mb-1 text-sm leading-snug text-ink-secondary">
        <AngleTag type={angle.type} />
        {angle.headline}
      </p>
      {/* the matchup angle's detail lines are the same four pairings its table shows */}
      {angle.type !== "matchup" && angle.detail.length > 0 && (
        <ul className="mb-2 flex flex-col gap-0.5 text-xs text-ink-secondary">
          {angle.detail.map((d) => <li key={d}>{d}</li>)}
        </ul>
      )}
      {angle.type === "stakes" && <StakesDetail data={angle.data as StakesData} teams={teams} />}
      {angle.type === "qb" && <QbDetail data={angle.data as QbData} teams={teams} />}
      {angle.type === "form" && <FormDetail data={angle.data as FormData} teams={teams} />}
      {angle.type === "matchup" && <MatchupDetail data={angle.data as MatchupData} />}
      {angle.type === "divergence" && <DivergenceDetail data={angle.data as DivergenceData} />}
    </section>
  );
}

export default function StoryCard({ story, away, home, meta, final, frozenAt }: {
  story: StoryGame; away: string; home: string; meta: TeamMeta;
  /** set once the game has been played */
  final: FinalScore | null;
  /** set when the story shown is the one frozen before kickoff (ISO time it was generated) */
  frozenAt: string | null;
}) {
  const [expanded, setExpanded] = useState(false);
  const tier = story.tier;
  const stakes = angleOf<StakesData>(story, "stakes")?.data;
  const div = angleOf<DivergenceData>(story, "divergence")?.data;
  const top = story.angles[0];
  // collapsed card: the short versions (full report text lives in the expanded view)
  const headline = story.headline_short ?? story.headline;
  const subline = story.subline_short ?? story.subline;
  const sublineType = story.subline_type ?? story.angles[1]?.type;
  const chips = chipsFor(story, away, home);
  const big = tier === "lead";

  return (
    <article
      role="button"
      tabIndex={0}
      aria-expanded={expanded}
      onClick={() => setExpanded((v) => !v)}
      onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setExpanded((v) => !v); } }}
      className={`cursor-pointer rounded-xl border bg-surface transition hover:border-ink-muted ${
        big ? "border-ink-secondary p-4 sm:p-5" : tier === "brief" ? "border-hairline px-3 py-2.5" : "border-hairline p-4"
      }`}
    >
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <div className="flex items-baseline gap-2">
          <TeamTag code={away} record={stakes?.teams[away]?.record} meta={meta} big={big} />
          <span className="text-ink-muted">@</span>
          <TeamTag code={home} record={stakes?.teams[home]?.record} meta={meta} big={big} />
        </div>
        <p className="tabular text-xs text-ink-muted">
          {final ? (
            <span className="font-medium text-ink-secondary">Final: {away} {final.away}, {home} {final.home}</span>
          ) : (
            <>{kickoffText(story.kickoff)} · {marketText(div)}</>
          )}
        </p>
      </div>

      <p className={`mt-2 leading-snug ${big ? "text-[17px] font-medium sm:text-[18px]" : tier === "brief" ? "text-sm text-ink-secondary" : "text-[15px]"}`}>
        {!story.nothing_on_it && top && <AngleTag type={top.type} />}
        {headline}
      </p>

      {tier !== "brief" && subline && sublineType && (
        <p className="mt-1.5 text-sm leading-snug text-ink-secondary">
          <AngleTag type={sublineType} />
          {subline}
        </p>
      )}

      {tier !== "brief" && chips.length > 0 && (
        <div className="mt-2.5 flex flex-wrap gap-1.5">
          {chips.map((c) => <Chip key={c.key} tone={c.tone}>{c.text}</Chip>)}
        </div>
      )}

      {expanded && (
        <div className="mt-3 flex flex-col gap-3">
          {tier === "brief" && chips.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {chips.map((c) => <Chip key={c.key} tone={c.tone}>{c.text}</Chip>)}
            </div>
          )}
          {ANGLE_DISPLAY_ORDER.map((type) => {
            const a = story.angles.find((x) => x.type === type);
            return a ? <AngleBlock key={type} angle={a} teams={[away, home]} /> : null;
          })}
          <p className="border-t border-hairline pt-2 text-[11px] text-ink-muted">
            {frozenAt ? `Frozen before kickoff — as generated ${stampUtc(frozenAt)}.` : "Live until kickoff; refreshed Tue, Fri and Sat."}
            {story.rest_days[away] != null && story.rest_days[home] != null && ` Rest: ${away} ${story.rest_days[away]} days, ${home} ${story.rest_days[home]}.`}
          </p>
        </div>
      )}

      <p className="mt-1.5 text-center text-[11px] text-ink-muted">{expanded ? "hide detail" : "show detail"}</p>
    </article>
  );
}
