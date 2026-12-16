"""Startup Deal & Runway Radar. Run from the project folder with: streamlit run streamlit_app.py"""

from __future__ import annotations

import html
from dataclasses import fields, replace
from datetime import date
from enum import Enum
from pathlib import Path

import altair as alt
import numpy as np
import pandas as pd
import streamlit as st

from app import db
from app.simulator import cash_out_month, flows, paths, runway_month, simulate
from scoring import (
	IPStatus,
	ScoreResult,
	Sector,
	Severity,
	Stage,
	StartupInput,
	input_errors,
	load_config,
	load_startups_csv,
	score_startup,
)
from scoring.engine import fmt_num

SEED_DIR = Path(__file__).parent / "data" / "seed"
SECTOR_NAMES = {
	Sector.B2B_SAAS: "B2B SaaS",
	Sector.EV_CLEANTECH: "EV and clean-tech",
	Sector.DEEPTECH_HARDWARE: "Deep-tech and hardware",
	Sector.CONSUMER_FOOD: "Consumer and food",
}
SEVERITY_BOX = {Severity.CRITICAL: st.error, Severity.WARNING: st.warning, Severity.INFO: st.info, Severity.POSITIVE: st.success}
MONEY_FIELDS = {"cash_on_hand", "monthly_revenue", "monthly_opex", "capex_next_12m", "cac", "ltv"}
PERCENT_FIELDS = {"revenue_growth_mom", "revenue_growth_yoy", "gross_margin"}
LABELS = {
	"ip_moat": "IP moat",
	"revenue_growth_mom": "Revenue growth MoM",
	"revenue_growth_yoy": "Revenue growth YoY",
	"capex_next_12m": "Capex in the next 12 months",
	"cac": "CAC",
	"ltv": "LTV",
	"series_a": "Series A",
}
SUMMARY_COLUMNS = ["Startup", "Sector", "Score", "Up to", "Before cap", "Critical flags", "Flags", "As of"]
OUTLOOK_COLUMNS = ["Startup", "Cash runs out in month", "Status"]
CRUNCH = "Cash crunch"
GAUGE_COLORS = {CRUNCH: "#ef4444", "Caution": "#f97316", "Safe": "#22c55e"}
CRUNCH_ROW_STYLE = "background-color: rgba(239, 68, 68, 0.22); color: #f87171"
RING_MASK = "radial-gradient(farthest-side, transparent calc(100% - 12px), #000 calc(100% - 12px))"


def label(value) -> str:
	text = value.value if isinstance(value, Enum) else str(value)
	return LABELS.get(text, text.replace("_", " ").capitalize())


@st.cache_resource
def get_conn():
	conn = db.connect()
	if not db.load_startups(conn):
		for path in sorted(p for p in SEED_DIR.glob("*.csv") if p.is_file()):
			db.save_startups(conn, load_startups_csv(path))
	return conn


@st.cache_data
def load_portfolio() -> tuple[list[StartupInput], dict[str, ScoreResult], str]:
	conn = get_conn()
	startups = db.load_startups(conn)
	results = {s.name: score_startup(s) for s in startups}
	db.log_scores(conn, startups, results)
	report = db.report_markdown(startups, results)
	db.write_report(report)
	return startups, results, report


def reload(notice: tuple[tuple[dict, dict], list[str]] | None = None) -> None:
	if notice:
		st.session_state.notice = notice
	load_portfolio.clear()
	st.rerun()


def store_csv_files(sources: list[tuple[str, object]]) -> None:
	startups, errors = [], []
	for name, source in sources:
		try:
			startups += load_startups_csv(source)
		except (ValueError, OSError) as exc:
			errors.append(f"{name} was not loaded. {exc}")
	reload((db.save_startups(conn, startups), errors))


def critical_count(result: ScoreResult) -> int:
	return sum(f.severity == Severity.CRITICAL for f in result.flags)


def summary_table(startups: list[StartupInput]) -> pd.DataFrame:
	rows = [
		{
			"Startup": s.name,
			"Sector": SECTOR_NAMES[s.sector],
			"Score": round(results[s.name].capped_total, 1),
			"Up to": results[s.name].score_high,
			"Before cap": round(results[s.name].raw_total, 1),
			"Critical flags": critical_count(results[s.name]),
			"Flags": ", ".join(f.label for f in results[s.name].flags),
			"As of": s.as_of,
		}
		for s in startups
	]
	return pd.DataFrame(rows, columns=SUMMARY_COLUMNS).sort_values("Score", ascending=False)


