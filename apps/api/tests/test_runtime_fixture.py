from pathlib import Path
import os
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen

from apps.api.tests.runtime_fixture import ControlledProvider, IsolatedWorkbench, fixture_termination


class RuntimeIsolationTests(unittest.TestCase):
    def test_explicit_tls_material_is_reused_without_trust_mutation_or_deletion(self):
        import ssl
        with patch.dict(os.environ, {"SN_WB_FIXTURE_TLS_DIR": ""}), ControlledProvider(tls=True) as owner:
            before = owner.cert.read_bytes()
            with patch.dict(os.environ, {"SN_WB_FIXTURE_TLS_DIR": str(owner.cert.parent)}):
                with ControlledProvider(tls=True) as provider:
                    self.assertEqual(provider.cert, owner.cert.resolve())
                    self.assertIsNone(provider.tls_directory)
                    context = ssl.create_default_context(cafile=str(owner.cert))
                    with urlopen(Request(provider.url, data=b"{}"), context=context, timeout=3) as response:
                        self.assertEqual(response.status, 200)
            self.assertEqual(owner.cert.read_bytes(), before)
            self.assertTrue((owner.cert.parent / "fixture-key.pem").is_file())

    def test_explicit_tls_material_rejects_invalid_scope_and_public_key_permissions(self):
        import tempfile
        with patch.dict(os.environ, {"SN_WB_FIXTURE_TLS_DIR": "relative"}):
            with self.assertRaises(ValueError):
                ControlledProvider(tls=True).__enter__()
        with tempfile.TemporaryDirectory(prefix="sn-wb-tls-invalid-") as directory:
            root = Path(directory)
            (root / "fixture-ca.pem").write_text("invalid fixture certificate", encoding="utf-8")
            key = root / "fixture-key.pem"
            key.write_text("invalid fixture key", encoding="utf-8")
            key.chmod(0o644)
            with patch.dict(os.environ, {"SN_WB_FIXTURE_TLS_DIR": str(root)}):
                with self.assertRaisesRegex(ValueError, "private permissions"):
                    ControlledProvider(tls=True).__enter__()

    def test_sigterm_unwinds_private_fixture_and_restores_handler(self):
        import signal
        previous = signal.getsignal(signal.SIGTERM)
        with self.assertRaises(KeyboardInterrupt):
            with fixture_termination(), IsolatedWorkbench() as fixture:
                signal.raise_signal(signal.SIGTERM)
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)
        self.assertFalse(fixture.root.exists())

    def test_state_and_home_are_private_and_restored(self):
        from apps.api import workbench_config, workbench_support
        before = workbench_support.CONFIG_PATH
        before_home = os.environ.get("SN_CLI_HOME")
        with IsolatedWorkbench() as fixture:
            for path in (fixture.runtime_home, fixture.api_state, fixture.projects,
                         workbench_config.CONFIG_PATH, workbench_support.CONFIG_PATH):
                self.assertTrue(path.is_relative_to(fixture.root))
            self.assertNotEqual(Path(os.environ["SN_CLI_HOME"]), Path.home() / ".sn")
            workbench_support.write_json(workbench_support.CONFIG_PATH, {"profile": "fixture"})
            self.assertTrue((fixture.api_state / "config.json").is_file())
        self.assertEqual(workbench_support.CONFIG_PATH, before)
        self.assertEqual(os.environ.get("SN_CLI_HOME"), before_home)
        self.assertFalse(fixture.root.exists())

    def test_provider_is_loopback_and_uses_its_own_port(self):
        with ControlledProvider() as provider:
            self.assertNotIn(provider.server.server_port, (8765, 5678, 8080))
            with urlopen(Request(provider.url + "/v1/chat/completions", data=b"{}"), timeout=3) as response:
                self.assertEqual(response.status, 200)
            self.assertEqual(len(provider.requests), 1)
        self.assertFalse(provider.thread.is_alive())
