from __future__ import annotations

import json
import math
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from scoring.models import Component, IPStatus, Sector, Stage

CONFIG_DIR = Path(__file__).parent / "configs"


class ConfigError(ValueError):
	pass


@dataclass(frozen=True)
class Band:
	"""Straight lines through four points: 0 at zero, floor_share at floor, target_share at target, 1 at excellent.

	zero sits one band width (target minus floor) past the floor, but never below 0.
	A target below the floor means lower is better.
	"""

	floor: float
	target: float
	excellent: float
	floor_share: float
	target_share: float

	@property
	def zero(self) -> float:
		width = self.target - self.floor
		return max(self.floor - width, 0.0) if width > 0 else self.floor - width

	def score(self, value: float) -> float:
		if math.isnan(value):
			return 0.0
		if self.target == self.floor:
			return 1.0 if value >= self.target else 0.0
		sign = 1.0 if self.target > self.floor else -1.0
		points = [
			(sign * self.zero, 0.0),
			(sign * self.floor, self.floor_share),
			(sign * self.target, self.target_share),
			(sign * self.excellent, 1.0),
		]
		x = sign * value
		for (x0, s0), (x1, s1) in zip(points, points[1:]):
			if x < x1:
				return s0 if x1 == x0 else max(0.0, s0 + (s1 - s0) * (x - x0) / (x1 - x0))
		return 1.0


@dataclass(frozen=True)
class SectorConfig:
	weights: dict[Component, float]
	pre_revenue_weights: dict[Component, float]
	gross_margin_pct: Band
	runway_months: Band
	growth_yoy_pct: Band
	growth_mom_pct: Band
	burn_multiple: Band


@dataclass(frozen=True)
class FlagThresholds:
	runway_critical_months: float
	runway_warning_months: float
	high_burn_multiple: float
	high_burn_revenue_multiple: float
	min_ltv_to_cac: float


@dataclass(frozen=True)
class KnockoutCap:
	min_critical_flags: int
	cap: float


@dataclass(frozen=True)
class ScoringConfig:
	version: str
	sectors: dict[Sector, SectorConfig]
	traction_mix: dict[str, float]
	ltv_to_cac: Band
	ip_scores: dict[IPStatus, float]
	stage_scores: dict[Stage, float]
	flag_thresholds: FlagThresholds
	knockout_caps: tuple[KnockoutCap, ...]


"""def validate_weights(weights: dict[Component, float]) -> None:
	missing = [c.value for c in Component if c not in weights]
	if missing:
		raise ConfigError(f"Weights missing for: {', '.join(missing)}")
	if any(w < 0 for w in weights.values()):
		raise ConfigError("Weights must not be negative")
	if sum(weights.values()) <= 0:
		raise ConfigError("Weights must sum to more than 0")
"""

def _band(raw: dict, curve: dict) -> Band:
	band = Band(
		floor=float(raw["floor"]),
		target=float(raw["target"]),
		excellent=float(raw["excellent"]),
		floor_share=float(curve["floor"]),
		target_share=float(curve["target"]),
	)
	if (band.excellent - band.target) * (band.target - band.floor) < 0:
		raise ConfigError(f"excellent must lie past the target: {raw}")
	return band


def _weights(raw: dict) -> dict[Component, float]:
	return {c: float(raw.get(c.value, 0)) for c in Component}


def parse_config(raw: dict) -> ScoringConfig:
	try:
		curve = raw["band_curve"]
		sectors: dict[Sector, SectorConfig] = {}
		for sector in Sector:
			s = raw["sectors"][sector.value]
			weights = _weights(s["weights"])
			#validate_weights(weights)
			sectors[sector] = SectorConfig(
				weights=weights,
				pre_revenue_weights=_weights(s["pre_revenue_weights"]),
				gross_margin_pct=_band(s["gross_margin_pct"], curve),
				runway_months=_band(s["runway_months"], curve),
				growth_yoy_pct=_band(s["growth_yoy_pct"], curve),
				growth_mom_pct=_band(s["growth_mom_pct"], curve),
				burn_multiple=_band(s["burn_multiple"], curve),
			)
		mix = {k: float(v) for k, v in raw["traction_mix"].items()}
		if set(mix) != {"growth_yoy", "growth_mom", "ltv_to_cac"}:
			raise ConfigError("traction_mix needs growth_yoy, growth_mom and ltv_to_cac")
		if abs(sum(mix.values()) - 1) > 1e-9:
			raise ConfigError("traction_mix shares must sum to 1")
		caps = tuple(
			sorted(
				(KnockoutCap(int(c["min_critical_flags"]), float(c["cap"])) for c in raw["knockout_caps"]),
				key=lambda c: c.min_critical_flags,
			)
		)
		return ScoringConfig(
			version=str(raw["version"]),
			sectors=sectors,
			traction_mix=mix,
			ltv_to_cac=_band(raw["ltv_to_cac"], curve),
			ip_scores={status: float(raw["ip_scores"][status.value]) for status in IPStatus},
			stage_scores={stage: float(raw["stage_scores"][stage.value]) for stage in Stage},
			flag_thresholds=FlagThresholds(**{k: float(v) for k, v in raw["flag_thresholds"].items()}),
			knockout_caps=caps,
		)
	except (KeyError, TypeError) as exc:
		raise ConfigError(f"Invalid scoring config: {exc!r}") from exc


@cache
def load_config(version: str = "v2") -> ScoringConfig:
	path = CONFIG_DIR / f"scoring_{version}.json"
	if not path.exists():
		raise ConfigError(f"No scoring config named {path.name}")
	return parse_config(json.loads(path.read_text(encoding="utf-8")))
