import { useEffect, useState } from "react";
import { getQuestions, answerQuestion, type Question } from "../api";

export default function Questions() {
  const [questions, setQuestions] = useState<Question[]>([]);
  const [showAll, setShowAll] = useState(false);
  const [answers, setAnswers] = useState<Record<number, string>>({});
  const [saving, setSaving] = useState<number | null>(null);
  const [err, setErr] = useState("");

  const load = () =>
    getQuestions(showAll).then(setQuestions).catch((e) => setErr(e.message));

  useEffect(() => { load(); }, [showAll]);

  const submit = async (id: number) => {
    const text = answers[id];
    if (!text?.trim()) return;
    setSaving(id);
    try {
      await answerQuestion(id, text.trim());
      setAnswers((prev) => ({ ...prev, [id]: "" }));
      load();
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setSaving(null);
    }
  };

  return (
    <div>
      <div className="flex items-center justify-between mb-6">
        <h2 className="text-2xl font-bold text-gray-800">
          Questions ({questions.length})
        </h2>
        <label className="flex items-center gap-2 text-sm text-gray-500 cursor-pointer">
          <input
            type="checkbox"
            checked={showAll}
            onChange={(e) => setShowAll(e.target.checked)}
            className="rounded"
          />
          Show answered
        </label>
      </div>

      {err && <p className="text-red-500 mb-4">{err}</p>}

      {questions.length === 0 ? (
        <div className="text-center py-12 text-gray-400">
          <p className="text-lg mb-2">
            {showAll ? "No questions recorded" : "No pending questions"}
          </p>
          <p className="text-sm">
            Questions appear when the agent encounters unknown form fields
          </p>
        </div>
      ) : (
        <div className="space-y-4">
          {questions.map((q) => (
            <div
              key={q.id}
              className="bg-white rounded-xl border border-gray-100 p-5"
            >
              <div className="flex items-start justify-between mb-3">
                <div>
                  <p className="font-medium text-gray-800">{q.question_text}</p>
                  <p className="text-xs text-gray-400 mt-1">
                    Seen {q.times_seen} time{q.times_seen !== 1 ? "s" : ""} · ID #{q.id}
                  </p>
                </div>
              </div>

              {q.answer ? (
                <div className="bg-green-50 text-green-700 rounded-lg px-4 py-2 text-sm">
                  {q.answer}
                </div>
              ) : (
                <div className="flex gap-2">
                  <input
                    type="text"
                    value={answers[q.id] || ""}
                    onChange={(e) =>
                      setAnswers((prev) => ({ ...prev, [q.id]: e.target.value }))
                    }
                    onKeyDown={(e) => e.key === "Enter" && submit(q.id)}
                    placeholder="Type your answer..."
                    className="flex-1 px-4 py-2 border border-gray-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-accent/30 focus:border-accent"
                  />
                  <button
                    onClick={() => submit(q.id)}
                    disabled={saving === q.id || !answers[q.id]?.trim()}
                    className="px-4 py-2 bg-accent text-white rounded-lg text-sm font-medium hover:bg-blue-600 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
                  >
                    {saving === q.id ? "Saving..." : "Save"}
                  </button>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
