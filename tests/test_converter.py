"""Tests for scratch-prototype-converter.

Parser tests, codegen tests per block category, negative control (corrupted
.sb3 must fail with a clear error and emit nothing), Unity emitter tests,
and an end-to-end conversion test that compiles and runs the emitted C++
when raylib is available under third_party/.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "examples"))

import scratch2cpp
import unity_emitter
import make_sample


class FixtureMixin:
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="s2c-test-")
        cls.sb3 = os.path.join(cls.tmp, "frozen-beat.sb3")
        make_sample.build(cls.sb3)
        cls.project = scratch2cpp.parse_sb3(cls.sb3)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)


class ParserTests(FixtureMixin, unittest.TestCase):
    def test_parses_targets(self):
        self.assertEqual(len(self.project.targets), 3)
        self.assertEqual([s["name"] for s in self.project.sprites],
                         ["Hero", "Orb"])
        self.assertIsNotNone(self.project.stage)

    def test_assets_extracted(self):
        self.assertEqual(len(self.project.assets), 3)

    def test_missing_file(self):
        with self.assertRaises(scratch2cpp.ConversionError):
            scratch2cpp.parse_sb3(os.path.join(self.tmp, "nope.sb3"))

    def test_not_a_zip(self):
        p = os.path.join(self.tmp, "bad.sb3")
        with open(p, "w") as f:
            f.write("this is not a zip")
        with self.assertRaises(scratch2cpp.ConversionError):
            scratch2cpp.parse_sb3(p)

    def test_zip_without_project_json(self):
        p = os.path.join(self.tmp, "empty.sb3")
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("readme.txt", "hello")
        with self.assertRaises(scratch2cpp.ConversionError):
            scratch2cpp.parse_sb3(p)

    def test_corrupted_block_linkage_fails(self):
        """Negative control: a dangling next pointer must fail conversion
        with a clear error, not emit broken C++."""
        data = json.loads(json.dumps(self.project.data))
        hero = [t for t in data["targets"] if t["name"] == "Hero"][0]
        some_block = next(iter(hero["blocks"].values()))
        some_block["next"] = "missing-block-id"
        p = os.path.join(self.tmp, "corrupt.sb3")
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("project.json", json.dumps(data))
            for name, blob in self.project.assets.items():
                z.writestr(name, blob)
        with self.assertRaises(scratch2cpp.ConversionError) as cm:
            scratch2cpp.parse_sb3(p)
        self.assertIn("missing block", str(cm.exception))
        out = os.path.join(self.tmp, "corrupt-out")
        rc = scratch2cpp.main([p, "-o", out])
        self.assertEqual(rc, 1)
        self.assertFalse(os.path.exists(os.path.join(out, "main.cpp")))


class CodegenTests(FixtureMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.gen = scratch2cpp.CodeGen(cls.project)
        cls.cpp = cls.gen.generate()

    def test_no_unsupported_in_sample(self):
        self.assertEqual(self.gen.unsupported, {})

    def test_scripts_and_procs(self):
        self.assertEqual(len(self.gen.scripts), 7)
        self.assertEqual(len(self.gen.procs), 1)

    def test_motion_mapping(self):
        self.assertIn("moveSteps(self,", self.cpp)
        self.assertIn("ifOnEdgeBounce(self);", self.cpp)
        self.assertIn("co_await glideTo(self,", self.cpp)

    def test_control_mapping(self):
        self.assertIn("while (true)", self.cpp)          # forever
        self.assertIn("co_await WaitFor{", self.cpp)      # wait
        self.assertIn("createClone(self,", self.cpp)      # clone

    def test_broadcast_mapping(self):
        self.assertIn('doBroadcast("pulse")', self.cpp)
        self.assertIn('name == "pulse"', self.cpp)

    def test_data_mapping(self):
        self.assertIn('g_vars["varScore"]', self.cpp)
        self.assertIn('g_lists["listLog"].push_back', self.cpp)

    def test_pen_mapping(self):
        self.assertIn("self->penDown = true;", self.cpp)
        self.assertIn("parseColor(", self.cpp)

    def test_custom_block_mapping(self):
        self.assertIn("proc_Hero_spin", self.cpp)
        self.assertIn("co_await proc_Hero_spin(self,", self.cpp)

    def test_unsupported_opcode_reported_not_dropped(self):
        data = json.loads(json.dumps(self.project.data))
        hero = [t for t in data["targets"] if t["name"] == "Hero"][0]
        hero["blocks"]["zz1"] = {
            "opcode": "music_playDrumForBeats", "next": None, "parent": None,
            "inputs": {}, "fields": {}, "shadow": False, "topLevel": False}
        # attach it to the green-flag script chain end
        flag = [b for b in hero["blocks"].values()
                if b["opcode"] == "event_whenflagclicked"][0]
        cur = flag
        while cur.get("next"):
            cur = hero["blocks"][cur["next"]]
        cur["next"] = "zz1"
        hero["blocks"]["zz1"]["parent"] = None
        proj = scratch2cpp.Project(data, self.project.assets)
        gen = scratch2cpp.CodeGen(proj)
        cpp = gen.generate()
        self.assertIn("music_playDrumForBeats", gen.unsupported)
        self.assertIn("unsupported opcode: music_playDrumForBeats", cpp)


class UnityEmitterTests(FixtureMixin, unittest.TestCase):
    def test_generates_templates(self):
        out = os.path.join(self.tmp, "unity")
        gen = unity_emitter.UnityGen(self.project)
        written = gen.generate(out)
        self.assertIn("ScratchRuntime.cs", written)
        self.assertIn("Hero.cs", written)
        self.assertIn("Orb.cs", written)
        hero = open(os.path.join(out, "Hero.cs")).read()
        self.assertIn("class Hero : ScratchSprite", hero)
        self.assertIn("StartCoroutine", hero)
        self.assertIn('ScratchBus.On("pulse"', hero)
        self.assertEqual(gen.unsupported, {})


@unittest.skipUnless(
    os.path.isdir(os.path.join(ROOT, "third_party",
                               "raylib-5.5_linux_amd64")),
    "raylib not present under third_party/ (run scripts/fetch-raylib.sh)")
class EndToEndTests(FixtureMixin, unittest.TestCase):
    def test_convert_compile_run(self):
        out = os.path.join(self.tmp, "cpp")
        gen, _ = scratch2cpp.convert(self.sb3, out)
        self.assertEqual(gen.unsupported, {})
        raylib = os.path.join(ROOT, "third_party", "raylib-5.5_linux_amd64")
        exe = os.path.join(out, "frozen-beat")
        cmd = ["g++", "-std=c++20", "-O2",
               "-I" + os.path.join(raylib, "include"),
               os.path.join(out, "main.cpp"), "-o", exe,
               os.path.join(raylib, "lib", "libraylib.a"),
               "/usr/lib/x86_64-linux-gnu/libGL.so.1",
               "-lm", "-lpthread", "-ldl", "-lrt", "-lX11"]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        state = os.path.join(self.tmp, "state.json")
        shot = os.path.join(self.tmp, "shot.png")
        run = ["xvfb-run", "-a", exe, "--frames", "300",
               "--screenshot", shot, "--state-log", state]
        r = subprocess.run(run, capture_output=True, text=True,
                           timeout=120, cwd=out)
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        self.assertTrue(os.path.getsize(shot) > 1000)
        data = json.load(open(state))
        hero = [s for s in data["sprites"] if s["name"] == "Hero"][0]
        clones = [s for s in data["sprites"] if s["clone"]]
        self.assertEqual(len(clones), 1)
        # Hero started at x=-160 and must have moved; score must have risen.
        self.assertNotAlmostEqual(hero["x"], -160, places=1)
        self.assertGreater(int(data["variables"]["varScore"]), 0)


if __name__ == "__main__":
    unittest.main()
