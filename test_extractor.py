from types import SimpleNamespace
from threading import Event

import pytest
from reportlab.lib import colors
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table

import extractor


def test_download_returns_at_deadline_even_when_connection_does_not(monkeypatch):
    finished = Event()
    monkeypatch.setattr(extractor, "_download_until", lambda *args: finished.wait(2))
    try:
        with pytest.raises(extractor.requests.Timeout, match="Tempo totale"):
            extractor._download("https://example.edu/", 0.025)
    finally:
        finished.set()


def test_catalog_links_resolve_relative_paths_and_keep_only_the_official_domain(monkeypatch):
    monkeypatch.setattr(extractor, "_download", lambda *args: (
        b'<a href="../course-plan.pdf#page=2">Study plan</a>'
        b'<a href="https://docs.example.edu/exchange">Exchange</a>'
        b'<a href="https://example.edu.other.org/course.pdf">Impostor</a>',
        "text/html", "utf-8", "https://www.example.edu/program/index.html",
    ))
    assert extractor.catalog_links("https://example.edu/", "example.edu") == [
        ("https://www.example.edu/course-plan.pdf#page=2", "Study plan"),
        ("https://docs.example.edu/exchange", "Exchange"),
    ]


def test_pdf_study_plan_keeps_credits_aligned_with_multiline_titles(tmp_path):
    path = tmp_path / "study-plan.pdf"
    table = Table([["Nome insegnamento", "CFU"], ["Analisi\nmatematica 1", "12"]],
                  style=[("GRID", (0, 0), (-1, -1), 1, colors.black)])
    SimpleDocTemplate(str(path)).build([table])
    assert "Analisi matematica 1 | 12 CFU" in extractor.extract_from_pdf(path)


def test_english_pdf_table_preserves_code_level_and_fractional_credits(tmp_path):
    path = tmp_path / "exchange.pdf"
    table = Table([["BSc Computing", "", "", ""], ["Course Code", "Course Title", "Level", "ECTS"],
                   ["M101", "Linear Algebra", "BSc", "7,5"]],
                  style=[("GRID", (0, 0), (-1, -1), 1, colors.black)])
    SimpleDocTemplate(str(path)).build([table])
    assert extractor.extract_from_pdf(path).rows == [("BSc Computing", "Linear Algebra", "7,5", "M101", "BSc")]


def test_html_table_reads_columns_by_heading(monkeypatch):
    monkeypatch.setattr(extractor, "_download", lambda *args: (
        b"<h2>BSc Computing</h2><table><tr><th>Credits</th><th>Course name</th><th>Code</th></tr>"
        b"<tr><td>6 ECTS</td><td>Databases</td><td>DB1</td></tr></table>",
        "text/html", "utf-8", "https://example.edu/catalog",
    ))
    catalog = extractor.extract_from_url("https://example.edu/catalog")
    assert catalog.rows == [("BSc Computing", "Databases", "6", "DB1", "")]


def test_labelled_course_guide_cells_keep_section_and_credit_columns(monkeypatch):
    monkeypatch.setattr(extractor, "_download", lambda *args: (
        b'<h1>Exchange course catalogue</h1><button aria-controls="section">Computing</button>'
        b'<div id="section"><table><tr><td class="unit-credits">6 ECTS</td>'
        b'<td class="unit-title">Databases</td><td class="unit-code">DB1</td></tr></table></div>',
        "text/html", "utf-8", "https://example.edu/catalog",
    ))
    assert extractor.extract_from_url("https://example.edu/catalog").rows == [
        ("Exchange course catalogue\nComputing", "Databases", "6", "DB1", ""),
    ]


def test_class_labelled_exchange_levels_filter_out_wrong_cycle(monkeypatch):
    from analyzer import extract_courses

    monkeypatch.setattr(extractor, "_download", lambda *args: (
        b'<h2>Computing exchange courses</h2><table>'
        b'<tr><td class="unit-title">Databases</td><td class="unit-credits">6</td>'
        b'<td class="unit-level">BSc</td></tr>'
        b'<tr><td class="unit-title">Advanced Databases</td><td class="unit-credits">6</td>'
        b'<td class="unit-level">MSc.</td></tr></table>',
        "text/html", "utf-8", "https://example.edu/catalog",
    ))
    catalog = extractor.extract_from_url("https://example.edu/catalog")
    assert catalog.rows[1][-1] == "MSc"
    courses = extract_courses([("Guide", catalog)], "University", "Computing", "Triennale", abroad=True)
    assert [(row["nome"], row["ciclo"]) for row in courses] == [("Databases", "Triennale")]


def test_labelled_course_category_must_be_a_degree_value(monkeypatch):
    monkeypatch.setattr(extractor, "_download", lambda *args: (
        b'<h2>BSc Computing</h2><table>'
        b'<tr><td class="unit-title">Databases</td><td class="unit-credits">6</td>'
        b'<td class="unit-category">Core</td></tr>'
        b'<tr><td class="unit-title">Algorithms</td><td class="unit-credits">5</td>'
        b'<td class="unit-category">Core</td><td class="unit-level">BSc</td></tr></table>',
        "text/html", "utf-8", "https://example.edu/catalog",
    ))
    catalog = extractor.extract_from_url("https://example.edu/catalog")
    assert catalog.rows == [("BSc Computing", "Databases", "6", "", ""),
                            ("BSc Computing", "Algorithms", "5", "", "BSc")]


