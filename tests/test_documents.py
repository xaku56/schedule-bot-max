import io
import unittest
import zipfile

from app.replacement_service import parse_replacements_all


class DocumentTests(unittest.TestCase):
    def test_invalid_docx_archive_is_a_source_error(self):
        with self.assertRaisesRegex(ValueError, "DOCX"):
            parse_replacements_all(b"PK\x03\x04truncated")

    def test_invalid_docx_xml_is_a_source_error(self):
        content = io.BytesIO()
        with zipfile.ZipFile(content, "w") as archive:
            archive.writestr("word/document.xml", "<broken>")
        with self.assertRaisesRegex(ValueError, "document.xml"):
            parse_replacements_all(content.getvalue())
