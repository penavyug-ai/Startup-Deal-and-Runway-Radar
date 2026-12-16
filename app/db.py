"""SQLite storage.

The startups table holds raw inputs. The app scores startups again on every read, so a config change
applies to every stored startup. The score_log table keeps each new score with its inputs and flags,
for history and future ML training. A move to Postgres changes this file and nothing else.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import fields, replace
from datetime import date, datetime
from enum import Enum
from pathlib import Path

from scoring import IPStatus, ScoreResult, Sector, Stage, StartupInput

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "radar.db"
REPORT_PATH = DB_PATH.with_name("scores.md")
COLUMNS = [f.name for f in fields(StartupInput)]
_COLUMN_LIST = ", ".join(COLUMNS)
_FROM_DB = {"sector": Sector, "ip_status": IPStatus, "commercial_stage": Stage, "as_of": date.fromisoformat}


def connect(path: Path = DB_PATH) -> sqlite3.Connection:
	path.parent.mkdir(parents=True, exist_ok=True)
	conn = sqlite3.connect(path, check_same_thread=False)
	columns = ", ".join(f"{c} TEXT PRIMARY KEY" if c == "name" else c for c in COLUMNS)
	conn.execute(f"CREATE TABLE IF NOT EXISTS startups ({columns})")
	with conn:
		conn.execute(
			"UPDATE startups SET commercial_stage = CASE commercial_stage WHEN 'scaling' THEN 'series_a' ELSE 'seed' END "
			"WHERE commercial_stage IN ('pre_revenue', 'pilot', 'scaling')"
		)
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


def _from_db(values) -> StartupInput:
	row = {c: _FROM_DB[c](v) if c in _FROM_DB and v is not None else v for c, v in zip(COLUMNS, values)}
	row["description"] = row["description"] or ""
	return StartupInput(**row)


def save_startups(
	conn: sqlite3.Connection, startups: list[StartupInput]
) -> tuple[dict[str, int], dict[str, list[str]]]:
	"""Insert new startups, or merge into a stored one by name. Returns counts and the fields changed per startup.

	A merge takes only the fields the new row fills in, so a blank never erases a stored value.
	A row is skipped when both rows have as_of and the new one is older.
	"""
	counts = {"added": 0, "updated": 0, "skipped as older": 0}
	changed: dict[str, list[str]] = {}
	placeholders = ", ".join("?" for _ in COLUMNS)
	with conn:
		for s in startups:
			row = conn.execute(f"SELECT {_COLUMN_LIST} FROM startups WHERE name = ?", (s.name,)).fetchone()
			if row is None:
				counts["added"] += 1
				merged = s
			else:
				stored = _from_db(row)
				if stored.as_of and s.as_of and s.as_of < stored.as_of:
					counts["skipped as older"] += 1
					continue
				filled = {c: getattr(s, c) for c in COLUMNS if getattr(s, c) not in (None, "")}
				merged = replace(stored, **filled)
				changed[s.name] = [c for c in COLUMNS if getattr(merged, c) != getattr(stored, c)]
				counts["updated"] += 1
			conn.execute(
				f"INSERT OR REPLACE INTO startups ({_COLUMN_LIST}) VALUES ({placeholders})",
				[_to_db(getattr(merged, c)) for c in COLUMNS],
			)
	return counts, changed


def load_startups(conn: sqlite3.Connection) -> list[StartupInput]:
	return [_from_db(values) for values in conn.execute(f"SELECT {_COLUMN_LIST} FROM startups ORDER BY name")]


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


def _one_line(text) -> str:
	return " ".join(str(text).split())


def _md_row(cells) -> str:
	return "| " + " | ".join(_one_line(c).replace("|", "\\|") for c in cells) + " |"


def report_markdown(startups: list[StartupInput], results: dict[str, ScoreResult]) -> str:
	"""Return the current scores as Markdown: a summary table, then each startup's components and flags."""
	ranked = sorted(startups, key=lambda s: -results[s.name].capped_total)
	version = results[ranked[0].name].config_version if ranked else ""
	lines = [
		"# Startup scores",
		"",
		f"Written {datetime.now().isoformat(timespec='seconds')}, config version {version}.",
		"",
		_md_row(["Startup", "Sector", "Score", "Raw score", "Cap", "Flags"]),
		_md_row(["---"] * 6),
	]
	for s in ranked:
		r = results[s.name]
		flags = ", ".join(f.label for f in r.flags) or "None"
		score = f"{r.capped_total:.1f}" if r.score_high is None else f"{r.capped_total:.1f} to {r.score_high:.1f}"
		lines.append(_md_row([s.name, s.sector.value, score, f"{r.raw_total:.1f}", r.cap_reason or "None", flags]))
	for s in ranked:
		r = results[s.name]
		score = f"{r.capped_total:.1f}" if r.score_high is None else f"{r.capped_total:.1f} to {r.score_high:.1f}, until the missing data is supplied"
		lines += ["", f"## {_one_line(s.name)}", "", f"Score {score} of 100.", "",
			_md_row(["Component", "Value", "Points", "Reason"]), _md_row(["---"] * 4)]
		lines += [_md_row([c.component.value.replace("_", " ").capitalize(), c.raw_value, f"{c.points:.1f} of {c.max_points:.1f}", c.reason]) for c in r.components]
		if r.flags:
			lines += ["", "Flags:", ""] + [f"- {f.label} ({f.severity.value}): {_one_line(f.message)}" for f in r.flags]
	return "\n".join(lines) + "\n"


def write_report(report: str, path: Path = REPORT_PATH) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(report, encoding="utf-8")


def delete_startup(conn: sqlite3.Connection, name: str) -> None:
	with conn:
		conn.execute("DELETE FROM startups WHERE name = ?", (name,))
