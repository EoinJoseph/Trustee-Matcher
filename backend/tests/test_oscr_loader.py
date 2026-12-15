"""
Unit tests for oscr_loader.

Two surfaces:

- `load_oscr_csv` — schema mapping. Verifies every OSCR column we
  care about lands in the right shared-schema column, with correct
  type coercion (income/expenditure are numeric).
- `filter_oscr_for_candidate` — the four-step filter (active /
  income cap / geography / name keyword). Behaviour is pinned with
  small inline DataFrames so the tests run offline and fast.

These are guard tests — if OSCR ever changes column names or
filter behaviour drifts, these tests fail loudly before a real
run misses Scottish charities silently.
"""

import re
from io import StringIO

import pandas as pd
from oscr_loader import (
    OSCR_BROAD_SPREAD_VALUES,
    ROBIN_OSCR_LOCATIONS_RE,
    filter_oscr_for_candidate,
    load_oscr_csv,
)

# Toy NAME regex matching the keywords we use in production. Kept tiny
# so the tests don't need to import the full filter_charities regex
# (which would couple the tests).
_TOY_NAME_RE = re.compile(r"\b(?:music|theatre|arts|orchestra|choir)\b", re.IGNORECASE)


def _write_oscr_fixture(tmp_path, rows):
    """Helper: write a tiny OSCR-shaped CSV to disk and return the path."""
    header = (
        "Charity Number,Charity Name,Registered Date,Known As,Charity Status,"
        "Notes,Postcode,Constitutional Form,Previous Constitutional Form 1,"
        "Geographical Spread,Main Operating Location,Purposes,Beneficiaries,"
        "Activities,Objectives,Principal Office/Trustees Address,Website,"
        "Volunteers Involved,Number of Staff,"
        "What the charity is set up to do and how it does this,"
        "Most recent year income,Most recent year expenditure,"
        "Mailing cycle,Year End,Date annual return received, Next year end date,"
        " Donations and legacies income,Charitable activities income,"
        "Other trading activities income,Investments income,Other income,"
        "Raising funds spending,Charitable activities spending,Other spending,"
        "Parent charity name,Parent charity number,"
        "Parent charity country of registration,Designated religious body,"
        "Regulatory Type"
    )
    path = tmp_path / "oscr_fixture.csv"
    csv = StringIO()
    csv.write(header + "\n")
    for r in rows:
        csv.write(",".join(f'"{v}"' for v in r) + "\n")
    path.write_text(csv.getvalue(), encoding="utf-8")
    return path


def _row(*, number, name, status="Active", postcode="", website="",
         income="", expenditure="", main_location="",
         spread="A specific local point, community or neighbourhood"):
    """Build a 39-column OSCR row with sensible defaults — only the
    fields we actually filter on need real values, everything else is
    blank. Order MUST match _write_oscr_fixture's header."""
    return [
        number, name, "01/01/2020", "", status,
        "", postcode, "", "",
        spread, main_location, "", "",
        "", "", "", website,
        "", "", "",
        income, expenditure,
        "", "", "", "",
        "", "", "", "", "", "", "", "",
        "", "", "", "No", "Standard",
    ]


class TestLoadOscrCsv:
    def test_maps_columns_to_shared_schema(self, tmp_path):
        path = _write_oscr_fixture(tmp_path, [
            _row(number="SC012345", name="Edinburgh Music Trust",
                 postcode="EH1 1AA", website="https://example.org",
                 income="50000", expenditure="40000",
                 main_location="City of Edinburgh"),
        ])
        df = load_oscr_csv(path)
        assert list(df.columns) == [
            "registered_charity_number", "charity_name",
            "charity_contact_postcode", "charity_contact_web",
            "latest_income", "latest_expenditure",
            "date_of_registration", "register_source",
            "oscr_main_operating_location",
            "oscr_geographical_spread",
            "oscr_status",
        ]
        assert df.iloc[0]["registered_charity_number"] == "SC012345"
        assert df.iloc[0]["charity_name"] == "Edinburgh Music Trust"
        assert df.iloc[0]["charity_contact_postcode"] == "EH1 1AA"
        assert df.iloc[0]["charity_contact_web"] == "https://example.org"
        assert df.iloc[0]["latest_income"] == 50000
        assert df.iloc[0]["register_source"] == "OSCR"

    def test_income_coerced_to_numeric(self, tmp_path):
        path = _write_oscr_fixture(tmp_path, [
            _row(number="SC1", name="Foo", income="100000"),
            _row(number="SC2", name="Bar", income=""),  # blank → NaN
            _row(number="SC3", name="Baz", income="not a number"),  # garbage → NaN
        ])
        df = load_oscr_csv(path)
        assert df.iloc[0]["latest_income"] == 100000
        assert pd.isna(df.iloc[1]["latest_income"])
        assert pd.isna(df.iloc[2]["latest_income"])


