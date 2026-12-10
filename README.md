# headrush-mcp

A local MCP server for the HeadRush Flex Prime. It lets an AI assistant on your computer inspect your pedal and build rigs: chains, parallel amps, scenes, footswitches, the expression pedal and tempo. It can also find NAM captures on Tone3000 and download them to the pedal.

It talks to the Remote Editor built into the pedal, over your home network. It runs as a stdio subprocess of your MCP client, with no cloud service and no network port of its own. Tone3000 searches and downloads are made by the pedal itself, with the Tone3000 sign-in you set up in the official editor.

> **Unofficial.** The pedal's API is undocumented and was worked out from the editor's own traffic, so firmware updates may break this. It's only been tested on a Flex Prime running firmware `5.2.0.2a405ee`. Other models may differ. Not affiliated with HeadRush or inMusic.

**Models:** the Flex Prime is the only model tested. The Core and Prime run the same HeadRush Remote API from firmware 4.0, but they have different footswitch counts, so they're untested here and footswitch tools may not fit them. The Pedalboard, Gigboard and MX5 have no HeadRush Remote and aren't supported.

## Requirements

- A HeadRush Flex Prime on firmware 4.0 or later (current firmware recommended), on Wi-Fi, with **Global Settings > HeadRush Remote** turned on
- A computer on the same network
- [uv](https://docs.astral.sh/uv/)
- An MCP client that supports stdio servers, such as Claude Code or Claude Desktop

## Setup

1. Get the code and install it:

   ```bash
   git clone https://github.com/Haervwe/headrush-mcp.git
   cd headrush-mcp
   uv sync
   ```

2. Check the pedal is reachable. Open `http://headrushflexprime.local` in a browser, and you should see the Remote Editor. If not, use the IP shown on the pedal under Menu → Global Settings.

3. Add the server to your MCP client's config, using the full path to this folder:

   ```json
   {
     "mcpServers": {
       "headrush": {
         "command": "uv",
         "args": ["run", "--directory", "/path/to/headrush-mcp", "headrush-mcp"],
         "env": {
           "HEADRUSH_HOST": "headrushflexprime.local",
           "HEADRUSH_ALLOW_WRITES": "0"
         }
       }
     }
   }
   ```

   In Claude Code, opening this folder is enough: its [`.mcp.json`](.mcp.json) starts the server with `uv` and reads the settings below from your environment, with writes off unless `HEADRUSH_ALLOW_WRITES` is `1`. Claude Code asks once whether to trust it.

4. Restart your client and ask it something like "what rig is loaded on my HeadRush?"

### Settings

| Variable | Default | Purpose |
|---|---|---|
| `HEADRUSH_HOST` | `headrushflexprime.local` | The pedal's hostname or IP. An IP avoids mDNS lookups, but use a DHCP reservation so it doesn't change |
| `HEADRUSH_ALLOW_WRITES` | off | Set to `1` to enable tools that change the pedal |
| `HEADRUSH_TIMEOUT` | `15` | Seconds to wait for each answer from the pedal, up to 300. Raise it on a slow network |
| `HEADRUSH_GUITAR` | none | Your guitar and pickups, like `Strat-style, single coils`, so the `tone_match` prompt doesn't have to ask |

## Tools

**Read:**

| Tool | What it does |
|---|---|
| `get_status` | Firmware, loaded rig, unsaved-edit flag, DSP load |
| `list_rigs`, `list_setlists`, `get_setlist` | Browse your library |
| `get_current_rig` | Loaded rig's routing, mix and chain |
| `get_footswitches` | Footswitch summary |
| `get_scene` | One scene's blocks, A/B doubling, path, presets and color, including a second state if it has one |
| `list_footswitch_actions` | What a footswitch can control: modules and their operations |
| `get_footswitch_settings` | Global tuner, looper and auto-assign settings |
| `get_expression_pedals`, `list_expression_pedal_actions` | Expression pedal mode, sides A and B, and what each box can control. Listing a module's parameters needs writes on, because the pedal then flags the rig as unsaved |
| `get_tempo` | The rig's tempo: Fixed at its own BPM, or following the global tempo |
| `get_rig_spec_format` | The `create_rig` spec format, also available as a resource |
| `check_rig_spec` | Check a spec as `create_rig` would, reporting every problem at once, and show the chain in the units the pedal displays. Writes nothing |
| `find_models` | Search blocks, models and installed files by name or by the gear they're inspired by ([details](#finding-models)) |
| `list_blocks`, `list_block_presets` | Available blocks and their presets |
| `get_block`, `describe_block` | A block's values, as 0-1 or as shown on the pedal, and its parameter schema |
| `list_routings` | Signal routings and their slot layouts |

**Tone3000**, through the pedal's own sign-in:

| Tool | What it does |
|---|---|
| `search_tone3000` | Search NAM captures by name, gear, size and architecture |
| `list_tone3000_models` | A tone's downloadable models |
| `download_tone3000_model` | Save a model to the pedal's `Neural Amp Modeler/Tone 3000` folder. Needs `HEADRUSH_ALLOW_WRITES=1`, and refuses a name that's taken |

**Write** (needs `HEADRUSH_ALLOW_WRITES=1`):

| Tool | What it does | Saved? |
|---|---|---|
| `set_block_params`, `set_slot_block` | Edit blocks, in 0-1 or real units, and the chain | No |
| `set_routing`, `set_mix` | Change routing and parallel mixing | No |
| `set_footswitch`, `set_scene`, `remove_scene_second_state` | Assign footswitches and scenes, including a scene's second state | No |
| `set_expression_pedal`, `set_tempo` | Assign the expression pedal, and set the rig's tempo | No |
| `activate_scene` | Fire a scene | No |
| `load_rig` | Switch rigs | No |
| `create_rig` | Build, verify and save a rig from a [spec](src/headrush_mcp/rig-specs.md) | Yes, as a new rig |
| `save_rig_as_new` | Save under a new name | Yes, as a new rig |
| `save_loaded_rig` | Overwrite the loaded rig's saved copy | **Yes, overwrites** |

## Matching a song's tone

The `tone_match` prompt walks your assistant through recreating the guitar tone of a recording:

1. Research the original gear, marking how certain each fact is.
2. Pick the closest blocks, models and IRs on your pedal, using `find_models` and `describe_block`.
3. Look for NAM captures of the original amp, installed or on Tone3000, sorted by downloads. It asks before downloading one.
4. Adapt the settings to your guitar.
5. Write a [spec](src/headrush_mcp/rig-specs.md) that keeps the research in its `about` section.
6. Check it with `check_rig_spec`.
7. Build it with `create_rig`, only once you say yes.

It takes `artist` and `song`, and optionally `version`, for a live recording for example, and `guitar`. In Claude Desktop, pick it from the **+** menu under this server. In Claude Code, run `/mcp__headrush__tone_match "Artist" "Song"`.

The result is a starting point. The pedal confirms the values, but only your ears can judge the tone, so compare it with the record and use the corrections it gives you.

## Finding models

Block names don't always say what they are, so `find_models` lets your assistant search by real gear. "Klon" finds `K Drive`, and "twin" finds the `67 Black Duo` amp. It combines two sources:

- **A shipped catalog** covers blocks and built-in and ReValver amps, cabs and mics. Categories come from the pedal. What each model is inspired by comes from [Headrush Help](https://headrush-help.vercel.app/), a free community reference by Stefano Luciani and Donato Iacoviello, which also explains each block's controls. Those links are community research, not official information, and aren't endorsed by HeadRush or the gear's makers.
- **Factory IRs:** what the cabs in the `HeadRush` and `Choptones` IR folders are based on comes from [Headrush Flex Prime Models](https://docs.google.com/spreadsheets/d/1CqAmBDMYMWZTNKGA1qGIsb59rt8inyNvjI2egchnzu0/), a community spreadsheet. It's not official either. Each `HeadRush` cab folder holds 20 variants of one cab, so they all share its entry.
- **Your pedal** provides what's installed and each option's index, along with your clone, NAM, IR and reverb files.

Anything the catalog doesn't know, like a capture from Tone3000, is still listed, but with `inspired_by` empty. Files are only identified by name, so name them well if you want to search for them. If the pedal isn't reachable, the catalog still answers, with `installed` unknown.

## Safety

Write tools change the pedal immediately, so a rig can change while you're playing, and new settings can be loud. Keep your volume down when trying something new.

- Writes are off until you enable them.
- Only allowlisted device calls are possible. Deleting and renaming rigs, setlist changes and HeadRush Cloud aren't available, so do those on the pedal or in the Remote Editor. Tone3000 is limited to search and download: no sign-in, demos or deleting. A downloaded file can only be removed on the pedal or in the Remote Editor.
- Expression pedal writes are limited to what the official editor writes. The side selected with the toe switch, and global settings, are left to you.
- `load_rig` and `create_rig` are refused if the loaded rig has unsaved edits. The pedal doesn't flag edits made over its API, so the server also remembers its own until you save or load a rig. It forgets them when it restarts. Edits made on the pedal itself aren't flagged either (Flex Prime, firmware 5.2), so save those before asking your assistant to load or create a rig.
- `save_rig_as_new` and `create_rig` are refused if the name already exists.
- Those checks refuse if the pedal doesn't report what they need, such as after a firmware change.
- A new rig only counts as saved once the pedal lists it.
- Each tool tells your MCP client whether it's read-only or can replace something, for clients that use those hints.
- `save_loaded_rig` is the only way to overwrite a rig, and it must be given the loaded rig's exact name.
- Values are checked against the pedal's own schema before writing.
- `set_slot_block` and `create_rig` refuse blocks that the pedal lists but has no object for, like `ReValver Amp 2` on current firmware. Writing one of those crashed a Core's audio engine in a community test.
- `create_rig` only saves if every value reads back correctly. The pedal is reported to snap values to each parameter's step size (community, tested on a Core), so a read-back within one step counts as correct.

**Stay on a trusted network.** The pedal's API is plain HTTP. No login was needed on the tested pedal, and **Authorize with PIN** is something you turn on, so it's probably off by default. Anything on your network can likely reach it, with or without this server. Don't expose it or this server to the internet. Treat text from rig names and other device data as untrusted input to your assistant.

## Good to know

- **Footswitch banks:** switches 1-3 and 4-6 are the two banks, and software can't tell which one the pedal is showing. The tested pedal starts on 4-6, and 1-3 need a hold set to Bank A/B, so see [Reaching both banks](#reaching-both-banks). Put what you use most on the same bank.
- **Auto-assign:** with **Auto Assign Footswitches** on in Global Settings, the pedal gives each newly placed block the next free switch. `set_slot_block` and `create_rig` warn when that may take a switch, and `get_footswitches` reports the setting.
- **Numbers are normalized by default:** parameters are 0-1 on the wire. Pass `display=true` to `get_block`, `set_block_params` or `set_mix` to use the units the pedal shows, like -3 for -3.0 dB, or `display_params` in a rig spec. See the [API reference](docs/api.md) for the conversions.
- **Second instances:** names ending in ` 2`, like `Amp 2`, let the same block type appear twice. They're how you run two amps.
- **Hearing the result:** the server can verify settings, but not sound, so you'll be the judge.
- **MIDI:** the pedal can also be controlled with MIDI CC messages from a MIDI controller. This server doesn't send MIDI, but [docs/midi.md](docs/midi.md) lists what's available.

### Reaching both banks

The Flex Prime has three switches and two banks of three assignments per rig. Only one bank is available until a hold is set to Bank A/B. On the tested Flex Prime that's switches 4-6, so 1-3 are the ones behind the hold. To use both, on the pedal:

1. Go to **Global Settings > General**.
2. Set **Assign Tuner Footswitch** (the hold function of switch 3) or **Assign Looper Footswitch** (the hold of switch 2) to **Bank A/B**.
3. Check that **Footswitch Function** is **On Release**. On Press disables hold functions, so you can't change banks.

Now hold that switch to flip between banks, live or while editing in Hardware Assign. The trade-off is losing hold-for-tuner or hold-for-looper on that switch. The tuner is still in the menu, and **Global Settings > Expression Pedal** can open it when a volume pedal reaches 0%. MIDI CC 20 also flips the bank. These settings affect every rig, and this server only reads them.

`get_footswitches` warns when switches 1-3 are assigned but can't be reached, or when On Press has disabled holds. They're left out when the settings can't be read or their options aren't named.

## Example rigs

Starting points in [`rigs/`](rigs/), to adapt with your own ears:

| Spec | What it is |
|---|---|
| [`stern-stereo-test.json`](rigs/stern-stereo-test.json) | Mike Stern-inspired detune, delay and overdrive on two parallel amps, with scenes ([notes](docs/stern-tipatinas.md)) |
| [`stern-tipatinas.json`](rigs/stern-tipatinas.json) | The same idea on one amp, using about half the DSP |
| [`metheny-follow-me.json`](rigs/metheny-follow-me.json) | Pat Metheny-inspired guitar synth over a 14/26 ms split ([notes](docs/metheny-follow-me.md)) |
| [`audioslave-like-a-stone.json`](rigs/audioslave-like-a-stone.json) | Audioslave "Like a Stone"-inspired tremolo verse and whammy solo, with a fixed tempo and the expression pedal on pitch |

To try one, ask your assistant to `create_rig` with the file's full path.

## Troubleshooting

| Problem | Try |
|---|---|
| Can't connect | Open the editor in a browser. `get_status` shows the address the server is using. If `.local` fails, set `HEADRUSH_HOST` to the IP. Check you're on the same network and not routing through a VPN. If **New Connection Attempts** is set to **Deny** under Global Settings > HeadRush Remote, the pedal rejects new clients (User Guide p.61), which probably looks like a network failure (untested) |
| Error 403 | HeadRush Remote is probably off (community reports from a Core). Turn it on under Global Settings > HeadRush Remote |
| Error 401, or the pedal shows a PIN | **Authorize with PIN** is on (firmware 5.0 and later). This server can't pair. Approve the connection on the pedal if it offers that, or turn Authorize with PIN off while you use it |
| "Didn't answer ... within 15 seconds" | The pedal may be busy, for example loading a rig or downloading a model. Try again, or raise `HEADRUSH_TIMEOUT` |
| "The connection dropped ... may or may not have been made" | A change was sent but no answer came back, so the server didn't resend it. Read the state back before trying again |
| "Writes are disabled" | Set `HEADRUSH_ALLOW_WRITES` to `1` and restart your client |
| "Has unsaved edits" | Save or discard them on the pedal first |
| "Unsaved edits made through this server" | Save them with `save_loaded_rig` or `save_rig_as_new`, or load another rig on the pedal to discard them |
| `create_rig` reports mismatches | Nothing was saved. Retry with `resume_draft`, or discard the draft on the pedal |
| `resume_draft` is refused | It only reuses a draft this server built since it started, so a draft from before a restart, or your own, is left alone. Discard the draft on the pedal, then run `create_rig` without it |
| "Didn't confirm saving" | The pedal didn't list the new name in time. Check `list_rigs` before trying again, since it may have saved |
| Can't reach one bank of switches | Changing banks needs a hold set to Bank A/B. See [Reaching both banks](#reaching-both-banks) |
| A block took a footswitch you didn't assign | Auto Assign Footswitches is on. Reassign it, or turn the setting off on the pedal |
| A value reads back slightly different | The pedal is reported to snap to the parameter's step size (community, Core). A difference within one step is normal |
| "Pedal B is selected and has nothing assigned" | The rig loads with the side last selected by the toe switch. Press the toe switch, then save |
| Tone3000 says the request failed | Sign the pedal in to Tone3000 from the official editor |

## Development

```bash
uv run pytest
```

Tests use a simulated pedal and don't touch your network. See [`docs/api.md`](docs/api.md) for what's known about the pedal's API, and [`AGENTS.md`](AGENTS.md) for rules when changing this code.

## Limitations

- State is read over REST. The pedal's WebSocket push isn't used yet, though it can report edits made on the pedal itself. See [Live updates](docs/api.md#live-updates) for what's been tested.
- A rig can only be inspected once it's loaded, because no read-only way to fetch an unloaded rig has been found.
- Toggle footswitches and scenes with one or two states are tested on a Flex Prime on firmware 5.2. `activate_scene` fires a two-state scene's current state but doesn't alternate to the other one, so reaching the second state takes a press on the pedal. MIDI out can't be set, and the active A/B side can't be read.
- The catalog was built for firmware `5.2.0.2a405ee`, and writing a clone, NAM, IR or reverb file to a block hasn't been tested yet.

## Thanks

To Stefano Luciani and Donato Iacoviello for [Headrush Help](https://headrush-help.vercel.app/). Their research is the source of the catalog's "inspired by" information, and their site is the place to learn what each block's controls do. They aren't involved with this project.

To the authors of the [Headrush Flex Prime Models](https://docs.google.com/spreadsheets/d/1CqAmBDMYMWZTNKGA1qGIsb59rt8inyNvjI2egchnzu0/) spreadsheet, the source for the factory IRs.

## License

[MIT](LICENSE)