def input_text(startup: StartupInput, field: str) -> str:
	value = getattr(startup, field)
	if value is None or value == "":
		return "Not provided"
	if field in MONEY_FIELDS:
		return fmt_num(value)
	if field in PERCENT_FIELDS:
		return f"{value:g}%"
	if isinstance(value, Enum):
		return label(value)
	return str(value)


def score_text(result: ScoreResult) -> str:
	if result.score_high is None:
		return f"{result.capped_total:.1f}"
	return f"{result.capped_total:.1f} to {result.score_high:.1f}"


def show_breakdown(name: str, result: ScoreResult) -> None:
	needs_data = next((f for f in result.flags if f.id == "needs_data"), None)
	if needs_data:
		st.warning(needs_data.message, title="Needs data", icon=":material/assignment_late:")
	left, middle, right = st.columns(3)
	left.metric("Score", score_text(result), border=True)
	middle.metric("Before cap", f"{result.raw_total:.1f}", border=True)
	right.metric("Critical flags", critical_count(result), border=True)
	if result.cap_reason:
		st.error(result.cap_reason)
	st.dataframe(
		pd.DataFrame(
			{
				"Component": label(c.component),
				"Value": c.raw_value,
				"Sector floor and target": c.threshold,
				"Points": round(c.points, 1),
				"Out of": round(c.max_points, 1),
				"Reason": c.reason,
			}
			for c in result.components
		),
		hide_index=True,
		alt=f"Points {name} earns on each score component, with the reason for each",
	)
	for flag in result.flags:
		if flag is not needs_data:
			SEVERITY_BOX[flag.severity](f"{flag.label}. {flag.message}")
	if not result.flags:
		st.success("No red flags.")


def comparison_table(picked: list[str]) -> pd.DataFrame:
	columns = {}
	for name in picked:
		s, r = by_name[name], results[name]
		column = {
			"Sector": SECTOR_NAMES[s.sector],
			"Score": score_text(r),
			"Before cap": f"{r.raw_total:.1f}",
			"Cap reason": r.cap_reason or "Not capped",
		}
		column.update({f"{label(c.component)} points": f"{c.points:.1f} of {c.max_points:.1f}" for c in r.components})
		column["Flags"] = ", ".join(f.label for f in r.flags) or "None"
		column.update({label(f.name): input_text(s, f.name) for f in fields(StartupInput) if f.name not in ("name", "sector")})
		columns[name] = column
	return pd.DataFrame(columns)


def runway_status(month: int | None, horizon: int, threshold: int) -> str:
	if month is None:
		return f"Lasts past month {horizon}"
	return CRUNCH if month <= threshold else "Runs out later"


def gauge_state(month: int | None, horizon: int, threshold: int) -> str:
	if month is not None and month <= threshold:
		return CRUNCH
	return "Safe" if month is None or month >= 0.75 * horizon else "Caution"


def runway_gauge(name: str, month: int | None, horizon: int, threshold: int) -> str:
	state = gauge_state(month, horizon, threshold)
	color = GAUGE_COLORS[state]
	share = 1.0 if month is None else min(1.0, month / horizon)
	number = f"{horizon}+" if month is None else str(month)
	note = f"Cash lasts past month {horizon}." if month is None else f"Cash runs out in month {month} of {horizon}."
	return f"""
<div style="border:1px solid {color}59;border-radius:16px;padding:20px 22px;text-align:center;
background:{color}10;font-family:sans-serif">
  <div style="display:inline-flex;align-items:center;gap:8px;padding:5px 14px;border-radius:999px;
  background:{color}29;color:{color};font-size:13px;font-weight:600;letter-spacing:0.04em">
    <span style="width:8px;height:8px;border-radius:50%;background:{color}"></span>{state}
  </div>
  <div style="margin-top:10px;font-size:17px;font-weight:600">{html.escape(name)}</div>
  <div style="position:relative;width:160px;height:160px;margin:14px auto">
    <div style="position:absolute;inset:0;border-radius:50%;
    background:conic-gradient({color} {share * 360:.0f}deg, rgba(148,163,184,0.18) 0);
    -webkit-mask:{RING_MASK};mask:{RING_MASK}"></div>
    <div style="position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center">
      <span style="font-size:52px;font-weight:700;line-height:1;color:{color}">{number}</span>
      <span style="font-size:15px;color:#94a3b8;margin-top:4px">months</span>
    </div>
  </div>
  <div style="color:#94a3b8;font-size:14px">{note}</div>
  <div style="display:flex;justify-content:space-between;margin-top:14px;color:#94a3b8;font-size:12px">
    <span>Danger</span><span>Caution</span><span>Safe</span>
  </div>
  <div style="height:8px;border-radius:4px;background:rgba(148,163,184,0.25);margin-top:6px">
    <div style="width:{share * 100:.0f}%;height:8px;border-radius:4px;background:{color}"></div>
  </div>
</div>"""


