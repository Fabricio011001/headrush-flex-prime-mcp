"""Tone3000 search and download through the pedal, with replies shaped like a Flex Prime's at 5.2."""

import asyncio
import json

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from headrush_mcp import server, tone3000
from headrush_mcp.client import FILES, RIGS, TONE3000, HeadRushClient

TONE = {
    "id": 87735,
    "title": "Marshall JCM800 + V30",
    "url": "https://www.tone3000.com/tones/jcm800-87735",
    "gear": "amp-cab",
    "format": "nam",
    "makes": [{"name": "Marshall JCM800"}],
    "tags": [{"name": "british crunch"}, {"name": "nam"}],
    "license": "t3k",
    "a1_models_count": 0,
    "a2_models_count": 1,
    "downloads_count": 1000,
    "description": "x" * 400,
    "user": {"display_name": "someone", "avatar_url": "https://assets.tone3000.com/a.jpg"},
    "user_id": "abc",
}
MODEL = {"id": 741409, "name": "Jcm800", "calibrated": False, "url": "https://www.tone3000.com/api/v1/models/741409/download/x.nam"}


class Pedal:
    """A pedal signed in to Tone3000, whose Tone 3000 folder holds one capture."""

    def __init__(self) -> None:
        self.methods: list[tuple[str, list]] = []
        self.files = ["Plexi.nam"]
        self.models = {1: [], 2: [MODEL]}
        self.search_reply: dict = {"success": True, "result": {"page": 1, "page_size": 10, "tones": [TONE], "total": 1, "total_pages": 1}}
        self.download_reply: dict = {"success": True, "result": None}
        self.saves_downloads = True

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1")
        if path.startswith("/object-method"):
            target, method = path[len("/object-method") :].rsplit("/", 1)
            args = json.loads(request.content)["arguments"]
            self.methods.append((method, args))
            if (target, method) == (FILES, "ls"):
                return reply(self.files if args == [tone3000.FOLDER, 9] else [])
            if target == TONE3000 and method == "searchTones":
                return reply(json.dumps(self.search_reply))
            if target == TONE3000 and method == "fetchModels":
                architecture = json.loads(args[0])["architecture"]
                return reply(json.dumps({"success": True, "result": self.models[architecture]}))
            if target == TONE3000 and method == "downloadModelToDevice":
                if self.download_reply["success"] and self.saves_downloads:
                    self.files.append(f"{args[2]}.nam")
                return reply(json.dumps(self.download_reply))
            return reply(True)
        if path == f"/object-properties{RIGS}":
            return httpx.Response(200, json={"dirty": False, "loadedName": "Mine", "loadedID": "x"})
        return httpx.Response(200, json={})


def reply(value) -> httpx.Response:
    return httpx.Response(200, json={"methodReturnValue": value})


def connect(pedal: Pedal, allow_writes: bool = True) -> HeadRushClient:
    return HeadRushClient(host="fake", allow_writes=allow_writes, transport=httpx.MockTransport(pedal))


@pytest.fixture
def pedal(monkeypatch: pytest.MonkeyPatch) -> Pedal:
    instance = Pedal()
    monkeypatch.setattr(server, "client", connect(instance))
    return instance


def call(tool: str, **args):
    result = asyncio.run(server.mcp.call_tool(tool, args))
    return result.structured_content


def test_search_sends_the_editors_request_and_trims_results(pedal):
    result = call("search_tone3000", query="jcm800", gear=["amp"], sort="most_downloads", page_size=5)
    method, args = pedal.methods[-1]
    assert method == "searchTones"
    assert json.loads(args[0]) == {
        "filters": {"architecture": 2, "calibrated": False, "gear": ["amp"], "sizes": []},
        "page": 1,
        "pageSize": 5,
        "query": "jcm800",
        "sortMode": 3,
        "feedMode": "browse",
    }
    tone = result["tones"][0]
    assert tone["makes"] == ["Marshall JCM800"] and tone["tags"] == ["british crunch", "nam"]
    assert tone["models"] == {"A1": 0, "A2": 1}
    assert len(tone["description"]) == 303
    assert "user" not in tone and "user_id" not in tone  # Nothing about who uploaded it.
    assert result["total"] == 1


def test_search_works_with_writes_off(monkeypatch: pytest.MonkeyPatch):
    instance = Pedal()
    monkeypatch.setattr(server, "client", connect(instance, allow_writes=False))
    assert call("search_tone3000", query="plexi")["tones"]


