from __future__ import annotations

import re
import unittest
from pathlib import Path

STACK_DIR = Path(__file__).resolve().parent.parent


class SecurityAndContractTests(unittest.TestCase):
    def test_compose_hardening_and_pins(self) -> None:
        text = (STACK_DIR / "compose.yaml").read_text(encoding="utf-8")
        self.assertIn("glanceapp/glance:v0.8.9@sha256:", text)
        self.assertIn("henrygd/beszel:0.21.2@sha256:", text)
        self.assertIn('restart: "no"', text)
        self.assertIn("read_only: true", text)
        self.assertIn("no-new-privileges:true", text)
        self.assertIn("cap_drop:", text)
        self.assertIn("127.0.0.1:${GLANCE_BIND_PORT:-8181}:8080", text)
        self.assertIn("127.0.0.1:${BESZEL_BIND_PORT:-8090}:8090", text)
        self.assertIn("create_host_path: false", text)
        self.assertNotIn("/var/run/docker.sock", text)
        self.assertNotIn("/srv/dados", text)

    def test_systemd_units_enforce_mounts_and_limits(self) -> None:
        for name in ("brina-beszel-agent.service", "brina-health.service"):
            text = (STACK_DIR / "systemd" / name).read_text(encoding="utf-8")
            self.assertIn("RequiresMountsFor=/srv/dados", text)
            self.assertIn("AssertPathIsMountPoint=/srv/dados", text)
            self.assertIn("BindsTo=srv-dados.mount", text)
            self.assertIn("check-mount.sh", text)

        agent = (STACK_DIR / "systemd" / "brina-beszel-agent.service").read_text(encoding="utf-8")
        self.assertIn("LoadCredential=agent.key:", agent)
        self.assertIn("LoadCredential=agent.token:", agent)
        self.assertNotIn("45876", agent)

        health_svc = (STACK_DIR / "systemd" / "brina-health.service").read_text(encoding="utf-8")
        self.assertIn("PrivateNetwork=yes", health_svc)
        self.assertIn("/run/brina-health/public/status.json", health_svc)

    def test_glance_health_js_uses_textcontent_and_harmonized_path(self) -> None:
        js = (STACK_DIR / "glance" / "health.js").read_text(encoding="utf-8")
        self.assertIn("/assets/status.json", js)
        self.assertIn("textContent", js)
        self.assertNotIn("innerHTML", js)

    def test_no_obvious_secrets_committed(self) -> None:
        secret_patterns = [
            re.compile(r"BEGIN [A-Z ]*PRIVATE KEY"),
            re.compile(r"\b[0-9]{8,10}:[A-Za-z0-9_-]{35}\b"),
            re.compile(r"ghp_[A-Za-z0-9]{30,}"),
            re.compile(r"sk-[A-Za-z0-9]{20,}"),
        ]
        for path in STACK_DIR.rglob("*"):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            content = path.read_text(encoding="utf-8", errors="ignore")
            for pat in secret_patterns:
                self.assertIsNone(pat.search(content), f"Potential secret in {path}")


if __name__ == "__main__":
    unittest.main()
