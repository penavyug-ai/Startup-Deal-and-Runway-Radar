"""SQLite storage.

The startups table holds raw inputs. The app scores startups again on every read, so a config change
applies to every stored startup. The score_log table keeps each new score with its inputs and flags,
for history and future ML training. A move to Postgres changes this file and nothing else.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import fields
from datetime import date, datetime
from enum import Enum
from pathlib import Path

from scoring import IPStatus, ScoreResult, Sector, Stage, StartupInput

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "radar.db"
COLUMNS = [f.name for f in fields(StartupInput)]
_COLUMN_LIST = ", ".join(COLUMNS)
_FROM_DB = {"sector": Sector, "ip_status": IPStatus, "commercial_stage": Stage, "as_of": date.fromisoformat}


def connect(path: Path = DB_PATH) -> sqlite3.Connection:
	path.parent.mkdir(parents=True, exist_ok=True)
	conn = sqlite3.connect(path, check_same_thread=False)
	columns = ", ".join(f"{c} TEXT PRIMARY KEY" if c == "name" else c for c in COLUMNS)
	conn.execute(f"CREATE TABLE IF NOT EXISTS startups ({columns})")
	conn.execute(
		"""CREATE TABLE IF NOT EXISTS score_log (
			id INTEGER PRIMARY KEY AUTOINCREMENT,
			scored_at TEXT NOT NULL,
			name TEXT NOT NULL,
			sector TEXT NOT NULL,
			config_version TEXT NOT NULL,
			inputs TEXT NOT NULL,
			raw_total REAL NOT NULL,
			capped_total REAL NOT NULL,
			cap_reason TEXT,
			components TEXT NOT NULL,
			flags TEXT NOT NULL
		)"""
	)
	return conn


def _to_db(value):
	if isinstance(value, Enum):
		return value.value
	if isinstance(value, date):
		return value.isoformat()
	return value


def save_startups(conn: sqlite3.Connection, startups: list[StartupInput]) -> dict[str, int]:
	"""Insert or update startups by name. A row is skipped only when both rows have as_of and the new one is older."""
	counts = {"added": 0, "updated": 0, "skipped as older": 0}
	placeholders = ", ".join("?" for _ in COLUMNS)
	with conn:
		for s in startups:
			row = conn.execute("SELECT as_of FROM startups WHERE name = ?", (s.name,)).fetchone()
			if row is None:
				counts["added"] += 1
			elif row[0] and s.as_of and s.as_of < date.fromisoformat(row[0]):
				counts["skipped as older"] += 1
				continue
			else:
				counts["updated"] += 1
			conn.execute(
				f"INSERT OR REPLACE INTO startups ({_COLUMN_LIST}) VALUES ({placeholders})",
				[_to_db(getattr(s, c)) for c in COLUMNS],
			)
	return counts


def load_startups(conn: sqlite3.Connection) -> list[StartupInput]:
	startups = []
	for values in conn.execute(f"SELECT {_COLUMN_LIST} FROM startups ORDER BY name"):
		row = {c: _FROM_DB[c](v) if c in _FROM_DB and v is not None else v for c, v in zip(COLUMNS, values)}
		row["description"] = row["description"] or ""
		startups.append(StartupInput(**row))
	return startups


def log_scores(conn: sqlite3.Connection, startups: list[StartupInput], results: dict[str, ScoreResult]) -> int:
	"""Add a score_log row for each startup whose inputs or config version changed since its last row.

	inputs, components and flags are JSON text. Returns the number of rows added.
	"""
	added = 0
	now = datetime.now().isoformat(timespec="seconds")
	with conn:
		for s in startups:
			r = results[s.name]
			inputs = json.dumps({c: _to_db(getattr(s, c)) for c in COLUMNS})
			last = conn.execute(
				"SELECT config_version, inputs FROM score_log WHERE name = ? ORDER BY id DESC LIMIT 1", (s.name,)
			).fetchone()
			if last == (r.config_version, inputs):
				continue
			components = {
				c.component.value: {"value": c.raw_value, "subscore": c.subscore, "points": c.points, "max_points": c.max_points}
				for c in r.components
			}
			flags = [{"id": f.id, "label": f.label, "severity": f.severity.value, "message": f.message} for f in r.flags]
			conn.execute(
				"""INSERT INTO score_log (scored_at, name, sector, config_version, inputs, raw_total, capped_total,
				cap_reason, components, flags) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
				(now, s.name, s.sector.value, r.config_version, inputs, r.raw_total, r.capped_total, r.cap_reason,
				json.dumps(components), json.dumps(flags)),
			)
			added += 1
	return added


def delete_startup(conn: sqlite3.Connection, name: str) -> None:
	with conn:
		conn.execute("DELETE FROM startups WHERE name = ?", (name,))
