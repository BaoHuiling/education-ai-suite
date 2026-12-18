import zipfile

import pytest

from components.content_gen.errors import IngestError
from components.content_gen.ingest import check_course_totals, classify, ingest_file, ingest_text
from components.content_gen.ingest.sanitize import check_archive, clean_text, display_name, split_long
from components.content_gen.limits import Limits, Settings
from tests.mocks.office_files import make_docx, make_pdf, make_pptx


@pytest.fixture
def settings():
    return Settings()


def test_text_file_becomes_referenced_sections(tmp_path, settings):
    path = tmp_path / "story.txt"
    path.write_text("# One\n\nFirst paragraph.\n\n# Two\n\nSecond paragraph.", encoding="utf-8")
    material = ingest_file(path, "story.txt", "a" * 32, settings)
    assert material.kind == "text"
    assert [s.ref for s in material.sections] == ["para-1", "para-2"]
    assert material.stats.chars > 0 and material.stats.est_tokens > 0


def test_text_file_with_gb18030_is_decoded(tmp_path, settings):
    path = tmp_path / "zh.txt"
    path.write_bytes("光合作用是植物制造养分的过程。".encode("gb18030"))
    material = ingest_file(path, "zh.txt", "a" * 32, settings)
    assert "光合作用" in material.sections[0].text


def test_binary_file_named_txt_is_rejected(tmp_path, settings):
    path = tmp_path / "x.txt"
    path.write_bytes(b"\x00\x01\x02" * 100)
    with pytest.raises(IngestError) as err:
        ingest_file(path, "x.txt", "a" * 32, settings)
    assert err.value.code == "corrupt_file"


def test_pdf_pages_are_referenced_and_blank_pages_reported(tmp_path, settings):
    path = make_pdf(tmp_path / "a.pdf", ["Chloroplasts hold chlorophyll pigments.", "Light reactions make ATP."], empty_pages=1)
    material = ingest_file(path, "a.pdf", "b" * 32, settings)
    assert material.stats.pages == 3
    assert [s.ref for s in material.sections] == ["p1", "p2"]
    assert any("no extractable text" in w for w in material.warnings)


def test_scanned_page_uses_ocr_when_available(tmp_path, settings):
    path = make_pdf(tmp_path / "a.pdf", ["Real text on page one for the test."], empty_pages=1)
    material = ingest_file(path, "a.pdf", "b" * 32, settings, ocr_fn=lambda image: "Recognised scanned text here")
    assert [s.ref for s in material.sections] == ["p1", "p2"]
    assert any("OCR" in w for w in material.warnings)


def test_encrypted_pdf_is_rejected(tmp_path, settings):
    path = make_pdf(tmp_path / "e.pdf", ["secret text here for the test"], password="pw")
    with pytest.raises(IngestError) as err:
        ingest_file(path, "e.pdf", "c" * 32, settings)
    assert err.value.code == "encrypted_pdf"


def test_pdf_page_limit(tmp_path):
    path = make_pdf(tmp_path / "a.pdf", ["page text number one", "page text number two", "page text number three"])
    tight = Settings(limits=Limits(max_pages=2))
    with pytest.raises(IngestError) as err:
        ingest_file(path, "a.pdf", "d" * 32, tight)
    assert err.value.code == "too_many_pages"


def test_pptx_slides_notes_and_image_only_slides(tmp_path, settings):
    path = make_pptx(tmp_path / "d.pptx", [("Intro", ["Plants make food"]), ("Light", ["Photons", "Pigments"])],
                     notes={1: "Mention the sun"}, image_only=1)
    material = ingest_file(path, "d.pptx", "e" * 32, settings)
    assert material.stats.slides == 3
    assert [s.ref for s in material.sections] == ["s1", "s2"]
    assert "Plants make food" in material.sections[0].text
    assert "[Speaker notes] Mention the sun" in material.sections[1].text
    assert any("only images" in w for w in material.warnings)


def test_docx_headings_start_sections(tmp_path, settings):
    path = make_docx(tmp_path / "w.docx", ["Body of the document."], headings=["Chapter"])
    material = ingest_file(path, "w.docx", "f" * 32, settings)
    assert material.kind == "docx"
    assert "Chapter" in material.sections[0].text


@pytest.mark.parametrize("name", ["slides.ppt", "notes.doc", "movie.mp4", "noext"])
def test_unsupported_types(name):
    with pytest.raises(IngestError) as err:
        classify(name)
    assert err.value.code == "unsupported_type" and err.value.status == 415


def test_signature_mismatch_is_rejected(tmp_path, settings):
    path = tmp_path / "fake.pdf"
    path.write_bytes(b"not a pdf at all, just text")
    with pytest.raises(IngestError) as err:
        ingest_file(path, "fake.pdf", "a" * 32, settings)
    assert err.value.code == "corrupt_file"


def test_empty_and_oversized_files(tmp_path):
    empty = tmp_path / "e.txt"
    empty.write_bytes(b"")
    with pytest.raises(IngestError) as err:
        ingest_file(empty, "e.txt", "a" * 32, Settings())
    assert err.value.code == "empty_file"

    big = tmp_path / "b.txt"
    big.write_bytes(b"x" * 2048)
    tiny = Settings(limits=Limits(max_file_mb=1))
    object.__setattr__(tiny.limits, "max_file_mb", 0)   # a 0 MB cap rejects any content
    with pytest.raises(IngestError) as err:
        ingest_file(big, "b.txt", "a" * 32, tiny)
    assert err.value.code == "file_too_large" and err.value.status == 413


def test_too_much_text(tmp_path):
    path = tmp_path / "t.txt"
    path.write_text("word " * 500, encoding="utf-8")
    with pytest.raises(IngestError) as err:
        ingest_file(path, "t.txt", "a" * 32, Settings(limits=Limits(max_chars=100)))
    assert err.value.code == "too_much_text"


def test_archive_expansion_guard(tmp_path):
    path = tmp_path / "bomb.pptx"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.bin", b"\0" * 200_000)
    with pytest.raises(IngestError) as err:
        check_archive(path, limit=10_000)
    assert err.value.code == "unsafe_archive"


def test_damaged_office_file(tmp_path, settings):
    path = tmp_path / "bad.pptx"
    path.write_bytes(b"PK\x03\x04" + b"garbage" * 50)
    with pytest.raises(IngestError) as err:
        ingest_file(path, "bad.pptx", "a" * 32, settings)
    assert err.value.code == "corrupt_file"


def test_course_totals(tmp_path):
    settings = Settings(limits=Limits(max_files=1))
    one = ingest_text("hello world, this is text", "a.txt", "a" * 32, settings)
    two = ingest_text("another bit of text here", "b.txt", "b" * 32, settings)
    check_course_totals([one], settings)
    with pytest.raises(IngestError) as err:
        check_course_totals([one, two], settings)
    assert err.value.code == "too_many_files"
    with pytest.raises(IngestError) as err:
        check_course_totals([one], Settings(limits=Limits(max_total_mb=1)), total_bytes=2 * 1024 * 1024)
    assert err.value.code == "course_too_large"


def test_sanitizing():
    assert clean_text("a\x00b\u200bc\r\n\r\n\r\n\r\nd") == "abc\n\nd"
    assert display_name("..\\..\\evil/../name\x07.txt") == "name.txt"
    pieces = split_long(("sentence. " * 100 + "\n\n") * 5, max_chars=500)
    assert all(len(p) <= 500 for p in pieces) and len(pieces) > 5
