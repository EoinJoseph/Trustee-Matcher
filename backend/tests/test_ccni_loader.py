"""
Unit tests for ccni_loader.

Three surfaces:

- `_extract_postcode` — pulls UK postcodes out of the free-text
  Public address field. Important because CCNI doesn't have a
  separate postcode column.
- `load_ccni_csv` — schema mapping. Verifies CCNI columns land in
  the right shared-schema columns.
- `filter_ccni_for_candidate` — the four-step filter (active /
  income / geography-via-haystack / name keyword).

Geography for CCNI works differently from CCEW/OSCR (no structured
area-of-operation field), so the haystack approach is pinned tightly.
"""

import re
from io import StringIO

import pandas as pd
from ccni_loader import (
    _extract_postcode,
    filter_ccni_for_candidate,
    load_ccni_csv,
)

# Tiny test regexes — kept local so tests don't couple to filter_charities.
_TOY_NAME_RE = re.compile(r"\b(?:music|theatre|arts|orchestra|choir)\b", re.IGNORECASE)
_TOY_GEO_RE = re.compile(
    r"\b(?:london|surrey|throughout\s+uk|united\s+kingdom)\b", re.IGNORECASE
)


def _write_ccni_fixture(tmp_path, rows):
    """Write a tiny CCNI-shaped CSV. Only the columns we actually read
    are populated — the rest of the 39-column header is included but
    blank, mirroring real CCNI export shape."""
    header = (
        "Reg charity number,Charity name,Date registered,Status,"
        "Date for financial year ending,Total income,Total spending,"
        "Charitable spending,Income generation and governance,"
        "Public address,Website,Email,Telephone,Company number,"
        "What the charity does,Who the charity helps,How the charity works,"
        "Charitable purposes,Other name,Type of governing document,"
        "Financial period start,Financial period end,"
        "Total income. Previous financial period.,Employed staff,"
        "UK and Ireland volunteers,"
        "Income from donations and legacies,Income from charitable activities,"
        "Income from other trading activities,Income from investments,"
        "Income from other,Total income and endowments,"
        "Expenditure on Raising funds,Expenditure on Charitable activities,"
        "Expenditure on Governance,Expenditure on Other,Total expenditure,"
        "Assets and liabilities - Total fixed assets,"
        "Total net assets and liabilities,"
    )
    path = tmp_path / "charitydetails_test.csv"
    csv = StringIO()
    csv.write(header + "\n")
    for r in rows:
        csv.write(",".join(f'"{v}"' for v in r) + "\n")
    path.write_text(csv.getvalue(), encoding="utf-8")
    return path


def _row(*, number, name, status="Received: on time", income="50000",
         expenditure="0", address="", website="",
         what_does="", how_works="", purposes=""):
    """Build a 39-column CCNI row with sensible defaults."""
    return [
        number, name, "01/01/2020", status,
        "31/03/2025", income, expenditure,
        "0", "0",
        address, website, "", "", "",
        what_does, "", how_works,
        purposes, "", "Memorandum",
        "", "", "0", "0", "0",
        "0", "0", "0", "0", "0", income,
        "0", "0", "0", "0", expenditure,
        "0", "0", "",
    ]


class TestExtractPostcode:
    def test_extracts_belfast_postcode(self):
        addr = "Cancer Lifeline, 44 Alliance Avenue, Belfast, BT14 7PJ"
        assert _extract_postcode(addr) == "BT14 7PJ"

    def test_extracts_london_postcode(self):
        addr = "10 Downing Street, London, SW1A 2AA"
        assert _extract_postcode(addr) == "SW1A 2AA"

    def test_handles_lowercase(self):
        # Real-world addresses are sometimes lower-cased.
        assert _extract_postcode("12 Some Street, bt1 1aa") == "BT1 1AA"

    def test_returns_none_for_no_postcode(self):
        assert _extract_postcode("Just some address with no postcode") is None

    def test_returns_none_for_empty(self):
        assert _extract_postcode("") is None
        assert _extract_postcode(None) is None


