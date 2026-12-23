"""Regression checks for MiMo's chat-based speech protocol."""

import base64
import io
import json
from pathlib import Path
import tempfile
from typing import Any
import unittest
from unittest.mock import patch
import wave

import httpx

from deeptutor.services.config.model_catalog import ModelCatalogService
from deeptutor.services.config.provider_runtime import (
    resolve_stt_runtime_config,
    resolve_tts_runtime_config,
)
from deeptutor.services.voice.adapters import get_stt_adapter, get_tts_adapter
from deeptutor.services.voice.adapters.mimo import MiMoSTTAdapter, MiMoTTSAdapter
from deeptutor.services.voice.base import VoiceProviderError, VoiceProviderHTTPError
from deeptutor.services.voice.config import STTConfig, TTSConfig
from deeptutor.services.voice.options import voice_model_options


class MiMoTTSTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the MiMo wire protocol without making external requests."""

    async def invoke(
        self, config: TTSConfig, response: dict[str, Any], status: int = 200
    ) -> tuple[tuple[bytes, str], list[httpx.Request]]:
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(status, json=response)

        client_class = httpx.AsyncClient
        with patch(
            "deeptutor.services.voice.adapters.mimo.httpx.AsyncClient",
            side_effect=lambda **kwargs: client_class(
                transport=httpx.MockTransport(handler), **kwargs
            ),
        ):
            result = await MiMoTTSAdapter().synthesize("你好", config)
        return result, requests

    def config(self, **kwargs: Any) -> TTSConfig:
        return TTSConfig(
            model="mimo-v2.5-tts",
            base_url="https://api.xiaomimimo.com/v1",
            api_key="test-key",
            response_format="wav",
            **kwargs,
        )

    async def test_request_roles_voice_and_base64_decode(self) -> None:
        audio = b"RIFF-test-audio"
        result, requests = await self.invoke(
            self.config(voice="苏打", instructions="用平静的语气朗读"),
            {"choices": [{"message": {"audio": {"data": base64.b64encode(audio).decode()}}}]},
        )
        self.assertEqual(result, (audio, "audio/wav"))
        self.assertEqual(len(requests), 1)
        request = requests[0]
        self.assertEqual(str(request.url), "https://api.xiaomimimo.com/v1/chat/completions")
        self.assertEqual(request.headers["Authorization"], "Bearer test-key")
        self.assertEqual(
            json.loads(request.content),
            {
                "model": "mimo-v2.5-tts",
                "messages": [
                    {"role": "user", "content": "用平静的语气朗读"},
                    {"role": "assistant", "content": "你好"},
                ],
                "audio": {"format": "wav", "voice": "苏打"},
                "stream": False,
            },
        )

    async def test_pcm_alias_preserves_explicit_voice(self) -> None:
        config = self.config()
        config.base_url += "/chat/completions"
        config.response_format = "pcm"
        config.voice = "account-voice"
        result, requests = await self.invoke(
            config, {"choices": [{"message": {"audio": {"data": "AAABAA=="}}}]}
        )
        self.assertEqual(result, (b"\x00\x00\x01\x00", "audio/pcm;rate=24000;channels=1"))
        self.assertEqual(
            json.loads(requests[0].content)["audio"], {"format": "pcm16", "voice": "account-voice"}
        )
        self.assertEqual(str(requests[0].url), config.base_url)

    async def test_bad_audio_and_http_failure(self) -> None:
        for response in [
            {},
            {"choices": []},
            {"choices": [{"message": {"audio": {"data": "not-base64!"}}}]},
            {"choices": [{"message": {"audio": {"data": ""}}}]},
            {"choices": [{"message": {"audio": {"data": None}}}]},
        ]:
            with self.subTest(response=response), self.assertRaises(VoiceProviderError):
                await self.invoke(self.config(), response)
        with self.assertRaises(VoiceProviderHTTPError) as raised:
            await self.invoke(self.config(), {"error": {"message": "unauthorized"}}, 401)
        self.assertEqual(raised.exception.status_code, 401)

    async def test_unsupported_parameters_fail_before_request(self) -> None:
        for field, value in (
            ("model", "mimo-v2.5-tts-voiceclone"),
            ("response_format", "mp3"),
            ("speed", 1.2),
        ):
            config = self.config()
            setattr(config, field, value)
            with self.subTest(field=field):
                with patch("deeptutor.services.voice.adapters.mimo.httpx.AsyncClient") as client:
                    with self.assertRaises(VoiceProviderError):
                        await MiMoTTSAdapter().synthesize("你好", config)
                client.assert_not_called()

    def test_linked_catalog_selects_native_adapter_and_defaults(self) -> None:
        ref = {"connection_id": "mimo", "binding": "xiaomi_mimo"}
        catalog = {
            "connections": [
                {
                    "id": "mimo",
                    "provider": "xiaomi_mimo",
                    "source_service": "llm",
                    "base_url": "https://api.xiaomimimo.com/v1",
                    "api_key": "test-key",
                }
            ],
            "services": {
                "tts": {
                    "active_profile_id": "profile",
                    "active_model_id": "model",
                    "profiles": [
                        {
                            "id": "profile",
                            "provider_ref": ref,
                            "models": [
                                {
                                    "id": "model",
                                    "model": "mimo-v2.5-tts",
                                    "provider_ref": ref,
                                }
                            ],
                        }
                    ],
                }
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            service = ModelCatalogService(Path(directory) / "catalog.json")
            config = resolve_tts_runtime_config(catalog, service=service)
        self.assertEqual(config.provider_name, "xiaomi_mimo")
        self.assertEqual(config.adapter, "mimo_tts")
        self.assertEqual(config.voice, "")
        self.assertEqual(config.response_format, "wav")
        self.assertEqual(config.api_key, "test-key")
        self.assertIsInstance(get_tts_adapter(config.adapter), MiMoTTSAdapter)
        options = voice_model_options("xiaomi_mimo", "tts", config.model)
        self.assertEqual(options["voices"], [])
        self.assertTrue(options["instructions"])


class MiMoSTTTests(unittest.IsolatedAsyncioTestCase):
    """Exercise MiMo's chat-completions speech-recognition protocol."""

    def wav(self) -> bytes:
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(16000)
            audio.writeframes(b"\x00\x00" * 1600)
        return buffer.getvalue()

    def config(self, **kwargs: Any) -> STTConfig:
        return STTConfig(
            model="mimo-v2.5-asr",
            base_url="https://api.xiaomimimo.com/v1",
            api_key="test-key",
            **kwargs,
        )

    async def invoke(
        self, config: STTConfig, response: dict[str, Any], status: int = 200
    ) -> tuple[str, list[httpx.Request]]:
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(status, json=response)

        client_class = httpx.AsyncClient
        with patch(
            "deeptutor.services.voice.adapters.mimo.httpx.AsyncClient",
            side_effect=lambda **kwargs: client_class(
                transport=httpx.MockTransport(handler), **kwargs
            ),
        ):
            text = await MiMoSTTAdapter().transcribe(
                self.wav(), config, filename="recording.webm", content_type="audio/webm"
            )
        return text, requests

    async def test_request_encodes_wav_as_audio_input(self) -> None:
        text, requests = await self.invoke(
            self.config(language="zh"), {"choices": [{"message": {"content": "你好"}}]}
        )
        self.assertEqual(text, "你好")
        self.assertEqual(len(requests), 1)
        request = requests[0]
        self.assertEqual(str(request.url), "https://api.xiaomimimo.com/v1/chat/completions")
        self.assertEqual(request.headers["Authorization"], "Bearer test-key")
        payload = json.loads(request.content)
        self.assertEqual(payload["model"], "mimo-v2.5-asr")
        self.assertEqual(payload["asr_options"], {"language": "zh"})
        content = payload["messages"][0]["content"][0]
        self.assertEqual(content["type"], "input_audio")
        self.assertTrue(content["input_audio"]["data"].startswith("data:audio/wav;base64,"))
        encoded = content["input_audio"]["data"].split(",", 1)[1]
        self.assertGreater(len(base64.b64decode(encoded)), 0)

    async def test_language_outside_auto_zh_en_falls_back_to_auto(self) -> None:
        _, requests = await self.invoke(
            self.config(language="ja"), {"choices": [{"message": {"content": ""}}]}
        )
        self.assertEqual(json.loads(requests[0].content)["asr_options"], {"language": "auto"})

    async def test_bad_payload_and_http_failure(self) -> None:
        for response in [{}, {"choices": []}, {"choices": [{"message": {}}]}]:
            with self.subTest(response=response), self.assertRaises(VoiceProviderError):
                await self.invoke(self.config(), response)
        with self.assertRaises(VoiceProviderHTTPError) as raised:
            await self.invoke(self.config(), {"error": {"message": "unauthorized"}}, 401)
        self.assertEqual(raised.exception.status_code, 401)

    def test_linked_catalog_selects_stt_adapter_and_defaults(self) -> None:
        ref = {"connection_id": "mimo", "binding": "xiaomi_mimo"}
        catalog = {
            "connections": [
                {
                    "id": "mimo",
                    "provider": "xiaomi_mimo",
                    "source_service": "llm",
                    "base_url": "",
                    "api_key": "test-key",
                    "service_overrides": {
                        "stt": {"enabled": True, "binding": "xiaomi_mimo"}
                    },
                }
            ],
            "services": {
                "stt": {
                    "active_profile_id": "profile",
                    "active_model_id": "model",
                    "profiles": [
                        {
                            "id": "profile",
                            "binding": "xiaomi_mimo",
                            "provider_ref": {
                                **ref,
                                "default_base_url": "https://api.xiaomimimo.com/v1",
                            },
                            "models": [
                                {
                                    "id": "model",
                                    "model": "mimo-v2.5-asr",
                                    "provider_ref": {
                                        **ref,
                                        "default_base_url": "https://api.xiaomimimo.com/v1",
                                    },
                                }
                            ],
                        }
                    ],
                }
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            service = ModelCatalogService(Path(directory) / "catalog.json")
            config = resolve_stt_runtime_config(catalog, service=service)
        self.assertEqual(config.provider_name, "xiaomi_mimo")
        self.assertEqual(config.adapter, "mimo_stt")
        self.assertEqual(config.model, "mimo-v2.5-asr")
        self.assertEqual(config.base_url, "https://api.xiaomimimo.com/v1")
        self.assertEqual(config.api_key, "test-key")
        self.assertIsInstance(get_stt_adapter(config.adapter), MiMoSTTAdapter)
        options = voice_model_options("xiaomi_mimo", "stt", config.model)
        self.assertEqual(options["id"], "mimo-v2.5-asr")
        self.assertEqual(
            [item["id"] for item in options["languages"]], ["auto", "zh", "en"]
        )


if __name__ == "__main__":
    unittest.main()
