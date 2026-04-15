import { useState, useRef, useEffect, type FormEvent } from "react";
import { getMe, updateProfile, uploadResume, parseResume, type Profile, type WorkExperience } from "../api";
import { useAuth } from "../context/AuthContext";

// ── Reusable primitives ───────────────────────────────────────────────

function SectionCard({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="bg-white rounded-xl border border-gray-100 shadow-sm p-6">
      <h2 className="text-base font-semibold text-gray-700 mb-5">{title}</h2>
      {children}
    </div>
  );
}

function Field({ label, optional, children }: {
  label: string; optional?: boolean; children: React.ReactNode;
}) {
  return (
    <div>
      <label className="block text-sm font-medium text-gray-600 mb-1">
        {label}
        {optional && <span className="text-gray-400 text-xs ml-1">(optional)</span>}
      </label>
      {children}
    </div>
  );
}

const inputCls =
  "w-full border border-gray-200 rounded-lg px-3 py-2 text-sm text-gray-800 focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent";

function SaveRow({ loading, saved }: { loading: boolean; saved: boolean }) {
  return (
    <div className="flex items-center gap-3 pt-2">
      <button type="submit" disabled={loading}
        className="px-5 py-2 bg-blue-600 hover:bg-blue-700 disabled:opacity-50 text-white text-sm font-medium rounded-lg transition-colors">
        {loading ? "Saving…" : "Save changes"}
      </button>
      {saved && <span className="text-sm text-green-600 font-medium">✓ Saved</span>}
    </div>
  );
}

// ── Tag input ─────────────────────────────────────────────────────────

