"""Expression pedal and rig tempo, against a pedal with the Flex Prime's schema (firmware 5.2)."""

import asyncio
import json

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from headrush_mcp import server
from headrush_mcp.client import (
    BLOCKS,
    CHAIN,
    FOOTSWITCH,
    MASTER_TEMPO,
    PEDAL1,
    PEDAL2,
    RIG,
    RIGS,
    TONE3000,
    HeadRushClient,
    PolicyError,
)
from headrush_mcp.rigs import apply_rig

WHAM = "/Evil/Engine/Patch/Wham"
PERCENT = {"type": "number", "minimum": 0.0, "maximum": 100.0, "x-options": {"format": "%.0f %%", "grid": 1.0}}
BPM = {"type": "number", "minimum": 30.0, "maximum": 240.0, "x-options": {"format": "%.2f BPM", "grid": 0.01}}
MODULES = ["Unassigned", "Input", "Output", "Looper", "Drum Machine", "Wham"]


def bpm(value: float) -> float:
    return (value - 30) / 210


def side_meta(first: bool) -> dict:
    meta = {
        "AutoEngageDelay": {"type": "number", "minimum": 0.0, "maximum": 5000.0, "x-options": {"format": "%.0f ms", "grid": 10.0}},
        "AutoEngageMode": {"type": "integer", "minimum": 0, "maximum": 2, "x-options": {"strings": ["TOE UP", "TOE DOWN", "STOP"]}},
    }
    for n in range(1, 5):
        meta |= {
            f"Module{n}": {"type": "string"},
            f"Param{n}": {"type": "string"},
            f"Min{n}": PERCENT,
            f"Max{n}": PERCENT,
            f"AssignmentColour{n}": {"type": "integer", "minimum": -1, "maximum": 13},
            f"ModuleList{n}": {"type": "array", "readOnly": True},
        }
    for slot in range(1, 15):
        meta[f"SlotIsControlled{slot}"] = {"type": "boolean"}
    if first:
        meta |= {
            "PedalMode": {"type": "integer", "minimum": 0, "maximum": 2, "x-options": {"strings": ["Classic", "Advanced", "Auto-Engage"]}},
            "PedalAssignment": {"type": "boolean", "x-options": {"strings": ["A", "B"]}},
            "PedalAssignmentEdit": {"type": "integer", "minimum": 0, "maximum": 1},
            "ExternalPedalMode": {"type": "boolean"},
        }
    return meta


def side_values() -> dict:
    values: dict = {"AutoEngageMode": 0, "AutoEngageDelay": 0.0}
    for n in range(1, 5):
        values |= {
            f"Module{n}": "Unassigned",
            f"Param{n}": "",
            f"Min{n}": 0.0,
            f"Max{n}": 1.0,
            f"AssignmentColour{n}": -1,
            f"ModuleList{n}": list(MODULES),
        }
    return values | {f"SlotIsControlled{slot}": False for slot in range(1, 15)}


