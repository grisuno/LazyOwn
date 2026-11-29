"""Tests for the masquerade profile catalogue and the C2 wiring surfaces."""

from __future__ import annotations

import json
import os
import ssl
import sys
import unittest
import unittest.mock as mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from flask import Flask  # noqa: E402

from core.masquerade_profiles import (  # noqa: E402
    DEFAULT_PROFILE_NAME,
    http_date,
    profile_names,
    profile_summary,
    render_error_body,
    render_raw_response,
    resolve_profile,
    shape_headers,
    ssl_cipher_list,
    tls_min_version,
)

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def _cert_paths() -> tuple[str, str]:
    """Return the repository TLS pair paths."""
    return os.path.join(_REPO_ROOT, "cert.pem"), os.path.join(_REPO_ROOT, "key.pem")


class ResolveProfileSpec(unittest.TestCase):
    def test_known_profiles_resolve(self):
        for name in profile_names():
            self.assertEqual(resolve_profile(name).name, name)

    def test_unknown_name_falls_back_to_default(self):
        self.assertEqual(resolve_profile("bogus").name, DEFAULT_PROFILE_NAME)
        self.assertEqual(resolve_profile("").name, DEFAULT_PROFILE_NAME)


class ShapeHeadersSpec(unittest.TestCase):
    def test_identifying_headers_replaced(self):
        tomcat = resolve_profile("tomcat9")
        shaped = shape_headers(
            tomcat,
            [
                ("Content-Type", "application/json"),
                ("X-Powered-By", "PHP/8.1"),
                ("Content-Length", "2"),
                ("X-Secret-Internal", "true"),
            ],
        )
        mapping = dict(shaped)
        names = [name.lower() for name, _value in shaped]
        self.assertNotIn("server", names)
        self.assertEqual(mapping.get("X-Powered-By"), "Servlet/4.0 JSP/2.3")
        self.assertIn("x-secret-internal", names)

    def test_iis_extra_headers_present_in_order(self):
        iis = resolve_profile("iis85")
        shaped = shape_headers(iis, [("Content-Type", "text/html"), ("Content-Length", "5")])
        mapping = dict(shaped)
        names = [name.lower() for name, _value in shaped]
        self.assertEqual(mapping.get("X-Powered-By"), "ASP.NET")
        self.assertEqual(mapping.get("X-AspNet-Version"), "4.0.30319")
        self.assertLess(names.index("x-powered-by"), names.index("content-type"))

    def test_keep_handled_injects_server(self):
        tomcat = resolve_profile("tomcat9")
        shaped = shape_headers(tomcat, [("Content-Length", "3")], keep_handled=True)
        self.assertEqual(dict(shaped).get("Server"), "Apache-Coyote/1.1")

    def test_generic_profile_suppresses_identifiers(self):
        generic = resolve_profile("generic")
        shaped = shape_headers(
            generic,
            [("Server", "Werkzeug/3.0"), ("X-Powered-By", "Express"), ("Content-Type", "text/plain")],
        )
        names = [name.lower() for name, _value in shaped]
        self.assertNotIn("server", names)
        self.assertNotIn("x-powered-by", names)
        self.assertIn("content-type", names)


class RenderRawResponseSpec(unittest.TestCase):
    def test_tomcat_wire_fingerprint(self):
        raw = render_raw_response(resolve_profile("tomcat9"), 404)
        text = raw.decode("utf-8")
        head, _, body = text.partition("\r\n\r\n")
        header_lines = head.split("\r\n")[1:]
        names = [line.split(":", 1)[0] for line in header_lines]
        self.assertTrue(text.startswith("HTTP/1.1 404 Not Found\r\n"))
        self.assertEqual(names[:4], ["Date", "Server", "X-Powered-By", "Content-Type"])
        header_map = dict(line.split(": ", 1) for line in header_lines)
        self.assertEqual(int(header_map["Content-Length"]), len(body.encode("utf-8")))
        self.assertIn("Apache-Coyote/1.1", head)
        self.assertIn("HTTP Status 404", body)

    def test_generic_profile_has_no_server_line(self):
        raw = render_raw_response(resolve_profile("generic"), 404)
        head = raw.decode("utf-8").split("\r\n\r\n", 1)[0]
        self.assertNotIn("Server:", head)

    def test_error_body_fallback_is_generic(self):
        body = render_error_body(resolve_profile("tomcat9"), 403)
        self.assertIn("403", body)
        self.assertNotIn("Tomcat", body)

    def test_content_length_matches_body(self):
        raw = render_raw_response(resolve_profile("iis85"), 404)
        head, _, body = raw.decode("utf-8").partition("\r\n\r\n")
        header_map = dict(line.split(": ", 1) for line in head.split("\r\n")[1:])
        self.assertEqual(int(header_map["Content-Length"]), len(body.encode("utf-8")))


