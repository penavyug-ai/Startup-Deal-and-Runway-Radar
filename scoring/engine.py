from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from scoring.config import Band, KnockoutCap, ScoringConfig, SectorConfig, load_config  # , validate_weights
from scoring.models import (
	Component,
	ComponentScore,
	Derived,
	Flag,
	IPStatus,
	ScoreResult,
	Severity,
	Stage,
	StartupInput,
)

REQUIRED_FIELDS = (
	"cash_on_hand",
	"monthly_revenue",
	"revenue_growth_mom",
	"revenue_growth_yoy",
	"gross_margin",
	"monthly_opex",
	"ip_status",
	"capex_next_12m",  # needed only by the High Capex flag, so a blank adds Needs Data but drops no component
	"commercial_stage",
)

# With no revenue, gross margin and growth are 0, not missing.
NO_REVENUE_EXEMPT = ("revenue_growth_mom", "revenue_growth_yoy", "gross_margin")
SERIES_A_FIELDS = ("cac", "ltv")

COMPONENT_INPUTS: dict[Component, tuple[str, ...]] = {
	Component.GROSS_MARGIN: ("monthly_revenue", "gross_margin"),
	Component.RUNWAY: ("cash_on_hand", "monthly_revenue", "gross_margin", "monthly_opex"),
	Component.TRACTION: ("monthly_revenue", "revenue_growth_yoy", "revenue_growth_mom"),
	Component.IP_MOAT: ("ip_status",),
	Component.CAPITAL_EFFICIENCY: ("monthly_revenue", "revenue_growth_yoy", "gross_margin", "monthly_opex"),
}

TRACTION_PARTS = {"growth_yoy": "YoY", "growth_mom": "MoM", "ltv_to_cac": "LTV/CAC"}


@dataclass(frozen=True)
class _Ctx:
	s: StartupInput
	d: Derived
	sector: SectorConfig
	cfg: ScoringConfig
	missing: tuple[str, ...]
	weights: dict[Component, float]
	scored_share: float


@dataclass(frozen=True)
class _Partial:
	subscore: float
	raw_value: str
	threshold: str
	reason: str


# ---------- formatting ----------


def fmt_num(value: float) -> str:
	return f"{value:,.2f}".removesuffix(".00")


def _band_text(band: Band, unit: str = "") -> str:
	return f"floor {band.floor:g}{unit}, target {band.target:g}{unit}, excellent {band.excellent:g}{unit}"


def _band_reason(band: Band, subscore: float) -> str:
	if subscore >= 1:
		return "At or better than the excellent level"
	if subscore >= band.target_share:
		return "Between the sector target and the excellent level"
	if subscore >= band.floor_share:
		return "Between the sector floor and target"
	if subscore > 0:
		return "Below the sector floor, so only partial points"
	return "Far below the sector floor"


def _missing_inputs(component: Component, missing: tuple[str, ...]) -> list[str]:
	return [f for f in COMPONENT_INPUTS[component] if f in missing]


# ---------- derived metrics ----------


def find_missing(s: StartupInput) -> tuple[str, ...]:
	exempt = NO_REVENUE_EXEMPT if s.monthly_revenue == 0 else ()
	required = REQUIRED_FIELDS + (SERIES_A_FIELDS if s.commercial_stage == Stage.SERIES_A else ())
	return tuple(f for f in required if f not in exempt and getattr(s, f) is None)


def ltv_to_cac(s: StartupInput) -> float | None:
	"""LTV divided by CAC, or None when either is blank or CAC is 0 or less, since no real ratio exists then."""
	if s.cac is None or s.ltv is None or s.cac <= 0:
		return None
	return s.ltv / s.cac


def derive(s: StartupInput) -> Derived:
	rev = s.monthly_revenue

	if rev == 0:
		gross_profit: float | None = 0.0
	elif rev is not None and s.gross_margin is not None:
		gross_profit = rev * s.gross_margin / 100
	else:
		gross_profit = None

	net_burn = s.monthly_opex - gross_profit if s.monthly_opex is not None and gross_profit is not None else None

	if net_burn is None or s.cash_on_hand is None:
		runway: float | None = None
	elif net_burn <= 0:
		runway = math.inf
	else:
		runway = s.cash_on_hand / net_burn

	if net_burn is None:
		burn_multiple: float | None = None
	elif net_burn <= 0:
		burn_multiple = 0.0
	else:
		# Burn over a year against revenue added over that year. YoY covers twelve months, so one odd month moves it less.
		yoy = s.revenue_growth_yoy
		if rev == 0:
			net_new_revenue: float | None = 0.0
		elif rev is not None and yoy is not None:
			net_new_revenue = rev * 12 * yoy / (100 + yoy) if yoy > 0 else 0.0
		else:
			net_new_revenue = None
		if net_new_revenue is None:
			burn_multiple = None
		elif net_new_revenue <= 0:
			burn_multiple = math.inf
		else:
			burn_multiple = net_burn * 12 / net_new_revenue

	return Derived(gross_profit=gross_profit, net_burn=net_burn, runway_months=runway, burn_multiple=burn_multiple)


