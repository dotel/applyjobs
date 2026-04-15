"""FastAPI application — serves the REST API and the built React frontend."""
from __future__ import annotations

import io
import json
import logging
import math
import shutil
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel

from src.agent.scout import JobScoutAgent
from src.ats.detector import ATSType, detect_ats
from src.auth import (
    create_token,
    get_current_user_id,
    hash_password,
    verify_password,
)
from src.career_pages import add_career_page, load_career_pages
from src.config import (
    AppConfig,
    JobSearchConfig,
    UserProfile,
    WorkExperience,
    load_config,
)
from src.db.database import init_db, session_scope
from src.db.models import ApplicationStatus, Job, User, UserJob
from src.db.repositories import (
    ApplicationRepository,
    CustomQuestionRepository,
    JobRepository,
    UserRepository,
)

logger = logging.getLogger(__name__)

_APPLY_BROWSER_SUPPORTED = {ATSType.GREENHOUSE.value, ATSType.WORKDAY.value}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

_config: AppConfig | None = None
_scout: JobScoutAgent | None = None
_last_agent_start: datetime | None = None

FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _config, _scout
    _config = load_config()
    init_db()
    _scout = JobScoutAgent(_config)
    with session_scope() as s:
        pruned = JobRepository(s).prune_stale()
        if pruned:
            logger.info("Startup: pruned %d stale job(s) older than 15 days", pruned)
    logger.info("API started")
    yield
    if _scout and _scout.is_running:
        _scout.stop()
    logger.info("API shutdown")


