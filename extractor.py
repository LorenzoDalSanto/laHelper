"""
extractor.py
Estrae testo grezzo da URL (pagine web) e da file PDF.
"""

import io
import ipaddress
import os
import re
import socket
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from threading import BoundedSemaphore
from time import monotonic
from xml.etree import ElementTree
from urllib.parse import urldefrag, urljoin, urlsplit

import idna
import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.exceptions import HTTPError as TransportError

_DOWNLOAD_WORKERS = ThreadPoolExecutor(max_workers=16)
_DOWNLOAD_SLOTS = BoundedSemaphore(16)

try:
    import pdfplumber
    _PDF_LIB = "pdfplumber"
except ImportError:
    try:
        import PyPDF2
        _PDF_LIB = "pypdf2"
    except ImportError:
        _PDF_LIB = None


def _pinned_source_url(url):
    parts = urlsplit(url)
    if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
            or parts.port not in {None, 80, 443}):
        raise ValueError("Usa un URL pubblico HTTP o HTTPS")
    try:
        hostname = str(ipaddress.ip_address(parts.hostname))
    except ValueError:
        try:
            hostname = idna.encode(parts.hostname, uts46=True).decode("ascii")
        except idna.IDNAError as exc:
            raise ValueError("Nome host non valido") from exc
    addresses = [ipaddress.ip_address(result[4][0])
                 for result in socket.getaddrinfo(hostname, parts.port, type=socket.SOCK_STREAM)]
    public_ips = [getattr(addr, "ipv4_mapped", None) or addr for addr in addresses]
    if not public_ips or any(not addr.is_global or addr.is_multicast or addr.is_reserved for addr in public_ips):
        raise ValueError("L'indirizzo della fonte non è pubblico")
    port_suffix = f":{parts.port}" if parts.port is not None else ""
    host = f"[{hostname}]" if ":" in hostname else hostname
    pinned_urls = []
    for address in dict.fromkeys(public_ips):
        ip_netloc = f"[{address}]" if address.version == 6 else str(address)
        pinned_urls.append(parts._replace(netloc=ip_netloc + port_suffix, fragment="").geturl())
    return pinned_urls, host + port_suffix, hostname


class _PinnedTLS(HTTPAdapter):
    def __init__(self, hostname):
        self.hostname = hostname
        super().__init__()

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, server_hostname=self.hostname, assert_hostname=self.hostname, **kwargs)


def _get_pinned_response(session, urls, host, timeout):
    for index, url in enumerate(urls):
        try:
            return session.get(url, headers={"Host": host}, timeout=timeout,
                               allow_redirects=False, stream=True)
        except requests.exceptions.SSLError:
            raise
        except requests.ConnectionError:
            if index == len(urls) - 1:
                raise


def on_domain(url, domain):
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = parts.hostname or ""
    return (parts.scheme in {"http", "https"} and not parts.username and
            (host == domain or host.endswith("." + domain)))


def _download(url, timeout, domain=""):
    deadline = monotonic() + timeout
    if not _DOWNLOAD_SLOTS.acquire(timeout=timeout):
        raise requests.Timeout("Tempo totale di lettura della fonte superato")
    future = _DOWNLOAD_WORKERS.submit(_download_until, url, deadline, domain)
    future.add_done_callback(lambda _: _DOWNLOAD_SLOTS.release())
    try:
        return future.result(timeout=max(0, deadline - monotonic()))
    except TimeoutError as exc:
        future.cancel()
        raise requests.Timeout("Tempo totale di lettura della fonte superato") from exc


def _time_left(deadline):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise requests.Timeout("Tempo totale di lettura della fonte superato")
    return remaining