class TestLoadCcniCsv:
    def test_maps_columns_to_shared_schema(self, tmp_path):
        path = _write_ccni_fixture(tmp_path, [
            _row(
                number="100002", name="Belfast Music Trust",
                income="501801", expenditure="533278",
                address="44 Alliance Avenue, Belfast, BT14 7PJ",
                website="www.example.org",
                what_does="Music education in Belfast",
            ),
        ])
        df = load_ccni_csv(path)
        # Shared-schema columns first
        for col in [
            "registered_charity_number", "charity_name",
            "charity_contact_postcode", "charity_contact_web",
            "latest_income", "latest_expenditure",
            "date_of_registration", "register_source",
        ]:
            assert col in df.columns, f"Missing shared column: {col}"
        # CCNI-specific helpers
        assert "ccni_status" in df.columns
        assert "ccni_geography_haystack" in df.columns

        row = df.iloc[0]
        assert row["registered_charity_number"] == "100002"
        assert row["charity_name"] == "Belfast Music Trust"
        assert row["charity_contact_postcode"] == "BT14 7PJ"
        assert row["latest_income"] == 501801
        assert row["register_source"] == "CCNI"
        assert "Belfast" in row["ccni_geography_haystack"]
        assert "Music education" in row["ccni_geography_haystack"]


class TestFilterCcniForCandidate:
    def _df(self, rows):
        # Build the normalised DataFrame directly.
        return pd.DataFrame([
            {
                "registered_charity_number": r["num"],
                "charity_name": r["name"],
                "charity_contact_postcode": r.get("postcode", ""),
                "charity_contact_web": "",
                "latest_income": r.get("income", 50000),
                "latest_expenditure": 0,
                "date_of_registration": "",
                "register_source": "CCNI",
                "ccni_status": r.get("status", "Received: on time"),
                "ccni_geography_haystack": r.get("haystack", "Belfast"),
            }
            for r in rows
        ])

    def test_drops_inactive_status(self):
        df = self._df([
            {"num": "1", "name": "Music UK Trust",
             "haystack": "Belfast | London-based music charity"},
            {"num": "2", "name": "Music Lapsed",
             "status": "Lapsed",
             "haystack": "Belfast | London-based music charity"},
        ])
        result = filter_ccni_for_candidate(
            df,
            income_cap=1_000_000,
            name_keywords_re=_TOY_NAME_RE,
            geo_keywords_re=_TOY_GEO_RE,
        )
        assert list(result["registered_charity_number"]) == ["1"]

    def test_drops_charities_over_income_cap(self):
        df = self._df([
            {"num": "1", "name": "Music Small",
             "income": 500_000,
             "haystack": "Belfast operates throughout UK"},
            {"num": "2", "name": "Music Big",
             "income": 2_000_000,
             "haystack": "Belfast operates throughout UK"},
        ])
        result = filter_ccni_for_candidate(
            df,
            income_cap=1_000_000,
            name_keywords_re=_TOY_NAME_RE,
            geo_keywords_re=_TOY_GEO_RE,
        )
        assert list(result["registered_charity_number"]) == ["1"]

    def test_keeps_uk_wide_ni_charity(self):
        df = self._df([
            {"num": "1", "name": "UK-Wide Music Trust",
             "haystack": "Headquartered in Belfast, operates throughout UK"},
        ])
        result = filter_ccni_for_candidate(
            df,
            income_cap=1_000_000,
            name_keywords_re=_TOY_NAME_RE,
            geo_keywords_re=_TOY_GEO_RE,
        )
        assert len(result) == 1

    def test_drops_belfast_only_charity(self):
        # No UK-wide phrase in haystack → fails geo filter
        # (Belfast itself isn't in the toy regex; in production it
        # only matches when a candidate's brief includes Belfast).
        df = self._df([
            {"num": "1", "name": "Belfast Music Co",
             "haystack": "Local Belfast music project"},
        ])
        result = filter_ccni_for_candidate(
            df,
            income_cap=1_000_000,
            name_keywords_re=_TOY_NAME_RE,
            geo_keywords_re=_TOY_GEO_RE,
        )
        assert len(result) == 0

    def test_drops_non_arts_uk_wide_charity(self):
        df = self._df([
            {"num": "1", "name": "Belfast Animal Shelter",
             "haystack": "Operates throughout UK"},
        ])
        result = filter_ccni_for_candidate(
            df,
            income_cap=1_000_000,
            name_keywords_re=_TOY_NAME_RE,
            geo_keywords_re=_TOY_GEO_RE,
        )
        assert len(result) == 0

    def test_returns_only_shared_schema_columns(self):
        df = self._df([
            {"num": "1", "name": "UK Music Trust",
             "haystack": "Operates throughout UK"},
        ])
        result = filter_ccni_for_candidate(
            df,
            income_cap=1_000_000,
            name_keywords_re=_TOY_NAME_RE,
            geo_keywords_re=_TOY_GEO_RE,
        )
        assert "ccni_status" not in result.columns
        assert "ccni_geography_haystack" not in result.columns
        assert "register_source" in result.columns
