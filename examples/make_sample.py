#!/usr/bin/env python3
"""Build the bundled sample Scratch project: Frozen Beat.

A small but real project exercising motion, pen trails, broadcasts, clones,
custom blocks, variables, lists, operators, and sensing. Written directly
as .sb3 (zip + project.json) with PNG costumes drawn in code, so the sample
is reproducible without clicking or dragging in the Scratch editor.
"""
import hashlib
import json
import os
import struct
import zipfile
import zlib


def png(width, height, pixel_fn):
    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    raw = b""
    for y in range(height):
        raw += b"\x00"
        for x in range(width):
            raw += bytes(pixel_fn(x, y))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def backdrop_png():
    def px(x, y):
        t = x / 479.0
        r = int(20 + 200 * t)
        g = int(60 + 40 * (1 - abs(t - 0.5) * 2))
        b = int(220 - 180 * t)
        return (r, g, b, 255)
    return png(480, 360, px)


def hero_png():
    def px(x, y):
        cx, cy = 32, 32
        d = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
        if d > 30:
            return (0, 0, 0, 0)
        if (x - 42) ** 2 + (y - 24) ** 2 < 16:
            return (255, 255, 255, 255)
        return (255, 140, 40, 255)
    return png(64, 64, px)


def orb_png():
    def px(x, y):
        d = ((x - 20) ** 2 + (y - 20) ** 2) ** 0.5
        if d > 18:
            return (0, 0, 0, 0)
        return (80, 200, 255, 255)
    return png(40, 40, px)


_counter = [0]


def bid():
    _counter[0] += 1
    return f"b{_counter[0]}"


def num(v):
    return [1, [4, str(v)]]


def text(v):
    return [1, [10, str(v)]]


class Target:
    def __init__(self, name, is_stage=False):
        self.name, self.is_stage = name, is_stage
        self.blocks, self.variables, self.lists, self.broadcasts = {}, {}, {}, {}
        self.costumes, self.assets = [], {}
        self.x = self.y = 0
        self.direction = 90
        self.size = 100

    def costume(self, name, data, cx, cy):
        md5 = hashlib.md5(data).hexdigest()
        ext = md5 + ".png"
        self.assets[ext] = data
        self.costumes.append({
            "name": name, "bitmapResolution": 1, "dataFormat": "png",
            "assetId": md5, "md5ext": ext,
            "rotationCenterX": cx, "rotationCenterY": cy})

    def block(self, opcode, inputs=None, fields=None, shadow=False,
              top=False, mutation=None):
        i = bid()
        b = {"opcode": opcode, "next": None, "parent": None,
             "inputs": inputs or {}, "fields": fields or {},
             "shadow": shadow, "topLevel": top}
        if top:
            b["x"], b["y"] = 40, 40
        if mutation:
            b["mutation"] = mutation
        self.blocks[i] = b
        return i

    def menu(self, opcode, field, value):
        return self.block(opcode, fields={field: [value, None]}, shadow=True)

    def chain(self, steps):
        """steps: list of block ids already built; link next/parent."""
        for a, b in zip(steps, steps[1:]):
            self.blocks[a]["next"] = b
            self.blocks[b]["parent"] = a
        return steps[0] if steps else None

    def script(self, steps):
        first = self.chain(steps)
        self.blocks[first]["topLevel"] = True
        self.blocks[first]["x"], self.blocks[first]["y"] = 40, 40
        self._fix_parents()
        return first

    def _fix_parents(self):
        for i, b in self.blocks.items():
            for inp in b["inputs"].values():
                if isinstance(inp, list) and len(inp) >= 2 \
                        and isinstance(inp[1], str) and inp[1] in self.blocks:
                    self.blocks[inp[1]]["parent"] = i

    def to_json(self, layer):
        t = {"isStage": self.is_stage, "name": self.name,
             "variables": self.variables, "lists": self.lists,
             "broadcasts": self.broadcasts, "blocks": self.blocks,
             "comments": {}, "currentCostume": 0,
             "costumes": self.costumes, "sounds": [], "volume": 100,
             "layerOrder": layer}
        if self.is_stage:
            t.update({"tempo": 60, "videoTransparency": 50,
                      "videoState": "on", "textToSpeechLanguage": None})
        else:
            t.update({"visible": True, "x": self.x, "y": self.y,
                      "size": self.size, "direction": self.direction,
                      "draggable": False, "rotationStyle": "all around"})
        return t


