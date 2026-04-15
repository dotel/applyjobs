import { useEffect, useState } from "react";
import { getApplications, type Application } from "../api";
import StatusBadge from "../components/StatusBadge";

export default function Applications() {
  const [apps, setApps] = useState<Application[]>([]);
  const [err, setErr] = useState("");

  useEffect(() => {
    getApplications().then(setApps).catch((e) => setErr(e.message));
  }, []);

  return (
    <div>
      <h2 className="text-2xl font-bold text-gray-800 mb-6">
        Applications ({apps.length})
      </h2>

      {err && <p className="text-red-500 mb-4">{err}</p>}

      {apps.length === 0 ? (
        <div className="text-center py-12 text-gray-400">
          <p className="text-lg mb-2">No applications yet</p>
          <p className="text-sm">Apply to jobs from the Jobs page or via CLI</p>
        </div>
      ) : (
        <div className="bg-white rounded-xl border border-gray-100 overflow-hidden">
          <table className="w-full text-sm">
            <thead>
              <tr className="bg-gray-50 text-left text-gray-500">
                <th className="px-4 py-3 font-medium">#</th>
                <th className="px-4 py-3 font-medium">Job</th>
                <th className="px-4 py-3 font-medium">Company</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3 font-medium">Started</th>
                <th className="px-4 py-3 font-medium">Submitted</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-50">
              {apps.map((a) => (
                <tr key={a.id} className="hover:bg-gray-50/50">
                  <td className="px-4 py-3 text-gray-400">{a.id}</td>
                  <td className="px-4 py-3 font-medium text-gray-800">
                    {a.job_title || `Job #${a.job_id}`}
                  </td>
                  <td className="px-4 py-3 text-gray-600">
                    {a.job_company || "—"}
                  </td>
                  <td className="px-4 py-3">
                    <StatusBadge value={a.status} />
                  </td>
                  <td className="px-4 py-3 text-gray-400">
                    {a.started_at
                      ? new Date(a.started_at).toLocaleDateString()
                      : "—"}
                  </td>
                  <td className="px-4 py-3 text-gray-400">
                    {a.submitted_at
                      ? new Date(a.submitted_at).toLocaleDateString()
                      : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
