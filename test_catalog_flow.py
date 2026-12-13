import csv
from io import BytesIO, StringIO
from threading import Event
from types import SimpleNamespace

import requests
import pytest

import ai_client
import catalog_search
from analyzer import _relevant_section, courses_to_csv, extract_courses, find_matches
from app import app
from catalog_search import parse_search_results
from extractor import CatalogText


@pytest.fixture(autouse=True)
def no_live_sitemaps(monkeypatch):
    monkeypatch.setattr(catalog_search, "sitemap_links", lambda *args: [])
    monkeypatch.setattr("analyzer.alternative_anonymous_model", lambda: "")


def test_search_results_are_catalog_candidates_on_the_university_domain():
    html = """
    <div id="web"><ol>
      <li><a href="https://courses.example.edu/catalog">Course catalogue</a></li>
      <li><a href="https://courses.example.edu/catalog">Duplicate</a></li>
      <li><a href="https://example.edu.other.org/">Impostor</a></li>
      <li><a href="/more">Next</a></li>
    </ol></div>
    <div class="Algo"><div class="sw-Card__title">
      <a href="https://example.edu/study-plan">Study plan</a>
    </div></div>
    <a href="https://example.edu/outside">Not a result</a>
    """
    assert parse_search_results(html, "example.edu") == [
        ("https://courses.example.edu/catalog", "Course catalogue"),
        ("https://example.edu/study-plan", "Study plan"),
    ]


def test_matching_works_when_model_endpoint_is_down(monkeypatch):
    def unavailable(*args, **kwargs):
        raise requests.Timeout()

    monkeypatch.setattr(ai_client.config, "COMPLETION_URL", "http://model.example")
    monkeypatch.setattr(ai_client.requests, "post", unavailable)
    matches = find_matches(
        [{"nome": "Datábases", "crediti": 6}], "Home",
        [{"nome": "Databases", "crediti": 5}, {"nome": "Physics"}], "Abroad", 60,
    )
    assert [(m["corso_estero"], m["crediti_estero"], m["similarita"]) for m in matches] == [
        ("Databases", 5, 100),
    ]


def test_exchange_excerpt_prefers_actual_program_section_over_toc():
    text = ("Course selection\nBSc Computer Science............... 6\n"
            "BSc Mathematics\nLinear Algebra\nBSc Computer Science\nData Structures")
    assert _relevant_section(text, "Computer Science", "Triennale") == "BSc Computer Science\nData Structures"


def test_exchange_scope_does_not_fall_back_to_wrong_degree_and_keeps_later_years(monkeypatch):
    text = ("BSc Computer Science Year 1\nProgramming\nBSc Year 2\nDatabases\n"
            "BSc Chemistry\nAnalytical Chemistry\nBSc Computer Science Year 3\nCompilers")
    excerpt = _relevant_section(text, "Computer Science", "Triennale")
    assert all(title in excerpt for title in ("Programming", "Databases", "Compilers"))
    assert "Analytical Chemistry" not in excerpt
    monkeypatch.setattr("analyzer.get_completion", lambda *_: pytest.fail("Wrong degree reached the model"))
    assert not extract_courses([("catalog", text)], "University", "Computer Science", "Magistrale", abroad=True)


def test_exchange_scope_accepts_degree_after_a_catalogue_prefix():
    text = "Courses for MSc Computing\nAdvanced Topics\nCourses for BSc Computing\nDatabases"
    assert _relevant_section(text, "Computing", "Triennale") == "Courses for BSc Computing\nDatabases"


def test_named_degree_in_a_later_year_is_not_a_continuation():
    text = "BSc Computing Year 1\nDatabases\nBSc Chemistry Year 2\nLab Techniques"
    assert _relevant_section(text, "Computing", "Triennale") == "BSc Computing Year 1\nDatabases"


def test_last_catalog_heading_does_not_inherit_other_degrees_credit_summaries():
    text = CatalogText("BSc Chemistry\nChemical Analysis\nBSc Computing\nDatabases", [
        ("BSc Chemistry", "Chemical Analysis", "7", "", "BSc"),
        ("BSc Computing", "Databases", "6", "", "BSc"),
    ])
    assert _relevant_section(text, "Computing", "Triennale") == "BSc Computing\nDatabases"


def test_inherited_italian_program_finds_english_exchange_catalog(monkeypatch):
    monkeypatch.setattr(catalog_search, "university_domain", lambda _: "example.edu")
    monkeypatch.setattr(catalog_search, "catalog_links", lambda *args: [])
    queried = []

    def search(url, *, params, **kwargs):
        query = params["p"]
        queried.append(query)
        link = ('<li><a href="https://example.edu/course-list.pdf">Computer Science course list</a></li>'
                if "Computer Science" in query else "")
        return SimpleNamespace(raise_for_status=lambda: None, text=f'<div id="web"><ol>{link}</ol></div>')

    monkeypatch.setattr(catalog_search.requests, "get", search)
    assert catalog_search.search_catalogs("Destination", "Ingegneria Informatica", "Triennale", abroad=True) == [
        "https://example.edu/course-list.pdf",
    ]
    assert any("Computer Engineering Bachelor" in query for query in queried)
    assert _relevant_section("Introduction\nBSc Computer Science\nData Structures\n"
                             "BSc Electrical Engineering\nSignals\nMSc Applied Mathematics\nAnalysis",
                             "Ingegneria Informatica", "Triennale") == "BSc Computer Science\nData Structures"


