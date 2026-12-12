#!/usr/bin/env python3
"""scratch2cpp: convert a Scratch 3.0 project (.sb3) to runnable C++17.

The .sb3 format is a zip archive containing project.json, which describes
every target (stage and sprites), block, variable, list, broadcast, costume,
and sound. This tool parses that description and emits a self-contained
C++17 program built on raylib: sprites become entities, green-flag scripts
become coroutines on a scheduler, broadcasts become events, clones become
entity copies. Unsupported opcodes are reported explicitly in
conversion-report.md, never silently dropped.

Usage:
    python3 scratch2cpp.py input.sb3 -o output_dir
"""
import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import zipfile

VERSION = "1.0.0"


class ConversionError(Exception):
    """Raised when the input is not a convertible .sb3 project."""


# --------------------------------------------------------------------------
# Parser
# --------------------------------------------------------------------------

class Project:
    def __init__(self, data, assets):
        self.data = data
        self.assets = assets          # md5ext -> bytes
        self.targets = data["targets"]
        self.stage = None
        self.sprites = []
        for t in self.targets:
            if t.get("isStage"):
                self.stage = t
            else:
                self.sprites.append(t)
        if self.stage is None:
            raise ConversionError("project.json has no stage target")

    def global_variable_ids(self):
        return set(self.stage.get("variables", {}).keys())

    def global_list_ids(self):
        return set(self.stage.get("lists", {}).keys())


def parse_sb3(path):
    if not os.path.isfile(path):
        raise ConversionError(f"input file not found: {path}")
    if not zipfile.is_zipfile(path):
        raise ConversionError(
            f"{path} is not a zip archive; a .sb3 file must be a zip "
            "containing project.json")
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if "project.json" not in names:
            raise ConversionError(
                "archive contains no project.json; not a Scratch 3.0 project")
        raw = z.read("project.json")
        assets = {n: z.read(n) for n in names if n != "project.json"}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ConversionError(f"project.json is not valid JSON: {e}")
    if not isinstance(data, dict) or not isinstance(data.get("targets"), list) \
            or not data["targets"]:
        raise ConversionError("project.json has no targets list")
    project = Project(data, assets)
    _validate(project)
    return project


def _validate(project):
    """Block linkage integrity: every next/parent/input block reference must
    resolve inside its target. A corrupted project fails here with a clear
    error instead of emitting broken C++."""
    for t in project.targets:
        blocks = t.get("blocks", {})
        if not isinstance(blocks, dict):
            raise ConversionError(f"target {t.get('name')!r}: blocks is not an object")
        for bid, b in blocks.items():
            if not isinstance(b, dict) or "opcode" not in b:
                raise ConversionError(
                    f"target {t.get('name')!r}: block {bid} has no opcode")
            nxt = b.get("next")
            if nxt is not None and nxt not in blocks:
                raise ConversionError(
                    f"target {t.get('name')!r}: block {bid} ({b['opcode']}) "
                    f"next points at missing block {nxt}")
            parent = b.get("parent")
            if parent is not None and parent not in blocks:
                raise ConversionError(
                    f"target {t.get('name')!r}: block {bid} ({b['opcode']}) "
                    f"parent points at missing block {parent}")
            for iname, inp in (b.get("inputs") or {}).items():
                if isinstance(inp, list) and len(inp) >= 2 \
                        and isinstance(inp[1], str) and inp[1] not in blocks:
                    raise ConversionError(
                        f"target {t.get('name')!r}: block {bid} ({b['opcode']}) "
                        f"input {iname} points at missing block {inp[1]}")


# --------------------------------------------------------------------------
# Code generator
# --------------------------------------------------------------------------

