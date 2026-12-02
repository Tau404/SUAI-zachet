import os
import ssl
from threading import Lock
from time import time
from uuid import uuid4

import httpx


OAUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
CHAT_URL = "https://api.giga.chat/v1/chat/completions"
DEFAULT_SCOPE = "GIGACHAT_API_PERS"
DEFAULT_MODEL = "GigaChat-2-Max"


class GigaChat:
    def __init__(self):
        self._lock = Lock()
        self._token = ""
        self._expires_at = 0
        self._token_config = None

    def _access_token(self, client, credentials, scope):
        config = (credentials, scope)
        with self._lock:
            if self._token_config == config and self._expires_at > time() + 30:
                return self._token

            response = client.post(
                OAUTH_URL,
                headers={"Authorization": f"Basic {credentials}", "RqUID": str(uuid4())},
                data={"scope": scope},
            )
            response.raise_for_status()
            payload = response.json()
            token = payload["access_token"]
            if not isinstance(token, str) or not token.strip():
                raise ValueError("Empty GigaChat access token")
            expires_at = float(payload["expires_at"])
            if expires_at >= 10**12:
                expires_at /= 1000
            self._token, self._expires_at, self._token_config = token, expires_at, config
            return token

    def generate(self, credentials, instructions, text, schema):
        scope = os.environ.get("GIGACHAT_SCOPE", DEFAULT_SCOPE)
        model = os.environ.get("GIGACHAT_MODEL", DEFAULT_MODEL)
        context = ssl.create_default_context()
        if ca_bundle := os.environ.get("GIGACHAT_CA_BUNDLE"):
            context.load_verify_locations(cafile=ca_bundle)

        with httpx.Client(verify=context, timeout=httpx.Timeout(120, connect=10)) as client:
            token = self._access_token(client, credentials, scope)
            response = client.post(
                CHAT_URL,
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": instructions},
                        {"role": "user", "content": text},
                    ],
                    "response_format": {"type": "json_schema", "schema": schema, "strict": True},
                    "max_tokens": 8192,
                },
            )
            if response.status_code == 401:
                with self._lock:
                    if self._token == token:
                        self._expires_at = 0
            response.raise_for_status()
            return response.json()["choices"][0]
