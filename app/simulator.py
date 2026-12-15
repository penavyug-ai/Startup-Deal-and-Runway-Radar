"""Portfolio runway simulator.

Each month calls scoring's derive() for net burn, so the simulator and the score use one burn formula.
"""

from __future__ import annotations

from dataclasses import replace

import pandas as pd

from scoring import StartupInput
from scoring.engine import derive


def simulate(
	startups: list[StartupInput],
	months: int,
	overrides: dict[str, dict] | None = None,
) -> tuple[pd.DataFrame, list[str]]:
	"""Return cash at the end of each month (index = month, one column per startup) and the names left out.

	Each startup uses its own stored inputs, and its revenue grows at its own revenue_growth_mom.
	overrides maps a startup name to replacement inputs, for example {"monthly_opex": 4_000_000}.
	"""
	overrides = overrides or {}
	cash_by_name: dict[str, list[float]] = {}
	left_out: list[str] = []
	for s in startups:
		current = replace(s, **overrides.get(s.name, {}))
		if current.cash_on_hand is None or derive(current).net_burn is None:
			left_out.append(s.name)
			continue
		growth_pct = current.revenue_growth_mom or 0
		cash = current.cash_on_hand
		series = [cash]
		for _ in range(months):
			cash -= derive(current).net_burn
			if cash <= 0:
				# Cash cannot go below 0. The line ends at 0 and the later months stay empty.
				series.append(0.0)
				break
			series.append(cash)
			revenue = (current.monthly_revenue or 0) * (1 + growth_pct / 100)
			current = replace(current, monthly_revenue=revenue)
		cash_by_name[s.name] = series + [None] * (months + 1 - len(series))
	return pd.DataFrame(cash_by_name).rename_axis("month"), left_out


def cash_out_month(cash: pd.Series) -> int | None:
	"""First month the cash is at or below 0, or None if it lasts the whole horizon."""
	hit = cash[cash <= 0]
	return int(hit.index[0]) if len(hit) else None