def cash_chart(cash: pd.DataFrame, horizon: int, picked: str | None = None, stored: np.ndarray | None = None) -> alt.Chart:
	"""Line per startup. A picked startup is drawn thick with the Y axis fitted to it. stored is its cash on stored
	values: drawn dashed, with the gap to the slider line shaded, so small slider changes stay visible."""
	long = cash.reset_index().melt("month", var_name="Startup", value_name="Cash").dropna()
	focus = picked if picked in cash.columns else None
	top = float(cash[focus].max() if focus else long["Cash"].max()) if len(long) else 1.0
	end = horizon
	if focus and stored is not None:
		top = max(top, float(np.nanmax(stored)))
		# Fit the X axis to the longer of the two paths, so a short runway fills the chart.
		end = min(horizon, max(cash[focus].last_valid_index(), int(np.flatnonzero(~np.isnan(stored))[-1])) + 1)
	x = alt.X("month:Q", title="Month", scale=alt.Scale(domain=[0, end], clamp=True, nice=False), axis=alt.Axis(tickMinStep=1))
	y_scale = alt.Scale(domain=[0, top * 1.05])
	color = alt.Color("Startup:N")
	is_picked = alt.datum.Startup == focus
	lines = (
		alt.Chart(long)
		.mark_line(clip=True)
		.encode(
			x=x,
			y=alt.Y("Cash:Q", title="Cash", scale=y_scale, axis=alt.Axis(format=",.0f")),
			color=color,
			strokeWidth=alt.condition(is_picked, alt.value(4), alt.value(2)) if focus else alt.value(2),
			opacity=alt.condition(is_picked, alt.value(1), alt.value(0.25)) if focus else alt.value(1),
			tooltip=["Startup", "month", alt.Tooltip("Cash:Q", format=",.0f")],
		)
	)
	if not focus or stored is None:
		return lines.properties(height=380)
	gap = pd.DataFrame(
		{"month": cash.index, "Startup": focus, "With sliders": cash[focus].fillna(0.0), "Stored values": np.nan_to_num(stored)}
	).iloc[: end + 1]
	gap["Difference"] = gap["With sliders"] - gap["Stored values"]
	tooltip = ["month"] + [alt.Tooltip(f"{c}:Q", format=",.0f") for c in ("Stored values", "With sliders", "Difference")]
	band = (
		alt.Chart(gap)
		.mark_area(opacity=0.25, clip=True)
		.encode(x=x, y=alt.Y("With sliders:Q", scale=y_scale), y2="Stored values:Q", color=color, tooltip=tooltip)
	)
	dashed = (
		alt.Chart(gap)
		.mark_line(strokeDash=[6, 4], strokeWidth=2, clip=True)
		.encode(x=x, y=alt.Y("Stored values:Q", scale=y_scale), color=color, tooltip=tooltip)
		.transform_filter(alt.datum.month <= int(np.flatnonzero(~np.isnan(stored))[-1]))
	)
	return (band + lines + dashed).properties(height=380)


def profit_chart(stored: StartupInput, adjusted: StartupInput, months: int) -> alt.LayerChart:
	"""Gross profit and opex each month, on stored values (dashed) and with the sliders (solid).

	The shaded gap between the two solid lines is the monthly net burn. Where gross profit passes opex, the startup
	makes money.
	"""
	frames = []
	for scenario, s in (("Stored values", stored), ("With sliders", adjusted)):
		gross_profit, opex = flows(s, months)
		frames.append(
			pd.DataFrame({"month": np.arange(1, months + 1), "Scenario": scenario, "Gross profit": gross_profit, "Opex": opex})
		)
	wide = pd.concat(frames)
	long = wide.melt(["month", "Scenario"], var_name="Line", value_name="Amount")
	x = alt.X("month:Q", title="Month", scale=alt.Scale(nice=False), axis=alt.Axis(tickMinStep=1))
	gap = (
		alt.Chart(wide[wide["Scenario"] == "With sliders"])
		.mark_area(opacity=0.15, color="#ef4444")
		.encode(x=x, y=alt.Y("Opex:Q"), y2="Gross profit:Q")
	)
	lines = (
		alt.Chart(long)
		.mark_line()
		.encode(
			x=x,
			y=alt.Y("Amount:Q", title=f"Per month, {adjusted.name}", axis=alt.Axis(format=",.0f")),
			color=alt.Color("Line:N", scale=alt.Scale(domain=["Gross profit", "Opex"], range=["#22c55e", "#ef4444"])),
			strokeDash=alt.StrokeDash(
				"Scenario:N", scale=alt.Scale(domain=["Stored values", "With sliders"], range=[[6, 4], [1, 0]])
			),
			tooltip=["Line", "Scenario", "month", alt.Tooltip("Amount:Q", format=",.0f")],
		)
	)
	return (gap + lines).properties(height=260)


