import math
from dataclasses import replace
from datetime import date, timedelta
from io import StringIO

import pytest

from scoring import (
	Component,
	ConfigError,
	IPStatus,
	Sector,
	Severity,
	Stage,
	StartupInput,
	input_errors,
	load_config,
	load_startups_csv,
	score_startup,
)
from scoring.config import Band

# Every weighted component at or past its excellent level. SaaS gives IP weight 0, so the expected total is 100.
# Net burn is 10M - 9.2M = 0.8M a month, so runway is 125 months. LTV/CAC is 5, the excellent level.
STRONG_SAAS = StartupInput(
	name="Strong SaaS",
	sector=Sector.B2B_SAAS,
	cash_on_hand=100_000_000,
	monthly_revenue=10_000_000,
	revenue_growth_mom=12,
	revenue_growth_yoy=160,
	gross_margin=92,
	monthly_opex=10_000_000,
	ip_status=IPStatus.PROPRIETARY_TECH,
	capex_next_12m=0,
	commercial_stage=Stage.SERIES_A,
	cac=100,
	ltv=500,
)

NO_REVENUE_SEED = StartupInput(
	name="No-revenue Deep-Tech",
	sector=Sector.DEEPTECH_HARDWARE,
	cash_on_hand=200_000_000,
	monthly_revenue=0,
	monthly_opex=5_000_000,
	ip_status=IPStatus.PATENT_GRANTED,
	capex_next_12m=10_000_000,
	commercial_stage=Stage.SEED,
)


def flag_ids(result):
	return {f.id for f in result.flags}


def component(result, comp):
	return next(c for c in result.components if c.component == comp)


def test_config_weights_sum_to_100_for_every_sector():
	cfg = load_config()
	assert set(cfg.sectors) == set(Sector)
	for sector_cfg in cfg.sectors.values():
		assert sum(sector_cfg.weights.values()) == 100


def test_strong_startup_scores_high_with_no_flags():
	result = score_startup(STRONG_SAAS)
	assert result.raw_total == pytest.approx(100.0)
	assert result.capped_total == result.raw_total
	assert result.flags == ()
	assert result.cap_reason is None
	assert result.config_version == "v3"


def test_breakdown_points_add_up_to_total():
	result = score_startup(STRONG_SAAS)
	assert sum(c.points for c in result.components) == pytest.approx(result.raw_total, abs=0.05)
	assert sum(c.max_points for c in result.components) == pytest.approx(100)


def test_band_fades_below_floor_and_rises_to_excellent():
	band = Band(floor=50, target=80, excellent=90, floor_share=0.2, target_share=0.85)
	assert band.zero == 20
	assert band.score(20) == 0
	assert band.score(35) == pytest.approx(0.1)
	assert band.score(50) == pytest.approx(0.2)
	assert band.score(65) == pytest.approx(0.525)
	assert band.score(80) == pytest.approx(0.85)
	assert band.score(85) == pytest.approx(0.925)
	assert band.score(90) == 1
	assert band.score(math.inf) == 1


def test_band_zero_point_never_goes_below_zero():
	band = Band(floor=3, target=18, excellent=30, floor_share=0.2, target_share=0.85)
	assert band.zero == 0
	assert band.score(0) == 0
	assert band.score(1.5) == pytest.approx(0.1)


def test_band_scores_lower_is_better_when_target_is_below_floor():
	band = Band(floor=3, target=1, excellent=0.5, floor_share=0.2, target_share=0.85)
	assert band.zero == 5
	assert band.score(5) == 0
	assert band.score(3) == pytest.approx(0.2)
	assert band.score(2) == pytest.approx(0.525)
	assert band.score(1) == pytest.approx(0.85)
	assert band.score(0.5) == 1
	assert band.score(math.inf) == 0


def test_margin_past_target_still_earns_more():
	scores = [component(score_startup(replace(STRONG_SAAS, gross_margin=gm)), Component.GROSS_MARGIN).points for gm in (80, 85, 90)]
	assert scores == sorted(scores)
	assert len(set(scores)) == 3


