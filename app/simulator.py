"""Portfolio runway simulator.

Net burn follows scoring's derive(): monthly_opex minus revenue times gross margin. The simulator and the score use one
burn formula. Revenue compounds at revenue_growth_mom each month, so each projection is one vector sum.
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pandas as pd

from scoring import StartupInput
from scoring.engine import derive


def flows(s: StartupInput, months: int) -> tuple[np.ndarray, np.ndarray]:
	"""Gross profit (revenue x gross margin) and opex in months 1..months. Net burn is opex minus gross profit."""
	revenue = (s.monthly_revenue or 0.0) * (1 + (s.revenue_growth_mom or 0.0) / 100) ** np.arange(months)
	return revenue * (s.gross_margin or 0.0) / 100, np.full(months, s.monthly_opex or 0.0)


def paths(s: StartupInput, months: int) -> tuple[np.ndarray, np.ndarray] | None:
	"""Cash at the end of months 0..months and net burn in months 1..months, or None when inputs are missing.

	Net burn = opex - revenue x gross margin, with revenue growing at revenue_growth_mom. After the first month the
	cash is at or below 0, cash is 0 and then NaN, and burn is NaN.
	"""
	if s.cash_on_hand is None or derive(s).net_burn is None:
		return None
	gross_profit, opex = flows(s, months)
	burn = opex - gross_profit
	cash = np.concatenate(([s.cash_on_hand], s.cash_on_hand - np.cumsum(burn)))
	# Cash runs out only in a month that burns cash, as in derive()'s runway. Month 0 uses month 1's burn.
	burned = np.concatenate((burn[:1], burn)) > 0
	out = np.nonzero((cash <= 0) & burned)[0]
	if len(out):
		cash[out[0]] = 0.0
		cash[out[0] + 1 :] = np.nan
		burn[out[0] :] = np.nan
	return cash, burn


def simulate(
	startups: list[StartupInput],
	months: int,
	overrides: dict[str, dict] | None = None,
) -> tuple[pd.DataFrame, list[str]]:
	"""Return cash at the end of each month (index = month, one column per startup) and the names left out.

	overrides maps a startup name to replacement inputs, for example {"monthly_opex": 4_000_000}.
	"""
	overrides = overrides or {}
	cash_by_name: dict[str, np.ndarray] = {}
	left_out: list[str] = []
	for s in startups:
		result = paths(replace(s, **overrides.get(s.name, {})), months)
		if result is None:
			left_out.append(s.name)
		else:
			cash_by_name[s.name] = result[0]
	return pd.DataFrame(cash_by_name).rename_axis("month"), left_out


def cash_out_month(cash: pd.Series) -> int | None:
	"""First month the cash is at or below 0 and the path stops, or None if it lasts the whole horizon.

	paths() leaves every month after running out empty, and cash runs out by dropping from above 0 (or at month 0).
	So 0 followed by a value, or 0 after 0, is a startup at or above break-even, not an end.
	"""
	hit = cash[(cash <= 0) & cash.shift(-1).isna() & ~(cash.shift(1) <= 0)]
	return int(hit.index[0]) if len(hit) else None


def runway_month(s: StartupInput, months: int) -> int | None:
	"""Month the cash runs out within the horizon, or None if it lasts or the inputs are missing."""
	result = paths(s, months)
	return None if result is None else cash_out_month(pd.Series(result[0]))
