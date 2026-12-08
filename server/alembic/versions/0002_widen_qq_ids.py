"""Widen turns.client_msg_id and channel_bindings.external_user_id to 255 chars for QQ ROBOT1.0 IDs.

Revision ID: 0002_widen_qq_ids
Revises: 0001_initial
Create Date: 2026-12-07
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002_widen_qq_ids"
down_revision: Union[str, None] = "0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("turns") as batch_op:
        batch_op.alter_column(
            "client_msg_id",
            existing_type=sa.String(64),
            type_=sa.String(255),
            existing_nullable=False,
        )
    with op.batch_alter_table("channel_bindings") as batch_op:
        batch_op.alter_column(
            "external_user_id",
            existing_type=sa.String(128),
            type_=sa.String(255),
            existing_nullable=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("turns") as batch_op:
        batch_op.alter_column(
            "client_msg_id",
            existing_type=sa.String(255),
            type_=sa.String(64),
            existing_nullable=False,
        )
    with op.batch_alter_table("channel_bindings") as batch_op:
        batch_op.alter_column(
            "external_user_id",
            existing_type=sa.String(255),
            type_=sa.String(128),
            existing_nullable=False,
        )