def test_short_runway_is_critical_and_caps_at_60():
	result = score_startup(replace(STRONG_SAAS, cash_on_hand=3_000_000))  # 3.75 months
	assert "runway_critical" in flag_ids(result)
	assert result.raw_total > 60
	assert result.capped_total == 60
	assert result.cap_reason == f"Capped from {result.raw_total:g} to 60: Runway < 6 Months"


def test_two_critical_flags_cap_at_40():
	result = score_startup(
		replace(STRONG_SAAS, cash_on_hand=3_000_000, capex_next_12m=50_000_000, commercial_stage=Stage.SEED)
	)
	assert {"runway_critical", "high_capex_unproven"} <= flag_ids(result)
	assert result.capped_total == 40


def test_cap_does_not_raise_a_score_below_it():
	only_runway = {"gross_margin": 0, "traction": 0, "capital_efficiency": 0}
	result = score_startup(replace(STRONG_SAAS, cash_on_hand=3_000_000), weights=only_runway)
	assert result.raw_total < 60
	assert result.capped_total == result.raw_total
	assert result.cap_reason is None


def test_warning_flags_never_cap():
	result = score_startup(replace(STRONG_SAAS, cash_on_hand=8_000_000))  # 10 months
	assert "runway_warning" in flag_ids(result)
	assert all(f.severity != Severity.CRITICAL for f in result.flags)
	assert result.capped_total == result.raw_total


def test_no_ip_moat_flag_only_where_ip_has_weight():
	no_ip = replace(STRONG_SAAS, ip_status=IPStatus.NONE)
	assert "no_ip_moat" not in flag_ids(score_startup(no_ip))  # SaaS IP weight is 0
	assert "no_ip_moat" in flag_ids(score_startup(no_ip, weights={"ip_moat": 10}))
	assert "no_ip_moat" in flag_ids(score_startup(replace(no_ip, sector=Sector.EV_CLEANTECH)))


def test_profitable_startup_has_unlimited_runway_and_full_points():
	result = score_startup(replace(STRONG_SAAS, monthly_opex=5_000_000))
	assert math.isinf(result.derived.runway_months)
	runway = component(result, Component.RUNWAY)
	assert runway.subscore == 1
	assert runway.raw_value == "Unlimited"
	assert not {"runway_critical", "runway_warning"} & flag_ids(result)


def test_burn_multiple_uses_revenue_added_over_the_year():
	# Net burn 55L - 31.2L = 23.8L a month, 285.6L a year. Revenue added over the year = 40L x 12 x 80/180 = 213.3L.
	startup = replace(STRONG_SAAS, monthly_revenue=4_000_000, revenue_growth_yoy=80, gross_margin=78, monthly_opex=5_500_000)
	result = score_startup(startup)
	assert result.derived.burn_multiple == pytest.approx(1.34, abs=0.01)
	assert score_startup(replace(startup, revenue_growth_mom=-5)).derived.burn_multiple == result.derived.burn_multiple


def test_no_yoy_growth_means_no_new_revenue():
	result = score_startup(replace(STRONG_SAAS, revenue_growth_yoy=0))
	assert math.isinf(result.derived.burn_multiple)
	assert component(result, Component.CAPITAL_EFFICIENCY).points == 0


def test_series_a_traction_blends_yoy_mom_and_ltv_to_cac():
	slow_mom = replace(STRONG_SAAS, revenue_growth_mom=1)  # MoM at the floor
	traction = component(score_startup(slow_mom), Component.TRACTION)
	assert traction.subscore == pytest.approx(0.5 * 1 + 0.3 * 0.2 + 0.2 * 1)
	assert "LTV/CAC 5.00" in traction.raw_value


