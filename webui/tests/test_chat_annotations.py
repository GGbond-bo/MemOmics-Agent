"""Offline tests. Run with python -m unittest webui.tests.test_chat_annotations."""
import asyncio
import copy
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI

from memomics.session_metadata import SessionMetadataStore
from webui import chat_annotations as ca
from webui import entry_middleware


SID = "memomics-aabbccdd"
OTHER = "memomics-aabbccde"
URL = f"/api/sessions/{SID}/annotations"
CREATE = {
    "anchor": {"turn": 0, "role": "assistant", "start": 5, "end": 9,
               "quote": "差异🧬", "prefix": "not-shared", "suffix": "private",
               "fingerprint": "private-anchor"},
    "question": "这个词是什么意思？",
}


class AnnotationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sessions = {SID: {"messages": ["not-shared"], "model_config": {
            "base_url": "http://127.0.0.1:9999/v1", "model": "test-model",
        }}, OTHER: {}}
        self.store = ca.AnnotationStore(self.tmp.name)
        self.app = FastAPI()
        ca.register_routes(self.app, lambda: self.tmp.name, self.sessions.get,
                           lambda s: s.get("model_config"), lambda _: {"X-Provider": "test"})
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                        base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def create(self, url=URL):
        response = await self.client.post(url, json=CREATE)
        self.assertEqual(response.status_code, 200, response.text)
        return url + "/" + response.json()["item"]["id"]

    def make_project(self):
        state = self.store.path.with_name("state.db")
        with closing(sqlite3.connect(state)) as db, db:
            # Deliberately no messages table. The index needs only metadata.
            db.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT)")
            db.executemany("INSERT INTO sessions VALUES (?,?)", [(SID, "设计"), (OTHER, "复核")])
        metadata = SessionMetadataStore(state)
        project = metadata.create_project("示例", description="private-description")
        metadata.set_session_project(SID, project["id"])
        return metadata, {"scope": "project", "project_id": project["id"]}

    async def test_project_read_is_opt_in_and_minimal(self):
        metadata, params = self.make_project()
        empty = await self.client.get(URL, params=params)
        self.assertEqual(empty.json(), {"project": {"id": params["project_id"], "name": "示例"}, "items": []})
        self.assertFalse(self.store.path.exists())
        await self.create()
        other_url = URL.replace(SID, OTHER)
        other = await self.create(other_url)
        with self.store.edit(OTHER, other.split("/")[-1]) as item:
            item["turns"][0].update(answer="答复", status="answered", error="private-error")
            item["resolved"] = True
        metadata.set_session_project(OTHER, params["project_id"])
        with patch.object(ca.AnnotationStore, "items", side_effect=AssertionError("per-session read")):
            result = await self.client.get(URL, params=params)
        self.assertEqual(result.status_code, 200, result.text)
        for token in ("private", "not-shared", "model_config", "fingerprint"):
            self.assertNotIn(token, result.text)
        first, second = result.json()["items"]
        self.assertEqual((first["sid"], second["sid"]), (OTHER, SID))
        self.assertEqual(first["session_title"], "复核")
        self.assertTrue(first["resolved"])
        self.assertEqual(first["anchor"], {"turn": 0, "role": "assistant", "quote": "差异🧬"})
        self.assertEqual(first["turns"], [{"question": CREATE["question"], "answer": "答复", "status": "answered"}])
        session, = (await self.client.get(URL)).json()["items"]
        self.assertEqual(session["anchor"], CREATE["anchor"])
        self.assertEqual(session["sid"], SID)

    async def test_project_membership_is_rechecked_and_orphans_excluded(self):
        metadata, params = self.make_project()
        await self.create()
        other_url = URL.replace(SID, OTHER)
        await self.create(other_url)
        other_id = metadata.create_project("其他")["id"]
        for invalid in ({"scope": "project"}, {**params, "project_id": other_id}):
            self.assertEqual((await self.client.get(URL, params=invalid)).status_code, 409)
        self.assertEqual((await self.client.get(URL, params={"scope": "all"})).status_code, 422)
        for dest in (None, params["project_id"], other_id, None):
            metadata.set_session_project(OTHER, dest)
            result = await self.client.get(URL, params=params)
            expected = {SID, OTHER} if dest == params["project_id"] else {SID}
            self.assertEqual({item["sid"] for item in result.json()["items"]}, expected)
            origin = await self.client.get(other_url, params=params)
            self.assertEqual(origin.status_code, 200 if OTHER in expected else 409)
        metadata.set_session_project(OTHER, params["project_id"])
        with closing(sqlite3.connect(metadata.db_path)) as db, db:
            db.execute("DELETE FROM sessions WHERE id=?", (OTHER,))
        self.assertEqual([i["sid"] for i in (await self.client.get(URL, params=params)).json()["items"]], [SID])
        self.assertEqual((await self.client.get(other_url, params=params)).status_code, 409)
        metadata.delete_project(params["project_id"])
        self.assertEqual((await self.client.get(URL, params=params)).status_code, 409)
        self.assertEqual(len(self.store.items(SID)), 1)

    async def test_validation_and_manifest(self):
        frozen = entry_middleware.load_route_manifest()
        for route in self.app.routes:
            if "annotations" in route.path:
                self.assertEqual(frozen[route.path], "session")
                self.assertEqual(entry_middleware.classify(route.path)[0], "session")
        self.assertEqual((await self.client.get(URL)).json(), {"items": []})
        self.assertFalse(self.store.path.exists())
        self.assertEqual((await self.client.post(URL.replace(SID, "absent"), json=CREATE)).status_code, 404)
        for bad in ({"role": "tool"}, {"turn": -1}, {"start": 0}, {"end": 8},
                    {"quote": "    "}, {"prefix": "x" * 129}, {"extra": "value"}):
            payload = {**CREATE, "anchor": {**CREATE["anchor"], **bad}}
            self.assertEqual((await self.client.post(URL, json=payload)).status_code, 422)
        for q in (" ", "🧬" * 1001):
            self.assertEqual((await self.client.post(URL, json={**CREATE, "question": q})).status_code, 422)
        self.assertFalse(self.store.path.exists())

    async def test_saved_reopen_resolve_delete_and_isolation(self):
        path = await self.create()
        item, = ca.AnnotationStore(self.tmp.name).items(SID)
        self.assertEqual(item["anchor"], CREATE["anchor"])
        self.assertEqual(item["turns"][0]["status"], "saved")
        self.assertEqual((await self.client.get(URL.replace(SID, OTHER))).json()["items"], [])
        foreign = path.replace(SID, OTHER)
        stamp = {"expected_updated_at": item["updated_at"]}
        for method, suffix, data in (("PATCH", "", {"resolved": True, **stamp}),
                                     ("POST", "/ask", {"expected_turn": 1}),
                                     ("POST", "/questions", {"question": "?", "expected_turn": 1})):
            result = await self.client.request(method, foreign + suffix, json=data)
            self.assertEqual(result.status_code, 404)
        self.assertEqual((await self.client.delete(foreign, params=stamp)).status_code, 404)
        self.assertEqual((await self.client.patch(path, json={"resolved": True})).status_code, 422)
        self.assertEqual((await self.client.delete(path)).status_code, 422)
        resolved = (await self.client.patch(path, json={"resolved": True, **stamp})).json()["item"]
        self.assertTrue(resolved["resolved"])
        self.assertNotEqual(resolved["updated_at"], item["updated_at"])
        self.assertEqual((await self.client.post(path + "/ask", json={"expected_turn": 1})).status_code, 409)
        self.assertEqual((await self.client.patch(path, json={"resolved": False, **stamp})).status_code, 409)
        self.assertEqual((await self.client.delete(path, params=stamp)).status_code, 409)
        reopened = (await self.client.patch(path, json={
            "resolved": False, "expected_updated_at": resolved["updated_at"],
        })).json()["item"]
        self.assertFalse(reopened["resolved"])
        result = await self.client.delete(path, params={"expected_updated_at": reopened["updated_at"]})
        self.assertEqual(result.json(), {"ok": True})
        self.assertEqual(self.store.items(SID), [])

    async def test_model_boundary_and_followups(self):
        original = copy.deepcopy(self.sessions)
        path = await self.create()
        calls = []

        async def fake_post(url, headers, json):
            calls.append((url, headers, json))
            return httpx.Response(200, request=httpx.Request("POST", url),
                                  json={"choices": [{"message": {"content": "回答"}}]})

        with patch.object(httpx.AsyncClient, "post", side_effect=fake_post):
            for i in range(5):
                if i:
                    saved = await self.client.request("POST", path + "/questions", json={"question": f"跟进{i}", "expected_turn": i})
                    self.assertEqual(saved.json()["item"]["turns"][-1]["status"], "saved")
                resp = await self.client.request("POST", path + "/ask", json={"expected_turn": i + 1})
                self.assertEqual(resp.json()["item"]["turns"][-1]["answer"], "回答")
            duplicate = await self.client.request("POST", path + "/ask", json={"expected_turn": 5})
            self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(len(calls), 5)
        url, headers, payload = calls[-1]
        self.assertEqual(url, "http://127.0.0.1:9999/v1/chat/completions")
        self.assertEqual(headers, {"X-Provider": "test"})
        self.assertEqual(payload["model"], "test-model")
        self.assertNotIn("tools", payload)
        text = json.dumps(payload, ensure_ascii=False)
        for token in ("private", "not-shared", SID, CREATE["question"]):
            self.assertNotIn(token, text)
        for token in ("差异🧬", "跟进1", "跟进4", "回答"):
            self.assertIn(token, text)
        self.assertEqual(original, self.sessions)
        self.assertEqual(len(self.store.items(SID)[0]["turns"]), 5)

    async def test_stale_tab_cannot_send_another_tabs_saved_question(self):
        path = await self.create()
        with patch.object(ca, "_complete", new=AsyncMock(return_value="第一轮")) as complete:
            ask = path + "/ask"
            self.assertEqual((await self.client.post(ask, json={})).status_code, 422)
            self.assertEqual((await self.client.post(ask, json={"expected_turn": 1})).status_code, 200)
            draft = {"question": "只保存在本机", "expected_turn": 1}
            questions = path + "/questions"
            self.assertEqual((await self.client.post(questions, json=draft)).status_code, 200)
            self.assertEqual((await self.client.post(ask, json={"expected_turn": 1})).status_code, 409)
            self.assertEqual(self.store.items(SID)[0]["turns"][-1]["status"], "saved")
            complete.assert_awaited_once()
            self.assertEqual((await self.client.post(ask, json={"expected_turn": 2})).status_code, 200)
            self.assertEqual((await self.client.post(questions, json=draft)).status_code, 409)
            self.assertEqual(len(self.store.items(SID)[0]["turns"]), 2)

    async def test_model_failure_is_safe_and_retryable(self):
        path = await self.create()
        ask = path + "/ask"
        self.sessions[SID]["model_config"] = None
        failure = (await self.client.post(ask, json={"expected_turn": 1})).json()["item"]["turns"][-1]
        self.assertEqual(failure["status"], "failed")
        self.sessions[SID]["model_config"] = {"model": "fake"}
        with patch.object(ca, "_complete", side_effect=RuntimeError("private-error")):
            failure = await self.client.post(ask, json={"expected_turn": 1})
        self.assertNotIn("private-error", failure.text)
        self.assertNotIn(b"private-error", self.store.path.read_bytes())
        self.assertEqual((await self.client.post(path + "/questions", json={"question": "?", "expected_turn": 1})).status_code, 409)
        with patch.object(ca, "_complete", new=AsyncMock(return_value="可以")):
            result = (await self.client.post(ask, json={"expected_turn": 1})).json()["item"]
        turn, = result["turns"]
        self.assertEqual(turn, {"question": CREATE["question"], "answer": "可以", "error": None, "status": "answered"})

    async def test_asking_is_exclusive_and_purge_does_not_resurrect(self):
        path = await self.create()
        await self.create(URL.replace(SID, OTHER))
        entered, resume = asyncio.Event(), asyncio.Event()

        async def delayed(*args):
            entered.set()
            await resume.wait()
            return "late"

        with patch.object(ca, "_complete", new=delayed):
            pending = asyncio.create_task(self.client.post(path + "/ask", json={"expected_turn": 1}))
            await asyncio.wait_for(entered.wait(), timeout=3)
            try:
                self.assertEqual(self.store.items(SID)[0]["turns"][-1]["status"], "asking")
                self.assertEqual((await self.client.post(path + "/ask", json={"expected_turn": 1})).status_code, 409)
                patch_body = {"resolved": True, "expected_updated_at": self.store.items(SID)[0]["updated_at"]}
                self.assertEqual((await self.client.patch(path, json=patch_body)).status_code, 409)
                self.store.purge_session(SID)
            finally:
                resume.set()
            self.assertEqual((await pending).status_code, 404)
        self.assertEqual(self.store.items(SID), [])
        self.assertEqual(len(self.store.items(OTHER)), 1)

    async def test_interrupted_request_can_be_retried(self):
        path = await self.create()
        with patch.object(ca.time, "time", return_value=1):
            with self.store.edit(SID, path.split("/")[-1], acquire="old") as item:
                item["turns"][0]["status"] = "asking"
        self.assertEqual(self.store.items(SID)[0]["turns"][0]["status"], "failed")
        with patch.object(ca, "_complete", new=AsyncMock(return_value="新回答")):
            result = await self.client.post(path + "/ask", json={"expected_turn": 1})
        self.assertEqual(result.json()["item"]["turns"][0]["answer"], "新回答")
        with self.assertRaises(ca.HTTPException):
            with self.store.edit(SID, path.split("/")[-1], finish="old"):
                self.fail("expired claim must not overwrite the newer answer")