def _download_until(url, deadline, domain):
    for _ in range(4):
        _time_left(deadline)
        if domain and not on_domain(url, domain):
            raise ValueError("La fonte non appartiene al dominio ufficiale")
        pinned_urls, host_header, hostname = _pinned_source_url(url)
        with requests.Session() as session:
            session.trust_env = False
            if pinned_urls[0].startswith("https:"):
                session.mount("https://", _PinnedTLS(hostname))
            resp = _get_pinned_response(session, pinned_urls, host_header, _time_left(deadline))
            try:
                if resp.is_redirect:
                    url = urljoin(url, resp.headers["Location"])
                    continue
                resp.raise_for_status()
                raw = bytearray()
                read = getattr(getattr(resp, "raw", None), "read1", None)
                chunks = (iter(lambda: read(65536, decode_content=True), b"") if read
                          else resp.iter_content(chunk_size=65536))
                try:
                    for chunk in chunks:
                        _time_left(deadline)
                        raw.extend(chunk)
                        if len(raw) > 10 * 1024 * 1024:
                            raise ValueError("La fonte supera 10 MB")
                except TransportError as exc:
                    raise requests.ConnectionError(str(exc)) from exc
                return bytes(raw), resp.headers.get("Content-Type", ""), resp.encoding, url
            finally:
                resp.close()
    raise ValueError("Troppi reindirizzamenti")


def catalog_links(url, domain):
    raw, content_type, encoding, final_url = _download(url, 5, domain)
    if raw.startswith(b"%PDF") or "application/pdf" in content_type:
        return []
    soup = BeautifulSoup(raw, "html.parser", from_encoding=encoding)
    links = {}
    page = urldefrag(final_url).url
    for anchor in soup.select("a[href]"):
        try:
            target = urljoin(final_url, anchor["href"])
            target_page = urldefrag(target).url
        except ValueError:
            continue
        if target_page != page and on_domain(target, domain):
            title = anchor.get_text(" ", strip=True) or anchor.get("title", "")
            links.setdefault(target, title)
    return list(links.items())


def sitemap_links(root, domain, matches, deadline):
    def read(url):
        try:
            raw, _, _, _ = _download(url, min(5, _time_left(deadline)), domain)
            return ElementTree.fromstring(raw)
        except (requests.RequestException, OSError, ValueError, ElementTree.ParseError):
            return None

    root_map = read(urljoin(root, "/sitemap.xml"))
    if root_map is None:
        return []
    if root_map.tag.endswith("sitemapindex"):
        maps = [read(node.text.strip()) for node in root_map.findall("./{*}sitemap/{*}loc")[:4]
                if node.text and on_domain(node.text.strip(), domain)]
    else:
        maps = [root_map]
    return list(dict.fromkeys(node.text.strip() for sitemap in maps if sitemap is not None
                              for node in sitemap.findall("./{*}url/{*}loc")
                              if node.text and on_domain(node.text.strip(), domain) and matches(node.text.strip())))


def extract_from_url(url: str, timeout: int = 8) -> str:
    """Scarica il testo di una pagina HTML pubblica o di un PDF."""
    raw, content_type, encoding, _ = _download(url, timeout)
    if raw.startswith(b"%PDF") or "application/pdf" in content_type:
        return extract_from_pdf(io.BytesIO(raw))
    soup = BeautifulSoup(raw, "html.parser", from_encoding=encoding)

    for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
        tag.decompose()
    tables = []
    incomplete = set()
    controls = {target: node for node in soup.select("[aria-controls]")
                for target in node["aria-controls"].split()}
    for table in soup.select("table"):
        heading = table.find_previous(["h1", "h2", "h3", "h4", "h5", "h6"])
        caption = table.find("caption")
        labelled = []
        for parent in reversed(list(table.parents)):
            ids = parent.get("aria-labelledby", "").split()
            labelled.extend(soup.find(id=ident) for ident in ids)
            labelled.append(controls.get(parent.get("id")))
        page_heading = soup.find("h1")
        notes = []
        for node in table.find_all_previous(["p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table"]):
            if node is heading or node.name == "table":
                break
            note = node.get_text(" ", strip=True)
            if re.search(r"\b(?:exchange|erasmus)\b", note, re.I):
                notes.append(note)
        labels = [node.get_text(" ", strip=True) for node in (heading, caption, page_heading, *labelled) if node]
        context = "\n".join(dict.fromkeys([*labels, *reversed(notes)]))
        cells = [row.find_all(["td", "th"], recursive=False) for row in table.select("tr")]
        rows = [[cell.get_text(" ", strip=True) for cell in row] for row in cells]
        records, _, partial = _structured_table(rows, context)
        if not records:
            records, partial = _labelled_html_rows(cells, context)
        incomplete.update(partial)
        tables.extend(records)
        for row in table.select("tr"):
            row.replace_with(" | ".join(cell.get_text(" ", strip=True) for cell in row.find_all(["td", "th"])))
    return CatalogText("\n".join(soup.stripped_strings), tables, incomplete)


