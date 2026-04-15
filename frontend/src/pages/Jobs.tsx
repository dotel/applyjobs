import { useCallback, useEffect, useState } from "react";
import { getJobs, pruneStaleJobs, startJobApplyInBrowser, type Job, type JobsPage } from "../api";
import StatusBadge from "../components/StatusBadge";

const PAGE_SIZE = 30;

function jobSupportsAutomatedApply(ats: string | null | undefined): boolean {
  const a = (ats || "").toLowerCase();
  return a === "greenhouse" || a === "workday";
}

// ── Fit helpers ────────────────────────────────────────────────────────────

function fitColor(score: number) {
  if (score >= 75) return "bg-emerald-100 text-emerald-700";
  if (score >= 50) return "bg-yellow-100 text-yellow-700";
  return "bg-red-100 text-red-600";
}

function FitBadge({ score }: { score: number | null }) {
  if (score === null || score === undefined) return null;
  return (
    <span
      className={`inline-flex items-center px-2 py-0.5 rounded-full text-xs font-semibold ${fitColor(score)}`}
      title="Match score from job description: skills and experience vs your profile"
    >
      {score}% match
    </span>
  );
}

function FitMeter({ score }: { score: number }) {
  const color =
    score >= 75 ? "bg-emerald-500" : score >= 50 ? "bg-yellow-400" : "bg-red-400";
  return (
    <div className="w-full bg-gray-100 rounded-full h-2 mt-1">
      <div className={`${color} h-2 rounded-full transition-all`} style={{ width: `${score}%` }} />
    </div>
  );
}

// ── Date helpers ───────────────────────────────────────────────────────────

function formatPostedDate(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  const now = new Date();
  const diffMs = now.getTime() - d.getTime();
  const diffDays = Math.floor(diffMs / 86_400_000);
  if (diffDays === 0) return "Posted today";
  if (diffDays === 1) return "Posted yesterday";
  if (diffDays < 7) return `Posted ${diffDays}d ago`;
  if (diffDays < 30) return `Posted ${Math.floor(diffDays / 7)}w ago`;
  return `Posted ${d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: diffDays > 365 ? "numeric" : undefined })}`;
}

// ── Sort (server-side across all jobs; API orders before pagination) ───────

type SortKey = "fit_desc" | "fit_asc" | "title" | "company" | "newest" | "oldest" | "posted_newest" | "posted_oldest";

const SORT_OPTIONS: { value: SortKey; label: string }[] = [
  { value: "fit_desc",      label: "Best match first" },
  { value: "fit_asc",       label: "Worst match first" },
  { value: "posted_newest", label: "Posted: newest first" },
  { value: "posted_oldest", label: "Posted: oldest first" },
  { value: "title",         label: "Title A–Z" },
  { value: "company",       label: "Company A–Z" },
  { value: "newest",        label: "Saved: newest first" },
  { value: "oldest",        label: "Saved: oldest first" },
];

// ── Pagination controls ────────────────────────────────────────────────────

function Pagination({
  page, totalPages, onPage,
}: { page: number; totalPages: number; onPage: (p: number) => void }) {
  if (totalPages <= 1) return null;

  const pages: (number | "…")[] = [];
  if (totalPages <= 7) {
    for (let i = 1; i <= totalPages; i++) pages.push(i);
  } else {
    pages.push(1);
    if (page > 3) pages.push("…");
    for (let i = Math.max(2, page - 1); i <= Math.min(totalPages - 1, page + 1); i++) pages.push(i);
    if (page < totalPages - 2) pages.push("…");
    pages.push(totalPages);
  }

  const btn = (label: string | number, target: number, active = false, disabled = false) => (
    <button
      key={`${label}-${target}`}
      onClick={() => !disabled && onPage(target)}
      disabled={disabled}
      className={`min-w-[2rem] h-8 px-2 rounded text-sm font-medium transition-colors
        ${active
          ? "bg-accent text-white"
          : disabled
          ? "text-gray-300 cursor-default"
          : "text-gray-600 hover:bg-gray-100"
        }`}
    >
      {label}
    </button>
  );

  return (
    <div className="flex items-center justify-center gap-1 mt-6">
      {btn("←", page - 1, false, page === 1)}
      {pages.map((p, i) =>
        p === "…"
          ? <span key={`ellipsis-${i}`} className="px-1 text-gray-400 text-sm">…</span>
          : btn(p, p as number, p === page)
      )}
      {btn("→", page + 1, false, page === totalPages)}
    </div>
  );
}