@pytest.mark.parametrize(
    ("args", "reason"),
    [
        ({"gear": ["synth"]}, "Unknown gear 'synth'"),
        ({"sizes": ["huge"]}, "Unknown size 'huge'"),
        ({"architecture": "A3"}, "Unknown architecture"),
        ({"sort": "best"}, "Unknown sort"),
        ({"page_size": 26}, "page_size 1-25"),
        ({"page": 0}, "page must be 1 or more"),
    ],
)
def test_search_refuses_bad_filters_without_calling_the_pedal(pedal, args, reason):
    with pytest.raises(ToolError, match=reason):
        call("search_tone3000", **args)
    assert pedal.methods == []


def test_a_failed_request_says_why_and_how_to_sign_in(pedal):
    pedal.search_reply = {"success": False, "errorMessage": "Not logged in"}
    with pytest.raises(ToolError, match="Not logged in.*sign in from the official editor"):
        call("search_tone3000", query="x")


def test_list_models_reads_both_architectures(pedal):
    pedal.models[1] = [{"id": 5, "name": "Old", "calibrated": True, "url": "https://www.tone3000.com/5.nam"}]
    assert call("list_tone3000_models", tone_id=87735) == {
        "tone_id": 87735,
        "A1": [{"id": 5, "name": "Old", "calibrated": True}],
        "A2": [{"id": 741409, "name": "Jcm800", "calibrated": False}],
    }
    requests = [json.loads(args[0]) for method, args in pedal.methods if method == "fetchModels"]
    assert requests == [{"toneId": 87735, "architecture": 1}, {"toneId": 87735, "architecture": 2}]


def test_download_uses_tone3000s_own_address_and_confirms_the_file(pedal):
    result = call("download_tone3000_model", tone_id=87735, model_id=741409, name="JCM800 Crunch")
    assert ("downloadModelToDevice", [741409, MODEL["url"], "JCM800 Crunch"]) in pedal.methods
    assert result == {
        "downloaded": True,
        "file": "Neural Amp Modeler/Tone 3000/JCM800 Crunch.nam",
        "block": "Neural Amp Modeler",
        "param": "LoadedClone",
    }


def test_download_defaults_to_the_model_name_and_cleans_it_like_the_editor(pedal):
    pedal.models[2] = [MODEL | {"name": 'AC/DC: "Back"?'}]
    result = call("download_tone3000_model", tone_id=1, model_id=741409)
    assert result["file"].endswith("/ACXDCX XBackXX.nam")


def test_download_refuses_a_name_already_on_the_pedal(pedal):
    with pytest.raises(ToolError, match="already in Neural Amp Modeler/Tone 3000"):
        call("download_tone3000_model", tone_id=1, model_id=741409, name="plexi")
    assert not any(method == "downloadModelToDevice" for method, _ in pedal.methods)


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("http://www.tone3000.com/x.nam", "doesn't have a Tone3000 download address"),
        ("https://tone3000.com.evil.example/x.nam", "doesn't have a Tone3000 download address"),
        (None, "doesn't have a Tone3000 download address"),
    ],
)
def test_download_refuses_an_address_that_isnt_tone3000s(pedal, url, reason):
    pedal.models[2] = [MODEL | {"url": url}]
    with pytest.raises(ToolError, match=reason):
        call("download_tone3000_model", tone_id=1, model_id=741409, name="New")
    assert not any(method == "downloadModelToDevice" for method, _ in pedal.methods)


def test_download_refuses_a_model_the_tone_does_not_have(pedal):
    with pytest.raises(ToolError, match="has no model 99"):
        call("download_tone3000_model", tone_id=1, model_id=99, name="New")


def test_download_needs_writes_and_asks_nothing_first(monkeypatch: pytest.MonkeyPatch):
    instance = Pedal()
    monkeypatch.setattr(server, "client", connect(instance, allow_writes=False))
    with pytest.raises(ToolError, match="Writes are disabled"):
        call("download_tone3000_model", tone_id=1, model_id=741409, name="New")
    assert instance.methods == []


def test_a_refused_download_reports_the_reason(pedal):
    pedal.download_reply = {"success": False, "errorMessage": "Disk full"}
    with pytest.raises(ToolError, match="Disk full"):
        call("download_tone3000_model", tone_id=1, model_id=741409, name="New")


def test_a_download_the_pedal_never_lists_is_not_reported_as_done():
    instance = Pedal()
    instance.saves_downloads = False
    naps = []
    result = tone3000.download(connect(instance), 1, 741409, "New", sleep=naps.append)
    assert result["downloaded"] is False and "find_models" in result["warning"]
    assert len(naps) == 20
