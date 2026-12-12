"""Starter unit test for {{PROJECT_NAME}}."""

import unittest

from {{PACKAGE_NAME}}.main import health


class TestHealth(unittest.TestCase):
    def test_health_ok(self) -> None:
        resp = health()
        self.assertEqual(resp["status"], "ok")
        self.assertEqual(resp["service"], "{{PROJECT_NAME}}")


if __name__ == "__main__":
    unittest.main()
