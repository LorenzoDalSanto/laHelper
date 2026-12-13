import unicodedata
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

EXCHANGE_SUBJECTS = {
    "ingegneria informatica": ("Computer Engineering", "Computer Science"),
}
OFFICIAL_STUDY_PLANS = {
    ("universita di padova", "ingegneria informatica", "triennale"):
        "https://dataweb.unipd.it/data/current/corso/IN2912/percorso_formativo.pdf",
}
OFFICIAL_EXCHANGE_INDEXES = {
    "tu delft": "https://www.tudelft.nl/en/education/admission-and-application/exchange-students/courses",
}


def normalized(text):
    text = unicodedata.normalize("NFKD", text.casefold())
    return " ".join("".join(c if c.isalnum() else " " for c in text
                           if not unicodedata.category(c).startswith("M")).split())


def parse_search_results(html, domain=""):
    soup = BeautifulSoup(html, "html.parser")
    results = {}
    for link in soup.select("#web ol li > a[href], .Algo .sw-Card__title > a[href]"):
        url = link["href"]
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.scheme not in {"http", "https"} or not host:
            continue
        if domain and host != domain and not host.endswith("." + domain):
            continue
        results.setdefault(url, link.get_text(" ", strip=True))
    return list(results.items())


def university_domain(name):
    response = requests.get("https://api.ror.org/v2/organizations", params={"query": name}, timeout=8)
    response.raise_for_status()
    for organization in response.json().get("items", []):
        if any(normalized(n["value"]) == normalized(name) for n in organization["names"]):
            for link in organization["links"]:
                if link["type"] == "website":
                    return (urlsplit(link["value"]).hostname or "").removeprefix("www.")
    return ""


def _exchange_catalogs(index, subjects):
    try:
        response = requests.get(index, timeout=8, allow_redirects=False)
        if response.status_code != 200:
            return {}
    except requests.RequestException:
        return {}
    domain = urlsplit(index).hostname.removeprefix("www.")
    terms = [set(normalized(name).split()) for name in subjects if normalized(name)]
    catalogs = {}
    for link in BeautifulSoup(response.text, "html.parser").select("a[href]"):
        url = urljoin(index, link["href"])
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.scheme != "https" or not (host == domain or host.endswith("." + domain)):
            continue
        title = link.get_text(" ", strip=True)
        words = set(normalized(title).split())
        if parts.path.lower().endswith(".pdf") and any(subject <= words for subject in terms):
            catalogs.setdefault(url, title)
    return catalogs


def search_catalogs(name, program, level, year="", abroad=False, limit=4):
    try:
        domain = university_domain(name)
    except (requests.RequestException, ValueError, KeyError):
        domain = ""

    reference = f"site:{domain}" if domain else f'"{name}"'
    subjects = (program,)
    if abroad:
        subjects = EXCHANGE_SUBJECTS.get(normalized(program), subjects)
        search_level = {"Triennale": "Bachelor", "Magistrale": "Master"}.get(level, level)
        queries = [f"{reference} {subjects[0]} {search_level} exchange course catalog"]
        if subjects[0]:
            queries.append(f"{reference} {subjects[-1]} exchange course list filetype:pdf")
        queries.append(f"{reference} exchange courses")
    else:
        terms = "piano di studi insegnamenti" if level in {"Triennale", "Magistrale"} else "course catalog study plan"
        queries = [f"{reference} {program} {terms} {level}"]

    results = {}
    for query in queries:
        try:
            response = requests.get("https://search.yahoo.co.jp/search", params={"p": " ".join(query.split())},
                                    timeout=10)
            response.raise_for_status()
            for url, title in parse_search_results(response.text, domain):
                results.setdefault(url, title)
        except (requests.RequestException, ValueError):
            continue

    def wrong_home_level(item):
        if abroad:
            return False
        words = normalized(" ".join(item)).split()
        bachelor = any(word.startswith("triennal") or word in {"bachelor", "bsc"} for word in words)
        master = any(word.startswith("magistral") or word in {"master", "msc"} for word in words)
        if normalized(level) in {"triennale", "bachelor"}:
            return master and not bachelor
        if normalized(level) in {"magistrale", "master"}:
            return bachelor and not master
        return False

    def rank(item):
        url, title = item
        text = normalized(title + " " + url)
        words = set(text.split())
        subject = max(sum(word in words for word in normalized(name).split() if len(word) > 2)
                      for name in subjects)
        catalog = any(term in text for term in (
            "piano di studi", "study plan", "course catalog", "course list", "exchange students courses",
            "insegnamenti", "curriculum",
        ))
        guidance = any(term in text for term in ("istruzioni", "factsheet", "research"))
        pdf_catalog = abroad and catalog and urlsplit(url).path.lower().endswith(".pdf")
        return 3 * subject + 2 * catalog - 3 * guidance + 2 * pdf_catalog

    candidates = [item for item in results.items() if not wrong_home_level(item)]
    ranked = [url for url, _ in sorted(candidates, key=rank, reverse=True)]
    if abroad:
        index = OFFICIAL_EXCHANGE_INDEXES.get(normalized(name))
        if index:
            official = _exchange_catalogs(index, subjects)
            ranked = list(dict.fromkeys([*official, *ranked]))
    else:
        plan = OFFICIAL_STUDY_PLANS.get(tuple(map(normalized, (name, program, level))))
        if plan:
            ranked = [plan, *(url for url in ranked if url != plan)]
    return ranked[:limit]
