"""Add per-episode scripting draft for resumable generation.

Revision ID: 0008_podcast_draft_generation
Revises: 0007_podcast_studio
Create Date: 2026-12-28 13:40:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0008_podcast_draft_generation"
down_revision: str | Sequence[str] | None = "0007_podcast_studio"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "podcast_episodes",
        sa.Column("draft_generation_json", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("podcast_episodes", "draft_generation_json")