import pdfplumber
import pytest

from pdf_generator import _pdf_fonts, generate_pdf


def test_pdf_title_and_subtitle_do_not_overlap(tmp_path):
    path = tmp_path / "agreement.pdf"
    generate_pdf([], "Home", "Abroad", str(path))
    with pdfplumber.open(path) as pdf:
        page = pdf.pages[0]
        title, subtitle = page.extract_text_lines()[:2]
        assert title["text"] == "Erasmus Learning Agreement"
        assert subtitle["text"] == "Proposta di Corsi Sovrapponibili"
        assert title["bottom"] < subtitle["top"]
        assert "Questa è una proposta" in page.extract_text()


def test_pdf_embeds_greek_and_cyrillic_course_titles(tmp_path):
    if _pdf_fonts()[0] == "Helvetica":
        pytest.skip("No supported system Unicode font installed")
    path = tmp_path / "agreement.pdf"
    generate_pdf([{"corso_casa": "Αλγόριθμοι", "corso_estero": "Алгоритмы"}], "Home", "Abroad", str(path))
    with pdfplumber.open(path) as pdf:
        text = pdf.pages[0].extract_text()
    assert "Αλγόριθμοι" in text
    assert "Алгоритмы" in text
