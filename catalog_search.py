from concurrent.futures import ThreadPoolExecutor, TimeoutError
import re
from time import monotonic
import unicodedata
from urllib.parse import unquote, urldefrag, urlsplit

import requests
from bs4 import BeautifulSoup
from extractor import catalog_links, sitemap_links

EXCHANGE_SUBJECTS = {
    "ingegneria informatica": ("Computer Engineering", "Computing", "ICT Engineering", "Computer Science"),
}
CATALOG_TERMS = (
    "piano di studi", "piani di studio", "percorso formativo", "study plan", "course catalog",
    "course list", "exchange students courses", "exchange courses", "courses for exchange",
    "insegnamenti", "curriculum", "program guide", "study guide", "programme guide", "onderwijsaanbod",
    "offerta formativa", "regolamento corso studi", "regolamento didattico", "course offer",
    "study programme", "course units", "course overview",
)
NAVIGATION_TERMS = (
    "exchange", "incoming", "international", "education", "admission", "didattica",
    "corsi di laurea", "programmes", "programs", "bachelor", "studies", "studiare",
    "formazione", "onderwijs", "mobilita", "application", "erasmus", "corso di studi",
    "cosa studio", "incoming students", "student register",
)
DISCOVERY_BUDGET = 45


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


def _is_section_link(url, fragment):
    return bool(fragment and not _is_pdf(url)
                and not re.match(r"(?:page|zoom|view|viewrect|pagemode|nameddest|toolbar|navpanes|scrollbar)=",
                                 unquote(fragment), re.I))


def _degree_levels(label):
    words = normalized(label).split()
    levels = set()
    if any(word.startswith("triennal") or word in {"bachelor", "bsc"} for word in words):
        levels.add("bachelor")
    if any(word.startswith("magistral") or word in {"master", "msc"} for word in words):
        levels.add("master")
    return levels


def _explicitly_single_degree(title):
    degree = r"(?:bachelor|bsc|master|msc|triennale|magistrale)(?: s)?"
    return bool(re.search(rf"\b(?:{degree} only|only (?:for )?{degree})\b", normalized(title)))


