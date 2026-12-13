from types import SimpleNamespace

import pytest
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Table

import extractor


def test_pdf_study_plan_keeps_credits_aligned_with_multiline_titles(tmp_path):
    path = tmp_path / "study-plan.pdf"
    table = Table([["Nome insegnamento", "CFU"], ["Analisi\nmatematica 1", "12"]],
                  style=[("GRID", (0, 0), (-1, -1), 1, colors.black)])
    SimpleDocTemplate(str(path)).build([table])
    assert "Analisi matematica 1 | 12 CFU" in extractor.extract_from_pdf(path)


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