// ── Main component ─────────────────────────────────────────────────────────

export default function Jobs() {
  const [data, setData]         = useState<JobsPage | null>(null);
  const [selected, setSelected] = useState<Job | null>(null);
  const [err, setErr]           = useState("");
  const [loading, setLoading]   = useState(false);

  const [search, setSearch]     = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [sort, setSort]         = useState<SortKey>("fit_desc");
  const [page, setPage]         = useState(1);
  const [pruning, setPruning]   = useState(false);
  const [pruneMsg, setPruneMsg] = useState("");
  const [applyingId, setApplyingId] = useState<number | null>(null);
  const [applyMsg, setApplyMsg]   = useState("");
  const [applyErr, setApplyErr]   = useState("");

  // Debounce search → avoids a request per keystroke
  useEffect(() => {
    const t = setTimeout(() => setDebouncedSearch(search), 350);
    return () => clearTimeout(t);
  }, [search]);

  // Reset to page 1 when search or sort changes
  useEffect(() => { setPage(1); }, [debouncedSearch, sort]);

  const load = useCallback(() => {
    setLoading(true);
    setErr("");
    getJobs({ page, page_size: PAGE_SIZE, search: debouncedSearch, sort })
      .then((d) => {
        setData(d);
        // Keep detail panel in sync
        if (selected) {
          const refreshed = d.items.find((j) => j.id === selected.id);
          if (refreshed) setSelected(refreshed);
        }
      })
      .catch((e) => setErr(e.message))
      .finally(() => setLoading(false));
  }, [page, debouncedSearch, sort]);

  useEffect(() => { load(); }, [load]);

  const handlePrune = useCallback(async () => {
    setPruning(true);
    setPruneMsg("");
    try {
      const result = await pruneStaleJobs();
      const msg = result.deleted > 0 ? `Removed ${result.deleted}` : "Nothing to prune";
      setPruneMsg(msg);
      if (result.deleted > 0) load();
    } catch (e: unknown) {
      setPruneMsg(e instanceof Error ? e.message : "Prune failed");
    } finally {
      setPruning(false);
      setTimeout(() => setPruneMsg(""), 4000);
    }
  }, [load]);

  const handleApplyInBrowser = useCallback(async (j: Job) => {
    setApplyErr("");
    setApplyMsg("");
    setApplyingId(j.id);
    try {
      const r = await startJobApplyInBrowser(j.id);
      setApplyMsg(r.message || "Browser starting — check for a Chromium window.");
      setTimeout(() => setApplyMsg(""), 8000);
    } catch (e: unknown) {
      setApplyErr(e instanceof Error ? e.message : "Could not start apply");
      setTimeout(() => setApplyErr(""), 10000);
    } finally {
      setApplyingId(null);
    }
  }, []);

  const displayItems = data?.items ?? [];

  const total      = data?.total ?? 0;
  const totalPages = data?.total_pages ?? 1;

  return (
    <div>
      {/* Header */}
      <div className="flex items-center justify-between mb-4">
        <h2 className="text-2xl font-bold text-gray-800">
          Jobs
          {data && (
            <span className="ml-2 text-base font-normal text-gray-400">
              {debouncedSearch
                ? `${total} result${total !== 1 ? "s" : ""}`
                : `${total} total`}
            </span>
          )}
        </h2>
        <div className="flex items-center gap-3">
          {pruneMsg && (
            <span className="text-xs text-gray-400">{pruneMsg}</span>
          )}
          <button
            onClick={handlePrune}
            disabled={pruning}
            className="text-sm text-red-400 hover:text-red-600 disabled:opacity-40"
            title="Delete discovered jobs older than 15 days with no application history"
          >
            {pruning ? "Pruning…" : "Prune stale"}
          </button>
          <button onClick={load} className="text-sm text-accent hover:underline">
            Refresh
          </button>
        </div>
      </div>

      {/* Search + sort bar */}
      <div className="flex gap-3 mb-5">
        <div className="relative flex-1">
          <svg
            className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-gray-400"
            fill="none" stroke="currentColor" viewBox="0 0 24 24"
          >
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
              d="M21 21l-4.35-4.35M17 11A6 6 0 1 1 5 11a6 6 0 0 1 12 0z" />
          </svg>
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search title, company, location…"
            className="w-full pl-9 pr-8 py-2 text-sm border border-gray-200 rounded-lg bg-white focus:outline-none focus:ring-2 focus:ring-accent/30 focus:border-accent"
          />
          {search && (
            <button
              onClick={() => setSearch("")}
              className="absolute right-3 top-1/2 -translate-y-1/2 text-gray-400 hover:text-gray-600 text-xs"
            >
              ✕
            </button>
          )}
        </div>

        <select
          value={sort}
          onChange={(e) => setSort(e.target.value as SortKey)}
          className="text-sm border border-gray-200 rounded-lg px-3 py-2 bg-white focus:outline-none focus:ring-2 focus:ring-accent/30 focus:border-accent cursor-pointer"
        >
          {SORT_OPTIONS.map((o) => (
            <option key={o.value} value={o.value}>{o.label}</option>
          ))}
        </select>
      </div>

      {err && <p className="text-red-500 mb-4">{err}</p>}
      {applyMsg && (
        <p className="text-sm text-emerald-700 bg-emerald-50 border border-emerald-100 rounded-lg px-3 py-2 mb-3">{applyMsg}</p>
      )}
      {applyErr && (
        <p className="text-sm text-red-600 bg-red-50 border border-red-100 rounded-lg px-3 py-2 mb-3 whitespace-pre-wrap">{applyErr}</p>
      )}

      <div className="flex gap-6">
        {/* Job list */}
        <div className="flex-1">
          {/* Loading skeleton */}
          {loading && (
            <div className="space-y-3">
              {Array.from({ length: 6 }).map((_, i) => (
                <div key={i} className="bg-white rounded-lg border border-gray-100 p-4 animate-pulse">
                  <div className="h-4 bg-gray-100 rounded w-2/3 mb-2" />
                  <div className="h-3 bg-gray-100 rounded w-1/3" />
                </div>
              ))}
            </div>
          )}

          {!loading && displayItems.length === 0 && (
            <div className="text-center py-12 text-gray-400">
              {total === 0 && !debouncedSearch ? (
                <>
                  <p className="text-lg mb-2">No jobs discovered yet</p>
                  <p className="text-sm">Start the agent to search for jobs</p>
                </>
              ) : (
                <>
                  <p className="text-lg mb-2">No jobs match "{debouncedSearch}"</p>
                  <button onClick={() => setSearch("")} className="text-sm text-accent hover:underline">
                    Clear search
                  </button>
                </>
              )}
            </div>
          )}

          {!loading && (
            <div className="space-y-3">
              {displayItems.map((j) => (
                <div
                  key={j.id}
                  onClick={() => setSelected(j)}
                  className={`bg-white rounded-lg border p-4 cursor-pointer transition-all hover:shadow-sm ${
                    selected?.id === j.id ? "border-accent shadow-sm" : "border-gray-100"
                  }`}
                >
                  <div className="flex items-start justify-between">
                    <div className="min-w-0 flex-1">
                      <h3 className="font-semibold text-gray-800 truncate">{j.title}</h3>
                      <p className="text-sm text-gray-500">{j.company}</p>
                      {j.location && (
                        <p className="text-xs text-gray-400 mt-1">{j.location}</p>
                      )}
                      {j.posted_at && (
                        <p className="text-xs text-gray-400 mt-0.5">{formatPostedDate(j.posted_at)}</p>
                      )}
                    </div>
                    <div className="flex flex-col items-end gap-1.5 ml-3 flex-shrink-0">
                      <div className="flex gap-2">
                        <StatusBadge value={j.ats_type} />
                        <StatusBadge value={j.source} />
                      </div>
                      <FitBadge score={j.fit_score} />
                      <button
                        type="button"
                        title={
                          jobSupportsAutomatedApply(j.ats_type)
                            ? "Opens a real browser to fill the application; finish manually if it pauses."
                            : "Automated apply supports Greenhouse and Workday only."
                        }
                        disabled={!jobSupportsAutomatedApply(j.ats_type) || applyingId !== null}
                        onClick={(e) => {
                          e.stopPropagation();
                          handleApplyInBrowser(j);
                        }}
                        className="mt-1 px-3 py-1.5 rounded-lg text-xs font-semibold text-white bg-accent hover:bg-blue-600 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
                      >
                        {applyingId === j.id ? "Starting…" : "Apply with automation"}
                      </button>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* Page info + controls */}
          {!loading && total > 0 && (
            <>
              <p className="text-xs text-gray-400 text-center mt-4">
                Page {page} of {totalPages} · {PAGE_SIZE * (page - 1) + 1}–{Math.min(PAGE_SIZE * page, total)} of {total} jobs
              </p>
              <Pagination page={page} totalPages={totalPages} onPage={(p) => { setPage(p); setSelected(null); }} />
            </>
          )}
        </div>

        {/* Detail panel */}
        {selected && (
          <div className="w-96 bg-white rounded-xl border border-gray-100 p-6 flex-shrink-0 h-fit sticky top-8">
            <div className="flex items-center justify-between mb-4">
              <h3 className="text-lg font-bold text-gray-800 truncate pr-2">{selected.title}</h3>
              <button onClick={() => setSelected(null)} className="text-gray-400 hover:text-gray-600 flex-shrink-0">✕</button>
            </div>

            {selected.fit_score !== null && selected.fit_score !== undefined && (
              <div className="mb-5 p-3 rounded-lg bg-gray-50 border border-gray-100">
                <div className="flex items-center justify-between mb-1">
                  <span className="text-xs font-semibold text-gray-500 uppercase tracking-wide">Match Score</span>
                  <span className={`text-sm font-bold ${selected.fit_score >= 75 ? "text-emerald-600" : selected.fit_score >= 50 ? "text-yellow-600" : "text-red-500"}`}>
                    {selected.fit_score}%
                  </span>
                </div>
                <FitMeter score={selected.fit_score} />
                {selected.fit_reasons && selected.fit_reasons.length > 0 && (
                  <ul className="mt-2 space-y-1">
                    {selected.fit_reasons.map((r, i) => (
                      <li key={i} className="text-xs text-gray-600">{r}</li>
                    ))}
                  </ul>
                )}
              </div>
            )}

            <dl className="space-y-3 text-sm">
              <div>
                <dt className="text-gray-400">Company</dt>
                <dd className="text-gray-800 font-medium">{selected.company}</dd>
              </div>
              {selected.location && (
                <div>
                  <dt className="text-gray-400">Location</dt>
                  <dd className="text-gray-800">{selected.location}</dd>
                </div>
              )}
              <div>
                <dt className="text-gray-400">ATS</dt>
                <dd><StatusBadge value={selected.ats_type} /></dd>
              </div>
              {selected.posted_at && (
                <div>
                  <dt className="text-gray-400">Posted</dt>
                  <dd className="text-gray-800">{formatPostedDate(selected.posted_at)}</dd>
                </div>
              )}
              {selected.notes && (
                <div>
                  <dt className="text-gray-400">Agent Notes</dt>
                  <dd className="text-gray-700 bg-blue-50 rounded-lg p-3 text-xs leading-relaxed">{selected.notes}</dd>
                </div>
              )}
              {selected.description && (
                <div>
                  <dt className="text-gray-400">Description</dt>
                  <dd className="text-gray-600 text-xs leading-relaxed max-h-48 overflow-y-auto">{selected.description}</dd>
                </div>
              )}
              <div className="flex flex-col gap-2 mt-2">
                <button
                  type="button"
                  title={
                    jobSupportsAutomatedApply(selected.ats_type)
                      ? "Launches Playwright in a visible window."
                      : "Greenhouse and Workday only."
                  }
                  disabled={!jobSupportsAutomatedApply(selected.ats_type) || applyingId !== null}
                  onClick={() => handleApplyInBrowser(selected)}
                  className="px-4 py-2 bg-accent text-white rounded-lg text-sm font-medium hover:bg-blue-600 disabled:opacity-40 disabled:cursor-not-allowed transition-colors text-left"
                >
                  {applyingId === selected.id ? "Starting browser…" : "Apply with automation"}
                </button>
                <a
                  href={selected.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-block px-4 py-2 border border-gray-200 text-gray-700 rounded-lg text-sm font-medium hover:bg-gray-50 transition-colors text-center"
                >
                  Open posting in your browser →
                </a>
              </div>
            </dl>
          </div>
        )}
      </div>
    </div>
  );
}
