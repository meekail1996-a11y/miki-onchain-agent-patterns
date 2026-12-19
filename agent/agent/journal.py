import json
import sqlite3
from pathlib import Path
from datetime import datetime, timezone
from contextlib import contextmanager


class Journal:
    def __init__(self, db_path="agent/data/agent.db"):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        with self._connect() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS evaluations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    token_address TEXT NOT NULL,
                    recipient TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    approved INTEGER NOT NULL,
                    result_json TEXT NOT NULL
                )
            """)

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.db_path)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def save_evaluation(
        self,
        token_address: str,
        recipient: str,
        amount: int,
        result: dict,
    ):
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO evaluations (
                    created_at, token_address, recipient,
                    amount, approved, result_json
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    datetime.now(timezone.utc).isoformat(),
                    token_address,
                    recipient,
                    str(amount),
                    int(result["approved"]),
                    json.dumps(result),
                ),
            )

    def get_recent_evaluations(self, limit=10):
        if limit <= 0:
            raise ValueError("Limit must be positive")

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT created_at, token_address, recipient,
                       amount, approved, result_json
                FROM evaluations
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        return [
            {
                "created_at": row[0],
                "token_address": row[1],
                "recipient": row[2],
                "amount": row[3],
                "approved": bool(row[4]),
                "result": json.loads(row[5]),
            }
            for row in rows
        ]