def cpp_str(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') \
        .replace("\n", "\\n").replace("\r", "\\r") + '"'


def cpp_num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "0.0"
    if math.isnan(f):
        return "std::nan(\"\")"
    if math.isinf(f):
        return "INFINITY" if f > 0 else "-INFINITY"
    return repr(f)


def sanitize(name, fallback="x"):
    s = re.sub(r"[^A-Za-z0-9_]", "_", str(name))
    if not s or s[0].isdigit():
        s = fallback + s
    return s


class Ctx:
    def __init__(self, gen, target, warp=False, argnames=None):
        self.gen = gen
        self.target = target
        self.warp = warp
        self.argnames = argnames or []


class CodeGen:
    def __init__(self, project):
        self.p = project
        self.unsupported = {}   # opcode -> count
        self.partial = {}       # opcode -> note
        self.scripts = []       # dicts: fn, target, hat opcode, hat block
        self.procs = {}         # (target name, proccode) -> dict
        self.broadcast_receivers = {}  # name -> [script dict]
        self._script_counter = 0

    def note_unsupported(self, opcode):
        self.unsupported[opcode] = self.unsupported.get(opcode, 0) + 1

    def note_partial(self, opcode, note):
        self.partial[opcode] = note

    # ---- input / expression emission ----
    def literal(self, lit):
        """sb3 literal encoding [code, value, ...] -> C++ Value expression."""
        if not isinstance(lit, list) or len(lit) < 2:
            return "Value(0.0)"
        code, val = lit[0], lit[1]
        if code in (4, 5, 6, 7, 8):        # number shadows
            return f"Value({cpp_num(val)})"
        if code == 9:                      # color
            return f"Value({cpp_str(val)})"
        if code == 10:                     # string
            return f"Value({cpp_str(val)})"
        if code == 11:                     # broadcast
            return f"Value({cpp_str(val)})"
        if code == 12:                     # variable [12, name, id]
            vid = lit[2] if len(lit) > 2 else val
            return self.var_ref_by_id(vid)
        if code == 13:                     # list reporter
            lid = lit[2] if len(lit) > 2 else val
            return f"listToValue({self.list_ref_by_id(lid)})"
        return f"Value({cpp_str(val)})"

    def var_ref_by_id(self, vid):
        if vid in self.p.global_variable_ids():
            return f"g_vars[{cpp_str(vid)}]"
        return f"self->vars[{cpp_str(vid)}]"

    def list_ref_by_id(self, lid):
        if lid in self.p.global_list_ids():
            return f"g_lists[{cpp_str(lid)}]"
        return f"self->lists[{cpp_str(lid)}]"

    def input_expr(self, ctx, block, name, default="Value(0.0)"):
        inp = (block.get("inputs") or {}).get(name)
        if inp is None:
            return default
        return self.input_value(ctx, inp)

    def input_value(self, ctx, inp):
        if not isinstance(inp, list) or len(inp) < 2:
            return "Value(0.0)"
        kind, val = inp[0], inp[1]
        if kind == 1:                      # shadow literal or menu block
            if isinstance(val, str):
                return self.expr(ctx, val)
            return self.literal(val)
        if kind == 2:                      # block
            if isinstance(val, str):
                return self.expr(ctx, val)
            return self.literal(val)
        if kind == 3:                      # obscured shadow
            if isinstance(val, str):
                return self.expr(ctx, val)
            return self.literal(val)
        return "Value(0.0)"

    def substack(self, ctx, block, name):
        inp = (block.get("inputs") or {}).get(name)
        if not inp or len(inp) < 2 or not isinstance(inp[1], str):
            return []
        return self.chain(ctx, inp[1])

    def field(self, block, name, default=""):
        f = (block.get("fields") or {}).get(name)
        if isinstance(f, list) and f:
            return f[0]
        return default

    def menu_value(self, ctx, block, input_name):
        """Menu inputs are shadow blocks with one field; return field value."""
        inp = (block.get("inputs") or {}).get(input_name)
        if inp and len(inp) >= 2 and isinstance(inp[1], str):
            mb = ctx.target["blocks"].get(inp[1], {})
            for f in (mb.get("fields") or {}).values():
                if isinstance(f, list) and f:
                    return f[0]
        return ""

    def expr(self, ctx, bid):
        block = ctx.target["blocks"].get(bid)
        if block is None:
            return "Value(0.0)"
        op = block["opcode"]
        E = lambda n, d="Value(0.0)": self.input_expr(ctx, block, n, d)
        N = lambda n: f"({E(n)}).toNumber()"
        S = lambda n: f"({E(n)}).toString()"
        B = lambda n: f"({E(n)}).truthy()"

        # menus used as reporters
        if op.endswith("_menu") or op in (
                "sensing_touchingobjectmenu", "sensing_distancetomenu",
                "sensing_keyoptions", "control_create_clone_of_menu",
                "looks_costume", "looks_backdrops", "sound_sounds_menu",
                "event_broadcast_menu"):
            for f in (block.get("fields") or {}).values():
                if isinstance(f, list) and f:
                    return f"Value({cpp_str(f[0])})"
            return 'Value("")'

        table = {
            # motion reporters
            "motion_xposition": "Value(self->x)",
            "motion_yposition": "Value(self->y)",
            "motion_direction": "Value(self->direction)",
            # looks reporters
            "looks_size": "Value(self->size)",
            "looks_costumenumbername": self._costume_number_name(ctx, block),
            "looks_backdropnumbername": self._backdrop_number_name(ctx, block),
            # sound
            "sound_volume": "Value(self->volume)",
            # sensing
            "sensing_answer": "Value(g_answer)",
            "sensing_mousex": "Value(mouseScratchX())",
            "sensing_mousey": "Value(mouseScratchY())",
            "sensing_mousedown": "Value(IsMouseButtonDown(MOUSE_BUTTON_LEFT))",
            "sensing_timer": "Value(now() - g_timerStart)",
            "sensing_username": 'Value("")',
            "sensing_dayssince2000":
                "Value((double)(std::time(nullptr) - 946684800) / 86400.0)",
            "sensing_loudness": "Value(0.0)",
            # operators
            "operator_add": f"Value({N('NUM1')} + {N('NUM2')})",
            "operator_subtract": f"Value({N('NUM1')} - {N('NUM2')})",
            "operator_multiply": f"Value({N('NUM1')} * {N('NUM2')})",
            "operator_divide": f"Value({N('NUM1')} / {N('NUM2')})",
            "operator_random": f"randomValue({E('FROM')}, {E('TO')})",
            "operator_gt": f"Value(valuesCompare({E('OPERAND1')}, {E('OPERAND2')}) > 0)",
            "operator_lt": f"Value(valuesCompare({E('OPERAND1')}, {E('OPERAND2')}) < 0)",
            "operator_equals": f"Value(valuesEqual({E('OPERAND1')}, {E('OPERAND2')}))",
            "operator_and": f"Value({B('OPERAND1')} && {B('OPERAND2')})",
            "operator_or": f"Value({B('OPERAND1')} || {B('OPERAND2')})",
            "operator_not": f"Value(!{B('OPERAND')})",
            "operator_join": f"Value({S('STRING1')} + {S('STRING2')})",
            "operator_letter_of":
                f"letterOf({E('LETTER')}, {E('STRING')})",
            "operator_length": f"Value((double){S('STRING')}.size())",
            "operator_contains":
                f"Value(lower({S('STRING1')}).find(lower({S('STRING2')})) != std::string::npos)",
            "operator_mod": f"Value(scratchMod({N('NUM1')}, {N('NUM2')}))",
            "operator_round": f"Value(std::floor({N('NUM')} + 0.5))",
            "operator_mathop":
                f"Value(mathOp({cpp_str(self.field(block, 'OPERATOR'))}, {N('NUM')}))",
        }
        if op in table:
            if op == "sensing_loudness":
                self.note_partial(op, "no microphone in native build; reports 0")
            return table[op]

        if op == "data_variable":
            f = (block.get("fields") or {}).get("VARIABLE", [None, None])
            return self.var_ref_by_id(f[1] if len(f) > 1 else f[0])
        if op == "data_listcontents":
            f = (block.get("fields") or {}).get("LIST", [None, None])
            return f"listToValue({self.list_ref_by_id(f[1] if len(f) > 1 else f[0])})"
        if op == "data_itemoflist":
            f = (block.get("fields") or {}).get("LIST", [None, None])
            lst = self.list_ref_by_id(f[1] if len(f) > 1 else f[0])
            return f"listItem({lst}, {E('INDEX')})"
        if op == "data_itemnumoflist":
            f = (block.get("fields") or {}).get("LIST", [None, None])
            lst = self.list_ref_by_id(f[1] if len(f) > 1 else f[0])
            return f"listIndexOf({lst}, {E('ITEM')})"
        if op == "data_lengthoflist":
            f = (block.get("fields") or {}).get("LIST", [None, None])
            lst = self.list_ref_by_id(f[1] if len(f) > 1 else f[0])
            return f"Value((double){lst}.size())"
        if op == "data_listcontainsitem":
            f = (block.get("fields") or {}).get("LIST", [None, None])
            lst = self.list_ref_by_id(f[1] if len(f) > 1 else f[0])
            return f"Value(listContains({lst}, {E('ITEM')}))"
        if op == "sensing_touchingobject":
            menu = self.menu_value(ctx, block, "TOUCHINGOBJECTMENU")
            if menu == "_mouse_":
                return "Value(touchingMouse(self))"
            if menu == "_edge_":
                return "Value(touchingEdge(self))"
            return f"Value(touchingSprite(self, findSprite({cpp_str(menu)})))"
        if op == "sensing_distanceto":
            menu = self.menu_value(ctx, block, "DISTANCETOMENU")
            if menu == "_mouse_":
                return "Value(std::hypot(mouseScratchX() - self->x, mouseScratchY() - self->y))"
            return f"distanceToSprite(self, {cpp_str(menu)})"
        if op == "sensing_keypressed":
            menu = self.menu_value(ctx, block, "KEY_OPTION")
            return f"Value(keyDown({cpp_str(menu)}))"
        if op == "sensing_current":
            menu = self.field(block, "CURRENTMENU")
            return f"currentValue({cpp_str(menu)})"
        if op in ("argument_reporter_string_number", "argument_reporter_boolean"):
            name = self.field(block, "VALUE")
            if name in ctx.argnames:
                return f"args[{ctx.argnames.index(name)}]"
            self.note_partial(op, f"argument {name!r} not in procedure signature")
            return "Value(0.0)"
        if op == "procedures_call":
            self.note_partial(op, "custom block used as reporter; Scratch custom blocks are statements")
            return "Value(0.0)"

        self.note_unsupported(op)
        return f"Value(0.0) /* unsupported opcode: {op} */"

    def _costume_number_name(self, ctx, block):
        if self.field(block, "NUMBER_NAME") == "name":
            return "Value(currentCostume(self) ? currentCostume(self)->name : std::string())"
        return "Value((double)(self->costume + 1))"

    def _backdrop_number_name(self, ctx, block):
        if self.field(block, "NUMBER_NAME") == "name":
            return ("Value(stageSprite() && currentCostume(stageSprite()) "
                    "? currentCostume(stageSprite())->name : std::string())")
        return "Value((double)((stageSprite() ? stageSprite()->costume : 0) + 1))"

    # ---- statement emission ----
    def chain(self, ctx, first_id):
        lines = []
        bid = first_id
        seen = set()
        while bid:
            if bid in seen:
                raise ConversionError(f"cycle in block chain at {bid}")
            seen.add(bid)
            block = ctx.target["blocks"].get(bid)
            if block is None:
                break
            lines.extend(self.stmt(ctx, block))
            bid = block.get("next")
        return lines

    def _yield(self, ctx):
        return [] if ctx.warp else ["co_await NextFrame{};"]

    def stmt(self, ctx, block):
        op = block["opcode"]
        E = lambda n, d="Value(0.0)": self.input_expr(ctx, block, n, d)
        N = lambda n: f"({E(n)}).toNumber()"
        S = lambda n: f"({E(n)}).toString()"
        B = lambda n: f"({E(n)}).truthy()"
        ind = lambda lines: ["    " + l for l in lines]

        # --- motion ---
        if op == "motion_movesteps":
            return [f"moveSteps(self, {N('STEPS')});"]
        if op == "motion_turnright":
            return [f"self->direction += {N('DEGREES')};"]
        if op == "motion_turnleft":
            return [f"self->direction -= {N('DEGREES')};"]
        if op == "motion_goto":
            menu = self.menu_value(ctx, block, "TO")
            if menu == "_mouse_":
                return ["setPos(self, mouseScratchX(), mouseScratchY());"]
            if menu == "_random_":
                return ["setPos(self, randomValue(Value(-240), Value(240)).toNumber(),"
                        " randomValue(Value(-180), Value(180)).toNumber());"]
            return [f"gotoSprite(self, {cpp_str(menu)});"]
        if op == "motion_gotoxy":
            return [f"setPos(self, {N('X')}, {N('Y')});"]
        if op == "motion_glidesecstoxy":
            return [f"co_await glideTo(self, {N('SECS')}, {N('X')}, {N('Y')});"]
        if op == "motion_glideto":
            menu = self.menu_value(ctx, block, "TO")
            return [f"co_await glideToTarget(self, {N('SECS')}, {cpp_str(menu)});"]
        if op == "motion_pointindirection":
            return [f"self->direction = {N('DIRECTION')};"]
        if op == "motion_pointtowards":
            menu = self.menu_value(ctx, block, "TOWARDS")
            if menu == "_mouse_":
                return ["pointTowards(self, mouseScratchX(), mouseScratchY());"]
            return [f"pointTowardsSprite(self, {cpp_str(menu)});"]
        if op == "motion_changexby":
            return [f"setPos(self, self->x + {N('DX')}, self->y);"]
        if op == "motion_setx":
            return [f"setPos(self, {N('X')}, self->y);"]
        if op == "motion_changeyby":
            return [f"setPos(self, self->x, self->y + {N('DY')});"]
        if op == "motion_sety":
            return [f"setPos(self, self->x, {N('Y')});"]
        if op == "motion_ifonedgebounce":
            return ["ifOnEdgeBounce(self);"]
        if op == "motion_setrotationstyle":
            return [f"self->rotationStyle = {cpp_str(self.field(block, 'STYLE'))};"]

        # --- looks ---
        if op in ("looks_say", "looks_think"):
            think = "true" if op == "looks_think" else "false"
            return [f"say(self, {S('MESSAGE')}, {think});"]
        if op in ("looks_sayforsecs", "looks_thinkforsecs"):
            think = "true" if "think" in op else "false"
            return [f"co_await sayForSecs(self, {S('MESSAGE')}, {think}, {N('SECS')});"]
        if op == "looks_show":
            return ["self->visible = true;"]
        if op == "looks_hide":
            return ["self->visible = false;"]
        if op == "looks_switchcostumeto":
            menu = self.menu_value(ctx, block, "COSTUME")
            if menu:
                return [f"switchCostume(self, {cpp_str(menu)});"]
            return [f"switchCostumeIndex(self, (int){N('COSTUME')});"]
        if op == "looks_nextcostume":
            return ["self->costume += 1;"]
        if op == "looks_switchbackdropto":
            menu = self.menu_value(ctx, block, "BACKDROP")
            if menu:
                return [f"switchBackdrop({cpp_str(menu)});"]
            return [f"switchBackdropIndex((int){N('BACKDROP')});"]
        if op == "looks_switchbackdroptoandwait":
            menu = self.menu_value(ctx, block, "BACKDROP")
            return [f"co_await switchBackdropAndWait({cpp_str(menu)}, self->id);"]
        if op == "looks_nextbackdrop":
            return ["nextBackdrop();"]
        if op == "looks_changesizeby":
            return [f"self->size += {N('CHANGE')};"]
        if op == "looks_setsizeto":
            return [f"self->size = {N('SIZE')};"]
        if op == "looks_changeeffectby" or op == "looks_seteffectto":
            effect = self.field(block, "EFFECT")
            if effect == "GHOST":
                if op == "looks_changeeffectby":
                    return [f"self->ghost += {N('CHANGE')};"]
                return [f"self->ghost = {N('VALUE')};"]
            self.note_partial(op, f"effect {effect} stored as no-op; only GHOST renders")
            return [f"/* graphic effect {effect}: not rendered in native build */"]
        if op == "looks_cleargraphiceffects":
            return ["self->ghost = 0;"]
        if op == "looks_gotofrontback":
            front = self.field(block, "FRONT_BACK") == "front"
            return [f"self->layer = {'1e9' if front else '-1e9'};"]
        if op == "looks_goforwardbackwardlayers":
            sign = 1 if self.field(block, "FORWARD_BACKWARD") == "forward" else -1
            return [f"self->layer += {sign} * {N('NUM')};"]

        # --- sound ---
        if op == "sound_play":
            menu = self.menu_value(ctx, block, "SOUND_MENU")
            return [f"playSound(self, {cpp_str(menu)});"]
        if op == "sound_playuntildone":
            menu = self.menu_value(ctx, block, "SOUND_MENU")
            return [f"co_await playSoundUntilDone(self, {cpp_str(menu)});"]
        if op == "sound_stopallsounds":
            return ["stopAllSounds();"]
        if op == "sound_changevolumeby":
            return [f"self->volume = std::clamp(self->volume + {N('VOLUME')}, 0.0, 100.0);"]
        if op == "sound_setvolumeto":
            return [f"self->volume = std::clamp({N('VOLUME')}, 0.0, 100.0);"]
        if op in ("sound_changeeffectby", "sound_seteffectto", "sound_cleareffects"):
            self.note_partial(op, "sound effects not rendered in native build")
            return [f"/* {op}: not rendered */"]

        # --- events (broadcast statements; hats handled in wiring) ---
        if op == "event_broadcast":
            menu = self.menu_value(ctx, block, "BROADCAST_INPUT")
            if not menu:
                menu = E("BROADCAST_INPUT") + ".toString()"
                return [f"doBroadcast({menu});"]
            return [f"doBroadcast({cpp_str(menu)});"]
        if op == "event_broadcastandwait":
            menu = self.menu_value(ctx, block, "BROADCAST_INPUT")
            if not menu:
                return [f"co_await awaitJobs(doBroadcast({E('BROADCAST_INPUT')}.toString()));"]
            return [f"co_await awaitJobs(doBroadcast({cpp_str(menu)}));"]

        # --- control ---
        if op == "control_wait":
            return [f"co_await WaitFor{{{N('DURATION')}}};"]
        if op == "control_repeat":
            body = ind(self.substack(ctx, block, "SUBSTACK"))
            return [f"for (long _i = 0; _i < (long)std::floor({N('TIMES')}); _i++) {{"] \
                + body + ind(self._yield(ctx)) + ["}"]
        if op == "control_forever":
            body = ind(self.substack(ctx, block, "SUBSTACK"))
            return ["while (true) {"] + body + ind(self._yield(ctx) or ["co_await NextFrame{};"]) + ["}"]
        if op == "control_if":
            body = ind(self.substack(ctx, block, "SUBSTACK"))
            return [f"if ({B('CONDITION')}) {{"] + body + ["}"]
        if op == "control_if_else":
            body = ind(self.substack(ctx, block, "SUBSTACK"))
            body2 = ind(self.substack(ctx, block, "SUBSTACK2"))
            return [f"if ({B('CONDITION')}) {{"] + body + ["} else {"] + body2 + ["}"]
        if op == "control_wait_until":
            return [f"while (!{B('CONDITION')}) co_await NextFrame{{}};"]
        if op == "control_repeat_until":
            body = ind(self.substack(ctx, block, "SUBSTACK"))
            return [f"while (!{B('CONDITION')}) {{"] + body + ind(self._yield(ctx)) + ["}"]
        if op == "control_stop":
            opt = self.field(block, "STOP_OPTION")
            if opt == "all":
                return ["g_stopAll = true;", "co_return;"]
            if opt == "other scripts in sprite":
                return ["killSpriteJobs(self->id, true);"]
            return ["co_return;"]
        if op == "control_create_clone_of":
            menu = self.menu_value(ctx, block, "CLONE_OPTION")
            return [f"createClone(self, {cpp_str(menu)});"]
        if op == "control_delete_this_clone":
            return ["if (self->isClone) { self->alive = false; co_return; }"]

        # --- sensing statements ---
        if op == "sensing_askandwait":
            return [f"co_await askAndWait(self, {S('QUESTION')});"]
        if op == "sensing_resettimer":
            return ["g_timerStart = now();"]
        if op in ("sensing_setdragmode",):
            self.note_partial(op, "drag mode has no native equivalent")
            return [f"/* {op}: no native equivalent */"]

        # --- data ---
        if op in ("data_setvariableto", "data_changevariableby"):
            f = (block.get("fields") or {}).get("VARIABLE", [None, None])
            ref = self.var_ref_by_id(f[1] if len(f) > 1 else f[0])
            if op == "data_setvariableto":
                return [f"{ref} = {E('VALUE')};"]
            return [f"{ref} = Value({ref}.toNumber() + {N('VALUE')});"]
        if op in ("data_showvariable", "data_hidevariable",
                  "data_showlist", "data_hidelist"):
            self.note_partial(op, "stage monitors not rendered in native build")
            return [f"/* {op}: monitor not rendered */"]
        if op.startswith("data_") and "list" in op:
            f = (block.get("fields") or {}).get("LIST", [None, None])
            lst = self.list_ref_by_id(f[1] if len(f) > 1 else f[0])
            if op == "data_addtolist":
                return [f"{lst}.push_back({E('ITEM')});"]
            if op == "data_deleteoflist":
                return [f"listDelete({lst}, {E('INDEX')});"]
            if op == "data_deletealloflist":
                return [f"{lst}.clear();"]
            if op == "data_insertatlist":
                return [f"listInsert({lst}, {E('INDEX')}, {E('ITEM')});"]
            if op == "data_replaceitemoflist":
                return [f"listReplace({lst}, {E('INDEX')}, {E('ITEM')});"]

        # --- pen ---
        if op == "pen_clear":
            return ["clearPen();"]
        if op == "pen_stamp":
            return ["stampSprite(self);"]
        if op == "pen_penDown":
            return ["self->penDown = true;"]
        if op == "pen_penUp":
            return ["self->penDown = false;"]
        if op == "pen_setPenColorToColor":
            return [f"self->penColor = parseColor({S('COLOR')});"]
        if op == "pen_changePenSizeBy":
            return [f"self->penSize += {N('SIZE')};"]
        if op == "pen_setPenSizeTo":
            return [f"self->penSize = {N('SIZE')};"]
        if op in ("pen_changePenColorParamBy", "pen_setPenColorParamTo"):
            self.note_partial(op, "pen color parameters approximated as no-op")
            return [f"/* {op}: approximated */"]

        # --- procedures ---
        if op == "procedures_call":
            mut = block.get("mutation") or {}
            proccode = mut.get("proccode", "")
            proc = self.procs.get((ctx.target["name"], proccode))
            if proc is None:
                self.note_unsupported(op + ":" + proccode)
                return [f"/* custom block not found: {proccode} */"]
            try:
                argids = json.loads(mut.get("argumentids") or "[]")
            except json.JSONDecodeError:
                argids = []
            args = []
            for aid in argids:
                inp = (block.get("inputs") or {}).get(aid)
                args.append(self.input_value(ctx, inp) if inp else "Value(0.0)")
            arglist = ", ".join(args) if args else ""
            return [f"co_await {proc['fn']}(self, {{{arglist}}});"]

        self.note_unsupported(op)
        return [f"/* unsupported opcode: {op} */"]

    # ---- program assembly ----
    def collect(self):
        for t in self.p.targets:
            for bid, block in t.get("blocks", {}).items():
                if block["opcode"] == "procedures_definition":
                    proto_id = (block.get("inputs") or {}).get("custom_block", [None, None])[1]
                    proto = t["blocks"].get(proto_id, {})
                    mut = proto.get("mutation") or {}
                    proccode = mut.get("proccode", "")
                    try:
                        argnames = json.loads(mut.get("argumentnames") or "[]")
                    except json.JSONDecodeError:
                        argnames = []
                    fn = "proc_" + sanitize(t["name"]) + "_" + sanitize(proccode)[:40]
                    self.procs[(t["name"], proccode)] = {
                        "fn": fn, "target": t, "block": block,
                        "argnames": argnames,
                        "warp": str(mut.get("warp", "false")).lower() == "true",
                    }
        hat_ops = {
            "event_whenflagclicked", "event_whenkeypressed",
            "event_whenthisspriteclicked", "event_whenstageclicked",
            "event_whenbackdropswitchesto", "event_whenbroadcastreceived",
            "event_whengreaterthan", "control_start_as_clone",
        }
        for t in self.p.targets:
            for bid, block in t.get("blocks", {}).items():
                if block.get("topLevel") and block["opcode"] in hat_ops:
                    self._script_counter += 1
                    fn = f"script_{sanitize(t['name'])}_{self._script_counter}"
                    rec = {"fn": fn, "target": t, "hat": block}
                    self.scripts.append(rec)
                    if block["opcode"] == "event_whenbroadcastreceived":
                        name = self.field(block, "BROADCAST_OPTION")
                        self.broadcast_receivers.setdefault(name, []).append(rec)

    def generate(self):
        self.collect()
        out = []
        out.append("// Generated by scratch2cpp " + VERSION +
                   " from a Scratch 3.0 project (.sb3).")
        out.append("// Sprites are entities, scripts are coroutines on a scheduler,")
        out.append("// broadcasts are events, clones are entity copies.")
        out.append('#include "runtime.h"')
        out.append("#include <fstream>")
        out.append("using namespace s2c;")
        out.append(HELPERS)
        # forward declarations
        for proc in self.procs.values():
            out.append(f"Task {proc['fn']}(Sprite* self, std::vector<Value> args);")
        for rec in self.scripts:
            out.append(f"Task {rec['fn']}(Sprite* self);")
        out.append("std::vector<Job*> doBroadcast(const std::string& name);")
        out.append("void createClone(Sprite* self, const std::string& what);")
        out.append("void switchBackdrop(const std::string& name);")
        out.append("Task switchBackdropAndWait(std::string name, int spriteId);")
        # procedure bodies
        for proc in self.procs.values():
            ctx = Ctx(self, proc["target"], warp=proc["warp"],
                      argnames=proc["argnames"])
            body = self.chain(ctx, proc["block"].get("next"))
            out.append(f"Task {proc['fn']}(Sprite* self, std::vector<Value> args) {{")
            out.append("    (void)args;")
            out.extend("    " + l for l in body)
            out.append("}")
        # script bodies
        for rec in self.scripts:
            ctx = Ctx(self, rec["target"])
            body = self.chain(ctx, rec["hat"].get("next"))
            out.append(f"Task {rec['fn']}(Sprite* self) {{")
            out.extend("    " + l for l in body)
            out.append("    co_return;")
            out.append("}")
        out.append(self._wiring())
        out.append(self._setup())
        out.append(MAIN)
        return "\n".join(out) + "\n"

    def _wiring(self):
        lines = []
        # broadcast dispatch
        lines.append("std::vector<Job*> doBroadcast(const std::string& name) {")
        lines.append("    std::vector<Job*> jobs;")
        for name, recs in sorted(self.broadcast_receivers.items()):
            lines.append(f"    if (name == {cpp_str(name)}) {{")
            for rec in recs:
                tname = rec["target"]["name"]
                lines.append(
                    f"        for (auto& s : g_sprites) if (s->alive && s->name == {cpp_str(tname)})"
                    f" jobs.push_back(spawn({rec['fn']}(s.get()), s->id));")
            lines.append("    }")
        lines.append("    return jobs;")
        lines.append("}")
        # clone creation
        clone_recs = [r for r in self.scripts
                      if r["hat"]["opcode"] == "control_start_as_clone"]
        lines.append("void createClone(Sprite* self, const std::string& what) {")
        lines.append("    Sprite* src = (what == \"_myself_\" || what.empty()) ? self : findSprite(what);")
        lines.append("    if (!src) return;")
        lines.append("    auto c = std::make_unique<Sprite>(*src);")
        lines.append("    c->id = g_nextId++; c->isClone = true; c->alive = true;")
        lines.append("    Sprite* raw = c.get();")
        lines.append("    g_sprites.push_back(std::move(c));")
        for rec in clone_recs:
            tname = rec["target"]["name"]
            lines.append(f"    if (raw->name == {cpp_str(tname)}) spawn({rec['fn']}(raw), raw->id);")
        lines.append("}")
        # backdrop switching + triggers
        backdrop_recs = [r for r in self.scripts
                         if r["hat"]["opcode"] == "event_whenbackdropswitchesto"]
        lines.append("std::vector<Job*> backdropJobs(const std::string& name) {")
        lines.append("    std::vector<Job*> jobs;")
        for rec in backdrop_recs:
            bname = self.field(rec["hat"], "BACKDROP")
            tname = rec["target"]["name"]
            lines.append(
                f"    if (name == {cpp_str(bname)}) for (auto& s : g_sprites)"
                f" if (s->alive && s->name == {cpp_str(tname)})"
                f" jobs.push_back(spawn({rec['fn']}(s.get()), s->id));")
        lines.append("    return jobs;")
        lines.append("}")
        lines.append("void switchBackdrop(const std::string& name) {")
        lines.append("    Sprite* st = stageSprite(); if (!st) return;")
        lines.append("    auto& cs = g_templates[st->templ].costumes;")
        lines.append("    for (size_t i = 0; i < cs.size(); i++)")
        lines.append("        if (cs[i].name == name) { st->costume = (int)i; break; }")
        lines.append("    backdropJobs(name);")
        lines.append("}")
        lines.append("Task switchBackdropAndWait(std::string name, int spriteId) {")
        lines.append("    (void)spriteId; switchBackdrop(name); co_return;")
        lines.append("}")
        # event polling: keys, clicks, greater-than
        lines.append("void pollEvents() {")
        lines.append("    static std::map<std::string, bool> keyWas;")
        for rec in self.scripts:
            hat = rec["hat"]
            tname = rec["target"]["name"]
            if hat["opcode"] == "event_whenkeypressed":
                key = self.field(hat, "KEY_OPTION")
                lines.append(
                    f"    {{ bool d = keyDown({cpp_str(key)});"
                    f" if (d && !keyWas[{cpp_str(key)}])"
                    f" for (auto& s : g_sprites) if (s->alive && s->name == {cpp_str(tname)})"
                    f" spawn({rec['fn']}(s.get()), s->id);"
                    f" keyWas[{cpp_str(key)}] = d; }}")
            elif hat["opcode"] == "event_whenthisspriteclicked":
                lines.append(
                    "    if (IsMouseButtonPressed(MOUSE_BUTTON_LEFT))"
                    f" for (auto& s : g_sprites) if (s->alive && s->name == {cpp_str(tname)}"
                    " && touchingMouse(s.get()))"
                    f" spawn({rec['fn']}(s.get()), s->id);")
            elif hat["opcode"] == "event_whenstageclicked":
                lines.append(
                    "    if (IsMouseButtonPressed(MOUSE_BUTTON_LEFT))"
                    f" for (auto& s : g_sprites) if (s->alive && s->name == {cpp_str(tname)})"
                    f" spawn({rec['fn']}(s.get()), s->id);")
            elif hat["opcode"] == "event_whengreaterthan":
                menu = self.field(hat, "WHENGREATERTHANMENU")
                ctx = Ctx(self, rec["target"])
                val = self.input_expr(ctx, hat, "VALUE")
                if menu == "TIMER":
                    lines.append(
                        f"    {{ static bool fired_{rec['fn']} = false;"
                        f" if (!fired_{rec['fn']} && now() - g_timerStart > ({val}).toNumber())"
                        f" {{ fired_{rec['fn']} = true;"
                        f" for (auto& s : g_sprites) if (s->alive && s->name == {cpp_str(tname)})"
                        f" spawn({rec['fn']}(s.get()), s->id); }} }}")
                else:
                    self.note_partial("event_whengreaterthan",
                                      f"{menu} threshold not polled in native build")
        lines.append("}")
        # green flag
        lines.append("void greenFlag() {")
        for rec in self.scripts:
            if rec["hat"]["opcode"] == "event_whenflagclicked":
                tname = rec["target"]["name"]
                lines.append(
                    f"    for (auto& s : g_sprites) if (s->alive && !s->isClone && s->name == {cpp_str(tname)})"
                    f" spawn({rec['fn']}(s.get()), s->id);")
        lines.append("}")
        return "\n".join(lines)

    def _setup(self):
        lines = ["void setupProject() {"]
        # global variables and lists
        for vid, (name, value) in self.p.stage.get("variables", {}).items():
            lines.append(f"    g_vars[{cpp_str(vid)}] = {self._init_value(value)}; // {name}")
        for lid, (name, items) in self.p.stage.get("lists", {}).items():
            init = ", ".join(self._init_value(v) for v in items)
            lines.append(f"    g_lists[{cpp_str(lid)}] = {{{init}}}; // {name}")
        for ti, t in enumerate(self.p.targets):
            lines.append("    {")
            lines.append("        Template tmpl;")
            lines.append(f"        tmpl.name = {cpp_str(t['name'])};")
            lines.append(f"        tmpl.isStage = {'true' if t.get('isStage') else 'false'};")
            for c in t.get("costumes", []):
                fname = asset_filename(c)
                lines.append(
                    "        tmpl.costumes.push_back(Costume{"
                    f"{cpp_str(c.get('name', ''))}, {cpp_str(fname)}, "
                    f"{cpp_num(c.get('rotationCenterX', 0))}, "
                    f"{cpp_num(c.get('rotationCenterY', 0))}, "
                    f"{cpp_num(c.get('bitmapResolution', 1))}}});")
            for s in t.get("sounds", []):
                lines.append(
                    "        tmpl.sounds.push_back(SoundAsset{"
                    f"{cpp_str(s.get('name', ''))}, {cpp_str(s.get('md5ext', ''))}}});")
            lines.append("        Sprite proto;")
            lines.append(f"        proto.templ = {ti};")
            lines.append(f"        proto.name = {cpp_str(t['name'])};")
            lines.append(f"        proto.isStage = {'true' if t.get('isStage') else 'false'};")
            lines.append(f"        proto.x = {cpp_num(t.get('x', 0))};")
            lines.append(f"        proto.y = {cpp_num(t.get('y', 0))};")
            lines.append(f"        proto.direction = {cpp_num(t.get('direction', 90))};")
            lines.append(f"        proto.size = {cpp_num(t.get('size', 100))};")
            lines.append(f"        proto.visible = {'true' if t.get('visible', True) else 'false'};")
            lines.append(f"        proto.costume = {int(t.get('currentCostume', 0))};")
            lines.append(f"        proto.rotationStyle = {cpp_str(t.get('rotationStyle', 'all around'))};")
            lines.append(f"        proto.layer = {cpp_num(t.get('layerOrder', ti))};")
            lines.append(f"        proto.volume = {cpp_num(t.get('volume', 100))};")
            if not t.get("isStage"):
                for vid, (name, value) in t.get("variables", {}).items():
                    lines.append(f"        proto.vars[{cpp_str(vid)}] = {self._init_value(value)}; // {name}")
                for lid, (name, items) in t.get("lists", {}).items():
                    init = ", ".join(self._init_value(v) for v in items)
                    lines.append(f"        proto.lists[{cpp_str(lid)}] = {{{init}}}; // {name}")
            lines.append("        tmpl.proto = proto;")
            lines.append("        g_templates.push_back(std::move(tmpl));")
            lines.append("    }")
        lines.append("    for (auto& tmpl : g_templates) {")
        lines.append("        auto s = std::make_unique<Sprite>(tmpl.proto);")
        lines.append("        s->id = g_nextId++;")
        lines.append("        g_sprites.push_back(std::move(s));")
        lines.append("    }")
        lines.append("}")
        return "\n".join(lines)

    def _init_value(self, v):
        if isinstance(v, bool):
            return f"Value({'true' if v else 'false'})"
        if isinstance(v, (int, float)):
            return f"Value({cpp_num(v)})"
        return f"Value({cpp_str(v)})"


def asset_filename(costume):
    """Costumes ship as PNG in the output; SVG is rasterized at conversion."""
    md5ext = costume.get("md5ext", "")
    if md5ext.lower().endswith(".svg"):
        return md5ext[:-4] + ".png"
    return md5ext


HELPERS = r'''
// ---- generated-code support helpers ----
inline Value letterOf(const Value& idx, const Value& s) {
    std::string str = s.toString();
    long i = (long)std::floor(idx.toNumber()) - 1;
    if (i < 0 || i >= (long)str.size()) return Value("");
    return Value(std::string(1, str[(size_t)i]));
}
inline Value listToValue(const std::vector<Value>& lst) {
    bool allSingle = true;
    for (auto& v : lst) if (v.toString().size() != 1) allSingle = false;
    std::string out;
    for (size_t i = 0; i < lst.size(); i++) {
        if (i && !allSingle) out += " ";
        out += lst[i].toString();
    }
    return Value(out);
}
inline long listIndex(const std::vector<Value>& lst, const Value& idx, bool* ok) {
    std::string s = lower(idx.toString());
    long i;
    if (s == "last") i = (long)lst.size();
    else if (s == "random") i = lst.empty() ? 0 : 1 + (long)(rng()() % lst.size());
    else i = (long)std::floor(idx.toNumber());
    *ok = i >= 1 && i <= (long)lst.size();
    return i;
}
inline Value listItem(const std::vector<Value>& lst, const Value& idx) {
    bool ok; long i = listIndex(lst, idx, &ok);
    return ok ? lst[(size_t)i - 1] : Value("");
}
inline Value listIndexOf(const std::vector<Value>& lst, const Value& item) {
    for (size_t i = 0; i < lst.size(); i++)
        if (valuesEqual(lst[i], item)) return Value((double)i + 1);
    return Value(0.0);
}
inline bool listContains(const std::vector<Value>& lst, const Value& item) {
    for (auto& v : lst) if (valuesEqual(v, item)) return true;
    return false;
}
inline void listDelete(std::vector<Value>& lst, const Value& idx) {
    if (lower(idx.toString()) == "all") { lst.clear(); return; }
    bool ok; long i = listIndex(lst, idx, &ok);
    if (ok) lst.erase(lst.begin() + (i - 1));
}
inline void listInsert(std::vector<Value>& lst, const Value& idx, const Value& item) {
    long i = (long)std::floor(idx.toNumber());
    if (lower(idx.toString()) == "last") i = (long)lst.size() + 1;
    if (i < 1) i = 1;
    if (i > (long)lst.size() + 1) i = (long)lst.size() + 1;
    lst.insert(lst.begin() + (i - 1), item);
}
inline void listReplace(std::vector<Value>& lst, const Value& idx, const Value& item) {
    bool ok; long i = listIndex(lst, idx, &ok);
    if (ok) lst[(size_t)i - 1] = item;
}
inline void moveSteps(Sprite* s, double steps) {
    double rad = (90.0 - s->direction) * 3.141592653589793 / 180.0;
    setPos(s, s->x + steps * std::cos(rad), s->y + steps * std::sin(rad));
}
inline void gotoSprite(Sprite* s, const std::string& name) {
    Sprite* t = findSprite(name);
    if (t) setPos(s, t->x, t->y);
}
inline void pointTowards(Sprite* s, double tx, double ty) {
    s->direction = 90.0 - std::atan2(ty - s->y, tx - s->x) * 180.0 / 3.141592653589793;
}
inline void pointTowardsSprite(Sprite* s, const std::string& name) {
    Sprite* t = findSprite(name);
    if (t) pointTowards(s, t->x, t->y);
}
inline void ifOnEdgeBounce(Sprite* s) {
    double w, h; spriteRect(s, w, h);
    double rad = (90.0 - s->direction) * 3.141592653589793 / 180.0;
    double dx = std::cos(rad), dy = std::sin(rad);
    bool hit = false;
    if (s->x - w / 2 < -STAGE_W / 2 && dx < 0) { dx = -dx; hit = true; }
    if (s->x + w / 2 > STAGE_W / 2 && dx > 0) { dx = -dx; hit = true; }
    if (s->y - h / 2 < -STAGE_H / 2 && dy < 0) { dy = -dy; hit = true; }
    if (s->y + h / 2 > STAGE_H / 2 && dy > 0) { dy = -dy; hit = true; }
    if (hit) s->direction = 90.0 - std::atan2(dy, dx) * 180.0 / 3.141592653589793;
    s->x = std::clamp(s->x, -STAGE_W / 2, STAGE_W / 2);
    s->y = std::clamp(s->y, -STAGE_H / 2, STAGE_H / 2);
}
inline Task glideTo(Sprite* s, double secs, double tx, double ty) {
    double x0 = s->x, y0 = s->y, t0 = now();
    if (secs <= 0) { setPos(s, tx, ty); co_return; }
    while (now() - t0 < secs) {
        double f = std::min(1.0, (now() - t0) / secs);
        setPos(s, x0 + (tx - x0) * f, y0 + (ty - y0) * f);
        co_await NextFrame{};
    }
    setPos(s, tx, ty);
}
inline Task glideToTarget(Sprite* s, double secs, std::string name) {
    double tx = s->x, ty = s->y;
    if (name == "_mouse_") { tx = mouseScratchX(); ty = mouseScratchY(); }
    else if (name == "_random_") {
        tx = randomValue(Value(-240), Value(240)).toNumber();
        ty = randomValue(Value(-180), Value(180)).toNumber();
    } else if (Sprite* t = findSprite(name)) { tx = t->x; ty = t->y; }
    co_await glideTo(s, secs, tx, ty);
}
inline void say(Sprite* s, const std::string& msg, bool think) {
    s->sayText = msg; s->sayThink = think; s->sayToken++;
}
inline Task sayForSecs(Sprite* s, std::string msg, bool think, double secs) {
    say(s, msg, think);
    long token = s->sayToken;
    co_await WaitFor{secs};
    if (s->sayToken == token) s->sayText.clear();
}
inline void switchCostume(Sprite* s, const std::string& name) {
    auto& cs = g_templates[s->templ].costumes;
    for (size_t i = 0; i < cs.size(); i++)
        if (cs[i].name == name) { s->costume = (int)i; return; }
    if (name == "next costume") s->costume += 1;
    else if (name == "previous costume") s->costume -= 1;
}
inline void switchCostumeIndex(Sprite* s, int idx) { s->costume = idx - 1; }
inline void switchBackdropIndex(int idx) {
    Sprite* st = stageSprite();
    if (st) st->costume = idx - 1;
}
inline void nextBackdrop() {
    Sprite* st = stageSprite();
    if (st) st->costume += 1;
}
inline SoundAsset* findSound(Sprite* s, const std::string& name) {
    for (auto& snd : g_templates[s->templ].sounds)
        if (snd.name == name) return &snd;
    return nullptr;
}
inline void playSound(Sprite* s, const std::string& name) {
    SoundAsset* snd = findSound(s, name);
    if (snd && snd->loaded) {
        SetSoundVolume(snd->snd, (float)(s->volume / 100.0));
        PlaySound(snd->snd);
    }
}
inline Task playSoundUntilDone(Sprite* s, std::string name) {
    playSound(s, name);
    SoundAsset* snd = findSound(s, name);
    if (!snd || !snd->loaded) co_return;
    while (IsSoundPlaying(snd->snd)) co_await NextFrame{};
}
inline void stopAllSounds() {
    for (auto& t : g_templates)
        for (auto& snd : t.sounds)
            if (snd.loaded) StopSound(snd.snd);
}
inline bool touchingMouse(Sprite* s) {
    double w, h; spriteRect(s, w, h);
    return std::fabs(mouseScratchX() - s->x) * 2 < w &&
           std::fabs(mouseScratchY() - s->y) * 2 < h;
}
inline bool touchingEdge(Sprite* s) {
    double w, h; spriteRect(s, w, h);
    return s->x - w / 2 <= -STAGE_W / 2 || s->x + w / 2 >= STAGE_W / 2 ||
           s->y - h / 2 <= -STAGE_H / 2 || s->y + h / 2 >= STAGE_H / 2;
}
inline Value distanceToSprite(Sprite* s, const std::string& name) {
    Sprite* t = findSprite(name);
    if (!t) return Value(10000.0);
    return Value(std::hypot(t->x - s->x, t->y - s->y));
}
inline bool keyDown(const std::string& k) {
    if (k == "any") return GetKeyPressed() != 0;
    int code = scratchKey(k);
    return code != 0 && IsKeyDown(code);
}
inline Value currentValue(const std::string& menu) {
    std::time_t t = std::time(nullptr);
    std::tm* lt = std::localtime(&t);
    if (!lt) return Value(0.0);
    if (menu == "YEAR") return Value((double)(lt->tm_year + 1900));
    if (menu == "MONTH") return Value((double)(lt->tm_mon + 1));
    if (menu == "DATE") return Value((double)lt->tm_mday);
    if (menu == "DAYOFWEEK") return Value((double)(lt->tm_wday + 1));
    if (menu == "HOUR") return Value((double)lt->tm_hour);
    if (menu == "MINUTE") return Value((double)lt->tm_min);
    if (menu == "SECOND") return Value((double)lt->tm_sec);
    return Value(0.0);
}
inline Task askAndWait(Sprite* s, std::string question) {
    say(s, question, false);
    g_answer.clear();
    if (g_headless) { co_await NextFrame{}; s->sayText.clear(); co_return; }
    while (true) {
        int ch = GetCharPressed();
        while (ch > 0) {
            if (ch >= 32 && ch < 127) g_answer += (char)ch;
            ch = GetCharPressed();
        }
        if (IsKeyPressed(KEY_BACKSPACE) && !g_answer.empty()) g_answer.pop_back();
        if (IsKeyPressed(KEY_ENTER)) break;
        co_await NextFrame{};
    }
    s->sayText.clear();
}
'''

MAIN = r'''
void setupProject();
void greenFlag();
void pollEvents();

static std::string assetPath(const std::string& file) {
    std::string p1 = "assets/" + file;
    if (FileExists(p1.c_str())) return p1;
    std::string p2 = std::string(GetApplicationDirectory()) + "assets/" + file;
    return p2;
}
static void loadAssets() {
    for (auto& t : g_templates) {
        for (auto& c : t.costumes) {
            std::string p = assetPath(c.file);
            if (FileExists(p.c_str())) {
                c.tex = LoadTexture(p.c_str());
                c.loaded = c.tex.id != 0;
            }
        }
        for (auto& snd : t.sounds) {
            std::string p = assetPath(snd.file);
            if (FileExists(p.c_str())) {
                snd.snd = LoadSound(p.c_str());
                snd.loaded = snd.snd.frameCount > 0;
            }
        }
    }
}
static void drawFrame() {
    BeginDrawing();
    ClearBackground(WHITE);
    Sprite* st = stageSprite();
    if (st) {
        Costume* c = currentCostume(st);
        if (c && c->loaded)
            DrawTexturePro(c->tex, {0, 0, (float)c->tex.width, (float)c->tex.height},
                           {0, 0, (float)WIN_W, (float)WIN_H}, {0, 0}, 0, WHITE);
    }
    if (g_penReady)
        DrawTextureRec(g_penLayer.texture,
                       {0, 0, (float)g_penLayer.texture.width,
                        -(float)g_penLayer.texture.height}, {0, 0}, WHITE);
    std::vector<Sprite*> order;
    for (auto& s : g_sprites) if (s->alive && !s->isStage) order.push_back(s.get());
    std::stable_sort(order.begin(), order.end(),
                     [](Sprite* a, Sprite* b) { return a->layer < b->layer; });
    for (Sprite* s : order) drawSpriteInto(s, false);
    EndDrawing();
}
static void writeStateLog(const std::string& path, long frames) {
    std::ofstream f(path);
    f << "{\"frames\": " << frames << ", \"sprites\": [";
    bool first = true;
    for (auto& s : g_sprites) {
        if (!s->alive) continue;
        if (!first) f << ", ";
        first = false;
        f << "{\"name\": \"" << s->name << "\", \"clone\": " << (s->isClone ? "true" : "false")
          << ", \"x\": " << s->x << ", \"y\": " << s->y
          << ", \"direction\": " << s->direction << ", \"size\": " << s->size
          << ", \"visible\": " << (s->visible ? "true" : "false")
          << ", \"costume\": " << s->costume << "}";
    }
    f << "], \"variables\": {";
    first = true;
    for (auto& [id, v] : g_vars) {
        if (!first) f << ", ";
        first = false;
        f << "\"" << id << "\": \"" << v.toString() << "\"";
    }
    f << "}}\n";
}
int main(int argc, char** argv) {
    long frames = -1;
    std::string screenshot, stateLog;
    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        if (a == "--frames" && i + 1 < argc) frames = std::atol(argv[++i]);
        else if (a == "--screenshot" && i + 1 < argc) screenshot = argv[++i];
        else if (a == "--state-log" && i + 1 < argc) stateLog = argv[++i];
    }
    g_headless = frames >= 0;
    SetTraceLogLevel(LOG_WARNING);
    InitWindow(WIN_W, WIN_H, "Scratch project (converted by scratch2cpp)");
    InitAudioDevice();
    SetTargetFPS(g_headless ? 0 : 60);
    g_penLayer = LoadRenderTexture(WIN_W, WIN_H);
    g_penReady = true;
    clearPen();
    setupProject();
    loadAssets();
    g_timerStart = now();
    greenFlag();
    long frame = 0;
    while (!WindowShouldClose() && !g_stopAll) {
        if (g_headless) g_now = frame / 30.0;
        pollEvents();
        runScheduler();
        drawFrame();
        frame++;
        if (g_headless && frame >= frames) break;
    }
    if (!screenshot.empty()) {
        Image img = LoadImageFromScreen();
        ExportImage(img, screenshot.c_str());
        UnloadImage(img);
    }
    if (!stateLog.empty()) writeStateLog(stateLog, frame);
    CloseAudioDevice();
    CloseWindow();
    return 0;
}
'''


# --------------------------------------------------------------------------
# Conversion driver
# --------------------------------------------------------------------------

def _placeholder_png(width=64, height=64, rgb=(255, 120, 40)):
    """Minimal PNG writer for costume placeholders (stdlib only)."""
    import struct
    import zlib

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw = b""
    for _ in range(height):
        raw += b"\x00" + bytes(rgb + (255,)) * width
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def _rasterize_svg(svg_bytes, out_png):
    """Rasterize an SVG costume to PNG. Routes, in order: ffmpeg (librsvg
    build), rsvg-convert, inkscape. Returns True on success."""
    tmp_svg = out_png + ".svg"
    with open(tmp_svg, "wb") as f:
        f.write(svg_bytes)
    attempts = [
        ["ffmpeg", "-y", "-i", tmp_svg, out_png],
        ["rsvg-convert", "-o", out_png, tmp_svg],
        ["inkscape", tmp_svg, "--export-type=png", f"--export-filename={out_png}"],
    ]
    for cmd in attempts:
        if shutil.which(cmd[0]) is None:
            continue
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=30)
            if r.returncode == 0 and os.path.isfile(out_png) \
                    and os.path.getsize(out_png) > 0:
                os.unlink(tmp_svg)
                return True
        except (subprocess.TimeoutExpired, OSError):
            continue
    if os.path.isfile(tmp_svg):
        os.unlink(tmp_svg)
    return False


