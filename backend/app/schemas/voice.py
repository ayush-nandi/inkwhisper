"""Schemas for Live Voice Mode session creation and internal voice turns."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.schemas.chat import ChatMessageResponse


class VoiceTokenResponse(BaseModel):
    """Short-lived LiveKit room access details returned to the authenticated browser.

    Never includes provider secrets or the internal HMAC voice-session token.
    """

    livekit_url: str
    access_token: str
    room_name: str
    session_id: UUID
    book_id: UUID
    response_language: str
    speaker: str
    expires_in_seconds: int
    max_session_seconds: int
    idle_timeout_seconds: int


class VoiceTurnRequest(BaseModel):
    """Single finalized spoken utterance sent by the LiveKit voice agent worker."""

    question: str = Field(..., min_length=1, max_length=1500)
    turn_id: str = Field(..., min_length=1, max_length=128)

    @field_validator("question")
    @classmethod
    def validate_question(cls, value: str) -> str:
        stripped = " ".join(value.split()).strip()
        if not stripped:
            raise ValueError("Spoken question must not be blank.")
        return stripped

    @field_validator("turn_id")
    @classmethod
    def validate_turn_id(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("turn_id must not be blank.")
        return stripped


class VoiceTurnResponse(BaseModel):
    """Authoritative Book Companion reply returned to the voice agent worker."""

    session_id: UUID
    turn_id: str
    duplicate: bool = False
    spoken_text: str
    user_message: ChatMessageResponse
    assistant_message: ChatMessageResponse
    is_completed: bool
    response_language: str
    speaker: str
    passages_used: int
    history_messages_used: int
