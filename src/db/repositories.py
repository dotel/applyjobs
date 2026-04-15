from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import asc, case, desc
from sqlalchemy.orm import Session

from src.db.models import (
    Application,
    ApplicationLog,
    ApplicationStatus,
    CustomQuestion,
    Job,
    User,
    UserJob,
)


def normalize_job_url(url: str) -> str:
    """Canonical job URL for deduplication (trailing slash stripped)."""
    return (url or "").strip().rstrip("/")


class UserRepository:
    def __init__(self, session: Session):
        self.session = session

    def get_by_id(self, user_id: int) -> User | None:
        return self.session.get(User, user_id)

    def get_by_email(self, email: str) -> User | None:
        return self.session.query(User).filter(User.email == email).first()

    def create(
        self,
        *,
        email: str,
        hashed_password: str,
        name: str,
        phone: str = "",
        location: str = "",
        gender: str = "",
        ethnicity: str = "",
        linkedin: str = "",
        github: str = "",
        portfolio: str = "",
        resume_path: str = "",
        skills: list | None = None,
        years_of_experience: int = 0,
        work_experience: list | None = None,
        job_titles: list | None = None,
        job_keywords: list | None = None,
        known_answers: dict | None = None,
    ) -> User:
        user = User(
            email=email,
            hashed_password=hashed_password,
            name=name,
            phone=phone,
            location=location,
            gender=gender,
            ethnicity=ethnicity,
            linkedin=linkedin,
            github=github,
            portfolio=portfolio,
            resume_path=resume_path,
            skills=skills or [],
            years_of_experience=years_of_experience,
            work_experience=work_experience or [],
            job_titles=job_titles or [],
            job_keywords=job_keywords or [],
            known_answers=known_answers or {},
        )
        self.session.add(user)
        self.session.commit()
        self.session.refresh(user)
        return user

    def update_profile(self, user_id: int, updates: dict) -> User:
        user = self.session.get(User, user_id)
        if user is None:
            raise ValueError(f"User {user_id} not found")
        allowed = {
            "name", "phone", "location", "gender", "ethnicity", "linkedin", "github", "portfolio",
            "resume_path", "skills", "years_of_experience", "work_experience",
            "job_titles", "job_keywords", "known_answers",
        }
        for key, value in updates.items():
            if key in allowed:
                setattr(user, key, value)
        self.session.commit()
        self.session.refresh(user)
        return user



