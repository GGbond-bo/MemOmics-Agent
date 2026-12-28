"""Offline side-chat options, opt-in retrieval and revocation regressions."""
import asyncio
import copy
import json
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI

from webui import chat_annotations as notes


SID = "memomics-1234abcd"
BASE = f"/api/sessions/{SID}/annotations"
ANCHOR = {"turn": 0, "role": "assistant", "start": 0, "end": 5, "quote": "quote",
          "prefix": "private prefix", "suffix": "private suffix"}
CHOICE = {"provider_id": "other", "model": "chosen", "effort": "high"}
PAPER = {"title": "Sample", "year": "2025", "journal": "Example",
         "url": "https://europepmc.org/article/MED/1", "abstract": "ephemeral abstract"}


class NoteOptionsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = notes.AnnotationStore(self.tmp.name)
        self.sessions = {SID: {"messages": ["private conversation"], "cfg": {
            "provider_id": "main", "model": "default", "base_url": "https://main.invalid/v1"}}}
        self.other = {"provider_id": "other", "model": "chosen",
                      "base_url": "https://other.invalid/v1", "api_key": "synthetic-private-value"}

        def resolve(session, options=None):
            if not options:
                return session["cfg"]
            if options.get("provider_id") == "other" and options.get("model") == "chosen":
                return self.other
            return None

        app = FastAPI()
        notes.register_routes(app, lambda: self.tmp.name, self.sessions.get, resolve, lambda _: {},
                              lambda _: {"models": [{"id": "chosen", "provider_id": "other"}],
                                         "current": {"id": "default", "provider_id": "main"}})
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def create(self, options=CHOICE):
        row = await self.client.post(BASE, json={"anchor": ANCHOR, "question": "private question",
                                                 "options": options})
        self.assertEqual(row.status_code, 200, row.text)
        return BASE + "/" + row.json()["item"]["id"]

    async def ask(self, path, **values):
        return await self.client.request("POST", path + "/ask", json={"expected_turn": 1, **values})

    async def test_retrieval_sends_only_opted_in_query_and_stores_only_citations(self):
        original = copy.deepcopy(self.sessions)
        path = await self.create()
        get = AsyncMock(return_value=httpx.Response(200, request=httpx.Request("GET", "https://example.invalid"),
            json={"resultList": {"result": [{"source": "MED", "id": "1", "title": PAPER["title"],
                "pubYear": PAPER["year"], "journalTitle": PAPER["journal"], "abstractText": PAPER["abstract"]}]}}))
        post = AsyncMock(return_value=httpx.Response(200, request=httpx.Request("POST", "https://example.invalid"),
            json={"choices": [{"message": {"content": "reply [1]"}}]}))
        with patch.object(httpx.AsyncClient, "get", get), patch.object(httpx.AsyncClient, "post", post):
            response = await self.ask(path, literature_query="  public term  ")
        get.assert_awaited_once_with("https://www.ebi.ac.uk/europepmc/webservices/rest/search",
                                     params={"query": "public term", "format": "json",
                                             "pageSize": 5, "resultType": "core"})
        post.assert_awaited_once()
        self.assertEqual(post.await_args.args[0], "https://other.invalid/v1/chat/completions")
        body = post.await_args.kwargs["json"]
        self.assertEqual((body["model"], body["reasoning_effort"]), ("chosen", "high"))
        self.assertIn(PAPER["abstract"], json.dumps(body))
        self.assertNotIn("private prefix", json.dumps(body))
        self.assertNotIn("private conversation", json.dumps(body))
        turn = response.json()["item"]["turns"][0]
        self.assertEqual(turn["status"], "answered")
        self.assertEqual(turn["literature_query"], "public term")
        self.assertEqual(turn["sources"], [{k: v for k, v in PAPER.items() if k != "abstract"}])
        self.assertEqual(turn["used"], CHOICE)
        self.assertEqual(self.store.items(SID)[0]["turns"][0], turn)
        for token in (PAPER["abstract"], self.other["api_key"], self.other["base_url"]):
            self.assertNotIn(token, response.text)
            self.assertNotIn(token.encode(), self.store.path.read_bytes())
        self.assertEqual(self.sessions, original)

    async def test_options_isolated_per_thread_followups_inherit_only_model_settings(self):
        with patch.object(notes, "_literature", return_value=[PAPER]) as search, \
                patch.object(notes, "_complete", return_value="answer") as complete:
            first, second = await self.create(), await self.create(None)
            search.assert_not_awaited()
            complete.assert_not_awaited()
            await self.ask(first, literature_query="public")
            follow = await self.client.post(first + "/questions", json={"question": "next", "expected_turn": 1})
            self.assertEqual(follow.json()["item"]["turns"][-1]["options"], CHOICE)
            answer = await self.ask(first, expected_turn=2)
            turn = answer.json()["item"]["turns"][-1]
            self.assertEqual(turn["used"], CHOICE)
            self.assertNotIn("literature_query", turn)
            self.assertNotIn("sources", turn)
            other = (await self.ask(second)).json()["item"]["turns"][0]
            self.assertEqual(other["used"], {"provider_id": "main", "model": "default", "effort": "off"})
            self.assertNotIn("options", other)
            search.assert_awaited_once_with("public")
            self.assertEqual(complete.await_count, 3)

    async def test_empty_results_and_invalid_options_never_dispatch(self):
        path = await self.create()
        with patch.object(notes, "_literature", return_value=[]) as search, \
                patch.object(notes, "_complete") as complete:
            for bad in ({"base_url": "https://evil.invalid"}, {"api_key": "forged"},
                        {"headers": {}}, {"model": "other", "provider_id": ""}, {"effort": "extreme"}):
                self.assertEqual((await self.ask(path, options={**CHOICE, **bad})).status_code, 422)
            self.assertEqual((await self.ask(path, sources=[PAPER])).status_code, 422)
            response = await self.ask(path, options={**CHOICE, "model": "unknown"}, literature_query="test")
            self.assertEqual(response.json()["item"]["turns"][0]["status"], "failed")
            search.assert_not_awaited()
            response = await self.ask(path, options=CHOICE, literature_query="no matches")
            self.assertEqual(response.json()["item"]["turns"][0]["status"], "failed")
            search.assert_awaited_once_with("no matches")
            complete.assert_not_awaited()

    async def during_search(self, mutate, options=CHOICE):
        path = await self.create(options)
        started, resume = asyncio.Event(), asyncio.Event()

        async def delayed(query):
            started.set()
            await resume.wait()
            return [PAPER]

        with patch.object(notes, "_literature", new=delayed), patch.object(notes, "_complete") as complete:
            task = asyncio.create_task(self.ask(path, literature_query="public"))
            try:
                await asyncio.wait_for(started.wait(), 3)
                mutate()
            finally:
                resume.set()
            response = await asyncio.wait_for(task, 3)
            complete.assert_not_awaited()
            return response

    async def test_purge_during_search_blocks_model_and_never_resurrects(self):
        result = await self.during_search(lambda: self.store.purge_session(SID))
        self.assertEqual(result.status_code, 404)
        self.assertEqual(self.store.items(SID), [])

    async def test_replaced_claim_during_search_cannot_send_or_finish_newer_request(self):
        def replace_claim():
            with self.store._db() as db:
                db.execute("UPDATE annotations SET claim=? WHERE sid=?", ("newer-request", SID))

        result = await self.during_search(replace_claim)
        self.assertEqual(result.status_code, 409)
        self.assertEqual(self.store.items(SID)[0]["turns"][0]["status"], "asking")

    async def test_revoked_provider_during_search(self):
        result = await self.during_search(lambda: setattr(self, "other", None))
        self.assertEqual(result.json()["item"]["turns"][0]["status"], "failed")

    async def test_changed_endpoint_or_inherited_model_during_search(self):
        for change, options in (
            (lambda: self.other.update(base_url="https://changed.invalid"), CHOICE),
            (lambda: self.other.update(api_key="different-synthetic"), CHOICE),
            (lambda: self.sessions[SID]["cfg"].update(model="new-default"), None),
        ):
            result = await self.during_search(change, options)
            turn = result.json()["item"]["turns"][0]
            self.assertEqual(turn["status"], "failed")
            self.assertNotIn("used", turn)

    async def test_revoked_session_during_search(self):
        result = await self.during_search(lambda: self.sessions.pop(SID))
        self.assertEqual(result.json()["item"]["turns"][0]["status"], "failed")
