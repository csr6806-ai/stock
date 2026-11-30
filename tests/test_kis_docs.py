"""kis_docs manifest ·  python -m unittest tests.test_kis_docs"""

import unittest

from utils import kis_docs


class KisDocsTest(unittest.TestCase):
    def test_manifest_loads(self) -> None:
        rows = kis_docs.manifest()
        self.assertGreater(len(rows), 300)
        bal = kis_docs.find_by_sheet("주식잔고조회")
        self.assertIsNotNone(bal)
        assert bal is not None
        self.assertEqual(bal["tr_paper"], "VTTC8434R")
        self.assertTrue(kis_docs.doc_path_for_sheet("주식잔고조회") is not None)

    def test_implemented(self) -> None:
        apis = kis_docs.implemented()
        self.assertTrue(any(a.get("role") == "balance" for a in apis))


if __name__ == "__main__":
    unittest.main()