class DateAndTlsSpec(unittest.TestCase):
    def test_http_date_is_locale_safe(self):
        stamp = http_date(1764372000.0)
        self.assertRegex(
            stamp,
            r"^(Mon|Tue|Wed|Thu|Fri|Sat|Sun), \d{2} "
            r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) \d{4} \d{2}:\d{2}:\d{2} GMT$",
        )

    def test_cipher_helpers(self):
        tomcat = resolve_profile("tomcat9")
        self.assertEqual(ssl_cipher_list(tomcat), tomcat.tls_ciphers)
        self.assertIn("AES128-SHA", ssl_cipher_list(tomcat))
        self.assertEqual(tls_min_version(tomcat), "TLSv1_2")

    def test_profile_summary_is_json_safe(self):
        for name in profile_names():
            summary = profile_summary(resolve_profile(name))
            json.dumps(summary)
            self.assertIn("server", summary)


class ProfileRealismSpec(unittest.TestCase):
    def test_every_profile_cipher_string_is_accepted(self):
        import ssl as ssl_module

        from core.masquerade_profiles import server_ssl_context

        cert, key = _cert_paths()
        if not (os.path.isfile(cert) and os.path.isfile(key)):
            self.skipTest("cert.pem/key.pem not present in repository root")
        for name in profile_names():
            profile = resolve_profile(name)
            try:
                context = server_ssl_context(profile, cert, key)
            except ssl_module.SSLError as exc:
                self.fail(f"profile {name} cipher string rejected by OpenSSL: {exc}")
            self.assertEqual(context.minimum_version, ssl_module.TLSVersion.TLSv1_2)

    def test_old_stacks_never_negotiate_tls13(self):
        import ssl as ssl_module

        from core.masquerade_profiles import server_ssl_context

        cert, key = _cert_paths()
        if not (os.path.isfile(cert) and os.path.isfile(key)):
            self.skipTest("cert.pem/key.pem not present in repository root")
        for name in ("tomcat9", "iis85"):
            context = server_ssl_context(resolve_profile(name), cert, key)
            self.assertEqual(context.maximum_version, ssl_module.TLSVersion.TLSv1_2)

    def test_tomcat9_servlet_version_matches_name(self):
        profile = resolve_profile("tomcat9")
        self.assertIn("Servlet/4.0", profile.powered_by)

    def test_no_profile_advertises_unsupported_alpn(self):
        from core.masquerade_profiles import server_ssl_context

        cert, key = _cert_paths()
        if not (os.path.isfile(cert) and os.path.isfile(key)):
            self.skipTest("cert.pem/key.pem not present in repository root")
        for name in profile_names():
            profile = resolve_profile(name)
            for protocol in profile.alpn:
                self.assertEqual(protocol, "http/1.1", f"profile {name} advertises {protocol} but the stack only speaks HTTP/1.1")

    def test_no_legacy_des_cipher_survives(self):
        for name in profile_names():
            self.assertNotIn("DES-CBC3", resolve_profile(name).tls_ciphers)


class ContentTypeDedupSpec(unittest.TestCase):
    def test_explicit_content_type_replaces_profile_default(self):
        from core.masquerade_profiles import render_raw_response

        raw = render_raw_response(
            resolve_profile("tomcat9"),
            200,
            extra_headers=[("Content-Type", "application/json"), ("X-Request-Id", "req-1")],
            body='{"ok": true}',
        )
        head = raw.decode("utf-8").split("\r\n\r\n", 1)[0]
        content_types = [line for line in head.split("\r\n") if line.lower().startswith("content-type:")]
        self.assertEqual(len(content_types), 1)
        self.assertEqual(content_types[0].lower(), "content-type: application/json")

    def test_head_only_omits_body_keeps_length(self):
        from core.masquerade_profiles import render_raw_response

        raw = render_raw_response(resolve_profile("tomcat9"), 404, head_only=True)
        text = raw.decode("utf-8")
        self.assertIn("Content-Length: 619", text)
        self.assertFalse(text.endswith("Not Found</h1></body></html>"))