def test_official_domain_links_supply_course_pdf_when_search_has_no_results(monkeypatch):
    monkeypatch.setattr(catalog_search, "university_domain", lambda _: "example.edu")
    monkeypatch.setattr(catalog_search.requests, "get",
                        lambda *args, **kwargs: SimpleNamespace(raise_for_status=lambda: None, text=""))
    monkeypatch.setattr(catalog_search, "catalog_links", lambda url, domain: {
        "https://example.edu/": [("https://www.example.edu/exchange", "Incoming exchange")],
        "https://www.example.edu/exchange": [
            ("https://docs.example.edu/course-list.pdf", "Computer Science course list"),
            ("https://docs.example.edu/engineering-course-list.pdf", "Mechanical Engineering course list"),
        ],
    }.get(url, []))
    assert catalog_search.search_catalogs("New University", "Ingegneria Informatica", "Triennale", abroad=True)[0] == (
        "https://docs.example.edu/course-list.pdf"
    )


def test_exchange_catalog_context_ranks_subject_pdf_without_catalog_in_its_name(monkeypatch):
    monkeypatch.setattr(catalog_search, "university_domain", lambda _: "example.edu")
    monkeypatch.setattr(catalog_search.requests, "get",
                        lambda *args, **kwargs: SimpleNamespace(raise_for_status=lambda: None, text=""))
    monkeypatch.setattr(catalog_search, "catalog_links", lambda url, domain: {
        "https://www.example.edu/en/": [
            ("https://www.example.edu/education", "Education"),
            ("https://www.example.edu/bachelor-brochure.pdf", "Bachelor brochure"),
        ],
        "https://www.example.edu/education": [("https://www.example.edu/exchange-courses", "Exchange courses")],
        "https://www.example.edu/exchange-courses": [("https://docs.example.edu/2026.pdf", "Computing")],
    }.get(url, []))
    urls = catalog_search.search_catalogs("University", "Computing", "Triennale", abroad=True)
    assert urls == ["https://docs.example.edu/2026.pdf", "https://www.example.edu/exchange-courses"]


def test_programme_sitemap_seeds_targeted_home_catalog(monkeypatch):
    monkeypatch.setattr(catalog_search, "university_domain", lambda _: "example.edu")
    programme = "https://example.edu/degrees/chemical-engineering"
    plan = "https://docs.example.edu/study-plan.pdf"
    monkeypatch.setattr(catalog_search.requests, "get",
                        lambda *args, **kwargs: SimpleNamespace(raise_for_status=lambda: None, text=""))
    monkeypatch.setattr(catalog_search, "sitemap_links",
                        lambda root, domain, matches, deadline: [url for url in (programme, root) if matches(url)])
    monkeypatch.setattr(catalog_search, "catalog_links",
                        lambda url, domain: [(plan, "Study plan")] if url == programme else [])
    assert catalog_search.search_catalogs("Example University", "Chemical Engineering", "Triennale")[0] == plan


def test_official_anchor_title_enriches_an_existing_generic_pdf_search_result(monkeypatch):
    monkeypatch.setattr(catalog_search, "university_domain", lambda _: "example.edu")
    root = "https://example.edu/"
    first, second = root + "a.pdf", root + "b.pdf"
    html = f'<div id="web"><ol><li><a href="{first}">Study plan</a></li><li><a href="{second}">PDF</a></li></ol></div>'
    monkeypatch.setattr(catalog_search.requests, "get",
                        lambda *args, **kwargs: SimpleNamespace(raise_for_status=lambda: None, text=html))
    monkeypatch.setattr(catalog_search, "catalog_links",
                        lambda url, domain: [(second, "Study plan for Computing")] if url == root else [])
    assert catalog_search.search_catalogs("Example University", "Computing", "Triennale")[0] == second


def test_discovery_budget_includes_ror_lookup(monkeypatch):
    finished = Event()
    monkeypatch.setattr(catalog_search, "DISCOVERY_BUDGET", 0.025)
    monkeypatch.setattr(catalog_search, "university_domain", lambda _: finished.wait(2))
    monkeypatch.setattr(catalog_search.requests, "get",
                        lambda *args, **kwargs: SimpleNamespace(raise_for_status=lambda: None, text=""))
    try:
        assert catalog_search.search_catalogs("Example University", "Computing", "Triennale") == []
        assert not finished.is_set()
    finally:
        finished.set()


def test_official_master_plan_label_overrides_bachelor_search_context(monkeypatch):
    monkeypatch.setattr(catalog_search, "university_domain", lambda _: "example.edu")
    root = "https://example.edu/"
    bachelor, master = root + "bsc-computing", root + "study-plan.pdf"
    html = (f'<div id="web"><ol><li><a href="{bachelor}">BSc Computing</a></li>'
            f'<li><a href="{master}">Bachelor Computing downloads</a></li></ol></div>')
    monkeypatch.setattr(catalog_search.requests, "get",
                        lambda *args, **kwargs: SimpleNamespace(raise_for_status=lambda: None, text=html))
    monkeypatch.setattr(catalog_search, "catalog_links",
                        lambda url, domain: [(master, "Master study plan")] if url == bachelor else [])
    labels = {}
    assert set(catalog_search.search_catalogs("University", "Computing", "Triennale", source_labels=labels)) == {bachelor, master}
    assert labels[master] == "Master study plan"


