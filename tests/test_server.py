import asyncio

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from headrush_mcp import server
from headrush_mcp.rigs import ROUTINGS


def tool_names() -> set[str]:
    return {tool.name for tool in asyncio.run(server.mcp.list_tools())}


def test_server_loads_with_writes_off_and_exposes_no_destructive_tools():
    assert server.client.allow_writes is False
    names = tool_names()
    assert {"get_status", "list_rigs", "create_rig", "set_scene", "set_mix", "save_loaded_rig"} <= names
    assert not {name for name in names if "delete" in name or "cloud" in name or "upload" in name}


def test_every_tool_is_annotated_for_what_it_does():
    tools = {tool.name: tool.annotations for tool in asyncio.run(server.mcp.list_tools())}
    assert all(hints is not None for hints in tools.values())
    # Only the Tone3000 tools leave the pedal: it runs them against Tone3000.
    assert {name for name, hints in tools.items() if hints.open_world_hint is not False} == {
        "search_tone3000",
        "list_tone3000_models",
        "download_tone3000_model",
    }
    prefixes = ("set_", "save_", "load_", "create_", "activate_", "remove_", "download_")
    # Listing an expression pedal module's parameters makes the pedal flag the rig as unsaved.
    writes = {name for name in tools if name.startswith(prefixes)} | {"list_expression_pedal_actions"}
    assert {name for name, hints in tools.items() if hints.read_only_hint} == set(tools) - writes
    assert {name for name in writes if tools[name].destructive_hint is False} == {
        "load_rig",
        "create_rig",
        "save_rig_as_new",
        "download_tone3000_model",
        "list_expression_pedal_actions",
    }
    assert tools["save_loaded_rig"].destructive_hint is True


def test_refusal_reasons_reach_the_client():
    with pytest.raises(ToolError, match="Writes are disabled"):
        asyncio.run(server.mcp.call_tool("set_mix", {"values": {"ParaXFade": 0.5}}))


def test_routing_table_covers_all_fourteen_slots():
    for routing in ROUTINGS:
        slots = []
        for section in ("before_split", "path_a", "path_b", "after_mix"):
            if routing[section]:
                first, last = map(int, routing[section].split("-"))
                slots += range(first, last + 1)
        assert sorted(slots) == list(range(1, 15)), routing


# The tone_match prompt


def tone_match(**args) -> str:
    result = asyncio.run(server.mcp.get_prompt("tone_match", args))
    return result.messages[0].content.text


def test_tone_match_is_offered_with_artist_and_song_required():
    prompts = {prompt.name: prompt for prompt in asyncio.run(server.mcp.list_prompts())}
    arguments = {a.name: a.required for a in prompts["tone_match"].arguments}
    assert arguments == {"artist": True, "song": True, "version": False, "guitar": False}


def test_tone_match_fills_in_the_song_and_defaults(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("HEADRUSH_GUITAR", raising=False)
    text = tone_match(artist="Some Band", song="Some Song")
    assert "**Some Song** by **Some Band**" in text
    assert "the original studio recording" in text
    assert "Ask which guitar" in text
    assert "$" not in text


def test_tone_match_takes_the_guitar_from_the_setting_unless_given(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HEADRUSH_GUITAR", "A strat with single coils")
    assert "A strat with single coils" in tone_match(artist="A", song="B")
    text = tone_match(artist="A", song="B", guitar="A baritone", version="Live 1999")
    assert "A baritone" in text and "Live 1999" in text and "A strat" not in text


def test_tone_match_needs_an_artist_and_a_song():
    # The SDK reports any failure as "Error rendering prompt", without the reason.
    with pytest.raises(Exception, match="tone_match"):
        tone_match(artist=" ", song="B")


def test_tone_match_only_names_tools_this_server_has():
    import re

    text = tone_match(artist="A", song="B")
    named = set(re.findall(r"`([a-z0-9]+(?:_[a-z0-9]+)+)`", text))
    spec_fields = {"display_params", "original_gear", "inspired_by"}
    assert named - spec_fields <= tool_names()
    assert {"check_rig_spec", "create_rig", "find_models", "describe_block"} <= named
