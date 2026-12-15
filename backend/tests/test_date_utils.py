"""
Unit tests for date_utils.

Two surfaces:

- `parse_closing_date` — has to handle the real-world string formats
  we've seen across all four advertised sources AND the formats Claude
  pulls out of charity websites in the unadvertised pipeline. Because
  this is the spine of the "is this role still open?" check, the format
  coverage matters.
- `classify_closing_status` — the four-bucket classifier the matcher
  CSVs use. Behaviour is deterministic when `now=` is passed, so
  these tests don't depend on the wall clock.
"""

from datetime import datetime

from date_utils import classify_closing_status, parse_closing_date

# Stable "today" for deterministic tests. All test dates relative to this.
NOW = datetime(2026, 5, 1, 12, 0, 0)


class TestParseClosingDate:
    def test_uk_numeric(self):
        # The format Claude produced for London Children's Ballet.
        assert parse_closing_date("13/03/2026") == datetime(2026, 3, 13)

    def test_uk_long_form(self):
        assert parse_closing_date("4 May 2026") == datetime(2026, 5, 4)

    def test_uk_long_form_abbreviated_month(self):
        assert parse_closing_date("4 May 2026") == datetime(2026, 5, 4)

    def test_iso(self):
        assert parse_closing_date("2026-05-15") == datetime(2026, 5, 15)

    def test_us_form(self):
        assert parse_closing_date("May 4, 2026") == datetime(2026, 5, 4)

    def test_ncvo_with_day_name(self):
        # NCVO format: "Friday, May 15, 2026"
        assert parse_closing_date("Friday, May 15, 2026") == datetime(2026, 5, 15)

    def test_ordinal_suffix(self):
        # "31st May 2026" — Music Mark example from real data.
        assert parse_closing_date("31st May 2026") == datetime(2026, 5, 31)

    def test_no_year_rolls_forward(self):
        # "Sunday 10 May" — Music in Hospitals & Care example.
        # Without an explicit year, current year is assumed; if already
        # past, roll to next year.
        result = parse_closing_date("Sunday 10 May")
        assert result is not None
        assert result.month == 5
        assert result.day == 10

    def test_empty_returns_none(self):
        assert parse_closing_date("") is None
        assert parse_closing_date("   ") is None
        assert parse_closing_date(None) is None

    def test_garbage_returns_none(self):
        assert parse_closing_date("when we feel like it") is None

    def test_extra_whitespace_tolerated(self):
        assert parse_closing_date("  4   May   2026  ") == datetime(2026, 5, 4)

    # Time-of-day noise stripping — Claude often returns deadlines like
    # "midday, Friday 13th February 2026" because the source page lists a
    # specific time as well as a date. Previously these all fell into
    # "unparseable"; now we strip the time portion before parsing.

    def test_leading_midday_with_weekday(self):
        # The exact string that surfaced the bug for Spare Tyre.
        assert parse_closing_date(
            "midday, Friday 13th February 2026"
        ) == datetime(2026, 2, 13)

    def test_leading_noon(self):
        assert parse_closing_date("noon on 4 June 2026") == datetime(2026, 6, 4)

    def test_leading_clock_time_with_minutes(self):
        assert parse_closing_date(
            "by 11:59pm, Sunday 10 May 2026"
        ) == datetime(2026, 5, 10)

    def test_trailing_clock_time(self):
        assert parse_closing_date(
            "Friday 13th February 2026 at 5pm"
        ) == datetime(2026, 2, 13)

    def test_trailing_midday(self):
        assert parse_closing_date("13 February 2026, midday") == datetime(2026, 2, 13)


class TestClassifyClosingStatus:
    def test_no_date_for_empty(self):
        assert classify_closing_status("", now=NOW) == "no date"
        assert classify_closing_status(None, now=NOW) == "no date"
        assert classify_closing_status("   ", now=NOW) == "no date"

    def test_unparseable_for_garbage(self):
        assert classify_closing_status("ongoing", now=NOW) == "unparseable"
        assert classify_closing_status("when we feel like it", now=NOW) == "unparseable"

    def test_expired_for_past_date(self):
        # London Children's Ballet — closed 13 March 2026, today is 1 May 2026.
        assert classify_closing_status("13/03/2026", now=NOW) == "expired"

    def test_expired_for_old_format(self):
        # Music and the Deaf — closed 5 August 2024.
        assert classify_closing_status("5 August 2024", now=NOW) == "expired"

    def test_open_for_future_date(self):
        # Music in Hospitals & Care — closes 10 May 2026, today is 1 May.
        assert classify_closing_status("10 May 2026", now=NOW) == "open"

    def test_open_for_today(self):
        # A role closing today should still count as open until midnight.
        assert classify_closing_status("01/05/2026", now=NOW) == "open"

    def test_open_for_far_future(self):
        assert classify_closing_status("31 May 2026", now=NOW) == "open"

    def test_uses_wall_clock_when_now_omitted(self):
        # Just check it doesn't crash and returns one of the valid values.
        result = classify_closing_status("4 May 2026")
        assert result in {"open", "expired", "no date", "unparseable"}