class TestFilterOscrForCandidate:
    def _df(self, rows):
        # Build a normalised DataFrame directly (skip the CSV step).
        return pd.DataFrame([
            {
                "registered_charity_number": r["num"],
                "charity_name": r["name"],
                "charity_contact_postcode": "",
                "charity_contact_web": "",
                "latest_income": r.get("income", 50000),
                "latest_expenditure": 0,
                "date_of_registration": "",
                "register_source": "OSCR",
                "oscr_main_operating_location": r.get("loc", "City of Edinburgh"),
                "oscr_geographical_spread": r.get(
                    "spread", "A specific local point, community or neighbourhood"
                ),
                "oscr_status": r.get("status", "Active"),
            }
            for r in rows
        ])

    def test_drops_non_active_charities(self):
        df = self._df([
            {"num": "SC1", "name": "Edinburgh Music", "status": "Active"},
            {"num": "SC2", "name": "Edinburgh Theatre", "status": "Not Submitted"},
            {"num": "SC3", "name": "Edinburgh Choir", "status": "Not Monitored"},
        ])
        result = filter_oscr_for_candidate(
            df, income_cap=1_000_000, name_keywords_re=_TOY_NAME_RE
        )
        assert list(result["registered_charity_number"]) == ["SC1"]

    def test_drops_charities_over_income_cap(self):
        df = self._df([
            {"num": "SC1", "name": "Music Co", "income": 500_000},
            {"num": "SC2", "name": "Music Big", "income": 2_000_000},
        ])
        result = filter_oscr_for_candidate(
            df, income_cap=1_000_000, name_keywords_re=_TOY_NAME_RE
        )
        assert list(result["registered_charity_number"]) == ["SC1"]

    def test_keeps_nan_income_charities(self):
        # Newly registered charities have no income filed — keep them
        # rather than silently drop, mirroring CCEW behaviour.
        df = self._df([
            {"num": "SC1", "name": "Music Co", "income": float("nan")},
        ])
        result = filter_oscr_for_candidate(
            df, income_cap=1_000_000, name_keywords_re=_TOY_NAME_RE
        )
        assert list(result["registered_charity_number"]) == ["SC1"]

    def test_keeps_edinburgh_charity_with_local_spread(self):
        # Local Edinburgh charity with no broad spread — should still
        # pass via the location filter.
        df = self._df([
            {"num": "SC1", "name": "Edinburgh Music",
             "loc": "City of Edinburgh",
             "spread": "A specific local point, community or neighbourhood"},
        ])
        result = filter_oscr_for_candidate(
            df, income_cap=1_000_000, name_keywords_re=_TOY_NAME_RE
        )
        assert len(result) == 1

    def test_keeps_glasgow_charity_with_uk_wide_spread(self):
        # Glasgow charity that operates across the UK — passes via
        # broad spread even though Glasgow itself is out of brief.
        df = self._df([
            {"num": "SC1", "name": "Music Tours UK",
             "loc": "Glasgow City",
             "spread": "Scotland and other parts of the UK"},
        ])
        result = filter_oscr_for_candidate(
            df, income_cap=1_000_000, name_keywords_re=_TOY_NAME_RE
        )
        assert len(result) == 1

    def test_drops_glasgow_charity_with_local_spread(self):
        # Glasgow-only charity — must NOT pass.
        df = self._df([
            {"num": "SC1", "name": "Glasgow Music",
             "loc": "Glasgow City",
             "spread": "A specific local point, community or neighbourhood"},
        ])
        result = filter_oscr_for_candidate(
            df, income_cap=1_000_000, name_keywords_re=_TOY_NAME_RE
        )
        assert len(result) == 0

    def test_drops_non_arts_charity_in_edinburgh(self):
        # Edinburgh-based but no name keyword match — must NOT pass.
        df = self._df([
            {"num": "SC1", "name": "Edinburgh Animal Shelter"},
        ])
        result = filter_oscr_for_candidate(
            df, income_cap=1_000_000, name_keywords_re=_TOY_NAME_RE
        )
        assert len(result) == 0

    def test_returns_only_shared_schema_columns(self):
        # Result should drop the OSCR-specific helper columns, since
        # downstream code only knows about the shared schema.
        df = self._df([
            {"num": "SC1", "name": "Edinburgh Music"},
        ])
        result = filter_oscr_for_candidate(
            df, income_cap=1_000_000, name_keywords_re=_TOY_NAME_RE
        )
        assert "oscr_main_operating_location" not in result.columns
        assert "oscr_status" not in result.columns
        assert "register_source" in result.columns


class TestRobinOscrLocationsRe:
    def test_matches_edinburgh(self):
        assert ROBIN_OSCR_LOCATIONS_RE.search("City of Edinburgh")
        assert ROBIN_OSCR_LOCATIONS_RE.search("edinburgh")

    def test_does_not_match_other_scottish_cities(self):
        assert not ROBIN_OSCR_LOCATIONS_RE.search("Glasgow City")
        assert not ROBIN_OSCR_LOCATIONS_RE.search("Aberdeenshire")
        assert not ROBIN_OSCR_LOCATIONS_RE.search("Highland")


class TestOscrBroadSpreadValues:
    def test_contains_expected_uk_wide_values(self):
        assert "Operations cover all or most of Scotland" in OSCR_BROAD_SPREAD_VALUES
        assert "Scotland and other parts of the UK" in OSCR_BROAD_SPREAD_VALUES
        assert "UK and overseas" in OSCR_BROAD_SPREAD_VALUES

    def test_excludes_local_only_values(self):
        assert "A specific local point, community or neighbourhood" not in OSCR_BROAD_SPREAD_VALUES
        assert "Wider, but within one local authority area" not in OSCR_BROAD_SPREAD_VALUES
