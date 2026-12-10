"""status.py follows only the Claude API component, not claude.ai or app incidents."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import status

API, WEB = "k8w3r06qmzrp", "rwppv331jlwc"


def summary(api="operational", web="degraded_performance", incidents=()):
    return {"status": {"indicator": "minor", "description": "Partially Degraded Service"},
            "components": [{"id": WEB, "name": "claude.ai", "status": web},
                           {"id": API, "name": "Claude API (api.anthropic.com)", "status": api}],
            "incidents": list(incidents)}


class Component(unittest.TestCase):
    def test_claude_ai_trouble_is_ignored(self):
        inc = {"name": "Unable to join meetings", "status": "investigating", "impact": "major", "components": [{"id": WEB}]}
        self.assertEqual(status.parse_component(summary(incidents=[inc]), "Claude API"), ("none", "Operational", ""))

    def test_api_trouble_counts(self):
        inc = {"name": "Elevated API errors", "status": "investigating", "impact": "major", "components": [{"id": API}]}
        self.assertEqual(status.parse_component(summary(api="degraded_performance", incidents=[inc]), "Claude API"),
                         ("major", "Degraded performance", "Elevated API errors"))
        self.assertEqual(status.parse_component(summary(api="major_outage"), "Claude API")[0], "critical")

    def test_missing_component_raises(self):
        with self.assertRaises(ValueError):
            status.parse_component(summary(), "Nope")



class WebSDR(unittest.TestCase):
    def test_parse_websdr(self):
        m = {"openwebrx": {"users": 3}, "pskreporter": {"spots": {"count": 184809}}}
        self.assertEqual(status.parse_websdr(m, {"max_clients": 20, "version": "v1.2.126"}),
                         ("none", "Up · 3 listeners of 20", "OpenWebRX v1.2.126, 184,809 spots sent to PSK Reporter since restart"))
        self.assertEqual(status.parse_websdr({"openwebrx": {"users": 1}})[1], "Up · 1 listener")

    def test_down(self):
        with mock.patch.object(status.requests, "get", side_effect=status.requests.ConnectionError("refused")):
            self.assertEqual(status.poll_websdr("https://x.example")[:2], ("critical", "Not responding"))

if __name__ == "__main__":
    unittest.main()
