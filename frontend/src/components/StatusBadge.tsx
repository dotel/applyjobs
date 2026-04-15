const colors: Record<string, string> = {
  discovered: "bg-gray-100 text-gray-700",
  queued: "bg-blue-100 text-blue-700",
  in_progress: "bg-yellow-100 text-yellow-800",
  submitted: "bg-green-100 text-green-700",
  stuck: "bg-orange-100 text-orange-700",
  failed: "bg-red-100 text-red-700",
  resolved: "bg-emerald-100 text-emerald-700",
  unknown: "bg-gray-100 text-gray-600",
  workday: "bg-indigo-100 text-indigo-700",
  greenhouse: "bg-green-100 text-green-700",
  lever: "bg-purple-100 text-purple-700",
  icims: "bg-cyan-100 text-cyan-700",
  agent: "bg-blue-100 text-blue-700",
  manual: "bg-gray-100 text-gray-600",
  demo: "bg-gray-100 text-gray-500",
};

export default function StatusBadge({ value }: { value: string | null }) {
  const v = value || "unknown";
  const cls = colors[v] || colors.unknown;
  return (
    <span className={`inline-block px-2.5 py-0.5 rounded-full text-xs font-medium ${cls}`}>
      {v.replace(/_/g, " ")}
    </span>
  );
}
