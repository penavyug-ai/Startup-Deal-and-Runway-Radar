import math

import pandas as pd

from app.simulator import cash_out_month, paths
from scoring import IPStatus, Sector, Stage, StartupInput

PROFITABLE = StartupInput(
	name="Profitable",
	sector=Sector.B2B_SAAS,
	cash_on_hand=0,
	monthly_revenue=100_000,
	revenue_growth_mom=0,
	gross_margin=50,
	monthly_opex=10_000,
	ip_status=IPStatus.NONE,
	capex_next_12m=0,
	commercial_stage=Stage.SEED,
)


def test_zero_cash_while_profitable_grows_instead_of_running_out():
	cash, burn = paths(PROFITABLE, 3)
	assert list(cash) == [0, 40_000, 80_000, 120_000]
	assert list(burn) == [-40_000] * 3
	assert cash_out_month(pd.Series(cash)) is None


def test_zero_cash_while_burning_runs_out_in_month_zero():
	cash, burn = paths(StartupInput(name="Burning", sector=Sector.B2B_SAAS, cash_on_hand=0, monthly_revenue=0, monthly_opex=10_000), 3)
	assert cash[0] == 0 and all(math.isnan(c) for c in cash[1:])
	assert cash_out_month(pd.Series(cash)) == 0


def test_cash_path_ends_at_zero_and_burn_stops_after_it():
	cash, burn = paths(StartupInput(name="Short", sector=Sector.B2B_SAAS, cash_on_hand=25_000, monthly_revenue=0, monthly_opex=10_000), 5)
	assert list(cash[:4]) == [25_000, 15_000, 5_000, 0]
	assert list(burn[:3]) == [10_000] * 3 and math.isnan(burn[3])
	assert cash_out_month(pd.Series(cash)) == 3


def test_zero_cash_at_break_even_never_runs_out():
	even = StartupInput(name="Even", sector=Sector.B2B_SAAS, cash_on_hand=0, monthly_revenue=20_000, gross_margin=50, monthly_opex=10_000)
	cash, burn = paths(even, 4)
	assert list(cash) == [0] * 5 and list(burn) == [0] * 4
	assert cash_out_month(pd.Series(cash)) is None