@pytest.mark.parametrize("anchor, expected_shared", [("Master study plan", True), ("Master’s-only study plan", False)])
def test_shared_catalog_survives_an_opposite_degree_anchor(monkeypatch, anchor, expected_shared):
    monkeypatch.setattr(catalog_search, "university_domain", lambda _: "example.edu")
    root = "https://example.edu/"
    bachelor, catalog = root + "bsc-computing", root + "study-plan.pdf"
    html = (f'<div id="web"><ol><li><a href="{bachelor}">BSc Computing</a></li>'
            f'<li><a href="{catalog}">Computing Bachelor and Master study plan</a></li></ol></div>')
    monkeypatch.setattr(catalog_search.requests, "get",
                        lambda *args, **kwargs: SimpleNamespace(raise_for_status=lambda: None, text=html))
    monkeypatch.setattr(catalog_search, "catalog_links",
                        lambda url, domain: [(catalog, anchor)] if url == bachelor else [])
    labels = {}
    assert catalog_search.search_catalogs("University", "Computing", "Triennale", source_labels=labels)[0] == catalog
    assert labels[catalog] == ("Computing Bachelor and Master study plan" if expected_shared else anchor)


def test_shared_catalog_level_is_not_overridden_by_links_to_a_section(monkeypatch):
    monkeypatch.setattr(catalog_search, "university_domain", lambda _: "example.edu")
    root = "https://example.edu/"
    bachelor, catalog = root + "bsc-computing", root + "computing-study-plan"
    html = (f'<div id="web"><ol><li><a href="{bachelor}">BSc Computing</a></li>'
            f'<li><a href="{catalog}">Computing Bachelor and Master study plan</a></li></ol></div>')
    monkeypatch.setattr(catalog_search.requests, "get",
                        lambda *args, **kwargs: SimpleNamespace(raise_for_status=lambda: None, text=html))

    def download(url, *_):
        href = catalog + "#master" if url == bachelor else "#master"
        body = f'<a href="{href}">Master’s-only study plan</a>' if url in {bachelor, catalog} else ""
        return body.encode(), "text/html", "utf-8", url

    monkeypatch.setattr("extractor._download", download)
    results = catalog_search.search_catalogs("University", "Computing", "Triennale")
    assert catalog in results
    assert all("#" not in url for url in results)


def test_requested_degree_section_supplies_catalog_context_for_linked_pdfs(monkeypatch):
    root = "https://example.edu/"
    overview, catalog, pdf = root + "bsc-computing", root + "details", root + "123.pdf"
    html = f'<div id="web"><ol><li><a href="{overview}">BSc Computing</a></li></ol></div>'
    monkeypatch.setattr(catalog_search, "university_domain", lambda _: "example.edu")
    monkeypatch.setattr(catalog_search.requests, "get",
                        lambda *args, **kwargs: SimpleNamespace(raise_for_status=lambda: None, text=html))
    monkeypatch.setattr(catalog_search, "catalog_links", lambda url, _: {
        overview: [(catalog + "#bachelor", "BSc Computing study plan")],
        catalog: [(pdf, "Download")],
    }.get(url, []))
    assert pdf in catalog_search.search_catalogs("University", "Computing", "Triennale")


@pytest.mark.parametrize("target, fragment", [
    ("study-plan.pdf", "page=2"),
    ("study-plan.pdf", "master"),
    ("study-plan", "zoom=100"),
])
def test_document_viewer_fragments_preserve_exclusive_degree_labels(monkeypatch, target, fragment):
    root = "https://example.edu/"
    overview, catalog = root + "bsc-computing", root + target
    html = (f'<div id="web"><ol><li><a href="{overview}">BSc Computing</a></li>'
            f'<li><a href="{catalog}">Computing Bachelor and Master study plan</a></li></ol></div>')
    monkeypatch.setattr(catalog_search, "university_domain", lambda _: "example.edu")
    monkeypatch.setattr(catalog_search.requests, "get",
                        lambda *args, **kwargs: SimpleNamespace(raise_for_status=lambda: None, text=html))
    monkeypatch.setattr(catalog_search, "catalog_links", lambda url, _:
                        [(f"{catalog}#{fragment}", "Master’s-only study plan")] if url == overview else [])
    labels = {}
    assert catalog in catalog_search.search_catalogs("University", "Computing", "Triennale", source_labels=labels)
    assert labels[catalog] == "Master’s-only study plan"


@pytest.mark.parametrize("master_link", [True, False], ids=["master-labelled-shared-pdf", "bachelor-section-download"])
@pytest.mark.parametrize("use_model", [True, False], ids=["model", "fallback"])
def test_home_analysis_uses_course_levels_before_discovery_labels(monkeypatch, master_link, use_model):
    root = "https://example.edu/"
    overview, section, pdf = root + "bsc-computing", root + "details", root + "123.pdf"
    html = f'<div id="web"><ol><li><a href="{overview}">BSc Computing</a></li></ol></div>'
    monkeypatch.setattr(catalog_search, "university_domain", lambda _: "example.edu")
    monkeypatch.setattr(catalog_search.requests, "get",
                        lambda *args, **kwargs: SimpleNamespace(raise_for_status=lambda: None, text=html))
    links = ({overview: [(pdf + "#master", "Master’s-only study plan")]} if master_link else {
        overview: [(section + "#bachelor", "BSc Computing study plan")],
        section: [(pdf, "Download")],
    })
    monkeypatch.setattr(catalog_search, "catalog_links", lambda url, _: links.get(url, []))
    catalog = CatalogText("Computing", [
        ("MSc Computing", "Databases", "6", "DB1", "BSc"),
        ("BSc Computing", "Advanced Databases", "9", "DB2", "MSc"),
        ("" if master_link else "MSc Computing", "Unlabelled Seminar", "3", "SEM", ""),
        ("BSc Computing", "Algorithms", "4", "ALG", ""),
    ])
    monkeypatch.setattr("app.extract_from_url", lambda url: catalog if url == pdf else "")

    def complete(*_):
        if not use_model:
            raise ai_client.CompletionUnavailable()
        return """{"courses":[{"nome":"Databases","codice":"DB1","ciclo":"Master","fonte":0},
            {"nome":"Advanced Databases","codice":"DB2","ciclo":"Bachelor","fonte":0},
            {"nome":"Unlabelled Seminar","codice":"SEM","fonte":0},
            {"nome":"Algorithms","codice":"ALG","fonte":0}]}"""

    monkeypatch.setattr("analyzer.get_completion", complete)
    client = app.test_client()
    session = {"session_id": client.post("/api/session/new").json["session_id"]}
    university = client.post("/api/university/add", json={
        **session, "name": "University", "type": "home", "program": "Computing", "level": "Triennale",
    }).json["university_id"]
    response = client.post("/api/analyze", json={**session, "university_id": university}).json
    assert response["discovered_sources"] == [pdf]
    assert {(row["nome"], row["ciclo"], row["crediti"]) for row in response["courses"]} == {
        ("Databases", "Triennale", 6), ("Algorithms", "Triennale", 4),
    }


