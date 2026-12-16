"""Public HTTP contracts; the frontend types are generated from these models."""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints

from ..db.models import ImportStatus, Role, UserStatus
from ..ingest.manifest import StudyManifest, StudyMetadata


class HealthResponse(BaseModel):
    status: Literal["ok"]


class StudyFile(BaseModel):
    file_name: str
    asset_type: str | None
    size_bytes: int | None


class Study(BaseModel):
    """A study as a researcher may see it; ``None`` means unknown or hidden by their access level."""

    study_id: str
    study_name: str
    target_condition: str | None
    protocol_type: str | None
    description: str | None
    modalities: str
    n_participants: int | None
    n_cases: int | None
    n_controls: int | None
    files: list[StudyFile]


class AnalysisRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    analysis_id: int | None = Field(
        default=None,
        description="Saved analysis to continue, planned as a follow-up to its earlier turns; null starts a new one.",
    )
    think: bool | None = Field(default=None, description="Model thinking mode; null uses the server default.")
    graphs: bool = Field(default=False, description="Also let the model choose graphs for the result.")


class ResultTable(BaseModel):
    columns: list[str]
    column_sources: list[list[str]] = Field(
        default_factory=list,
        description="Per column, the warehouse columns (schema.table.column) it is computed from, traced from the SQL; "
        "an empty entry reads none (a constant or COUNT(*)). Empty when the lineage could not be traced.",
    )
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


class AnalysisResult(BaseModel):
    question: str
    status: Literal["ok", "clarify", "error"]
    summary: str
    elapsed_ms: float
    table: ResultTable | None
    graphs: GraphReport | None = Field(description="Null when graphs were not requested or there is no result.")
    audit: AuditTrail


class AnalysisResponse(AnalysisResult):
    analysis_id: int = Field(description="The saved analysis this turn was appended to.")


class AnalysisSummary(BaseModel):
    id: int
    title: str
    created_at: datetime
    updated_at: datetime


class SavedTurn(BaseModel):
    question: str
    created_at: datetime
    result: AnalysisResult | None = Field(
        description="Null when the user's access has changed since the turn ran; it must be asked again."
    )


class SavedAnalysisResponse(AnalysisSummary):
    turns: list[SavedTurn] = Field(description="Oldest first.")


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


class CreateStudyImportRequest(StudyMetadata):
    pass


class UploadedFile(BaseModel):
    id: int
    file_name: str
    size_bytes: int
    sha256: str
    uploaded_at: datetime


class ImportSummary(BaseModel):
    counts: dict[str, int]
    errors: int
    warnings: int
    terminology_indexed: bool | None = Field(None, description="False when the vocabulary search index is stale.")


class StudyImportResponse(BaseModel):
    id: int
    study_id: str
    status: ImportStatus
    manifest: StudyManifest
    files: list[UploadedFile]
    summary: ImportSummary | None
    error: str | None
    created_at: datetime
    finished_at: datetime | None
    in_warehouse: bool = Field(description="False for a succeeded import whose study is no longer in the warehouse.")


class AdminStudy(BaseModel):
    study_id: str
    study_name: str
    n_participants: int | None
    modalities: str
    status: Literal["imported", "missing", "draft", "queued", "running", "failed"] = Field(
        description="'imported' when the study is in the warehouse; 'missing' when its import succeeded but it is not."
    )
    import_id: int | None = Field(None, description="Null for studies that predate imports from the UI.")


class ImporterInfo(BaseModel):
    key: str
    label: str
    description: str
    extensions: list[str]
    options_schema: dict[str, Any] = Field(description="JSON Schema of the importer's options, with x-widget hints.")
    suggests: bool = Field(description="Whether the importer can pre-fill its options.")


class Concept(BaseModel):
    concept_id: int
    concept_name: str
    domain_id: str
    vocabulary_id: str
    concept_code: str | None


class IngestLogLine(BaseModel):
    file_name: str
    level: Literal["INFO", "WARN", "ERROR"]
    message: str
    entry: int | None = Field(None, description="Index of the file mapping in the manifest the line is about.")
    option: str | None = Field(None, description="Importer setting at fault, such as 'columns' or 'id_column'.")
    item: str | None = Field(None, description="Column or analyte within that setting.")


class DryRunResponse(BaseModel):
    counts: dict[str, int]
    errors: int
    warnings: int
    log: list[IngestLogLine]


class VocabularyInfo(BaseModel):
    vocabulary_id: str
    version: str | None
    concepts: int


class VocabularyLoadReport(BaseModel):
    vocabularies: dict[str, str | None] = Field(
        description="Vocabulary id to the release that was loaded; some vocabularies have no version."
    )
    concepts: int
    synonyms: int
    ancestors: int
    relationships: int
    remapped: int = Field(description="Earlier concepts that were merged or renumbered to make room.")
    terminology_indexed: bool | None = None


class VocabularyLoadResponse(BaseModel):
    id: int
    file_name: str
    size_bytes: int
    status: ImportStatus
    summary: VocabularyLoadReport | None
    error: str | None
    created_at: datetime
    finished_at: datetime | None


class VocabulariesResponse(BaseModel):
    vocabularies: list[VocabularyInfo]
    loads: list[VocabularyLoadResponse]


class SuggestionRequest(BaseModel):
    options: dict[str, Any] = Field(default_factory=dict, description="What the admin chose so far, such as the sheet.")


class SuggestedConcept(BaseModel):
    concept_id: int
    concept_name: str
    domain_id: str
    vocabulary_id: str
    concept_code: str | None
    score: float


class MappingNote(BaseModel):
    confidence: float = Field(ge=0, le=1)
    source: Literal["memory", "rules", "lexical", "embedding", "llm"]
    reason: str
    alternatives: list[SuggestedConcept]


class SuggestionResponse(BaseModel):
    options: dict[str, Any]
    notes: dict[str, MappingNote] = Field(description="Per column or analyte: why it was suggested.")


AccessLevel = Annotated[int, Field(ge=1, le=6)]
FieldKind = Literal["column", "concept", "modality"]


class ManagedUser(BaseModel):
    id: int
    email: str
    full_name: str
    role: Role
    status: UserStatus
    access_level: int | None = Field(description="Per-user override of the role's level; null follows the role.")
    effective_level: int
    study_ids: list[str] = Field(description="Studies granted to this user personally.")
    role_study_ids: list[str] = Field(
        description="Studies the user can access through their role; administrators can always access every study."
    )


class UpdateUserRequest(BaseModel):
    role: Role
    status: UserStatus
    access_level: AccessLevel | None = None


class StudyGrantsRequest(BaseModel):
    study_ids: list[str] = Field(max_length=500)


class RoleLevel(BaseModel):
    role: Role
    level: AccessLevel


class RoleLevelsRequest(BaseModel):
    levels: list[RoleLevel]


class RoleStudies(BaseModel):
    role: Role
    study_ids: list[str] = Field(description="Every user with this role can query these studies.")


class StudyField(BaseModel):
    key: str = Field(description="'column:<schema>.<table>.<column>', 'concept:<concept_id>' or 'modality:<name>'.")
    kind: FieldKind
    label: str
    default_level: int = Field(description="Required level used when the study sets none.")
    level: int | None = Field(
        description="Access level required to see this field in this study; null uses default_level."
    )


class StudyFieldsResponse(BaseModel):
    study_id: str
    fields: list[StudyField]


class FieldSetting(BaseModel):
    key: str = Field(max_length=200)
    level: AccessLevel | None = None


class UpdateStudyFieldsRequest(BaseModel):
    fields: list[FieldSetting] = Field(max_length=5000, description="Replaces the settings of the listed fields only.")
