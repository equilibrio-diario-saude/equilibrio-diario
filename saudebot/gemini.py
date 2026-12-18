"""Cliente mínimo da Gemini API (REST) com guarda de cota. Use uma chave de projeto SEM faturamento:
assim o Google só aplica o nível gratuito e não há como gerar cobrança."""
from __future__ import annotations

import base64
import json
import time

import requests

from .core import QuotaGuard, log, secret

API = "https://generativelanguage.googleapis.com/v1beta/models"


class GeminiUnavailable(RuntimeError):
    pass


class Gemini:
    def __init__(self, cfg: dict, guard: QuotaGuard):
        self.key = secret("GEMINI_API_KEY")
        self.cfg = cfg["ai"]
        self.guard = guard
        self.models = list(self.cfg["models"])

    @property
    def available(self) -> bool:
        return bool(self.key)

    def _post(self, model: str, body: dict) -> dict:
        if not self.key:
            raise GeminiUnavailable("GEMINI_API_KEY não configurada")
        for attempt in range(3):
            self.guard.consume()  # cada requisição conta, inclusive reintentos
            r = requests.post(f"{API}/{model}:generateContent", json=body,
                              headers={"x-goog-api-key": self.key},
                              timeout=self.cfg.get("timeout_seconds", 90))
            if r.status_code == 200:
                return r.json()
            msg = r.text[:300]
            if r.status_code == 429:
                # cota gratuita esgotada: pausa até o reset em vez de insistir
                self.guard.exhausted(f"HTTP 429 {model}: {msg}")
            if r.status_code in (400, 403) and ("billing" in msg.lower() or "API key" in msg):
                raise GeminiUnavailable(f"HTTP {r.status_code}: {msg}")
            if r.status_code == 404:
                raise FileNotFoundError(model)
            if r.status_code >= 500 and attempt < 2:
                log.warning("Gemini %s HTTP %s, nova tentativa", model, r.status_code)
                time.sleep(5 * (attempt + 1))
                continue
            raise GeminiUnavailable(f"HTTP {r.status_code}: {msg}")
        raise GeminiUnavailable("falhas repetidas")

    def generate_json(self, system: str, prompt: str) -> dict:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": self.cfg.get("temperature", 0.6),
                                 "responseMimeType": "application/json"},
        }
        last_err: Exception | None = None
        for model in list(self.models):
            try:
                data = self._post(model, body)
                parts = data["candidates"][0]["content"]["parts"]
                text = "".join(p.get("text", "") for p in parts)
                return json.loads(text)
            except FileNotFoundError:
                log.warning("modelo %s não encontrado, tentando o próximo", model)
                self.models.remove(model)
                last_err = GeminiUnavailable(f"modelo {model} inexistente")
            except (KeyError, IndexError, json.JSONDecodeError) as e:
                last_err = GeminiUnavailable(f"resposta inválida de {model}: {e}")
                log.warning("%s", last_err)
        raise last_err or GeminiUnavailable("nenhum modelo disponível")

    def tts(self, text: str, model: str, voice: str) -> tuple[bytes, int]:
        """Retorna PCM 16-bit mono e a taxa de amostragem."""
        body = {
            "contents": [{"parts": [{"text": f"Leia em português do Brasil, tom calmo e claro: {text}"}]}],
            "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {
                "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}},
        }
        data = self._post(model, body)
        inline = data["candidates"][0]["content"]["parts"][0]["inlineData"]
        rate = 24000
        mime = inline.get("mimeType", "")
        if "rate=" in mime:
            rate = int(mime.split("rate=")[1].split(";")[0])
        return base64.b64decode(inline["data"]), rate
