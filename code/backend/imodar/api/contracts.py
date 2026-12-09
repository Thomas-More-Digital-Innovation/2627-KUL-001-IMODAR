"""Public HTTP contracts; the frontend types are generated from these models."""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints

from ..db.models import Role


class HealthResponse(BaseModel):
    status: Literal["ok"]


class Study(BaseModel):
    study_id: str
    study_name: str
    n_participants: int
    modalities: str


class AnalysisRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    think: bool | None = Field(default=None, description="Model thinking mode; null uses the server default.")
    graphs: bool = Field(default=False, description="Also let the model choose graphs for the result.")


class ResultTable(BaseModel):
    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    truncated: bool
    elapsed_ms: float


class ResolvedEntity(BaseModel):
    mention: str
    resolved_to: str
    concept_id: int | None
    domain: str
    score: float
    source: str
    studies: list[str]


class GuardCheck(BaseModel):
    name: str
    passed: bool
    detail: str


class AuditTrail(BaseModel):
    reasoning: str
    data_sources: list[str]
    sql: str
    entities: list[ResolvedEntity]
    checks: list[GuardCheck]
    attempts: int


class Graph(BaseModel):
    type: str
    title: str
    rationale: str
    png_base64: str


class RejectedGraph(BaseModel):
    type: str
    title: str
    reason: str


class GraphReport(BaseModel):
    items: list[Graph]
    rejected: list[RejectedGraph]
    error: str | None


class AnalysisResponse(BaseModel):
    question: str
    status: Literal["ok", "clarify", "error"]
    summary: str
    elapsed_ms: float
    table: ResultTable | None
    graphs: GraphReport | None = Field(description="Null when graphs were not requested or there is no result.")
    audit: AuditTrail


class LoginRequest(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=128)
    remember: bool = False


class LoginResponse(BaseModel):
    next: Literal["enrol", "verify"]


class CodeRequest(BaseModel):
    code: str = Field(min_length=6, max_length=32, pattern=r"^[0-9A-Za-z -]+$")


class EnrolmentResponse(BaseModel):
    secret: str
    qr_code: str


class RecoveryCodesResponse(BaseModel):
    recovery_codes: list[str]


class CurrentUser(BaseModel):
    email: str
    full_name: str
    role: Role
    avatar_url: str | None = Field(description="Changes whenever the photo changes, so it can be cached.")


class ActiveSession(BaseModel):
    id: int
    user_agent: str | None
    created_at: datetime
    expires_at: datetime
    current: bool


class SessionsResponse(BaseModel):
    sessions: list[ActiveSession]


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(max_length=128)
    new_password: str = Field(min_length=12, max_length=128)


class UpdateProfileRequest(BaseModel):
    full_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    email: Annotated[
        str,
        StringConstraints(strip_whitespace=True, to_lower=True, max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"),
    ]
    current_password: str | None = Field(default=None, max_length=128, description="Required to change the email.")