app = FastAPI(title="Job Agent", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

CurrentUserId = Annotated[int, Depends(get_current_user_id)]


def _get_user_or_404(session, user_id: int) -> User:
    repo = UserRepository(session)
    user = repo.get_by_id(user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    return user


def _build_config_for_user(user: User) -> AppConfig:
    """Build a full AppConfig by combining base settings with a DB user's profile."""
    work_exp = [
        WorkExperience(
            company=e.get("company", ""),
            title=e.get("title", ""),
            start_date=e.get("start_date", ""),
            end_date=e.get("end_date", ""),
        )
        for e in (user.work_experience or [])
    ]
    profile = UserProfile(
        name=user.name or "Unknown User",
        email=user.email,
        phone=user.phone or "",
        location=user.location or "",
        gender=user.gender or "",
        ethnicity=user.ethnicity or "",
        linkedin=user.linkedin or "",
        github=user.github or "",
        portfolio=user.portfolio or "",
        resume_path=user.resume_path or "",
        skills=user.skills or [],
        years_of_experience=user.years_of_experience or 0,
        work_experience=work_exp,
    )
    base = _config or AppConfig()
    bs = base.job_search
    search = bs.model_copy(
        update={
            "titles": user.job_titles if user.job_titles else bs.titles,
            "keywords": user.job_keywords if user.job_keywords else bs.keywords,
        }
    )
    return AppConfig(
        user_profile=profile,
        job_search=search,
        browser=base.browser,
        application=base.application,
        llm=base.llm,
        known_answers={**(base.known_answers or {}), **(user.known_answers or {})},
    )


# ======================================================================
# Pydantic models
# ======================================================================


class JobsPage(BaseModel):
    items: list["JobOut"]
    total: int
    page: int
    page_size: int
    total_pages: int


class JobOut(BaseModel):
    id: int
    title: str
    company: str
    url: str
    ats_type: str | None = None
    location: str | None = None
    description: str | None = None
    notes: str | None = None
    source: str | None = None
    created_at: str | None = None
    posted_at: str | None = None
    fit_score: int | None = None
    fit_reasons: list[str] | None = None


class ApplicationOut(BaseModel):
    id: int
    job_id: int
    status: str
    started_at: str | None = None
    submitted_at: str | None = None
    error_log: str | None = None
    job_title: str = ""
    job_company: str = ""


class QuestionOut(BaseModel):
    id: int
    question_text: str
    answer: str | None = None
    times_seen: int = 1


class AgentStatusOut(BaseModel):
    running: bool
    result: str = ""
    error: str = ""
    events: list[dict] = []
    cooldown_seconds_remaining: int = 0
    last_run_at: str | None = None


class AnswerIn(BaseModel):
    answer: str


class WorkExperienceIn(BaseModel):
    company: str
    title: str
    start_date: str
    end_date: str


class SignupIn(BaseModel):
    email: str
    password: str
    name: str
    phone: str = ""
    location: str = ""
    gender: str = ""
    ethnicity: str = ""
    linkedin: str = ""
    github: str = ""
    portfolio: str = ""
    resume_path: str = ""
    skills: list[str] = []
    years_of_experience: int = 0
    work_experience: list[WorkExperienceIn] = []
    job_titles: list[str] = []
    job_keywords: list[str] = []


class LoginIn(BaseModel):
    email: str
    password: str


class ProfileOut(BaseModel):
    id: int
    email: str
    name: str
    phone: str
    location: str
    gender: str
    ethnicity: str
    linkedin: str
    github: str
    portfolio: str
    resume_path: str
    skills: list[str]
    years_of_experience: int
    work_experience: list[dict]
    job_titles: list[str]
    job_keywords: list[str]


class ProfileUpdateIn(BaseModel):
    name: str | None = None
    phone: str | None = None
    location: str | None = None
    gender: str | None = None
    ethnicity: str | None = None
    linkedin: str | None = None
    github: str | None = None
    portfolio: str | None = None
    resume_path: str | None = None
    skills: list[str] | None = None
    years_of_experience: int | None = None
    work_experience: list[WorkExperienceIn] | None = None
    job_titles: list[str] | None = None
    job_keywords: list[str] | None = None


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: ProfileOut


class PruneOut(BaseModel):
    deleted: int
    message: str


class StatsOut(BaseModel):
    total_jobs: int
    total_applications: int
    submitted: int
    in_progress: int
    stuck: int
    failed: int
    pending_questions: int


def _user_to_profile_out(user: User) -> ProfileOut:
    return ProfileOut(
        id=user.id,
        email=user.email,
        name=user.name or "",
        phone=user.phone or "",
        location=user.location or "",
        gender=user.gender or "",
        ethnicity=user.ethnicity or "",
        linkedin=user.linkedin or "",
        github=user.github or "",
        portfolio=user.portfolio or "",
        resume_path=user.resume_path or "",
        skills=user.skills or [],
        years_of_experience=user.years_of_experience or 0,
        work_experience=user.work_experience or [],
        job_titles=user.job_titles or [],
        job_keywords=user.job_keywords or [],
    )


# ======================================================================
# Auth routes
# ======================================================================


@app.post("/api/auth/signup", response_model=TokenOut)
def signup(body: SignupIn):
    with session_scope() as s:
        repo = UserRepository(s)
        if repo.get_by_email(body.email):
            raise HTTPException(409, "An account with this email already exists")
        user = repo.create(
            email=body.email,
            hashed_password=hash_password(body.password),
            name=body.name,
            phone=body.phone,
            location=body.location,
            gender=body.gender,
            ethnicity=body.ethnicity,
            linkedin=body.linkedin,
            github=body.github,
            portfolio=body.portfolio,
            resume_path=body.resume_path,
            skills=body.skills,
            years_of_experience=body.years_of_experience,
            work_experience=[e.model_dump() for e in body.work_experience],
            job_titles=body.job_titles,
            job_keywords=body.job_keywords,
        )
        token = create_token(user.id, user.email)
        return TokenOut(access_token=token, user=_user_to_profile_out(user))


@app.post("/api/auth/login", response_model=TokenOut)
def login(body: LoginIn):
    with session_scope() as s:
        repo = UserRepository(s)
        user = repo.get_by_email(body.email)
        if user is None or not verify_password(body.password, user.hashed_password):
            raise HTTPException(401, "Invalid email or password")
        token = create_token(user.id, user.email)
        return TokenOut(access_token=token, user=_user_to_profile_out(user))


@app.get("/api/auth/me", response_model=ProfileOut)
def get_me(user_id: CurrentUserId):
    with session_scope() as s:
        user = _get_user_or_404(s, user_id)
        return _user_to_profile_out(user)


@app.put("/api/auth/profile", response_model=ProfileOut)
def update_profile(body: ProfileUpdateIn, user_id: CurrentUserId):
    updates: dict = {}
    for field, value in body.model_dump(exclude_none=True).items():
        if field == "work_experience":
            updates[field] = [v if isinstance(v, dict) else v for v in value]
        else:
            updates[field] = value
    with session_scope() as s:
        repo = UserRepository(s)
        user = repo.update_profile(user_id, updates)
        return _user_to_profile_out(user)


# ======================================================================
# Resume upload
# ======================================================================

RESUME_DIR = Path("uploads/resumes")
ALLOWED_RESUME_EXTENSIONS = {".pdf", ".doc", ".docx"}


@app.post("/api/resume")
async def upload_resume(
    user_id: CurrentUserId,
    file: UploadFile = File(...),
):
    suffix = Path(file.filename or "resume").suffix.lower()
    if suffix not in ALLOWED_RESUME_EXTENSIONS:
        raise HTTPException(
            400,
            f"Unsupported file type '{suffix}'. Allowed: {', '.join(ALLOWED_RESUME_EXTENSIONS)}",
        )

    RESUME_DIR.mkdir(parents=True, exist_ok=True)
    dest = RESUME_DIR / f"user_{user_id}{suffix}"
    with dest.open("wb") as out:
        shutil.copyfileobj(file.file, out)

    path = str(dest.resolve())
    with session_scope() as s:
        UserRepository(s).update_profile(user_id, {"resume_path": path})

    return {"path": path, "filename": file.filename}


# ── Resume text extraction helpers ────────────────────────────────────


def _extract_pdf_text(content: bytes) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(content))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception as exc:
        logger.warning("PDF extraction failed: %s", exc)
        return ""


def _extract_docx_text(content: bytes) -> str:
    try:
        import docx

        doc = docx.Document(io.BytesIO(content))
        return "\n".join(p.text for p in doc.paragraphs)
    except Exception as exc:
        logger.warning("DOCX extraction failed: %s", exc)
        return ""


# Broad vocabulary of tech + professional skills for regex fallback.
# Ordered longest-first so multi-word phrases match before their substrings.
_SKILLS_VOCAB: list[str] = [
    # Languages
    "Python", "JavaScript", "TypeScript", "Java", "C++", "C#", "Go", "Rust",
    "Ruby", "PHP", "Swift", "Kotlin", "Scala", "R", "MATLAB", "Bash", "Shell",
    "Perl", "Haskell", "Elixir", "Clojure", "Groovy", "Lua", "Dart", "Julia",
    # Frontend
    "React", "Vue.js", "Vue", "Angular", "Next.js", "Nuxt.js", "Svelte",
    "HTML", "CSS", "Sass", "Tailwind CSS", "Tailwind", "Bootstrap",
    "Redux", "GraphQL", "REST", "WebSockets", "Webpack", "Vite",
    # Backend / frameworks
    "Node.js", "Node", "Express", "FastAPI", "Django", "Flask", "Spring Boot",
    "Spring", "Rails", "Laravel", "ASP.NET", ".NET", "Gin", "Fiber",
    "gRPC", "Kafka", "RabbitMQ", "Celery", "Sidekiq",
    # Databases
    "PostgreSQL", "MySQL", "SQLite", "MongoDB", "Redis", "Elasticsearch",
    "Cassandra", "DynamoDB", "Firestore", "BigQuery", "Snowflake", "Redshift",
    "SQL", "NoSQL", "InfluxDB", "Neo4j", "CockroachDB",
    # Cloud & DevOps
    "AWS", "GCP", "Azure", "Kubernetes", "Docker", "Terraform", "Ansible",
    "Jenkins", "GitHub Actions", "CircleCI", "ArgoCD", "Helm", "Istio",
    "Lambda", "EC2", "S3", "EKS", "ECS", "CloudFormation", "Pulumi",
    "Datadog", "Prometheus", "Grafana", "Splunk", "New Relic",
    # AI / ML / Data
    "Machine Learning", "Deep Learning", "NLP", "LLMs", "PyTorch", "TensorFlow",
    "Keras", "scikit-learn", "Pandas", "NumPy", "Spark", "Airflow", "dbt",
    "Hugging Face", "OpenAI", "LangChain", "RAG", "Fine-tuning",
    "Computer Vision", "Reinforcement Learning", "Data Engineering",
    # Testing & tools
    "Pytest", "Jest", "Cypress", "Selenium", "Playwright",
    "Git", "Linux", "Nginx", "Apache", "CI/CD", "Agile", "Scrum", "Jira",
    # Security
    "OAuth", "JWT", "SSL/TLS", "OWASP", "Penetration Testing",
    # Mobile
    "React Native", "Flutter", "iOS", "Android", "Expo",
    # Soft / domain
    "System Design", "Microservices", "Distributed Systems", "API Design",
    "Technical Writing", "Code Review", "Mentorship", "Leadership",
]

# Sort longest first so "React Native" matches before "React"
_SKILLS_VOCAB.sort(key=len, reverse=True)


def _regex_extract_skills(text: str) -> list[str]:
    """Fast keyword scan — no API needed, used as fallback."""
    import re

    found: list[str] = []
    seen: set[str] = set()
    for skill in _SKILLS_VOCAB:
        pattern = r"(?<![A-Za-z0-9])" + re.escape(skill) + r"(?![A-Za-z0-9])"
        if re.search(pattern, text, re.IGNORECASE):
            key = skill.lower()
            if key not in seen:
                seen.add(key)
                found.append(skill)
    return found


def _extract_skills_with_llm(text: str) -> list[str]:
    """Try LLM extraction; fall back to regex scan if LLM is unavailable."""
    try:
        import litellm

        model = (_config.llm.model if _config else None) or "gemini/gemini-2.0-flash"
        llm_kwargs: dict = {
            "model": model,
            "messages": [
                {
                    "role": "user",
                    "content": (
                        "Extract all technical and professional skills from the resume text below. "
                        "Return ONLY a valid JSON array of concise skill strings (e.g. [\"Python\",\"React\",\"AWS\"]). "
                        "No explanation, no markdown fences — just the JSON array.\n\n"
                        f"Resume:\n{text[:5000]}"
                    ),
                }
            ],
            "max_tokens": 600,
        }
        if _config and _config.llm.api_base:
            llm_kwargs["api_base"] = _config.llm.api_base
        response = litellm.completion(**llm_kwargs)
        raw = response.choices[0].message.content.strip()
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        start = raw.find("[")
        end = raw.rfind("]")
        if start != -1 and end != -1:
            skills = json.loads(raw[start : end + 1])
            if skills:
                logger.info("LLM extracted %d skills from resume", len(skills))
                return skills
    except Exception as exc:
        logger.warning("LLM skill extraction failed, using regex fallback: %s", exc)

    skills = _regex_extract_skills(text)
    logger.info("Regex extracted %d skills from resume", len(skills))
    return skills


@app.post("/api/parse-resume")
async def parse_resume(file: UploadFile = File(...)):
    """Extract skills from a resume file. No auth required — used during sign-up."""
    suffix = Path(file.filename or "resume").suffix.lower()
    if suffix not in ALLOWED_RESUME_EXTENSIONS:
        raise HTTPException(400, f"Unsupported file type '{suffix}'")

    content = await file.read()

    if suffix == ".pdf":
        text = _extract_pdf_text(content)
    else:
        text = _extract_docx_text(content)

    if not text.strip():
        logger.warning("parse-resume: could not extract any text from %s", file.filename)
        return {"skills": [], "text_length": 0, "method": "none"}

    skills = _extract_skills_with_llm(text)
    method = "llm" if skills else "regex"
    return {"skills": skills, "text_length": len(text), "method": method}


# ======================================================================
# Jobs
# ======================================================================


def _job_out(job: Job, uj: UserJob | None = None) -> JobOut:
    return JobOut(
        id=job.id,
        title=job.title,
        company=job.company,
        url=job.url,
        ats_type=job.ats_type,
        location=job.location,
        description=job.description,
        notes=uj.notes if uj else None,
        source=uj.source if uj else None,
        created_at=job.created_at.isoformat() if job.created_at else None,
        posted_at=job.posted_at.isoformat() if job.posted_at else None,
        fit_score=uj.fit_score if uj else None,
        fit_reasons=uj.fit_reasons if uj else None,
    )


@app.get("/api/jobs", response_model=JobsPage)
def list_jobs(
    user_id: CurrentUserId,
    page: int = 1,
    page_size: int = 30,
    search: str = "",
    sort: str = "fit_desc",
):
    page = max(1, page)
    page_size = max(1, min(100, page_size))
    with session_scope() as s:
        repo = JobRepository(s)
        rows, total = repo.list_paginated(
            user_id=user_id,
            page=page,
            page_size=page_size,
            search=search,
            sort=sort,
        )
        return JobsPage(
            items=[_job_out(j, uj) for j, uj in rows],
            total=total,
            page=page,
            page_size=page_size,
            total_pages=max(1, math.ceil(total / page_size)),
        )


@app.delete("/api/jobs/stale", response_model=PruneOut)
def prune_stale_jobs(user_id: CurrentUserId, max_age_days: int = 15):
    """Delete discovered/queued jobs older than max_age_days with no real application history."""
    with session_scope() as s:
        deleted = JobRepository(s).prune_stale(user_id=user_id, max_age_days=max_age_days)
    noun = "job" if deleted == 1 else "jobs"
    return PruneOut(
        deleted=deleted,
        message=f"Pruned {deleted} stale {noun} older than {max_age_days} days",
    )


@app.post("/api/jobs/{job_id}/apply-browser")
def start_job_apply_in_browser(job_id: int, user_id: CurrentUserId):
    """Run the Playwright application flow in a visible browser (background thread).

    The window stays open if automation ends in ``stuck`` or ``ready`` so you can
    finish the form manually. Greenhouse and Workday only.
    """
    with session_scope() as s:
        job = JobRepository(s).get_by_id_for_user(job_id, user_id)
        if job is None:
            raise HTTPException(404, "Job not found")
        ats = detect_ats(job.url).value
        if ats not in _APPLY_BROWSER_SUPPORTED:
            raise HTTPException(
                400,
                f"Automated apply supports Greenhouse and Workday only (this posting: {ats}).",
            )
        user = _get_user_or_404(s, user_id)
        user_config = _build_config_for_user(user)
        # Copy primitives before session closes (ORM instance detaches).
        job_url = job.url

    def _run_apply() -> None:
        try:
            from src.runner import run_application

            run_application(
                job_url,
                user_config,
                headless=False,
                keep_browser_open_for_user=True,
            )
        except Exception:
            logger.exception("apply-browser failed for job_id=%s", job_id)

    threading.Thread(
        target=_run_apply,
        name=f"apply-browser-job-{job_id}",
        daemon=False,
    ).start()
    return {
        "status": "started",
        "job_id": job_id,
        "url": job_url,
        "message": "Opening a browser window — leave it open if you need to finish the application.",
    }


# ======================================================================
# Applications
# ======================================================================


@app.get("/api/applications", response_model=list[ApplicationOut])
def list_applications(user_id: CurrentUserId):
    with session_scope() as s:
        from src.db.models import Application

        apps = s.query(Application).filter(Application.user_id == user_id).all()
        return [
            ApplicationOut(
                id=a.id,
                job_id=a.job_id,
                status=a.status,
                started_at=a.started_at.isoformat() if a.started_at else None,
                submitted_at=a.submitted_at.isoformat() if a.submitted_at else None,
                error_log=a.error_log,
                job_title=a.job.title if a.job else "",
                job_company=a.job.company if a.job else "",
            )
            for a in apps
        ]


# ======================================================================
# Questions
# ======================================================================


@app.get("/api/questions", response_model=list[QuestionOut])
def list_questions(user_id: CurrentUserId, answered: bool = False):
    with session_scope() as s:
        q_repo = CustomQuestionRepository(s)
        questions = (
            q_repo.find_all(user_id) if answered else q_repo.find_unanswered(user_id)
        )
        return [
            QuestionOut(
                id=q.id,
                question_text=q.question_text,
                answer=q.answer,
                times_seen=q.times_seen or 1,
            )
            for q in questions
        ]


@app.post("/api/questions/{question_id}/answer", response_model=QuestionOut)
def answer_question(question_id: int, body: AnswerIn, user_id: CurrentUserId):
    with session_scope() as s:
        q_repo = CustomQuestionRepository(s)
        try:
            q = q_repo.set_answer(question_id, body.answer)
        except ValueError as e:
            raise HTTPException(404, str(e))
        return QuestionOut(
            id=q.id,
            question_text=q.question_text,
            answer=q.answer,
            times_seen=q.times_seen or 1,
        )


# ======================================================================
# Agent
# ======================================================================


class StartAgentIn(BaseModel):
    # Override how many LLM iterations (Gemini calls) this run uses.
    # Each iteration can crawl multiple companies. Default: config value (20).
    max_iterations: int | None = None


def _cooldown_seconds() -> int:
    """Return seconds remaining in the run cooldown (0 if free to start)."""
    if _last_agent_start is None:
        return 0
    interval = (_config.llm.min_run_interval_minutes if _config else 60) * 60
    elapsed = (datetime.now(timezone.utc) - _last_agent_start).total_seconds()
    remaining = interval - elapsed
    return max(0, int(remaining))


@app.post("/api/agent/start")
def start_agent(body: StartAgentIn, user_id: CurrentUserId):
    global _last_agent_start

    if _scout is None:
        raise HTTPException(500, "Agent not initialized")
    if _scout.is_running:
        return {"status": "already_running"}

    remaining = _cooldown_seconds()
    if remaining > 0:
        mins, secs = divmod(remaining, 60)
        raise HTTPException(
            429,
            f"Rate limited: agent was run recently. "
            f"Try again in {mins}m {secs}s to conserve API quota.",
        )

    with session_scope() as s:
        user = _get_user_or_404(s, user_id)
        user_config = _build_config_for_user(user)

    if body.max_iterations is not None:
        user_config.llm.max_iterations = max(5, min(body.max_iterations, 100))

    _last_agent_start = datetime.now(timezone.utc)
    _scout.start(config=user_config)
    return {"status": "started"}


@app.post("/api/agent/stop")
def stop_agent(user_id: CurrentUserId):
    if _scout is None:
        raise HTTPException(500, "Agent not initialized")
    _scout.stop()
    return {"status": "stopped"}


@app.get("/api/agent/status", response_model=AgentStatusOut)
def agent_status(user_id: CurrentUserId):
    if _scout is None:
        return AgentStatusOut(running=False)
    return AgentStatusOut(
        running=_scout.status.running,
        result=_scout.status.result,
        error=_scout.status.error,
        events=[
            {"type": e.type, "data": e.data, "timestamp": e.timestamp}
            for e in _scout.status.events[-50:]
        ],
        cooldown_seconds_remaining=_cooldown_seconds(),
        last_run_at=_last_agent_start.isoformat() if _last_agent_start else None,
    )


# ======================================================================
# Stats
# ======================================================================


@app.get("/api/stats", response_model=StatsOut)
def get_stats(user_id: CurrentUserId):
    with session_scope() as s:
        from src.db.models import Application, Job

        total_jobs = s.query(Job).count()
        total_apps = (
            s.query(Application).filter(Application.user_id == user_id).count()
        )
        submitted = (
            s.query(Application)
            .filter(Application.user_id == user_id, Application.status == "submitted")
            .count()
        )
        in_progress = (
            s.query(Application)
            .filter(Application.user_id == user_id, Application.status == "in_progress")
            .count()
        )
        stuck = (
            s.query(Application)
            .filter(Application.user_id == user_id, Application.status == "stuck")
            .count()
        )
        failed = (
            s.query(Application)
            .filter(Application.user_id == user_id, Application.status == "failed")
            .count()
        )
        q_repo = CustomQuestionRepository(s)
        pending_q = len(q_repo.find_unanswered(user_id))

        return StatsOut(
            total_jobs=total_jobs,
            total_applications=total_apps,
            submitted=submitted,
            in_progress=in_progress,
            stuck=stuck,
            failed=failed,
            pending_questions=pending_q,
        )


# ======================================================================
# Career pages
# ======================================================================


class CareerPageOut(BaseModel):
    company: str
    url: str
    ats: str


class CareerPageIn(BaseModel):
    company: str
    url: str
    ats: str = "unknown"


@app.get("/api/career-pages", response_model=list[CareerPageOut])
def list_career_pages(user_id: CurrentUserId):
    return [CareerPageOut(**p) for p in load_career_pages()]


@app.post("/api/career-pages", response_model=CareerPageOut)
def create_career_page(body: CareerPageIn, user_id: CurrentUserId):
    added = add_career_page(body.company, body.url, body.ats)
    if not added:
        raise HTTPException(409, "Career page URL already exists")
    return CareerPageOut(company=body.company, url=body.url, ats=body.ats)


# ======================================================================
# Serve React frontend (production build)
# ======================================================================


if FRONTEND_DIR.exists():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIR / "assets")), name="assets")

    @app.get("/{full_path:path}")
    def serve_spa(full_path: str):
        file_path = FRONTEND_DIR / full_path
        if file_path.is_file():
            return FileResponse(str(file_path))
        return FileResponse(str(FRONTEND_DIR / "index.html"))
