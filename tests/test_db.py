from datetime import date

from app import db
from scoring import Sector, StartupInput

FULL = StartupInput(name="Acme", sector=Sector.B2B_SAAS, cash_on_hand=1_000, monthly_revenue=200, gross_margin=60, as_of=date(2026, 1, 1))


def test_same_name_merges_only_the_filled_fields(tmp_path):
	conn = db.connect(tmp_path / "radar.db")
	db.save_startups(conn, [FULL])
	counts, changed = db.save_startups(conn, [StartupInput(name="Acme", sector=Sector.B2B_SAAS, cash_on_hand=5_000, as_of=date(2026, 2, 1))])
	(stored,) = db.load_startups(conn)
	assert counts["updated"] == 1 and changed == {"Acme": ["cash_on_hand", "as_of"]}
	assert (stored.cash_on_hand, stored.monthly_revenue, stored.gross_margin) == (5_000, 200, 60)


def test_older_row_is_skipped(tmp_path):
	conn = db.connect(tmp_path / "radar.db")
	db.save_startups(conn, [FULL])
	counts, changed = db.save_startups(conn, [StartupInput(name="Acme", sector=Sector.B2B_SAAS, cash_on_hand=1, as_of=date(2025, 1, 1))])
	assert counts["skipped as older"] == 1 and changed == {}
	assert db.load_startups(conn)[0].cash_on_hand == 1_000


def test_report_keeps_each_row_on_one_line():
	assert db._md_row(["a\r\nb", "c|d"]) == "| a b | c\\|d |"