def _follow_catalog_links(domain, results, labels, rank, abroad, subject_match, deadline):
    root = f"https://{domain}/"
    visited = set()
    frontier = [url for url, title in sorted(results.items(), key=rank, reverse=True)
                if not _is_pdf(url)]
    localized = [f"https://www.{domain}/{lang}/" for lang in ("en", "english")] if abroad else []
    if not abroad and not any(subject_match(url) for url in frontier):
        for url in sitemap_links(f"https://www.{domain}/", domain,
                                 subject_match, deadline)[:3]:
            results.setdefault(url, "")
            if not _is_pdf(url):
                frontier.insert(0, url)
    frontier = list(dict.fromkeys([*frontier[:4], root, *localized]))
    context_by_page = {}

    def read(url):
        try:
            return catalog_links(url, domain)
        except (requests.RequestException, OSError, ValueError):
            return []

    def navigation_rank(item):
        label = normalized(" ".join(item))
        exchange = 6 if abroad and any(term in label for term in ("incoming", "exchange", "erasmus")) else 0
        admissions = 3 if abroad and any(term in label for term in ("admission", "application", "register")) else 0
        programme = 4 if not abroad and any(term in label for term in ("corsi di laurea", "corso di studi")) else 0
        programme_detail = 6 if not abroad and any(term in label for term in
                                                   ("regolamento", "cosa studio", "sito del corso")) else 0
        return rank(item) + exchange + admissions + programme + programme_detail

    pool = ThreadPoolExecutor(max_workers=8)
    try:
        for _ in range(9 if abroad else 6):
            remaining = deadline - monotonic()
            if not frontier or remaining <= 0:
                break
            visited.update(frontier)
            next_pages = {}
            for parent, links in zip(frontier, pool.map(read, frontier, timeout=remaining)):
                parent_label = context_by_page.get(parent, results.get(parent, ""))
                parent_is_catalog = any(term in normalized(unquote(parent) + " " + parent_label)
                                        for term in CATALOG_TERMS)
                for target, title in links:
                    url, fragment = urldefrag(target)
                    if url == urldefrag(parent).url:
                        continue
                    section_link = not abroad and _is_section_link(url, fragment)
                    path = unquote(urlsplit(url).path)
                    label = normalized(path + " " + title)
                    if any(term in label for term in ("shibboleth", "login keycloak", "contact form")):
                        continue
                    is_catalog = any(term in label for term in CATALOG_TERMS)
                    pdf = _is_pdf(url)
                    catalog_pdf = pdf and parent_is_catalog
                    is_subject = subject_match(label)
                    academic_link = any(term in label for term in ("corso di studi", "cosa studio", "course offer",
                                                                   "exchange", "incoming", "programme"))
                    if not section_link and (is_catalog or catalog_pdf) and _degree_levels(title):
                        current = labels.get(url, "")
                        if (_explicitly_single_degree(title)
                                or (_degree_levels(current) != {"bachelor", "master"}
                                    and not _explicitly_single_degree(current))):
                            labels[url] = title
                    if (url in visited or
                            not (is_catalog or catalog_pdf or is_subject or
                                 any(term in label for term in NAVIGATION_TERMS))):
                        continue
                    parent_context = f"{parent_label} {unquote(parent)}"
                    link_levels = _degree_levels(label) if not abroad else set()
                    inherit = (not section_link
                               and (not link_levels or _degree_levels(parent_context) <= link_levels))
                    context = title
                    if inherit and ((is_catalog or catalog_pdf or academic_link) and subject_match(parent_context)
                            or abroad and is_catalog and "exchange" in normalized(parent_context)):
                        context = f"{title} {parent_context}".strip()
                    if is_catalog or catalog_pdf:
                        page_label = "" if section_link and link_levels else context
                        if inherit and pdf and parent_is_catalog:
                            page_label = f"{page_label} {unquote(parent)}"
                        existing = results.get(url, "")
                        if page_label and normalized(page_label) not in normalized(existing):
                            results[url] = f"{page_label} {existing}".strip()
                        else:
                            results.setdefault(url, existing)
                    if not pdf:
                        if url not in next_pages or navigation_rank((url, context)) > navigation_rank((url, next_pages[url])):
                            next_pages[url] = context
            frontier = [url for url, _ in sorted(next_pages.items(), key=navigation_rank, reverse=True)[:8]]
            context_by_page.update((url, next_pages[url]) for url in frontier)
    except TimeoutError:
        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def search_catalogs(name, program, level, year="", abroad=False, limit=4, *, source_labels=None):
    deadline = monotonic() + DISCOVERY_BUDGET
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        domain = pool.submit(university_domain, name).result(timeout=min(8, DISCOVERY_BUDGET))
    except (requests.RequestException, TimeoutError, ValueError, KeyError):
        domain = ""
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    reference = f"site:{domain}" if domain else f'"{name}"'
    subjects = (program,)
    if abroad:
        subjects = EXCHANGE_SUBJECTS.get(normalized(program), subjects)
        search_level = {"Triennale": "Bachelor", "Magistrale": "Master"}.get(level, level)
        queries = [f"{reference} {subjects[0]} {search_level} exchange course catalog"]
        if subjects[0]:
            queries.append(f"{reference} {subjects[-1]} exchange course list filetype:pdf")
        queries.extend([f"{reference} exchange courses",
                        f'{reference} "{subjects[-1]}" programme guide onderwijsaanbod'])
    else:
        terms = "piano di studi insegnamenti" if level in {"Triennale", "Magistrale"} else "course catalog study plan"
        documents = "percorso formativo CFU" if level in {"Triennale", "Magistrale"} else "course catalogue credits"
        queries = [f"{reference} {program} {terms} {level}",
                   f'{reference} "{program}" {documents} filetype:pdf',
                   f'{reference} "{name}" "{program}" {level} "piano di studi"',
                   f'{reference} "{program}" {level} offerta formativa']

    results = {}
    def search(query):
        try:
            response = requests.get("https://search.yahoo.co.jp/search", params={"p": " ".join(query.split())},
                                    timeout=10)
            response.raise_for_status()
            return parse_search_results(response.text, domain)
        except (requests.RequestException, ValueError):
            return []

    pool = ThreadPoolExecutor(max_workers=4)
    try:
        for links in pool.map(search, queries, timeout=max(0, deadline - monotonic())):
            for url, title in links:
                results.setdefault(url, title)
    except TimeoutError:
        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    def wrong_home_level(item):
        if abroad:
            return False
        levels = _degree_levels(unquote(" ".join(item)))
        if normalized(level) in {"triennale", "bachelor"}:
            return levels == {"master"}
        if normalized(level) in {"magistrale", "master"}:
            return levels == {"bachelor"}
        return False

    subject_terms = [set(normalized(name).split()) for name in subjects]

    def subject_match(text):
        words = set(normalized(unquote(text)).split())
        return any(tokens and tokens <= words for tokens in subject_terms)

    def rank(item):
        url, title = item
        text = normalized(title + " " + unquote(urlsplit(url).path))
        words = set(text.split())
        subject = max(sum(word in words for word in normalized(name).split() if len(word) > 2)
                      for name in subjects)
        catalog = any(term in text for term in CATALOG_TERMS)
        guidance = any(term in text for term in ("istruzioni", "factsheet", "research", "sostenibilita",
                                                 "brochure", "fee exemptions", "data sheet", "work placement",
                                                 "extension incoming", "sustainable development"))
        pdf_catalog = catalog and _is_pdf(url)
        exchange = abroad and "exchange" in words
        return (3 * subject + 6 * subject_match(text) + 4 * catalog - 8 * guidance +
                3 * pdf_catalog + 3 * exchange - 12 * wrong_home_level(item))

    labels = results.copy()
    if domain and monotonic() < deadline:
        _follow_catalog_links(domain, results, labels, rank, abroad, subject_match, deadline)
    urls = [url for url, _ in sorted(results.items(), key=rank, reverse=True)[:limit]]
    if source_labels is not None:
        source_labels.update((url, labels[url] if _degree_levels(labels.get(url, ""))
                              else unquote(urlsplit(url).path)) for url in urls)
    return urls
