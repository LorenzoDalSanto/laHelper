"""
extractor.py
Estrae testo grezzo da URL (pagine web) e da file PDF.
"""

import io
import ipaddress
import os
import socket
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

try:
    import pdfplumber
    _PDF_LIB = "pdfplumber"
except ImportError:
    try:
        import PyPDF2
        _PDF_LIB = "pypdf2"
    except ImportError:
        _PDF_LIB = None


def validate_public_url(url):
    parts = urlsplit(url)
    if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
            or parts.port not in {None, 80, 443}):
        raise ValueError("Usa un URL pubblico HTTP o HTTPS")
    addresses = socket.getaddrinfo(parts.hostname, parts.port, type=socket.SOCK_STREAM)
    if not all(ipaddress.ip_address(address[4][0]).is_global for address in addresses):
        raise ValueError("L'indirizzo della fonte non è pubblico")


def extract_from_url(url: str, timeout: int = 8) -> str:
    """Scarica il testo di una pagina HTML pubblica o di un PDF."""
    for _ in range(4):
        validate_public_url(url)
        with requests.get(url, timeout=timeout, allow_redirects=False, stream=True) as resp:
            if resp.is_redirect:
                url = urljoin(url, resp.headers["Location"])
                continue
            resp.raise_for_status()
            raw = bytearray()
            for chunk in resp.iter_content(chunk_size=65536):
                raw.extend(chunk)
                if len(raw) > 10 * 1024 * 1024:
                    raise ValueError("La fonte supera 10 MB")
            if raw.startswith(b"%PDF") or "application/pdf" in resp.headers.get("Content-Type", ""):
                return extract_from_pdf(io.BytesIO(raw))
            soup = BeautifulSoup(bytes(raw), "html.parser", from_encoding=resp.encoding)
        break
    else:
        raise ValueError("Troppi reindirizzamenti")

    for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
        tag.decompose()
    for row in soup.select("tr"):
        row.replace_with(" | ".join(cell.get_text(" ", strip=True) for cell in row.find_all(["td", "th"])))
    return "\n".join(soup.stripped_strings)


def extract_from_pdf(file_path) -> str:
    """Estrae il testo da un file PDF."""
    if _PDF_LIB is None:
        return "[ERRORE: nessuna libreria PDF disponibile. Installa pdfplumber o PyPDF2]"

    try:
        if _PDF_LIB == "pdfplumber":
            import pdfplumber
            pages = []
            with pdfplumber.open(file_path) as pdf:
                for page in pdf.pages:
                    t = page.extract_text()
                    if t:
                        pages.append(t)
            return "\n\n".join(pages).strip()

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