class Pedal:
    """A pedal with a Wham in slot 1, nothing on the expression pedal and a Current tempo."""

    def __init__(self) -> None:
        self.puts: list[tuple[str, dict]] = []
        self.methods: list[tuple[str, str, list]] = []
        self.params = {"Wham": ["Pitch", "Mix"], "Input": ["Input Gain", "Gate Thresh"]}
        chain = {f"ModuleType{n}": 0 for n in range(1, 15)} | {"ModuleType1": 1, "Routing": 0}
        self.objects = {
            PEDAL1: side_values() | {"PedalMode": 0, "PedalAssignment": False, "PedalAssignmentEdit": 0, "ExternalPedalMode": False},
            PEDAL2: side_values(),
            RIG: {"PresetName": "Mine", "MIDIOut": "", "RigCurPedalAB": False, "Tempo": bpm(120), "TempoFromMaster": True},
            MASTER_TEMPO: {"Tempo": bpm(100)},
            RIGS: {"dirty": False, "loadedName": "Mine", "loadedID": "x", "AllRigNames": ["Mine"]},
            BLOCKS: {"ModuleTypes": ["Empty Slot", "Wham"]},
            CHAIN: chain,
            FOOTSWITCH: {},
            WHAM: {"On": False, "Pitch": 0.0},
            "/Evil/Gui": {"AppVersion": "1", "DeviceName": "d"},
            "/Evil/Engine/CPUMeter": {"CPUTimeSmoothed": 0.1},
        }
        self.meta = {
            PEDAL1: side_meta(True),
            PEDAL2: side_meta(False),
            RIG: {
                "Tempo": BPM,
                "TempoFromMaster": {"type": "boolean", "x-options": {"strings": ["Fixed", "Current"]}},
                "PresetName": {"type": "string"},
                "MIDIOut": {"type": "string"},
            },
            MASTER_TEMPO: {"Tempo": BPM},
            CHAIN: {key: {"type": "integer", "minimum": 0, "maximum": 300} for key in chain},
            WHAM: {"On": {"type": "boolean"}, "Pitch": PERCENT},
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1")
        if path.startswith("/object-method"):
            target, method = path[len("/object-method") :].rsplit("/", 1)
            args = json.loads(request.content)["arguments"]
            self.methods.append((target, method, args))
            if method == "paramList":
                return httpx.Response(200, json={"methodReturnValue": self.params.get(args[1], [])})
            if method == "saveRigAs":
                self.objects[RIGS]["AllRigNames"].append(args[0])
            return httpx.Response(200, json={"methodReturnValue": True})
        if path.startswith("/object-meta"):
            target = path[len("/object-meta") :]
            if target not in self.meta:
                return httpx.Response(404, json={"desc": "no such object"})
            return httpx.Response(200, json={"properties": self.meta[target]})
        target = path[len("/object-properties") :]
        if request.method == "PUT":
            body = json.loads(request.content)
            self.puts.append((target, body))
            self.objects.setdefault(target, {}).update(body)
            return httpx.Response(200, json={})
        return httpx.Response(200, json=self.objects.get(target, {}))

    def written(self) -> list[str]:
        return [key for _, body in self.puts for key in body]


def connect(pedal: Pedal, allow_writes: bool = True) -> HeadRushClient:
    return HeadRushClient(host="fake", allow_writes=allow_writes, transport=httpx.MockTransport(pedal))


@pytest.fixture
def pedal(monkeypatch: pytest.MonkeyPatch) -> Pedal:
    instance = Pedal()
    monkeypatch.setattr(server, "client", connect(instance))
    return instance


def call(tool: str, **args):
    result = asyncio.run(server.mcp.call_tool(tool, args))
    data = result.structured_content
    return data["result"] if set(data) == {"result"} else data


# Policy


@pytest.mark.parametrize(
    ("path", "values"),
    [
        (PEDAL1, {"PedalAssignment": True}),  # The toe switch's job; the editor never writes it.
        (PEDAL1, {"PedalAssignmentEdit": 1}),
        (PEDAL1, {"ExternalPedalMode": True}),
        (PEDAL1, {"SlotIsControlled1": True}),
        (PEDAL1, {"Module5": "Wham"}),
        (PEDAL2, {"PedalMode": 1}),  # Only Pedal1 has the shared mode.
        (PEDAL1, {"Min1": 50}),  # Not normalized.
        (RIG, {"PresetName": "x"}),
        (RIG, {"MIDIOut": "x"}),
        (RIG, {"Tempo": 108}),  # Not normalized.
        (MASTER_TEMPO, {"Tempo": 0.5}),  # The global tempo isn't the rig's.
    ],
)
def test_only_what_the_editor_writes_on_pedals_and_rig_is_writable(path, values):
    instance = Pedal()
    with pytest.raises(PolicyError):
        connect(instance).set_properties(path, values)
    assert instance.puts == []


def test_param_list_and_downloads_need_writes_on():
    # paramList made a clean saved rig report dirty on a Flex Prime at 5.2, so it isn't a read.
    instance = Pedal()
    client = connect(instance, allow_writes=False)
    for path, method, args in (
        (PEDAL1, "paramList", [0, "Wham"]),
        (PEDAL2, "paramList", [3, "Input"]),
        (TONE3000, "downloadModelToDevice", [1, "https://www.tone3000.com/x.nam", "x"]),
    ):
        with pytest.raises(PolicyError, match="disabled"):
            client.call(path, method, args)
    with pytest.raises(PolicyError, match="not allowed"):
        client.call(TONE3000, "logout", [])
    assert instance.methods == []


def test_param_list_is_not_tracked_as_an_edit_by_this_server():
    # The pedal sets `dirty` itself, and the rig's contents don't change.
    client = connect(Pedal())
    assert client.call(PEDAL2, "paramList", [3, "Input"]) == ["Input Gain", "Gate Thresh"]
    client.require_clean()


def test_expression_and_tempo_writes_count_as_unsaved_edits():
    for path, values in ((PEDAL1, {"Min1": 0.2}), (RIG, {"TempoFromMaster": False})):
        client = connect(Pedal())
        client.set_properties(path, values)
        with pytest.raises(PolicyError, match="made through this server"):
            client.require_clean()


def test_a_download_is_not_a_rig_edit():
    client = connect(Pedal())
    client.call(TONE3000, "downloadModelToDevice", [1, "https://www.tone3000.com/x.nam", "x"])
    client.require_clean()


# Reading


def test_get_expression_pedals_reads_both_sides_in_the_spec_shape(pedal):
    pedal.objects[PEDAL1] |= {
        "Module1": "Wham",
        "Param1": "Pitch",
        "Min1": 0.1,
        "Max1": 0.9,
        "AssignmentColour1": 3,
        "SlotIsControlled1": True,
    }
    pedal.objects[PEDAL2] |= {"AutoEngageMode": 2, "AutoEngageDelay": 0.1}
    assert call("get_expression_pedals") == {
        "mode": "Classic",
        "A": {
            "assignments": [{"module": "Wham", "param": "Pitch", "min": 10.0, "max": 90.0, "color": 3}],
            "off_position": "TOE UP",
            "off_delay_ms": 0.0,
            "controlled_slots": [1],
        },
        "B": {"assignments": [], "off_position": "STOP", "off_delay_ms": 500.0, "controlled_slots": []},
        "selected": "A",
        "external_pedal_mode": False,
        "warnings": [],
    }
    assert pedal.puts == []


def test_get_expression_pedals_keeps_box_positions(pedal):
    pedal.objects[PEDAL1] |= {"PedalMode": 1, "Module2": "Wham", "Param2": "Mix"}
    result = call("get_expression_pedals")
    assert [a["module"] for a in result["A"]["assignments"]] == ["Unassigned", "Wham"]


def test_get_expression_pedals_warns_about_boxes_the_mode_ignores(pedal):
    pedal.objects[PEDAL1] |= {"Module1": "Wham", "Param1": "Pitch", "Module2": "Wham", "Param2": "Mix"}
    warnings = call("get_expression_pedals")["warnings"]
    assert any("assignment 2" in w and "Classic mode only uses 1" in w for w in warnings)


def test_get_expression_pedals_warns_when_the_selected_side_is_empty(pedal):
    pedal.objects[PEDAL1] |= {"Module1": "Wham", "Param1": "Pitch", "PedalAssignment": True}
    result = call("get_expression_pedals")
    assert result["selected"] == "B"
    assert any("toe switch" in w and "select A" in w for w in result["warnings"])


def test_list_expression_pedal_actions_lists_modules_then_parameters(pedal):
    assert call("list_expression_pedal_actions", pedal="B", assignment=2)["modules"] == MODULES
    result = call("list_expression_pedal_actions", pedal="B", assignment=2, module="Wham")
    assert result["params"] == ["Pitch", "Mix"]
    # As the official editor calls it: the zero-based box, then the module.
    assert pedal.methods[-1] == (PEDAL2, "paramList", [1, "Wham"])


def test_listing_modules_works_with_writes_off_but_listing_params_does_not(monkeypatch: pytest.MonkeyPatch):
    instance = Pedal()
    monkeypatch.setattr(server, "client", connect(instance, allow_writes=False))
    assert call("list_expression_pedal_actions", pedal="A")["modules"] == MODULES
    with pytest.raises(ToolError, match="Writes are disabled"):
        call("list_expression_pedal_actions", pedal="A", module="Wham")
    assert instance.methods == []


# Writing


def test_set_expression_pedal_writes_module_before_param_one_key_at_a_time(pedal):
    result = call("set_expression_pedal", pedal="A", module="Wham", param="Pitch", min_percent=0, max_percent=80, color=5)
    assert [list(body) for _, body in pedal.puts] == [["Module1"], ["Param1"], ["Min1"], ["Max1"], ["AssignmentColour1"]]
    assert pedal.objects[PEDAL1]["Max1"] == pytest.approx(0.8)
    assert result["mismatches"] == []
    assert result["expression"]["A"]["assignments"] == [
        {"module": "Wham", "param": "Pitch", "min": 0.0, "max": 80.0, "color": 5}
    ]
    assert server.client.status()["unsaved_edits"] is True


def test_set_expression_pedal_can_change_just_a_range(pedal):
    pedal.objects[PEDAL1] |= {"Module1": "Wham", "Param1": "Pitch"}
    call("set_expression_pedal", pedal="A", max_percent=50)
    assert pedal.written() == ["Max1"]


def test_set_expression_pedal_keeps_the_module_when_only_a_param_is_given(pedal):
    pedal.objects[PEDAL1] |= {"Module1": "Wham", "Param1": "Pitch"}
    call("set_expression_pedal", pedal="A", param="Mix")
    assert pedal.objects[PEDAL1]["Param1"] == "Mix"


def test_set_expression_pedal_writes_the_mode_first_on_pedal1(pedal):
    call("set_expression_pedal", pedal="B", assignment=3, module="Wham", param="Mix", mode="Advanced")
    assert pedal.puts[0] == (PEDAL1, {"PedalMode": 1})
    assert pedal.objects[PEDAL2]["Module3"] == "Wham"


def test_set_expression_pedal_sets_auto_engage_on_one_side(pedal):
    call("set_expression_pedal", pedal="B", off_position="TOE DOWN", off_delay_ms=500)
    assert pedal.puts == [(PEDAL2, {"AutoEngageMode": 1}), (PEDAL2, {"AutoEngageDelay": 0.1})]


def test_unassigned_clears_the_param(pedal):
    pedal.objects[PEDAL1] |= {"Module1": "Wham", "Param1": "Pitch"}
    call("set_expression_pedal", pedal="A", module="Unassigned")
    assert pedal.objects[PEDAL1]["Module1"] == "Unassigned"
    assert pedal.objects[PEDAL1]["Param1"] == ""


@pytest.mark.parametrize(
    ("args", "reason"),
    [
        ({"pedal": "C", "module": "Wham", "param": "Pitch"}, "must be 'A' or 'B'"),
        ({"assignment": 5, "module": "Wham", "param": "Pitch"}, "Assignment must be 1-4"),
        ({"module": "Wham"}, "needs a 'param'"),
        ({"module": "Wham", "param": "Pitch Bend"}, "no expression parameter 'Pitch Bend'"),
        ({"module": "Chorus", "param": "Rate"}, "can't control 'Chorus'"),
        ({"assignment": 2, "module": "Wham", "param": "Mix"}, "Classic mode uses 1 assignment"),
        ({"assignment": 3, "module": "Wham", "param": "Mix", "mode": "Auto-Engage"}, "Auto-Engage mode uses 2"),
        ({"module": "Wham", "param": "Pitch", "mode": "Turbo"}, "must be one of"),
        ({"max_percent": 150}, "percentage from 0 to 100"),
        ({"color": 14}, "color' must be -1-13"),
        ({"param": "Pitch"}, "has no module"),
        ({"off_position": "SIDEWAYS"}, "isn't an option"),
        ({"off_delay_ms": 6000}, "between 0 and 5000"),
        ({}, "Nothing to change"),
    ],
)
def test_set_expression_pedal_refuses_before_writing(pedal, args, reason):
    with pytest.raises(ToolError, match=reason):
        call("set_expression_pedal", **args)
    assert pedal.puts == []


def test_set_expression_pedal_needs_writes_enabled(monkeypatch: pytest.MonkeyPatch):
    instance = Pedal()
    monkeypatch.setattr(server, "client", connect(instance, allow_writes=False))
    with pytest.raises(ToolError, match="Writes are disabled"):
        call("set_expression_pedal", module="Wham", param="Pitch")
    assert instance.puts == []


# Tempo


def test_get_tempo_follows_the_global_tempo_when_current(pedal):
    assert call("get_tempo") == {"mode": "Current", "bpm": 120.0, "current_bpm": 100.0, "effective_bpm": 100.0}


def test_set_tempo_with_a_bpm_makes_it_fixed(pedal):
    result = call("set_tempo", bpm=108)
    assert pedal.puts == [(RIG, {"TempoFromMaster": False}), (RIG, {"Tempo": pytest.approx(bpm(108))})]
    assert result == {"mode": "Fixed", "bpm": 108.0, "current_bpm": 100.0, "effective_bpm": 108.0, "mismatches": []}


def test_set_tempo_can_follow_the_global_tempo_again(pedal):
    pedal.objects[RIG]["TempoFromMaster"] = False
    assert call("set_tempo", mode="current")["mode"] == "Current"
    assert pedal.written() == ["TempoFromMaster"]


@pytest.mark.parametrize(
    ("args", "reason"),
    [
        ({}, "Give a bpm"),
        ({"bpm": 300}, "between 30 and 240"),
        ({"bpm": 100, "mode": "Current"}, "only applies to a Fixed"),
        ({"mode": "Slow"}, "must be 'Fixed' or 'Current'"),
    ],
)
def test_set_tempo_refuses_before_writing(pedal, args, reason):
    with pytest.raises(ToolError, match=reason):
        call("set_tempo", **args)
    assert pedal.puts == []


# Rig specs

SPEC = {
    "name": "Whammy",
    "blocks": [{"slot": 1, "block": "Wham", "params": {"On": False}}],
    "tempo": 108,
    "expression": {
        "mode": "Classic",
        "A": {"assignments": [{"module": "Wham", "param": "Pitch", "min": 0, "max": 100}]},
    },
}


def no_sleep(_: float) -> None:
    pass


def test_create_rig_sets_tempo_and_expression_and_saves():
    instance = Pedal()
    result = apply_rig(connect(instance), SPEC, sleep=no_sleep)
    assert result["saved"] is True and result["mismatches"] == []
    assert instance.objects[RIG]["TempoFromMaster"] is False
    assert instance.objects[RIG]["Tempo"] == pytest.approx(bpm(108))
    assert instance.objects[PEDAL1]["PedalMode"] == 0
    assert (instance.objects[PEDAL1]["Module1"], instance.objects[PEDAL1]["Param1"]) == ("Wham", "Pitch")
    assert result["tempo"]["effective_bpm"] == 108.0
    assert result["expression"]["A"]["assignments"][0]["param"] == "Pitch"
    # The parameter is checked once the chain is in place, before saving.
    names = [method for _, method, _ in instance.methods]
    assert names.index("makeNewRigConfirm") < names.index("paramList") < names.index("saveRigAs")


def test_create_rig_does_not_save_an_expression_param_the_pedal_does_not_offer():
    instance = Pedal()
    instance.params["Wham"] = ["Mix"]
    result = apply_rig(connect(instance), SPEC, sleep=no_sleep)
    assert result["saved"] is False
    assert any("no expression parameter 'Pitch'" in m for m in result["mismatches"])


def test_create_rig_can_follow_the_global_tempo():
    instance = Pedal()
    instance.objects[RIG]["TempoFromMaster"] = False
    spec = {"name": "Follow", "blocks": SPEC["blocks"], "tempo": "current"}
    assert apply_rig(connect(instance), spec, sleep=no_sleep)["saved"] is True
    assert instance.objects[RIG]["TempoFromMaster"] is True


def test_create_rig_can_set_just_the_mode():
    instance = Pedal()
    spec = {"name": "Adv", "blocks": SPEC["blocks"], "expression": {"mode": "Advanced"}}
    assert apply_rig(connect(instance), spec, sleep=no_sleep)["saved"] is True
    assert instance.objects[PEDAL1]["PedalMode"] == 1


def with_expression(**expression) -> dict:
    return SPEC | {"expression": expression}


@pytest.mark.parametrize(
    ("spec", "reason"),
    [
        (SPEC | {"tempo": "fast"}, "tempo must be a BPM"),
        (SPEC | {"tempo": 20}, "between 30 and 240"),
        (SPEC | {"expression": ["Wham"]}, "expression must be an object"),
        (with_expression(A={"assignments": [{"module": "Wham", "param": "Pitch"}]}), "needs a 'mode'"),
        (with_expression(mode="Turbo"), "must be one of"),
        (with_expression(mode="Classic", C={}), "Unknown expression keys"),
        (with_expression(mode="Classic", A={"boxes": []}), "Unknown expression pedal A keys"),
        (with_expression(mode="Classic", A={"assignments": [{"module": "Wham", "parameter": "Pitch"}]}), "Unknown expression pedal A assignment 1 keys"),
        (with_expression(mode="Classic", A={"assignments": [{"module": "Unassigned"}, {"module": "Wham", "param": "Mix"}]}), "Classic mode uses 1"),
        (with_expression(mode="Advanced", A={"assignments": [{"module": "Wham", "param": "Mix"}] * 5}), "list of up to 4"),
        (with_expression(mode="Classic", A={"assignments": [{"module": "Wham", "param": "Pitch", "max": 120}]}), "0 to 100"),
        (with_expression(mode="Classic", A={"assignments": [{"param": "Pitch"}]}), "needs a 'module'"),
        (with_expression(mode="Classic", A={"off_position": "SIDEWAYS"}), "isn't an option"),
    ],
)
def test_bad_tempo_and_expression_specs_are_refused_before_touching_the_pedal(spec, reason):
    instance = Pedal()
    with pytest.raises(ToolError, match=reason):
        apply_rig(connect(instance), spec, sleep=no_sleep)
    assert instance.puts == []
    assert not any(method == "makeNewRigConfirm" for _, method, _ in instance.methods)
