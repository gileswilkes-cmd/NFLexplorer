// The non-card parts of /matchups: data ages, the week's headline lines, the
// playoff picture, the method notes and the model's track record. Everything
// is read from stories_2026.json and predictions/track_record.json.

import { pctDisplay, shortDate, stampUtc, type Freshness, type PictureRow, type SnapshotGame, type StoriesDoc, type StoriesMethod } from "@/lib/stories";
import type { BasisRecord, Tally, TrackRecordDoc } from "@/lib/trackRecord";

function Panel({ children, className = "" }: { children: React.ReactNode; className?: string }) {
  return <div className={`rounded-lg border border-hairline bg-surface px-4 py-3 ${className}`}>{children}</div>;
}

const Label = ({ children }: { children: React.ReactNode }) => (
  <span className="text-[11px] font-semibold uppercase tracking-wide text-ink-muted">{children}</span>
);

/** How old every input is. The injury report gets its own line because "no
 *  report yet" is the single most misreadable state on the page. */
export function FreshnessBar({ f, generatedAt }: { f: Freshness; generatedAt: string }) {
  const inj = f.injury_report;
  const injText =
    inj.state === "none_posted"
      ? `No week ${inj.week_wanted} injury report posted yet (latest in the feed: week ${inj.latest_week_in_feed}). Player status below is from depth charts and roster lists only — a player with no flag is not confirmed fit.`
      : inj.state === "partial"
        ? `Week ${inj.week_wanted} injury report posted for ${inj.teams_reporting_this_week.length} teams so far (${inj.teams_reporting_this_week.join(", ")}); the rest show "no report yet".`
        : `Week ${inj.week_wanted} injury report posted for every team playing.`;
  return (
    <Panel>
      <p className="text-xs leading-relaxed text-ink-secondary">
        <Label>Data as of</Label>{" "}
        built {stampUtc(generatedAt)} · results through week {f.results.through_week} ({shortDate(f.results.last_game_date)}
        {f.results.week_complete ? "" : ", week still in progress"}) · ratings: 2025 blended with 2026
        {f.ratings.games_2026_range ? ` (${f.ratings.games_2026_range[0]}–${f.ratings.games_2026_range[1]} games a team)` : ""} · odds{" "}
        {f.odds.pulled_at ? stampUtc(f.odds.pulled_at) : "n/a"} ({f.odds.games_lined}/{f.odds.games} games lined
        {f.odds.book ? `, ${f.odds.book}` : ""}) · depth charts {stampUtc(f.depth_chart.as_of)}
      </p>
      <p className="mt-1.5 text-xs leading-relaxed" style={inj.state === "posted" ? undefined : { color: "var(--tier-lo-fg)" }}>
        {injText}
      </p>
    </Panel>
  );
}

export function SlateLines({ doc, onPick }: { doc: StoriesDoc; onPick: (gameId: string) => void }) {
  if (doc.slate.lines.length === 0) return null;
  return (
    <Panel>
      <ul className="flex flex-col gap-2">
        {doc.slate.lines.map((ln) => (
          <li key={ln.label} className="flex flex-col gap-0.5 sm:flex-row sm:gap-3">
            <span className="w-36 shrink-0"><Label>{ln.label}</Label></span>
            <span className="text-sm leading-snug text-ink-secondary">
              {ln.game && ln.game_id && (
                <button type="button" onClick={() => onPick(ln.game_id!)} className="mr-1.5 font-semibold text-foreground hover:underline decoration-hairline underline-offset-4">
                  {ln.game}
                </button>
              )}
              {ln.text}
            </span>
          </li>
        ))}
      </ul>
    </Panel>
  );
}

