from concurrent.futures import ThreadPoolExecutor
import unicodedata
from urllib.parse import unquote, urlsplit

import requests
from bs4 import BeautifulSoup
from extractor import catalog_links

EXCHANGE_SUBJECTS = {
    "ingegneria informatica": ("Computer Engineering", "Computer Science"),
}
CATALOG_TERMS = (
    "piano di studi", "piani di studio", "percorso formativo", "study plan", "course catalog",
    "course list", "exchange students courses", "exchange courses", "courses for exchange",
    "insegnamenti", "curriculum", "program guide", "study guide", "programme guide", "onderwijsaanbod",
)
NAVIGATION_TERMS = (
    "exchange", "incoming", "international", "education", "admission", "didattica",
    "corsi di laurea", "programmes", "programs", "bachelor", "studies", "studiare",
    "formazione", "onderwijs", "mobilita",
)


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


def _is_pdf(url):
    return urlsplit(url).path.lower().endswith(".pdf")


def _follow_catalog_links(domain, results, rank, wrong_level, abroad):
    root = f"https://{domain}/"
    visited = set()
    frontier = []
    for url, title in sorted(results.items(), key=rank, reverse=True):
        if not _is_pdf(url) and not wrong_level((url, title)):
            frontier.append(url)
    localized = [f"https://www.{domain}/{lang}/" for lang in ("en", "english")] if abroad else []
    frontier = list(dict.fromkeys([*frontier[:3], root, *localized]))

    def read(url):
        try:
            return catalog_links(url, domain)
        except (requests.RequestException, OSError, ValueError):
            return []

    def navigation_rank(item):
        label = normalized(" ".join(item))
        return rank(item) + (4 if abroad and any(term in label for term in
                            ("incoming", "admission", "exchange", "student mobility")) else 0)

    with ThreadPoolExecutor(max_workers=6) as pool:
        for _ in range(4):
            if not frontier:
                break
            visited.update(frontier)
            next_pages = {}
            for parent, links in zip(frontier, pool.map(read, frontier)):
                parent_label = results.get(parent, "")
                parent_is_catalog = any(term in normalized(unquote(parent) + " " + parent_label)
                                        for term in CATALOG_TERMS)
                for url, title in links:
                    label = normalized(unquote(url) + " " + title)
                    is_catalog = any(term in label for term in CATALOG_TERMS)
                    pdf = _is_pdf(url)
                    catalog_pdf = pdf and parent_is_catalog
                    if (url in visited or wrong_level((url, title)) or
                            not (is_catalog or catalog_pdf or any(term in label for term in NAVIGATION_TERMS))):
                        continue
                    if is_catalog or catalog_pdf:
                        context = f"{parent_label} {unquote(parent)}" if pdf else ""
                        results.setdefault(url, f"{title} {context}".strip())
                    if not pdf:
                        next_pages.setdefault(url, title)
            frontier = [url for url, _ in sorted(next_pages.items(), key=navigation_rank, reverse=True)[:6]]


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
        documents = "percorso formativo CFU" if level in {"Triennale", "Magistrale"} else "course catalogue credits"
        queries = [f"{reference} {program} {terms} {level}", f'{reference} "{program}" {documents} filetype:pdf']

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
        text = normalized(title + " " + unquote(url))
        words = set(text.split())
        subject = max(sum(word in words for word in normalized(name).split() if len(word) > 2)
                      for name in subjects)
        catalog = any(term in text for term in CATALOG_TERMS)
        guidance = any(term in text for term in ("istruzioni", "factsheet", "research"))
        pdf_catalog = catalog and _is_pdf(url)
        exchange = abroad and "exchange" in words
        return 3 * subject + 3 * catalog - 4 * guidance + 3 * pdf_catalog + 2 * exchange

    if domain:
        _follow_catalog_links(domain, results, rank, wrong_home_level, abroad)
    candidates = [item for item in results.items() if not wrong_home_level(item)]
    return [url for url, _ in sorted(candidates, key=rank, reverse=True)[:limit]]
