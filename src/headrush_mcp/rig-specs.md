# Rig specs

`create_rig` builds a new rig from a JSON spec. Empty slots are cleared, so list everything you want. Unknown keys are refused, except comments that start with `_`.

```json
{
  "name": "My Rig",
  "routing": 0,
  "blocks": [
    { "slot": 1, "block": "S1 Drive", "params": { "On": false, "Drive": 0.35 } },
    { "slot": 2, "block": "Amp", "params": { "Type": 15, "GainA": 0.3 } },
    { "slot": 3, "block": "Cab", "params": { "CabType": 5 } }
  ],
  "footswitches": {
    "1": { "module": "S1 Drive" },
    "4": { "scene": { "name": "LEAD", "blocks": { "S1 Drive": "on" } } }
  }
}
```

| Field | Required | Meaning |
|---|---|---|
| `name` | Yes | A rig name not already on the pedal |
| `routing` | No | Routing number, default `0` |
| `mix` | No | Parallel path settings, normalized 0-1 |
| `display_mix` | No | The same settings in dB, percent and microseconds |
| `blocks` | Yes | Blocks by `slot` (1-14), with optional `params` (normalized 0-1), `display_params` (the units the pedal shows) and `notes` |
| `footswitches` | No | By switch number (1-6) |
| `tempo` | No | A BPM from 30 to 240, which makes the rig's tempo Fixed, or `"current"` to follow the global tempo. See [Tempo](#tempo) |
| `expression` | No | The built-in expression pedal. See [Expression pedal](#expression-pedal) |
| `about` | No | What the rig recreates and why. Not written to the pedal. See [Recording the research](#recording-the-research) |

Run `check_rig_spec` before `create_rig`. It reads the pedal but writes nothing, so it works with writes off. It lists every problem at once, and shows the chain with each value in the units the pedal displays, which is the version to confirm with whoever will play the rig. `ok` means `create_rig` would go ahead.

Parameter names and option indexes vary by block, so use `describe_block` to find them. For example, `Type` on `Amp` is an index into its list of models. Numbers in `params` are normalized 0-1. In `display_params`, give them in the units the pedal shows, like `-3` for -3.0 dB, and options by name; a number is read as an option's name, for options named with digits. A value outside the range in `describe_block` is refused. Set a parameter in one or the other, not both. The [API reference](../../docs/api.md) has the conversions.

## Routings

| `routing` | Name | Before split | Path A | Path B | After mix |
|---|---|---|---|---|---|
| 0 | Straight Path | 1-14 | | | |
| 1 | Middle Split 3-4-3 | 1-3 | 4-7 | 8-11 | 12-14 |
| 2 | Middle Split 5-3-3 | 1-5 | 6-8 | 9-11 | 12-14 |
| 3 | Middle Split 7-2-3 | 1-7 | 8-9 | 10-11 | 12-14 |
| 4 | Immediate Split | | 1-5 | 6-10 | 11-14 |

Routings 0 and 1 have been played through. Routings 2-4 are accepted by the pedal, but their slot layouts come from the editor's code and haven't been checked by ear.

## Two amps

Use a split routing, with `Amp` and `Cab` on path A and `Amp 2` and `Cab 2` on path B. `mix` sets how they combine:

| Key | Display range | Example |
|---|---|---|
| `Para1Level`, `Para2Level` | -60 to +12 dB | `0.75` is -6 dB |
| `Para1Pan`, `Para2Pan` | -100 to +100 | `0` is hard left, `1` hard right |
| `ParaDelay` | -30000 to +30000 µs | `0.5` is no delay. Negative delays path A, positive delays path B |
| `ParaXFade` | -100 to +100 | `0.5` is an even blend |

See [`rigs/stern-stereo-test.json`](../../rigs/stern-stereo-test.json) for a full example. The `Amp` and `Cab` blocks can also double in place using their `Doubling` and `DoubleMode` parameters, but `create_rig` hasn't been tested with that. Stereo doubling runs both sides. Switch doubling (`DoubleMode` true) runs one, and the guide only offers a footswitch assigned to `Doubling: A <Switch> B`, or a scene's `doubling`, to change it (User Guide p.11, p.32). Without one, the rig probably stays on one side.

Check the sound in mono if you pan hard, as it depends on how your output is connected.

## Footswitches

**Toggle** a block:

```json
{ "module": "S1 Drive", "operation": "On", "name": "" }
```

`operation` defaults to `On`. `name` overrides the label shown on the pedal. `mode` can be `1` for hold, which hasn't been tested.

**Scene:** sets several things at once with one press.

```json
{
  "scene": {
    "name": "SOLO",
    "blocks": { "S1 Drive": "on", "AIR Delay 2": "off", "Chorus": "nochange" },
    "doubling": "B",
    "path": "nochange",
    "presets": { "S1 Drive": "My Lead" },
    "color": 5
  }
}
```

| Field | Required | Meaning |
|---|---|---|
| `name` | Yes | The label on the pedal |
| `blocks` | Yes in a spec | Blocks in the chain as `on`, `off` or `nochange`. Blocks you don't list become `nochange` |
| `doubling` | No | `A`, `B` or `nochange`, for blocks with `Doubling` on and `DoubleMode` set to Switch |
| `path` | No | `A`, `B` or `nochange`, for split routings |
| `presets` | No | A block preset to recall, from `list_block_presets`. `No Preset` clears one |
| `color` | No | The scene's color, 0-13. The editor shows color 1 onward, and names for the numbers haven't been mapped |

`create_rig` adds a `warnings` list if `doubling` or `path` would do nothing on that rig.

Scene names display in capitals on the official editor, so use capitals for consistency.

`set_scene` takes the same fields, and `get_scene` returns them. With `set_scene`, `blocks` is optional, and anything you leave out keeps its current value, so you can change just `doubling`. To add a second state, call `set_scene` with `state` 2 after building the rig, then `save_loaded_rig`; specs can't include one. MIDI out can't be set here, so do that on the pedal. `get_scene` shows a second state under `second_state`, with the same fields.

Switches 1-3 and 4-6 are separate banks, and each switch has its own scene. Two switches with the same label can still behave differently, so check both. The pedal starts on 4-6, as tested on a Flex Prime, and 1-3 can only be reached if the user has set a hold to Bank A/B in Global Settings. `get_footswitches` warns if not. When switches 1-3 can't be reached, put what matters on 4-6.

If Auto Assign Footswitches is on, the pedal gives each new block the next free switch, and `create_rig` warns when that may happen. Assign every switch you care about in the spec.

## Tempo

Each rig has its own tempo setting (User Guide p.30):

- **Fixed:** the rig always uses its own BPM. Give a number, like `"tempo": 108`.
- **Current:** the rig uses the last tempo, or one tapped on the Tempo footswitch. Give `"tempo": "current"`.

Effects synced to tempo, like a delay with `Sync` on and `Delay_Synced` at `1/4`, follow it. `get_tempo` and `set_tempo` read and change it on the loaded rig.

## Expression pedal

```json
{
  "expression": {
    "mode": "Classic",
    "A": { "assignments": [{ "module": "Wham", "param": "Pitch", "min": 0, "max": 100 }] },
    "B": { "assignments": [{ "module": "Output", "param": "Rig Volume" }] }
  }
}
```

The toe switch swaps between two sides, A and B, and each has four boxes (User Guide p.33-34). `mode` is shared by both sides and sets how many boxes each uses:

| `mode` | Boxes per side | What happens |
|---|---|---|
| `Classic` | 1 | Selecting the other side bypasses this side's parameter |
| `Advanced` | 4 | All of a side's parameters move together. Selecting the other side leaves them at their maximum |
| `Auto-Engage` | 2 | The parameter bypasses when the pedal reaches its off position, after the off delay |

| Field | Required | Meaning |
|---|---|---|
| `mode` | Yes, if anything is assigned | `Classic`, `Advanced` or `Auto-Engage` |
| `A`, `B` | No | Each side's `assignments`, `off_position` and `off_delay_ms` |
| `assignments` | No | Boxes in order, up to what the mode uses. Use `{"module": "Unassigned"}` to skip a box |
| `module` | Yes | A block in the chain, or another module the pedal offers, like `Input`, `Output` or `Looper` |
| `param` | Yes, unless `Unassigned` | A parameter name as the pedal lists it, which can differ from `describe_block`'s names, like `Gate Thresh` on `Input` |
| `min`, `max` | No | The range as a percentage of the parameter's own range, 0-100 |
| `color` | No | -1 to 13, as stored. Names for the numbers haven't been mapped |
| `off_position` | No | Auto-Engage only: `TOE UP`, `TOE DOWN` or `STOP` |
| `off_delay_ms` | No | Auto-Engage only: 0-5000 |

The pedal only lists a block's parameters once the block is in the chain, so `create_rig` checks `module` and `param` after placing the blocks, and doesn't save if the pedal doesn't offer them. On the loaded rig, `list_expression_pedal_actions` lists the options. Listing parameters makes the pedal flag the loaded rig as unsaved, so save it or reload it afterwards.

Don't also set an assigned parameter on its block. The pedal moves it to the pedal's position, so the value doesn't hold: Wham `Pitch` set to 0 read back as 100 % (Flex Prime, 5.2). Set its range with `min` and `max` instead. `check_rig_spec` and `create_rig` refuse such a spec.

The side in use when the rig loads is saved with it (User Guide p.33). This server can't change it, because the official editor doesn't, so `create_rig` warns when the selected side has nothing assigned. Press the toe switch, then save with `save_loaded_rig`.

## Recording the research

A spec can say what it recreates and why, so the reasons stay with the rig. None of this is written to the pedal, which has nowhere to keep it.

```json
{
  "about": {
    "artist": "Audioslave",
    "song": "Like a Stone",
    "version": "Studio recording",
    "summary": "Clean, slightly compressed verses and a whammy solo.",
    "original_gear": [
      { "item": "Amp", "gear": "The amp the guitarist named", "certainty": "confirmed", "source": "https://..." },
      { "item": "Microphone", "gear": "A dynamic mic", "certainty": "hypothesis" }
    ],
    "guitar": { "pickup": "Bridge", "volume": "10", "tone": "8", "notes": "Single coils: Gain lowered to match" },
    "corrections": [{ "problem": "Too bright", "fix": "Treble to 4.5 on the Amp" }],
    "sources": [{ "title": "Interview", "url": "https://...", "supports": "Amp and pedals" }]
  }
}
```

| Field | Meaning |
|---|---|
| `artist`, `song`, `version` | What's being recreated, including which recording |
| `summary` | The tone in a sentence or two |
| `original_gear` | Each piece of gear with `item`, `gear` and `certainty`, and optionally a `source` link |
| `guitar` | How to set the guitar: `pickup`, `volume`, `tone` and `notes` |
| `corrections` | What to change if it sounds off: each has a `problem` and a `fix` |
| `sources` | Each source's `title` and `url`, and optionally what it `supports` |

`certainty` is one of:

- `confirmed`: from the artist, their crew or the engineers.
- `secondary`: from other sources, such as gear rundowns.
- `approximation`: a technical stand-in.
- `hypothesis`: a guess.

Links must start with `https://`.

Blocks, toggle footswitches and scenes can each have `notes`, such as why a model was picked. `set_scene` doesn't take them.

The pedal confirms the values, not the sound. Listen to the rig before trusting the `about` section.

## File and block limits

From the [User Guide](https://cdn.inmusicbrands.com/Software/SGEE/52/HeadRush%20Flex%20Prime%20-%20User%20Guide%20-%20v5.2.0.pdf), firmware 5.2:

- **C-Verb:** one per rig. Files are usually WAV, AIF or OPUS, up to 10 seconds, and only the first two channels are used (p.24).
- **IR:** cabinet IRs are usually WAV files. `IR (1024)` truncates them to 1024 samples to save DSP (p.24).
- **NAM:** up to two A2 captures at Full quality per rig, as two blocks or one doubled block. Up to four A2 Lite, by doubling two blocks. Only one A1 capture. Captures are forced to Lite with more than two loaded, or with a stereo effect before two NAM blocks (p.23).
- **Tails:** with any NAM block in the rig, reverb and delay tails stop when switching rigs (p.23).
- **Clones:** files end in `.ac` (amp and pedal clones) or `.sc` (SuperClones).
- **Loading a file:** give the path `find_models` reports, like `"LoadedClone": "Neural Amp Modeler/Tone 3000/Capture.nam"` on `Neural Amp Modeler`. The pedal accepts a path with no file behind it and only reports it in `FileMissing`, so `check_rig_spec` and `create_rig` refuse a path that isn't on the pedal. A capture of an amp and cab replaces both the `Amp` and `Cab` blocks. See [`rigs/soda-stereo-en-la-ciudad-de-la-furia-nam.json`](../../rigs/soda-stereo-en-la-ciudad-de-la-furia-nam.json).
- **Second instances:** only use blocks that `describe_block` can read. `create_rig` and `set_slot_block` refuse ones the pedal lists without an object, like `ReValver Amp 2`.

Values are reported to be snapped to each parameter's step size (community, Core), so `create_rig` accepts a read-back within one step.

## If a build fails

`create_rig` retries writes that don't hold, then reports `mismatches` without saving. The unnamed draft stays loaded. Retry with `resume_draft: true`, or discard it on the pedal. `resume_draft` only reuses a draft this server built since it started, so after a restart, discard it first.

`saved` is only true once the pedal lists the new rig. If a warning says the save wasn't confirmed, check `list_rigs` before trying again.