def test_series_a_without_cac_or_ltv_scores_ltv_to_cac_zero_and_flags_it():
	for field in ("cac", "ltv"):
		result = score_startup(replace(STRONG_SAAS, revenue_growth_mom=1, **{field: None}))
		assert result.missing_fields == (field,)
		assert component(result, Component.TRACTION).subscore == pytest.approx(0.5 * 1 + 0.3 * 0.2)
		(flag,) = result.flags
		assert flag.id == "needs_data"
		assert "LTV/CAC scores 0" in flag.message


def test_seed_traction_ignores_cac_and_ltv():
	seed = replace(STRONG_SAAS, revenue_growth_mom=1, commercial_stage=Stage.SEED)
	for cac, ltv in ((None, None), (100, 500), (100, 50)):
		result = score_startup(replace(seed, cac=cac, ltv=ltv))
		assert result.missing_fields == ()
		traction = component(result, Component.TRACTION)
		assert traction.subscore == pytest.approx((0.5 * 1 + 0.3 * 0.2) / 0.8)
		assert "only at Series A" in traction.reason


def test_missing_metric_gives_a_score_range_without_guessing():
	result = score_startup(replace(STRONG_SAAS, gross_margin=None))
	assert result.missing_fields == ("gross_margin",)
	for comp in (Component.GROSS_MARGIN, Component.RUNWAY, Component.CAPITAL_EFFICIENCY):
		assert component(result, comp).points == 0
	assert component(result, Component.TRACTION).max_points == pytest.approx(35)
	assert (result.capped_total, result.score_high) == pytest.approx((35.0, 100.0))
	(flag,) = result.flags
	assert (flag.id, flag.severity) == ("needs_data", Severity.WARNING)
	assert "Only 35% of the weight" in flag.message


def test_a_blank_never_beats_an_honest_answer():
	blank = score_startup(replace(NO_REVENUE_SEED, ip_status=None))
	honest = score_startup(replace(NO_REVENUE_SEED, ip_status=IPStatus.NONE))
	best = score_startup(replace(NO_REVENUE_SEED, ip_status=IPStatus.PATENT_GRANTED))
	assert blank.capped_total == honest.capped_total
	assert blank.score_high == best.capped_total
	assert honest.score_high is None


def test_blank_capex_or_stage_flags_needs_data_without_changing_the_score():
	# A blank stage is not Series A, so traction leaves out LTV/CAC and still scores full points.
	for field in ("capex_next_12m", "commercial_stage"):
		result = score_startup(replace(STRONG_SAAS, **{field: None}))
		assert result.missing_fields == (field,)
		assert flag_ids(result) == {"needs_data"}
		assert result.raw_total == pytest.approx(100.0) and result.score_high is None


def test_blank_revenue_still_checks_gross_margin_flags():
	result = score_startup(replace(STRONG_SAAS, monthly_revenue=None, gross_margin=-5))
	assert {"negative_unit_economics", "low_gross_margin"} <= flag_ids(result)


def test_no_revenue_seed_is_scored_on_every_metric_with_normal_weights():
	result = score_startup(NO_REVENUE_SEED)
	assert result.missing_fields == ()
	assert result.weights == load_config().sectors[Sector.DEEPTECH_HARDWARE].weights
	for comp in (Component.GROSS_MARGIN, Component.TRACTION, Component.CAPITAL_EFFICIENCY):
		assert component(result, comp).max_points > 0
		assert component(result, comp).points == 0
	assert component(result, Component.RUNWAY).points == pytest.approx(30)  # 40 months, past excellent 36
	assert component(result, Component.IP_MOAT).points == pytest.approx(40)
	assert result.raw_total == pytest.approx(70)
	assert flag_ids(result) == {"high_burn"}


def test_same_margin_scores_differently_by_sector():
	saas = score_startup(replace(STRONG_SAAS, gross_margin=30))
	food = score_startup(replace(STRONG_SAAS, sector=Sector.CONSUMER_FOOD, gross_margin=30))
	assert component(saas, Component.GROSS_MARGIN).subscore == pytest.approx(0.0667, abs=1e-4)  # below floor 50
	assert component(food, Component.GROSS_MARGIN).subscore == pytest.approx(0.46)  # floor 20, target 45
	assert "low_gross_margin" in flag_ids(saas)
	assert "low_gross_margin" not in flag_ids(food)