class OrchestratorConfigSpec(unittest.TestCase):
    def test_defaults(self):
        from modules.orchestrator_config import behavior_check_config, masquerade_config

        cfg = masquerade_config()
        self.assertIn(cfg["profile"], profile_names())
        self.assertIsInstance(cfg["enabled"], bool)
        self.assertIn("proxy", cfg)
        behavior = behavior_check_config()
        self.assertIsInstance(behavior["enabled"], bool)
        self.assertGreaterEqual(float(behavior["timeout_sec"]), 0.5)

    def test_payload_profile_wins(self):
        from modules import orchestrator_config

        with mock.patch.object(
            orchestrator_config,
            "_payload",
            return_value={"orchestrator": {"masquerade": {"profile": "iis85"}}},
        ):
            self.assertEqual(orchestrator_config.masquerade_config()["profile"], "iis85")

    def test_unknown_payload_profile_falls_back(self):
        from modules import orchestrator_config

        with mock.patch.object(
            orchestrator_config,
            "_payload",
            return_value={"orchestrator": {"masquerade": {"profile": "bogus"}}},
        ):
            self.assertEqual(
                orchestrator_config.masquerade_config()["profile"],
                orchestrator_config.FALLBACK_MASQUERADE["profile"],
            )

    def test_proxy_backends_normalized(self):
        from modules import orchestrator_config

        with mock.patch.object(
            orchestrator_config,
            "_payload",
            return_value={
                "orchestrator": {
                    "masquerade": {
                        "proxy": {
                            "ports": "9999",
                            "tls_ports": [70000, "not-a-port", 18082],
                            "backends": {"8080": "127.0.0.1:9000", "bad": "x:y"},
                        }
                    }
                }
            },
        ):
            cfg = orchestrator_config.masquerade_config()["proxy"]
        self.assertEqual(cfg["ports"], [9999])
        self.assertEqual(cfg["tls_ports"], [18082])
        self.assertEqual(cfg["backends"], {"8080": ["127.0.0.1", 9000]})

    def test_validate_accepts_new_sections(self):
        from modules.orchestrator_config import validate_config

        data = {
            "version": 1,
            "stages": {},
            "profiles": {
                "default": {
                    "masquerade": {"enabled": True, "profile": "nginx125"},
                    "behavior_check": {"enabled": False},
                }
            },
        }
        self.assertEqual(validate_config(data), [])


class FlaskHookSpec(unittest.TestCase):
    def _app(self) -> Flask:
        from lazyc2.extensions.masquerade import apply_masquerade

        app = Flask(__name__)

        @app.route("/ok")
        def _ok():
            return {"ok": True}

        apply_masquerade(app)
        return app

    def test_hook_is_idempotent(self):
        from lazyc2.extensions.masquerade import apply_masquerade

        app = self._app()
        apply_masquerade(app)
        hooks = app.after_request_funcs.get(None, [])
        shaped = [fn for fn in hooks if getattr(fn, "__name__", "") == "_shape_masquerade_headers"]
        self.assertEqual(len(shaped), 1)

    def test_response_headers_shaped(self):
        client = self._app().test_client()
        response = client.get("/missing")
        self.assertEqual(response.status_code, 404)
        names = list(response.headers.keys())
        self.assertNotIn("Server", names)
        self.assertEqual(response.headers.get("X-Powered-By"), "Servlet/4.0 JSP/2.3")
        self.assertEqual(names[0].lower(), "x-powered-by")

    def test_werkzeug_default_error_bodies_replaced(self):
        client = self._app().test_client()
        response = client.get("/missing")
        body = response.get_data()
        self.assertIn(b"HTTP Status 404", body)
        self.assertNotIn(b"<html lang=en>", body)
        self.assertEqual(int(response.headers["Content-Length"]), len(body))

    def test_json_api_bodies_untouched(self):
        client = self._app().test_client()
        response = client.get("/ok")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"ok": True})
        self.assertEqual(response.headers.get("X-Powered-By"), "Servlet/4.0 JSP/2.3")


class ListenerOptionsSpec(unittest.TestCase):
    def test_disabled_yields_empty_options(self):
        from lazyc2.extensions import masquerade as masq

        with mock.patch.object(masq, "resolved_config", return_value={"enabled": False, "profile": "", "proxy": {}}):
            self.assertEqual(masq.listener_options(True), {})

    def test_enabled_yields_handler_and_tls_context(self):
        from lazyc2.extensions import masquerade as masq

        cert, key = _cert_paths()
        if not (os.path.isfile(cert) and os.path.isfile(key)):
            self.skipTest("cert.pem/key.pem not present in repository root")
        with mock.patch.object(
            masq,
            "resolved_config",
            return_value={"enabled": True, "profile": "tomcat9", "proxy": {}},
        ):
            options = masq.listener_options(True)
        self.assertIn("request_handler", options)
        self.assertIn("ssl_context", options)
        self.assertEqual(options["request_handler"]._profile.server_header, "Apache-Coyote/1.1")

    def test_tls_context_shape(self):
        from lazyc2.extensions import masquerade as masq

        cert, key = _cert_paths()
        if not (os.path.isfile(cert) and os.path.isfile(key)):
            self.skipTest("cert.pem/key.pem not present in repository root")
        context = masq.masquerade_ssl_context(cert, key, resolve_profile("tomcat9"))
        self.assertEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)


if __name__ == "__main__":
    unittest.main()