def _labelled_html_rows(rows, context):
    records, incomplete = [], set()
    for row in rows:
        labels = [set(_header(" ".join(cell.get("class", []))).split()) for cell in row]
        titles = [i for i, label in enumerate(labels) if {"title", "name"} & label]
        credits = [i for i, label in enumerate(labels) if {"credit", "credits", "ects", "cfu", "studiepunten"} & label]
        if len(titles) != 1 or len(credits) != 1 or titles == credits:
            continue
        code = next((i for i, label in enumerate(labels) if "code" in label), None)
        fields = [row[titles[0]].get_text(" ", strip=True), row[credits[0]].get_text(" ", strip=True)]
        header = ["Course Title", "ECTS"]
        if code is not None:
            header.append("Code")
            fields.append(row[code].get_text(" ", strip=True))
        for cell, label in zip(row, labels):
            if label & _LEVEL_HEADERS:
                value = re.sub(r"^\W+|\W+$", "", cell.get_text(" ", strip=True))
                if _DEGREE_LABEL.fullmatch(value):
                    header.append("Level")
                    fields.append(value)
                    break
        parsed, _, partial = _structured_table([header, fields], context)
        records.extend(parsed)
        incomplete.update(partial)
    return records, incomplete


class CatalogText(str):
    def __new__(cls, text, rows, incomplete=()):
        rendered = "\n".join(dict.fromkeys(f"{name} | {credits} CFU" for _, name, credits, _, _ in rows if credits))
        instance = super().__new__(cls, "\n\n".join(part for part in (text, rendered) if part))
        instance.original = text
        instance.rows = rows
        instance.incomplete = incomplete
        return instance


_TITLE_HEADERS = {"course", "course name", "course title", "course unit", "module", "module name", "module title",
                  "nome insegnamento", "denominazione insegnamento", "insegnamento", "titolo", "vak",
                  "opleidingsonderdeel", "intitulé du cours", "intitulé"}
_CREDIT_HEADERS = {"ec", "e c", "ects", "ects credits", "credits", "credit", "cfu", "study points", "studiepunten", "sp"}
_CODE_HEADERS = {"code", "course code", "module code", "codice", "codice insegnamento", "vakcode"}
_LEVEL_HEADERS = {"cat", "category", "level", "cycle", "ciclo", "niveau"}
_DEGREE_LABEL = re.compile(r"\b(?:bsc|msc|bachelor|master|triennale|magistrale)\b", re.I)


def _header(cell):
    return " ".join(re.findall(r"[^\W_]+", (cell or "").casefold()))