def runway_text(month: int | None, horizon: int) -> str:
	return f"past month {horizon}" if month is None else f"{month} months"


def slider_effect(stored: StartupInput, field: str, value: float, horizon: int, base: int | None) -> str:
	"""How this one slider, moved alone from the stored value, changes the runway."""
	changed = replace(stored, **{field: value})
	if all(np.array_equal(a, b) for a, b in zip(flows(changed, horizon), flows(stored, horizon))):
		if field in ("revenue_growth_mom", "gross_margin") and not stored.monthly_revenue:
			return "No effect while revenue is 0."
		return "At the stored value."
	month = runway_month(changed, horizon)
	if month == base:
		return f"On its own: runway stays {runway_text(base, horizon)}."
	return f"On its own: runway {runway_text(base, horizon)}, now {runway_text(month, horizon)}."


st.set_page_config(page_title="Startup Deal & Runway Radar", layout="wide")
conn = get_conn()
startups, results, report = load_portfolio()
by_name = {s.name: s for s in startups}

st.title("Startup Deal & Runway Radar")
with st.container(horizontal=True, vertical_alignment="center"):
	st.caption(f"{len(startups)} startups stored. Scores use config version {load_config().version}.")
	st.download_button(
		"Download scores as Markdown",
		report,
		file_name="scores.md",
		mime="text/markdown",
		icon=":material/download:",
		on_click="ignore",
	)
intake_tab, scores_tab, compare_tab, runway_tab = st.tabs(
	["Intake", "Scores", "Search and compare", "Runway simulator"], on_change="rerun"
)