# ---------- component scorers ----------


def _score_gross_margin(c: _Ctx) -> _Partial:
	band = c.sector.gross_margin_pct
	threshold = _band_text(band, "%")
	if c.s.monthly_revenue == 0:
		return _Partial(0.0, "No revenue", threshold, "No revenue yet, so no gross margin")
	gm = c.s.gross_margin
	sub = band.score(gm)
	return _Partial(sub, f"{gm:g}%", threshold, _band_reason(band, sub))


def _score_runway(c: _Ctx) -> _Partial:
	band = c.sector.runway_months
	threshold = _band_text(band, " months")
	runway = c.d.runway_months
	if math.isinf(runway):
		return _Partial(1.0, "Unlimited", threshold, "Not burning cash")
	sub = band.score(runway)
	return _Partial(sub, f"{runway:.1f} months", threshold, _band_reason(band, sub))


def _score_traction(c: _Ctx) -> _Partial:
	s, sector, mix = c.s, c.sector, c.cfg.traction_mix
	threshold = (
		f"YoY {_band_text(sector.growth_yoy_pct, '%')}; MoM {_band_text(sector.growth_mom_pct, '%')}; "
		f"LTV/CAC {_band_text(c.cfg.ltv_to_cac)}"
	)
	if s.monthly_revenue == 0:
		return _Partial(0.0, "No revenue", threshold, "No revenue yet, so no growth to score")
	yoy, mom = s.revenue_growth_yoy or 0.0, s.revenue_growth_mom or 0.0
	parts = {
		"growth_yoy": (sector.growth_yoy_pct.score(yoy), f"{yoy:g}% YoY"),
		"growth_mom": (sector.growth_mom_pct.score(mom), f"{mom:g}% MoM"),
	}
	series_a = s.commercial_stage == Stage.SERIES_A
	ratio = ltv_to_cac(s)
	if series_a:
		parts["ltv_to_cac"] = (0.0, "no LTV/CAC") if ratio is None else (c.cfg.ltv_to_cac.score(ratio), f"LTV/CAC {ratio:.2f}")
	share_total = sum(mix[k] for k in parts)
	sub = sum(mix[k] * part for k, (part, _) in parts.items()) / share_total if share_total else 0.0
	reason = "Blend of " + ", ".join(f"{TRACTION_PARTS[k]} {part:.0%}" for k, (part, _) in parts.items())
	if series_a and ratio is None:
		reason += ". Series A needs CAC above 0 and LTV, so LTV/CAC scores 0"
	elif not series_a:
		reason += ". LTV/CAC counts only at Series A, so YoY and MoM share its weight"
	return _Partial(sub, ", ".join(text for _, text in parts.values()), threshold, reason)


def _score_ip_moat(c: _Ctx) -> _Partial:
	status = c.s.ip_status
	sub = c.cfg.ip_scores[status]
	label = status.value.replace("_", " ")
	threshold = ", ".join(f"{k.value.replace('_', ' ')} {v:g}" for k, v in c.cfg.ip_scores.items())
	reason = "No IP protection" if status == IPStatus.NONE else f"{label.capitalize()} scores {sub:g}"
	return _Partial(sub, label, threshold, reason)


def _score_capital_efficiency(c: _Ctx) -> _Partial:
	band = c.sector.burn_multiple
	threshold = f"burn multiple {_band_text(band)}, lower is better"
	if c.d.net_burn <= 0:
		return _Partial(1.0, "Not burning", threshold, "Not burning cash")
	multiple = c.d.burn_multiple
	if math.isinf(multiple):
		return _Partial(0.0, "No new revenue", threshold, "Burning cash with no revenue added over the year")
	sub = band.score(multiple)
	return _Partial(sub, f"{multiple:.2f}", threshold, f"Burns {multiple:.2f} for each 1 of revenue added over the year")


SCORERS: dict[Component, Callable[[_Ctx], _Partial]] = {
	Component.GROSS_MARGIN: _score_gross_margin,
	Component.RUNWAY: _score_runway,
	Component.TRACTION: _score_traction,
	Component.IP_MOAT: _score_ip_moat,
	Component.CAPITAL_EFFICIENCY: _score_capital_efficiency,
}


