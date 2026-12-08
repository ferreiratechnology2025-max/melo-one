from __future__ import annotations

import asyncio
import math
import os
import site
import tempfile
import threading
from pathlib import Path
from typing import Any


_CUDA_DLL_HANDLES: list[Any] = []


def _configure_cuda_runtime() -> None:
    if os.name != "nt":
        return
    try:
        roots = [Path(site.getusersitepackages()), *map(Path, site.getsitepackages())]
    except (AttributeError, OSError):
        return
    for root in dict.fromkeys(roots):
        for relative in (Path("nvidia") / "cublas" / "bin", Path("nvidia") / "cudnn" / "bin"):
            directory = root / relative
            if not directory.is_dir():
                continue
            os.environ["PATH"] = str(directory) + os.pathsep + os.environ.get("PATH", "")
            if hasattr(os, "add_dll_directory"):
                try:
                    _CUDA_DLL_HANDLES.append(os.add_dll_directory(str(directory)))
                except OSError:
                    pass


_configure_cuda_runtime()

try:
    import edge_tts
except ImportError:  # pragma: no cover - exercised when the optional runtime is absent
    edge_tts = None  # type: ignore[assignment]

try:
    import torch
except ImportError:  # pragma: no cover - exercised when local recognition is absent
    torch = None  # type: ignore[assignment]

try:
    import av
    import numpy as np
except ImportError:  # pragma: no cover - exercised when local recognition is absent
    av = None  # type: ignore[assignment]
    np = None  # type: ignore[assignment]

try:
    from faster_whisper import WhisperModel
except ImportError:  # pragma: no cover - exercised when local recognition is absent
    WhisperModel = None  # type: ignore[assignment,misc]

from .mission_broker import MissionBroker


DEFAULT_VOICE = "pt-BR-AntonioNeural"
MAX_SPEECH_CHARS = 12_000
MAX_AUDIO_BYTES = 25 * 1024 * 1024
DEFAULT_WHISPER_MODEL = "turbo"


class VoiceError(Exception):
    pass


