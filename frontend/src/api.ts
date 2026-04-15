const BASE = "/api";

const TOKEN_KEY = "jobagent_token";

function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}

async function request<T>(path: string, opts?: RequestInit): Promise<T> {
  const token = getToken();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  };
  const res = await fetch(`${BASE}${path}`, { headers, ...opts });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`${res.status}: ${text}`);
  }
  return res.json();
}

// ── Types ────────────────────────────────────────────────────────────

export interface WorkExperience {
  company: string;
  title: string;
  start_date: string;
  end_date: string;
}

export interface Profile {
  id: number;
  email: string;
  name: string;
  phone: string;
  location: string;
  gender: string;
  ethnicity: string;
  linkedin: string;
  github: string;
  portfolio: string;
  resume_path: string;
  skills: string[];
  years_of_experience: number;
  work_experience: WorkExperience[];
  job_titles: string[];
  job_keywords: string[];
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  user: Profile;
}

export interface Job {
  id: number;
  title: string;
  company: string;
  url: string;
  ats_type: string | null;
  location: string | null;
  description: string | null;
  notes: string | null;
  source: string | null;
  created_at: string | null;
  posted_at: string | null;
  fit_score: number | null;
  fit_reasons: string[] | null;
}

export interface Application {
  id: number;
  job_id: number;
  status: string;
  started_at: string | null;
  submitted_at: string | null;
  error_log: string | null;
  job_title: string;
  job_company: string;
}

export interface Question {
  id: number;
  question_text: string;
  answer: string | null;
  times_seen: number;
}

export interface AgentStatus {
  running: boolean;
  result: string;
  error: string;
  events: { type: string; data: Record<string, unknown>; timestamp: string }[];
  cooldown_seconds_remaining: number;
  last_run_at: string | null;
}

export interface Stats {
  total_jobs: number;
  total_applications: number;
  submitted: number;
  in_progress: number;
  stuck: number;
  failed: number;
  pending_questions: number;
}

// ── Auth API ─────────────────────────────────────────────────────────

export interface SignupData {
  email: string;
  password: string;
  name: string;
  phone?: string;
  location?: string;
  gender?: string;
  ethnicity?: string;
  linkedin?: string;
  github?: string;
  portfolio?: string;
  resume_path?: string;
  skills?: string[];
  years_of_experience?: number;
  job_titles?: string[];
  job_keywords?: string[];
}

export const signup = (data: SignupData) =>
  request<TokenResponse>("/auth/signup", {
    method: "POST",
    body: JSON.stringify(data),
  });

export const login = (email: string, password: string) =>
  request<TokenResponse>("/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });

export const getMe = () => request<Profile>("/auth/me");

export const updateProfile = (data: Partial<Profile>) =>
  request<Profile>("/auth/profile", {
    method: "PUT",
    body: JSON.stringify(data),
  });

export async function parseResume(
  file: File
): Promise<{ skills: string[]; text_length: number }> {
  const formData = new FormData();
  formData.append("file", file);
  const res = await fetch(`${BASE}/parse-resume`, {
    method: "POST",
    body: formData,
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`${res.status}: ${text}`);
  }
  return res.json();
}

export async function uploadResume(
  file: File
): Promise<{ path: string; filename: string }> {
  const token = getToken();
  const formData = new FormData();
  formData.append("file", file);
  const res = await fetch(`${BASE}/resume`, {
    method: "POST",
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    body: formData,
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`${res.status}: ${text}`);
  }
  return res.json();
}

// ── App API ───────────────────────────────────────────────────────────

export interface JobsPage {
  items: Job[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
}

export const getJobs = (
  params: {
    page?: number;
    page_size?: number;
    search?: string;
    sort?: string;
  } = {}
) => {
  const q = new URLSearchParams();
  if (params.page)      q.set("page",      String(params.page));
  if (params.page_size) q.set("page_size", String(params.page_size));
  if (params.search)    q.set("search",    params.search);
  if (params.sort)       q.set("sort",      params.sort);
  const qs = q.toString();
  return request<JobsPage>(`/jobs${qs ? `?${qs}` : ""}`);
};
export const getApplications = () => request<Application[]>("/applications");
export const getQuestions = (answered = false) =>
  request<Question[]>(`/questions?answered=${answered}`);
export const answerQuestion = (id: number, answer: string) =>
  request<Question>(`/questions/${id}/answer`, {
    method: "POST",
    body: JSON.stringify({ answer }),
  });
export const getAgentStatus = () => request<AgentStatus>("/agent/status");
export const startAgent = (maxIterations?: number) =>
  request<{ status: string }>("/agent/start", {
    method: "POST",
    body: JSON.stringify({
      ...(maxIterations !== undefined && { max_iterations: maxIterations }),
    }),
  });

export const startJobApplyInBrowser = (jobId: number) =>
  request<{
    status: string;
    job_id: number;
    url: string;
    message: string;
  }>(`/jobs/${jobId}/apply-browser`, { method: "POST" });
export const stopAgent = () =>
  request<{ status: string }>("/agent/stop", { method: "POST" });
export const getStats = () => request<Stats>("/stats");
export const pruneStaleJobs = (maxAgeDays = 15) =>
  request<{ deleted: number; message: string }>(
    `/jobs/stale?max_age_days=${maxAgeDays}`,
    { method: "DELETE" }
  );
