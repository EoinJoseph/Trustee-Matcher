"""
Parser tests for each source's scraper.

We don't make network calls; instead each test loads a saved HTML
sample (committed by the explore_*.py discovery scripts) and runs
the scraper's parse_card() against it. If a scraper's selectors
ever drift, these tests fail loudly.

Saved samples live in outputs/ and are gitignored, so on a fresh
clone these tests skip until discovery has been run once.
"""

from pathlib import Path

from bs4 import BeautifulSoup

from tests.conftest import sample_html


class TestNcvoParser:
    def test_parses_action_for_stammering_children(self):
        from ncvo_scraper import parse_card

        html = sample_html("ncvo_card_sample.html")
        card = BeautifulSoup(html, "html.parser").select_one("div.content")
        assert card is not None, "Expected to find div.content in sample"

        role = parse_card(card)
        assert role is not None
        assert role.role_title == "Trustee"
        assert role.charity_name == "Action for Stammering Children"
        assert role.role_url and role.role_url.startswith("https://jobs.ncvo.org.uk/Jobs/")
        assert role.salary and "Unpaid" in role.salary
        assert role.posted_date == "Thursday, April 23, 2026"
        assert role.closing_date == "Friday, May 15, 2026"


class TestThirdSectorParser:
    def test_parses_point_13_media(self):
        from thirdsector_scraper import parse_card

        html = sample_html("thirdsector_card_sample.html")
        card = BeautifulSoup(html, "html.parser").select_one("div.product-item.job-box")
        assert card is not None, "Expected to find div.product-item.job-box in sample"

        role = parse_card(card)
        assert role is not None
        assert role.role_title == "Trustees"
        # On the listing card, charity_name falls back to the recruiter
        # alt-text. Detail-page enrichment overrides this with the real
        # charity name. The fallback IS the recruiter ("Point 13 Media").
        assert role.charity_name == "Point 13 Media"
        assert role.role_url == "https://jp.thirdsector.co.uk/jobdetail/26628/trustees"
        assert role.is_premium is True  # the saved sample is the "Top Job" card


class TestOdgersParser:
    """Parser tests for the Odgers Berndtson opportunities-board scraper.

    Uses the full saved page (rather than a single-card fixture) because
    Odgers renders all listings as rows of one table — there's no
    natural "single card" to extract. We assert against specific roles
    we know are in the saved fixture; if Odgers' layout changes, these
    fixed-row assertions fail loudly.
    """

    FIXTURE = "exec_search_html_samples/odgers_board.html"

    def test_parses_full_page_into_rows(self):
        from odgers_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)

        # Saved fixture has 46 clickable rows (verified by hand against
        # the Odgers UK board on 2026-05-04). Parsing all of them
        # without exception is the bare minimum.
        assert len(roles) == 46
        # Every parsed role must at least have a title and a URL —
        # those are the two fields that make the row useful.
        for r in roles:
            assert r.role_title
            assert r.role_url and r.role_url.startswith("https://opportunities-board.odgersberndtson.com/Roles/Role/")

    def test_filters_to_trustee_shaped_titles(self):
        from odgers_scraper import _is_trustee_shaped, parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        kept = [r for r in roles if _is_trustee_shaped(r.role_title)]

        # Saved fixture has 15 trustee-shaped roles (Chair / NED /
        # Trustees / Governors / Council Member). Number is stable
        # for this fixture because we control the file.
        assert len(kept) == 15

        # Spot-check a few specific roles we know are in the fixture
        # and have specific properties we want to lock down.
        titles = {r.role_title: r for r in kept}
        assert "Chair" in titles
        assert "Independent Trustees" in titles
        assert "Board Governors" in titles
        # The most complex title in the fixture — the parenthetical
        # NED title with the secondary " - Cottsway" suffix. This
        # confirms _split_title_and_org handles the parens correctly.
        assert any("NED" in t for t in titles)

    def test_splits_title_and_org_em_dash(self):
        from odgers_scraper import _split_title_and_org
        title, org = _split_title_and_org("Chair – The Royal College of Music")
        assert title == "Chair"
        assert org == "The Royal College of Music"

    def test_splits_title_and_org_hyphen(self):
        from odgers_scraper import _split_title_and_org
        title, org = _split_title_and_org("Chair - Simply Affordable Homes")
        assert title == "Chair"
        assert org == "Simply Affordable Homes"

    def test_splits_title_and_org_comma(self):
        from odgers_scraper import _split_title_and_org
        title, org = _split_title_and_org(
            "Independent Trustees, University of Bristol",
        )
        assert title == "Independent Trustees"
        assert org == "University of Bristol"

    def test_strips_trailing_uk_suffix_from_org(self):
        """Some titles double-suffix with both a comma split AND a
        trailing ' - UK'. The split lands at the comma; the trailing
        ' - UK' must come off the org so we don't end up with
        'Goodenough College - UK' as the charity name."""
        from odgers_scraper import _split_title_and_org
        title, org = _split_title_and_org(
            "President and Chair of the Board of Trustees, "
            "Goodenough College - UK",
        )
        assert title == "President and Chair of the Board of Trustees"
        assert org == "Goodenough College"

    def test_rejects_paid_c_suite_titles(self):
        """Trustee-shape filter is the primary noise reducer for
        Odgers. CEOs, CFOs, and similar paid C-suite roles must be
        rejected — they're not what Step on Board candidates are
        looking for."""
        from odgers_scraper import _is_trustee_shaped
        for title in [
            "Chief Executive Officer - NHS Professionals Ltd",
            "Chief Financial Officer – NHS Blood and Transplant",
            "Chief Operating Officer - St Dunstan's Education Group",
            "Director of Aviation Security",
            "Pro Vice-Chancellor, Health and Life Sciences",
            "Master - Magdalen College School",
        ]:
            assert not _is_trustee_shaped(title), (
                f"Expected non-trustee title to be filtered out: {title!r}"
            )

    def test_accepts_all_trustee_shaped_variants(self):
        """Sanity-check the regex covers every variant we observed in
        the fixture, including edge cases like NED, Board Governors,
        Chair of Council."""
        from odgers_scraper import _is_trustee_shaped
        for title in [
            "Chair",
            "Trust Chair",
            "Chair of Council",
            "Independent Trustees",
            "Board Governors",
            "Customer & Transformation NED",
            "Development & Placemaking NED",
            "Non-Executive Director",
            "Council Member",
        ]:
            assert _is_trustee_shaped(title), (
                f"Expected trustee-shaped title to pass: {title!r}"
            )