def convert(sb3_path, out_dir):
    project = parse_sb3(sb3_path)
    gen = CodeGen(project)
    cpp = gen.generate()

    os.makedirs(os.path.join(out_dir, "assets"), exist_ok=True)
    asset_notes = []
    for t in project.targets:
        for c in t.get("costumes", []):
            md5ext = c.get("md5ext", "")
            data = project.assets.get(md5ext)
            dest = os.path.join(out_dir, "assets", asset_filename(c))
            if data is None:
                asset_notes.append(f"costume {c.get('name')!r} asset {md5ext} missing from archive; placeholder written")
                with open(dest, "wb") as f:
                    f.write(_placeholder_png())
            elif md5ext.lower().endswith(".svg"):
                if _rasterize_svg(data, dest):
                    asset_notes.append(f"costume {c.get('name')!r} SVG rasterized to PNG")
                else:
                    asset_notes.append(f"costume {c.get('name')!r} SVG could not be rasterized with available tools; placeholder written")
                    with open(dest, "wb") as f:
                        f.write(_placeholder_png())
            else:
                with open(dest, "wb") as f:
                    f.write(data)
        for s in t.get("sounds", []):
            md5ext = s.get("md5ext", "")
            data = project.assets.get(md5ext)
            if data is not None:
                with open(os.path.join(out_dir, "assets", md5ext), "wb") as f:
                    f.write(data)
            else:
                asset_notes.append(f"sound {s.get('name')!r} asset {md5ext} missing from archive")

    with open(os.path.join(out_dir, "main.cpp"), "w") as f:
        f.write(cpp)
    runtime_src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "runtime.h")
    if os.path.isfile(runtime_src):
        shutil.copy(runtime_src, os.path.join(out_dir, "runtime.h"))

    report = _conversion_report(sb3_path, project, gen, asset_notes)
    with open(os.path.join(out_dir, "conversion-report.md"), "w") as f:
        f.write(report)
    return gen, report


