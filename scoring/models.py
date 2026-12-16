from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

import pandas as pd


class Sector(StrEnum):
	B2B_SAAS = "b2b_saas"
	EV_CLEANTECH = "ev_cleantech"
	DEEPTECH_HARDWARE = "deeptech_hardware"
	CONSUMER_FOOD = "consumer_food"


class IPStatus(StrEnum):
	NONE = "none"
	PROPRIETARY_TECH = "proprietary_tech"
	PATENT_PENDING = "patent_pending"
	PATENT_GRANTED = "patent_granted"


class Stage(StrEnum):
	SEED = "seed"
	SERIES_A = "series_a"


class Component(StrEnum):
	GROSS_MARGIN = "gross_margin"
	RUNWAY = "runway"
	TRACTION = "traction"
	IP_MOAT = "ip_moat"
	CAPITAL_EFFICIENCY = "capital_efficiency"


class Severity(StrEnum):
	CRITICAL = "critical"
	WARNING = "warning"
	INFO = "info"
	POSITIVE = "positive"


@dataclass(frozen=True)
class StartupInput:
	"""Raw metrics for one startup. Money is a plain number, percentages are 0-100. None means not provided."""

	name: str
	sector: Sector
	cash_on_hand: float | None = None
	monthly_revenue: float | None = None
	revenue_growth_mom: float | None = None
	revenue_growth_yoy: float | None = None
	gross_margin: float | None = None
	monthly_opex: float | None = None
	ip_status: IPStatus | None = None
	capex_next_12m: float | None = None
	commercial_stage: Stage | None = None
	cac: float | None = None
	ltv: float | None = None
	description: str = ""
	as_of: date | None = None  # Date the metrics were true. When a name repeats, the latest as_of wins.


def _enum(kind: type[StrEnum]):
	return lambda v: kind(str(v).strip().lower())


# Older stage names and common spellings, read as the two current stages. app/db.py converts stored rows the same way.
STAGE_ALIASES = {"pre_revenue": "seed", "pilot": "seed", "scaling": "series_a", "series a": "series_a", "series-a": "series_a"}


def _stage(value) -> Stage:
	text = str(value).strip().lower()
	return Stage(STAGE_ALIASES.get(text, text))


# Column name -> how to read it. Blank cells become None.
CSV_COLUMNS = {
	"cash_on_hand": float,
	"monthly_revenue": float,
	"revenue_growth_mom": float,
	"revenue_growth_yoy": float,
	"gross_margin": float,
	"monthly_opex": float,
	"ip_status": _enum(IPStatus),
	"capex_next_12m": float,
	"commercial_stage": _stage,
	"cac": float,
	"ltv": float,
	"as_of": lambda v: date.fromisoformat(str(v).strip()),  # YYYY-MM-DD
}


# Allowed range per number field, (lowest, highest). None means no limit on that side.
INPUT_LIMITS: dict[str, tuple[float | None, float | None]] = {
	"cash_on_hand": (0, None),
	"monthly_revenue": (0, None),
	"monthly_opex": (0, None),
	"capex_next_12m": (0, None),
	"cac": (0, None),
	"ltv": (0, None),
	"gross_margin": (-100, 100),
	"revenue_growth_mom": (-100, 1000),
	"revenue_growth_yoy": (-100, 10000),
}


def input_errors(s: StartupInput) -> list[str]:
	"""Problems that make a startup unsafe to store: a blank name, or a number that is not finite or out of range."""
	errors = [] if s.name.strip() else ["name is required"]
	if s.as_of and s.as_of > date.today():
		errors.append(f"as_of {s.as_of} is in the future")
	for field, (low, high) in INPUT_LIMITS.items():
		value = getattr(s, field)
		if value is None:
			continue
		if not math.isfinite(value):
			errors.append(f"{field} must be a finite number, not {value}")
		elif (low is not None and value < low) or (high is not None and value > high):
			errors.append(f"{field} is {value:g}, outside {low if low is not None else '-'} to {high if high is not None else 'no limit'}")
	return errors


def load_startups_csv(source) -> list[StartupInput]:
	"""Read a CSV (path or uploaded file) with one startup per row. Column names match StartupInput fields.

	Raises ValueError naming the file line of the first bad row.
	"""
	# Only truly blank cells are missing. By default pandas also turns "None" and "NA" into NaN.
	# Blank lines are kept and dropped afterwards, so the index still maps to the file line.
	df = pd.read_csv(
		source,
		encoding="utf-8-sig",
		keep_default_na=False,
		na_values=[""],
		skip_blank_lines=False,
		dtype=str,  # Every cell is cast by CSV_COLUMNS, so "nan" or "007" is never guessed by pandas.
	).dropna(how="all")
	df.columns = [c.strip().lower() for c in df.columns]

	startups = []
	for index, row in zip(df.index, df.to_dict("records")):
		line = index + 2
		if pd.isna(row.get("name")) or pd.isna(row.get("sector")):
			raise ValueError(f"Line {line}: name and sector are required")
		try:
			values = {col: cast(v) for col, cast in CSV_COLUMNS.items() if not pd.isna(v := row.get(col))}
			startup = StartupInput(
				name=str(row["name"]).strip(),
				sector=_enum(Sector)(row["sector"]),
				description="" if pd.isna(row.get("description")) else str(row["description"]),
				**values,
			)
		except ValueError as exc:
			raise ValueError(f"Line {line}: {exc}") from exc
		if errors := input_errors(startup):
			raise ValueError(f"Line {line}: {'; '.join(errors)}")
		startups.append(startup)
	return startups


@dataclass(frozen=True)
class Derived:
	"""Values computed from inputs. runway_months and burn_multiple use math.inf where the ratio is unbounded."""

	gross_profit: float | None
	net_burn: float | None
	runway_months: float | None
	burn_multiple: float | None


@dataclass(frozen=True)
class ComponentScore:
	component: Component
	raw_value: str
	threshold: str
	subscore: float
	points: float
	max_points: float
	reason: str


@dataclass(frozen=True)
class Flag:
	id: str
	label: str
	severity: Severity
	message: str


@dataclass(frozen=True)
class ScoreResult:
	startup_name: str
	sector: Sector
	config_version: str
	weights: dict[Component, float]
	derived: Derived
	components: tuple[ComponentScore, ...]
	flags: tuple[Flag, ...]
	missing_fields: tuple[str, ...]
	raw_total: float
	capped_total: float
	cap_reason: str | None
	score_high: float | None = None  # High end of the score range when inputs are missing. capped_total is the low end.

##def __init__(self, main):
