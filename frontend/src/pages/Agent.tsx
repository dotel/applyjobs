import { useEffect, useState, useRef } from "react";
import { getAgentStatus, startAgent, stopAgent, type AgentStatus } from "../api";

function formatCooldown(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return m > 0 ? `${m}m ${s}s` : `${s}s`;
}

export default function Agent() {
  const [status, setStatus] = useState<AgentStatus | null>(null);
  const [maxIterations, setMaxIterations] = useState(5);
  const [err, setErr] = useState("");
  const [polling, setPolling] = useState(false);
  const [cooldown, setCooldown] = useState(0);
  const eventsEndRef = useRef<HTMLDivElement>(null);

  const load = () =>
    getAgentStatus()
      .then((s) => {
        setStatus(s);
        setCooldown(s.cooldown_seconds_remaining);
      })
      .catch((e) => setErr(e.message));

  useEffect(() => { load(); }, []);

  // Poll status while running
  useEffect(() => {
    if (!polling) return;
    const id = setInterval(load, 2000);
    return () => clearInterval(id);
  }, [polling]);

  useEffect(() => {
    if (status?.running && !polling) setPolling(true);
    if (status && !status.running && polling) setPolling(false);
  }, [status?.running]);

  // Tick cooldown countdown locally every second
  useEffect(() => {
    if (cooldown <= 0) return;
    const id = setInterval(() => setCooldown((c) => Math.max(0, c - 1)), 1000);
    return () => clearInterval(id);
  }, [cooldown > 0]);

  useEffect(() => {
    eventsEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [status?.events.length]);

  const handleStart = async () => {
    setErr("");
    try {
      await startAgent(maxIterations);
      setPolling(true);
      load();
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const handleStop = async () => {
    try {
      await stopAgent();
      load();
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const eventIcon = (type: string) => {
    switch (type) {
      case "thinking": return "🧠";
      case "tool_call": return "🔧";
      case "tool_result": return "📦";
      case "message": return "💬";
      case "error": return "❌";
      default: return "·";
    }
  };

  const eventText = (e: AgentStatus["events"][0]) => {
    const d = e.data;
    switch (e.type) {
      case "thinking": return d.message as string;
      case "tool_call": {
        const args = JSON.stringify(d.args || {});
        return `${d.tool}(${args.length > 120 ? args.slice(0, 120) + "…" : args})`;
      }
      case "tool_result": {
        const r = JSON.stringify(d.result || "");
        return `${d.tool} → ${r.length > 200 ? r.slice(0, 200) + "…" : r}`;
      }
      case "message": return d.message as string;
      case "error": return d.message as string;
      default: return JSON.stringify(d);
    }
  };

  const eventColor = (type: string) => {
    switch (type) {
      case "thinking": return "text-blue-400";
      case "tool_call": return "text-yellow-400";
      case "tool_result": return "text-green-400";
      case "message": return "text-white";
      case "error": return "text-red-400";
      default: return "text-gray-400";
    }
  };

  return (
    <div>
      <div className="flex items-start justify-between mb-6">
        <div>
          <h2 className="text-2xl font-bold text-gray-800">Job Scout Agent</h2>
          <p className="text-sm text-gray-400 mt-1">
            AI-powered job discovery using Playwright + Gemini
          </p>
        </div>

        <div className="flex items-center gap-4">
          {status?.running && (
            <span className="flex items-center gap-2 text-sm text-green-600 font-medium">
              <span className="w-2 h-2 bg-green-500 rounded-full pulse-dot" />
              Running
            </span>
          )}
          {cooldown > 0 && !status?.running && (
            <span className="text-xs text-amber-600 bg-amber-50 border border-amber-200 rounded-lg px-3 py-1.5">
              ⏳ Cooldown {formatCooldown(cooldown)}
            </span>
          )}
          {status?.running ? (
            <button
              onClick={handleStop}
              className="px-4 py-2 bg-red-500 text-white rounded-lg text-sm font-medium hover:bg-red-600 transition-colors"
            >
              Stop
            </button>
          ) : (
            <button
              onClick={handleStart}
              disabled={cooldown > 0}
              className="px-4 py-2 bg-accent text-white rounded-lg text-sm font-medium hover:bg-blue-600 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
            >
              Start Search
            </button>
          )}
        </div>
      </div>

      {!status?.running && (
        <div className="bg-white rounded-xl border border-gray-100 p-5 mb-6">
          <p className="text-sm text-gray-600 mb-4">
            The agent discovers jobs and saves them to the <strong>Jobs</strong> tab.
            Open a job there and use <strong>Apply with automation</strong> to launch a
            browser (Greenhouse / Workday). If the flow pauses for missing answers, finish
            the form in that window.
          </p>

          <div className="mt-5 pt-4 border-t border-gray-100">
            <div className="flex items-center justify-between mb-2">
              <div>
                <p className="text-sm font-semibold text-gray-700">Gemini calls per run</p>
                <p className="text-xs text-gray-400 mt-0.5">
                  Each call can crawl ~3 companies. More calls = more companies covered, more tokens used.
                </p>
              </div>
              <span className="text-lg font-bold text-accent tabular-nums w-8 text-right">
                {maxIterations}
              </span>
            </div>
            <input
              type="range"
              min={5}
              max={60}
              step={5}
              value={maxIterations}
              onChange={(e) => setMaxIterations(Number(e.target.value))}
              className="w-full h-2 bg-gray-200 rounded-lg appearance-none cursor-pointer accent-blue-500"
            />
            <div className="flex justify-between text-xs text-gray-400 mt-1">
              <span>5 — quick (~15 companies)</span>
              <span>60 — thorough (~180 companies)</span>
            </div>
          </div>
        </div>
      )}

      {err && (
        <div className="bg-red-50 border border-red-200 text-red-700 rounded-lg p-4 mb-4 text-sm">
          {err}
        </div>
      )}

      {/* Result summary */}
      {status?.result && !status.running && (
        <div className="bg-green-50 border border-green-200 rounded-xl p-5 mb-6">
          <h3 className="font-semibold text-green-800 mb-2">Agent Summary</h3>
          <p className="text-sm text-green-700 whitespace-pre-wrap leading-relaxed">
            {status.result}
          </p>
        </div>
      )}

      {status?.error && (
        <div className="bg-red-50 border border-red-200 rounded-xl p-5 mb-6">
          <h3 className="font-semibold text-red-800 mb-2">Agent Error</h3>
          <p className="text-sm text-red-700">{status.error}</p>
        </div>
      )}

      {/* Event log */}
      <div className="bg-gray-900 rounded-xl overflow-hidden">
        <div className="px-5 py-3 border-b border-gray-700 flex items-center justify-between">
          <h3 className="text-sm font-semibold text-gray-300">
            Activity Log ({status?.events.length || 0} events)
          </h3>
          {polling && (
            <span className="text-xs text-gray-500 flex items-center gap-1">
              <span className="w-1.5 h-1.5 bg-green-500 rounded-full pulse-dot" />
              live
            </span>
          )}
        </div>

        <div className="max-h-[520px] overflow-y-auto p-4 space-y-1.5 font-mono text-xs">
          {!status?.events.length ? (
            <p className="text-gray-500 text-center py-10">
              No events yet. Start the agent to begin.
            </p>
          ) : (
            status.events.map((e, i) => (
              <div key={i} className={`flex gap-2 ${eventColor(e.type)}`}>
                <span className="flex-shrink-0 w-4 text-center">{eventIcon(e.type)}</span>
                <span className="text-gray-600 flex-shrink-0">
                  {new Date(e.timestamp).toLocaleTimeString()}
                </span>
                <span className="break-all leading-relaxed">{eventText(e)}</span>
              </div>
            ))
          )}
          <div ref={eventsEndRef} />
        </div>
      </div>
    </div>
  );
}