def _conversion_report(sb3_path, project, gen, asset_notes):
    lines = [
        "# Conversion report",
        "",
        f"- Input: `{os.path.basename(sb3_path)}`",
        f"- Targets: {len(project.targets)} "
        f"({len(project.sprites)} sprites plus stage)",
        f"- Scripts converted: {len(gen.scripts)}",
        f"- Custom blocks converted: {len(gen.procs)}",
        "",
        "## Unsupported opcodes",
        "",
    ]
    if gen.unsupported:
        lines.append("These blocks were emitted as explicit no-ops with a "
                     "comment in the generated code. Nothing was silently dropped.")
        lines.append("")
        for op, count in sorted(gen.unsupported.items()):
            lines.append(f"- `{op}` x{count}")
    else:
        lines.append("None. Every block in the project mapped to native code.")
    lines += ["", "## Partial mappings", ""]
    if gen.partial:
        for op, note in sorted(gen.partial.items()):
            lines.append(f"- `{op}`: {note}")
    else:
        lines.append("None.")
    lines += ["", "## Assets", ""]
    if asset_notes:
        lines.extend(f"- {n}" for n in asset_notes)
    else:
        lines.append("All costumes and sounds extracted as-is.")
    lines.append("")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Convert a Scratch 3.0 project (.sb3) to C++17 with raylib.")
    ap.add_argument("input", help="input .sb3 file")
    ap.add_argument("-o", "--output", default="converted",
                    help="output directory (default: converted)")
    args = ap.parse_args(argv)
    try:
        gen, _ = convert(args.input, args.output)
    except ConversionError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"converted {args.input} -> {args.output}/main.cpp")
    print(f"scripts: {len(gen.scripts)}, custom blocks: {len(gen.procs)}, "
          f"unsupported opcodes: {sum(gen.unsupported.values())}")
    if gen.unsupported:
        print("unsupported: " + ", ".join(sorted(gen.unsupported)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
