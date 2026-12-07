from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.dialects.postgresql import JSONB
from datetime import datetime, timezone
from app.db.session import Base


def now():
    return datetime.now(timezone.utc)


class GitHubAccount(Base):
    __tablename__ = "github_accounts"
    id: Mapped[int] = mapped_column(primary_key=True)
    github_id: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    login: Mapped[str] = mapped_column(String(255), index=True)
    avatar_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    encrypted_access_token: Mapped[str] = mapped_column(Text)
    connected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    repositories: Mapped[list["Repository"]] = relationship(back_populates="account", cascade="all, delete-orphan")


class Repository(Base):
    __tablename__ = "repositories"
    id: Mapped[int] = mapped_column(primary_key=True)
    __table_args__ = (UniqueConstraint("account_id", "full_name", name="uq_repositories_account_full_name"),)
    account_id: Mapped[int | None] = mapped_column(ForeignKey("github_accounts.id", ondelete="CASCADE"), nullable=True, index=True)
    full_name: Mapped[str] = mapped_column(String(255), index=True)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, default=False)
    runs: Mapped[list["WorkflowRun"]] = relationship(back_populates="repository", cascade="all, delete-orphan")
    account: Mapped[GitHubAccount | None] = relationship(back_populates="repositories")


class WorkflowRun(Base):
    __tablename__ = "workflow_runs"
    __table_args__ = (UniqueConstraint("repository_id", "github_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    repository_id: Mapped[int] = mapped_column(ForeignKey("repositories.id", ondelete="CASCADE"), index=True)
    github_id: Mapped[str] = mapped_column(String(80), index=True)
    workflow_name: Mapped[str] = mapped_column(String(255))
    branch: Mapped[str] = mapped_column(String(255), default="main")
    commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(40), default="completed")
    conclusion: Mapped[str | None] = mapped_column(String(40), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    duration_seconds: Mapped[int] = mapped_column(Integer, default=0)
    html_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    log_text: Mapped[str] = mapped_column(Text, default="")
    is_synthetic: Mapped[bool] = mapped_column(Boolean, default=False)
    repository: Mapped[Repository] = relationship(back_populates="runs")
    analysis: Mapped["Analysis | None"] = relationship(back_populates="run", cascade="all, delete-orphan", uselist=False)
    evaluations: Mapped[list["Evaluation"]] = relationship(back_populates="run", cascade="all, delete-orphan")


class Analysis(Base):
    __tablename__ = "analyses"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("workflow_runs.id", ondelete="CASCADE"), unique=True)
    category: Mapped[str] = mapped_column(String(80), index=True)
    confidence: Mapped[float] = mapped_column(default=0.0)
    summary: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict] = mapped_column(JSON().with_variant(JSONB, "postgresql"), default=dict)
    run: Mapped[WorkflowRun] = relationship(back_populates="analysis")


class Evaluation(Base):
    __tablename__ = "evaluations"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("workflow_runs.id", ondelete="CASCADE"), index=True)
    expected_category: Mapped[str] = mapped_column(String(80))
    predicted_category: Mapped[str] = mapped_column(String(80))
    summary_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    evidence_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    clarity_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    usefulness_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    correctness_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    manual_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    assisted_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    synthetic: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    run: Mapped[WorkflowRun] = relationship(back_populates="evaluations")
