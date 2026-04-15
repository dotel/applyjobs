import { useState, useRef, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { signup, uploadResume, parseResume } from "../api";
import { useAuth } from "../context/AuthContext";

// ── Step indicator ────────────────────────────────────────────────────

const STEPS = ["Account", "Personal", "Preferences"];

function StepBar({ current }: { current: number }) {
  return (
    <div className="flex items-center gap-2 mb-8">
      {STEPS.map((label, i) => {
        const done = i < current;
        const active = i === current;
        return (
          <div key={label} className="flex items-center gap-2 flex-1 last:flex-none">
            <div className="flex flex-col items-center gap-1">
              <div
                className={`w-8 h-8 rounded-full flex items-center justify-center text-xs font-bold transition-colors
                  ${done ? "bg-accent text-white" : active ? "bg-accent/20 text-accent border-2 border-accent" : "bg-white/5 text-gray-500"}`}
              >
                {done ? "✓" : i + 1}
              </div>
              <span className={`text-xs whitespace-nowrap ${active ? "text-white" : "text-gray-500"}`}>
                {label}
              </span>
            </div>
            {i < STEPS.length - 1 && (
              <div className={`flex-1 h-px mt-[-14px] ${done ? "bg-accent" : "bg-white/10"}`} />
            )}
          </div>
        );
      })}
    </div>
  );
}

// ── Tag input ─────────────────────────────────────────────────────────

function TagInput({
  label, hint, values, onChange, placeholder, badge,
}: {
  label: string; hint?: string; values: string[];
  onChange: (v: string[]) => void; placeholder?: string; badge?: string;
}) {
  const [input, setInput] = useState("");
  function add() {
    const t = input.trim();
    if (t && !values.includes(t)) onChange([...values, t]);
    setInput("");
  }
  return (
    <div>
      <div className="flex items-center gap-2 mb-1">
        <label className="block text-sm font-medium text-gray-300">{label}</label>
        {badge && (
          <span className="text-xs bg-green-500/20 text-green-400 border border-green-500/30 rounded-full px-2 py-0.5">
            {badge}
          </span>
        )}
      </div>
      {hint && <p className="text-xs text-gray-500 mb-2">{hint}</p>}
      <div className="flex gap-2">
        <input
          type="text" value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" || e.key === ",") { e.preventDefault(); add(); } }}
          placeholder={placeholder}
          className="flex-1 bg-gray-800 border border-white/10 rounded-lg px-3 py-2 text-white placeholder-gray-500 text-sm focus:outline-none focus:ring-2 focus:ring-accent"
        />
        <button type="button" onClick={add}
          className="bg-accent/20 hover:bg-accent/30 text-accent border border-accent/30 rounded-lg px-3 py-2 text-sm transition-colors">
          Add
        </button>
      </div>
      {values.length > 0 && (
        <div className="flex flex-wrap gap-2 mt-2">
          {values.map((v) => (
            <span key={v} className="inline-flex items-center gap-1.5 bg-accent/10 text-accent text-xs rounded-full px-3 py-1 border border-accent/20">
              {v}
              <button type="button" onClick={() => onChange(values.filter((x) => x !== v))} className="hover:text-white">×</button>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

// ── Field + TextInput helpers ─────────────────────────────────────────

function Field({ label, children, required, optional }: {
  label: string; children: React.ReactNode; required?: boolean; optional?: boolean;
}) {
  return (
    <div>
      <label className="block text-sm font-medium text-gray-300 mb-1.5">
        {label}
        {required && <span className="text-red-400 ml-1">*</span>}
        {optional && <span className="text-gray-500 text-xs ml-1">(optional)</span>}
      </label>
      {children}
    </div>
  );
}

function TextInput({ value, onChange, placeholder, type = "text", required }: {
  value: string; onChange: (v: string) => void;
  placeholder?: string; type?: string; required?: boolean;
}) {
  return (
    <input type={type} value={value} onChange={(e) => onChange(e.target.value)}
      placeholder={placeholder} required={required}
      className="w-full bg-gray-800 border border-white/10 rounded-lg px-4 py-2.5 text-white placeholder-gray-500 text-sm focus:outline-none focus:ring-2 focus:ring-accent"
    />
  );
}

function NavButtons({ step, onBack, isLast, loading }: {
  step: number; onBack: () => void; isLast: boolean; loading: boolean;
}) {
  return (
    <div className="flex gap-3 pt-2">
      {step > 0 && (
        <button type="button" onClick={onBack}
          className="flex-1 bg-white/5 hover:bg-white/10 text-gray-300 font-medium rounded-lg py-2.5 text-sm transition-colors">
          Back
        </button>
      )}
      <button type="submit" disabled={loading}
        className="flex-1 bg-accent hover:bg-accent/90 disabled:opacity-50 text-white font-semibold rounded-lg py-2.5 text-sm transition-colors">
        {isLast ? (loading ? "Creating account…" : "Create account") : "Continue"}
      </button>
    </div>
  );
}

// ── Main ──────────────────────────────────────────────────────────────

export default function Signup() {
  const { login: authLogin } = useAuth();
  const navigate = useNavigate();
  const [step, setStep] = useState(0);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  // Step 0
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");

  // Step 1
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [location, setLocation] = useState("");
  const [gender, setGender] = useState("");
  const [ethnicity, setEthnicity] = useState("");
  const [linkedin, setLinkedin] = useState("");
  const [github, setGithub] = useState("");
  const [portfolio, setPortfolio] = useState("");
  const [resumeFile, setResumeFile] = useState<File | null>(null);
  const [resumeParsing, setResumeParsing] = useState(false);
  const [resumeParsed, setResumeParsed] = useState(false);
  const resumeInputRef = useRef<HTMLInputElement>(null);

  // Step 2
  const [skills, setSkills] = useState<string[]>([]);
  const [jobTitles, setJobTitles] = useState<string[]>([]);
  const [jobKeywords, setJobKeywords] = useState<string[]>([]);
  const [yearsOfExp, setYearsOfExp] = useState(0);

  function validateStep(): string | null {
    if (step === 0) {
      if (!email || !password || !confirmPassword) return "All fields are required";
      if (password.length < 8) return "Password must be at least 8 characters";
      if (password !== confirmPassword) return "Passwords do not match";
    }
    if (step === 1) {
      if (!name.trim()) return "Full name is required";
      if (name.trim().split(" ").length < 2) return "Please enter your first and last name";
    }
    if (step === 2) {
      if (jobTitles.length === 0) return "Add at least one target job title";
      if (skills.length === 0) return "Add at least one skill";
    }
    return null;
  }

  function next(e: FormEvent) {
    e.preventDefault();
    const err = validateStep();
    if (err) { setError(err); return; }
    setError("");
    setStep((s) => s + 1);
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    const err = validateStep();
    if (err) { setError(err); return; }
    setError("");
    setLoading(true);
    try {
      const data = await signup({
        email, password, name, phone, location,
        gender, ethnicity,
        linkedin, github, portfolio,
        skills,
        years_of_experience: yearsOfExp,
        job_titles: jobTitles,
        job_keywords: jobKeywords,
      });
      authLogin(data);
      if (resumeFile) await uploadResume(resumeFile);
      navigate("/");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign up failed");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="min-h-screen flex items-center justify-center bg-gray-950 px-4 py-12">
      <div className="w-full max-w-lg">
        <div className="text-center mb-8">
          <h1 className="text-3xl font-bold text-white tracking-tight">Job Agent</h1>
          <p className="text-gray-400 mt-2 text-sm">Create your account</p>
        </div>

        <div className="bg-gray-900 border border-white/10 rounded-2xl p-8 shadow-xl">
          <StepBar current={step} />

          {error && (
            <div className="bg-red-500/10 border border-red-500/30 text-red-400 rounded-lg px-4 py-3 text-sm mb-6">
              {error}
            </div>
          )}

          {/* Step 0: Account */}
          {step === 0 && (
            <form onSubmit={next} className="space-y-5">
              <Field label="Email" required>
                <TextInput type="email" value={email} onChange={setEmail} placeholder="you@example.com" required />
              </Field>
              <Field label="Password" required>
                <TextInput type="password" value={password} onChange={setPassword} placeholder="Min. 8 characters" required />
              </Field>
              <Field label="Confirm password" required>
                <TextInput type="password" value={confirmPassword} onChange={setConfirmPassword} placeholder="Repeat password" required />
              </Field>
              <NavButtons step={step} onBack={() => {}} isLast={false} loading={loading} />
            </form>
          )}

          {/* Step 1: Personal */}
          {step === 1 && (
            <form onSubmit={next} className="space-y-5">
              <Field label="Full name" required>
                <TextInput value={name} onChange={setName} placeholder="Jane Smith" required />
              </Field>
              <div className="grid grid-cols-2 gap-4">
                <Field label="Phone" optional>
                  <TextInput value={phone} onChange={setPhone} placeholder="+1 555 000 0000" />
                </Field>
                <Field label="Location" optional>
                  <TextInput value={location} onChange={setLocation} placeholder="San Francisco, CA" />
                </Field>
              </div>
              <div className="grid grid-cols-2 gap-4">
                <Field label="Gender" optional>
                  <select
                    value={gender}
                    onChange={(e) => setGender(e.target.value)}
                    className="w-full bg-gray-800 border border-white/10 rounded-lg px-4 py-2.5 text-white text-sm focus:outline-none focus:ring-2 focus:ring-accent"
                  >
                    <option value="">Prefer not to say</option>
                    <option value="Female">Female</option>
                    <option value="Male">Male</option>
                    <option value="Non-binary">Non-binary</option>
                    <option value="Prefer to self-describe">Prefer to self-describe</option>
                  </select>
                </Field>
                <Field label="Ethnicity" optional>
                  <select
                    value={ethnicity}
                    onChange={(e) => setEthnicity(e.target.value)}
                    className="w-full bg-gray-800 border border-white/10 rounded-lg px-4 py-2.5 text-white text-sm focus:outline-none focus:ring-2 focus:ring-accent"
                  >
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
                <TextInput value={linkedin} onChange={setLinkedin} placeholder="https://linkedin.com/in/..." />
              </Field>
              <div className="grid grid-cols-2 gap-4">
                <Field label="GitHub URL" optional>
                  <TextInput value={github} onChange={setGithub} placeholder="https://github.com/..." />
                </Field>
                <Field label="Portfolio URL" optional>
                  <TextInput value={portfolio} onChange={setPortfolio} placeholder="https://yoursite.com" />
                </Field>
              </div>
              <Field label="Resume" optional>
                <div
                  className={`relative flex items-center gap-3 border rounded-lg px-4 py-3 cursor-pointer transition-colors
                    ${resumeFile ? "border-accent/50 bg-accent/5" : "border-white/10 bg-gray-800 hover:border-white/20"}`}
                  onClick={() => resumeInputRef.current?.click()}
                >
                  <span className="text-lg">{resumeParsing ? "⏳" : "📄"}</span>
                  <div className="flex-1 min-w-0">
                    {resumeFile ? (
                      <>
                        <p className="text-sm text-white font-medium truncate">{resumeFile.name}</p>
                        <p className="text-xs text-gray-400">
                          {resumeParsing ? "Extracting skills…"
                            : resumeParsed ? "Skills extracted — see Preferences step"
                            : `${(resumeFile.size / 1024).toFixed(0)} KB`}
                        </p>
                      </>
                    ) : (
                      <p className="text-sm text-gray-500">Click to upload PDF, DOC or DOCX</p>
                    )}
                  </div>
                  {resumeParsed && !resumeParsing && (
                    <span className="text-xs bg-green-500/20 text-green-400 border border-green-500/30 rounded-full px-2 py-0.5 shrink-0">
                      Skills found
                    </span>
                  )}
                  {resumeFile && !resumeParsing && (
                    <button type="button"
                      onClick={(e) => { e.stopPropagation(); setResumeFile(null); setResumeParsed(false); if (resumeInputRef.current) resumeInputRef.current.value = ""; }}
                      className="text-gray-500 hover:text-red-400 text-lg leading-none">
                      ×
                    </button>
                  )}
                </div>
                <input ref={resumeInputRef} type="file" accept=".pdf,.doc,.docx" className="hidden"
                  onChange={async (e) => {
                    const picked = e.target.files?.[0] ?? null;
                    setResumeFile(picked); setResumeParsed(false);
                    if (!picked) return;
                    setResumeParsing(true);
                    try {
                      const { skills: extracted } = await parseResume(picked);
                      if (extracted.length > 0) {
                        setSkills((prev) => {
                          const merged = [...prev];
                          for (const s of extracted) if (!merged.includes(s)) merged.push(s);
                          return merged;
                        });
                        setResumeParsed(true);
                      }
                    } catch { /* user can add skills manually */ }
                    finally { setResumeParsing(false); }
                  }}
                />
              </Field>
              <NavButtons step={step} onBack={() => setStep(0)} isLast={false} loading={loading} />
            </form>
          )}

          {/* Step 2: Preferences */}
          {step === 2 && (
            <form onSubmit={submit} className="space-y-6">
              <TagInput
                label="Target job titles"
                hint="What roles are you looking for? Press Enter or comma to add."
                values={jobTitles} onChange={setJobTitles}
                placeholder="e.g. Software Engineer"
              />
              <TagInput
                label="Skills"
                hint={resumeParsed ? "Pre-filled from your resume — add or remove as needed." : "Technologies and skills you want highlighted."}
                values={skills} onChange={setSkills}
                placeholder="e.g. Python, React, AWS"
                badge={resumeParsed ? "Parsed from resume" : undefined}
              />
              <TagInput
                label="Search keywords"
                hint="Optional extra keywords for job searches."
                values={jobKeywords} onChange={setJobKeywords}
                placeholder="e.g. remote, startup"
              />
              <Field label="Years of experience">
                <div className="flex items-center gap-4">
                  <input
                    type="range" min={0} max={20} step={1}
                    value={yearsOfExp}
                    onChange={(e) => setYearsOfExp(Number(e.target.value))}
                    className="flex-1 accent-accent"
                  />
                  <span className="w-16 text-center bg-gray-800 border border-white/10 rounded-lg py-1.5 text-white text-sm font-semibold">
                    {yearsOfExp === 0 ? "< 1 yr" : `${yearsOfExp} yr${yearsOfExp !== 1 ? "s" : ""}`}
                  </span>
                </div>
              </Field>
              <NavButtons step={step} onBack={() => setStep(1)} isLast loading={loading} />
            </form>
          )}
        </div>

        <p className="text-center text-gray-500 text-sm mt-6">
          Already have an account?{" "}
          <Link to="/login" className="text-accent hover:underline font-medium">Sign in</Link>
        </p>
      </div>
    </div>
  );
}
