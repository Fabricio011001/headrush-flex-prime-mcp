"""Checking a rig spec without building it, and what a spec can record about the tone it recreates."""

import copy
import json

import httpx
import pytest

from headrush_mcp import server
from headrush_mcp.client import BLOCKS, FILES, FOOTSWITCH, RIGS, HeadRushError, block_path
from headrush_mcp.rigs import apply_rig, check_rig, check_scene
from test_controls import SPEC, Pedal, call, connect, no_sleep

ABOUT = {
    "artist": "Some Band",
    "song": "Some Song",
    "version": "Studio recording",
    "summary": "A clean verse and a whammy solo.",
    "original_gear": [
        {"item": "Amp", "gear": "A 100 W head", "certainty": "confirmed", "source": "https://example.com/interview"},
        {"item": "Pedal", "gear": "A pitch shifter", "certainty": "hypothesis"},
    ],
    "guitar": {"pickup": "Bridge", "volume": "10", "tone": "7"},
    "corrections": [{"problem": "Too bright", "fix": "Lower Treble by 10"}],
    "sources": [{"title": "Interview", "url": "https://example.com/interview", "supports": "Amp"}],
}


def spec(**changes) -> dict:
    return copy.deepcopy(SPEC) | changes


def without_pedal(**changes) -> dict:
    """A spec with nothing on the expression pedal, so its blocks can set Wham Pitch."""
    plain = spec(**changes)
    del plain["expression"]
    return plain


class FilePedal(Pedal):
    """A pedal with a Neural Amp Modeler block and one capture in the Tone 3000 folder."""

    def __init__(self) -> None:
        super().__init__()
        for block in ("Neural Amp Modeler", "Neural Amp Modeler 2"):
            self.objects[BLOCKS]["ModuleTypes"].append(block)
            self.meta[block_path(block)] = {"On": {"type": "boolean"}, "LoadedClone": {"type": "string"}}
        self.files = {"Neural Amp Modeler/Tone 3000": ["JCM800.nam"]}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.removeprefix("/api/v1") == f"/object-method{FILES}/ls":
            folder, _ = json.loads(request.content)["arguments"]
            return httpx.Response(200, json={"methodReturnValue": self.files.get(folder, [])})
        return super().__call__(request)


def nam(path: str) -> dict:
    return without_pedal(blocks=[{"slot": 1, "block": "Neural Amp Modeler", "params": {"LoadedClone": path}}])


def test_check_only_reads_and_works_with_writes_off():
    pedal = Pedal()
    result = check_rig(
        connect(pedal, allow_writes=False),
        without_pedal(blocks=[{"slot": 1, "block": "Wham", "display_params": {"Pitch": 50}}]),
    )
    assert result["ok"] is True and result["problems"] == [] and result["blocked_by"] == []
    assert pedal.puts == [] and pedal.methods == []
    assert result["plan"]["chain"] == [{"slot": 1, "block": "Wham", "params": {"Pitch": "50 %"}}]
    assert result["plan"]["routing"] == "Straight Path"
    assert result["plan"]["tempo"] == 108


def test_check_reports_every_problem_at_once():
    pedal = Pedal()
    pedal.objects[RIGS]["dirty"] = True
    blocks = [
        {"slot": 1, "block": "Wham", "display_params": {"Pitch": 150}},
        {"slot": 2, "block": "Nope"},
    ]
    result = check_rig(connect(pedal), without_pedal(name="Mine", blocks=blocks))
    assert result["ok"] is False
    problems = " | ".join(result["problems"])
    assert "already exists" in problems
    assert "Unknown block: Nope" in problems
    assert "between 0 and 100" in problems
    assert len(result["problems"]) == 3
    assert "unsaved edits" in result["blocked_by"][0]
    assert pedal.puts == []


def test_a_malformed_spec_is_reported_without_asking_the_pedal():
    pedal = Pedal()
    result = check_rig(connect(pedal), {"name": "", "blocks": []})
    assert result["ok"] is False and result["plan"] is None
    assert "non-empty 'name'" in result["problems"][0]
    assert check_rig(connect(pedal), ["not", "a", "spec"])["problems"][0].startswith("A spec must be")


def test_a_file_on_the_pedal_passes():
    assert check_rig(connect(FilePedal()), nam("Neural Amp Modeler/Tone 3000/JCM800.nam"))["ok"] is True


@pytest.mark.parametrize(
    "path",
    ["Neural Amp Modeler/Tone 3000/Missing.nam", "Neural Amp Modeler/User/JCM800.nam", "Tone 3000/JCM800.nam"],
)
def test_a_file_missing_from_the_pedal_is_refused_before_any_write(path):
    pedal = FilePedal()
    result = check_rig(connect(pedal), nam(path))
    assert result["ok"] is False
    assert f"no file at '{path}'" in result["problems"][0] and "find_models" in result["problems"][0]
    with pytest.raises(HeadRushError, match="no file at"):
        apply_rig(connect(pedal), nam(path), sleep=no_sleep)
    assert pedal.puts == []


