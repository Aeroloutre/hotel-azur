"""Hotel document endpoints return the requested PDF pages only."""
from __future__ import annotations

import unittest
from io import BytesIO
try:
    from app.config import ROOT
    from app.main import hotel_document_pdf
    from pypdf import PdfReader
except ModuleNotFoundError:  # Production dependencies are listed in requirements.txt.
    ROOT = None
    hotel_document_pdf = None
    PdfReader = None


@unittest.skipIf(PdfReader is None, "pypdf is not installed in this environment")
class HotelDocumentTests(unittest.TestCase):
    def test_room_categories_document_contains_only_the_first_source_page(self):
        source = PdfReader(str(ROOT / "app" / "documents" / "Hotel_Azur_Categories_Chambres.pdf"))
        response = hotel_document_pdf("room-categories")
        result = PdfReader(BytesIO(response.body))
        self.assertGreaterEqual(len(source.pages), 1)
        self.assertEqual(len(result.pages), 1)
        self.assertEqual(response.media_type, "application/pdf")
        self.assertIn("page1.pdf", response.headers["content-disposition"])


if __name__ == "__main__":
    unittest.main()
