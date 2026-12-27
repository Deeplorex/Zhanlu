"""OCR 档位偏好与切换回归测试。"""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import _zlenv  # noqa: F401 — 先固定 ZHANLU_HOME

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zhanlu import config  # noqa: E402
from zhanlu.core import ocrpdf, pdfops  # noqa: E402


class TestOcrTierPreference(unittest.TestCase):
    def setUp(self):
        self._saved = config.load_settings()

    def tearDown(self):
        config.save_settings(self._saved)

    def test_rejects_unknown_tier(self):
        with self.assertRaises(pdfops.OpError):
            ocrpdf.set_active_tier("ultra")

    def test_rejects_uninstalled_tier(self):
        with patch.object(ocrpdf, "_tier_ready", return_value=False):
            with self.assertRaises(pdfops.OpError):
                ocrpdf.set_active_tier("standard")

    def test_switch_persists_and_overrides_default_priority(self):
        with patch.object(ocrpdf, "_tier_ready", side_effect=lambda t: t in ("standard", "advanced")):
            status = ocrpdf.set_active_tier("standard")
            self.assertEqual(status["active"], "standard")
            self.assertEqual(ocrpdf.preferred_tier(), "standard")
            self.assertEqual(ocrpdf.plugin_status()["active"], "standard")

            status = ocrpdf.set_active_tier("advanced")
            self.assertEqual(status["active"], "advanced")
            self.assertEqual(ocrpdf.preferred_tier(), "advanced")

    def test_falls_back_when_preferred_tier_missing(self):
        with patch.object(ocrpdf, "_tier_ready", side_effect=lambda t: t in ("standard", "advanced")):
            ocrpdf.set_active_tier("advanced")
        with patch.object(ocrpdf, "_tier_ready", side_effect=lambda t: t == "standard"):
            self.assertEqual(ocrpdf.plugin_status()["active"], "standard")


if __name__ == "__main__":
    unittest.main()