def test_a_second_instance_is_checked_too():
    blocks = [
        {"slot": 1, "block": "Neural Amp Modeler", "params": {"LoadedClone": "Neural Amp Modeler/Tone 3000/JCM800.nam"}},
        {"slot": 2, "block": "Neural Amp Modeler 2", "params": {"LoadedClone": "Neural Amp Modeler/Tone 3000/Gone.nam"}},
    ]
    problems = check_rig(connect(FilePedal()), without_pedal(blocks=blocks))["problems"]
    assert len(problems) == 1 and problems[0].startswith("Neural Amp Modeler 2 LoadedClone: no file")


def test_a_param_the_expression_pedal_sets_is_refused_before_any_write():
    pedal = Pedal()
    blocks = [{"slot": 1, "block": "Wham", "display_params": {"Pitch": 0}}]
    result = check_rig(connect(pedal), spec(blocks=blocks))
    assert result["ok"] is False
    assert "Wham Pitch follows expression pedal A" in result["problems"][0]
    with pytest.raises(HeadRushError, match="follows expression pedal A"):
        apply_rig(connect(pedal), spec(blocks=blocks), sleep=no_sleep)
    assert pedal.puts == []


def test_check_leaves_expression_params_to_the_build():
    pedal = Pedal()
    result = check_rig(connect(pedal), spec())
    assert result["ok"] is True
    assert any("Expression pedal" in line for line in result["unchecked"])
    # Listing parameters makes the pedal flag the rig as unsaved, so the check never does.
    assert pedal.methods == []


def test_check_warns_about_scene_settings_that_do_nothing():
    pedal = Pedal()
    pedal.meta[FOOTSWITCH] = {
        key: {"type": "integer", "minimum": 0, "maximum": 2}
        for key in ("ModeNew4", "Scene4_1_Mode", "SceneDoubleSwitch4", "ScenePathSwitch4")
    } | {"UserFootSwitchText4": {"type": "string"}}
    scene = {"name": "SOLO", "blocks": {"Wham": "on"}, "path": "A", "doubling": "B"}
    result = check_rig(connect(pedal), spec(footswitches={"4": {"scene": scene}}))
    assert result["ok"] is True
    warnings = " | ".join(result["warnings"])
    assert "Straight Path" in warnings and "Doubling" in warnings


def test_about_and_notes_are_kept_out_of_the_pedal():
    pedal = Pedal()
    full = spec(about=ABOUT)
    full["blocks"][0]["notes"] = "Stands in for the pitch shifter."
    assert check_rig(connect(pedal), full)["ok"] is True
    result = apply_rig(connect(pedal), full, sleep=no_sleep)
    assert result["saved"] is True
    written = repr(pedal.puts) + repr(pedal.methods)
    assert "Some Band" not in written and "pitch shifter" not in written


@pytest.mark.parametrize(
    ("about", "reason"),
    [
        ([], "about must be an object"),
        ({"band": "x"}, "Unknown about keys"),
        ({"song": ""}, "non-empty text"),
        ({"original_gear": [{"item": "Amp", "gear": "x", "certainty": "sure"}]}, "certainty"),
        ({"original_gear": [{"item": "Amp", "gear": "x"}]}, "certainty"),
        ({"original_gear": [{"item": "Amp", "certainty": "confirmed"}]}, "'gear'"),
        (
            {"original_gear": [{"item": "Amp", "gear": "x", "certainty": "confirmed", "source": "http://x.com"}]},
            "https://",
        ),
        ({"guitar": {"pickups": "Bridge"}}, "Unknown about guitar keys"),
        ({"corrections": [{"problem": "Too bright"}]}, "'fix'"),
        ({"sources": [{"title": "Interview"}]}, "https://"),
        ({"sources": {"title": "x"}}, "list of objects"),
    ],
)
def test_malformed_about_is_refused(about, reason):
    pedal = Pedal()
    result = check_rig(connect(pedal), spec(about=about))
    assert result["ok"] is False
    assert reason in result["problems"][0]
    with pytest.raises(HeadRushError, match=reason.replace("(", r"\(")):
        apply_rig(connect(pedal), spec(about=about), sleep=no_sleep)
    assert pedal.puts == []


def test_notes_must_be_text():
    blocks = [{"slot": 1, "block": "Wham", "notes": 3}]
    assert "non-empty text" in check_rig(connect(Pedal()), spec(blocks=blocks))["problems"][0]


def test_scene_notes_belong_to_specs_not_set_scene():
    scene = {"name": "SOLO", "blocks": {}, "notes": "Lead tone"}
    check_scene(4, scene, in_spec=True)
    with pytest.raises(HeadRushError, match="Unknown scene"):
        check_scene(4, scene, require_blocks=False)


def test_check_rig_spec_tool_works_with_writes_off(monkeypatch: pytest.MonkeyPatch):
    pedal = Pedal()
    monkeypatch.setattr(server, "client", connect(pedal, allow_writes=False))
    result = call("check_rig_spec", spec=spec(about=ABOUT))
    assert result["ok"] is True and pedal.puts == []


def test_check_rig_spec_reads_a_spec_file(monkeypatch: pytest.MonkeyPatch, tmp_path):
    pedal = Pedal()
    monkeypatch.setattr(server, "client", connect(pedal, allow_writes=False))
    path = tmp_path / "rig.json"
    path.write_text('{"name": "Whammy", "blocks": [{"slot": 1, "block": "Wham"}]}', encoding="utf-8")
    assert call("check_rig_spec", spec_path=str(path))["ok"] is True
