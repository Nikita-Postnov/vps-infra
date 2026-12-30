"""Direct TLS runner routing, without executing the provisioning script."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "nginx" / "miniapp-direct"
GENERATOR = ROOT / "scripts" / "setup_direct.py"
DOMAIN = "45-15-252-19.sslip.io"
IP = "45.15.252.19"


def generated(cert_exists):
    tree = ast.parse(GENERATOR.read_text())
    fn = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "nginx_site")
    scope = {"os": SimpleNamespace(path=SimpleNamespace(exists=lambda _: cert_exists)),
             "WEBROOT": "/var/www/letsencrypt"}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(GENERATOR), "exec"), scope)
    return scope["nginx_site"](DOMAIN, IP)


class DirectRunnerRoutes(unittest.TestCase):
    def test_generator_matches_checked_in_config(self):
        self.assertEqual(generated(True), CONFIG.read_text())

    def test_only_exact_runner_assets_change_http_surface(self):
        config = generated(True)
        self.assertEqual(config.count("root /var/www/nprunner;"), 3)
        self.assertIn("location = / {\n        root /var/www/nprunner;\n        try_files /index.html =404;", config)
        for name in ("progress.js", "three.min.js"):
            self.assertIn(f"location = /js/{name} {{\n        root /var/www/nprunner;\n        try_files $uri =404;", config)
        self.assertNotIn("location /js/", config)
        self.assertEqual(config.count("location / { return 404; }"), 1)
        self.assertIn("location /miniapp {\n        proxy_pass http://127.0.0.1:8081/miniapp;", config)
        self.assertIn("location /api/ {\n        proxy_pass http://127.0.0.1:8081/api/;", config)
        self.assertIn("location /vkapp {\n        proxy_pass http://127.0.0.1:8081/vkapp;", config)

    def test_http_only_before_certificate_unchanged(self):
        self.assertIn("location / { return 301 https://$host$request_uri; }", generated(False))
        self.assertNotIn("ssl_certificate", generated(False))
        self.assertNotIn("root /var/www/nprunner", generated(False))


if __name__ == "__main__":
    unittest.main()