class JobRepository:
    def __init__(self, session: Session):
        self.session = session

    def create(
        self,
        *,
        user_id: int,
        title: str,
        company: str,
        url: str,
        ats_type: str,
        location: str | None = None,
        description: str | None = None,
        notes: str | None = None,
        source: str | None = None,
        external_id: str | None = None,
        fit_score: int | None = None,
        fit_reasons: list | None = None,
        posted_at: datetime | None = None,
    ) -> Job:
        """Upsert global Job by URL and ensure a UserJob row for this user."""
        norm_url = normalize_job_url(url)
        job = self.session.query(Job).filter(Job.url == norm_url).first()
        if job is None:
            job = Job(
                external_id=external_id,
                title=title,
                company=company,
                url=norm_url,
                ats_type=ats_type,
                location=location,
                description=description,
                posted_at=posted_at,
            )
            self.session.add(job)
            self.session.flush()
        else:
            if title and title != "(pending)":
                job.title = title
            if company and company != "(pending)":
                job.company = company
            if ats_type:
                job.ats_type = ats_type
            if location is not None:
                job.location = location
            if description is not None:
                job.description = description
            if external_id is not None:
                job.external_id = external_id
            if posted_at is not None and job.posted_at is None:
                job.posted_at = posted_at

        uj = (
            self.session.query(UserJob)
            .filter(UserJob.user_id == user_id, UserJob.job_id == job.id)
            .first()
        )
        if uj is None:
            uj = UserJob(
                user_id=user_id,
                job_id=job.id,
                notes=notes,
                source=source,
                fit_score=fit_score,
                fit_reasons=fit_reasons,
            )
            self.session.add(uj)
        else:
            if notes is not None:
                uj.notes = notes
            if source is not None:
                uj.source = source
            if fit_score is not None:
                uj.fit_score = fit_score
            if fit_reasons is not None:
                uj.fit_reasons = fit_reasons

        self.session.commit()
        self.session.refresh(job)
        return job

    def get_known_urls(self, user_id: int) -> set[str]:
        rows = (
            self.session.query(Job.url)
            .join(UserJob, UserJob.job_id == Job.id)
            .filter(UserJob.user_id == user_id)
            .all()
        )
        return {row[0] for row in rows}

    def get_by_url(self, url: str, user_id: int) -> Job | None:
        norm = normalize_job_url(url)
        return (
            self.session.query(Job)
            .join(UserJob, UserJob.job_id == Job.id)
            .filter(Job.url == norm, UserJob.user_id == user_id)
            .first()
        )

    def get_by_id_for_user(self, job_id: int, user_id: int) -> Job | None:
        return (
            self.session.query(Job)
            .join(UserJob, UserJob.job_id == Job.id)
            .filter(Job.id == job_id, UserJob.user_id == user_id)
            .first()
        )

    def list_all(self, user_id: int) -> list[Job]:
        return (
            self.session.query(Job)
            .join(UserJob, UserJob.job_id == Job.id)
            .filter(UserJob.user_id == user_id)
            .order_by(Job.created_at.desc())
            .all()
        )

    def prune_stale(self, user_id: int | None = None, max_age_days: int = 15) -> int:
        """Remove stale job links and delete orphaned global Job rows when safe.

        Preserved: any job that has an application in SUBMITTED, IN_PROGRESS, STUCK,
        FAILED, or RESOLVED (for any user).

        If user_id is set: remove that user's UserJob rows (and their weak applications)
        for old jobs only; delete global Job if it has no UserJobs and no applications.

        If user_id is None (startup): delete global jobs that are old, have no preserved
        applications, after removing remaining UserJobs and non-preserved applications.
        """
        preserve = {
            ApplicationStatus.SUBMITTED.value,
            ApplicationStatus.IN_PROGRESS.value,
            ApplicationStatus.STUCK.value,
            ApplicationStatus.FAILED.value,
            ApplicationStatus.RESOLVED.value,
        }
        cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=max_age_days)

        preserved_job_ids = {
            row[0]
            for row in self.session.query(Application.job_id)
            .filter(Application.status.in_(list(preserve)))
            .distinct()
            .all()
        }

        if user_id is not None:
            stale_uj = (
                self.session.query(UserJob)
                .join(Job, Job.id == UserJob.job_id)
                .filter(UserJob.user_id == user_id, Job.created_at < cutoff)
                .all()
            )
            unlinked = 0
            for uj in stale_uj:
                strong = (
                    self.session.query(Application)
                    .filter(
                        Application.user_id == user_id,
                        Application.job_id == uj.job_id,
                        Application.status.in_(list(preserve)),
                    )
                    .first()
                )
                if strong:
                    continue
                apps = (
                    self.session.query(Application)
                    .filter(
                        Application.user_id == user_id,
                        Application.job_id == uj.job_id,
                    )
                    .all()
                )
                for app in apps:
                    self.session.query(ApplicationLog).filter(
                        ApplicationLog.application_id == app.id
                    ).delete(synchronize_session=False)
                    self.session.delete(app)
                self.session.delete(uj)
                unlinked += 1
            self.session.flush()
            orphans = self._delete_orphan_jobs()
            self.session.commit()
            return unlinked + orphans

        stale_job_ids = [
            j.id
            for j in self.session.query(Job).filter(Job.created_at < cutoff).all()
            if j.id not in preserved_job_ids
        ]
        if not stale_job_ids:
            self.session.commit()
            return 0

        app_ids = [
            row[0]
            for row in self.session.query(Application.id)
            .filter(Application.job_id.in_(stale_job_ids))
            .all()
        ]
        if app_ids:
            self.session.query(ApplicationLog).filter(
                ApplicationLog.application_id.in_(app_ids)
            ).delete(synchronize_session=False)
            self.session.query(Application).filter(
                Application.id.in_(app_ids)
            ).delete(synchronize_session=False)
        self.session.query(UserJob).filter(UserJob.job_id.in_(stale_job_ids)).delete(
            synchronize_session=False
        )
        deleted = (
            self.session.query(Job)
            .filter(Job.id.in_(stale_job_ids))
            .delete(synchronize_session=False)
        )
        self.session.commit()
        return deleted

    def _delete_orphan_jobs(self) -> int:
        """Delete Job rows with no UserJob and no Application. Returns count."""
        all_job_ids = {row[0] for row in self.session.query(Job.id).all()}
        linked = {row[0] for row in self.session.query(UserJob.job_id).distinct().all()}
        app_jobs = {row[0] for row in self.session.query(Application.job_id).distinct().all()}
        orphan_ids = all_job_ids - linked - app_jobs
        if not orphan_ids:
            return 0
        n = (
            self.session.query(Job)
            .filter(Job.id.in_(orphan_ids))
            .delete(synchronize_session=False)
        )
        return n

    def list_paginated(
        self,
        user_id: int,
        page: int = 1,
        page_size: int = 30,
        search: str = "",
        sort: str = "fit_desc",
    ) -> tuple[list[tuple[Job, UserJob]], int]:
        """Return ((Job, UserJob) rows for this page, total_count).

        ``sort``: fit_desc | fit_asc | newest | oldest | title | company
        """
        allowed = frozenset(
            {"fit_desc", "fit_asc", "newest", "oldest", "title", "company",
             "posted_newest", "posted_oldest"}
        )
        if sort not in allowed:
            sort = "fit_desc"

        q = (
            self.session.query(Job, UserJob)
            .join(UserJob, UserJob.job_id == Job.id)
            .filter(UserJob.user_id == user_id)
        )
        if search:
            term = f"%{search}%"
            q = q.filter(
                Job.title.ilike(term)
                | Job.company.ilike(term)
                | Job.location.ilike(term)
                | Job.ats_type.ilike(term)
            )
        total = q.count()

        if sort == "fit_desc":
            rank = case((UserJob.fit_score.is_(None), -1), else_=UserJob.fit_score)
            q = q.order_by(desc(rank), desc(Job.created_at))
        elif sort == "fit_asc":
            rank = case((UserJob.fit_score.is_(None), 10_000), else_=UserJob.fit_score)
            q = q.order_by(asc(rank), desc(Job.created_at))
        elif sort == "newest":
            q = q.order_by(desc(Job.created_at), desc(Job.id))
        elif sort == "oldest":
            q = q.order_by(asc(Job.created_at), asc(Job.id))
        elif sort == "title":
            q = q.order_by(asc(Job.title), desc(Job.created_at))
        elif sort == "posted_newest":
            # NULLs last — jobs without a known posted_at fall to the bottom
            rank = case((Job.posted_at.is_(None), 0), else_=1)
            q = q.order_by(desc(rank), desc(Job.posted_at))
        elif sort == "posted_oldest":
            rank = case((Job.posted_at.is_(None), 1), else_=0)
            q = q.order_by(asc(rank), asc(Job.posted_at))
        else:  # company
            q = q.order_by(asc(Job.company), desc(Job.created_at))

        rows = q.offset((page - 1) * page_size).limit(page_size).all()
        return rows, total


