"""Application data only; study data stays in the read-only DuckDB warehouse."""

from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    LargeBinary,
    MetaData,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    # Stable names let Alembic alter or drop constraints later.
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class Role(enum.StrEnum):
    INTERN = "intern"
    RESEARCHER = "researcher"
    ADMIN = "admin"


class UserStatus(enum.StrEnum):
    INVITED = "invited"
    ACTIVE = "active"
    SUSPENDED = "suspended"


def _values(members: type[enum.StrEnum]) -> list[str]:
    return [member.value for member in members]


class User(Base):
    """A workspace account."""

    __tablename__ = "users"
    __table_args__ = (CheckConstraint("access_level BETWEEN 1 AND 6", name="access_level"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320))
    full_name: Mapped[str] = mapped_column(String(200))
    role: Mapped[Role] = mapped_column(
        Enum(Role, name="role", native_enum=False, length=20, create_constraint=True, values_callable=_values)
    )
    status: Mapped[UserStatus] = mapped_column(
        Enum(UserStatus, name="status", native_enum=False, length=20, create_constraint=True, values_callable=_values),
        default=UserStatus.INVITED,
    )
    # Nullable so accounts that only use SSO can be added later.
    password_hash: Mapped[str | None] = mapped_column(String(255))
    totp_secret: Mapped[str | None] = mapped_column(String(255))
    totp_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    totp_last_step: Mapped[int | None]
    failed_attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Deferred: every request loads the user, but only the avatar endpoint needs the image.
    avatar: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    avatar_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Overrides the role's level for this user only; null follows the role.
    access_level: Mapped[int | None]


class SessionStage(enum.StrEnum):
    PENDING = "pending"
    FULL = "full"


class UserSession(Base):
    """A signed-in device; the token itself is only known to the browser."""

    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    stage: Mapped[SessionStage] = mapped_column(
        Enum(SessionStage, name="stage", native_enum=False, length=20, create_constraint=True, values_callable=_values)
    )
    remember: Mapped[bool]
    # Shown to the user so they can recognise their own devices.
    user_agent: Mapped[str | None] = mapped_column(String(255))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RecoveryCode(Base):
    """An unused 2FA recovery code; rows are deleted on use."""

    __tablename__ = "recovery_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    code_hash: Mapped[str] = mapped_column(String(64))


Index("uq_users_email_lower", func.lower(User.email), unique=True)


class Analysis(Base):
    """A signed-in user's saved conversation."""

    __tablename__ = "analyses"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AnalysisTurn(Base):
    """A saved result and the access fingerprint under which it ran."""

    __tablename__ = "analysis_turns"
    __table_args__ = (UniqueConstraint("analysis_id", "position"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    analysis_id: Mapped[int] = mapped_column(ForeignKey("analyses.id", ondelete="CASCADE"))
    position: Mapped[int]
    question: Mapped[str] = mapped_column(String(2000))
    result: Mapped[dict] = mapped_column(JSONB)
    access_fingerprint: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ImportStatus(enum.StrEnum):
    DRAFT = "draft"
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class StudyImport(Base):
    """An admin's import of one study; the study data itself only ever lands in the warehouse."""

    __tablename__ = "study_imports"

    id: Mapped[int] = mapped_column(primary_key=True)
    study_id: Mapped[str] = mapped_column(String(40), unique=True)
    status: Mapped[ImportStatus] = mapped_column(
        Enum(
            ImportStatus,
            name="import_status",
            native_enum=False,
            length=20,
            create_constraint=True,
            values_callable=_values,
        ),
        default=ImportStatus.DRAFT,
    )
    # Mapping configuration only (columns, value maps, concept ids); never participant rows.
    manifest: Mapped[dict] = mapped_column(JSONB)
    # Row and log counts only: the ingest log can name patients, so it stays in the warehouse.
    summary: Mapped[dict | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(String(2000))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    files: Mapped[list[StudyImportFile]] = relationship(
        back_populates="study_import", cascade="all, delete-orphan", order_by="StudyImportFile.id"
    )


class StudyImportFile(Base):
    """An uploaded source file; stored once under IMODAR_SOURCES and never overwritten."""

    __tablename__ = "study_import_files"

    id: Mapped[int] = mapped_column(primary_key=True)
    import_id: Mapped[int] = mapped_column(ForeignKey("study_imports.id", ondelete="CASCADE"), index=True)
    file_name: Mapped[str] = mapped_column(String(255))
    stored_name: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    study_import: Mapped[StudyImport] = relationship(back_populates="files")


class VocabularyLoad(Base):
    """An upload of OHDSI Athena vocabularies; the zip is deleted once it has been loaded."""

    __tablename__ = "vocabulary_loads"

    id: Mapped[int] = mapped_column(primary_key=True)
    file_name: Mapped[str] = mapped_column(String(255))
    stored_name: Mapped[str | None] = mapped_column(String(255))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[ImportStatus] = mapped_column(
        Enum(
            ImportStatus,
            name="vocabulary_load_status",
            native_enum=False,
            length=20,
            create_constraint=True,
            values_callable=_values,
        ),
        default=ImportStatus.QUEUED,
    )
    summary: Mapped[dict | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(String(2000))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RoleLevelSetting(Base):
    """The access level (1-6) every user of a role gets unless their own account overrides it."""

    __tablename__ = "role_levels"
    __table_args__ = (CheckConstraint("level BETWEEN 1 AND 6", name="level"),)

    role: Mapped[Role] = mapped_column(
        Enum(Role, name="role", native_enum=False, length=20, create_constraint=True, values_callable=_values),
        primary_key=True,
    )
    level: Mapped[int]


class StudyGrant(Base):
    """A study a non-admin user may query. Study ids are warehouse identifiers, not foreign keys."""

    __tablename__ = "study_grants"
    __table_args__ = (UniqueConstraint("user_id", "study_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    study_id: Mapped[str] = mapped_column(String(40))


class RoleStudyGrant(Base):
    """A study every user with this role may query. Study ids are warehouse identifiers, not foreign keys."""

    __tablename__ = "role_study_grants"
    __table_args__ = (UniqueConstraint("role", "study_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    role: Mapped[Role] = mapped_column(
        Enum(Role, name="role", native_enum=False, length=20, create_constraint=True, values_callable=_values)
    )
    study_id: Mapped[str] = mapped_column(String(40))


class StudyFieldLevel(Base):
    """A study's sensitivity level for one column, concept or modality; absent rows use the default."""

    __tablename__ = "study_field_levels"
    __table_args__ = (UniqueConstraint("study_id", "field_key"), CheckConstraint("level BETWEEN 1 AND 6", name="level"))

    id: Mapped[int] = mapped_column(primary_key=True)
    study_id: Mapped[str] = mapped_column(String(40))
    field_key: Mapped[str] = mapped_column(String(200))
    level: Mapped[int]


class WarehouseGeneration(Base):
    """The warehouse version the access rules were last committed with; startup recovery publishes it."""

    __tablename__ = "warehouse_generations"

    # The configured warehouse path, so a test or relocated warehouse never adopts another one's version.
    warehouse: Mapped[str] = mapped_column(String(1024), primary_key=True)
    version: Mapped[str] = mapped_column(String(255))
    committed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