def _score_component(component: Component, c: _Ctx, weight: float, total_weight: float) -> tuple[ComponentScore, float]:
	"""weight is this component's weight, total_weight the sum of all weights. A component with a missing input
	scores 0 points of its max_points: the low end of the score range. The high end gives it every point."""
	max_points = weight / total_weight * 100 if total_weight else 0.0
	gaps = _missing_inputs(component, c.missing)
	if gaps:
		reason = f"Missing input: {', '.join(gaps)}. Counts 0 in the low end of the score range and full points in the high end"
		return ComponentScore(component, "Missing", "", 0.0, 0.0, round(max_points, 2), reason), 0.0
	part = SCORERS[component](c)
	points = max_points * part.subscore
	score = ComponentScore(
		component=component,
		raw_value=part.raw_value,
		threshold=part.threshold,
		subscore=round(part.subscore, 4),
		points=round(points, 2),
		max_points=round(max_points, 2),
		reason=part.reason,
	)
	return score, points


# ---------- red-flag rules ----------


@dataclass(frozen=True)
class FlagRule:
	id: str
	severity: Severity
	label: str  # formatted with t=FlagThresholds
	check: Callable[[_Ctx], str | None]


def _runway_critical(c: _Ctx) -> str | None:
	runway, limit = c.d.runway_months, c.cfg.flag_thresholds.runway_critical_months
	if runway is not None and runway < limit:
		return f"Runway is {runway:.1f} months, under {limit:g}."
	return None


def _negative_unit_economics(c: _Ctx) -> str | None:
	s, min_ratio = c.s, c.cfg.flag_thresholds.min_ltv_to_cac
	# Skip only true pre-revenue (0). A blank revenue still gets checked.
	if s.monthly_revenue != 0 and s.gross_margin is not None and s.gross_margin <= 0:
		return f"Gross margin is {s.gross_margin:g}%, so each sale loses money."
	ratio = ltv_to_cac(s)
	if s.commercial_stage == Stage.SERIES_A and ratio is not None and ratio < min_ratio:
		return f"LTV/CAC is {ratio:.2f}, under {min_ratio:g}."
	return None


def _strong_unit_economics(c: _Ctx) -> str | None:
	ratio, target = ltv_to_cac(c.s), c.cfg.ltv_to_cac.target
	if c.s.commercial_stage == Stage.SEED and ratio is not None and ratio >= target:
		return f"LTV/CAC is {ratio:.2f}, at or above the target of {target:g}. Shown only, not scored at Seed."
	return None


def _high_capex_unproven(c: _Ctx) -> str | None:
	s = c.s
	if s.capex_next_12m is None or s.cash_on_hand is None or s.commercial_stage is None:
		return None
	if s.commercial_stage == Stage.SEED and s.capex_next_12m > s.cash_on_hand:
		return f"Needs {fmt_num(s.capex_next_12m)} capex in 12 months against {fmt_num(s.cash_on_hand)} cash, at Seed stage."
	return None


def _runway_warning(c: _Ctx) -> str | None:
	t, runway = c.cfg.flag_thresholds, c.d.runway_months
	if runway is not None and t.runway_critical_months <= runway < t.runway_warning_months:
		return f"Runway is {runway:.1f} months, under {t.runway_warning_months:g}."
	return None


def _high_burn(c: _Ctx) -> str | None:
	t, net_burn, multiple, rev = c.cfg.flag_thresholds, c.d.net_burn, c.d.burn_multiple, c.s.monthly_revenue
	if net_burn is None or net_burn <= 0:
		return None
	if multiple is not None and multiple > t.high_burn_multiple:
		if math.isinf(multiple):
			return f"Burning {fmt_num(net_burn)}/month with no new revenue."
		return f"Burn multiple is {multiple:.2f}, over {t.high_burn_multiple:g}."
	if rev is not None and net_burn > t.high_burn_revenue_multiple * rev:
		return f"Net burn of {fmt_num(net_burn)}/month is over {t.high_burn_revenue_multiple:g} times monthly revenue."
	return None


def _low_gross_margin(c: _Ctx) -> str | None:
	s, floor = c.s, c.sector.gross_margin_pct.floor
	if s.monthly_revenue != 0 and s.gross_margin is not None and s.gross_margin < floor:
		return f"Gross margin of {s.gross_margin:g}% is below the sector floor of {floor:g}%."
	return None


def _no_ip_moat(c: _Ctx) -> str | None:
	# Skip when IP carries no weight (SaaS, Food by default), since it cannot affect the score.
	if c.weights[Component.IP_MOAT] > 0 and c.s.ip_status == IPStatus.NONE:
		return "No patents and no proprietary technology."
	return None


def _stalled_growth(c: _Ctx) -> str | None:
	s = c.s
	if s.monthly_revenue and s.revenue_growth_mom is not None and s.revenue_growth_mom <= 0:
		return f"Revenue growth is {s.revenue_growth_mom:g}% MoM."
	return None


