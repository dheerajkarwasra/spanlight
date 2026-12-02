"""A text-only support application with a durable, user-readable reply status."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from openai import OpenAI


@dataclass(frozen=True)
class SavedReply:
    text: str
    status: str


class SupportApp:
    def __init__(self, client: OpenAI, database: Path) -> None:
        self.client = client
        self.database = database
        with closing(sqlite3.connect(database)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS replies (id TEXT PRIMARY KEY, text TEXT, status TEXT)"
            )

    def ask(self, question: str) -> str:
        parts: list[str] = []
        status = "interrupted"
        with self.client.chat.completions.create(
            model="support-model",
            messages=[{"role": "user", "content": question}],
            stream=True,
        ) as stream:
            for chunk in stream:
                for choice in chunk.choices:
                    if choice.delta.content:
                        parts.append(choice.delta.content)
                    if choice.finish_reason == "stop":
                        status = "complete"

        reply_id = uuid4().hex
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("INSERT INTO replies VALUES (?, ?, ?)", (reply_id, "".join(parts), status))
            db.commit()
        return reply_id

    def read_saved_reply(self, reply_id: str) -> SavedReply:
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute(
                "SELECT text, status FROM replies WHERE id = ?", (reply_id,)
            ).fetchone()
        if row is None:
            raise KeyError(reply_id)
        return SavedReply(*row)
