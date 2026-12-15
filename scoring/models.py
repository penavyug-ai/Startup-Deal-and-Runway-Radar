from __future__ import annotations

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
	PRE_REVENUE = "pre_revenue"
	PILOT = "pilot"
	SCALING = "scaling"


class Component(StrEnum):
	GROSS_MARGIN = "gross_margin"
	RUNWAY = "runway"
	TRACTION = "traction"
	IP_MOAT = "ip_moat"
	CAPITAL_EFFICIENCY = "capital_efficiency"
	STAGE = "stage"


class Severity(StrEnum):
	CRITICAL = "critical"
	WARNING = "warning"
	INFO = "info"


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
	"commercial_stage": _enum(Stage),
	"cac": float,
	"ltv": float,
	"as_of": lambda v: date.fromisoformat(str(v).strip()),  # YYYY-MM-DD
}


def load_startups_csv(source) -> list[StartupInput]:
	"""Read a CSV (path or uploaded file) with one startup per row. Column names match StartupInput fields."""
	# Only truly blank cells are missing. By default pandas also turns "None" and "NA" into NaN.
	df = pd.read_csv(source, encoding="utf-8-sig", keep_default_na=False, na_values=[""]).dropna(how="all")
	df.columns = [c.strip().lower() for c in df.columns]

	startups = []
	for index, row in zip(df.index, df.to_dict("records")):
		if pd.isna(row.get("name")) or pd.isna(row.get("sector")):
			raise ValueError(f"Line {index + 2}: name and sector are required")
		values = {col: cast(v) for col, cast in CSV_COLUMNS.items() if not pd.isna(v := row.get(col))}
		startups.append(
			StartupInput(
				name=str(row["name"]).strip(),
				sector=_enum(Sector)(row["sector"]),
				description="" if pd.isna(row.get("description")) else str(row["description"]),
				**values,
			)
		)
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

##def __init__(self, main):