function TagInput({ values, onChange, placeholder }: {
  values: string[]; onChange: (v: string[]) => void; placeholder?: string;
}) {
  const [input, setInput] = useState("");
  function add() {
    const t = input.trim();
    if (t && !values.includes(t)) onChange([...values, t]);
    setInput("");
  }
  return (
    <div className="space-y-2">
      <div className="flex gap-2">
        <input type="text" value={input} onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" || e.key === ",") { e.preventDefault(); add(); } }}
          placeholder={placeholder} className={inputCls}
        />
        <button type="button" onClick={add}
          className="px-3 py-2 text-sm border border-blue-200 text-blue-600 rounded-lg hover:bg-blue-50 transition-colors">
          Add
        </button>
      </div>
      {values.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {values.map((v) => (
            <span key={v} className="inline-flex items-center gap-1.5 bg-blue-50 text-blue-700 text-xs rounded-full px-3 py-1 border border-blue-100">
              {v}
              <button type="button" onClick={() => onChange(values.filter((x) => x !== v))} className="hover:text-red-500">×</button>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

// ── Personal info ─────────────────────────────────────────────────────

function PersonalSection({ profile }: { profile: Profile }) {
  const { login: authLogin } = useAuth();
  const [name, setName] = useState(profile.name);
  const [phone, setPhone] = useState(profile.phone);
  const [location, setLocation] = useState(profile.location);
  const [gender, setGender] = useState(profile.gender);
  const [ethnicity, setEthnicity] = useState(profile.ethnicity);
  const [linkedin, setLinkedin] = useState(profile.linkedin);
  const [github, setGithub] = useState(profile.github);
  const [portfolio, setPortfolio] = useState(profile.portfolio);
  const [loading, setLoading] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState("");

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (name.trim().split(" ").length < 2) { setError("Please enter your first and last name"); return; }
    setError(""); setLoading(true); setSaved(false);
    try {
      const updated = await updateProfile({
        name,
        phone,
        location,
        gender,
        ethnicity,
        linkedin,
        github,
        portfolio,
      });
      const token = localStorage.getItem("jobagent_token")!;
      authLogin({ access_token: token, token_type: "bearer", user: updated });
      setSaved(true); setTimeout(() => setSaved(false), 3000);
    } catch (err) { setError(err instanceof Error ? err.message : "Save failed"); }
    finally { setLoading(false); }
  }

  return (
    <SectionCard title="Personal info">
      <form onSubmit={handleSubmit} className="space-y-4">
        {error && <p className="text-sm text-red-500">{error}</p>}
        <Field label="Full name">
          <input type="text" value={name} onChange={(e) => setName(e.target.value)} required className={inputCls} />
        </Field>
        <div className="grid grid-cols-2 gap-4">
          <Field label="Phone" optional>
            <input type="text" value={phone} onChange={(e) => setPhone(e.target.value)} className={inputCls} />
          </Field>
          <Field label="Location" optional>
            <input type="text" value={location} onChange={(e) => setLocation(e.target.value)} className={inputCls} />
          </Field>
        </div>
        <div className="grid grid-cols-2 gap-4">
          <Field label="Gender" optional>
            <select value={gender} onChange={(e) => setGender(e.target.value)} className={inputCls}>
              <option value="">Prefer not to say</option>
              <option value="Female">Female</option>
              <option value="Male">Male</option>
              <option value="Non-binary">Non-binary</option>
              <option value="Prefer to self-describe">Prefer to self-describe</option>
            </select>
          </Field>
          <Field label="Ethnicity" optional>
            <select value={ethnicity} onChange={(e) => setEthnicity(e.target.value)} className={inputCls}>
              <option value="">Prefer not to say</option>
              <option value="American Indian or Alaska Native">American Indian or Alaska Native</option>
              <option value="Asian">Asian</option>
              <option value="Black or African American">Black or African American</option>
              <option value="Hispanic or Latino">Hispanic or Latino</option>
              <option value="Native Hawaiian or Other Pacific Islander">Native Hawaiian or Other Pacific Islander</option>
              <option value="White">White</option>
              <option value="Two or more races">Two or more races</option>
              <option value="Prefer to self-describe">Prefer to self-describe</option>
            </select>
          </Field>
        </div>
        <Field label="LinkedIn URL" optional>
          <input type="text" value={linkedin} onChange={(e) => setLinkedin(e.target.value)} className={inputCls} />
        </Field>
        <div className="grid grid-cols-2 gap-4">
          <Field label="GitHub URL" optional>
            <input type="text" value={github} onChange={(e) => setGithub(e.target.value)} className={inputCls} />
          </Field>
          <Field label="Portfolio URL" optional>
            <input type="text" value={portfolio} onChange={(e) => setPortfolio(e.target.value)} className={inputCls} />
          </Field>
        </div>
        <SaveRow loading={loading} saved={saved} />
      </form>
    </SectionCard>
  );
}

// ── Resume ────────────────────────────────────────────────────────────

function ResumeSection({ currentPath, onSkillsExtracted }: {
  currentPath: string; onSkillsExtracted: (skills: string[]) => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [parsing, setParsing] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [saved, setSaved] = useState(false);
  const [parsedCount, setParsedCount] = useState(0);
  const [error, setError] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);

  async function handleFileChange(picked: File | null) {
    setFile(picked); setSaved(false); setParsedCount(0);
    if (!picked) return;
    setParsing(true);
    try {
      const { skills } = await parseResume(picked);
      if (skills.length > 0) { onSkillsExtracted(skills); setParsedCount(skills.length); }
    } catch { /* ignore */ } finally { setParsing(false); }
  }

  async function handleUpload(e: FormEvent) {
    e.preventDefault();
    if (!file) return;
    setError(""); setUploading(true); setSaved(false);
    try {
      await uploadResume(file);
      setSaved(true); setTimeout(() => setSaved(false), 3000);
    } catch (err) { setError(err instanceof Error ? err.message : "Upload failed"); }
    finally { setUploading(false); }
  }

  const currentFilename = currentPath ? currentPath.split("/").pop() : null;

  return (
    <SectionCard title="Resume">
      <form onSubmit={handleUpload} className="space-y-4">
        {error && <p className="text-sm text-red-500">{error}</p>}
        {currentFilename && !file && (
          <div className="flex items-center gap-2 text-sm bg-gray-50 rounded-lg px-4 py-3 border border-gray-100">
            <span>📄</span>
            <span className="text-gray-600 truncate flex-1">{currentFilename}</span>
            <span className="text-xs text-green-600 font-medium shrink-0">Current</span>
          </div>
        )}
        <div
          className={`flex items-center gap-3 border rounded-lg px-4 py-3 cursor-pointer transition-colors
            ${file ? "border-blue-200 bg-blue-50" : "border-dashed border-gray-200 hover:border-blue-300"}`}
          onClick={() => inputRef.current?.click()}
        >
          <span className="text-lg">{parsing ? "⏳" : "📂"}</span>
          <div className="flex-1 min-w-0">
            {file ? (
              <>
                <p className="text-sm text-gray-800 font-medium truncate">{file.name}</p>
                <p className="text-xs text-gray-500">
                  {parsing ? "Extracting skills…"
                    : parsedCount > 0 ? `${parsedCount} skills extracted`
                    : `${(file.size / 1024).toFixed(0)} KB`}
                </p>
              </>
            ) : (
              <p className="text-sm text-gray-400">
                {currentFilename ? "Click to replace resume" : "Click to upload PDF, DOC or DOCX"}
              </p>
            )}
          </div>
          {parsedCount > 0 && !parsing && (
            <span className="text-xs bg-green-100 text-green-700 border border-green-200 rounded-full px-2 py-0.5 shrink-0">Skills found</span>
          )}
          {file && !parsing && (
            <button type="button"
              onClick={(e) => { e.stopPropagation(); setFile(null); setParsedCount(0); if (inputRef.current) inputRef.current.value = ""; }}
              className="text-gray-400 hover:text-red-400 text-xl leading-none">×</button>
          )}
        </div>
        <input ref={inputRef} type="file" accept=".pdf,.doc,.docx" className="hidden"
          onChange={(e) => handleFileChange(e.target.files?.[0] ?? null)} />
        {file && <SaveRow loading={uploading || parsing} saved={saved} />}
      </form>
    </SectionCard>
  );
}

// ── Skills & preferences (includes YOE) ──────────────────────────────

function PreferencesSection({ profile, extraSkills }: { profile: Profile; extraSkills: string[] }) {
  const [skills, setSkills] = useState<string[]>(profile.skills);
  const [jobTitles, setJobTitles] = useState<string[]>(profile.job_titles);
  const [jobKeywords, setJobKeywords] = useState<string[]>(profile.job_keywords);
  const [yearsOfExp, setYearsOfExp] = useState(profile.years_of_experience ?? 0);
  const [loading, setLoading] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (extraSkills.length === 0) return;
    setSkills((prev) => {
      const merged = [...prev];
      for (const s of extraSkills) if (!merged.includes(s)) merged.push(s);
      updateProfile({ skills: merged }).catch(() => {});
      setSaved(true); setTimeout(() => setSaved(false), 3000);
      return merged;
    });
  }, [extraSkills]); // eslint-disable-line react-hooks/exhaustive-deps

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(""); setLoading(true); setSaved(false);
    try {
      await updateProfile({ skills, job_titles: jobTitles, job_keywords: jobKeywords, years_of_experience: yearsOfExp });
      setSaved(true); setTimeout(() => setSaved(false), 3000);
    } catch (err) { setError(err instanceof Error ? err.message : "Save failed"); }
    finally { setLoading(false); }
  }

  return (
    <SectionCard title="Skills & job preferences">
      <form onSubmit={handleSubmit} className="space-y-5">
        {error && <p className="text-sm text-red-500">{error}</p>}
        <Field label="Target job titles">
          <TagInput values={jobTitles} onChange={setJobTitles} placeholder="e.g. Software Engineer" />
        </Field>
        <Field label="Skills">
          {extraSkills.length > 0 && (
            <p className="text-xs text-green-600 mb-2">✓ Skills pre-filled from your resume — add or remove as needed.</p>
          )}
          <TagInput values={skills} onChange={setSkills} placeholder="e.g. Python, React, AWS" />
        </Field>
        <Field label="Search keywords" optional>
          <TagInput values={jobKeywords} onChange={setJobKeywords} placeholder="e.g. remote, startup" />
        </Field>
        <Field label="Years of experience">
          <div className="flex items-center gap-4">
            <input type="range" min={0} max={20} step={1} value={yearsOfExp}
              onChange={(e) => setYearsOfExp(Number(e.target.value))}
              className="flex-1 accent-blue-600"
            />
            <span className="w-20 text-center border border-gray-200 rounded-lg py-1.5 text-gray-800 text-sm font-semibold">
              {yearsOfExp === 0 ? "< 1 yr" : `${yearsOfExp} yr${yearsOfExp !== 1 ? "s" : ""}`}
            </span>
          </div>
        </Field>
        <SaveRow loading={loading} saved={saved} />
      </form>
    </SectionCard>
  );
}

// ── Work experience ───────────────────────────────────────────────────

function WorkExperienceSection({ profile }: { profile: Profile }) {
  const empty = (): WorkExperience => ({ company: "", title: "", start_date: "", end_date: "" });

  const [experiences, setExperiences] = useState<WorkExperience[]>(
    profile.work_experience?.length > 0 ? profile.work_experience : [empty()]
  );
  const [loading, setLoading] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState("");

  function update(i: number, field: keyof WorkExperience, value: string) {
    setExperiences((prev) => prev.map((e, j) => (j === i ? { ...e, [field]: value } : e)));
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(""); setLoading(true); setSaved(false);
    try {
      await updateProfile({
        work_experience: experiences.filter((ex) => ex.company && ex.title),
      } as Parameters<typeof updateProfile>[0]);
      setSaved(true); setTimeout(() => setSaved(false), 3000);
    } catch (err) { setError(err instanceof Error ? err.message : "Save failed"); }
    finally { setLoading(false); }
  }

  return (
    <SectionCard title="Work experience">
      <p className="text-xs text-gray-400 mb-4">
        Used by the agent to fill application forms. Company, title and dates are enough.
      </p>
      <form onSubmit={handleSubmit} className="space-y-4">
        {error && <p className="text-sm text-red-500">{error}</p>}
        {experiences.map((exp, i) => (
          <div key={i} className="border border-gray-100 rounded-xl p-4 space-y-3 bg-gray-50">
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium text-gray-400">Position {i + 1}</span>
              {experiences.length > 1 && (
                <button type="button" onClick={() => setExperiences((p) => p.filter((_, j) => j !== i))}
                  className="text-xs text-red-400 hover:underline">Remove</button>
              )}
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="text-xs text-gray-500 mb-1 block">Company</label>
                <input value={exp.company} onChange={(e) => update(i, "company", e.target.value)}
                  className={inputCls} placeholder="Acme Corp" />
              </div>
              <div>
                <label className="text-xs text-gray-500 mb-1 block">Job title</label>
                <input value={exp.title} onChange={(e) => update(i, "title", e.target.value)}
                  className={inputCls} placeholder="Software Engineer" />
              </div>
              <div>
                <label className="text-xs text-gray-500 mb-1 block">Start date</label>
                <input value={exp.start_date} onChange={(e) => update(i, "start_date", e.target.value)}
                  className={inputCls} placeholder="Jan 2022" />
              </div>
              <div>
                <label className="text-xs text-gray-500 mb-1 block">End date</label>
                <input value={exp.end_date} onChange={(e) => update(i, "end_date", e.target.value)}
                  className={inputCls} placeholder="Present" />
              </div>
            </div>
          </div>
        ))}
        <button type="button" onClick={() => setExperiences((p) => [...p, empty()])}
          className="text-sm text-blue-600 hover:underline">+ Add position</button>
        <SaveRow loading={loading} saved={saved} />
      </form>
    </SectionCard>
  );
}

// ── Page ──────────────────────────────────────────────────────────────

export default function ProfilePage() {
  const [profile, setProfile] = useState<Profile | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [extractedSkills, setExtractedSkills] = useState<string[]>([]);

  useEffect(() => {
    getMe().then(setProfile).catch((e: Error) => setError(e.message)).finally(() => setLoading(false));
  }, []);

  if (loading) return <p className="text-gray-400 animate-pulse">Loading profile…</p>;
  if (error || !profile) return <p className="text-red-500">Error: {error || "Could not load profile"}</p>;

  return (
    <div>
      <div className="mb-8">
        <h2 className="text-2xl font-bold text-gray-800">Profile</h2>
        <p className="text-gray-500 text-sm mt-1">Your information is used by the agent to fill job applications. Each section saves independently.</p>
      </div>
      <div className="space-y-6">
        <PersonalSection profile={profile} />
        <ResumeSection currentPath={profile.resume_path} onSkillsExtracted={setExtractedSkills} />
        <PreferencesSection profile={profile} extraSkills={extractedSkills} />
        <WorkExperienceSection profile={profile} />
      </div>
    </div>
  );
}