def test_ltv_below_cac_is_negative_unit_economics_at_series_a_only():
	result = score_startup(replace(STRONG_SAAS, cac=100_000, ltv=50_000))
	assert "negative_unit_economics" in flag_ids(result)
	assert result.capped_total == 60
	seed = score_startup(replace(STRONG_SAAS, cac=100_000, ltv=50_000, commercial_stage=Stage.SEED))
	assert seed.flags == ()


def test_good_ltv_to_cac_at_seed_is_a_positive_flag_that_leaves_the_score_alone():
	seed = replace(STRONG_SAAS, commercial_stage=Stage.SEED, cac=None, ltv=None)
	strong = score_startup(replace(seed, cac=100, ltv=300))
	(flag,) = strong.flags
	assert flag.id == "strong_unit_economics" and flag.severity == Severity.POSITIVE
	assert strong.raw_total == score_startup(seed).raw_total == strong.capped_total
	assert score_startup(replace(seed, cac=100, ltv=290)).flags == ()
	assert "strong_unit_economics" not in flag_ids(score_startup(STRONG_SAAS))


def test_high_capex_flag_fires_only_at_seed():
	big_capex = replace(STRONG_SAAS, capex_next_12m=500_000_000)
	assert "high_capex_unproven" not in flag_ids(score_startup(big_capex))
	assert "high_capex_unproven" in flag_ids(score_startup(replace(big_capex, commercial_stage=Stage.SEED)))


def test_partial_weight_override_renormalises_to_100():
	result = score_startup(STRONG_SAAS, weights={"ip_moat": 0})
	assert result.weights[Component.IP_MOAT] == 0
	assert result.raw_total == pytest.approx(100.0)


def test_single_component_weight_gives_that_subscore_times_100():
	only_margin = {"gross_margin": 1, "runway": 0, "traction": 0, "ip_moat": 0, "capital_efficiency": 0}
	result = score_startup(replace(STRONG_SAAS, gross_margin=65), weights=only_margin)
	assert result.raw_total == pytest.approx(52.5)


@pytest.mark.parametrize(
	"weights",
	[{"runway": -1}, {"gross_margin": 0, "runway": 0, "traction": 0, "ip_moat": 0, "capital_efficiency": 0}],
)
def test_invalid_weights_are_rejected(weights):
	with pytest.raises(ConfigError):
		score_startup(STRONG_SAAS, weights=weights)


def test_unknown_weight_key_is_rejected():
	with pytest.raises(ValueError):
		score_startup(STRONG_SAAS, weights={"vibes": 10})


def test_csv_rows_load_and_score(tmp_path):
	path = tmp_path / "deals.csv"
	path.write_text(
		"name,sector,cash_on_hand,monthly_revenue,revenue_growth_mom,revenue_growth_yoy,gross_margin,monthly_opex,ip_status,commercial_stage,capex_next_12m,cac,ltv\n"
		"Strong SaaS,b2b_saas,100000000,10000000,12,160,92,10000000,proprietary_tech,series_a,0,100,500\n"
		"Bare,consumer_food,,,,,,,,,,,\n"
		"NA,ev_cleantech,,,,,,,None,,,,\n",
		encoding="utf-8",
	)
	strong, bare, na = load_startups_csv(path)
	assert na.name == "NA" and na.ip_status == IPStatus.NONE
	assert strong == STRONG_SAAS
	assert score_startup(strong).raw_total == pytest.approx(100.0)
	assert bare.gross_margin is None and bare.ip_status is None
	assert "needs_data" in flag_ids(score_startup(bare))