def build(path):
    stage = Target("Stage", is_stage=True)
    stage.costume("backdrop1", backdrop_png(), 240, 180)
    stage.variables["varScore"] = ["score", 0]
    stage.variables["varSpeed"] = ["speed", 4]
    stage.lists["listLog"] = ["log", []]
    stage.broadcasts["bcPulse"] = "pulse"

    hero = Target("Hero")
    hero.costume("hero", hero_png(), 32, 32)
    hero.x, hero.y, hero.direction = -160, 0, 60

    orb = Target("Orb")
    orb.costume("orb", orb_png(), 20, 20)
    orb.x, orb.y = 140, 90

    def var_ref(name, vid):
        return [3, [12, name, vid], [10, "0"]]

    # Hero: green flag main loop with pen trail and scoring.
    add = hero.block("operator_add", {"NUM1": num(1), "NUM2": num(1)})
    touching_menu = hero.menu("sensing_touchingobjectmenu",
                              "TOUCHINGOBJECTMENU", "Orb")
    touching = hero.block("sensing_touchingobject",
                          {"TOUCHINGOBJECTMENU": [1, touching_menu]})
    change_score = hero.block(
        "data_changevariableby", {"VALUE": [2, add]},
        {"VARIABLE": ["score", "varScore"]})
    if_touch = hero.block("control_if",
                          {"CONDITION": [2, touching],
                           "SUBSTACK": [2, change_score]})
    move = hero.block("motion_movesteps",
                      {"STEPS": var_ref("speed", "varSpeed")})
    bounce = hero.block("motion_ifonedgebounce")
    forever = hero.block("control_forever",
                         {"SUBSTACK": [2, hero.chain([move, bounce, if_touch])]})
    hero.script([
        hero.block("event_whenflagclicked"),
        hero.block("data_setvariableto", {"VALUE": num(0)},
                   {"VARIABLE": ["score", "varScore"]}),
        hero.block("data_setvariableto", {"VALUE": num(4)},
                   {"VARIABLE": ["speed", "varSpeed"]}),
        hero.block("data_addtolist", {"ITEM": text("started")},
                   {"LIST": ["log", "listLog"]}),
        hero.block("pen_setPenColorToColor", {"COLOR": [1, [9, "#ff8c28"]]}),
        hero.block("pen_setPenSizeTo", {"SIZE": num(3)}),
        hero.block("pen_penDown"),
        forever,
    ])

    # Hero: arrow keys steer.
    for key, opcode in (("right arrow", "motion_turnright"),
                        ("left arrow", "motion_turnleft")):
        hero.script([
            hero.block("event_whenkeypressed",
                       fields={"KEY_OPTION": [key, None]}),
            hero.block(opcode, {"DEGREES": num(15)}),
        ])

    # Hero: broadcast receiver.
    hero.script([
        hero.block("event_whenbroadcastreceived",
                   fields={"BROADCAST_OPTION": ["pulse", "bcPulse"]}),
        hero.block("looks_sayforsecs",
                   {"MESSAGE": text("Pulse!"), "SECS": num(0.5)}),
        hero.block("looks_changesizeby", {"CHANGE": num(10)}),
        hero.block("control_wait", {"DURATION": num(0.5)}),
        hero.block("looks_changesizeby", {"CHANGE": num(-10)}),
    ])

    # Hero: custom block "spin" and a caller on space key.
    proto = hero.block("procedures_prototype", shadow=True, mutation={
        "tagName": "mutation", "children": [], "proccode": "spin",
        "argumentids": "[]", "argumentnames": "[]",
        "argumentdefaults": "[]", "warp": "false"})
    definition = hero.block("procedures_definition",
                            {"custom_block": [1, proto]})
    hero.blocks[proto]["parent"] = definition
    repeat = hero.block("control_repeat", {
        "TIMES": num(12),
        "SUBSTACK": [2, hero.block("motion_turnright", {"DEGREES": num(30)})]})
    hero.script([definition, repeat])
    hero.script([
        hero.block("event_whenkeypressed",
                   fields={"KEY_OPTION": ["space", None]}),
        hero.block("procedures_call", mutation={
            "tagName": "mutation", "children": [], "proccode": "spin",
            "argumentids": "[]", "warp": "false"}),
    ])

    # Orb: glide patrol, broadcast pulse, spawn a clone.
    bc_menu = orb.menu("event_broadcast_menu", "BROADCAST_OPTION", "pulse")
    glide1 = orb.block("motion_glidesecstoxy",
                       {"SECS": num(2), "X": num(-140), "Y": num(-90)})
    glide2 = orb.block("motion_glidesecstoxy",
                       {"SECS": num(2), "X": num(140), "Y": num(90)})
    bcast = orb.block("event_broadcast", {"BROADCAST_INPUT": [1, bc_menu]})
    patrol = orb.block("control_forever",
                       {"SUBSTACK": [2, orb.chain([glide1, bcast, glide2])]})
    clone_menu = orb.menu("control_create_clone_of_menu",
                          "CLONE_OPTION", "_myself_")
    orb.script([
        orb.block("event_whenflagclicked"),
        orb.block("motion_gotoxy", {"X": num(140), "Y": num(90)}),
        orb.block("control_create_clone_of",
                  {"CLONE_OPTION": [1, clone_menu]}),
        patrol,
    ])
    # Clone behavior: drift and bounce.
    cmove = orb.block("motion_movesteps", {"STEPS": num(3)})
    cbounce = orb.block("motion_ifonedgebounce")
    cforever = orb.block("control_forever",
                         {"SUBSTACK": [2, orb.chain([cmove, cbounce])]})
    orb.script([
        orb.block("control_start_as_clone"),
        orb.block("motion_pointindirection", {"DIRECTION": num(200)}),
        cforever,
    ])

    project = {"targets": [stage.to_json(0), hero.to_json(1), orb.to_json(2)],
               "monitors": [], "extensions": ["pen"],
               "meta": {"semver": "3.0.0", "vm": "0.2.0",
                        "agent": "scratch-prototype-converter sample"}}
    assets = {}
    for t in (stage, hero, orb):
        assets.update(t.assets)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("project.json", json.dumps(project))
        for name, data in assets.items():
            z.writestr(name, data)
    return path


if __name__ == "__main__":
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "frozen-beat.sb3")
    print(build(out))
