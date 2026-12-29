"""Contract tests verifying architectural Protocol ports and ABC enforcement."""

from pathlib import Path

from django.test import TestCase

from .ports import (
    AIProviderPort,
    BaseExportAdapter,
    ClockPort,
    RunnerPort,
    VoiceAdapterPort,
)
from .runner import ControlledRunnerAdapter


class ArchitecturalPortsTests(TestCase):
    def test_controlled_runner_adapter_satisfies_runner_port(self):
        adapter = ControlledRunnerAdapter()
        self.assertIsInstance(adapter, RunnerPort)

    def test_base_export_adapter_blocks_direct_and_incomplete_instantiation(self):
        with self.assertRaises(TypeError):
            BaseExportAdapter()  # type: ignore[abstract]

        class IncompleteExporter(BaseExportAdapter):
            pass

        with self.assertRaises(TypeError):
            IncompleteExporter()  # type: ignore[abstract]

        class SafeJsonExporter(BaseExportAdapter):
            def serialize(self, payload: dict) -> bytes:
                import json

                clean = {k: self.redact_text(str(v)) for k, v in payload.items()}
                return json.dumps(clean).encode('utf-8')

        exp = SafeJsonExporter()
        raw = exp.serialize({'note': 'api_key=leak999'})
        self.assertNotIn(b'leak999', raw)
        self.assertIn(b'[REDACTED]', raw)

    def test_reserved_ports_are_runtime_checkable(self):
        self.assertTrue(callable(getattr(AIProviderPort, 'complete_redacted', None)))
        self.assertTrue(callable(getattr(VoiceAdapterPort, 'transcribe_for_confirmation', None)))
        self.assertTrue(callable(getattr(ClockPort, 'local_today', None)))
        # Ensure non-conforming object does not satisfy VoiceAdapterPort
        self.assertNotIsInstance(Path('.'), VoiceAdapterPort)