class TestSaxbamParser:
    """Parser tests for the Saxton Bampfylde appointments scraper."""

    FIXTURE = "exec_search_html_samples/saxbam_roles.html"

    def test_parses_full_page_into_cards(self):
        from saxbam_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        # Saved fixture (roles.saxbam.com snapshot) has 22 adlist-card
        # blocks. The number on the live site fluctuates as roles are
        # opened / closed; the assertion here pins the FIXTURE shape,
        # not the live site.
        assert len(roles) == 22

        for r in roles:
            assert r.role_title
            assert r.role_url and r.role_url.startswith(
                "https://roles.saxbam.com/advert-details/",
            )
            # Saxton Bampfylde always renders the company name as a
            # separate field, so it should always be populated.
            assert r.charity_name

    def test_filters_to_trustee_shaped_titles(self):
        from saxbam_scraper import _is_trustee_shaped, parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        kept = [r for r in roles if _is_trustee_shaped(r.role_title)]

        # Saved fixture has 2 trustee-shaped titles. (The earlier
        # fixture from the wrong www.saxbam.com URL had 4; live counts
        # always drift between snapshots.)
        assert len(kept) == 2
        titles = {r.role_title for r in kept}
        # Spot-check specific roles we know are in this fixture.
        assert any("Chair," in t for t in titles)
        assert any("Charity Trustee" in t for t in titles)

    def test_extracts_closing_date_without_prefix(self):
        """The card text reads "Closing Date: 18/05/2026 12:00" but
        the scraped closing_date field should drop the "Closing Date:"
        prefix so downstream date-parsing sees a clean datetime string.
        """
        from saxbam_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        for r in roles:
            if r.closing_date:
                assert "closing date:" not in r.closing_date.lower()
                # Fixture dates are all in DD/MM/YYYY HH:MM format.
                assert "/" in r.closing_date

    def test_strip_closing_prefix_helper(self):
        from saxbam_scraper import _strip_closing_prefix
        assert _strip_closing_prefix("Closing Date: 18/05/2026 12:00") == "18/05/2026 12:00"
        assert _strip_closing_prefix("CLOSING DATE: 03/06/2026 12:00") == "03/06/2026 12:00"
        assert _strip_closing_prefix("") is None
        assert _strip_closing_prefix(None) is None

    def test_rejects_paid_c_suite_titles(self):
        """Saxton Bampfylde's board lists every role they're handling,
        most of which are paid C-suite hires. Lock down that the filter
        rejects those."""
        from saxbam_scraper import _is_trustee_shaped
        for title in [
            "Director of Operations, MHA (RAFMT)",
            "Chief Executive Officer, Coalition for Epidemic Preparedness",
            "Director of Energy & Resources, Environment Agency",
            "Vice-Chancellor & Chief Executive Officer, University of Winchester",
            "Deputy Head (Pastoral), Millfield School",
        ]:
            assert not _is_trustee_shaped(title), (
                f"Expected non-trustee title to be filtered: {title!r}"
            )

    def test_accepts_member_of_council_phrasing(self):
        """Saxton Bampfylde uses 'External Member of Council' for the
        Oxford role — different word order than 'Council Member'.
        Confirm the regex catches both phrasings."""
        from saxbam_scraper import _is_trustee_shaped
        assert _is_trustee_shaped("External Member of Council, University of Oxford")
        assert _is_trustee_shaped("Lay Member of Chapter and Charity Trustee")