function PictureTable({ conf, rows }: { conf: string; rows: PictureRow[] }) {
  return (
    <div>
      <p className="mb-1"><Label>{conf}</Label></p>
      <table className="tabular w-full text-xs">
        <thead>
          <tr className="text-left text-ink-muted">
            <th className="w-6 font-normal" /><th className="font-normal">Team</th><th className="font-normal">W-L</th>
            <th className="text-right font-normal">Playoffs</th><th className="text-right font-normal">Division</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.team} className={`${r.position === 8 ? "border-t border-dashed border-hairline" : ""} ${r.in_playoff_position ? "text-foreground" : "text-ink-muted"}`}>
              <td>{r.position <= 7 ? r.position : ""}</td>
              <td className={r.division_leader ? "font-semibold" : ""}>{r.team}</td>
              <td>{r.record}</td>
              <td className="text-right">{pctDisplay(r.playoff_pct)}</td>
              <td className="text-right">{pctDisplay(r.division_pct)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function PlayoffPicture({ doc }: { doc: StoriesDoc }) {
  const confs = Object.keys(doc.slate.playoff_picture).sort();
  if (confs.length === 0) return null;
  return (
    <details className="rounded-lg border border-hairline bg-surface px-4 py-3" open>
      <summary className="cursor-pointer text-sm font-medium">
        Playoff picture <span className="font-normal text-ink-muted">· current order, simulated chances</span>
      </summary>
      <div className="mt-3 grid grid-cols-1 gap-5 sm:grid-cols-2">
        {confs.map((c) => <PictureTable key={c} conf={c} rows={doc.slate.playoff_picture[c]} />)}
      </div>
      <p className="mt-3 text-[11px] leading-relaxed text-ink-muted">
        Bold = division leader; seeds 1–7 above the dashed line. Chances come from {doc.method.simulation.runs.toLocaleString("en-GB")} simulations of the
        remaining schedule using the blended unit ratings, rounded to the nearest 5 (&lt;1% and &gt;99% at the extremes). Tiebreaks are approximate:{" "}
        {doc.method.simulation.tiebreaks} {doc.method.simulation.blind_spots}
      </p>
    </details>
  );
}

const rate = (t: Tally) => (t.n ? `${t.hit}/${t.n} (${Math.round((100 * t.hit) / t.n)}%)` : "0/0");

function RecordBlock({ rec }: { rec: BasisRecord }) {
  const is2025 = rec.basis === "2025";
  const span = rec.weeks.length ? `weeks ${rec.weeks[0]}–${rec.weeks[rec.weeks.length - 1]}` : "no weeks yet";
  return (
    <div className="text-xs leading-relaxed text-ink-secondary">
      <p className="font-medium text-foreground">
        {is2025 ? "2025-ratings model" : "Blended model (2025 + 2026)"} · {span} · {rec.games_graded} games graded{is2025 ? " · closed" : ""}
      </p>
      <ul className="tabular mt-1 flex flex-col gap-0.5">
        <li>Picked the winner: model {rate(rec.straight_up.model)} · market {rate(rec.straight_up.market)}</li>
        <li>
          When model and market picked different winners ({rec.different_winner.n} games): model right{" "}
          {rate({ hit: rec.different_winner.model_right, n: rec.different_winner.n, push: 0 })}
        </li>
        <li>
          Against the spread, taking the model&apos;s side: {rate(rec.ats.all)}
          {rec.ats.all.push ? `, ${rec.ats.all.push} pushes` : ""} — by tier: hero {rate(rec.ats.hero)} · standard {rate(rec.ats.standard)} · tail {rate(rec.ats.tail)}
        </li>
      </ul>
      {is2025 ? (
        <p className="mt-1">
          None of this is distinguishable from chance. The model picked winners slightly less often than the market, lost more often than not when the two
          disagreed, and was a coin flip against the spread. The standard tier is the one slice that would pass a single test on its own, but it is one of
          five slices and the hero tier — the game this page used to lead with — went the other way.
        </p>
      ) : (
        <p className="mt-1">
          {rec.games_graded < 60
            ? `Only ${rec.games_graded} games so far — far too few to say anything about this model.`
            : "Read these with the sample sizes in mind."}
        </p>
      )}
    </div>
  );
}

export function TrackRecord({ doc, method }: { doc: TrackRecordDoc | null; method: StoriesMethod | null }) {
  const base = method?.divergence?.baseline;
  const hasBlend = doc?.records.some((r) => r.basis !== "2025");
  return (
    <Panel>
      <p className="mb-2 text-sm font-medium">Track record — the model against the market</p>
      {!doc && <p className="text-xs text-ink-muted">Track record not available.</p>}
      {doc && (
        <div className="flex flex-col gap-3">
          {doc.records.map((r) => <RecordBlock key={r.basis} rec={r} />)}
          {!hasBlend && (
            <p className="text-xs leading-relaxed text-ink-secondary">
              <span className="font-medium text-foreground">Blended model (2025 + 2026)</span> · first frozen for week 13 · 0 games graded yet.
            </p>
          )}
          <p className="text-[11px] leading-relaxed text-ink-muted">
            Graded on what was frozen before each kickoff, as of {stampUtc(doc.generated_at)}. Tiers are the old page&apos;s model-v-market divergence tiers,
            kept so the grading is continuous.
            {base && (
              <> Longer history says the same: across {base.games.toLocaleString("en-GB")} games in 2016–2025 this kind of model picked a different winner from the
              closing line {Math.round(base.different_winner_rate * 100)}% of the time and was right in {Math.round(base.model_pick_wins_when_different * 100)}% of
              those. Treat a model-v-market gap as a prompt to look, not as a tip.</>
            )}
          </p>
        </div>
      )}
    </Panel>
  );
}

export function MethodNotes({ method }: { method: StoriesMethod }) {
  const w = method.weights;
  const cal = method.points_calibration;
  return (
    <Panel>
      <p className="mb-1 text-sm font-medium">What this page does</p>
      <ul className="flex list-disc flex-col gap-1 pl-4 text-xs leading-relaxed text-ink-secondary">
        <li>
          Every sentence and number is generated from data at refresh time (Tuesday, Friday and Saturday); nothing is written by hand and nothing is
          guessed. Where a source has nothing, the card says so.
        </li>
        <li>
          Games are ordered by a priority score: stakes {Math.round(w.stakes * 100)}%, who&apos;s playing {Math.round(w.qb * 100)}%, form{" "}
          {Math.round(w.form * 100)}%, matchup {Math.round(w.matchup * 100)}%, model v market {Math.round(w.divergence * 100)}%. A game only leads the page if
          something real is riding on it{method.tiers.lead_stakes_min ? ` (stakes score of ${method.tiers.lead_stakes_min} or more)` : ""}.
        </li>
        <li>
          Ratings are each team&apos;s pass and run units on offence and defence, in EPA per play: 2025 blended with 2026 so far, leaning further on 2026 as
          games are played. They know nothing about who is at quarterback, injuries or rest.
        </li>
        <li>
          The model margin converts those ratings to points (home advantage {cal.hfa.toFixed(1)}, fitted on 2016–2025). Real results scatter about{" "}
          {Math.round(cal.sigma)} points either side of it, and the market does this job better.
        </li>
        <li>{method.provable_status}</li>
        <li>
          Form compares a unit&apos;s last {method.form.window} games with its games before that and flags only a clear gap. {method.form.note}
        </li>
        <li>
          Who&apos;s playing: the projected quarterback is the top of the latest depth chart, skipping anyone ruled out or on a reserve list; past starters are
          read from play-by-play. Player lines are 2026 to date. Defensive players are not covered yet.
        </li>
      </ul>
    </Panel>
  );
}

/** A played game from before the stories layer existed: only what was frozen
 *  at the time (the old model sentence and the market line) plus the result. */
export function ArchiveRow({ g, final }: { g: SnapshotGame; final: { away: number; home: number } | null }) {
  return (
    <div className="rounded-lg border border-hairline bg-surface px-3 py-2.5 text-sm">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span className="font-semibold">{g.away} @ {g.home}</span>
        <span className="tabular text-xs text-ink-secondary">
          {final ? `Final: ${g.away} ${final.away}, ${g.home} ${final.home}` : shortDate(g.kickoff)}
        </span>
      </div>
      {g.captured && g.model ? (
        <p className="mt-1 text-xs leading-relaxed text-ink-secondary">
          <Label>Model then</Label> {g.model.verdict}{" "}
          <Label>Market then</Label>{" "}
          {g.market ? `${g.market.favourite ? `${g.market.favourite} -${g.market.spread}` : "pick 'em"} · O/U ${g.market.total}` : "no line"}
        </p>
      ) : final ? (
        <p className="mt-1 text-xs text-ink-muted">No forecast was captured before this game kicked off.</p>
      ) : null}
    </div>
  );
}