if intake_tab.open:
	with intake_tab:
		if notice := st.session_state.pop("notice", None):
			(counts, changed), errors = notice
			st.success("Saved. " + ", ".join(f"{count} {kind}" for kind, count in counts.items()) + ".")
			for name, fields_changed in changed.items():
				st.caption(f"{name}: " + (", ".join(map(label, fields_changed)) + " changed." if fields_changed else "no field changed."))
			for error in errors:
				st.error(error)

		st.subheader("Load CSV files")
		st.caption(
			"Column names match the scoring inputs. A blank cell means the value was not provided. "
			"When a startup name appears again, the row with the later as_of date (YYYY-MM-DD) replaces the older one."
		)
		upload_col, folder_col = st.columns(2)
		with upload_col:
			uploads = st.file_uploader("Upload CSV files", type="csv", accept_multiple_files=True)
			if st.button("Load uploaded files", icon=":material/upload:", disabled=not uploads):
				store_csv_files([(f.name, f) for f in uploads])
		with folder_col:
			folder = st.text_input("Or read every CSV file in a folder", placeholder=r"C:\path\to\folder")
			if st.button("Load folder", icon=":material/folder_open:", disabled=not folder.strip()):
				path = Path(folder.strip().strip('"'))
				if not path.is_dir():
					st.error(f"{path} is not a folder.")
				elif csv_paths := sorted(p for p in path.glob("*.csv") if p.is_file()):
					store_csv_files([(p.name, p) for p in csv_paths])
				else:
					st.warning(f"{path} has no CSV files.")

		st.subheader("Add one startup")
		with st.form("add_startup", clear_on_submit=True):
			c1, c2, c3 = st.columns(3)
			name = c1.text_input("Name")
			sector = c2.selectbox(
				"Sector",
				list(Sector),
				index=None,
				format_func=SECTOR_NAMES.__getitem__,
				help="Required for a new startup. Leave blank to keep a stored startup's sector.",
			)
			as_of = c3.date_input("As of", value=date.today(), min_value=date(2000, 1, 1), max_value=date.today())
			description = st.text_input("Description")
			c1, c2, c3 = st.columns(3)
			cash_on_hand = c1.number_input("Cash on hand", min_value=0.0, value=None)
			monthly_revenue = c2.number_input("Monthly revenue", min_value=0.0, value=None, help="Enter 0 for a pre-revenue startup.")
			monthly_opex = c3.number_input("Monthly opex", min_value=0.0, value=None)
			gross_margin = c1.number_input("Gross margin, %", min_value=-100.0, max_value=100.0, value=None)
			growth_mom = c2.number_input("Revenue growth MoM, %", min_value=-100.0, max_value=1000.0, value=None)
			growth_yoy = c3.number_input("Revenue growth YoY, %", min_value=-100.0, max_value=10000.0, value=None)
			ip_status = c1.selectbox("IP status", list(IPStatus), index=None, format_func=label)
			stage = c2.selectbox("Commercial stage", list(Stage), index=None, format_func=label)
			capex = c3.number_input("Capex in the next 12 months", min_value=0.0, value=None)
			cac = c1.number_input("CAC", min_value=0.0, value=None, help="Used for Series A. Optional for Seed.")
			ltv = c2.number_input("LTV", min_value=0.0, value=None, help="Used for Series A. Optional for Seed.")
			if st.form_submit_button("Add startup", icon=":material/add:"):
				stored = by_name.get(name.strip())
				new = StartupInput(
					name=name.strip(),
					sector=sector or (stored.sector if stored else Sector.B2B_SAAS),
					cash_on_hand=cash_on_hand,
					monthly_revenue=monthly_revenue,
					revenue_growth_mom=growth_mom,
					revenue_growth_yoy=growth_yoy,
					gross_margin=gross_margin,
					monthly_opex=monthly_opex,
					ip_status=ip_status,
					capex_next_12m=capex,
					commercial_stage=stage,
					cac=cac,
					ltv=ltv,
					description=description.strip(),
					as_of=as_of,
				)
				if errors := input_errors(new) + ([] if sector or stored else ["pick a sector"]):
					st.error("Not added: " + "; ".join(errors) + ".")
				else:
					reload((db.save_startups(conn, [new]), []))

if scores_tab.open:
	with scores_tab:
		if not startups:
			st.info("No startups yet. Load a CSV file on the Intake tab.")
		else:
			table = summary_table(startups)
			st.dataframe(table, hide_index=True, alt="Every stored startup ranked by score, with its red flags")
			chosen = st.selectbox("Score breakdown for", table["Startup"])
			show_breakdown(chosen, results[chosen])
			if st.button(f"Delete {chosen}", icon=":material/delete:"):
				db.delete_startup(conn, chosen)
				reload()

if compare_tab.open:
	with compare_tab:
		flag_sets = {name: {f.label for f in r.flags} for name, r in results.items()}
		c1, c2, c3, c4 = st.columns(4)
		query = c1.text_input("Search name or description").strip().lower()
		sectors = c2.multiselect("Sector", list(Sector), format_func=SECTOR_NAMES.__getitem__)
		min_score = c3.slider("Minimum score", 0, 100, 0)
		required = set(c4.multiselect("Has flag", sorted(set().union(*flag_sets.values()))))
		matches = [
			s
			for s in startups
			if (query in s.name.lower() or query in s.description.lower())
			and (not sectors or s.sector in sectors)
			and results[s.name].capped_total >= min_score
			and required <= flag_sets[s.name]
		]
		st.dataframe(summary_table(matches), hide_index=True, alt="Startups that match the search and filters")

		kept = set(st.session_state.get("compare_picks", [])) - {s.name for s in matches}
		options = [s.name for s in startups if s in matches or s.name in kept]
		picked = st.multiselect("Compare 2 or 3 startups", options, max_selections=3, key="compare_picks")
		if len(picked) < 2:
			st.caption("Pick at least 2 startups to compare.")
		else:
			points = pd.DataFrame({name: {label(c.component): c.points for c in results[name].components} for name in picked})
			names = ", ".join(picked)
			st.bar_chart(points, stack=False, y_label="Points", alt=f"Points per score component for {names}")
			st.dataframe(comparison_table(picked), alt=f"Scores, flags and inputs of {names} side by side")

def money_slider(col, label_text: str, value: float, at_least: float, key: str) -> float:
	top = max(3 * value, at_least, 1_000_000.0)
	return col.slider(label_text, 0.0, top, value, top / 300, format="%,.0f", key=key)


