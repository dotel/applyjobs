from __future__ import annotations

import enum
from datetime import datetime, timezone

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, relationship


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ApplicationStatus(enum.Enum):
    DISCOVERED = "discovered"
    QUEUED = "queued"
    IN_PROGRESS = "in_progress"
    SUBMITTED = "submitted"
    STUCK = "stuck"
    RESOLVED = "resolved"
    FAILED = "failed"


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    email = Column(String, unique=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    created_at = Column(DateTime, default=_utcnow)

    # Profile fields collected during sign-up
    name = Column(String)
    phone = Column(String)
    location = Column(String)
    gender = Column(String, default="")
    ethnicity = Column(String, default="")
    linkedin = Column(String, default="")
    github = Column(String, default="")
    portfolio = Column(String, default="")
    resume_path = Column(String, default="")
    skills = Column(JSON)            # list[str]
    years_of_experience = Column(Integer, default=0)
    work_experience = Column(JSON)   # list[{company, title, start_date, end_date}]
    job_titles = Column(JSON)        # list[str]
    job_keywords = Column(JSON)      # list[str]
    known_answers = Column(JSON)     # dict[str, str]

    applications = relationship("Application", back_populates="user")
    custom_questions = relationship("CustomQuestion", back_populates="user")
    saved_jobs = relationship("UserJob", back_populates="user")


class Job(Base):
    """Global job posting (one row per canonical URL)."""

    __tablename__ = "jobs"
    __table_args__ = (UniqueConstraint("url", name="uq_job_url"),)

    id = Column(Integer, primary_key=True)
    external_id = Column(String)
    title = Column(String, nullable=False)
    company = Column(String, nullable=False)
    url = Column(String, nullable=False)
    ats_type = Column(String)
    location = Column(String)
    description = Column(Text)
    posted_at = Column(DateTime, nullable=True)   # date the job was posted on the ATS
    created_at = Column(DateTime, default=_utcnow)

    user_links = relationship("UserJob", back_populates="job")
    applications = relationship("Application", back_populates="job")


class UserJob(Base):
    """Per-user link to a global job (fit score, notes, how it was discovered)."""

    __tablename__ = "user_jobs"
    __table_args__ = (UniqueConstraint("user_id", "job_id", name="uq_user_job"),)

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    job_id = Column(Integer, ForeignKey("jobs.id"), nullable=False)
    notes = Column(Text)
    source = Column(String)
    fit_score = Column(Integer)
    fit_reasons = Column(JSON)
    created_at = Column(DateTime, default=_utcnow)

    user = relationship("User", back_populates="saved_jobs")
    job = relationship("Job", back_populates="user_links")


class Application(Base):
    __tablename__ = "applications"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    job_id = Column(Integer, ForeignKey("jobs.id"), nullable=False)
    status = Column(String, default=ApplicationStatus.DISCOVERED.value)
    started_at = Column(DateTime)
    submitted_at = Column(DateTime)
    error_log = Column(Text)
    screenshot_path = Column(String)

    user = relationship("User", back_populates="applications")
    job = relationship("Job", back_populates="applications")
    logs = relationship("ApplicationLog", back_populates="application")


class CustomQuestion(Base):
    __tablename__ = "custom_questions"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    question_text = Column(Text, nullable=False)
    answer = Column(Text)
    embedding = Column(LargeBinary)
    times_seen = Column(Integer, default=1)
    created_at = Column(DateTime, default=_utcnow)

    user = relationship("User", back_populates="custom_questions")


class ApplicationLog(Base):
    __tablename__ = "application_logs"

    id = Column(Integer, primary_key=True)
    application_id = Column(Integer, ForeignKey("applications.id"), nullable=False)
    action = Column(String, nullable=False)
    details = Column(Text)
    screenshot_url = Column(String)
    timestamp = Column(DateTime, default=_utcnow)

    application = relationship("Application", back_populates="logs")
