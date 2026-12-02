from contextlib import ExitStack
import json
import os
import socket
from time import time
from urllib.parse import parse_qs
import unittest
from unittest.mock import patch
from uuid import UUID

import httpx
from gigachat_api import CHAT_URL, OAUTH_URL, GigaChat
from zachet_back import MAX_QUESTIONS, LocalServer, app


NOTE = "Вода замерзает при 0 °C при нормальном атмосферном давлении."
QUESTION = {
    "question": "При какой температуре замерзает вода при нормальном давлении?",
    "answers": ["0 °C", "10 °C", "50 °C", "100 °C"],
    "correct_answer": 0,
    "explanation": "В конспекте указано, что вода замерзает при 0 °C.",
}


class LocalServerTests(unittest.TestCase):
    def test_port_rejects_another_listener_with_reuse_enabled(self):
        with LocalServer("127.0.0.1", 0, app) as server, socket.socket() as other:
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            with self.assertRaises(OSError):
                other.bind(server.server_address)


class GenerateQuizTests(unittest.TestCase):
    def setUp(self):
        self.browser = app.test_client()
        self.upstream_status = 200
        self.finish_reason = "stop"
        self.content = json.dumps({"questions": [QUESTION]}, ensure_ascii=False)
        self.oauth_status = 200
        self.token_expires_at = int((time() + 1800) * 1000)
        self.requests = []
        transport = httpx.MockTransport(self.reply)
        client_class = httpx.Client

        def client(**kwargs):
            return client_class(transport=transport, **kwargs)

        mocks = ExitStack()
        self.addCleanup(mocks.close)
        mocks.enter_context(patch("gigachat_api.httpx.Client", side_effect=client))
        mocks.enter_context(patch("zachet_back.gigachat", GigaChat()))
        mocks.enter_context(patch.dict(os.environ, {
            "GIGACHAT_CREDENTIALS": "test-key",
            "GIGACHAT_SCOPE": "GIGACHAT_API_PERS",
            "GIGACHAT_MODEL": "GigaChat-2-Max",
            "GIGACHAT_CA_BUNDLE": "",
        }))

    def reply(self, request):
        self.requests.append(request)
        if str(request.url) == OAUTH_URL:
            if self.oauth_status != 200:
                return httpx.Response(self.oauth_status, json={"message": "internal details"})
            return httpx.Response(200, json={
                "access_token": "test-token", "expires_at": self.token_expires_at,
            })
        if self.upstream_status != 200:
            return httpx.Response(self.upstream_status, json={"error": {"message": "internal details"}})
        return httpx.Response(200, json={
            "id": "test-completion",
            "object": "chat.completion",
            "created": 1,
            "model": "GigaChat-2-Max",
            "choices": [{
                "index": 0,
                "finish_reason": self.finish_reason,
                "message": {"role": "assistant", "content": self.content},
            }],
        })

    def generate(self, text=NOTE):
        return self.browser.post("/api/tests/generate", json={"text": text})

    def test_exchanges_key_for_token_and_sends_note(self):
        response = self.generate()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"title": "Тест по конспекту", "questions": [QUESTION]})
        oauth, chat = self.requests
        self.assertEqual(str(oauth.url), OAUTH_URL)
        self.assertEqual(oauth.headers["Authorization"], "Basic test-key")
        self.assertEqual(UUID(oauth.headers["RqUID"]).version, 4)
        self.assertEqual(parse_qs(oauth.content.decode()), {"scope": ["GIGACHAT_API_PERS"]})
        self.assertEqual(str(chat.url), CHAT_URL)
        self.assertEqual(chat.headers["Authorization"], "Bearer test-token")
        payload = json.loads(chat.content)
        self.assertEqual(payload["model"], "GigaChat-2-Max")
        output_format = payload["response_format"]
        self.assertEqual(output_format["type"], "json_schema")
        self.assertTrue(output_format["strict"])
        items = output_format["schema"]["properties"]["questions"]["items"]
        self.assertIn("correct_answer", items["required"])
        self.assertEqual(payload["messages"][-1], {"role": "user", "content": NOTE})

    def test_reuses_valid_oauth_token_and_renews_after_rejection(self):
        self.assertEqual(self.generate().status_code, 200)
        self.assertEqual(self.generate().status_code, 200)
        self.upstream_status = 401
        self.assertEqual(self.generate().status_code, 503)
        self.upstream_status = 200
        self.assertEqual(self.generate().status_code, 200)
        urls = [str(request.url) for request in self.requests]
        self.assertEqual(urls, [OAUTH_URL, CHAT_URL, CHAT_URL, CHAT_URL, OAUTH_URL, CHAT_URL])

    def test_empty_note_and_oversize_body_are_rejected_without_using_api(self):
        self.assertEqual(self.generate(" ").status_code, 400)
        self.assertEqual(self.generate("А" * 20_001).status_code, 400)
        self.assertEqual(self.generate("x" * (512 * 1024)).status_code, 413)
        self.assertEqual(self.requests, [])

    def test_missing_gigachat_key_prevents_network_requests(self):
        with patch.dict(os.environ, {"GIGACHAT_CREDENTIALS": ""}):
            self.assertEqual(self.generate().status_code, 503)
        self.assertEqual(self.requests, [])

    def test_model_can_signal_insufficient_material(self):
        self.content = '{"questions":[]}'
        self.assertEqual(self.generate().status_code, 422)

    def test_quiz_keeps_its_topic_title(self):
        self.content = json.dumps({"title": "Матрицы и определители", "questions": [QUESTION]})
        self.assertEqual(self.generate().json["title"], "Матрицы и определители")

    def test_long_quiz_supports_multiple_topics_and_has_a_limit(self):
        detailed_questions = [
            {**QUESTION, "question": f"Вопрос {index + 1}"}
            for index in range(MAX_QUESTIONS)
        ]
        self.content = json.dumps({"questions": detailed_questions})
        response = self.generate()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json["questions"]), MAX_QUESTIONS)
        request = json.loads(self.requests[-1].content)
        self.assertEqual(request["response_format"]["schema"]["properties"]["questions"]["maxItems"], MAX_QUESTIONS)
        detailed_questions.append(QUESTION)
        self.content = json.dumps({"questions": detailed_questions})
        self.assertEqual(self.generate().status_code, 502)

    def test_invalid_quiz_is_rejected(self):
        for question in [
            {**QUESTION, "answers": ["0 °C", "0 °c", "50 °C", "100 °C"]},
            {**QUESTION, "correct_answer": "0"},
            {**QUESTION, "explanation": " "},
        ]:
            with self.subTest(question=question):
                self.content = json.dumps({"questions": [question]}, ensure_ascii=False)
                self.assertEqual(self.generate().status_code, 502)
        self.content = "invalid JSON"
        self.assertEqual(self.generate().status_code, 502)

    def test_incomplete_response_is_rejected(self):
        self.finish_reason = "length"
        self.assertEqual(self.generate().status_code, 502)

    def test_api_access_error_does_not_expose_provider_details(self):
        self.oauth_status = 401
        response = self.generate()
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("internal details", response.json["error"])
        self.assertEqual(len(self.requests), 1)

    def test_paid_quota_error_returns_clear_message(self):
        self.upstream_status = 402
        response = self.generate()
        self.assertEqual(response.status_code, 503)
        self.assertIn("квоте", response.json["error"])


if __name__ == "__main__":
    unittest.main()