class TestPeridotParser:
    """Parser tests for the Peridot Partners trustee-taxonomy scraper.

    Peridot is unusual amongst the firms we scrape: their site exposes
    a pre-filtered URL whose taxonomy is *exactly* "Trustees | Non-Exec
    Directors | Board Members". We trust that filter rather than
    second-guessing it with a regex, so the parser tests focus on:

      - Card count is stable for the saved fixture
      - Title / charity split on " | " works for every shape we see
      - Specialist Advisers and bare Treasurer roles ARE kept
        (the regex would reject these — Peridot's filter knows better)
      - The trustee-shape regex correctly identifies which titles
        would be 'shaped' if we ever wanted to gate on it
    """

    FIXTURE = "exec_search_html_samples/peridot_trustee_roles.html"

    def test_parses_full_page_into_cards(self):
        from peridot_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        # Saved fixture (peridotpartners.co.uk/job-role/board-...
        # snapshot, 5 May 2026) has 8 cards under the trustee
        # taxonomy. The number on the live site fluctuates as roles
        # open/close; this assertion pins the FIXTURE shape.
        assert len(roles) == 8

        for r in roles:
            assert r.role_title
            assert r.role_url and r.role_url.startswith(
                "https://www.peridotpartners.co.uk/jobs/",
            )
            # Peridot always renders the charity as the right-hand
            # half of the "<title> | <charity>" h2 link, so the
            # charity field should always be populated for cards
            # in this fixture.
            assert r.charity_name

    def test_keeps_specialist_advisers_role(self):
        """Specialist Advisers: Audit Committee is the canonical
        example of a role our trustee-shape regex would reject but
        Peridot's filter knows to include. Lock down that we keep it.
        """
        from peridot_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        titles = {r.role_title for r in roles}
        assert "Specialist Advisers: Audit Committee" in titles

    def test_keeps_bare_treasurer_role(self):
        """Bare 'Treasurer' titles are valid charity-board roles in
        UK governance, even though most of our scrapers see them as
        'Trustee Treasurer' or 'Honorary Treasurer'. Peridot writes
        them bare; we must keep them.
        """
        from peridot_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        treasurer = [r for r in roles if r.role_title == "Treasurer"]
        assert len(treasurer) == 1
        assert treasurer[0].charity_name == "Society of St James"

    def test_split_title_and_charity_simple(self):
        from peridot_scraper import _split_title_and_charity
        title, charity = _split_title_and_charity("Chair | Photofusion")
        assert title == "Chair"
        assert charity == "Photofusion"

    def test_split_title_and_charity_with_parentheses(self):
        """Some titles include trailing parenthesised qualifiers
        (e.g. role count or remit). Those belong with the title,
        not the charity."""
        from peridot_scraper import _split_title_and_charity
        title, charity = _split_title_and_charity(
            "Deputy Chair and Trustee (two roles) | "
            "University of Portsmouth Students’ Union",
        )
        assert title == "Deputy Chair and Trustee (two roles)"
        assert charity == "University of Portsmouth Students’ Union"

    def test_split_title_and_charity_no_pipe(self):
        """Defensive: if Peridot ever drops the pipe separator, return
        the whole string as title with charity=None rather than
        silently emitting a half-formed row."""
        from peridot_scraper import _split_title_and_charity
        title, charity = _split_title_and_charity("Just A Title No Pipe")
        assert title == "Just A Title No Pipe"
        assert charity is None

    def test_extracts_metadata_li_fields(self):
        """Every Peridot card has Location / Salary / Closing date /
        Role in <li><strong>Label:</strong> value</li>. Spot-check a
        known card to lock the field-extraction down."""
        from peridot_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        # Cards are returned in document order; card 1 in the fixture
        # is the UPSU Deputy Chair role.
        first = roles[0]
        assert first.role_title == "Deputy Chair and Trustee (two roles)"
        assert first.location == "Portsmouth"
        assert first.salary == "Reasonable expenses paid"
        assert first.closing_date == "9 a.m. Wednesday 3rd June"
        # Peridot's "Role:" field is their own taxonomy label, mapped
        # to our `sector` column for consistency with the other
        # scrapers' sector-style outputs.
        assert first.sector == "Chairs | Board and Committee"

    def test_trustee_shape_regex_accepts_expected_variants(self):
        """Sanity-check the regex covers every variant we see in
        the fixture (page 1) and on the live multi-page board:

          - Pluralised compound terms ('Lay Council Members',
            'Board Directors') were observed live on pages 3-4
            and previously triggered false-positive warnings.
          - Bare 'Treasurer' is the Peridot-specific quirk we
            added because Peridot writes it without the
            'Honorary' prefix other firms use.
        """
        from peridot_scraper import _is_trustee_shaped
        for title in [
            "Chair",
            "Deputy Chair and Trustee (two roles)",
            "Fundraising Trustee",
            "Treasurer",
            "Trustee (Commercial and Finance)",
            "Trustees",
            "Chair of Finance & Resources Committee",
            # Plurals — observed live on Peridot pages 2-4 and
            # previously firing false-positive NOTE warnings:
            "Lay Council Members",
            "Board Directors (Finance, adolescent education or development)",
            "Board Members",
            "Committee Members",
        ]:
            assert _is_trustee_shaped(title), (
                f"Expected trustee-shaped title to pass: {title!r}"
            )

    def test_trustee_shape_regex_rejects_specialist_advisers(self):
        """The whole point of trusting Peridot's filter URL: roles
        like 'Specialist Advisers: Audit Committee' are real board
        roles that our regex doesn't recognise. The regex SHOULD
        return False here — and the parser SHOULD keep the role
        anyway. Both behaviours together are what the test enforces.
        """
        from peridot_scraper import _is_trustee_shaped
        assert not _is_trustee_shaped(
            "Specialist Advisers: Audit Committee",
        )

    def test_extract_pagination_urls_no_pagination(self):
        """Pages with a single page of results have no
        pagination markup. Should return an empty list."""
        from peridot_scraper import _extract_pagination_urls
        html = """
            <html><body>
              <section class="job-list">
                <div class="row"><div class="col-sm-6">...</div></div>
              </section>
            </body></html>
        """
        assert _extract_pagination_urls(html) == []

    def test_extract_pagination_urls_pretty_permalinks(self):
        """WordPress pretty-permalink pagination (Peridot's
        observed flavour) emits /page/N/ URLs. Confirm we extract
        pages 2..N (not page 1, which is the URL we already have).
        """
        from peridot_scraper import _extract_pagination_urls
        html = """
            <nav class="navigation pagination">
              <span class="page-numbers current">1</span>
              <a class="page-numbers" href="https://www.peridotpartners.co.uk/job-role/board-governors-trustees-members/page/2/">2</a>
              <a class="page-numbers" href="https://www.peridotpartners.co.uk/job-role/board-governors-trustees-members/page/3/">3</a>
              <a class="page-numbers" href="https://www.peridotpartners.co.uk/job-role/board-governors-trustees-members/page/4/">4</a>
              <a class="next page-numbers" href="https://www.peridotpartners.co.uk/job-role/board-governors-trustees-members/page/2/">Next</a>
            </nav>
        """
        urls = _extract_pagination_urls(html)
        assert urls == [
            "https://www.peridotpartners.co.uk/job-role/board-governors-trustees-members/page/2/",
            "https://www.peridotpartners.co.uk/job-role/board-governors-trustees-members/page/3/",
            "https://www.peridotpartners.co.uk/job-role/board-governors-trustees-members/page/4/",
        ]

    def test_extract_pagination_urls_query_string_flavour(self):
        """Some WordPress installs emit ?paged=N query strings
        instead of pretty permalinks. Confirm both URL flavours
        sort and dedupe correctly."""
        from peridot_scraper import _extract_pagination_urls
        html = """
            <nav class="pagination">
              <a class="page-numbers" href="https://www.peridotpartners.co.uk/job-role/board-governors-trustees-members/?paged=3">3</a>
              <a class="page-numbers" href="https://www.peridotpartners.co.uk/job-role/board-governors-trustees-members/?paged=2">2</a>
              <a class="page-numbers" href="https://www.peridotpartners.co.uk/job-role/board-governors-trustees-members/?paged=2">2</a>
            </nav>
        """
        urls = _extract_pagination_urls(html)
        # Dedupe + sort by page number
        assert urls == [
            "https://www.peridotpartners.co.uk/job-role/board-governors-trustees-members/?paged=2",
            "https://www.peridotpartners.co.uk/job-role/board-governors-trustees-members/?paged=3",
        ]

    def test_extract_pagination_urls_skips_non_numeric_links(self):
        """The 'Next →' / '...' / 'Previous' links carry the same
        page-numbers class but their text isn't a digit. Those
        must be skipped — otherwise we'd attempt to fetch the
        same Page 2 URL twice (once for the 'Next' label and once
        for the explicit '2' label)."""
        from peridot_scraper import _extract_pagination_urls
        html = """
            <nav class="pagination">
              <span class="page-numbers current">1</span>
              <a class="page-numbers" href="https://example.com/page/2/">2</a>
              <span class="page-numbers dots">…</span>
              <a class="next page-numbers" href="https://example.com/page/2/">Next →</a>
            </nav>
        """
        urls = _extract_pagination_urls(html)
        assert urls == ["https://example.com/page/2/"]


