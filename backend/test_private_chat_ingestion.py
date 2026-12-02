import io
import zipfile

from private_chat_ingestion import ingest_file
import private_chat_ingestion as ingestion


def test_ingests_text_document():
    result = ingest_file("chat.txt", b"21/05/19, 10:07 pm - Ami: OYO")
    assert result["text"].startswith("21/05/19")
    assert result["files"][0]["kind"] == "text"


def test_ingests_docx_from_document_xml():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>21/05/19, 10:07 pm - Ami: room</w:t></w:r></w:p></w:body>"
            "</w:document>",
        )
    result = ingest_file("chat.docx", buf.getvalue())
    assert "Ami: room" in result["text"]


def test_ingests_epub_html_locally():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("OEBPS/chapter.xhtml", "<html><body>21/05/19, 10:07 pm - Ami: trip</body></html>")
    result = ingest_file("chat.epub", buf.getvalue())
    assert "Ami: trip" in result["text"]


def test_zip_extracts_chat_text_and_inventories_media_without_interpreting_it():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("WhatsApp Chat.txt", "21/05/19, 10:07 pm - Ami: OYO")
        archive.writestr("IMG-0001.jpg", b"fake image bytes")
    result = ingest_file("WhatsApp Chat.zip", buf.getvalue())
    assert "Ami: OYO" in result["text"]
    assert result["media_files"] == 1
    assert result["warning"]


def test_rejects_archive_path_traversal():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("../escape.txt", "bad")
    try:
        ingest_file("bad.zip", buf.getvalue())
    except ValueError as exc:
        assert "unsafe path" in str(exc)
    else:
        raise AssertionError("unsafe archive path was accepted")


def test_rejects_excessive_archive_nesting():
    payload = b"leaf"
    for index in range(6):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr(f"level-{index}.zip" if index else "leaf.txt", payload)
        payload = buf.getvalue()
    try:
        ingest_file("nested.zip", payload)
    except ValueError as exc:
        assert "nesting" in str(exc)
    else:
        raise AssertionError("excessively nested archive was accepted")


def test_rejects_archives_with_too_many_entries(monkeypatch):
    monkeypatch.setattr(ingestion, "MAX_ARCHIVE_ENTRIES", 1)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("one.txt", "one")
        archive.writestr("two.txt", "two")
    try:
        ingest_file("many.zip", buf.getvalue())
    except ValueError as exc:
        assert "too many files" in str(exc)
    else:
        raise AssertionError("archive entry limit was not enforced")


def test_invalid_document_containers_return_controlled_validation_error():
    for name in ("broken.pdf", "broken.docx", "broken.epub"):
        try:
            ingest_file(name, b"not a document")
        except ValueError as exc:
            assert "invalid or unreadable" in str(exc) or "PDF" in str(exc)
        else:
            raise AssertionError(f"invalid document was accepted: {name}")