class ApplicationRepository:
    def __init__(self, session: Session):
        self.session = session

    def create(self, *, user_id: int, job_id: int) -> Application:
        app = Application(
            user_id=user_id,
            job_id=job_id,
            status=ApplicationStatus.DISCOVERED.value,
        )
        self.session.add(app)
        self.session.commit()
        self.session.refresh(app)
        return app

    def update_status(
        self, application_id: int, status: ApplicationStatus
    ) -> Application:
        app = self.session.get(Application, application_id)
        if app is None:
            raise ValueError(f"Application {application_id} not found")
        app.status = status.value
        if status == ApplicationStatus.SUBMITTED:
            app.submitted_at = datetime.now(timezone.utc)
        elif status == ApplicationStatus.IN_PROGRESS:
            app.started_at = datetime.now(timezone.utc)
        self.session.commit()
        self.session.refresh(app)
        return app

    def get(self, application_id: int) -> Application | None:
        return self.session.get(Application, application_id)


class ApplicationLogRepository:
    def __init__(self, session: Session):
        self.session = session

    def create(
        self,
        *,
        application_id: int,
        action: str,
        details: str | None = None,
        screenshot_url: str | None = None,
    ) -> ApplicationLog:
        log = ApplicationLog(
            application_id=application_id,
            action=action,
            details=details,
            screenshot_url=screenshot_url,
        )
        self.session.add(log)
        self.session.commit()
        self.session.refresh(log)
        return log


class CustomQuestionRepository:
    def __init__(self, session: Session):
        self.session = session

    def get_or_create(
        self,
        user_id: int,
        question_text: str,
        *,
        answer: str | None = None,
    ) -> CustomQuestion:
        """Find by exact question_text or create. Bumps times_seen on existing rows."""
        existing = (
            self.session.query(CustomQuestion)
            .filter(
                CustomQuestion.user_id == user_id,
                CustomQuestion.question_text == question_text,
            )
            .first()
        )
        if existing:
            existing.times_seen = (existing.times_seen or 1) + 1
            if answer and not existing.answer:
                existing.answer = answer
            self.session.commit()
            self.session.refresh(existing)
            return existing

        q = CustomQuestion(
            user_id=user_id, question_text=question_text, answer=answer
        )
        self.session.add(q)
        self.session.commit()
        self.session.refresh(q)
        return q

    def set_answer(self, question_id: int, answer: str) -> CustomQuestion:
        """Set the answer on a previously-unanswered question."""
        q = self.session.get(CustomQuestion, question_id)
        if q is None:
            raise ValueError(f"Question {question_id} not found")
        q.answer = answer
        self.session.commit()
        self.session.refresh(q)
        return q

    def find_answered(self, user_id: int) -> list[CustomQuestion]:
        return (
            self.session.query(CustomQuestion)
            .filter(
                CustomQuestion.user_id == user_id,
                CustomQuestion.answer.isnot(None),
            )
            .all()
        )

    def find_unanswered(self, user_id: int) -> list[CustomQuestion]:
        return (
            self.session.query(CustomQuestion)
            .filter(
                CustomQuestion.user_id == user_id,
                CustomQuestion.answer.is_(None),
            )
            .all()
        )

    def find_all(self, user_id: int) -> list[CustomQuestion]:
        return (
            self.session.query(CustomQuestion)
            .filter(CustomQuestion.user_id == user_id)
            .order_by(CustomQuestion.created_at)
            .all()
        )
