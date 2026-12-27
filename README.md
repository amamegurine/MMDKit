English | [简体中文](README.zh-CN.md) | [日本語](README.ja.md)

# MMDKit

MMDKit is a Python toolkit for making MMD videos in Unreal Engine 5.8.

It reads PMX models and VMD cameras, builds materials, lights, camera and post effects from a config file, records and bakes the hair and skirt physics, checks the result, and fills the Movie Render Queue.

> [!NOTE]
> Still in development. The config format may change between versions. Log messages, comments and the files in `docs/` are in Chinese only.

## Supported versions

| | Version | |
|---|---|---|
| System | Windows x64 | Tested on Windows 11 |
| Unreal Engine | 5.8 | Tested on 5.8.3 and 5.8.4. Other versions are not supported |
| Python | 3.11 or later | Tested on 3.11 and 3.12. 3.10 also works with `pip install tomli`. Inside Unreal the bundled Python is used |
| Model | PMX 2.0 / 2.1 | For the material data. The mesh itself is imported into Unreal as a binary FBX 7.x |
| Camera | VMD | 30 fps, converted to the frame rate of the sequence |
| Hair and skirt physics | A plugin that runs in the Post Process Animation Blueprint | Tested with [Miyura](https://github.com/amamegurine/Miyura) only. Not needed if the motion is already baked |
| ffmpeg | Any recent build | Optional, for joining the frames into a video |

Unreal plugins to enable: Python Editor Script Plugin, Editor Scripting Utilities, Sequencer Scripting, Movie Render Queue.

- [Features](#features)
- [Quick start](#quick-start)
- [Using it with an agent](#using-it-with-an-agent)
- [Steps](#steps)
- [Offline tools](#offline-tools)
- [Config](#config)
- [Known issues](#known-issues)
- [Tests](#tests)
- [Related projects](#related-projects)
- [License](#license)

## Features

- Materials, lights, post effects and render settings live in TOML files. Swap the style file to change the look
- `--dry-run` shows what a step would change before it writes anything. Running a step twice does not create duplicates
- Hair and skirts are recorded from the live physics, checked for sudden jumps and for strands passing through the arms, then written to a normal animation. You can switch back to live physics at any time
- If the physics fails in one shot, record only that shot again and splice it in at the camera cut
- Change characters, sets and key light direction from shot to shot
- Unreal can run in the background to play the whole song, record it, or save small check pictures
- Python standard library only

Models, motions, cameras, music and the physics plugin are not included.

## Quick start

1. Copy `projects/_template` to `projects/<song>` and fill in `project.toml`.
2. Check the config:

   ```bash
   python tools/check_project.py projects/<song>/project.toml
   ```

3. Run the steps in Unreal, in the Output Log with the input set to Cmd. Look at the plan first:

   ```text
   py "<MMDKit>/scripts/ue_run.py" "<project.toml>" materials --dry-run
   py "<MMDKit>/scripts/ue_run.py" "<project.toml>" materials
   ```

   Then do the same for `camera`, `lighting`, `focus` and `post`.

4. If you use physics in Unreal, record, check and bake it. Close the editor before baking:

   ```bash
   python tools/ue_headless.py <project.toml> record
   python tools/check_takes.py <project.toml>
   python tools/ue_headless.py <project.toml> bake --save
   ```

5. Run `go`, then open Movie Render Queue and press Render (Local).
6. Check the rendered frames and get the ffmpeg command:

   ```bash
   python tools/finish_frames.py <project.toml>
   ```

The full order, with what to check at each stage, is in [docs/workflow.md](docs/workflow.md) (Chinese).

## Using it with an agent

The repository comes with an `AGENTS.md` and a skill in `.claude/skills/mmd-video`. Open the folder in Claude Code and say:

```text
Use mmd-video to make a video. The Unreal project is at <path>, the model, motion, camera and music are at <path>.
```

Other agents can read `AGENTS.md`, which points to the same instructions.

The agent stops a few times to show you the result, and ends when the render queue is ready. It does not start the final render by itself.

## Steps

`ue_run.py <project.toml> <step>` in the editor, or `ue_headless.py <project.toml> <step>` in the background:

| Step | What it does | Writes |
|---|---|---|
| `check` | Checks the config, the PMX materials and the material plan | No |
| `character` | Checks the imported character: bones, material slots, morphs, animation length | No |
| `materials` | Ramps, master materials, instances, outlines | Yes |
| `camera` | VMD camera, camera cuts, audio, animation track | Yes |
| `lighting` | Character lights, lighting channels, changes per shot | Yes |
| `focus` | Focus for every frame | Yes |
| `post` | Post process volume, rim light, mask, contact shadow | Yes |
| `shots` | Shows and hides characters and sets per shot | Yes |
| `particles` | Niagara particles: shed from hair and skirts, glints on an object, a burst that scatters and fades | Yes |
| `cuts` | Before high frame rate output, fixes keys that would leave one blurred picture at each cut | Yes |
| `record` | Plays every frame and records the bones (background only) | Cache only |
| `bake` | Writes the recording to an animation and switches to it | Yes |
| `physics` | Shows or switches between baked and live physics | When switching |
| `stills` | Plays the song and saves check pictures (background only) | Pictures only |
| `preflight` | Checks everything before rendering | No |
| `render` | Fills the render queue | Queue |
| `go` | Preflight, queue, then checks the queue | Queue |

`shots`, `bake` and `physics` only save the sequence and the level with `--save`. The animation made by `bake` is always saved.
`cuts` only changes how keys interpolate, and saves the sequence only with `--save`.
`particles` only saves the sequence with `--save`; the particle assets are always saved. Building them needs the engine's NiagaraToolsets plugin. Background runs load it for you. Rendering does not need it.
No step starts the final render.

## Offline tools

| Tool | What it does |
|---|---|
| `tools/check_project.py` | Checks the config, prints the material plan, warns about suspicious camera cuts |
| `tools/check_fbx.py` | Checks a character FBX before import |
| `tools/ue_headless.py` | Runs steps in Unreal in the background, several at once if they only read |
| `tools/check_takes.py` | Finds jumps and strands passing through the arms, compares recordings |
| `tools/plan_key_light.py` | Picks a key light direction for each shot from the face and the camera |
| `tools/contact_sheet.py` | Puts the check pictures on one page and marks dark faces |
| `tools/watch_render.py` | Watches a render: progress and time left, and stops with a message on a stall, a broken picture or a full disk |
| `tools/finish_frames.py` | Looks for missing or broken frames and prints the ffmpeg command; can put captions in front of and behind the character |
| `tools/check_video.py` | Compares the finished video with the rendered pictures: shifted or repeated pictures, black frames, sound out of sync |
| `tools/classify_ue_log.py` | Sorts the shader messages in an Unreal log |
| `tools/ue_mcp_scan.py` | Asks the editor about its features through Unreal's MCP server (read only) |

## Config

| Layer | Where | Contents |
|---|---|---|
| Core | `mmdkit/` | Reads files, does the maths, talks to Unreal |
| Style | `styles/*.toml` | Ramps, material models, sorting rules, lights, post effects, render settings |
| Project | `projects/<song>/project.toml` | Paths, Unreal assets, bone names, frame rate, chosen styles, fixes for this model |

More documents, all in Chinese:

- [Workflow](docs/workflow.md)
- [What to fill in for a new song, model or style](docs/new_project_checklist.md)
- [Character import](docs/character_import.md)
- [Architecture](docs/architecture.md)
- [Extensions for Unreal 5.8](docs/ue58_extensions.md)
- [Unreal 5.8 feature list](docs/ue58_features.md)
- [Checklist for testing in Unreal](docs/ue_validation_checklist.md)

## Known issues

- Whole-number frame rates only, no 23.976 or 29.97
- To record and bake, the motion has to be sampled at the same rate as `timing.fps`
- Check pictures come from a scene capture and differ slightly from the final render
- Without a VMD camera, list the cut frames in `camera.cuts`. Automatic detection misses cuts where the camera barely moves
- In a VMD camera, only keys one frame apart count as a cut. Cuts spread over 2–3 frames and cameras baked on every frame only give a warning; fix the camera file yourself
- The agent skill has not been used for a whole video yet

## Tests

```bash
python tests/run_tests.py
```

These run without Unreal. The code in `mmdkit/ue/` has to be checked in the editor with the [checklist](docs/ue_validation_checklist.md).

## Related projects

- [Miyura](https://github.com/amamegurine/Miyura): physics for hair and skirts, with an Unreal plugin. This is the plugin the record and bake steps were tested with. [Compare with and without it](https://utautai.org/miyura/)
- [mmd-kinematics](https://github.com/amamegurine/mmd-kinematics): works out MMD bone poses from PMX and VMD files in plain Python, IK included, without opening Blender or Unreal. MMDKit does not depend on it
- [utautai.org](https://utautai.org/): the author's site, with videos made with MMDKit

## License

[MIT](LICENSE), for the code and documents in this repository.

Models, motions, cameras and music belong to their authors. Read their terms before you use them, credit them when you publish, and do not commit the files to this repository.