class TestArtsJobsParser:
    def test_parses_leicester_print_workshop(self):
        from artsjobs_scraper import parse_card

        # The saved sample is just the inner .listing-copy-wrapper; wrap
        # it in the outer article element so the selector finds it.
        html = sample_html("artsjobs_card_sample.html")
        wrapped = f'<article class="job-listing-wrapper">{html}</article>'
        card = BeautifulSoup(wrapped, "html.parser").select_one("article.job-listing-wrapper")
        assert card is not None

        role = parse_card(card)
        assert role is not None
        assert role.role_title == "Trustees"
        assert role.charity_name == "Leicester Print Workshop"
        assert role.location == "Remote"
        assert role.salary == "Unpaid"
        assert role.time_commitment == "Part time"
        assert role.role_url == "https://www.artsjobs.org.uk/jobs/search/78325"
        # Description should be a substantive snippet, not None.
        assert role.description is not None
        assert "Board of Trustees" in role.description


class TestWomenOnBoardsParser:
    """Parser tests for the Women on Boards (nonexecutiveroles.com) scraper.

    Fixture is a single page of the paginated archive (40 cards).
    """

    FIXTURE = "exec_search_html_samples/women_on_boards.html"

    def test_parses_page_one_cards(self):
        from women_on_boards_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        # Page 1 of the archive has 40 vacancies (40 per page).
        assert len(roles) == 40
        # Every role must have title and URL.
        for r in roles:
            assert r.role_title
            assert r.role_url
            assert r.role_url.startswith("https://nonexecutiveroles.com/vacancy/")

    def test_charity_sector_filter_drops_private_sectors(self):
        from women_on_boards_scraper import _is_charity_relevant, parse_html

        html = sample_html(self.FIXTURE)
        all_roles = parse_html(html)
        kept = [r for r in all_roles if _is_charity_relevant(r)]
        # Fixture has 4 private-sector roles dropped (Financial Services /
        # Defence / etc). 36 kept of the 40 on page 1.
        assert len(kept) == 36