def test_split_pdf_cells_are_joined_and_incomplete_rows_are_marked(tmp_path):
    path = tmp_path / "exchange.pdf"
    table = Table([["BSc Computing", "", ""], ["Code", "Course Title", "ECTS"],
                   ["A1", "Human-\nComputer Interaction", "5"], ["B2", "Cloud-", "6"]],
                  style=[("GRID", (0, 0), (-1, -1), 1, colors.black)])
    SimpleDocTemplate(str(path)).build([table])
    catalog = extractor.extract_from_pdf(path)
    assert catalog.rows == [("BSc Computing", "Human-Computer Interaction", "5", "A1", "")]
    assert catalog.incomplete == {"BSc Computing"}


def test_html_exchange_exclusion_before_table_is_preserved(monkeypatch):
    monkeypatch.setattr(extractor, "_download", lambda *args: (
        b"<h2>BSc Computing</h2><div><p>Not available to exchange students.</p></div>"
        b"<table><tr><th>Course</th><th>Credits</th></tr><tr><td>Databases</td><td>6</td></tr></table>",
        "text/html", "utf-8", "https://example.edu/catalog",
    ))
    assert extractor.extract_from_url("https://example.edu/catalog").rows[0][0] == (
        "BSc Computing\nNot available to exchange students."
    )


def test_structured_courses_with_pending_or_blank_credits_are_retained():
    rows, _, _ = extractor._structured_table([
        ["Course Code", "Course Title", "ECTS"],
        ["DB1", "Databases", ""], ["SY2", "Operating Systems", "Pending"],
    ])
    assert rows == [("", "Databases", "", "DB1", ""), ("", "Operating Systems", "", "SY2", "")]


def test_pdf_exchange_exclusion_above_table_is_preserved(tmp_path):
    path = tmp_path / "catalogue.pdf"
    table = Table([["Course", "ECTS"], ["Databases", "6"]],
                  style=[("GRID", (0, 0), (-1, -1), 1, colors.black)])
    SimpleDocTemplate(str(path)).build([Paragraph("BSc Computing"),
                                        Paragraph("Not available to exchange students."), table])
    assert extractor.extract_from_pdf(path).rows[0][0] == "BSc Computing\nNot available to exchange students."


def test_fetch_pins_dns_and_validates_the_next_redirect(monkeypatch):
    answers = iter(["93.184.216.34", "127.0.0.1"])
    resolutions = []
    connections = []

    def resolve(host, port, **kwargs):
        resolutions.append(host)
        return [(None, None, None, None, (next(answers), port))]

    def get(session, url, **kwargs):
        adapter = session.get_adapter(url)
        connections.append((url, kwargs["headers"]["Host"]))
        assert not session.trust_env
        assert kwargs["allow_redirects"] is False
        assert adapter.poolmanager.connection_pool_kw["server_hostname"] == "example.edu"
        assert adapter.poolmanager.connection_pool_kw["assert_hostname"] == "example.edu"
        return SimpleNamespace(is_redirect=True, headers={"Location": "/catalog"}, close=lambda: None)

    monkeypatch.setattr(extractor.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(extractor.requests.Session, "get", get)
    with pytest.raises(ValueError, match="non è pubblico"):
        extractor.extract_from_url("https://example.edu/")
    assert resolutions == ["example.edu", "example.edu"]
    assert connections == [("https://93.184.216.34/", "example.edu")]


def test_unicode_hostname_uses_the_same_nontransitional_idna_for_dns_host_and_tls(monkeypatch):
    def resolve(host, port, **kwargs):
        assert host == "xn--fa-hia.example"
        return [(None, None, None, None, ("93.184.216.34", port))]

    def get(session, url, **kwargs):
        assert kwargs["headers"]["Host"] == "xn--fa-hia.example"
        pool = session.get_adapter(url).poolmanager.connection_pool_kw
        assert pool["server_hostname"] == pool["assert_hostname"] == "xn--fa-hia.example"
        return SimpleNamespace(is_redirect=False, raise_for_status=lambda: None,
                               iter_content=lambda **_: [b"<p>Catalog</p>"], headers={},
                               encoding="utf-8", close=lambda: None)

    monkeypatch.setattr(extractor.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(extractor.requests.Session, "get", get)
    assert extractor.extract_from_url("https://faß.example/") == "Catalog"


def test_fetch_tries_another_pinned_address_after_a_connection_timeout(monkeypatch):
    urls = []
    monkeypatch.setattr(extractor.socket, "getaddrinfo", lambda host, port, **_: [
        (None, None, None, None, (ip, port)) for ip in ("93.184.216.34", "93.184.216.35")
    ])

    def get(session, url, **kwargs):
        urls.append(url)
        assert kwargs["headers"]["Host"] == "example.edu"
        if len(urls) == 1:
            raise extractor.requests.ConnectTimeout()
        return SimpleNamespace(is_redirect=False, raise_for_status=lambda: None,
                               iter_content=lambda **_: [b"<p>Catalog</p>"], headers={},
                               encoding="utf-8", close=lambda: None)

    monkeypatch.setattr(extractor.requests.Session, "get", get)
    assert extractor.extract_from_url("https://example.edu/catalog") == "Catalog"
    assert urls == ["https://93.184.216.34/catalog", "https://93.184.216.35/catalog"]