@st.fragment
def runway_section() -> None:
	"""Slider changes rerun only this tab, not the scoring and the other tabs."""
	st.caption(
		"Projects each startup's cash month by month from its own inputs. "
		"Every month uses the same net burn formula as the score."
	)
	c1, c2, c3 = st.columns(3)
	adjusted = c1.selectbox("Startup name", list(by_name), index=None, placeholder="None, use stored values")
	horizon = c2.slider("Horizon, months", 6, 36, 24)
	threshold = c3.slider("Cash crunch within, months", 3, 12, 6)

	overrides = {}
	if adjusted:
		s = by_name[adjusted]
		opex = float(s.monthly_opex or 0)
		columns = c1, c2, c3, c4 = st.columns(4)
		overrides[adjusted] = {
			"monthly_revenue": money_slider(c1, "Monthly revenue", float(s.monthly_revenue or 0), 2 * opex, f"revenue_{adjusted}"),
			"revenue_growth_mom": c2.slider(
				"Monthly revenue growth, %", -20.0, 50.0, float(s.revenue_growth_mom or 0), 0.5, key=f"growth_{adjusted}"
			),
			"gross_margin": c3.slider(
				"Gross margin, %",
				-50.0,
				100.0,
				float(s.gross_margin if s.gross_margin is not None else load_config().sectors[s.sector].gross_margin_pct.target),
				1.0,
				key=f"margin_{adjusted}",
				help="Starts at the sector target when no margin is stored.",
			),
			"monthly_opex": money_slider(c4, "Monthly operating spend", opex, 0.0, f"opex_{adjusted}"),
		}
		if paths(s, horizon) is not None:
			base = runway_month(s, horizon)
			for col, (field, value) in zip(columns, overrides[adjusted].items()):
				col.caption(slider_effect(s, field, value, horizon, base))

	cash, left_out = simulate(startups, horizon, overrides)
	months = {name: cash_out_month(cash[name]) for name in cash.columns}
	crunch = sorted((m, n) for n, m in months.items() if m is not None and m <= threshold)

	if adjusted in left_out:
		st.info(f"{adjusted} is not simulated because cash, opex, revenue or gross margin is missing.")
	elif adjusted:
		st.columns(3)[0].html(runway_gauge(adjusted, months[adjusted], horizon, threshold))
	elif crunch:
		st.subheader(f"{len(crunch)} startups run out of cash within {threshold} months")
		gauge_cols = st.columns(3)
		for i, (month, name) in enumerate(crunch):
			with gauge_cols[i % 3]:
				st.html(runway_gauge(name, month, horizon, threshold))
	else:
		st.success(f"No startup runs out of cash within {threshold} months.")

	before = paths(by_name[adjusted], horizon) if adjusted and adjusted not in left_out else None
	st.altair_chart(
		cash_chart(cash, horizon, adjusted, before[0] if before else None),
		alt=f"Cash left each month for every startup over {horizon} months"
		+ (
			f". {adjusted} is highlighted: dashed on stored values, solid with the sliders, the gap shaded"
			if adjusted and before
			else ""
		),
	)
	if adjusted and before:
		st.altair_chart(
			profit_chart(by_name[adjusted], replace(by_name[adjusted], **overrides[adjusted]), horizon),
			alt=f"Gross profit and opex each month for {adjusted}, dashed on stored values and solid with the sliders. "
			"The shaded gap is the monthly net burn",
		)
		st.caption(
			"Green is gross profit (revenue x margin), red is opex. The shaded gap is the cash burned each month: "
			"the bigger it is, the faster the cash line above falls. Revenue and margin lift the green line, growth tilts "
			"it upward, and opex moves the red line. Where green crosses red, the startup stops burning cash."
		)
	outlook = pd.DataFrame(
		[
			{
				"Startup": n,
				"Cash runs out in month": f"Past month {horizon}" if m is None else str(m),
				"Status": runway_status(m, horizon, threshold),
			}
			for n, m in months.items()
		],
		columns=OUTLOOK_COLUMNS,
	)
	st.dataframe(
		outlook.style.apply(lambda row: [CRUNCH_ROW_STYLE if row["Status"] == CRUNCH else ""] * len(row), axis=1),
		hide_index=True,
		alt=f"Month each startup runs out of cash. Rows marked {CRUNCH} run out within {threshold} months",
	)
	if left_out:
		st.caption("Left out because cash, opex, revenue or gross margin is missing: " + ", ".join(left_out) + ".")


if runway_tab.open:
	with runway_tab:
		runway_section()
