from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

DurationPreset = Literal["short", "medium", "long"]
HostRole = Literal["host_a", "host_b"]
PodcastStage = Literal["none", "scripting", "synthesizing", "finalizing"]

# Hard schema limits for LLM-generated act metadata. These are intentionally not
# loosened: summaries are descriptive metadata, so oversized values must be
# corrected upstream rather than allowed to bypass validation.
ACT_SUMMARY_MAX_CHARS = 1000
ACT_TITLE_MAX_CHARS = 255


class PodcastHostSchema(BaseModel):
    """Host persona and verified Bulbul v4 Flash speaker bound to a role."""

    role: HostRole
    name: str = Field(..., min_length=1, max_length=64)
    personality: str = Field(..., min_length=1, max_length=400)
    speaker: str = Field(..., min_length=1, max_length=128)


class PodcastTurnSchema(BaseModel):
    """Single ordered conversational turn within a podcast act."""

    index: int = Field(..., ge=0)
    act_index: int = Field(..., ge=0)
    section_title: str = Field(..., min_length=1, max_length=255)
    host: HostRole
    host_name: str = Field(..., min_length=1, max_length=64)
    speaker_id: str = Field(..., min_length=1, max_length=128)
    text: str = Field(..., min_length=1)
    delivery: str | None = Field(default=None, max_length=120)


class PodcastActSchema(BaseModel):
    """Logical narrative act grouping ordered conversational turns."""

    act_index: int = Field(..., ge=0)
    title: str = Field(..., min_length=1, max_length=ACT_TITLE_MAX_CHARS)
    summary: str = Field(..., min_length=1, max_length=ACT_SUMMARY_MAX_CHARS)
    turns: list[PodcastTurnSchema] = Field(..., min_length=1)


class PodcastScriptSchema(BaseModel):
    """Canonical validated JSON structure stored in PodcastEpisode.script_json."""

    schema_version: str = "podcast-script-v1"
    title: str = Field(..., min_length=1, max_length=500)
    description: str = Field(..., min_length=1, max_length=1500)
    language_code: str = Field(..., min_length=2, max_length=16)
    duration_preset: DurationPreset
    target_duration_label: str
    estimated_duration_seconds: float = Field(..., gt=0)
    hosts: dict[HostRole, PodcastHostSchema]
    acts: list[PodcastActSchema] = Field(..., min_length=1)
    total_turns: int = Field(..., ge=2)
    total_chars: int = Field(..., ge=1)
    total_words: int = Field(..., ge=1)


class PodcastHostSummary(BaseModel):
    role: HostRole
    name: str
    speaker: str


class PodcastEpisodeCreateRequest(BaseModel):
    duration_preset: DurationPreset
    language_code: str | None = Field(default=None, max_length=32)


class PodcastEpisodeAdvanceRequest(BaseModel):
    max_segments: int = Field(default=3, ge=1, le=10)
    max_subchunks: int = Field(default=6, ge=1, le=12)


class PodcastEpisodeStatusResponse(BaseModel):
    episode_id: UUID
    book_id: UUID
    status: str
    failed_stage: str | None = None
    title: str | None = None
    duration_preset: DurationPreset
    language_code: str
    host_pair_key: str
    hosts: list[PodcastHostSummary]
    audio_format: str
    progress_current: int
    progress_total: int
    estimated_duration_seconds: float | None = None
    duration_seconds: float | None = None
    size_bytes: int | None = None
    error_message: str | None = None
    attempt_count: int
    needs_more_processing: bool
    reused_existing: bool = False
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None


class PodcastEpisodeAdvanceResponse(BaseModel):
    episode: PodcastEpisodeStatusResponse
    stage_executed: PodcastStage
    needs_more_processing: bool
    processed_segments: int = 0
    reused_cached_parts: int = 0
    synthesized_parts: int = 0


class PodcastHostOption(BaseModel):
    role: HostRole
    name: str
    personality: str
    speaker: str


class PodcastLanguageOption(BaseModel):
    code: str
    english_name: str
    native_name: str
    host_pair_key: str
    hosts: list[PodcastHostOption]


class PodcastOptionsResponse(BaseModel):
    book_id: UUID
    book_title: str
    book_author: str | None = None
    book_format: Literal["epub", "pdf"] = "epub"
    eligible: bool
    progress_percent: float
    required_percent: float
    default_language_code: str
    languages: list[PodcastLanguageOption]


class PodcastPlaybackPartResponse(BaseModel):
    index: int
    audio_url: str
    duration_seconds: float
    size_bytes: int
    expires_in: int | None = None
    expires_at: datetime | None = None


class PodcastPlaybackSegmentResponse(BaseModel):
    segment_index: int
    act_index: int
    section_title: str
    host_role: HostRole
    host_name: str
    speaker_id: str
    text: str
    start_offset_seconds: float
    duration_seconds: float
    size_bytes: int
    parts: list[PodcastPlaybackPartResponse]


class PodcastPlaybackActResponse(BaseModel):
    act_index: int
    title: str
    summary: str | None = None
    start_offset_seconds: float
    duration_seconds: float
    segment_indices: list[int]


class PodcastPlaybackResponse(BaseModel):
    episode_id: UUID
    book_id: UUID
    title: str | None = None
    description: str | None = None
    duration_preset: DurationPreset
    language_code: str
    host_pair_key: str
    hosts: list[PodcastHostSummary]
    audio_format: str
    estimated_duration_seconds: float | None = None
    duration_seconds: float
    size_bytes: int
    segment_count: int
    part_count: int
    acts: list[PodcastPlaybackActResponse]
    segments: list[PodcastPlaybackSegmentResponse]
    storage_mode: Literal["signed_url", "authenticated_stream"]
    expires_in: int | None = None
    expires_at: datetime | None = None
