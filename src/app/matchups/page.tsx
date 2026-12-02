"use client";

// /matchups — the week's stories (docs/MATCHUPS_SPEC.md). A renderer only:
// every card is drawn from public/data/matchups/stories_2026.json (the
// upcoming week, rebuilt each refresh) or, for a game that has kicked off,
// from the story frozen into public/data/predictions/week_{N}.json.

import { Suspense, useEffect, useMemo, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { defaultWeek, type ScheduleDoc, type ScheduleGame } from "@/lib/matchups";
import { shortDate, type SnapshotDoc, type SnapshotGame, type StoriesDoc, type StoryGame, type Tier } from "@/lib/stories";
import type { TrackRecordDoc } from "@/lib/trackRecord";
import type { TeamIndex, TeamIndexEntry } from "@/lib/types";
import StoryCard from "@/components/matchups/StoryCard";
import { ArchiveRow, FreshnessBar, MethodNotes, PlayoffPicture, SlateLines, TrackRecord } from "@/components/matchups/SlatePanels";

type SortMode = "story" | "kickoff";

const getJson = <T,>(url: string): Promise<T> =>
  fetch(url).then((r) => { if (!r.ok) throw new Error(url); return r.json() as Promise<T>; });

function Select({ label, value, onChange, children }: {
  label: string; value: string; onChange: (v: string) => void; children: React.ReactNode;
}) {
  return (
    <label className="flex flex-col gap-1">
      <span className="text-xs font-medium text-ink-muted">{label}</span>
      <select value={value} onChange={(e) => onChange(e.target.value)} className="rounded border border-hairline bg-surface px-2 py-1.5 text-sm">
        {children}
      </select>
    </label>
  );
}

function weekDateRange(games: { date: string }[]): string {
  const dates = games.map((g) => g.date).sort();
  if (!dates.length) return "";
  const first = shortDate(dates[0]), last = shortDate(dates[dates.length - 1]);
  return first === last ? first : `${first} – ${last}`;
}

function Heading({ children }: { children: React.ReactNode }) {
  return <h2 className="text-xs font-semibold uppercase tracking-wide text-ink-muted">{children}</h2>;
}

interface Row {
  game: ScheduleGame;
  story: StoryGame | null;
  /** ISO time the frozen story was generated; null when the story is the live one */
  frozenAt: string | null;
  snapshot: SnapshotGame | null;
  final: { away: number; home: number } | null;
}

const TIER_POS: Record<Tier, number> = { lead: 0, standard: 1, brief: 2 };

function MatchupsInner() {
  const params = useSearchParams();
  const router = useRouter();

  const [schedule, setSchedule] = useState<ScheduleDoc | null>(null);
  const [teamIndex, setTeamIndex] = useState<TeamIndex | null>(null);
  const [stories, setStories] = useState<StoriesDoc | null>(null);
  const [track, setTrack] = useState<TrackRecordDoc | null>(null);
  const [snapshots, setSnapshots] = useState<Record<string, SnapshotDoc | "missing">>({});
  const [error, setError] = useState(false);

  useEffect(() => {
    Promise.all([getJson<ScheduleDoc>("/data/matchups/schedule_2026.json"), getJson<TeamIndex>("/data/teams/index.json")])
      .then(([s, t]) => { setSchedule(s); setTeamIndex(t); })
      .catch(() => setError(true));
    // Supplementary: the page still lists the fixtures without them.
    getJson<StoriesDoc>("/data/matchups/stories_2026.json").then(setStories).catch(() => setStories(null));
    getJson<TrackRecordDoc>("/data/predictions/track_record.json").then(setTrack).catch(() => setTrack(null));
  }, []);

  const weekParam = params.get("week");
  const week = weekParam && schedule?.weeks[weekParam] ? weekParam : schedule ? defaultWeek(schedule) : null;

  useEffect(() => {
    if (schedule && week && !weekParam) {
      const q = new URLSearchParams(params.toString());
      q.set("week", week);
      router.replace(`/matchups?${q}`);
    }
  }, [schedule, week, weekParam, params, router]);

  // The frozen snapshot for the chosen week (played games, and past weeks).
  useEffect(() => {
    if (!week || snapshots[week]) return;
    getJson<SnapshotDoc>(`/data/predictions/week_${week}.json`)
      .then((d) => setSnapshots((m) => ({ ...m, [week]: d })))
      .catch(() => setSnapshots((m) => ({ ...m, [week]: "missing" })));
  }, [week, snapshots]);

  const teamMeta: Record<string, TeamIndexEntry> = useMemo(() => {
    const out: Record<string, TeamIndexEntry> = {};
    for (const t of teamIndex?.teams ?? []) out[t.franchise] = t;
    return out;
  }, [teamIndex]);

  const sort: SortMode = params.get("sort") === "kickoff" ? "kickoff" : "story";
  const isStoriesWeek = !!stories && !!week && String(stories.week) === week;
  const snapshotState = week ? snapshots[week] : undefined;
  const snapshot = snapshotState && snapshotState !== "missing" ? snapshotState : null;

  const rows: Row[] = useMemo(() => {
    if (!schedule || !week) return [];
    return (schedule.weeks[week] ?? []).map((game) => {
      const final = game.away_score !== null && game.home_score !== null ? { away: game.away_score, home: game.home_score } : null;
      const snap = snapshot?.games.find((g) => g.game_id === game.game_id) ?? null;
      const live = isStoriesWeek ? stories!.games.find((g) => g.game_id === game.game_id) ?? null : null;
      // A game that has kicked off shows what was frozen before it did.
      const frozen = snap?.stories ?? null;
      const useFrozen = !!frozen && (final !== null || !live);
      const story = useFrozen ? frozen : live;
      return { game, story, frozenAt: useFrozen ? frozen!.generated_at ?? snapshot?.captured_at ?? null : null, snapshot: snap, final };
    });
  }, [schedule, week, snapshot, stories, isStoriesWeek]);

  const withStory = rows.filter((r) => r.story);
  const withoutStory = rows.filter((r) => !r.story);
  const byKickoff = (a: Row, b: Row) =>
    a.game.date.localeCompare(b.game.date) || (a.story?.kickoff.time_et ?? "").localeCompare(b.story?.kickoff.time_et ?? "") || a.game.game_id.localeCompare(b.game.game_id);
  const byStory = (a: Row, b: Row) => TIER_POS[a.story!.tier] - TIER_POS[b.story!.tier] || b.story!.priority - a.story!.priority;
  const ordered = [...withStory].sort(sort === "kickoff" ? byKickoff : byStory);

  const setParam = (key: string, value: string) => {
    const q = new URLSearchParams(params.toString());
    q.set(key, value);
    router.replace(`/matchups?${q}`);
  };
  const jumpTo = (gameId: string) => {
    document.getElementById(`game-${gameId}`)?.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  const card = (r: Row) => (
    <div key={r.game.game_id} id={`game-${r.game.game_id}`} className="scroll-mt-4">
      <StoryCard story={r.story!} away={r.game.away} home={r.game.home} meta={teamMeta} final={r.final} frozenAt={r.frozenAt} />
    </div>
  );

  const loading = !schedule || !teamIndex || !week;
  const weeks = schedule ? Object.keys(schedule.weeks).sort((a, b) => Number(a) - Number(b)) : [];
  const allPlayed = rows.length > 0 && rows.every((r) => r.final);
  const nonePlayed = rows.every((r) => !r.final);

  return (
    <main className="mx-auto flex w-full max-w-5xl flex-col gap-5 px-4 py-8 sm:px-6 sm:py-10">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h1 className="text-2xl font-semibold tracking-tight">Matchups</h1>
        <p className="text-sm text-ink-muted">2026 season · what matters in each game this week</p>
      </div>

      {error && <p className="text-ink-muted">Couldn&apos;t load matchup data.</p>}
      {loading && !error && <p className="text-ink-muted">Loading…</p>}

      {!loading && !error && (
        <>
          <div className="flex flex-wrap items-end gap-3">
            <Select label="Week" value={week} onChange={(v) => setParam("week", v)}>
              {weeks.map((w) => (
                <option key={w} value={w}>Week {w} ({weekDateRange(schedule.weeks[w])})</option>
              ))}
            </Select>
            {withStory.length > 0 && (
              <Select label="Order" value={sort} onChange={(v) => setParam("sort", v)}>
                <option value="story">Biggest story first</option>
                <option value="kickoff">Kickoff time</option>
              </Select>
            )}
          </div>

          {isStoriesWeek && (
            <>
              <FreshnessBar f={stories.freshness} generatedAt={stories.generated_at} />
              <SlateLines doc={stories} onPick={jumpTo} />
            </>
          )}

          {rows.length === 0 && <p className="text-ink-muted">No games found for week {week}.</p>}

          {withStory.length > 0 && sort === "story" && (
            <>
              {(["lead", "standard", "brief"] as Tier[]).map((tier) => {
                const group = ordered.filter((r) => r.story!.tier === tier);
                if (group.length === 0) return null;
                return (
                  <section key={tier} className="flex flex-col gap-3">
                    <Heading>{tier === "lead" ? "The games that matter most" : tier === "standard" ? "Also worth knowing" : "The rest of the slate"}</Heading>
                    <div className={tier === "lead" ? "flex flex-col gap-4" : tier === "standard" ? "grid grid-cols-1 gap-3 md:grid-cols-2" : "grid grid-cols-1 gap-2 md:grid-cols-2"}>
                      {group.map(card)}
                    </div>
                  </section>
                );
              })}
            </>
          )}
          {withStory.length > 0 && sort === "kickoff" && <div className="flex flex-col gap-3">{ordered.map(card)}</div>}

          {withoutStory.length > 0 && (
            <section className="flex flex-col gap-3">
              <Heading>
                {allPlayed || !nonePlayed
                  ? "Played before this page told stories — what was frozen at the time"
                  : "Fixtures"}
              </Heading>
              {nonePlayed && !isStoriesWeek && (
                <p className="text-sm text-ink-muted">
                  Stories are built for the upcoming week only{stories ? ` (currently week ${stories.week})` : ""}. This week&apos;s will appear once it is next up.
                </p>
              )}
              <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                {withoutStory.map((r) => (
                  <ArchiveRow
                    key={r.game.game_id}
                    g={r.snapshot ?? { game_id: r.game.game_id, away: r.game.away, home: r.game.home, kickoff: r.game.date, captured: false }}
                    final={r.final}
                  />
                ))}
              </div>
              {(allPlayed || !nonePlayed) && (
                <p className="text-[11px] text-ink-muted">
                  These forecasts came from the 2025-ratings model and are shown exactly as frozen before kickoff; they are graded in the track record below.
                </p>
              )}
            </section>
          )}

          {isStoriesWeek && <PlayoffPicture doc={stories} />}
          <TrackRecord doc={track} method={stories?.method ?? null} />
          {stories && <MethodNotes method={stories.method} />}
        </>
      )}
    </main>
  );
}

export default function MatchupsPage() {
  return (
    <Suspense fallback={
      <main className="mx-auto flex w-full max-w-5xl flex-col gap-5 px-4 py-8 sm:px-6 sm:py-10">
        <h1 className="text-2xl font-semibold tracking-tight">Matchups</h1>
        <p className="text-ink-muted">Loading…</p>
      </main>
    }>
      <MatchupsInner />
    </Suspense>
  );
}
