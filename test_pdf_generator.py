import pdfplumber

from pdf_generator import generate_pdf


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