def _structured_table(rows, context="", previous=None):
    records = []
    incomplete = set()
    columns = previous
    for row in rows:
        keys = [_header(cell) for cell in row]
        names = [i for i, key in enumerate(keys) if key in _TITLE_HEADERS]
        credit_cols = [i for i, key in enumerate(keys) if key in _CREDIT_HEADERS]
        if names and credit_cols:
            code = next((i for i, key in enumerate(keys) if key in _CODE_HEADERS), None)
            level = next((i for i, key in enumerate(keys) if key in _LEVEL_HEADERS), None)
            columns = len(row), names[0], credit_cols[0], code, level
            continue
        nonempty = [cell.strip() for cell in row if cell and cell.strip()]
        if len(nonempty) == 1 and _DEGREE_LABEL.search(nonempty[0].splitlines()[0]):
            context = nonempty[0]
            continue
        if columns is None or len(row) != columns[0]:
            continue
        _, title, credit, code, level = columns
        name = " ".join(re.sub(r"-\s*\n\s*", "-", row[title] or "").split())
        amount = re.fullmatch(r"([0-9]{1,2}(?:[.,][0-9]+)?)(?:\s*(?:ECTS|CFU|EC))?", (row[credit] or "").strip(), re.I)
        code_value = (row[code] or "").strip().rstrip("*") if code is not None else ""
        pending = _unknown_credits(row[credit])
        if (amount and not name) or (name and (name.endswith("-") or (code_value and not amount and not pending))):
            incomplete.add(context)
        elif name and (amount or (pending and (code_value or code is None) and
                                  not re.search(r"\b(?:year|semester|anno|semestre)\b", name, re.I))):
            level_value = (row[level] or "").strip() if level is not None else ""
            records.append((context, name, amount[1] if amount else "", code_value, level_value))
    return records, (columns, context), incomplete


def _unknown_credits(value):
    return (value or "").strip().casefold() in {"", "-", "–", "—", "pending", "tbd", "n/a", "da definire"}


def _pdf_table_context(text, previous):
    lines = text.splitlines()
    for index, line in reversed(list(enumerate(lines))):
        if _DEGREE_LABEL.search(line) and not re.search(r"\b(?:not|only|exchange|erasmus)\b", line, re.I):
            previous, lines = line, lines[index + 1:]
            break
    notes = [line for line in lines if re.search(r"\b(?:exchange|erasmus)\b", line, re.I)]
    return "\n".join(filter(None, (previous, *notes)))


def extract_from_pdf(file_path) -> str:
    """Estrae il testo da un file PDF."""
    if _PDF_LIB is None:
        return "[ERRORE: nessuna libreria PDF disponibile. Installa pdfplumber o PyPDF2]"

    try:
        if _PDF_LIB == "pdfplumber":
            import pdfplumber
            pages = []
            credit_rows = []
            incomplete = set()
            with pdfplumber.open(file_path) as pdf:
                columns, context = None, ""
                for page in pdf.pages:
                    t = page.extract_text()
                    if t:
                        pages.append(t)
                    if columns or (t and re.search(r"\b(?:CFU|ECTS|EC|credits?|study points|studiepunten|course name)\b", t, re.I)):
                        bottom = page.bbox[1]
                        for table in page.find_tables():
                            top = table.bbox[1]
                            if top > bottom:
                                preceding = page.crop((page.bbox[0], bottom, page.bbox[2], top)).extract_text()
                                context = _pdf_table_context(preceding or "", context)
                            records, (columns, context), partial = _structured_table(table.extract(), context, columns)
                            credit_rows.extend(records)
                            incomplete.update(partial)
                            bottom = table.bbox[3]
            return CatalogText("\n\n".join(pages).strip(), list(dict.fromkeys(credit_rows)), incomplete)

        else:  # pypdf2
            import PyPDF2
            pages = []
            reader = PyPDF2.PdfReader(file_path)
            for page in reader.pages:
                t = page.extract_text()
                if t:
                    pages.append(t)
            return "\n\n".join(pages).strip()

    except Exception as e:
        raise ValueError("Impossibile leggere il PDF") from e


def extract_from_file(file_path: str) -> str:
    """Dispatcher: riconosce il tipo di file e chiama l'estrattore corretto."""
    ext = os.path.splitext(file_path)[1].lower()
    if ext == ".pdf":
        return extract_from_pdf(file_path)
    elif ext in (".txt", ".md", ".csv"):
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    else:
        return f"[Tipo di file non supportato: {ext}]"