class TestGuardianParser:
    """Parser tests for the Guardian Jobs (Madgex Globalpoint) scraper."""

    FIXTURE = "exec_search_html_samples/guardian.html"

    def test_parses_lister_items(self):
        from guardian_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        # The /jobs/trustee/ category typically returns 18-20 unique
        # roles per page. We dedupe by URL so duplicates from Madgex's
        # "Top Job" upsells don't double-count.
        assert len(roles) == 20
        for r in roles:
            assert r.role_title
            assert r.role_url
            assert "/job/" in r.role_url

    def test_first_role_has_recruiter_and_description(self):
        from guardian_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        first = roles[0]
        # The Madgex `lister__meta-item--recruiter` field populates
        # charity_name; description preview comes from `lister__description`.
        assert first.charity_name
        assert first.description is not None


class TestInclusiveBoardsParser:
    """Parser tests for the Inclusive Boards opportunities scraper."""

    FIXTURE = "exec_search_html_samples/inclusive_boards.html"

    def test_parses_opp_items(self):
        from inclusive_boards_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        # Fixture has 12 .opp-item anchor cards (mix of open + closed).
        assert len(roles) == 12

    def test_open_status_filter(self):
        """The page shows both open and closed listings as `.opp-item`
        cards with an `<span class="open|closed">` badge inside the h3.
        The scraper's main() filters to open only — 4 currently in the
        fixture.
        """
        from inclusive_boards_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        open_roles = [r for r in roles if (r.status or "open").lower() == "open"]
        assert len(open_roles) == 4


class TestStarfishParser:
    """Starfish relaunched in Nov 2026 (Next.js, `a.sf-role` rows, current
    searches first then closed). Fixture trimmed from the live site."""

    FIXTURE = Path(__file__).resolve().parent / "fixtures" / "starfish_2026_12.html"

    def test_keeps_open_board_roles_only(self):
        from starfish_scraper import parse_rows

        roles, n_rows, hit_closed = parse_rows(self.FIXTURE.read_text(encoding="utf-8"))
        assert n_rows == 6
        assert hit_closed  # the closed Rayne Foundation row stops pagination
        assert [(r.role_title, r.charity_name, r.closing_date) for r in roles] == [
            ("Chair", "Public Interest News Foundation", "29 Jan"),
            ("Trustee", "British Red Cross", "11 Dec"),
            ("Chair", "PSP Association", "4 Dec"),
        ]
        assert all(r.role_url.startswith("https://starfishsearch.com/jobs/") for r in roles)

    def test_empty_page_means_layout_changed(self):
        from starfish_scraper import parse_rows

        assert parse_rows("<html><body>nothing</body></html>") == ([], 0, False)


