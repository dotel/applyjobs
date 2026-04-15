import { useEffect, useState } from "react";
import { getStats, type Stats } from "../api";
import { Link } from "react-router-dom";

export default function Dashboard() {
  const [stats, setStats] = useState<Stats | null>(null);
  const [err, setErr] = useState("");

  useEffect(() => {
    getStats().then(setStats).catch((e) => setErr(e.message));
  }, []);

  if (err) return <p className="text-red-500">Error: {err}</p>;
  if (!stats)
    return <p className="text-gray-400 animate-pulse">Loading dashboard...</p>;

  const cards = [
    {
      label: "Jobs Discovered",
      value: stats.total_jobs,
      color: "bg-blue-500",
      link: "/jobs",
    },
    {
      label: "Applications",
      value: stats.total_applications,
      color: "bg-indigo-500",
      link: "/applications",
    },
    {
      label: "Submitted",
      value: stats.submitted,
      color: "bg-green-500",
      link: "/applications",
    },
    {
      label: "In Progress",
      value: stats.in_progress,
      color: "bg-yellow-500",
      link: "/applications",
    },
    {
      label: "Stuck",
      value: stats.stuck,
      color: "bg-orange-500",
      link: "/questions",
    },
    {
      label: "Failed",
      value: stats.failed,
      color: "bg-red-500",
      link: "/applications",
    },
    {
      label: "Pending Questions",
      value: stats.pending_questions,
      color: "bg-purple-500",
      link: "/questions",
    },
  ];

  return (
    <div>
      <h2 className="text-2xl font-bold text-gray-800 mb-6">Dashboard</h2>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mb-8">
        {cards.map((c) => (
          <Link
            key={c.label}
            to={c.link}
            className="bg-white rounded-xl shadow-sm border border-gray-100 p-5 hover:shadow-md transition-shadow"
          >
            <p className="text-sm text-gray-500 mb-1">{c.label}</p>
            <p className="text-3xl font-bold text-gray-800">{c.value}</p>
            <div className={`mt-3 h-1 w-12 rounded ${c.color}`} />
          </Link>
        ))}
      </div>

      <div className="bg-white rounded-xl shadow-sm border border-gray-100 p-6">
        <h3 className="text-lg font-semibold text-gray-700 mb-3">
          Quick Actions
        </h3>
        <div className="flex gap-3">
          <Link
            to="/agent"
            className="px-4 py-2 bg-accent text-white rounded-lg text-sm font-medium hover:bg-blue-600 transition-colors"
          >
            Start Job Search Agent
          </Link>
          <Link
            to="/questions"
            className="px-4 py-2 bg-white border border-gray-200 text-gray-700 rounded-lg text-sm font-medium hover:bg-gray-50 transition-colors"
          >
            Answer Questions ({stats.pending_questions})
          </Link>
        </div>
      </div>
    </div>
  );
}
