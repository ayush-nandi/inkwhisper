"""Enable pgvector extension if available.

Revision ID: 0001_enable_pgvector
Revises:
Create Date: 2026-12-25 14:24:00
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0001_enable_pgvector"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Enable the PostgreSQL vector extension when installed on the server."""
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM pg_available_extensions
                WHERE name = 'vector'
            ) THEN
                CREATE EXTENSION IF NOT EXISTS vector;
            ELSE
                RAISE NOTICE 'pgvector extension is not available on this PostgreSQL server. Install pgvector manually, then run: CREATE EXTENSION IF NOT EXISTS vector;';
            END IF;
        END
        $$
        """
    )


def downgrade() -> None:
    """No-op downgrade to avoid dropping a potentially shared extension.

    If you need to remove the extension manually on an unused database, run:
        DROP EXTENSION IF EXISTS vector;
    """
