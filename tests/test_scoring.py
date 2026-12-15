import math
from dataclasses import replace

import pytest

from scoring import (
	Component,
	ConfigError,
	IPStatus,
	Sector,
	Severity,
	Stage,
	StartupInput,
	load_config,
	load_startups_csv,
	score_startup,
)
from scoring.config import Band

# Every weighted component at or past its excellent level. SaaS gives IP weight 0, so the expected total is 100.
# Net burn is 10M - 9.2M = 0.8M a month, so runway is 125 months.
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
	commercial_stage=Stage.SCALING,
)

PRE_REVENUE_DEEPTECH = StartupInput(
	name="Pre-revenue Deep-Tech",
	sector=Sector.DEEPTECH_HARDWARE,
	cash_on_hand=200_000_000,
	monthly_revenue=0,
	monthly_opex=5_000_000,
	ip_status=IPStatus.PATENT_GRANTED,
	capex_next_12m=10_000_000,
	commercial_stage=Stage.PRE_REVENUE,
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
		assert sum(sector_cfg.pre_revenue_weights.values()) == 100


def test_strong_startup_scores_high_with_no_flags():
	result = score_startup(STRONG_SAAS)
	assert result.raw_total == pytest.approx(100.0)
	assert result.capped_total == result.raw_total
	assert result.flags == ()
	assert result.cap_reason is None
	assert result.config_version == "v2"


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
		replace(STRONG_SAAS, cash_on_hand=3_000_000, capex_next_12m=50_000_000, commercial_stage=Stage.PILOT)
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


def test_traction_blends_yoy_mom_and_ltv_to_cac():
	slow_mom = replace(STRONG_SAAS, revenue_growth_mom=1)  # MoM at the floor
	without = component(score_startup(slow_mom), Component.TRACTION)
	assert without.subscore == pytest.approx((0.5 * 1 + 0.3 * 0.2) / 0.8)
	assert "share its weight" in without.reason
	with_ratio = component(score_startup(replace(slow_mom, cac=100, ltv=500)), Component.TRACTION)
	assert with_ratio.subscore == pytest.approx(0.5 * 1 + 0.3 * 0.2 + 0.2 * 1)
	assert "LTV/CAC 5.00" in with_ratio.raw_value


def test_missing_metric_is_left_out_and_the_rest_scale_up():
	result = score_startup(replace(STRONG_SAAS, gross_margin=None))
	assert result.missing_fields == ("gross_margin",)
	for comp in (Component.GROSS_MARGIN, Component.RUNWAY, Component.CAPITAL_EFFICIENCY):
		assert component(result, comp).max_points == 0
	assert component(result, Component.TRACTION).max_points == pytest.approx(100)
	assert result.raw_total == pytest.approx(100.0)
	(flag,) = result.flags
	assert flag.id == "incomplete_data"
	assert "Scored on 35% of the weight" in flag.message
	assert result.capped_total == result.raw_total


def test_blank_capex_or_stage_flags_incomplete_data_without_changing_the_score():
	for field in ("capex_next_12m", "commercial_stage"):
		result = score_startup(replace(STRONG_SAAS, **{field: None}))
		assert result.missing_fields == (field,)
		assert flag_ids(result) == {"incomplete_data"}
		assert result.raw_total == pytest.approx(100.0)


def test_blank_revenue_still_checks_gross_margin_flags():
	result = score_startup(replace(STRONG_SAAS, monthly_revenue=None, gross_margin=-5))
	assert {"negative_unit_economics", "low_gross_margin"} <= flag_ids(result)


def test_pre_revenue_uses_runway_ip_and_stage_weights():
	result = score_startup(PRE_REVENUE_DEEPTECH)
	assert result.missing_fields == ()
	for comp in (Component.GROSS_MARGIN, Component.TRACTION, Component.CAPITAL_EFFICIENCY):
		assert component(result, comp).max_points == 0
		assert component(result, comp).reason == "Not scored before revenue"
	assert component(result, Component.RUNWAY).points == pytest.approx(35)  # 40 months, past excellent 36
	assert component(result, Component.IP_MOAT).points == pytest.approx(50)
	assert component(result, Component.STAGE).points == pytest.approx(0.3 * 15)
	assert result.raw_total == pytest.approx(89.5)
	assert flag_ids(result) == {"high_burn"}


def test_stage_scores_only_before_revenue():
	assert component(score_startup(STRONG_SAAS), Component.STAGE).max_points == 0
	pilot = score_startup(replace(PRE_REVENUE_DEEPTECH, commercial_stage=Stage.PILOT))
	assert component(pilot, Component.STAGE).points == pytest.approx(0.6 * 15)


def test_same_margin_scores_differently_by_sector():
	saas = score_startup(replace(STRONG_SAAS, gross_margin=30))
	food = score_startup(replace(STRONG_SAAS, sector=Sector.CONSUMER_FOOD, gross_margin=30))
	assert component(saas, Component.GROSS_MARGIN).subscore == pytest.approx(0.0667, abs=1e-4)  # below floor 50
	assert component(food, Component.GROSS_MARGIN).subscore == pytest.approx(0.46)  # floor 20, target 45
	assert "low_gross_margin" in flag_ids(saas)
	assert "low_gross_margin" not in flag_ids(food)


def test_ltv_below_cac_is_negative_unit_economics():
	result = score_startup(replace(STRONG_SAAS, cac=100_000, ltv=50_000))
	assert "negative_unit_economics" in flag_ids(result)
	assert result.capped_total == 60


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
		"name,sector,cash_on_hand,monthly_revenue,revenue_growth_mom,revenue_growth_yoy,gross_margin,monthly_opex,ip_status,commercial_stage,capex_next_12m\n"
		"Strong SaaS,b2b_saas,100000000,10000000,12,160,92,10000000,proprietary_tech,scaling,0\n"
		"Bare,consumer_food,,,,,,,,,\n"
		"NA,ev_cleantech,,,,,,,None,,\n",
		encoding="utf-8",
	)
	strong, bare, na = load_startups_csv(path)
	assert na.name == "NA" and na.ip_status == IPStatus.NONE
	assert strong == STRONG_SAAS
	assert score_startup(strong).raw_total == pytest.approx(100.0)
	assert bare.gross_margin is None and bare.ip_status is None
	assert "incomplete_data" in flag_ids(score_startup(bare))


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