class TestOxfordHrParser:
    """Parser tests for the Oxford HR scraper (voluntary filter)."""

    FIXTURE = "exec_search_html_samples/oxfordhr.html"

    def test_parses_grid_items(self):
        from oxfordhr_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        # Fixture (voluntary filter applied via URL) returns 8 cards.
        assert len(roles) == 8
        for r in roles:
            assert r.role_title
            assert r.role_url

    def test_first_role_extracts_company_and_status(self):
        from oxfordhr_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        first = roles[0]
        # The h4 contains `<span class="job-title">` and `<span class="company-name">`.
        assert first.role_title
        assert first.charity_name  # from .company-name span
        # All voluntary-filter results are "Open".
        assert (first.status or "").lower() == "open"


class TestCharityPeopleParser:
    """Parser tests for the Charity People (WP Job Manager) scraper."""

    FIXTURE = "exec_search_html_samples/charitypeople.html"

    def test_parses_job_listings(self):
        from charitypeople_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        # Fixture has 157 total job listings (mostly paid hires, mostly
        # filled). Parsing all of them without exception is the contract.
        assert len(roles) == 157

    def test_filled_vs_open_status(self):
        """The `job_position_filled` CSS class indicates a closed/placed
        role. We expect the bulk of the page to be filled historics.
        """
        from charitypeople_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        filled = sum(1 for r in roles if r.filled)
        # Heavy bias toward filled placements (charity orgs leave
        # filled roles up as case studies).
        assert filled > len(roles) / 2


class TestCampbellTickellParser:
    """Parser tests for the Campbell Tickell (VC + ACF) scraper."""

    FIXTURE = "exec_search_html_samples/campbell_tickell.html"

    def test_parses_grid_items(self):
        from campbell_tickell_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        # Fixture has 5 .vc_grid-item-mini cards.
        assert len(roles) == 5
        for r in roles:
            assert r.role_title

    def test_non_executive_type_filter(self):
        """Trustee-relevant if job_type is Non-Executive OR title is
        trustee-shape. Fixture has 1 explicit Non-Executive (Halton
        Housing Group Board Chair) + 1 governance-shape title.
        """
        from campbell_tickell_scraper import _is_board_role, parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        kept = [r for r in roles if _is_board_role(r)]
        assert len(kept) == 2


class TestUkSportParser:
    """Parser tests for the UK Sport board-vacancies scraper."""

    FIXTURE = "exec_search_html_samples/uksport.html"

    def test_parses_job_search_jobs(self):
        from uksport_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        # Fixture has 10 .job-search__job cards.
        assert len(roles) == 10

    def test_trustee_shape_filter_drops_paid_roles(self):
        from uksport_scraper import _is_trustee_shaped, parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        kept = [r for r in roles if _is_trustee_shaped(r.role_title)]
        # Fixture has 8 trustee/NED/chair + 2 paid (netball coach,
        # operations director).
        assert len(kept) == 8


class TestGovAppointmentsParser:
    """Parser tests for the UK Gov public-appointments scraper."""

    FIXTURE = "exec_search_html_samples/gov_appointments.html"

    def test_parses_results_items(self):
        from gov_appointments_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        # Page 1 of the open-status list has 10 cards.
        assert len(roles) == 10
        for r in roles:
            assert r.role_title
            assert r.role_url
            assert r.role_url.startswith(
                "https://apply-for-public-appointment.service.gov.uk/roles/"
            )

    def test_extracts_dl_summary_fields(self):
        """The GOV.UK Design System renders fields as
        `<dt>label</dt><dd>value</dd>` rows. Our parser pulls the dd
        value via the dt label match.
        """
        from gov_appointments_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        # Every fixture card has Organisation + Location + Application
        # deadline. Some have Remuneration + Sectors. Verify the parser
        # populates at least the universally-present fields for most.
        with_org = sum(1 for r in roles if r.organisation)
        with_deadline = sum(1 for r in roles if r.closing_date)
        assert with_org >= 9
        assert with_deadline >= 9

    def test_pagination_url_resolution(self):
        """The GOV.UK pagination uses query-prefixed relative hrefs
        (`?page=2&...`). scraper_utils.abs_url returns None for these,
        so the scraper resolves them inline against `/roles`. Verify
        the resolution.
        """
        from gov_appointments_scraper import _extract_pagination_urls

        html = sample_html(self.FIXTURE)
        urls = _extract_pagination_urls(html)
        # Fixture's pagination block links pages 2 and 3 — both should
        # resolve to absolute URLs (no None / empty).
        assert urls
        for u in urls:
            assert u.startswith(
                "https://apply-for-public-appointment.service.gov.uk/roles?"
            )


class TestRussamParser:
    """Parser tests for the Russam (BEM-classed WP archive) scraper."""

    FIXTURE = "exec_search_html_samples/russam.html"

    def test_parses_b_cards(self):
        from russam_scraper import parse_html

        html = sample_html(self.FIXTURE)
        trustees, total = parse_html(html)
        # Fixture has 10 .b-card cards in total.
        assert total == 10

    def test_b_card_trustee_tag_filter(self):
        """Russam's own categorisation: only cards with the
        `b-card__trustee` class on their tag div are kept.
        """
        from russam_scraper import parse_html

        html = sample_html(self.FIXTURE)
        trustees, _total = parse_html(html)
        # Fixture has 2 trustee-tagged cards.
        assert len(trustees) == 2
        for r in trustees:
            assert r.role_title
            assert r.role_url


