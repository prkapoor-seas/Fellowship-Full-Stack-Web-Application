import pymupdf
import pytest

import fellowship


def _pdf_bytes(text=None, link=None):
    document = pymupdf.open()
    page = document.new_page()
    if text:
        page.insert_text((72, 72), text)
    if link:
        page.insert_text((72, 100), "Portfolio")
        page.insert_link({
            "kind": pymupdf.LINK_URI,
            "from": pymupdf.Rect(70, 85, 150, 110),
            "uri": link,
        })
    data = document.tobytes()
    document.close()
    return data


def test_extract_resume_data_returns_text_and_links():
    result = fellowship.extract_resume_data(
        _pdf_bytes("Python robotics research", "https://example.com/portfolio"),
        "resume.pdf",
    )
    assert "Python robotics research" in result["text"]
    assert result["links"][0]["url"] == "https://example.com/portfolio"


@pytest.mark.parametrize(
    ("data", "filename"),
    [(b"content", "resume.docx"), (b"", "resume.pdf")],
)
def test_extract_resume_data_rejects_unsupported_or_empty_input(data, filename):
    with pytest.raises(ValueError):
        fellowship.extract_resume_data(data, filename)


def test_extract_resume_data_rejects_pdf_without_text():
    with pytest.raises(ValueError, match="No text"):
        fellowship.extract_resume_data(_pdf_bytes(), "resume.pdf")