def test_csv_money_keeps_decimals(tmp_path):
	path = tmp_path / "deals.csv"
	path.write_text("name,sector,cash_on_hand,monthly_opex\nTiny,b2b_saas,1500.75,100.5\n", encoding="utf-8")
	(tiny,) = load_startups_csv(path)
	assert tiny.cash_on_hand == 1500.75
	assert tiny.monthly_opex == 100.5


def test_csv_row_without_a_name_is_rejected(tmp_path):
	path = tmp_path / "deals.csv"
	path.write_text("name,sector\n,b2b_saas\n", encoding="utf-8")
	with pytest.raises(ValueError, match="Line 2"):
		load_startups_csv(path)


def test_cac_of_zero_gives_no_ratio():
	for ltv in (0, 500):
		result = score_startup(replace(STRONG_SAAS, revenue_growth_mom=1, cac=0, ltv=ltv))
		traction = component(result, Component.TRACTION)
		assert traction.subscore == pytest.approx(0.5 * 1 + 0.3 * 0.2)
		assert "no LTV/CAC" in traction.raw_value
	seed = score_startup(replace(STRONG_SAAS, commercial_stage=Stage.SEED, cac=0, ltv=500))
	assert "strong_unit_economics" not in flag_ids(seed)


def test_no_revenue_earns_no_growth_points():
	with_growth = score_startup(replace(NO_REVENUE_SEED, revenue_growth_yoy=150, revenue_growth_mom=10))
	assert component(with_growth, Component.TRACTION).points == 0
	assert with_growth.raw_total == score_startup(NO_REVENUE_SEED).raw_total


@pytest.mark.parametrize(
	("field", "value"),
	[
		("cash_on_hand", float("nan")),
		("monthly_revenue", float("inf")),
		("cash_on_hand", -1),
		("gross_margin", 500),
		("revenue_growth_mom", -150),
		("cac", -100),
	],
)
def test_input_errors_reject_non_finite_and_out_of_range_numbers(field, value):
	(error,) = input_errors(replace(STRONG_SAAS, **{field: value}))
	assert field in error


def test_input_errors_accept_valid_input_and_reject_a_blank_name():
	assert input_errors(STRONG_SAAS) == []
	assert input_errors(replace(STRONG_SAAS, name="   ")) == ["name is required"]


HEADER = "name,sector,cash_on_hand,gross_margin\n"


@pytest.mark.parametrize("bad", ["nan", "inf", "-5"])
def test_csv_rejects_bad_numbers_with_the_file_line(tmp_path, bad):
	path = tmp_path / "deals.csv"
	path.write_text(HEADER + "Good,b2b_saas,100,50\n\n" + f"Bad,b2b_saas,{bad},50\n", encoding="utf-8")
	with pytest.raises(ValueError, match=r"^Line 4: cash_on_hand"):
		load_startups_csv(path)


def test_csv_keeps_names_as_written(tmp_path):
	path = tmp_path / "deals.csv"
	path.write_text(HEADER + "007,b2b_saas,100,50\n1.50,b2b_saas,100,50\n", encoding="utf-8")
	assert [s.name for s in load_startups_csv(path)] == ["007", "1.50"]


def test_csv_rejects_a_name_of_only_spaces(tmp_path):
	path = tmp_path / "deals.csv"
	path.write_text(HEADER + "   ,b2b_saas,100,50\n", encoding="utf-8")
	with pytest.raises(ValueError, match="Line 2: name is required"):
		load_startups_csv(path)


def test_csv_reads_old_stage_names():
	text = "name,sector,commercial_stage\nA,b2b_saas,pilot\nB,b2b_saas,Scaling\nC,b2b_saas,Series A\n"
	assert [s.commercial_stage for s in load_startups_csv(StringIO(text))] == [Stage.SEED, Stage.SERIES_A, Stage.SERIES_A]


def test_future_as_of_is_rejected():
	(error,) = input_errors(replace(STRONG_SAAS, as_of=date.today() + timedelta(days=1)))
	assert "in the future" in error