def test_scoped_structured_rows_do_not_need_model_json(monkeypatch):
    def unexpected(*args):
        pytest.fail("The official structured course rows do not need a model call")

    monkeypatch.setattr("analyzer.get_completion", unexpected)
    eligible = "BSc Computer Science and Engineering\nOnly available to exchange students in this faculty."
    catalog = CatalogText("Exchange catalog", [
        (eligible, "Reasoning & Logic", "5", "X11", "BSc"),
        (eligible, "Linear Algebra", "5", "X13", "BSc"),
        ("BSc Electrical Engineering", "Unrelated Course", "4", "EE1", "BSc"),
    ])
    rows = extract_courses([("https://docs.example.edu/catalog.pdf", catalog)],
                           "Another University", "Ingegneria Informatica", "Triennale", abroad=True)
    assert [(row["codice"], row["nome"], row["crediti"]) for row in rows] == [
        ("X11", "Reasoning & Logic", 5), ("X13", "Linear Algebra", 5),
    ]
    assert all("Only available to" in row["descrizione"] for row in rows)


def test_incomplete_structured_rows_are_merged_with_model_extraction(monkeypatch):
    heading = "BSc Computing"
    text = CatalogText(f"{heading}\nDatabases\nDistributed\nSystems",
                       [(heading, "Databases", "6", "DB1", "BSc")], {heading})
    monkeypatch.setattr("analyzer.get_completion", lambda *_: """{"courses":[
        {"nome":"Distributed Systems","codice":"DS2","crediti":5,"fonte":0}]}""")
    rows = extract_courses([("catalog", text)], "University", "Computing", "Triennale", abroad=True)
    assert [(row["nome"], row["crediti"]) for row in rows] == [("Databases", 6), ("Distributed Systems", 5)]


def test_subject_section_of_exchange_guide_keeps_credit_and_does_not_infer_degree(monkeypatch):
    monkeypatch.setattr("analyzer.get_completion", lambda *_: pytest.fail("Structured guide reached the model"))
    context = "Courses for Exchange Students\nComputing"
    catalog = CatalogText("Exchange guide", [
        (context, "Data Management", "6", "DB1", ""),
        (context + "\nMaster's Thesis", "Master's Thesis Computing", "24", "MT1", ""),
        ("Courses for Exchange Students\nChemistry", "Chemistry", "4", "CH1", ""),
    ])
    rows = extract_courses([("guide", catalog)], "University", "Computing", "Triennale", abroad=True)
    assert [(row["nome"], row["crediti"], row["ciclo"]) for row in rows] == [("Data Management", 6, "N/D")]


def test_verified_study_plan_fills_missing_credits(monkeypatch):
    monkeypatch.setattr("analyzer.get_completion",
                        lambda *_: '{"courses":[{"nome":"Analisi matematica 1","crediti":0,"fonte":0}]}')
    rows = extract_courses([("official plan", "Analisi matematica 1 | 12 CFU"),
                            ("overview", "Analisi matematica 1")], "Università di Padova")
    assert rows[0]["crediti"] == 12
    assert list(csv.DictReader(StringIO(courses_to_csv(rows, "Padova"))))[0]["crediti"] == "12"


def test_missing_credits_require_same_source_and_course_code(monkeypatch):
    primary = CatalogText("Analysis and Algebra", [
        ("", "Analysis", "12", "AN1", ""), ("", "Algebra", "6", "ALG", ""),
    ])
    secondary = CatalogText("Analysis", [("", "Analysis", "9", "AN2", "")])
    monkeypatch.setattr("analyzer.get_completion", lambda *_: """{"courses":[
        {"nome":"Analysis","codice":"AN2","fonte":0},{"nome":"Analysis","codice":"AN1","fonte":1},
        {"nome":"Algebra","codice":"ALG","fonte":0}]}""")
    rows = extract_courses([("primary", primary), ("secondary", secondary)], "University")
    assert [row["crediti"] for row in rows] == [0, 0, 6]


def test_home_excerpt_prioritizes_course_rows_over_long_administrative_sections(monkeypatch):
    def complete(prompt, system):
        assert "DB1 | Databases | 6 CFU" in prompt[:3000]
        return '{"courses":[{"nome":"Databases","codice":"DB1","fonte":0}]}'

    monkeypatch.setattr("analyzer.get_completion", complete)
    catalog = CatalogText("Regulations\n" + "Administrative information\n" * 1000,
                          [("", "Databases", "6", "DB1", "")])
    courses = extract_courses([("catalog", catalog)], "University", "Computing", "Triennale")
    assert [(course["nome"], course["crediti"]) for course in courses] == [("Databases", 6)]


