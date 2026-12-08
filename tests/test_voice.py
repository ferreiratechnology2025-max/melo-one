import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from control_os.mission_broker import MissionBroker
from control_os.voice import VoiceService


class FakeCommunicate:
    calls = []

    def __init__(self, text, voice, rate, volume):
        self.calls.append((text, voice, rate, volume))

    async def stream(self):
        yield {"type": "audio", "data": b"fake-mp3"}


async def fake_list_voices():
    return [
        {"ShortName": "pt-BR-AntonioNeural", "Name": "Antonio", "Gender": "Male", "Locale": "pt-BR", "FriendlyName": "Antonio PT-BR"},
        {"ShortName": "pt-BR-FranciscaNeural", "Name": "Francisca", "Gender": "Female", "Locale": "pt-BR", "FriendlyName": "Francisca PT-BR"},
        {"ShortName": "en-US-JennyNeural", "Name": "Jenny", "Gender": "Female", "Locale": "en-US", "FriendlyName": "Jenny"},
    ]


class VoiceTests(unittest.TestCase):
    def test_preferences_filter_voices_persist_and_synthesize(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            broker = MissionBroker(root, db_path=root / "data" / "missions.db", codex_path="codex-not-installed")
            fake_edge_tts = SimpleNamespace(list_voices=fake_list_voices, Communicate=FakeCommunicate)
            try:
                with patch("control_os.voice.edge_tts", fake_edge_tts):
                    service = VoiceService(broker)
                    config = service.public_config()
                    self.assertEqual([voice["short_name"] for voice in config["voices"]], ["pt-BR-AntonioNeural", "pt-BR-FranciscaNeural"])
                    updated = service.update_config({"selected_voice": "pt-BR-FranciscaNeural", "rate": 10, "volume": 80, "auto_speak": True, "continuous": True})
                    self.assertEqual(updated["selected_voice"], "pt-BR-FranciscaNeural")
                    self.assertTrue(updated["auto_speak"])
                    self.assertTrue(updated["continuous"])
                    self.assertEqual(service.synthesize("Olá"), b"fake-mp3")
                    self.assertEqual(FakeCommunicate.calls[-1], ("Olá", "pt-BR-FranciscaNeural", "+10%", "-20%"))
            finally:
                broker.close()


if __name__ == "__main__":
    unittest.main()
