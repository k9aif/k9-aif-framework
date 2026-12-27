# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework

from __future__ import annotations

from pathlib import Path
from typing import Optional

from sqlalchemy import create_engine, MetaData
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import QueuePool


class SQLiteDatabaseStorage:
    """
    OOB SQLite relational storage for K9 Model Router session state.

    Responsibilities:
    - provide SQLAlchemy engine
    - provide shared metadata object
    - create SQLite DB file if missing
    - expose session factory for RoutingStateStore
    """

    def __init__(self, db_path: str = "./runtime/k9_model_router.db", monitor=None):
        self.db_path = Path(db_path)
        self.monitor = monitor

        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        db_url = f"sqlite:///{self.db_path}"
        options = {}
        if db_path == ":memory:":
            # Every connection to ":memory:" is its own empty database, and SQLAlchemy opens one per thread: a
            # second thread found no tables and its model call failed (1.45.0). One connection, one user at a time.
            options = {"poolclass": QueuePool, "pool_size": 1, "max_overflow": 0,
                       "connect_args": {"check_same_thread": False}}
        self.engine = create_engine(db_url, future=True, **options)
        self.metadata = MetaData()
        self.SessionLocal = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
            future=True,
        )

    def get_session(self):
        return self.SessionLocal()

    def close(self):
        if self.engine:
            self.engine.dispose()