class VoiceService:
    """Edge TTS plus local Whisper recognition for the desktop interface."""

    def __init__(self, broker: MissionBroker):
        self.broker = broker
        self._voices: list[dict[str, Any]] | None = None
        self._voices_lock = threading.Lock()
        self._recognizer: Any | None = None
        self._recognizer_lock = threading.Lock()
        self._transcribe_lock = threading.Lock()

    def public_config(self) -> dict[str, Any]:
        values = self._settings()
        recognition = self.recognition_config()
        try:
            voices = self.available_voices()
            error = None
            available = True
        except VoiceError as exc:
            voices = []
            error = str(exc)
            available = False
        selected = values["voice"]
        if voices and selected not in {voice["short_name"] for voice in voices}:
            selected = voices[0]["short_name"]
        return {
            "provider": "Microsoft Edge TTS",
            "input": recognition["provider"],
            "available": available,
            "error": error,
            "selected_voice": selected,
            "rate": values["rate"],
            "volume": values["volume"],
            "auto_speak": values["auto_speak"],
            "continuous": values["continuous"],
            "voices": voices,
            "recognition": recognition,
        }

    def recognition_config(self) -> dict[str, Any]:
        device, device_name = self._device_info()
        available = WhisperModel is not None and av is not None and np is not None
        error = None if available else "Reconhecimento local Faster-Whisper indisponível neste ambiente"
        return {
            "provider": "Faster-Whisper local · Electron",
            "model": self._display_model(self._model_name()),
            "available": available,
            "error": error,
            "device": device,
            "device_name": device_name,
            "format": "WebM/Opus",
        }

    def transcribe(self, audio: bytes, content_type: str = "") -> str:
        if not audio or len(audio) > MAX_AUDIO_BYTES:
            raise ValueError("o áudio está vazio ou excede o limite local de 25 MB")
        if not self.recognition_config()["available"]:
            raise VoiceError("reconhecimento local Faster-Whisper indisponível neste ambiente")
        suffix = ".ogg" if "ogg" in content_type else ".webm"
        temporary_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as temporary:
                temporary.write(audio)
                temporary_path = temporary.name
            quality = self._inspect_audio(temporary_path)
            if quality["duration"] < 0.25 or quality["rms_db"] < -55:
                raise VoiceError("o áudio capturado está silencioso ou baixo demais para reconhecer a fala")
            with self._transcribe_lock:
                model = self._load_recognizer()
                segments, _ = model.transcribe(
                    temporary_path,
                    language="pt",
                    task="transcribe",
                    beam_size=5,
                    temperature=0,
                    vad_filter=True,
                    vad_parameters={"min_silence_duration_ms": 450, "speech_pad_ms": 250},
                    condition_on_previous_text=False,
                    no_speech_threshold=0.6,
                    log_prob_threshold=-1.0,
                    compression_ratio_threshold=2.4,
                )
                segments = list(segments)
            text = " ".join(
                segment.text.strip()
                for segment in segments
                if segment.text.strip()
                and getattr(segment, "no_speech_prob", 0.0) < 0.75
                and getattr(segment, "avg_logprob", 0.0) >= -1.4
            ).strip()
            if not text:
                raise VoiceError("nenhuma fala foi detectada no áudio")
            return text
        except VoiceError:
            raise
        except Exception as exc:
            raise VoiceError("o reconhecimento local não conseguiu interpretar o áudio") from exc
        finally:
            if temporary_path:
                try:
                    os.unlink(temporary_path)
                except OSError:
                    pass

    def _load_recognizer(self) -> Any:
        if self._recognizer is not None:
            return self._recognizer
        with self._recognizer_lock:
            if self._recognizer is None:
                if WhisperModel is None:
                    raise VoiceError("o pacote Faster-Whisper local não está instalado")
                try:
                    device, _ = self._device_info()
                    self._recognizer = WhisperModel(
                        self._model_name(),
                        device=device,
                        compute_type="float16" if device == "cuda" else "int8",
                    )
                except Exception as exc:
                    raise VoiceError("não foi possível carregar o modelo Faster-Whisper local") from exc
        return self._recognizer

    @staticmethod
    def _model_name() -> str:
        configured = os.getenv("MELO_WHISPER_MODEL", DEFAULT_WHISPER_MODEL).strip().casefold()
        return "turbo" if configured in {"large-v3-turbo", "turbo"} else configured or DEFAULT_WHISPER_MODEL

    @staticmethod
    def _display_model(model_name: str) -> str:
        return "large-v3-turbo" if model_name == "turbo" else model_name

    @staticmethod
    def _device_info() -> tuple[str, str]:
        try:
            import ctranslate2

            if ctranslate2.get_cuda_device_count() > 0:
                name = "NVIDIA CUDA"
                if torch is not None and torch.cuda.is_available():
                    name = torch.cuda.get_device_name(0)
                return "cuda", name
        except Exception:
            pass
        return "cpu", "CPU"

    @staticmethod
    def _inspect_audio(path: str) -> dict[str, float]:
        if av is None or np is None:
            return {"duration": 1.0, "rms_db": -20.0}
        total_frames = 0
        total_samples = 0
        square_sum = 0.0
        peak = 0.0
        with av.open(path) as container:
            stream = next((item for item in container.streams if item.type == "audio"), None)
            if stream is None or not stream.rate:
                return {"duration": 0.0, "rms_db": -120.0}
            for frame in container.decode(stream):
                raw = frame.to_ndarray()
                values = raw.astype(np.float32, copy=False)
                if np.issubdtype(raw.dtype, np.integer):
                    values /= np.iinfo(raw.dtype).max
                else:
                    values = np.clip(values, -1.0, 1.0)
                total_frames += frame.samples
                total_samples += values.size
                square_sum += float(np.square(values).sum())
                peak = max(peak, float(np.max(np.abs(values))))
        if not total_samples:
            return {"duration": 0.0, "rms_db": -120.0}
        rms = math.sqrt(square_sum / total_samples)
        return {
            "duration": total_frames / stream.rate,
            "rms_db": 20 * math.log10(max(rms, 1e-7)),
            "peak_db": 20 * math.log10(max(peak, 1e-7)),
        }

    def update_config(self, values: dict[str, Any]) -> dict[str, Any]:
        current = self._settings()
        voice = str(values.get("selected_voice", values.get("voice", current["voice"]))).strip() or DEFAULT_VOICE
        voices = self.available_voices()
        if voice not in {item["short_name"] for item in voices}:
            raise ValueError("a voz selecionada não está disponível em português do Brasil")
        rate = self._number(values.get("rate", current["rate"]), -50, 50, "a velocidade")
        volume = self._number(values.get("volume", current["volume"]), 0, 100, "o volume")
        auto_speak = self._boolean(values.get("auto_speak", current["auto_speak"]))
        continuous = self._boolean(values.get("continuous", current["continuous"]))
        self.broker.set_cognitive_setting("voice_name", voice)
        self.broker.set_cognitive_setting("voice_rate", str(rate))
        self.broker.set_cognitive_setting("voice_volume", str(volume))
        self.broker.set_cognitive_setting("voice_auto_speak", "true" if auto_speak else "false")
        self.broker.set_cognitive_setting("voice_continuous", "true" if continuous else "false")
        return self.public_config()

    def available_voices(self) -> list[dict[str, Any]]:
        if self._voices is not None:
            return self._voices
        if edge_tts is None:
            raise VoiceError("Microsoft Edge TTS não está instalado neste ambiente")
        with self._voices_lock:
            if self._voices is None:
                try:
                    voices = asyncio.run(edge_tts.list_voices())
                except Exception as exc:
                    raise VoiceError("Microsoft Edge TTS está indisponível; a resposta escrita continua funcionando") from exc
                self._voices = [
                    {
                        "short_name": item["ShortName"],
                        "name": item.get("Name", item["ShortName"]),
                        "gender": item.get("Gender", ""),
                        "locale": item.get("Locale", "pt-BR"),
                        "friendly_name": item.get("FriendlyName", item["ShortName"]),
                    }
                    for item in voices
                    if item.get("Locale") == "pt-BR"
                ]
                if not self._voices:
                    raise VoiceError("nenhuma voz PT-BR foi disponibilizada pelo Microsoft Edge TTS")
        return self._voices

    def synthesize(self, text: str, values: dict[str, Any] | None = None) -> bytes:
        text = text.strip()
        if not text or len(text) > MAX_SPEECH_CHARS:
            raise ValueError("o texto para voz está vazio ou excede o limite local")
        current = self._settings()
        values = values or {}
        voice = str(values.get("selected_voice", values.get("voice", current["voice"]))).strip() or current["voice"]
        voices = self.available_voices()
        if voice not in {item["short_name"] for item in voices}:
            raise ValueError("a voz selecionada não está disponível em português do Brasil")
        rate = self._number(values.get("rate", current["rate"]), -50, 50, "a velocidade")
        volume = self._number(values.get("volume", current["volume"]), 0, 100, "o volume")
        if edge_tts is None:  # defensive; available_voices already checks this
            raise VoiceError("Microsoft Edge TTS não está instalado neste ambiente")
        try:
            return asyncio.run(self._stream_audio(text, voice, rate, volume))
        except VoiceError:
            raise
        except Exception as exc:
            raise VoiceError("Microsoft Edge TTS não conseguiu gerar o áudio; a resposta escrita continua funcionando") from exc

    async def _stream_audio(self, text: str, voice: str, rate: int, volume: int) -> bytes:
        communicate = edge_tts.Communicate(text, voice, rate=self._edge_rate(rate), volume=self._edge_volume(volume))
        chunks: list[bytes] = []
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio":
                chunks.append(chunk["data"])
        audio = b"".join(chunks)
        if not audio:
            raise VoiceError("Microsoft Edge TTS não retornou áudio")
        return audio

    def _settings(self) -> dict[str, Any]:
        return {
            "voice": self.broker.cognitive_setting("voice_name", DEFAULT_VOICE) or DEFAULT_VOICE,
            "rate": self._stored_number("voice_rate", 0, -50, 50),
            "volume": self._stored_number("voice_volume", 100, 0, 100),
            "auto_speak": self._stored_boolean("voice_auto_speak", False),
            "continuous": self._stored_boolean("voice_continuous", False),
        }

    def _stored_number(self, key: str, default: int, minimum: int, maximum: int) -> int:
        try:
            value = int(self.broker.cognitive_setting(key, str(default)) or default)
        except ValueError:
            value = default
        return max(minimum, min(maximum, value))

    def _stored_boolean(self, key: str, default: bool) -> bool:
        value = self.broker.cognitive_setting(key, "true" if default else "false")
        return str(value).lower() not in {"false", "0", "off", "desativado", "desativada"}

    @staticmethod
    def _number(value: Any, minimum: int, maximum: int, label: str) -> int:
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{label} deve ser um número inteiro") from exc
        if not minimum <= number <= maximum:
            raise ValueError(f"{label} deve estar entre {minimum} e {maximum}")
        return number

    @staticmethod
    def _boolean(value: Any) -> bool:
        if isinstance(value, bool):
            return value
        return str(value).lower() not in {"false", "0", "off", "desativado", "desativada"}

    @staticmethod
    def _edge_rate(value: int) -> str:
        return f"{value:+d}%"

    @staticmethod
    def _edge_volume(value: int) -> str:
        return f"{value - 100:+d}%"
