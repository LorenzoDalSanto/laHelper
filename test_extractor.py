from types import SimpleNamespace

import pytest

import extractor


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