def test_auto_discovery_optional_sources_and_pdf(monkeypatch, tmp_path):
    names = {"Home University": "home.example.edu", "Abroad University": "abroad.example.edu"}
    queries = []
    model_calls = []

    def search_response(url, *, params, **kwargs):
        if "ror.org" in url:
            name = params["query"]
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"items": [{
                "names": [{"value": name}],
                "links": [{"type": "website", "value": f"https://{names[name]}"}],
            }]})
        query = params["p"]
        queries.append(query)
        domain = query.split()[0].removeprefix("site:")
        return SimpleNamespace(raise_for_status=lambda: None, text=f"""
            <div id="web"><ol>
              <li><a href="https://{domain}/catalog">Catalog</a></li>
              {"<li><a href='https://home.example.edu/lauree-magistrali/computing'>Computing</a></li>"
               if "home.example.edu" == domain else ""}
            </ol></div>
        """)

    def completion_response(url, *, json, **kwargs):
        assert "headers" not in kwargs
        prompt = json["messages"][-1]["content"]
        model_calls.append(prompt)
        text = '{"matches":[{"casa":0,"estero":0,"similarita":91,"motivazione":"SQL in both"}]}'
        if "Università:" in prompt:
            text = '{"courses":[{"nome":"Databases","crediti":6,"fonte":0}]}'
            if "Physics" in prompt:
                text = ('{"courses":[{"nome":"Databases","crediti":6,"fonte":2},'
                        '{"nome":"Physics","crediti":5,"fonte":0},{"nome":"Statistics","crediti":4,"fonte":1}]}')
        return SimpleNamespace(raise_for_status=lambda: None,
                               json=lambda: {"choices": [{"message": {"content": text}}]})

    monkeypatch.setattr(ai_client.config, "COMPLETION_URL", "http://model.example")
    monkeypatch.setattr(catalog_search.requests, "get", search_response)
    monkeypatch.setattr(catalog_search, "catalog_links", lambda *args: [])
    monkeypatch.setattr(ai_client.requests, "post", completion_response)
    monkeypatch.setattr("app.extract_from_url", lambda url: "Catalog\nDatabases")
    monkeypatch.setattr("app.OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr("app.UPLOAD_DIR", str(tmp_path))
    client = app.test_client()
    assert client.get("/api/config").json == {"threshold": 60}
    session_id = client.post("/api/session/new", json={}).json["session_id"]

    def post(route, **fields):
        response = client.post(f"/api/{route}", json={"session_id": session_id, **fields})
        assert response.status_code == 200, response.get_data(as_text=True)
        return response.json

    home = post("university/add", name="Home University", type="home",
                program="Computing", level="Triennale", year="2")["university_id"]
    abroad = post("university/add", name="Abroad University", type="abroad")["university_id"]

    home_analysis = post("analyze", university_id=home)
    assert home_analysis["discovered_sources"] == ["https://home.example.edu/catalog",
                                                    "https://home.example.edu/lauree-magistrali/computing"]
    assert home_analysis["course_count"] == 1
    assert post("analyze", university_id=abroad)["course_count"] == 1
    post("source/add_text", university_id=abroad, text="Physics - 5 ECTS")
    assert client.post("/api/source/upload_file", data={
        "session_id": session_id, "university_id": abroad,
        "file": (BytesIO(b"Statistics - 4 ECTS"), "courses.txt"),
    }).status_code == 200
    assert post("analyze", university_id=abroad)["course_count"] == 3
    assert any("Computing piano di studi insegnamenti Triennale" in query for query in queries)
    assert any("Computing Bachelor exchange" in query for query in queries)
    assert any("anno: 2" in prompt for prompt in model_calls)
    assert any("Databases" in prompt for prompt in model_calls)

    matches = post("match", home_id=home, abroad_id=abroad)
    assert matches["match_count"] == 1
    assert matches["matches"][0]["corso_estero"] == "Databases"
    pdf = client.post("/api/match/download_pdf", json={"session_id": session_id, "match_key": matches["match_key"]})
    assert pdf.status_code == 200
    assert pdf.data.startswith(b"%PDF")


def test_anonymous_endpoint_respects_its_free_rate_limit(monkeypatch):
    now = [100.0]
    calls = []
    monkeypatch.setattr(ai_client.config, "COMPLETION_URL", ai_client.config.POLLINATIONS_URL)
    monkeypatch.setattr(ai_client, "_next_pollinations_request", 0)
    monkeypatch.setattr(ai_client, "monotonic", lambda: now[0])
    monkeypatch.setattr(ai_client, "sleep", lambda delay: now.__setitem__(0, now[0] + delay))

    def complete(*args, **kwargs):
        calls.append(now[0])
        return SimpleNamespace(raise_for_status=lambda: None,
                               json=lambda: {"choices": [{"message": {"content": "OK"}}]})

    monkeypatch.setattr(ai_client.requests, "post", complete)
    assert ai_client.get_completion("One") == ai_client.get_completion("Two") == "OK"
    assert calls == [100, 146]


@pytest.mark.parametrize("status, headers, payload, second_at", [
    (402, {}, {"error": {"code": "FREE_LIMIT", "message": "Retry after 50s"}}, 151),
    (429, {"Retry-After": "48"}, {}, 149),
    (200, {}, {"choices": [{"message": {"content": ""}}]}, 146),
])
def test_anonymous_completion_recovers_once(monkeypatch, status, headers, payload, second_at):
    now = [100.0]
    call_times = []
    monkeypatch.setattr(ai_client.config, "COMPLETION_URL", ai_client.config.POLLINATIONS_URL)
    monkeypatch.setattr(ai_client, "_next_pollinations_request", 0)
    monkeypatch.setattr(ai_client, "monotonic", lambda: now[0])
    monkeypatch.setattr(ai_client, "sleep", lambda delay: now.__setitem__(0, now[0] + delay))

    def complete(*args, **kwargs):
        call_times.append(now[0])
        if len(call_times) == 1:
            response = requests.Response()
            response.status_code = status
            response.headers.update(headers)
            response.json = lambda: payload
            return response
        return SimpleNamespace(raise_for_status=lambda: None,
                               json=lambda: {"choices": [{"message": {"content": "OK"}}]})

    monkeypatch.setattr(ai_client.requests, "post", complete)
    assert ai_client.get_completion("Catalog") == "OK"
    assert call_times == [100, second_at]


@pytest.mark.parametrize("initial", ['{"courses":[]}', '{"courses":', '{"courses":[{"nome":"Invented","fonte":0}]}'])
def test_empty_or_unusable_extraction_retries_primary_catalog(monkeypatch, initial):
    prompts = []

    def complete(prompt, system):
        prompts.append(prompt)
        if len(prompts) == 1:
            return initial
        return '{"courses":[null,{"nome":"Databases","fonte":0}]}'

    monkeypatch.setattr("analyzer.get_completion", complete)
    courses = extract_courses([("primary", "Databases"), ("secondary", "Admissions")], "University")
    assert [(c["nome"], c["fonte"]) for c in courses] == [("Databases", "primary")]
    assert "Admissions" in prompts[0] and "Admissions" not in prompts[1]


def test_invalid_catalog_json_retries_smaller_line_bounded_excerpt(monkeypatch):
    prompts = []

    def complete(prompt, system):
        prompts.append(prompt)
        return '{"courses":' if len(prompts) == 1 else '{"courses":[{"nome":"Databases","fonte":0}]}'

    monkeypatch.setattr("analyzer.get_completion", complete)
    rows = extract_courses([("catalog", "Databases\n" + "Catalog information\n" * 500)], "University")
    assert [row["nome"] for row in rows] == ["Databases"]
    assert len(prompts[1]) < len(prompts[0]) / 2
    assert prompts[1].rstrip().endswith("Catalog information")


@pytest.mark.parametrize("structured", [False, True])
def test_successful_short_retry_preserves_unseen_fallback_rows(monkeypatch, structured):
    rows = [("Databases", "6", "DB1"), ("Omitted by model", "4", "OM1")]
    rows += [(f"Course with a long catalogue description {i}", "3", f"C{i}") for i in range(100)]
    rows.append(("Operating Systems", "5", "OS1"))
    if structured:
        catalog = CatalogText("Computing study plan", [("", *row, "") for row in rows])
    else:
        catalog = "\n".join(f"{name} - {credits} ECTS" for name, credits, _ in rows)
    responses = iter([
        '{"courses":',
        '{"courses":[{"nome":"Databases","crediti":6,"fonte":0'
        + (',"codice":"DB1"' if structured else '') + '}]}',
    ])

    def complete(prompt, system):
        response = next(responses)
        if response.endswith("]}"):
            assert "Omitted by model" in prompt and "Operating Systems" not in prompt
        return response

    monkeypatch.setattr("analyzer.get_completion", complete)
    result = {course["nome"]: course["crediti"] for course in extract_courses([("catalog", catalog)], "University")}
    assert result["Databases"] == 6
    assert result["Operating Systems"] == 5
    assert "Omitted by model" not in result


@pytest.mark.parametrize("qualifier", ["", "visiting ", "foreign ", "incoming international "])
def test_unseen_exchange_fallback_rows_respect_structured_exclusion_notes(monkeypatch, qualifier):
    heading = "BSc Computing"
    catalog = CatalogText(
        f"{heading}\nDatabases\n" + "Catalog information\n" * 500
        + "Restricted course | 6 CFU\nOther course | 5 CFU",
        [(heading + f"\nNot open to {qualifier}exchange students.", "Restricted course", "6", "RC1", "BSc")],
    )
    responses = iter(['{"courses":', '{"courses":[{"nome":"Databases","fonte":0}]}'])
    monkeypatch.setattr("analyzer.get_completion", lambda *_: next(responses))
    rows = extract_courses([("guide", catalog)], "University", "Computing", "Triennale", abroad=True)
    assert [row["nome"] for row in rows] == ["Databases", "Other course"]


def test_unseen_exchange_fallback_ignores_other_degree_exclusions(monkeypatch):
    catalog = CatalogText(
        "BSc Computing\nDatabases\n" + "Catalog information\n" * 500
        + "Shared course | 5 CFU\nMSc Computing\nShared course | 6 CFU",
        [("MSc Computing\nNot open to exchange students.", "Shared course", "6", "SC1", "MSc")],
    )
    responses = iter(['{"courses":', '{"courses":[{"nome":"Databases","fonte":0}]}'])
    monkeypatch.setattr("analyzer.get_completion", lambda *_: next(responses))
    rows = extract_courses([("guide", catalog)], "University", "Computing", "Triennale", abroad=True)
    assert [(row["nome"], row["crediti"]) for row in rows] == [("Databases", 0), ("Shared course", 5)]


@pytest.mark.parametrize("note", [
    "Not available online. Exchange students may enroll.",
    "Not available online, but exchange students may enroll.",
    "Not available online for exchange students.",
    "Not open to students except exchange students.",
    "Not open to other than exchange students.",
    "Not open to only visiting exchange students.",
])
def test_exchange_notes_do_not_treat_other_restrictions_as_exclusions(monkeypatch, note):
    catalog = CatalogText("BSc Computing", [("BSc Computing\n" + note, "Databases", "6", "DB1", "BSc")])
    monkeypatch.setattr("analyzer.get_completion", lambda *_: pytest.fail("Eligible structured row lost"))
    rows = extract_courses([("guide", catalog)], "University", "Computing", "Triennale", abroad=True)
    assert [row["nome"] for row in rows] == ["Databases"]


def test_exchange_fallback_preserves_codes_when_checking_modeled_rows(monkeypatch):
    catalog = CatalogText(
        "Core1 | Shared title | 6 ECTS\nDatabases\nAlgorithms | 4 CFU\n" + "Guide information\n" * 500,
        [("", "Shared title", "6", "Core1", ""), ("", "Shared title", "6", "Core2", ""),
         ("", "Algorithms", "4", "AL1", "")],
    )
    responses = iter(['{"courses":', '{"courses":[{"nome":"Databases","fonte":0}]}'])
    monkeypatch.setattr("analyzer.get_completion", lambda *_: next(responses))
    rows = extract_courses([("guide", catalog)], "University", "Computing", "Triennale", abroad=True)
    assert [(row["nome"], row.get("codice")) for row in rows] == [("Databases", None), ("Shared title", "Core2")]


def test_exchange_coverage_preserves_unseen_credit_variants(monkeypatch):
    catalog = CatalogText(
        "DB1 | Databases | 6.5 ECTS\nAlgorithms\n" + "Guide information\n" * 500,
        [("", "Databases", "6,5", "DB1", ""), ("", "Databases", "9", "DB1", "")],
    )
    responses = iter(['{"courses":', '{"courses":[{"nome":"Algorithms","fonte":0}]}'])
    monkeypatch.setattr("analyzer.get_completion", lambda *_: next(responses))
    rows = extract_courses([("guide", catalog)], "University", "Computing", "Triennale", abroad=True)
    assert [(row["nome"], row["crediti"]) for row in rows] == [("Algorithms", 0), ("Databases", 9)]


def test_exchange_coverage_matches_unknown_codes_and_credits_by_normalized_title(monkeypatch):
    catalog = CatalogText(
        "DATA SCIENCE\nAlgorithms\n" + "Guide information\n" * 500,
        [("", "Data–Science", "", "", ""), ("", "Unseen course", "", "", "")],
    )
    responses = iter(['{"courses":', '{"courses":[{"nome":"Algorithms","fonte":0}]}'])
    monkeypatch.setattr("analyzer.get_completion", lambda *_: next(responses))
    rows = extract_courses([("guide", catalog)], "University", "Computing", "Triennale", abroad=True)
    assert [row["nome"] for row in rows] == ["Algorithms", "Unseen course"]


def test_retry_uses_a_different_advertised_anonymous_model(monkeypatch):
    ai_client._other_anonymous_model.cache_clear()
    monkeypatch.setattr(ai_client.config, "COMPLETION_URL", ai_client.config.POLLINATIONS_URL)
    monkeypatch.setattr(ai_client.config, "COMPLETION_MODEL", "alias")
    monkeypatch.setattr(ai_client.requests, "get", lambda *a, **kw: SimpleNamespace(raise_for_status=lambda: None,
                        json=lambda: [{"name": "first", "aliases": ["alias"], "tier": "anonymous"},
                                      {"name": "paid", "tier": "paid"},
                                      {"name": "second", "tier": "anonymous"}]))
    monkeypatch.setattr("analyzer.alternative_anonymous_model", ai_client.alternative_anonymous_model)
    calls = []

    def complete(prompt, system, model=""):
        calls.append(model)
        if not model:
            raise ai_client.CompletionPayloadError()
        return '{"courses":[{"nome":"Databases","fonte":0}]}'

    monkeypatch.setattr("analyzer.get_completion", complete)
    try:
        assert [row["nome"] for row in extract_courses([("catalog", "Databases")], "University")] == ["Databases"]
        assert calls == ["", "second"]
    finally:
        ai_client._other_anonymous_model.cache_clear()


@pytest.mark.parametrize("prefix", ["=", "+", "-", "@", "\t", "\r"])
def test_course_csv_neutralizes_formula_cells(prefix):
    title = prefix + "1+2"
    rows = list(csv.DictReader(StringIO(courses_to_csv([{"nome": title, "crediti": 5}], "University"))))
    assert rows[0]["nome"] == "'" + title
    assert rows[0]["crediti"] == "5"


@pytest.mark.parametrize("title", ["Αλγόριθμοι", "Алгоритмы"])
def test_course_extraction_grounds_non_latin_titles(monkeypatch, title):
    monkeypatch.setattr("analyzer.get_completion",
                        lambda *_: '{"courses":[{"nome":"' + title + '","fonte":0}]}')
    courses = extract_courses([("catalog", title.upper())], "University")
    assert [course["nome"] for course in courses] == [title]


@pytest.mark.parametrize("response, expected", [
    ('{"courses":[{"nome":"Databases","fonte":0}]}', ["Databases"]),
    ('{"courses":[]}', []),
])
def test_extraction_does_not_restore_courses_excluded_by_model(monkeypatch, response, expected):
    monkeypatch.setattr("analyzer.get_completion", lambda *_: response)
    courses = extract_courses([("catalog", "Databases"), ("ineligible", "Physics - 6 ECTS")], "University")
    assert [course["nome"] for course in courses] == expected


def test_empty_single_source_result_does_not_cover_unanalyzed_sources(monkeypatch):
    responses = iter(['{"courses":[{"nome":"Invented","fonte":0}]}'] + ['{"courses":[]}'] * 2)
    monkeypatch.setattr("analyzer.get_completion", lambda *_: next(responses))
    courses = extract_courses([("first", "Physics - 6 ECTS"), ("second", "History - 4 ECTS"),
                               ("third", "Databases - 9 ECTS")], "University")
    assert [(course["nome"], course["fonte"]) for course in courses] == [("Databases", "third")]


@pytest.mark.parametrize("response", [
    '{"matches":[]}',
    '{"matches":[{"casa":0,"estero":0,"similarita":20,"motivazione":"Different syllabi"}]}',
])
def test_semantic_match_rejection_is_not_overridden_by_identical_titles(monkeypatch, response):
    monkeypatch.setattr("analyzer.get_completion", lambda *_: response)
    assert find_matches([{"nome": "Physics"}], "Home", [{"nome": "Physics"}], "Abroad", 60) == []


def test_title_matching_only_covers_pairs_outside_the_semantic_sample(monkeypatch):
    courses = [{"nome": "Physics"}] * 40
    monkeypatch.setattr("analyzer.get_completion", lambda *_: '{"matches":[]}')
    matches = find_matches(courses + [{"nome": "Statistics"}], "Home",
                           [{"nome": "Statistics"}, *courses], "Abroad", 100)
    assert {m["corso_casa"] for m in matches} == {"Physics", "Statistics"}
    assert len(matches) == 41


@pytest.mark.parametrize("level, own", [("Triennale", "bachelor"), ("Magistrale", "master")])
def test_discovery_keeps_catalogs_for_both_degree_levels(monkeypatch, level, own):
    monkeypatch.setattr(catalog_search, "university_domain", lambda _: "example.edu")
    monkeypatch.setattr(catalog_search, "catalog_links", lambda *args: [])
    html = """<div id="web"><ol>
      <li><a href="https://example.edu/both">Bachelor and Master course catalog</a></li>
      <li><a href="https://example.edu/bachelor">Bachelor course catalog</a></li>
      <li><a href="https://example.edu/master">Master course catalog</a></li>
    </ol></div>"""
    monkeypatch.setattr(catalog_search.requests, "get",
                        lambda *args, **kwargs: SimpleNamespace(raise_for_status=lambda: None, text=html))
    assert catalog_search.search_catalogs("University", "", level) == [
        "https://example.edu/both", f"https://example.edu/{own}",
        f"https://example.edu/{'master' if own == 'bachelor' else 'bachelor'}",
    ]


def test_same_title_courses_with_different_credits_or_codes_are_distinct(monkeypatch):
    monkeypatch.setattr("analyzer.get_completion", lambda *_: """{"courses":[
        {"nome":"Physics","crediti":6,"codice":"P101","fonte":0},
        {"nome":"Physics","crediti":9,"codice":"P101","fonte":0},
        {"nome":"Physics","crediti":6,"codice":"P102","fonte":0},
        {"nome":"Physics","crediti":6,"codice":"P101","fonte":0}
    ]}""")
    courses = extract_courses([("catalog", "Physics P101 P102")], "University")
    assert [(c["crediti"], c["codice"]) for c in courses] == [(6, "P101"), (9, "P101"), (6, "P102")]


def test_course_codes_are_preserved_in_csv_and_match_results(monkeypatch):
    monkeypatch.setattr("analyzer.get_completion",
                        lambda *_: '{"matches":[{"casa":0,"estero":0,"similarita":80}]}')
    home = [{"nome": "Physics", "codice": "P101"}]
    abroad = [{"nome": "Physics", "codice": "PHY2"}]
    exported = list(csv.DictReader(StringIO(courses_to_csv(home, "Home"))))
    assert exported[0]["codice"] == "P101"
    match, = find_matches(home, "Home", abroad, "Abroad", 60)
    assert (match["codice_casa"], match["codice_estero"]) == ("P101", "PHY2")


@pytest.mark.parametrize("catalog", ["Physics - 7.5 ECTS", "Physics - 7,5 CFU",
                                    "nome,crediti\nPhysics,\"7,5\"", "nome,crediti\nPhysics,7.5"])
def test_fallback_preserves_fractional_credits_in_csv(monkeypatch, catalog):
    monkeypatch.setattr(ai_client.config, "COMPLETION_URL", "")
    courses = extract_courses([("catalog", catalog)], "University")
    assert [course["crediti"] for course in courses] == [7.5]
    exported = list(csv.DictReader(StringIO(courses_to_csv(courses, "University"))))
    assert exported[0]["crediti"] == "7.5"


def test_extraction_tries_next_source_when_primary_is_unusable(monkeypatch):
    prompts = []

    def complete(prompt, system):
        prompts.append(prompt)
        if len(prompts) < 3:
            return '{"courses":[]}'
        return '{"courses":[{"nome":"Databases","fonte":0}]}'

    monkeypatch.setattr("analyzer.get_completion", complete)
    courses = extract_courses([("primary", "Admissions"), ("secondary", "Databases")], "University")
    assert [(c["nome"], c["fonte"]) for c in courses] == [("Databases", "secondary")]
    assert "Admissions" not in prompts[2] and "Databases" in prompts[2]
