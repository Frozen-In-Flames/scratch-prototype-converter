# scratch-prototype-converter

Convert a Scratch 3.0 project (`.sb3`) into production code templates:
C++17 with raylib that compiles and runs, and Unity C# MonoBehaviour
templates ready to finish in the editor.

## Thesis

Rapid prototyping in Scratch, where design iteration is fast and visual,
then converting the proven prototype into production templates, with Unity
as the named target. The C++ converter is the proof that block prototypes
convert to native code. The Unity emitter carries the same parsed project
into the engine where production finishing happens. Design is proven where
iteration is cheapest; structure is carried over instead of rewritten by
hand.

## Problem statement

Block environments are excellent prototyping surfaces and poor production
surfaces. A design proven in Scratch normally faces a manual rewrite to
reach a native runtime or a game engine, and the rewrite discards the
proven structure: sprite organization, script decomposition, broadcast
wiring, clone behavior, and custom block boundaries all have to be
rediscovered by reading blocks. The cost is not typing. The cost is
re-deriving decisions that were already made and tested in the prototype.

## Root-cause analysis

The lock-in is structural, not technical. A `.sb3` file is a zip archive
containing `project.json`, which describes every target, block, variable,
list, broadcast, costume, and sound in a documented format. The prototype
is already a complete, machine-readable program. What is missing is a
compiler: a parser for that description, a mapping from block semantics to
native semantics, and emitters for production targets. Without the
compiler, the only exit from the prototyping surface is manual translation,
so prototypes either stay prototypes or get rewritten with drift.

## Corrective implementation

One parser, two emitters, shared semantics:

- **Parser** (`scratch2cpp.py`): unzips the `.sb3`, parses `project.json`,
  and validates block linkage integrity. A corrupted project fails with a
  clear error and emits nothing; broken input never becomes broken code.
- **C++ emitter**: emits a self-contained C++17 program on raylib. Sprites
  become entities, green-flag scripts become coroutines on a scheduler,
  forever/repeat/wait map to the game loop through coroutine suspension,
  broadcasts become events, clones become entity copies, custom blocks
  become coroutine functions, pen drawing renders to a persistent layer.
  Stage coordinates (480x360, origin center, direction 90 = right) are
  transformed exactly. Scratch value semantics (number/string coercion,
  case-insensitive comparison, floored modulo) are implemented in the
  runtime header.
- **Unity emitter** (`unity_emitter.py`): emits one MonoBehaviour template
  per sprite, scripts as coroutines, broadcasts on a static event bus,
  clones via `Instantiate`, variables and lists as fields, costumes as a
  `SpriteRenderer` sprite array assigned in order. The template is the
  starting point for production finishing in the editor, not a finished
  game.
- **Honest reporting**: unsupported opcodes are emitted as explicit
  no-ops with a comment in the generated code and listed in
  `conversion-report.md` / `unity-conversion-report.md`. Nothing is
  silently dropped. Partial mappings (for example graphic effects other
  than ghost, sound effects, stage monitors) are named in the same report.

## Usage

```bash
# C++ target
python3 scratch2cpp.py project.sb3 -o converted
scripts/fetch-raylib.sh   # official raylib 5.5 release, for building
g++ -std=c++20 -O2 -Ithird_party/raylib-5.5_linux_amd64/include \
  converted/main.cpp -o converted/game \
  third_party/raylib-5.5_linux_amd64/lib/libraylib.a \
  -lGL -lm -lpthread -ldl -lrt -lX11
cd converted && ./game

# Unity target: copy the generated .cs files into a Unity project,
# assign costume sprites and clone prefabs in the editor.
python3 unity_emitter.py project.sb3 -o unity-templates
```

The converter itself is Python standard library only. raylib is needed
only to compile and run the emitted C++.

Headless proof mode in the emitted program:

```bash
./game --frames 300 --screenshot frame.png --state-log state.json
```

Fixed-timestep simulation with a virtual clock, so proof runs are
deterministic and sprite/variable state is machine-checkable.

## Supported blocks

Motion, looks, sound, events, control, sensing, operators, data
(variables and lists), pen, and custom blocks (procedures with arguments).
Over 100 opcodes map to native code across the two emitters. The bundled
sample exercises 33 opcodes with zero unsupported. Extension blocks beyond
pen (music, text-to-speech, translate, video sensing, hardware) are
reported as unsupported rather than approximated.

## Verification

Sample project `examples/frozen-beat.sb3` (Hero and Orb sprites, pen
trail, glide patrol, broadcast pulse, clone, custom block, variables,
list, sensing), built reproducibly by `examples/make_sample.py`:

- Conversion: 7 scripts, 1 custom block, 0 unsupported opcodes.
- Compile: g++ 13.3, C++20, raylib 5.5, clean.
- Run: headless fixed-timestep, 300 frames. Hero moved from x=-160,
  score rose from 0 to 44 on contact, one Orb clone alive and moving,
  pen trail rendered. Frame captures and state logs in `proof/`.
- Unity templates: generated for the same project and compile-checked
  with the .NET 8 SDK against a minimal UnityEngine API stub
  (`proof/unity-check/`): 0 warnings, 0 errors. The stub proves the
  generated C# compiles against the API surface it uses. It is not Unity;
  editor import remains the final check, stated plainly.
- Tests: 17 tests covering parser, per-category codegen, unsupported
  opcode reporting, Unity generation, a corrupted-project negative
  control, and end-to-end convert-compile-run.

Proof video: `proof/proof-video.mp4` shows conversion, compilation, the
C++ build running, and Unity template generation, with honest captions.
Live demo page: https://frozen-in-flames.github.io/scratch-prototype-converter/

## Honest limits

- Touching detection is axis-aligned bounding box, not pixel-perfect mask
  collision. Touching-color blocks are unsupported and reported.
- Graphic effects other than ghost, sound effects, and stage monitors are
  partial mappings, named in the conversion report.
- SVG costumes are rasterized at conversion time when a rasterizer is
  available (ffmpeg, rsvg-convert, or inkscape); otherwise a placeholder
  is written and reported.
- Scratch sound assets in ADPCM WAV may not decode in raylib; the asset is
  extracted and the failure is visible at load, not hidden.
- The Unity output is a template. Costume sprite assignment, clone prefab
  wiring, colliders for touching, and art finishing happen in the editor.
- Warp-mode custom blocks run without frame yields in C++; in Unity they
  run as ordinary coroutines.

## Why this exists

Prototyping speed and production quality are usually traded against each
other. This tool removes the trade at the structure level: iterate in
Scratch until the design is proven, then convert. The C++ target proves
the prototype is real native code. The Unity target is where the proven
design becomes a production game.

By Aries Drake Hilton (Frozen In Flames). Apache-2.0.