def _needs_data(c: _Ctx) -> str | None:
	if not c.missing:
		return None
	message = f"Ask the startup for: {', '.join(c.missing)}."
	if any(f in SERIES_A_FIELDS for f in c.missing):
		message += " Series A needs CAC and LTV, so LTV/CAC scores 0."
	if c.scored_share < 1:
		message += f" Only {c.scored_share:.0%} of the weight could be scored, so the score is a range until then."
	return message


FLAG_RULES: tuple[FlagRule, ...] = (
	FlagRule("runway_critical", Severity.CRITICAL, "Runway < {t.runway_critical_months:g} Months", _runway_critical),
	FlagRule("negative_unit_economics", Severity.CRITICAL, "Negative Unit Economics", _negative_unit_economics),
	FlagRule("high_capex_unproven", Severity.CRITICAL, "High Capex / Unproven Scale", _high_capex_unproven),
	FlagRule("runway_warning", Severity.WARNING, "Runway Under {t.runway_warning_months:g} Months", _runway_warning),
	FlagRule("high_burn", Severity.WARNING, "High Burn", _high_burn),
	FlagRule("low_gross_margin", Severity.WARNING, "Low Gross Margin", _low_gross_margin),
	FlagRule("no_ip_moat", Severity.WARNING, "No IP Moat", _no_ip_moat),
	FlagRule("stalled_growth", Severity.WARNING, "Stalled Growth", _stalled_growth),
	FlagRule("needs_data", Severity.WARNING, "Needs Data", _needs_data),
	FlagRule("strong_unit_economics", Severity.POSITIVE, "Strong Unit Economics", _strong_unit_economics),
)


def evaluate_flags(c: _Ctx) -> tuple[Flag, ...]:
	flags = []
	for rule in FLAG_RULES:
		message = rule.check(c)
		if message is not None:
			label = rule.label.format(t=c.cfg.flag_thresholds)
			flags.append(Flag(id=rule.id, label=label, severity=rule.severity, message=message))
	return tuple(flags)


# ---------- knockout cap ----------


def apply_cap(raw_total: float, flags: tuple[Flag, ...], caps: tuple[KnockoutCap, ...]) -> tuple[float, str | None]:
	critical = [f for f in flags if f.severity == Severity.CRITICAL]
	limits = [c.cap for c in caps if len(critical) >= c.min_critical_flags]
	if not limits or raw_total <= min(limits):
		return raw_total, None
	cap = min(limits)
	causes = ", ".join(f.label for f in critical)
	return cap, f"Capped from {raw_total:g} to {cap:g}: {causes}"


# ---------- entry point ----------


def resolve_weights(base: Mapping[Component, float], overrides: Mapping[str, float] | None) -> dict[Component, float]:
	weights = dict(base)
	for key, value in (overrides or {}).items():
		weights[Component(key)] = float(value)
	# validate_weights(weights)
	return weights


def score_startup(
	startup: StartupInput,
	config: ScoringConfig | None = None,
	weights: Mapping[str, float] | None = None,
) -> ScoreResult:
	"""Score one startup. `weights` overrides some or all of the sector's default weights for this call only.

	No value is guessed for a missing input. Its component counts 0 in capped_total, the low end used for ranking,
	and full points in score_high, the high end. score_high is None when nothing is missing.
	"""
	cfg = config or load_config()
	sector = cfg.sectors[startup.sector]
	effective = resolve_weights(sector.weights, weights)
	missing = find_missing(startup)
	scored = {comp: w for comp, w in effective.items() if not _missing_inputs(comp, missing)}
	total_weight, scored_weight = sum(effective.values()), sum(scored.values())

	ctx = _Ctx(
		s=startup,
		d=derive(startup),
		sector=sector,
		cfg=cfg,
		missing=missing,
		weights=effective,
		scored_share=scored_weight / total_weight if total_weight else 0.0,
	)

	components: list[ComponentScore] = []
	raw = 0.0
	for component in Component:
		score, points = _score_component(component, ctx, effective[component], total_weight)
		components.append(score)
		raw += points
	raw_total = round(raw, 1)

	flags = evaluate_flags(ctx)
	capped_total, cap_reason = apply_cap(raw_total, flags, cfg.knockout_caps)
	unknown = (total_weight - scored_weight) / total_weight * 100 if total_weight else 0.0
	score_high = apply_cap(round(raw + unknown, 1), flags, cfg.knockout_caps)[0] if unknown else None

	return ScoreResult(
		startup_name=startup.name,
		sector=startup.sector,
		config_version=cfg.version,
		weights=effective,
		derived=ctx.d,
		components=tuple(components),
		flags=flags,
		missing_fields=ctx.missing,
		raw_total=raw_total,
		capped_total=capped_total,
		cap_reason=cap_reason,
		score_high=score_high,
	)