class TestVodaParser:
    """Parser tests for the VODA (North East England) scraper."""

    FIXTURE = "exec_search_html_samples/voda.html"

    def test_parses_opportunity_links(self):
        from voda_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        # Fixture has 9 trustee-shape opportunities.
        assert len(roles) == 9
        for r in roles:
            assert r.role_title
            assert r.role_url
            assert r.role_url.startswith(
                "https://voda.getvolunteering.co.uk/opportunity/"
            )

    def test_title_extracted_from_slug_when_link_text_generic(self):
        """When the link text is "Read more here" (generic), the
        scraper derives the title from the URL slug. Verify the
        generic-text case is handled.
        """
        from voda_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        # None of the kept role titles should be the generic
        # placeholder.
        for r in roles:
            assert r.role_title
            assert "read more" not in r.role_title.lower()
            assert "find out more" not in r.role_title.lower()



class TestNhsNedParser:
    """Parser tests for the NHS England Non-Executive Opportunities
    scraper (Foundation Trust + ICB Chair / NED roles).
    """

    FIXTURE = "exec_search_html_samples/nhs_ned.html"

    def test_parses_articles(self):
        from nhs_ned_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        # Page 1 of /category/public-appointments/ has 10 article
        # entries (verified against fixture saved 2026-05-27).
        assert len(roles) == 10
        for r in roles:
            assert r.role_title
            assert r.role_url
            assert r.role_url.startswith(
                "https://www.england.nhs.uk/non-executive-opportunities/"
            )

    def test_splits_org_and_role_title(self):
        """NHS England's title pattern is "<Trust Name>, <Role>".
        The parser splits on the last comma so charity_name carries
        the trust name and role_title carries the appointment kind.
        """
        from nhs_ned_scraper import parse_html

        html = sample_html(self.FIXTURE)
        roles = parse_html(html)
        with_org = sum(1 for r in roles if r.charity_name)
        # Fixture roles all use the "<Trust>, <Role>" pattern.
        assert with_org == 10
        # And at least one role explicitly mentions a known trust.
        cambridge = [r for r in roles
                     if r.charity_name and "Cambridge" in r.charity_name]
        assert len(cambridge) >= 1

    def test_scheme_filter_drops_evergreen_programme(self):
        """The 2020 "NExT Director scheme" entry is an evergreen
        onboarding programme description, not a vacancy. The
        scraper's _looks_like_scheme helper filters it out.

        The fixture is page 1 only (no scheme entry yet) so this
        test exercises the helper directly rather than via parse_html.
        """
        from nhs_ned_scraper import _looks_like_scheme

        assert _looks_like_scheme(
            "NExT Director scheme – supporting tomorrow’s non-executives"
        )
        assert not _looks_like_scheme("Non-executive Director x2")
        assert not _looks_like_scheme("Chair")



class TestProspectusEmptyListing:
    """1 Dec 2026: Prospectus's Trustees category was simply empty, which
    the scraper treated as a broken page for four weeks."""

    def test_no_results_page_is_an_answer(self):
        from prospectus_scraper import is_empty_listing, parse_html

        html = "<div>Sort:</div><p>Sorry, no results match your search criteria.</p>"
        assert parse_html(html) == []
        assert is_empty_listing(html)
        assert not is_empty_listing("<html><body>Something else entirely</body></html>")


class TestGatenbySanderson:
    """Added 1 Dec 2026. Fixture trimmed from the live job search."""

    FIXTURE = Path(__file__).resolve().parent / "fixtures" / "gatenby_sanderson_2026_12.html"

    def test_parses_cards_and_keeps_board_roles(self):
        from gatenby_sanderson_scraper import is_board_role, parse_html

        cards = parse_html(self.FIXTURE.read_text(encoding="utf-8"))
        assert len(cards) == 4  # hidden (display:none) cards are read too
        board = [r for r in cards if is_board_role(r.role_title)]
        assert [r.role_title for r in board] == [
            "Trustee - Policy and Public Affairs", "Chair", "Non-Executive Director",
        ]
        gm = board[0]
        assert gm.charity_name == "Gordon Moody Association"
        assert gm.closing_date == "4 January 2027"
        assert gm.role_url == "https://www.gatenbysanderson.com/job/GSe132776/Trustee---Policy-and-Public-Affairs"
        assert board[1].role_url.startswith("https://bell-foundation.gs-attract.com/")
        assert board[1].salary == "Unremunerated"

    def test_registered_with_the_refresh(self):
        from refresh_advertised_sources import _SCRAPERS

        assert ("GatenbySanderson", "gatenby_sanderson_scraper.py") in _SCRAPERS


class TestIcaewVolunteer:
    FIXTURE = Path(__file__).resolve().parent / "fixtures" / "icaew_volunteer_2026_12.html"

    def test_parses_madgex_cards(self):
        from icaew_volunteer_scraper import parse_html

        roles = parse_html(self.FIXTURE.read_text(encoding="utf-8"))
        assert [(r.role_title, r.charity_name) for r in roles] == [
            ("Treasurer", "Positively UK"), ("Trustee Treasurer", "Grantham Foodbank"),
        ]
        assert roles[0].role_url == "https://volunteer.icaew.com/job/6618701/treasurer/"
        assert roles[1].salary == "This is a voluntary role"


class TestScraperProxy:
    """1 Dec 2026: an optional residential proxy for sites that refuse cloud IPs."""

    def test_off_by_default(self, monkeypatch):
        from website_scanner import proxy_for

        monkeypatch.delenv("SCRAPER_PROXY_URL", raising=False)
        assert proxy_for("https://jobs.theguardian.com/jobs/trustee/") is None

    def test_only_listed_hosts_use_it(self, monkeypatch):
        from source_status import effective_status
        from website_scanner import proxy_for

        monkeypatch.setenv("SCRAPER_PROXY_URL", "http://u:p@proxy.example:8000")
        monkeypatch.delenv("SCRAPER_PROXY_HOSTS", raising=False)
        assert proxy_for("https://jobs.theguardian.com/jobs/trustee/") == "http://u:p@proxy.example:8000"
        assert proxy_for("https://volunteer.icaew.com/jobs/") is not None
        assert proxy_for("https://www.some-charity.org.uk/") is None
        assert "guardian_scraper.py" not in effective_status()


# ---------------------------------------------------------------- WorkInCharities (11 Dec 2026)

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _wic():
    import workincharities_scraper as wic
    return wic


def test_wic_sitemap_keeps_recent_board_slugs_only():
    from datetime import datetime, timezone
    wic = _wic()
    xml = (FIXTURES / "workincharities_sitemap_2026_12.xml").read_text()
    urls = wic.board_urls_from_sitemap(xml, now=datetime(2026, 12, 11, tzinfo=timezone.utc))
    slugs = [u.rsplit("/", 1)[1] for u in urls]
    assert slugs == [
        "chair-of-trustees-a9e72e4a",
        "trustee-treasurer-1d25a85a",
        "school-governor-3fec4d4a",
    ]  # not the wheelchair driver, not the comms job, not the June trustee


def test_wic_job_page_reads_jobposting():
    wic = _wic()
    html = (FIXTURES / "workincharities_job_2026_12.html").read_text()
    role = wic.parse_job(html, "https://www.workincharities.co.uk/job/chair-of-trustees-a9e72e4a")
    assert role.role_title == "Chair of Trustees"
    assert role.charity_name == "HOPE FOR THE FUTURE"
    assert role.location == "Sheffield"
    assert role.closing_date == "9 January 2027"  # from the advert text, not validThrough
    assert "strategic level" in role.description
    assert role.salary is None


def test_wic_keep_drops_expired_and_admin_roles():
    from datetime import datetime, timezone
    wic = _wic()
    now = datetime(2026, 12, 11, tzinfo=timezone.utc)
    live = wic.Role(role_title="Trustee Treasurer", valid_through=datetime(2027, 1, 4, tzinfo=timezone.utc))
    expired = wic.Role(role_title="Trustee", valid_through=datetime(2026, 12, 1, tzinfo=timezone.utc))
    clerk = wic.Role(role_title="Clerk to the Board of Trustees", valid_through=None)
    driver = wic.Role(role_title="Wheelchair Accessible Vehicle Driver")
    assert wic.keep(live, now=now)
    assert not wic.keep(expired, now=now)
    assert not wic.keep(clerk, now=now)
    assert not wic.keep(driver, now=now)


def test_wic_scrape_counts_failures():
    from datetime import datetime, timezone
    wic = _wic()
    xml = (FIXTURES / "workincharities_sitemap_2026_12.xml").read_text()
    html = (FIXTURES / "workincharities_job_2026_12.html").read_text()

    def fetch(url):
        if "governor" in url:
            return url, 503, None, "HTTP 503"
        return url, 200, html, None

    roles, n, failed = wic.scrape(xml, fetch, delay=0, now=datetime(2026, 12, 11, tzinfo=timezone.utc))
    assert (n, failed, len(roles)) == (3, 1, 2)


def test_wic_salary_format():
    wic = _wic()
    p = {"baseSalary": {"value": {"minValue": 13000, "maxValue": 13000, "unitText": "YEAR"}}}
    assert wic._salary(p) == "£13,000 per year"
