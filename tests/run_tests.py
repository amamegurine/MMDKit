# tests/run_tests.py — 离线单元测试（不需要 UE）
#   python tests/run_tests.py              不依赖任何外部文件
# 只覆盖纯 Python 部分；mmdkit/ue/ 下的模块必须在 UE 里验证（docs/ue_validation_checklist.md）。
import json
import math
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mmdkit.config.loader import deep_merge, expand_vars, load_project, load_style, ConfigError   # noqa: E402
from mmdkit.config.validate import validate                                                       # noqa: E402
from mmdkit.ramps import build_points, to_csv, sample                                               # noqa: E402
from mmdkit.image import write_png, read_png, read_dds, read_image, alpha_stats, ImageError                                                       # noqa: E402
from mmdkit.anim_timing import section_time, frame_to_anim                                        # noqa: E402
from mmdkit import cache                                                                           # noqa: E402
from mmdkit.vmd import (curve_is_linear, bezier_weight, detect_cuts, scaled_shots, sample as sample_camera,
                        anchor_point, anchor_pose)  # noqa: E402
from mmdkit.style.resolve import matches, resolve_all                                             # noqa: E402
from mmdkit.report import Report                                                                   # noqa: E402

def _w(path, text):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _dds(path, w, h, fourcc=b"\0\0\0\0", flags=4, bitcount=0, masks=(0, 0, 0, 0), data=b""):
    import struct
    hdr = b"DDS " + struct.pack("<7I", 124, 0x1007, h, w, 0, 0, 1) + b"\0" * 44
    hdr += struct.pack("<II4sIIIII", 32, flags, fourcc, bitcount, *masks) + b"\0" * 20
    with open(path, "wb") as fh:
        fh.write(hdr + data)


class TestDds(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory(); self.d = self._d.name

    def tearDown(self):
        self._d.cleanup()

    def f(self, name):
        return os.path.join(self.d, name)

    def test_dxt1_opaque_and_punchthrough(self):
        import struct
        # c0 > c1：四色模式，全部 index 0 → c0（纯红 0xF800），alpha 255
        _dds(self.f("a.dds"), 4, 4, b"DXT1", data=struct.pack("<HHI", 0xF800, 0x001F, 0))
        img = read_dds(self.f("a.dds"))
        self.assertEqual((img.w, img.h), (4, 4)); self.assertEqual(img.get(2, 2), (255, 0, 0, 255))
        # c0 <= c1：三色模式，index 3 = 透明黑
        _dds(self.f("b.dds"), 4, 4, b"DXT1", data=struct.pack("<HHI", 0x001F, 0xF800, 0xFFFFFFFF))
        self.assertEqual(read_dds(self.f("b.dds")).get(0, 0)[3], 0)

    def test_dxt5_alpha_table(self):
        import struct
        # a0=255 > a1=0：8 级插值；index 0 → 255，index 1 → 0，index 2 → 6/7*255 取整
        bits = 0 | (1 << 3) | (2 << 6)
        blk = bytes([255, 0]) + bits.to_bytes(6, "little") + struct.pack("<HHI", 0xFFFF, 0xFFFF, 0)
        _dds(self.f("c.dds"), 4, 4, b"DXT5", data=blk)
        img = read_dds(self.f("c.dds"))
        self.assertEqual([img.get(x, 0)[3] for x in range(3)], [255, 0, (6 * 255 + 0) // 7])
        # a0 <= a1：6 级插值，index 6 = 0，index 7 = 255
        bits = 6 | (7 << 3)
        blk = bytes([10, 200]) + bits.to_bytes(6, "little") + struct.pack("<HHI", 0xFFFF, 0xFFFF, 0)
        _dds(self.f("d.dds"), 4, 4, b"DXT5", data=blk)
        img = read_dds(self.f("d.dds"))
        self.assertEqual((img.get(0, 0)[3], img.get(1, 0)[3]), (0, 255))

    def test_dxt3_explicit_alpha(self):
        import struct
        blk = (0xF).to_bytes(1, "little") + b"\0" * 7 + struct.pack("<HHI", 0xFFFF, 0xFFFF, 0)
        _dds(self.f("e.dds"), 4, 4, b"DXT3", data=blk)
        img = read_dds(self.f("e.dds"))
        self.assertEqual((img.get(0, 0)[3], img.get(1, 0)[3]), (255, 0))

    def test_non_multiple_of_four_is_cropped(self):
        import struct
        _dds(self.f("f.dds"), 5, 3, b"DXT1", data=struct.pack("<HHI", 0xF800, 0, 0) * 2)
        img = read_dds(self.f("f.dds"))
        self.assertEqual((img.w, img.h, len(img.pixels)), (5, 3, 15))

    def test_uncompressed_bgra_and_alpha_stats(self):
        px = bytes([0, 0, 255, 255]) + bytes([0, 255, 0, 0]) + bytes([255, 0, 0, 128]) + bytes([1, 2, 3, 255])   # B,G,R,A
        _dds(self.f("g.dds"), 2, 2, flags=0x41, bitcount=32, masks=(0xFF0000, 0xFF00, 0xFF, 0xFF000000), data=px)
        img = read_image(self.f("g.dds"))
        self.assertEqual(img.get(0, 0), (255, 0, 0, 255)); self.assertEqual(img.get(1, 0)[3], 0)
        self.assertEqual(img.get(0, 1), (0, 0, 255, 128))
        tr, semi = alpha_stats(img, step=1)
        self.assertEqual((tr, semi), (0.25, 0.25))

    def test_half_float_rgba(self):
        import struct
        _dds(self.f("h.dds"), 1, 1, b"q\0\0\0", data=struct.pack("<4e", 1.0, 0.5, 0.0, 0.0))
        self.assertEqual(read_dds(self.f("h.dds")).get(0, 0), (255, 128, 0, 0))

    def test_unsupported_and_truncated_raise(self):
        _dds(self.f("i.dds"), 4, 4, b"DX10", data=b"\0" * 64)
        with self.assertRaises(ImageError): read_dds(self.f("i.dds"))
        _dds(self.f("j.dds"), 8, 8, b"DXT5", data=b"\0" * 16)
        with self.assertRaises(ImageError): read_dds(self.f("j.dds"))
        _dds(self.f("k.dds"), 4, 4, fourcc=b"ATI2", data=b"\0" * 16)
        with self.assertRaises(ImageError): read_dds(self.f("k.dds"))


class TestConfig(unittest.TestCase):
    def test_merge(self):
        a = {"x": 1, "d": {"p": 1, "q": 2}, "l": [1, 2]}
        b = {"x": 2, "d": {"q": 3}, "l+": [3], "gone": 1}
        m = deep_merge(a, b)
        self.assertEqual(m, {"x": 2, "d": {"p": 1, "q": 3}, "l": [1, 2, 3], "gone": 1})
        self.assertEqual(deep_merge(m, {"l^": [0], "gone": "__delete__"})["l"], [0, 1, 2, 3])
        self.assertNotIn("gone", deep_merge(m, {"gone": "__delete__"}))
        self.assertEqual(a["l"], [1, 2])                       # 输入不被修改

    def test_vars(self):
        r = expand_vars({"p": {"dir": "D:/m"}, "f": "${p.dir}/a.pmx", "n": "${k}", "k": [1, 2]})
        self.assertEqual(r["f"], "D:/m/a.pmx"); self.assertEqual(r["n"], [1, 2])
        with self.assertRaises(ConfigError):
            expand_vars({"a": "${nope.x}"})

    def test_inherit_and_cycle(self):
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "base.toml"), "w").write('[shading]\nedge = "off"\nsphere = "pmx"\n')
            open(os.path.join(d, "child.toml"), "w").write('[meta]\nextends = ["base"]\n[shading]\nedge = "pmx"\n')
            s, files = load_style("child", [d])
            self.assertEqual(s["shading"], {"edge": "pmx", "sphere": "pmx"})
            self.assertEqual(s["meta"]["chain"][-1], "child")
            open(os.path.join(d, "a.toml"), "w").write('[meta]\nextends = ["b"]\n')
            open(os.path.join(d, "b.toml"), "w").write('[meta]\nextends = ["a"]\n')
            with self.assertRaises(ConfigError):
                load_style("a", [d])

    def test_examples_validate(self):
        """所有示例 Profile 都能被一个最小项目加载并通过检查"""
        with tempfile.TemporaryDirectory() as d:
            for prof in ("mmd_classic_example", "mmd_game_example", "soft_pbr_example"):
                p = os.path.join(d, prof + ".toml")
                _w(p, f'''[project]\nname = "t"\n[paths]\npmx = "x.pmx"\n[ue]\ncontent_root = "/Game/T"\nskeletal_mesh = "/Game/T/M"\nsequence = "/Game/T/S"\n[actors]\ncharacter = {{ label = "C" }}\ncameras = ["Cam_A"]\n[ground]\nmode = "off"\n[timing]\nfps = 30\n[style]\nprofiles = ["{prof}"]\n''')
                cfg = load_project(p, style_dirs=[os.path.join(ROOT, "styles")])
                r = validate(cfg, Report("t"))
                self.assertEqual(r.errors, [], f"{prof}: {r.errors}")

    def test_no_default_style(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "p.toml"); _w(p, '[project]\nname = "t"\n')
            with self.assertRaises(ConfigError):
                load_project(p)

    def test_selector_required(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "p.toml")
            _w(p, '[project]\nname="t"\n[paths]\npmx="x"\n[ue]\ncontent_root="/G"\nskeletal_mesh="/G/M"\nsequence="/G/S"\n[actors]\ncharacter = { foo = 1 }\n[timing]\nfps=30\n[style]\nprofiles=["mmd_classic_example"]\n')
            r = validate(load_project(p, style_dirs=[os.path.join(ROOT, "styles")]), Report("t"))
            self.assertTrue(any("actors.character" in e for e in r.errors))


class TestRampsImage(unittest.TestCase):
    def test_step(self):
        pts = build_points({"type": "step", "step": 0.5, "soft": 0.05, "dark": [0.5, 0.5, 0.5]})
        self.assertAlmostEqual(sample(pts, 0.0)[0], 0.5); self.assertAlmostEqual(sample(pts, 1.0)[0], 1.0)
        self.assertTrue(to_csv(pts).splitlines()[0] == to_csv(pts).splitlines()[1])   # 首行重复

    def test_texture_axis(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "t.png")
            px = [(255, 255, 255, 255)] * 4 * 2 + [(0, 0, 0, 255)] * 4 * 2   # 上白下黑 4x4
            write_png(f, 4, 4, px)
            img = read_png(f); self.assertEqual(img.get(0, 0)[0], 255); self.assertEqual(img.get(0, 3)[0], 0)
            top = build_points({"type": "texture", "axis": "v_top_lit", "samples": 3}, f)
            self.assertEqual(top[-1][1][0], 1.0); self.assertEqual(top[0][1][0], 0.0)   # 受光端 = 上 = 白


class TestTimingCacheVmd(unittest.TestCase):
    def test_section(self):
        s = dict(start=10, end=110, anim_length=2.0, play_rate=1.0)
        self.assertAlmostEqual(section_time(10, s, 30), 0.0)
        self.assertAlmostEqual(section_time(40, s, 30), 1.0)
        self.assertIsNone(section_time(9, s, 30))
        self.assertAlmostEqual(section_time(70, s, 30), 0.0)        # 循环
        self.assertAlmostEqual(section_time(40, dict(s, play_rate=0.5), 30), 0.5)
        self.assertAlmostEqual(section_time(10, dict(s, reverse=True), 30), 2.0)
        self.assertAlmostEqual(section_time(40, dict(s, start_offset=0.5), 30), 1.5)
        hold = dict(start=100, end=200, anim_length=2.0, start_offset=2.0 - 1 / 30)   # 旧工程「定格最后一帧」段
        self.assertAlmostEqual(section_time(150, hold, 30), 2.0 - 1 / 30)
        i, t = frame_to_anim(150, [s, hold], 30); self.assertEqual(i, 1)

    def test_cache(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "c.json"); sig = {"a": 1, "b": [1.00001, 2]}
            cache.save(p, sig, {"x": 1})
            self.assertEqual(cache.load(p, {"b": [1.0, 2], "a": 1}), {"x": 1})   # 浮点 4 位内视为相同
            r = Report("t"); self.assertIsNone(cache.load(p, {"a": 2, "b": [1, 2]}, r))
            self.assertTrue(any("a" in m for _, m in r.items))

    def test_vmd(self):
        self.assertTrue(curve_is_linear(bytes([20, 107, 20, 107])))
        self.assertFalse(curve_is_linear(bytes([64, 0, 0, 127])))
        keys = [dict(frame=f) for f in (0, 10, 11, 30, 31, 32, 50)]
        self.assertEqual(detect_cuts(keys), [(0, 10), (11, 30), (31, 31), (32, 50)])
        self.assertEqual(detect_cuts(keys, remove=[31]), [(0, 10), (11, 31), (32, 50)])
        self.assertEqual(scaled_shots(keys, 60), [(0, 21), (22, 61), (62, 63), (64, 100)])

    def test_vmd_bezier_and_cut_hold(self):
        linear = bytes([20, 107, 20, 107])
        ease = bytes([100, 120, 0, 20])
        self.assertAlmostEqual(bezier_weight(linear, 0.37), 0.37)
        self.assertLess(bezier_weight(ease, 0.5), 0.5)
        ip = ease + linear * 5
        a = dict(frame=0, dist=0.0, target=(0.0, 0.0, 0.0), rot=(0.0, 0.0, 0.0), fov=20, interp=linear * 6)
        b = dict(frame=10, dist=10.0, target=(10.0, 10.0, 10.0), rot=(1.0, 1.0, 1.0), fov=40, interp=ip)
        dist, target, rot, fov = sample_camera([a, b], 5.0)
        self.assertAlmostEqual(target[1], 5.0)
        self.assertLess(target[0], 5.0)       # X 使用非线性曲线
        self.assertAlmostEqual(dist, 5.0)
        self.assertAlmostEqual(rot[0], 0.5)
        self.assertAlmostEqual(fov, 30.0)
        cut = dict(b, frame=1)
        self.assertEqual(sample_camera([a, cut], 0.5), (a["dist"], a["target"], a["rot"], a["fov"]))

    def test_camera_actor_anchor(self):
        anchor = ((100.0, -50.0, 20.0), (10.0, 35.0, -5.0), (1.2, 0.8, 1.1))
        p = anchor_point((10.0, 20.0, 30.0), anchor)
        self.assertFalse(any(abs(a - b) < 1e-6 for a, b in zip(p, (10.0, 20.0, 30.0))))
        wp, wr = anchor_pose((10.0, 20.0, 30.0), (-4.0, 8.0, -163.0), anchor)
        self.assertEqual(wp, p)
        self.assertTrue(all(math.isfinite(x) for x in wr))


class TestMatch(unittest.TestCase):
    m = dict(index=3, name="40_skirt", name_en="", texture="tex/A.PNG", sphere=None, sphere_mode="add",
             toon="toon01.bmp", flag_names=["no_cull"], memo="")

    def test_match(self):
        st = dict(model="cloth", tags=["x"])
        self.assertTrue(matches({"index": [1, 3]}, self.m, st))
        self.assertTrue(matches({"texture": "a.png", "flag": "no_cull", "tag": "x"}, self.m, st))
        self.assertFalse(matches({"texture": "a.png", "model": "hair"}, self.m, st))
        self.assertTrue(matches({"any": [{"index": 9}, {"name_regex": "skirt"}]}, self.m, st))
        with self.assertRaises(ValueError):
            matches({"typo": 1}, self.m, st)


class TestTimeline(unittest.TestCase):
    def test_split_at_cuts(self):
        from mmdkit.timeline import split_at_cuts
        self.assertEqual(split_at_cuts([(0, 100, "Cam")], [19, 60, 0, 100, 200]), [(0, 19, "Cam"), (19, 60, "Cam"), (60, 100, "Cam")])
        two = [(0, 50, "A"), (50, 100, "B")]
        self.assertEqual(split_at_cuts(two, None), two); self.assertEqual(split_at_cuts(two, [50]), two)

    """timeline.py：有理数帧换算、镜头区间、音频段"""
    def test_integer_ratio_same_as_multiply(self):
        from mmdkit.timeline import shots_from_cuts, vmd_to_seq_frame
        cuts, last = [36, 52, 72, 3000], 7297
        shots, merged = shots_from_cuts(cuts, last, 60, 30)
        self.assertEqual(merged, [])
        self.assertEqual([a for a, _ in shots], [0, 72, 104, 144, 6000])
        self.assertEqual(shots[-1][1], 14594)                     # 结束帧 14594（和 UE 里实测一致）
        self.assertEqual(vmd_to_seq_frame(7297, 60, 30.0), 14594)

    def test_non_integer_ratio_ceil(self):
        from mmdkit.timeline import shots_from_cuts, vmd_to_seq_frame, seq_to_vmd_time
        self.assertEqual(vmd_to_seq_frame(31, 24, 30), 25)        # 31*0.8 = 24.8 → 25（不提前切）
        self.assertGreaterEqual(seq_to_vmd_time(25, 24, 30), 31)
        self.assertLess(seq_to_vmd_time(24, 24, 30), 31)
        shots, merged = shots_from_cuts([5, 6], 100, 24, 30)      # 5→4，6→5：不合并
        self.assertEqual([a for a, _ in shots], [0, 4, 5])
        shots, merged = shots_from_cuts([10, 11], 100, 12, 30)    # 10→4，11→5（4.4 ceil）
        self.assertEqual(merged, [])
        shots, merged = shots_from_cuts([10, 11], 100, 6, 30)     # 10→2，11→3（2.2→3）
        shots, merged = shots_from_cuts([11, 12], 100, 6, 30)     # 11→3（2.2→3），12→3（2.4→3）：合并
        self.assertEqual(merged, [(12, 3)])

    def test_last_frame_and_check(self):
        from mmdkit.timeline import shots_from_cuts, check_shots
        shots, _ = shots_from_cuts([0, 1, 100, 101], 101, 30, 30)  # 第 0 帧和最后一帧的切点被忽略/保留
        self.assertEqual(shots[0][0], 0)
        self.assertEqual(shots[-1], (101, 101))                    # 最后一帧本身就是一个 1 帧镜头
        self.assertEqual(check_shots(shots), [])
        self.assertTrue(check_shots([(0, 5), (7, 9)]))             # 不连续
        self.assertTrue(check_shots([(0, 5), (6, 5)]))             # 空镜头

    def test_audio_section(self):
        from mmdkit.timeline import audio_section
        self.assertEqual(audio_section(0, 10.0, 60, [0, 14595]), (0, 600, 0))
        self.assertEqual(audio_section(60, 10.0, 60, [0, 14595]), (60, 660, 0))
        self.assertEqual(audio_section(-60, 10.0, 60, [0, 14595]), (0, 540, 60))     # 剪掉开头 1 秒
        self.assertEqual(audio_section(0, 1000.0, 60, [0, 14595]), (0, 14595, 0))    # 裁剪到播放范围
        self.assertEqual(audio_section(0, None, 60, [10, 100]), (10, 100, 0))        # 时长未知
        self.assertIsNone(audio_section(200, 10.0, 60, [0, 100]))                    # 完全在范围外
        self.assertIsNone(audio_section(-700, 10.0, 60, [0, 100]))                   # 剪掉的比音频还长
        with self.assertRaises(ValueError):
            audio_section(1.5, 10.0, 60, [0, 100])

    def test_validate_timing(self):
        from mmdkit.timeline import check_fps, check_frame_range
        self.assertIsNone(check_fps(60)); self.assertIsNone(check_fps(24))
        self.assertIsNotNone(check_fps(29.97)); self.assertIsNotNone(check_fps(0)); self.assertIsNotNone(check_fps(True))
        self.assertIsNone(check_frame_range([0, 14595]))
        for bad in ([0, 0], [5, 3], [-1, 10], [0.0, 10], [0]):
            self.assertIsNotNone(check_frame_range(bad), bad)
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "styles"))
            _w(os.path.join(d, "styles", "s.toml"), '[models.a]\nmaster = "unlit"\n[classify]\nfallback = "a"\n')
            _w(os.path.join(d, "p.toml"), '[project]\nname = "t"\n[paths]\npmx = "x.pmx"\n[ue]\ncontent_root = "/Game/T"\n'
               'skeletal_mesh = "/Game/T/M"\nsequence = "/Game/T/S"\n[actors]\ncharacter = "C"\n'
               '[timing]\nfps = 29.97\nframe_range = [0, 10]\naudio_offset_frames = 0.5\n[style]\nprofiles = ["s"]\n')
            r = validate(load_project(os.path.join(d, "p.toml")), Report("t"))
            msg = " ".join(r.errors)
            self.assertIn("29.97", msg); self.assertIn("audio_offset_frames", msg)


class TestVmdRobust(unittest.TestCase):
    def _vmd(self, d, cams, truncate=0):
        import struct
        b = b"Vocaloid Motion Data 0002" + b"\0" * 5 + b"\0" * 20 + struct.pack("<I", 0) + struct.pack("<I", 0) + struct.pack("<I", len(cams))
        for f in cams:
            b += struct.pack("<I7f", f, -30, 0, 10, 0, 0, 0, 0) + bytes((20, 107, 20, 107)) * 6 + struct.pack("<I", 30) + b"\0"
        if truncate: b = b[:-truncate]
        p = os.path.join(d, "c.vmd")
        with open(p, "wb") as fh: fh.write(b)
        return p

    def test_empty_truncated_bad(self):
        from mmdkit.vmd import read_camera
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ValueError, "没有镜头关键帧"):
                read_camera(self._vmd(d, []))
            with self.assertRaisesRegex(ValueError, "截断"):
                read_camera(self._vmd(d, [0, 10], truncate=7))
            p = os.path.join(d, "x.vmd"); _w(p, "hello")
            with self.assertRaisesRegex(ValueError, "不是 VMD"):
                read_camera(p)
            keys, n = read_camera(self._vmd(d, [10, 0, 11]))
            self.assertEqual([k["frame"] for k in keys], [0, 10, 11])
            self.assertEqual(n, 0)
            self.assertEqual(scaled_shots(keys, 60, 30), [(0, 21), (22, 22)])   # 10→11 相邻 = 第 11 帧切镜 → 序列第 22 帧


class TestSuspectCuts(unittest.TestCase):
    """疑似切镜只提醒：漏掉的（隔 2～3 帧却突然大变）和逐帧烘焙的（每帧都被当成切镜）"""
    @staticmethod
    def _k(frame, ry=0.0, x=0.0):
        return dict(frame=frame, dist=-30.0, target=(x, 10.0, 0.0), rot=(0.0, math.radians(ry), 0.0), fov=30, interp=bytes((20, 107, 20, 107)) * 6)

    def test_missed_cut(self):
        from mmdkit.vmd import suspect_cuts
        k = self._k
        for gap, want in ((1, []), (2, [(30, 32)]), (3, [(30, 33)]), (4, [])):      # 1 = 正常切镜；4 帧以上当作甩镜头
            m, baked = suspect_cuts([k(0), k(30, 2), k(30 + gap, 60), k(70, 62)])
            self.assertEqual(([(a, b) for a, b, _ in m], baked), (want, []), gap)

    def test_not_a_cut(self):
        from mmdkit.vmd import suspect_cuts
        k = self._k
        self.assertEqual(suspect_cuts([k(0), k(30), k(32, 3), k(60, 3)]), ([], []))              # 变化小
        self.assertEqual(suspect_cuts([k(i * 2, i * 12) for i in range(12)]), ([], []))           # 一直在快速转
        self.assertEqual(suspect_cuts([k(0), k(30), k(31, 90), k(33, 91), k(60, 95)]), ([], []))  # 正常切镜刚过

    def test_baked(self):
        from mmdkit.vmd import suspect_cuts
        k = self._k
        keys = [k(i, i * 0.5 + (90 if i >= 40 else 0)) for i in range(80)]
        self.assertEqual(suspect_cuts(keys), ([], [(0, 79, 78, [40])]))
        self.assertEqual(suspect_cuts(keys, remove=[f for f in range(1, 80) if f != 40]), ([], []))   # 误判的都已合并掉
        self.assertEqual(suspect_cuts([k(i, i * 70) for i in range(20)]), ([], []))                   # 每帧大变 = 故意的闪切

    def test_report_only_warns(self):
        from mmdkit.vmd import report_suspect_cuts, detect_cuts
        k = self._k
        keys = [k(0), k(30, 2), k(32, 60), k(70, 62)]
        r = Report("t"); report_suspect_cuts(keys, r)
        self.assertEqual((len(r.warnings), len(r.errors)), (1, 0))
        self.assertIn("30→32", r.warnings[0])
        self.assertEqual(detect_cuts(keys), [(0, 70)])                    # 镜头分段不受影响
        r = Report("t"); report_suspect_cuts([k(0), k(30), k(31, 60), k(70, 62)], r)
        self.assertEqual(r.warnings, [])


class TestReport(unittest.TestCase):
    def test_summary_once_and_aggregate(self):
        import io, contextlib
        r = Report("t")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            r.error_many("Camera Cut 绑定错误", [f"{i}～{i + 1}" for i in range(142)], "GUID 不匹配")
            r.summary(); r.summary()
        out = buf.getvalue()
        self.assertEqual(len(r.errors), 1)                        # 142 个同类问题只算 1 条
        self.assertIn("共 142 个", out)
        self.assertEqual(out.count("完成："), 1)                  # 汇总只输出一次
        self.assertIn("[t] ✘ 完成：", out); self.assertNotIn("[t] [t]", out)    # tag 前缀只出现一次

    def test_plan_vs_action(self):
        import io, contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            d = Report("d", dry_run=True); d.plan("建灯"); ok = d.action("spawn")
            w = Report("w"); w.plan("建灯"); ok2 = w.action("spawn"); w.touch("/Game/A/B.B")
        self.assertFalse(ok); self.assertTrue(ok2)
        self.assertEqual((len(d.planned), len(d.actions)), (1, 0))
        self.assertEqual((len(w.planned), len(w.actions)), (1, 1))
        self.assertEqual(w.touched, ["/Game/A/B"])
        self.assertIn("计划修改 1 项，实际写调用 1 次", w.summary())

    def test_entry_summary_once_on_exception(self):
        """入口：步骤里抛出未预期异常时，仍然只在最后输出一次汇总（离线没有 unreal → 必然异常）"""
        import io, contextlib, importlib.util
        spec = importlib.util.spec_from_file_location("ue_run_t", os.path.join(ROOT, "scripts", "ue_run.py"))
        mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
        buf = io.StringIO()
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        project = os.path.join(tmp.name, "p.toml")
        _w(project, '[project]\nname = "t"\n[paths]\npmx = "x.pmx"\n[ue]\ncontent_root = "/Game/T"\nskeletal_mesh = "/Game/T/M"\n'
                    'sequence = "/Game/T/S"\n[actors]\ncharacter = { label = "C" }\ncameras = ["Cam_A"]\n[ground]\nmode = "off"\n'
                    '[timing]\nfps = 30\n[style]\nprofiles = ["mmd_game_example"]\n')
        with contextlib.redirect_stdout(buf):
            rep = mod.main([project, "lighting", "--dry-run"])
        out = buf.getvalue()
        self.assertEqual(out.count("完成：错误"), 1)
        self.assertNotIn("[MMDKit:lighting] [MMDKit:lighting]", out)   # 汇总行不重复 tag 前缀（2026-10-18 preflight 实测）
        self.assertTrue(out.rstrip().splitlines()[-1].strip().startswith("[MMDKit:lighting]"))
        self.assertTrue(any("未预期的异常" in e for e in rep.errors))
        self.assertEqual(mod.parse_args(["a", "b", "--dry-run", "--stage=pre"]), (["a", "b"], {"dry-run": True, "stage": "pre"}))
        # 2026-10-18 UE 实测：`preflight --stage queue` 曾被解析成 stage=True、queue 被当成多余位置参数静默忽略
        self.assertEqual(mod.parse_args(["a", "b", "--stage", "queue"]), (["a", "b"], {"stage": "queue"}))
        self.assertEqual(mod.parse_args(["a", "b", "--stage", "--save"]), (["a", "b"], {"stage": True, "save": True}))
        self.assertEqual(mod.parse_args(["a", "b", "--dry-run", "x"]), (["a", "b", "x"], {"dry-run": True}))   # 开关不吞后面的词
        with contextlib.redirect_stdout(io.StringIO()) as o2:
            self.assertIsNone(mod.main(["a.toml", "preflight", "extra"])); self.assertIsNone(mod.main(["a.toml", "preflight", "--stage"]))
        self.assertIn("多余的参数", o2.getvalue()); self.assertIn("缺少取值", o2.getvalue())


class TestPlanApplyStructure(unittest.TestCase):
    """静态检查：每个修改 UE 的步骤 run() 都是「plan → 有错误就停 → Dry Run 返回 → apply」，
    Dry Run 不会在计划阶段之前返回（P0-1：旧版在定位/绑定检查之前就 return）"""
    MODULES = ("camera", "lighting", "post", "render")

    def test_order(self):
        import ast
        for m in self.MODULES:
            src = open(os.path.join(ROOT, "mmdkit", "ue", f"{m}.py"), encoding="utf-8").read()
            tree = ast.parse(src)
            fns = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
            self.assertIn("plan", fns, m); self.assertIn("apply", fns, m)
            body = ast.get_source_segment(src, fns["run"])
            i_plan, i_raise = body.index("plan("), body.index("raise_if_errors")
            i_dry, i_apply = body.index("if dry_run"), body.index("apply(")
            self.assertTrue(i_plan < i_raise < i_dry < i_apply, m)
            plan_src = ast.get_source_segment(src, fns["plan"])
            self.assertNotIn("ensure_writable", plan_src, m)                        # 计划阶段不写
            for w in ("spawn_actor", "destroy_actor", "add_possessable", "create_asset", "save_loaded_asset", "set_editor_property(\"settings\""):
                self.assertNotIn(w, plan_src, f"{m}.plan 里出现写操作 {w}")

    def test_save_scope(self):
        from mmdkit.scope import managed_prefixes, in_scope
        class C:
            d = {"ue.content_root": "/Game/MMDKitTest/HH", "ue.material_dir": "/Game/MMDKitTest/HH/Materials",
                 "ue.sequence": "/Game/MMDKitTest/HH/Sequences/LS"}
            def get(self, k, default=None): return self.d.get(k, default)
        pre = managed_prefixes(C())
        self.assertTrue(in_scope("/Game/MMDKitTest/HH/Materials/Instances/MI_02_Face", pre))
        self.assertFalse(in_scope("/Game/MMDKitTest/HHX/Other", pre))                # 前缀以 / 结尾，不会误匹配
        self.assertFalse(in_scope("/Game/MMD/HHBAKE/hhbake_Anim", pre))


class TestLedger(unittest.TestCase):
    """执行失败清理登记（mmdkit/ledger.py）"""
    def _rep(self):
        import io, contextlib
        self._buf = io.StringIO(); self._cm = contextlib.redirect_stdout(self._buf); self._cm.__enter__()
        return Report("t")

    def tearDown(self):
        if hasattr(self, "_cm"): self._cm.__exit__(None, None, None)

    def test_rollback_reverse_and_old_kept(self):
        from mmdkit.ledger import Ledger
        r, log = self._rep(), []
        with self.assertRaises(RuntimeError):
            with Ledger(r, "测试") as L:
                self.assertIs(r.ledger, L)
                L.created("actor", lambda: log.append("del actor"))
                L.created("binding", lambda: log.append("del binding"))
                L.created("track", lambda: log.append("del track"))
                L.on_commit("old track", lambda: log.append("del OLD"))
                raise RuntimeError("boom")
        self.assertEqual(log, ["del track", "del binding", "del actor"])     # 反序；旧对象没被删
        self.assertIsNone(r.ledger)
        self.assertTrue(any("已按反序清理" in m for m in r.warnings))

    def test_commit_only_after_success(self):
        from mmdkit.ledger import Ledger
        r, log = self._rep(), []
        with Ledger(r) as L:
            L.created("new", lambda: log.append("del new"))
            L.on_commit("old", lambda: log.append("del OLD"))
            self.assertEqual(log, [])                        # 执行过程中不删旧对象
        self.assertEqual(log, ["del OLD"])                   # 成功后才删旧对象，新建的保留
        self.assertEqual(L.state, "committed")

    def test_undo_failure_reported_and_continues(self):
        from mmdkit.ledger import Ledger
        r, log = self._rep(), []
        def bad(): raise ValueError("locked")
        with self.assertRaises(KeyError):
            with Ledger(r) as L:
                L.created("a", lambda: log.append("a")); L.created("b", bad); L.created("c", lambda: log.append("c"))
                raise KeyError("x")
        self.assertEqual(log, ["c", "a"])                    # 单个清理失败不影响其余
        self.assertTrue(any("没能删除" in e for e in r.errors))

    def test_flow_error_inside_triggers_rollback(self):
        from mmdkit.ledger import Ledger
        from mmdkit.report import FlowError
        r, log = self._rep(), []
        with self.assertRaises(FlowError):
            with Ledger(r) as L:
                L.created("x", lambda: log.append("x"))
                r.error("参数读回不一致"); r.raise_if_errors("执行")
        self.assertEqual(log, ["x"])


class TestLifecycleStructure(unittest.TestCase):
    """静态检查：所有删除都走 lifecycle.py，且顺序是「关闭序列 → 轨道 → 绑定 → 销毁 Actor」"""
    def _src(self, name):
        return open(os.path.join(ROOT, "mmdkit", "ue", name), encoding="utf-8").read()

    def test_only_lifecycle_deletes(self):
        import re
        for m in ("camera.py", "lighting.py", "post.py", "focus.py", "materials.py", "render.py", "preflight.py", "base.py"):
            src = self._src(m)
            self.assertNotIn("destroy_actor(", src, m)
            self.assertIsNone(re.search(r"\b\w+\.remove\(\)", src), f"{m} 直接 remove 绑定")

    def test_destroy_order(self):
        import ast
        src = self._src("lifecycle.py"); tree = ast.parse(src)
        fns = {n.name: ast.get_source_segment(src, n) for n in tree.body if isinstance(n, ast.FunctionDef)}
        d = fns["destroy_managed_actor"]
        self.assertTrue(d.index("close_open_sequence(") < d.index("remove_binding(") < d.index("destroy_actor("))
        rb = fns["remove_binding"]
        self.assertTrue(rb.index("remove_track(") < rb.rindex("binding.remove()"))

    def test_apply_uses_ledger_and_reuse(self):
        for m in ("camera.py", "lighting.py", "post.py", "focus.py", "materials.py"):
            self.assertIn("with Ledger(", self._src(m), m)
        for m in ("camera.py", "lighting.py", "post.py"):
            src = self._src(m)
            self.assertIn("reuse_or_spawn(", src, m); self.assertIn("ensure_binding(", src, m); self.assertIn("replace_tracks(", src, m)

    def test_verify_even_on_cache_hit(self):
        src = self._src("anim.py")
        i = src.index("data = cache.load(")
        self.assertIn("not verify_only", src[i:i + 200])


class TestPhase1Small(unittest.TestCase):
    def test_plan_suppressed_after_error(self):
        import io, contextlib
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            r = Report("t", dry_run=True)
            r.plan("建灯 A"); r.error("相机不存在"); r.plan("建灯 B"); r.plan("建灯 C")
        out = buf.getvalue()
        self.assertEqual(r.planned, ["建灯 A"])
        self.assertNotIn("建灯 B", out)
        self.assertEqual(out.count("后续修改项不再列出"), 1)
        r2 = Report("u"); r2._emit = lambda *a: None
        r2.plan("x"); r2.error("e")
        self.assertIn("因错误未执行", r2.summary())

    def test_level_needs_save(self):
        from mmdkit.scope import level_needs_save, external_prefixes, map_package
        m = map_package("/Game/MMDKitTest/HH/Maps/L_V.L_V")
        self.assertEqual(m, "/Game/MMDKitTest/HH/Maps/L_V")
        self.assertEqual(external_prefixes(m)[0], "/Game/__ExternalActors__/MMDKitTest/HH/Maps/L_V/")
        self.assertFalse(level_needs_save([], ["/Game/Other/X"], m))
        self.assertTrue(level_needs_save([m], [], m))
        self.assertTrue(level_needs_save([], ["/Game/__ExternalActors__/MMDKitTest/HH/Maps/L_V/0/AB/XYZ"], m))
        self.assertFalse(level_needs_save([], ["/Game/__ExternalActors__/MMDKitTest/HH/Maps/L_V2/0/AB/XYZ"], m))

    def test_graph_signature(self):
        from mmdkit.graphsig import file_digest, graph_signature, graph_signature_digests, graph_signature_objects
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "b.py"); _w(f, "a = 1\n")
            s1 = graph_signature("rim", {"width_px": 3.0}, [f])
            self.assertEqual(s1, graph_signature_digests("rim", {"width_px": 3.0}, [("b.py", file_digest(f))]))
            self.assertEqual(s1, graph_signature("rim", {"width_px": 3.0}, [f]))
            self.assertNotEqual(s1, graph_signature("rim", {"width_px": 4.0}, [f]))
            self.assertNotEqual(s1, graph_signature("matte", {"width_px": 3.0}, [f]))
            _w(f, "a = 2\n")
            self.assertNotEqual(s1, graph_signature("rim", {"width_px": 3.0}, [f]))   # 构图代码变了 → 重建
        self.assertEqual(graph_signature_objects("x", {}, [file_digest]), graph_signature_objects("x", {}, [file_digest]))
        self.assertNotEqual(graph_signature_objects("x", {}, [file_digest]), graph_signature_objects("x", {}, [graph_signature]))


class _FakeMeta(type):
    def __getattr__(cls, name):          # unreal.SomeClass.some_static_fn / SomeEnum.VALUE → MagicMock
        from unittest import mock
        if name.startswith("__"):
            raise AttributeError(name)
        v = mock.MagicMock(); setattr(cls, name, v); return v


class FakeUnreal(type(sys)):
    """最小 unreal 替身：大写名字 → 各自独立的空类（可 isinstance），小写名字 → MagicMock"""
    def __getattr__(self, name):
        from unittest import mock
        v = _FakeMeta(name, (), {}) if name[:1].isupper() else mock.MagicMock()
        setattr(self, name, v)
        return v


def _fake_unreal():
    """安装 unreal 替身并清掉已导入的 mmdkit.ue.*，返回清理函数"""
    saved = {k: v for k, v in sys.modules.items() if k == "unreal" or k.startswith("mmdkit.ue")}
    for k in saved:
        del sys.modules[k]
    sys.modules["unreal"] = FakeUnreal("unreal")

    def restore():
        for k in [k for k in sys.modules if k == "unreal" or k.startswith("mmdkit.ue")]:
            del sys.modules[k]
        sys.modules.update(saved)
    return restore


class _Rep:
    def __init__(self): self.items = []
    def info(self, m): self.items.append(("info", m))
    def warn(self, m): self.items.append(("warn", m))
    def error(self, m): self.items.append(("error", m))
    def plan(self, m): pass
    def action(self, m): pass
    def error_many(self, *a, **k): pass
    def touch(self, o): pass
    @property
    def errors(self): return [m for l, m in self.items if l == "error"]
    @property
    def warnings(self): return [m for l, m in self.items if l == "warn"]


class TestCompileResult(unittest.TestCase):
    def test_phase1_crlf_graph_signature_is_recognized(self):
        restore = _fake_unreal()
        try:
            from mmdkit.graphsig import graph_signature_digests
            from mmdkit.ue import post
            params = {"enabled": True, "width_px": 3.0}
            phase1_crlf = graph_signature_digests("rim", params, [
                ("post.py", "5005f85bef4d7a63cfafda7b1e6c8c4135f80928"),
                ("matgraph.py", "3cc3425b555d9cf8ca0616d2ff089616f0e0e6eb"),
            ])
            self.assertIn(phase1_crlf, post._legacy_signatures("rim", params))
        finally:
            restore()

    def test_judge(self):
        from mmdkit.compile_result import check_recompile
        r = _Rep(); self.assertTrue(check_recompile(lambda: [], "M", r)); self.assertFalse(r.errors or r.warnings)
        r = _Rep(); self.assertTrue(check_recompile(lambda: (), "M", r))
        r = _Rep(); self.assertFalse(check_recompile(lambda: ["bad node"], "M", r)); self.assertEqual(len(r.errors), 1); self.assertIn("bad node", r.errors[0])
        r = _Rep(); self.assertFalse(check_recompile(lambda: None, "M", r)); self.assertTrue(r.warnings and not r.errors)
        r = _Rep(); self.assertFalse(check_recompile(lambda: 5, "M", r)); self.assertTrue(r.warnings)
        r = _Rep()
        def boom(): raise RuntimeError("x")
        self.assertFalse(check_recompile(boom, "M", r)); self.assertIn("RuntimeError", r.warnings[0])

    def _run_ue_paths(self, result, raises=False):
        """走 post._material 与 materials 用的 compile_and_check；返回 (签名是否写入, report)"""
        restore = _fake_unreal()
        try:
            from unittest import mock
            from mmdkit.ue import post, matgraph
            m = mock.MagicMock(); m.get_name.return_value = "M_T"
            def rec(_m):
                if raises: raise RuntimeError("boom")
                return result
            marks = []
            rep = _Rep()
            with mock.patch.object(post.MEL, "recompile_material", side_effect=rec), \
                 mock.patch.object(matgraph.MEL, "recompile_material", side_effect=rec), \
                 mock.patch.object(post, "mark_graph", side_effect=lambda *a, **k: marks.append(a)), \
                 mock.patch.object(post, "_graph_state", return_value=("SIG", None, "missing")):
                mat, ok = post._material("/Game/M", "k", {}, lambda p, pr, r: m, rep)
                post_marked = bool(marks)
                self.assertEqual(ok, post_marked)
                ok2 = matgraph.compile_and_check(m, rep)       # materials.py 的签名条件就是这个返回值
                self.assertEqual(ok, ok2)
            return post_marked, rep
        finally:
            restore()

    def test_signature_only_on_success(self):
        marked, rep = self._run_ue_paths([])
        self.assertTrue(marked); self.assertFalse(rep.errors)
        marked, rep = self._run_ue_paths(["err"])
        self.assertFalse(marked); self.assertTrue(rep.errors)
        marked, rep = self._run_ue_paths(None)
        self.assertFalse(marked); self.assertTrue(rep.warnings)
        marked, rep = self._run_ue_paths(None, raises=True)
        self.assertFalse(marked); self.assertTrue(rep.warnings)

    def test_materials_gate_uses_return_value(self):
        src = open(os.path.join(ROOT, "mmdkit", "ue", "materials.py"), encoding="utf-8").read()
        self.assertEqual(src.count("] = compile_and_check("), 2)             # 返回值记入 compiled，签名和挂槽都以它为准
        self.assertEqual(src.count("if compiled["), 2)


class TestCameraPlanVariables(unittest.TestCase):
    def test_existing_cameras_not_overwritten_by_audio(self):
        restore = _fake_unreal()
        try:
            from unittest import mock
            import unreal
            from mmdkit.ue import camera
            cam = unreal.CineCameraActor(); cam.get_actor_label = lambda: "Cam_A"; cam.get_folder_path = lambda: "MMDKit/Cameras"
            char = unreal.SkeletalMeshActor(); char.get_actor_transform = lambda: mock.MagicMock()
            cfgd = {"paths.camera_vmd": "x.vmd", "timing.fps": 60, "camera.vmd_fps": 30, "actors.cameras": ["Cam_A"],
                    "timing.frame_range": [0, 100], "actors.character": "C", "ue.sequence": "/Game/S/LS_X",
                    "paths.audio": __file__, "timing.audio_offset_frames": 0, "ue.animation": None}
            class Cfg:
                def get(self, k, d=None, *a): return cfgd.get(k, d)
                def require(self, k): return cfgd[k]
            sound = mock.MagicMock()
            with mock.patch.object(camera, "read_camera", return_value=([], False)), \
                 mock.patch.object(camera, "scaled_shots", return_value=[(0, 99)]), \
                 mock.patch.object(camera, "check_shots", return_value=[]), \
                 mock.patch.object(camera, "find_actor", return_value=char), \
                 mock.patch.object(camera, "actor_anchor", return_value=((0, 0, 0), (0, 0, 0), (1, 1, 1))), \
                 mock.patch.object(camera, "inspect_animation", return_value=dict(existing=True, anim=None)), \
                 mock.patch.object(camera, "calibrate", side_effect=lambda c, s, ch, ax, an, r: ax), \
                 mock.patch.object(camera, "_sound_duration", return_value=3.0), \
                 mock.patch.object(camera, "audio_section", return_value=(0, 100, 0)), \
                 mock.patch.object(camera.EAS, "get_all_level_actors", return_value=[cam]), \
                 mock.patch.object(camera.EAL, "does_asset_exist", return_value=True), \
                 mock.patch.object(camera.unreal, "load_asset", return_value=sound):
                p = camera.plan(Cfg(), _Rep())
            self.assertIsNotNone(p)
            self.assertIs(p["existing"]["Cam_A"], cam)             # 相机字典仍是相机字典，没有被音频资产覆盖
            self.assertIsInstance(p["existing"], dict)
            self.assertIsNotNone(p["audio"])
        finally:
            restore()


class _Obj:
    """get_editor_property 风格的简易替身"""
    def __init__(self, **kw): self.__dict__.update(kw)
    def get_editor_property(self, k): return self.__dict__[k]


class TestGround(unittest.TestCase):
    def test_validate_modes(self):
        from mmdkit.ground import validate_ground, TRACE_CHANNELS
        self.assertEqual(TRACE_CHANNELS, {"visibility": "ECC_VISIBILITY", "camera": "ECC_CAMERA"})
        g, e = validate_ground(None, True); self.assertTrue(e and g["mode"] is None)         # 开了接地影没写 mode → 错误
        g, e = validate_ground(None, False); self.assertEqual((e, g["mode"]), ([], "off"))
        self.assertTrue(validate_ground({"mode": "magic"})[1])
        self.assertEqual(validate_ground({"mode": "fixed_height", "z": 12})[0]["z"], 12.0)
        self.assertTrue(validate_ground({"mode": "fixed_height"})[1])
        self.assertTrue(validate_ground({"mode": "fixed_height", "z": True})[1])
        self.assertTrue(validate_ground({"mode": "actor"})[1])
        self.assertEqual(validate_ground({"mode": "actor", "actor": "SM_Floor"})[0]["actor"], {"label": "SM_Floor"})
        t, e = validate_ground({"mode": "trace"}); self.assertEqual(e, []); self.assertEqual(t["max_distance_cm"], 1000.0)
        self.assertTrue(validate_ground({"mode": "trace", "channel": "weird"})[1])
        self.assertTrue(validate_ground({"mode": "trace", "max_jump_cm": -1})[1])
        self.assertTrue(validate_ground({"mode": "off", "bogus": 1})[1])

    def test_unique(self):
        from mmdkit.ground import check_unique
        self.assertIsNone(check_unique(1, {"label": "A"}))
        self.assertIn("没有匹配", check_unique(0, {"label": "A"}))
        self.assertIn("303", check_unique(303, {"label_regex": "road"}))

    def test_parse_hit_and_summary(self):
        from mmdkit.ground import parse_hit, trace_summary
        P = lambda x, y, z: _Obj(x=x, y=y, z=z)
        hit = _Obj(blocking_hit=True, impact_point=P(1, 2, 3.5), hit_actor="A")
        self.assertEqual(parse_hit(hit)[:2], (True, (1, 2, 3.5)))
        self.assertEqual(parse_hit((True, hit))[:2], (True, (1, 2, 3.5)))
        self.assertFalse(parse_hit(None)[0]); self.assertFalse(parse_hit((False, hit))[0])
        self.assertFalse(parse_hit(_Obj(blocking_hit=False))[0]); self.assertFalse(parse_hit(object())[0])
        errs, warns = trace_summary([0, 2, 4], {0: 0.0, 2: 1.0, 4: 2.0}, 30); self.assertEqual((errs, warns), ([], []))
        errs, _ = trace_summary([0, 2, 4], {0: 0.0, 2: None, 4: 2.0}, 30); self.assertEqual(len(errs), 1)   # 未命中 → 错误，不顶替
        errs, warns = trace_summary([0, 2, 4], {0: 0.0, 2: 80.0, 4: 1.0}, 30); self.assertEqual(errs, []); self.assertEqual(len(warns), 1)

    def test_config_requires_ground_when_contact_shadow_on(self):
        with tempfile.TemporaryDirectory() as d:
            for with_ground, expect in ((False, True), (True, False)):
                p = os.path.join(d, "p.toml")
                _w(p, '[project]\nname = "t"\n[paths]\npmx = "x.pmx"\n[ue]\ncontent_root = "/Game/T"\nskeletal_mesh = "/Game/T/M"\nsequence = "/Game/T/S"\n'
                       '[actors]\ncharacter = { label = "C" }\ncameras = ["Cam_A"]\n' + ('[ground]\nmode = "fixed_height"\nz = 0.0\n' if with_ground else '')
                       + '[timing]\nfps = 30\n[style]\nprofiles = ["mmd_game_example"]\n')
                r = validate(load_project(p, style_dirs=[os.path.join(ROOT, "styles")]), Report("t"))
                self.assertEqual(any("ground" in e for e in r.errors), expect, r.errors)

    def test_plan_rejects_ambiguous_or_missing_floor(self):
        restore = _fake_unreal()
        try:
            from unittest import mock
            from mmdkit.ue import post
            C = {"enabled": True}
            def run(n, ground):
                class Cfg:
                    def get(self, k, d=None, *a): return ground if k == "ground" else d
                rep = _Rep()
                fl = []
                for _i in range(n):
                    a = mock.MagicMock(); a.get_actor_bounds.return_value = (_Obj(z=10.0), _Obj(z=2.0)); fl.append(a)
                with mock.patch.object(post, "find_actors", return_value=fl):
                    g = post._resolve_ground(Cfg(), C, None, rep)
                return g, rep
            g, rep = run(303, {"mode": "actor", "actor": {"label_regex": "road"}}); self.assertIsNone(g); self.assertIn("303", rep.errors[0])
            g, rep = run(0, {"mode": "actor", "actor": "SM_None"}); self.assertIsNone(g); self.assertTrue(rep.errors)
            g, rep = run(1, {"mode": "actor", "actor": "SM_Floor"}); self.assertEqual(g["mode"], "actor"); self.assertFalse(rep.errors)
            g, rep = run(0, None); self.assertIsNone(g); self.assertTrue(rep.errors)          # 没写 mode 不猜
            g, rep = run(0, {"mode": "off"}); self.assertEqual(g["mode"], "off"); self.assertFalse(rep.errors)
            g, rep = run(0, {"mode": "fixed_height", "z": 5}); self.assertEqual(g["z"], 5.0)
        finally:
            restore()

    def test_trace_ignore_list_is_built_once(self):
        restore = _fake_unreal()
        try:
            from unittest import mock
            from mmdkit.ue import post
            char = mock.MagicMock()
            marking = mock.MagicMock(); marking.get_actor_label.return_value = "Road_Marking_1"
            road = mock.MagicMock(); road.get_actor_label.return_value = "Road_1"
            eas = mock.MagicMock(); eas.get_all_level_actors.return_value = [marking, road]
            g = {"exclude_label_regex": "(?i)marking"}
            with mock.patch.object(post, "EAS", eas):
                self.assertEqual(post._trace_ignore_actors(g, char), [char, marking])
                self.assertEqual(post._trace_ignore_actors(g, char), [char, marking])
            eas.get_all_level_actors.assert_called_once()
        finally:
            restore()


class TestPhase2Pure(unittest.TestCase):
    def test_profile_value_comparison(self):
        restore = _fake_unreal()
        try:
            from mmdkit.ue.materials import _editor_value_matches
            class Color:
                r, g, b, a = 0.1, 0.2, 0.3, 0.4
            self.assertTrue(_editor_value_matches(Color(), [0.1, 0.2, 0.3, 0.4]))
            self.assertFalse(_editor_value_matches(Color(), [0.1, 0.2, 0.31, 0.4]))
            self.assertTrue(_editor_value_matches(1.0, 1.0))
            self.assertTrue(_editor_value_matches(True, True))
        finally:
            restore()

    def test_phase2_crlf_master_signature_is_recognized(self):
        restore = _fake_unreal()
        try:
            from mmdkit.graphsig import graph_signature_digests
            from mmdkit.ue import materials
            payload = {"master": {"name": "M_Test"}, "usages": ["MORPH"]}
            phase2_crlf = graph_signature_digests("master", payload, [
                ("materials.py", "6835f1e6dc58ae689e36341c16fa86dc519574ab"),
                ("matgraph.py", "3cc3425b555d9cf8ca0616d2ff089616f0e0e6eb"),
            ])
            _current, legacy = materials._material_graph_signatures("master", "toon", payload)
            self.assertIn(phase2_crlf, legacy)
        finally:
            restore()

    def test_unchanged_mpc_and_toon_profile_do_not_save(self):
        restore = _fake_unreal()
        try:
            from types import SimpleNamespace
            from unittest import mock
            from mmdkit.ue import materials

            class Props:
                def __init__(self, **values): self.values, self.sets = values, 0
                def get_editor_property(self, name): return self.values[name]
                def set_editor_property(self, name, value): self.values[name] = value; self.sets += 1

            colors = {
                "HeadCenter": (0, 0, 140, 0),
                "HeadFront": (1, 0, 0, 0),
                "KeyDir": (0, 0, 1, 0),
            }
            params = [Props(parameter_name=name, default_value=SimpleNamespace(r=v[0], g=v[1], b=v[2], a=v[3]))
                      for name, v in colors.items()]
            mpc = Props(vector_parameters=params); mpc.get_name = lambda: "MPC_Test"
            cfg = mock.MagicMock()
            cfg.require.return_value = "/Game/M"
            cfg.get.side_effect = lambda key, default=None, *args: "T" if key == "ue.asset_prefix" else default
            with mock.patch.object(materials.EAL, "does_asset_exist", return_value=True), \
                 mock.patch.object(materials, "load_or_create", return_value=mpc), \
                 mock.patch.object(materials, "save") as save_mock:
                materials.make_mpc(cfg, _Rep())
                save_mock.assert_not_called()
                self.assertEqual(mpc.sets, 0)

            curve = Props(); curve.get_path_name = lambda: "/Game/M/CL_Test"
            ramp = Props(external_curve=curve)
            settings = Props(diffuse_ramp=ramp, specular_ramp=Props(external_curve=None))
            tp = Props(settings=settings); tp.get_name = lambda: "TP_Test"
            master = {"name": "M_Test", "toon": {"diffuse_ramp": "test"}}
            with mock.patch.object(materials.EAL, "does_asset_exist", return_value=True), \
                 mock.patch.object(materials, "load_or_create", return_value=tp), \
                 mock.patch.object(materials, "save") as save_mock:
                materials.make_toon_profile(cfg, master, {"test": curve}, _Rep())
                save_mock.assert_not_called()
                self.assertEqual(tp.sets, 0)
        finally:
            restore()

    def test_material_usage(self):
        from unittest import mock
        from mmdkit.material_usage import needed_usages, ensure_usages
        self.assertEqual(needed_usages([]), ["MATUSAGE_SKELETAL_MESH"])
        self.assertEqual(needed_usages(["smile"]), ["MATUSAGE_SKELETAL_MESH", "MATUSAGE_MORPH_TARGETS"])
        enum = _Obj(MATUSAGE_SKELETAL_MESH=0, MATUSAGE_MORPH_TARGETS=5)
        state = set()
        class MEL:
            @staticmethod
            def has_material_usage(m, u): return u in state
            @staticmethod
            def set_base_material_usage(m, u, value=True): state.add(u)
        mat = mock.MagicMock(); mat.get_name.return_value = "M"
        rep = _Rep()
        self.assertEqual(ensure_usages(MEL, enum, needed_usages(["x"]), mat, rep), ["MATUSAGE_SKELETAL_MESH", "MATUSAGE_MORPH_TARGETS"])
        self.assertEqual(ensure_usages(MEL, enum, needed_usages(["x"]), mat, rep), [])           # 已有 → 不重复设置
        self.assertFalse(rep.errors)
        class Bad(MEL):
            @staticmethod
            def set_base_material_usage(m, u, value=True): pass                                  # 设置了但读回仍为关
        rep = _Rep(); ensure_usages(Bad, _Obj(MATUSAGE_SKELETAL_MESH=9), ["MATUSAGE_SKELETAL_MESH"], mat, rep); self.assertTrue(rep.errors)
        rep = _Rep(); ensure_usages(MEL, _Obj(), ["MATUSAGE_MORPH_TARGETS"], mat, rep); self.assertTrue(rep.errors)   # 枚举缺失

    def test_failed_compile_never_reaches_mesh(self):
        from mmdkit.compile_result import gate_slot_assignment
        from mmdkit.ledger import Ledger
        from mmdkit.report import FlowError
        self.assertTrue(gate_slot_assignment({"M_A": True, "M_B": True}, _Rep()))
        for bad in (False, None):
            rep = Report("t"); self.assertFalse(gate_slot_assignment({"M_A": True, "M_B": bad}, rep)); self.assertIn("M_B", rep.errors[0])
        # 失败清理：编译失败 → 抛错 → 本轮新建的资产按反序删除，没有挂槽
        deleted, assigned = [], []
        rep = Report("t")
        with self.assertRaises(FlowError):
            with Ledger(rep, "材质") as L:
                L.created("母材质 M_B", lambda: deleted.append("M_B")); L.created("母材质 M_A", lambda: deleted.append("M_A"))
                gate_slot_assignment({"M_A": True, "M_B": False}, rep)
                rep.raise_if_errors("材质（母材质编译）")
                assigned.append("slots")
        self.assertEqual((deleted, assigned), (["M_A", "M_B"], []))

    def test_materials_source_order(self):
        src = open(os.path.join(ROOT, "mmdkit", "ue", "materials.py"), encoding="utf-8").read()
        self.assertLess(src.index("ensure_usages(MEL, unreal.MaterialUsage, usages, mat, report)      # 最终"), src.index("compiled[m[\"name\"]] = compile_and_check(mat"))
        self.assertLess(src.index("gate_slot_assignment(compiled, report)"), src.index("assign_slots(cfg, plan, mi, mio, report, sm)"))
        self.assertNotIn("set_material_usage_override", src)                    # 只改母材质，实例继承

    def test_importsig(self):
        from mmdkit.importsig import fingerprint, text_fingerprint, should_skip
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "a.png"); _w(f, "x")
            a = fingerprint([f], dict(kind="color"))
            self.assertEqual(a, fingerprint([f], dict(kind="color")))
            self.assertNotEqual(a, fingerprint([f], dict(kind="normal")))          # 设置变 → 指纹变
            _w(f, "y"); self.assertNotEqual(a, fingerprint([f], dict(kind="color")))   # 内容变 → 指纹变
            os.utime(f, (1, 1)); self.assertEqual(fingerprint([f], dict(kind="color")), fingerprint([f], dict(kind="color")))   # 不看时间戳
        self.assertNotEqual(text_fingerprint("a"), text_fingerprint("b"))
        self.assertTrue(should_skip("s", "s", True, True))
        self.assertFalse(should_skip("s", "s", True, False))     # 读回不一致
        self.assertFalse(should_skip(None, "s", True)); self.assertFalse(should_skip("s", "s", False)); self.assertFalse(should_skip("s", "t", True))

    def test_world_partition_only_managed(self):
        from mmdkit.wp import pick_managed, desc_info
        infos = [dict(guid=i, label=l, cls="X", spatial=False, layers=[]) for i, l in enumerate(["Cam_A", "Cam_B", "Tree_1", "Tree_2"])]
        infos[1]["layers"] = ["DL_Foo"]
        guids, warns = pick_managed(infos, {"Cam_A", "Cam_B"}, loaded_labels={"Cam_A"})
        self.assertEqual(guids, [1]); self.assertEqual(len(warns), 1)                # 只请求受管且未加载的；不碰 Tree
        self.assertEqual(pick_managed(infos, set())[0], [])
        d = desc_info(_Obj(guid="g", label="L", native_class=None, is_spatially_loaded=True, data_layer_assets=None))
        self.assertEqual((d["guid"], d["label"], d["layers"]), ("g", "L", []))

    def test_vsm_overlap(self):
        from mmdkit.vsm import overlapping_lights, report_overlap
        L = lambda n, x, r, c=True: dict(label=n, type="PointLight", pos=(x, 0, 0), radius=r, cast_shadows=c)
        lights = [L("near", 0, 300), L("far", 5000, 300), L("nocast", 0, 300, False), L("big", 100, 1000)]
        mx, ranked = overlapping_lights(lights, [(0, 0, 0), (200, 0, 0)])
        self.assertEqual(mx, 2); self.assertEqual([l["label"] for l, _ in ranked], ["big", "near"])
        rep = _Rep(); report_overlap(lights, [(0, 0, 0)], 2, rep); self.assertTrue(rep.warnings and "big" in rep.warnings[0])
        rep = _Rep(); report_overlap(lights, [(0, 0, 0)], 5, rep); self.assertFalse(rep.warnings)    # 低于阈值只是信息
        rep = _Rep(); report_overlap([], [(0, 0, 0)], 2, rep); self.assertFalse(rep.warnings)

    def test_shader_log_classes(self):
        from mmdkit.shader_log import classify_line, classify_log
        self.assertEqual(classify_line("LogD3D12RHI: Waited for PSO creation for 100.000000ms"), "first_preview")
        self.assertEqual(classify_line("LogPSOHitching: Encountered 300 PSO creation hitches so far"), "first_preview")
        self.assertEqual(classify_line("LogRenderer: 光线追踪PSO尚未就绪，正在使用回退功能。"), "fallback")
        self.assertEqual(classify_line("LogMaterial: Warning: Failed to compile Material /Game/M"), "failure")
        self.assertEqual(classify_line("LogShaderCompilers: Display: Total thread time: 3.281 s"), None)
        res = classify_log(["Waited for PSO creation", "Waited for PSO creation", "Failed to compile Material X", "other"])
        self.assertEqual((res["first_preview"][0], res["failure"][0]), (2, 1)); self.assertNotIn("fallback", res)

    def test_shader_log_vsm_and_self_lines(self):
        from mmdkit.shader_log import classify_line, report_log
        vsm = "[2026.10.18-04.22.36:484][657]LogRenderer: Warning: [VSM]一次通过投影最大灯光溢出。如果你发现阴影瑕疵，请减少每个像素的局部光线量"
        self.assertEqual(classify_line(vsm), "vsm_overflow")
        # 本工具自己写进 UE 日志的行（VSM 提示文字、PSO 样本）不能被再次分类（2026-10-18 preflight 实测日志）
        own = ("LogPython: Warning: [MMDKit:preflight] ⚠ VSM 诊断：…若日志出现「[VSM]一次通过投影最大灯光溢出」，可选：…",
               "LogPython: [MMDKit:preflight] 可恢复回退：…（11 条；样本：LogRenderer: 光线追踪PSO尚未就绪，正在使用回退功能。）")
        for ln in own:
            self.assertIsNone(classify_line(ln))
        rep = _Rep(); res = report_log([vsm, "LogRenderer: 光线追踪PSO尚未就绪，正在使用回退功能。", *own], rep)
        self.assertEqual((res["vsm_overflow"][0], res["fallback"][0]), (1, 1))
        self.assertTrue(rep.warnings and "VSM" in rep.warnings[0])

    def test_check_usages_readonly(self):
        from mmdkit.material_usage import check_usages, SKELETAL, MORPH
        class E: MATUSAGE_SKELETAL_MESH = "sk"; MATUSAGE_MORPH_TARGETS = "mt"
        class M:
            def __init__(s, on): s.on = set(on); s.sets = 0
            def get_name(s): return "M_X"
        class Mel:
            def has_material_usage(s, m, u): return u in m.on
            def set_base_material_usage(s, m, u): m.sets += 1
        m = M(["sk", "mt"]); rep = _Rep()
        self.assertEqual(check_usages(Mel(), E, [SKELETAL, MORPH], m, rep), []); self.assertFalse(rep.errors)
        m = M(["sk"]); rep = _Rep()
        self.assertEqual(check_usages(Mel(), E, [SKELETAL, MORPH], m, rep), [MORPH]); self.assertTrue(rep.errors)
        self.assertEqual(m.sets, 0)                                                  # 只读：不设置

    def test_preflight_masters_include_outline(self):
        src = open(os.path.join(ROOT, "mmdkit", "ue", "preflight.py"), encoding="utf-8").read()
        self.assertIn("_Outline", src); self.assertIn("check_usages(MEL, unreal.MaterialUsage", src)
        self.assertIn("：纹理流送 ", src); self.assertIn("：输出格式 ", src)

    def test_render_cfg(self):
        from mmdkit.render_cfg import motion_blur_amount, custom_range, TEXTURE_STREAMING
        self.assertAlmostEqual(motion_blur_amount(90), 0.25); self.assertAlmostEqual(motion_blur_amount(180), 0.5)
        with self.assertRaises(ValueError): motion_blur_amount(400)
        self.assertEqual(custom_range(10, 13, [0, 100]), (10, 13))                    # 结束帧不包含：[10,13) 共 3 帧
        self.assertEqual(custom_range(10, 13, [0, 100], end_inclusive=True), (10, 12))
        for bad in ((13, 13), (14, 13), (-1, 5), (5, 101), (1.5, 3)):
            with self.assertRaises(ValueError): custom_range(bad[0], bad[1], [0, 100])
        self.assertEqual(TEXTURE_STREAMING["disabled"], "DISABLED"); self.assertEqual(TEXTURE_STREAMING["fully_load"], "FULLY_LOAD")
        from mmdkit.render_cfg import motion_blur_current
        self.assertTrue(motion_blur_current(True, 0.25, 0.25)); self.assertFalse(motion_blur_current(False, 0.25, 0.25))
        self.assertFalse(motion_blur_current(True, 0.5, 0.25)); self.assertFalse(motion_blur_current(True, None, 0.25))
        src = open(os.path.join(ROOT, "mmdkit", "ue", "render.py"), encoding="utf-8").read()
        self.assertIn("if cams_changed:", src)
        self.assertIn("fac_cls() if fac_cls else None", src)
        self.assertIn('SoftObjectPath(p["seq_path"])', src)                         # 序列写完整对象路径（包路径软引用解析为 None，UE 实测）
        pf = open(os.path.join(ROOT, "mmdkit", "ue", "preflight.py"), encoding="utf-8").read()
        self.assertIn("load_asset_blocking(S.conv_soft_obj_path_to_soft_obj_ref", pf)
        self.assertIn("check_orphan_bindings(seq, report)", pf)                    # 孤儿组件绑定只读检测（UE 实测 6 个）                       # 5.8 无 MoviePipelineQueueFactory 时不传工厂（UE 实测可建）                                      # 相机没变时不保存关卡（2026-10-18 render 实测）

    def test_p3_structure(self):
        src = open(os.path.join(ROOT, "mmdkit", "ue", "materials.py"), encoding="utf-8").read()
        self.assertIn("inst_current(existing_i", src); self.assertIn("if changed or overlay_changed:", src)
        self.assertIn("sigs, verify, skipped", src)


# ---------------------------------------------------------------------------------------------
# 角色导入检查（FBX 读取 + 通用规则 + 材质槽对应）。UE 部分（mmdkit/ue/character.py）只做结构检查，没在 UE 里跑过
# ---------------------------------------------------------------------------------------------
import struct as _struct                                                                              # noqa: E402
import subprocess as _subprocess                                                                      # noqa: E402

from mmdkit import charcheck                                                                          # noqa: E402
from mmdkit.fbxinfo import read_fbx, FbxError, KTIME_PER_SEC                                          # noqa: E402
from mmdkit.naming import norm_slot, map_slots                                                        # noqa: E402


def _run_cli(*args):
    """跑 tools/ 下的脚本。子进程固定用 UTF-8，免得中文 Windows 打印成 GBK"""
    return _subprocess.run([sys.executable, *args], capture_output=True, text=True, encoding="utf-8",
                           env=dict(os.environ, PYTHONUTF8="1"))


def _enc_prop(p):
    if isinstance(p, bool): return b"C" + _struct.pack("<B", p)
    if isinstance(p, int):
        return b"L" + _struct.pack("<q", p) if abs(p) > 2 ** 31 - 1 else b"I" + _struct.pack("<i", p)
    if isinstance(p, float): return b"D" + _struct.pack("<d", p)
    if isinstance(p, str):
        b = p.encode(); return b"S" + _struct.pack("<I", len(b)) + b
    if isinstance(p, tuple) and p[0] == "arr":
        return b"i" + _struct.pack("<III", p[1], 0, 4 * p[1]) + b"\0" * (4 * p[1])
    raise TypeError(p)


def _node_bytes(node, base, big):
    name, props, kids = node
    pb = b"".join(_enc_prop(p) for p in props)
    hdr = 25 if big else 13
    nb = name.encode()
    start = base + hdr + len(nb) + len(pb)
    kb, cur = b"", start
    if kids:
        for k in kids:
            kk = _node_bytes(k, cur, big); kb += kk; cur += len(kk)
        kb += b"\0" * hdr
    return _struct.pack("<QQQB" if big else "<IIIB", start + len(kb), len(props), len(pb), len(nb)) + nb + pb + kb


def make_fbx(path, bones=("Hips", "Head"), materials=("mat_a", "mat_b"), shapes=0, anim_s=2.0, time_mode=6, skin=True,
             version=7400, creator="UnitTest (fake)", curves=True, stacks=1, meshes=1):
    big = version >= 7500
    P = lambda *a: ("P", list(a), [])
    objs, i = [], 100
    for b in bones:
        i += 1; objs.append(("Model", [i, b + "\x00\x01Model", "LimbNode"], []))
    for m in range(meshes):
        i += 1; objs.append(("Model", [i, f"mesh{m}\x00\x01Model", "Mesh"], []))
    for m in materials:
        i += 1; objs.append(("Material", [i, m + "\x00\x01Material", ""], []))
    for _ in range(meshes):
        i += 1; objs.append(("Geometry", [i, "g\x00\x01Geometry", "Mesh"], []))
    for _ in range(shapes):
        i += 1; objs.append(("Geometry", [i, "s\x00\x01Geometry", "Shape"], []))
    if skin:
        i += 1; objs.append(("Deformer", [i, "skin\x00\x01Deformer", "Skin"], []))
        for _ in bones:
            i += 1; objs.append(("Deformer", [i, "c\x00\x01SubDeformer", "Cluster"], []))
    for s in range(stacks):
        i += 1
        objs.append(("AnimationStack", [i, f"Take{s}\x00\x01AnimStack", ""],
                     [("Properties70", [], [P("LocalStart", "KTime", "Time", "", 0), P("LocalStop", "KTime", "Time", "", int(anim_s * KTIME_PER_SEC))])]))
    if curves and stacks:
        for _ in range(3):
            i += 1; objs.append(("AnimationCurveNode", [i, "n\x00\x01AnimCurveNode", ""], []))
            i += 1; objs.append(("AnimationCurve", [i, "c\x00\x01AnimCurve", ""], []))
    gs = ("GlobalSettings", [], [("Properties70", [], [P("UpAxis", "int", "Integer", "", 1), P("UpAxisSign", "int", "Integer", "", 1),
                                                       P("FrontAxis", "int", "Integer", "", 2), P("FrontAxisSign", "int", "Integer", "", 1),
                                                       P("UnitScaleFactor", "double", "Number", "", 100.0),
                                                       P("TimeMode", "enum", "", "", time_mode), P("CustomFrameRate", "double", "Number", "", 30.0)])])
    tops = [("Creator", [creator], []), gs, ("Objects", [], objs)]
    data = b"Kaydara FBX Binary  \x00\x1a\x00" + _struct.pack("<I", version)
    for t in tops:
        data += _node_bytes(t, len(data), big)
    data += b"\0" * (25 if big else 13)
    with open(path, "wb") as fh:
        fh.write(data)
    return path


class _CR:
    """check_fbx 用的最小 Report 之外的简写：返回 (errors, warnings, infos)"""
    @staticmethod
    def run(info, **kw):
        r = Report("t"); charcheck.check_fbx(info, r, **kw)
        return r


class TestCharacterImport(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.f = os.path.join(self.d, "a.fbx")

    def test_read_basic(self):
        make_fbx(self.f, bones=("Hips", "足.L", "Head"), materials=("m1", "m2.001"), shapes=2, anim_s=3.0)
        i = read_fbx(self.f)
        self.assertEqual(i["version"], 7400)
        self.assertEqual(i["creator"], "UnitTest (fake)")
        self.assertEqual((i["up_axis"], i["up_sign"], i["front_axis"], i["unit_scale"]), ("Y", 1, "Z", 100.0))
        self.assertEqual(i["fps"], 30.0)
        self.assertEqual(i["bones"], ["Hips", "足.L", "Head"])
        self.assertEqual(i["materials"], ["m1", "m2.001"])
        self.assertEqual((i["geometry"]["mesh"], i["geometry"]["shape"]), (1, 2))
        self.assertEqual(i["deformers"]["Skin"], 1)
        self.assertEqual(i["deformers"]["Cluster"], 3)
        self.assertAlmostEqual(i["anim_stacks"][0]["length_s"], 3.0, places=6)
        self.assertEqual((i["curve_nodes"], i["curves"]), (3, 3))

    def test_time_modes(self):
        for mode, fps in ((3, 60.0), (6, 30.0), (10, 25.0), (11, 24.0), (14, 30.0)):
            make_fbx(self.f, time_mode=mode)
            self.assertEqual(read_fbx(self.f)["fps"], fps, mode)

    def test_version_7500_64bit_offsets(self):
        make_fbx(self.f, version=7500, bones=("A", "B", "C"))
        i = read_fbx(self.f)
        self.assertEqual((i["version"], i["bones"]), (7500, ["A", "B", "C"]))

    def test_rejects_bad_files(self):
        _w(self.f, "; FBX 7.4.0 project file\n")
        with self.assertRaisesRegex(FbxError, "ASCII"):
            read_fbx(self.f)
        _w(self.f, "not an fbx at all, just text")
        with self.assertRaisesRegex(FbxError, "不是二进制 FBX"):
            read_fbx(self.f)
        make_fbx(self.f)
        data = open(self.f, "rb").read()
        with open(self.f, "wb") as fh:
            fh.write(data[:len(data) // 2])
        with self.assertRaises(FbxError):
            read_fbx(self.f)

    def test_good_fbx_has_no_errors(self):
        make_fbx(self.f, bones=("センター", "頭", "目_L", "目_R"), materials=("a", "b"), anim_s=2.0)
        r = _CR.run(read_fbx(self.f), fps=30, seq_frames=60, bones_cfg={"head": "頭", "eyes": [["目_L", "目_R"]]},
                    pmx_names=["a", "b"])
        self.assertEqual(r.errors, [], r.errors)
        self.assertEqual(r.warnings, [], r.warnings)

    def test_bone_roles(self):
        make_fbx(self.f, bones=("Hips", "足首.L", "足首.R"))
        i = read_fbx(self.f)
        r = _CR.run(i, bones_cfg={"feet": [["足首_L", "足首_R"], ["左足首", "右足首"]]})
        self.assertEqual(r.errors, [])
        self.assertTrue(any("只有在" in w and "feet" in w for w in r.warnings), r.warnings)     # 只有换名后才对得上 → 警告，不静默
        r = _CR.run(i, bones_cfg={"head": "頭"})
        self.assertTrue(any("[bones].head" in e for e in r.errors), r.errors)
        make_fbx(self.f, bones=("Hips", "Hips"))
        r = _CR.run(read_fbx(self.f))
        self.assertTrue(any("重名的骨骼" in e for e in r.errors), r.errors)

    def test_candidate_groups(self):
        self.assertEqual(charcheck.candidate_groups("頭"), [["頭"]])
        self.assertEqual(charcheck.candidate_groups(["a", "b"]), [["a", "b"]])
        self.assertEqual(charcheck.candidate_groups([["a", "b"], ["c"]]), [["a", "b"], ["c"]])
        self.assertEqual(charcheck.candidate_groups(""), [])

    def test_morph_rule(self):
        make_fbx(self.f, shapes=0)
        i = read_fbx(self.f)
        self.assertEqual(_CR.run(i).errors, [])
        r = _CR.run(i, opts=dict(charcheck.DEFAULTS, require_morphs=True))
        self.assertTrue(any("require_morphs" in e for e in r.errors), r.errors)
        make_fbx(self.f, shapes=3)
        self.assertEqual(_CR.run(read_fbx(self.f), opts=dict(charcheck.DEFAULTS, require_morphs=True)).errors, [])

    def test_short_animation(self):
        make_fbx(self.f, anim_s=1.0)                     # 30 帧
        i = read_fbx(self.f)
        r = _CR.run(i, fps=30, seq_frames=90)
        self.assertEqual(r.errors, [])
        self.assertTrue(any("短约 60 帧" in w and "定格" in w for w in r.warnings), r.warnings)
        r = _CR.run(i, fps=30, seq_frames=90, hold_last_frame=False)
        self.assertTrue(any("不再有动画" in w for w in r.warnings), r.warnings)
        r = _CR.run(i, fps=30, seq_frames=90, opts=dict(charcheck.DEFAULTS, short_animation="error"))
        self.assertTrue(any("短约" in e for e in r.errors), r.errors)
        r = _CR.run(i, fps=30, seq_frames=30)            # 恰好一样长：不提示
        self.assertFalse([w for w in r.warnings if "短约" in w])

    def test_fps_mismatch_warns(self):
        make_fbx(self.f, time_mode=3)                    # 60
        r = _CR.run(read_fbx(self.f), fps=30)
        self.assertTrue(any("帧率 60" in w for w in r.warnings), r.warnings)

    def test_missing_skin_animation_curves(self):
        make_fbx(self.f, skin=False)
        self.assertTrue(any("没有蒙皮" in e for e in _CR.run(read_fbx(self.f)).errors))
        make_fbx(self.f, stacks=0)
        self.assertTrue(any("没有动画" in e for e in _CR.run(read_fbx(self.f), expect_animation=True).errors))
        self.assertEqual(_CR.run(read_fbx(self.f), expect_animation=False).errors, [])
        make_fbx(self.f, curves=False)
        self.assertTrue(any("没有曲线" in e for e in _CR.run(read_fbx(self.f)).errors))
        make_fbx(self.f, stacks=2)
        self.assertTrue(any("2 段动画" in w for w in _CR.run(read_fbx(self.f)).warnings))

    def test_leaf_bone_hint_is_heuristic(self):
        make_fbx(self.f, bones=("Hips", "Hips_end"))
        r = _CR.run(read_fbx(self.f))
        self.assertTrue(any("_end" in w and "启发式" in w for w in r.warnings), r.warnings)

    def test_slot_mapping_against_pmx(self):
        pmx = ["body 1", "face", "face"]                      # 含重名
        r = Report("t"); m = charcheck.check_slots(["body-1", "face", "face.001"], pmx, r)
        self.assertEqual(r.errors, [])
        self.assertEqual(sorted(m.values()), [0, 1, 2])
        self.assertTrue(any(".001" in x for _, x in r.items))
        r = Report("t"); charcheck.check_slots(["body-1", "oops"], pmx, r)
        self.assertTrue(any("对不上 PMX" in e for e in r.errors), r.errors)
        r = Report("t"); charcheck.check_slots(["body-1", "face", "zzz"], pmx, r, slot_order_fallback=True)
        self.assertEqual(r.errors, [])
        self.assertTrue(any("slot_order_fallback" in w for w in r.warnings))
        r = Report("t"); self.assertIsNone(charcheck.check_slots(["a"], None, r))
        self.assertEqual(r.errors, [])

    def test_naming_rules_unchanged(self):
        # 这些行为原来在 materials._norm_slot / slot_mapping 里，搬到 naming.py 后必须一样
        self.assertEqual(norm_slot("40_0002-eye-MZ.001"), norm_slot("40_0002 eye MZ"))
        self.assertEqual(norm_slot("Body_001"), "body")
        self.assertEqual(norm_slot("髪 A"), "髪a")
        self.assertEqual(map_slots(["b", "a.001", "a"], [("a", 10), ("a", 11), ("b", 12)]), {0: 12, 2: 10, 1: 11})
        src = open(os.path.join(ROOT, "mmdkit", "ue", "materials.py"), encoding="utf-8").read()
        self.assertIn("from ..naming import", src)
        self.assertNotIn("def _norm_slot", src)

    def test_options_validation(self):
        o, e = charcheck.options({})
        self.assertEqual((o, e), (charcheck.DEFAULTS, []))
        o, e = charcheck.options({"short_animation": "error", "require_morphs": True, "fbx": "x.fbx"})
        self.assertEqual((o["short_animation"], o["require_morphs"], o["fbx"], e), ("error", True, "x.fbx", []))
        _, e = charcheck.options({"short_animation": "maybe", "require_morphs": "yes", "fbx": 3, "bogus": 1})
        self.assertEqual(len(e), 4, e)

    def test_ue_character_module_is_read_only(self):
        src = open(os.path.join(ROOT, "mmdkit", "ue", "character.py"), encoding="utf-8").read()
        for bad in ("set_editor_property", "save_", "delete_", "create_asset", "import_asset", "destroy", ".remove(",
                    "spawn_", "rename_", "ensure_writable"):
            self.assertNotIn(bad, src, f"character.py 是只读步骤，不应出现 {bad}")
        run = open(os.path.join(ROOT, "scripts", "ue_run.py"), encoding="utf-8").read()
        self.assertIn('"character"', run)

    def test_cli(self):
        make_fbx(self.f, bones=("Hips", "Head"))
        cli = os.path.join(ROOT, "tools", "check_fbx.py")
        ok = _run_cli(cli, self.f)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        out = os.path.join(self.d, "s.json")
        _run_cli(cli, self.f, "--json", out)
        self.assertEqual(json.load(open(out, encoding="utf-8"))["bones"], ["Hips", "Head"])
        _w(os.path.join(self.d, "bad.fbx"), "; FBX ascii")
        bad = _run_cli(cli, os.path.join(self.d, "bad.fbx"))
        self.assertEqual(bad.returncode, 1)
        none = _run_cli(cli)
        self.assertEqual(none.returncode, 2)



class Ue58Tests(unittest.TestCase):
    """UE 5.8 扩展：图案、按镜头关键帧、风格检查、旧风格不受影响"""

    def test_patterns_tile_and_get_darker(self):
        from mmdkit import patterns
        for k in patterns.HATCH:
            n = 64; px = patterns.hatch(k, n, 4); self.assertEqual(len(px), n * n)
            mean = [sum(p[c] for p in px) for c in range(4)]
            self.assertEqual(mean, sorted(mean, reverse=True), k)                 # R 最亮 → A 最暗
            step = max(abs(px[y * n][1] - px[y * n + n - 1][1]) for y in range(n)); inner = max(abs(px[y * n + 5][1] - px[y * n + 4][1]) for y in range(n))
            self.assertLessEqual(step, inner + 2, k)                              # 左右接缝不比图案内部的跳变大
        v = [p[0] for p in patterns.noise(32, 4, 2)]; self.assertEqual((min(v), max(v)), (0, 255))
        for k in patterns.GOBO:
            v = [p[0] for p in patterns.gobo(k, 128)]; self.assertGreater(max(v), 200, k); self.assertLess(min(v), 60, k)
        for k in patterns.DETAIL:                                                 # 平均法线朝上：贴上去不会让整件衣服变斜
            px = patterns.detail(k, 64); self.assertTrue(all(abs(sum(p[c] for p in px) / len(px) - 127.5) < 2 for c in (0, 1)), k)
        with self.assertRaises(ValueError): patterns.hatch("nope")

    def test_shot_steps_and_blend(self):
        from mmdkit import shotkeys as k
        sh = [dict(start=0, intensity=3), dict(start=100, intensity=1, blend=10), dict(start=200)]
        ks = k.steps(sh, "intensity", 2.0, (0, 300))
        self.assertEqual([k.value_at(ks, f) for f in (0, 99, 100, 105, 110, 199, 200)], [3, 3, 3, 2, 1, 1, 2])
        self.assertEqual(k.steps(sh, "intensity", 2.0, (150, 300))[0], (150, 1.0, "hold"))      # 区间从中间开始：用当时那一段的值
        c = k.steps([dict(start=10, color=[1, 0, 0])], "color", [1, 1, 1], (0, 20)); self.assertEqual(c, [(0, (1.0, 1.0, 1.0), "hold"), (10, (1.0, 0.0, 0.0), "hold")])

    def test_pulse(self):
        from mmdkit import shotkeys as k
        ks = k.with_pulse([(0, 2.0, "hold"), (33, 4.0, "hold")], dict(start=0, period=15, amount=0.5, decay=6), (0, 60))
        fr = [x[0] for x in ks]; self.assertEqual(fr, sorted(set(fr)))
        self.assertEqual([k.value_at(ks, f) for f in (0, 6, 14, 15, 21, 30, 32, 33, 45, 51)][:5], [3.0, 2.0, 2.0, 3.0, 2.0])
        self.assertEqual(k.value_at(ks, 30), 3.0); self.assertEqual(k.value_at(ks, 33), 4.0); self.assertEqual(k.value_at(ks, 45), 6.0)      # 回落途中换段：新段的值准时生效
        self.assertEqual(k.with_pulse(ks, None, (0, 60)), ks)

    def test_check_style(self):
        from mmdkit.ue58 import check_style, film_grade_value
        ok = dict(models=dict(boot=dict(master="slab", features=dict(coat=True, thin_film=True)), face=dict(master="toon", toon=dict(hatch=dict(pattern="dots", size=20), shadow_extinction=30))),
                  lighting=dict(lights=[dict(label="K", shots=[dict(start=0, color=[1, 0, 0])], pulse=dict(period=15, amount=.3), light_function=dict(pattern="gear"))]),
                  post=dict(grade=dict(saturation=1.1, shadows=dict(gain=[.8, .8, 1]), shots=[dict(start=0, contrast=1.2)]), lens=dict(vignette=.5), rim=dict(shots=[dict(start=0, left=[1, 0, 0])])))
        err, need = check_style(ok); self.assertEqual(err, []); self.assertEqual(need, ["models.boot.coat"])
        bad = dict(models=dict(a=dict(master="toon", features=dict(coat=True)), b=dict(master="slab", toon=dict(hatch={})), c=dict(master="toon", toon=dict(hatch=dict(pattern="x"), pattern_uv="sky"))),
                   lighting=dict(lights=[dict(label="R", type="rect", light_function=dict(pattern="gear"), shots=[dict(start=5), dict(start=5, yaw=1)], pulse=dict(period=0), megalights_shadow="x")]),
                   post=dict(grade=dict(saturation="x", nope=1), lens=dict(foo=1)))
        self.assertEqual(len(check_style(bad)[0]), 12, check_style(bad)[0])
        from mmdkit.ue58 import is_plus
        self.assertEqual([is_plus("toon", {}, dict(diffuse_ramp="x")), is_plus("slab", dict(fuzz=True), {}), is_plus("toon", dict(detail="weave"), {}), is_plus("slab", dict(coat=True), {})], [False, False, True, True])
        self.assertEqual(check_style(dict(models=dict(c=dict(master="toon", toon={}, features=dict(detail="weave")))))[0], [])
        self.assertEqual(film_grade_value(1.2, "gain"), [1, 1, 1, 1.2]); self.assertEqual(film_grade_value([.1, .2, .3], "offset"), [.1, .2, .3, 0.0])

    def test_existing_styles_use_no_extension(self):
        from mmdkit.ue58 import check_style, slab_features, toon_extras
        from mmdkit.config.loader import load_style
        d = os.path.join(ROOT, "styles")
        for f in sorted(os.listdir(d)):
            s, _ = load_style(f[:-5], [d]); self.assertEqual(check_style(s), ([], []), f)
            for m in s["models"].values(): self.assertEqual((slab_features(m.get("features") or {}), toon_extras(m.get("toon") or {})), ([], {}), f)


class McpScanTests(unittest.TestCase):
    """tools/ue_mcp_scan.py 只能调用查询类工具"""

    def test_only_query_tools_allowed(self):
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import ue_mcp_scan as u
        for name in ("list_properties", "ListSections", "IsEnabled", "get_class", "SearchCVars", "FindNiagaraScripts"):
            self.assertTrue(u.is_read_only(name), name)
        for name in ("SetSectionProperties", "set_properties", "execute_tool_script", "create_material", "AddModule", "install_fab_listing", "IssueX", "settle", "Getaway"):
            self.assertFalse(u.is_read_only(name), name)
        c = u.Client.__new__(u.Client)          # 不联网
        c._tool = lambda *a: self.fail("写操作不应该发出去")
        with self.assertRaises(PermissionError):
            c.call("X", "set_properties", {})


# ---------------------------------------------------------------------------------------------
# 物理录制、检查、换段、主光、合成命令（纯离线部分；mmdkit/ue/physics.py 要在 UE 里验证）
# ---------------------------------------------------------------------------------------------
from mmdkit import boneio, keylight, motioncheck, physics                                             # noqa: E402

_ID = (0.0, 0.0, 0.0, 1.0)


def _row(p, q=_ID, s=(1, 1, 1)): return (*p, *q, *s)


def _take(bones, parents, rows, first=0):
    """rows：每帧一个 [每根骨骼的 10 个数]"""
    import array
    return boneio.Take(bones, parents, first, array.array("f", [v for f in rows for r in f for v in r]))


def _rz(deg):
    h = math.radians(deg) / 2
    return (0.0, 0.0, math.sin(h), math.cos(h))


class TestBoneio(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory(); self.d = self._d.name

    def tearDown(self):
        self._d.cleanup()

    def test_roundtrip(self):
        t = _take(["a", "b"], [-1, 0], [[_row((f, 0, 0)), _row((0, f, 0))] for f in range(3)], first=7)
        boneio.save_take(self.d, "Miku", t)
        u = boneio.load_take(self.d, "Miku")
        self.assertEqual((u.bones, u.parents, u.first, u.count, u.last), (["a", "b"], [-1, 0], 7, 3, 9))
        self.assertEqual(list(u.data), list(t.data))
        self.assertTrue(u.has(7, 10)); self.assertFalse(u.has(6, 8))
        self.assertEqual(u.local(100, 0)[0], 2)            # 超出范围取最近一帧
        self.assertIsNone(boneio.load_scene(self.d))

    def test_fk_with_parent_rotation_and_scale(self):
        t = _take(["r", "c", "g"], [-1, 0, 1],
                  [[_row((10, 0, 0), _rz(90), (2, 2, 2)), _row((1, 0, 0), _rz(90)), _row((3, 0, 0))]])
        p = t.positions(0, [1, 2])
        for got, want in ((p[1], (10, 2, 0)), (p[2], (4, 2, 0))):     # c：(1,0,0)×2 转 90°；g：(3,0,0)×2 转 180°
            for x, y in zip(got, want): self.assertAlmostEqual(x, y, places=4)

    def test_quaternion_continuity(self):
        q = _rz(10)
        out = boneio.continuous([_row((0, 0, 0), q), _row((0, 0, 0), tuple(-x for x in q)), _row((0, 0, 0), q)])
        self.assertEqual([r[3:7] for r in out], [q, q, q])

    def test_best_shift(self):
        def want(f, b): return _row((math.sin(f * .3) * 10, b, 0), _rz(f * f % 90))
        for s in (1, -1):
            best, err = boneio.best_shift(want, lambda f, b: want(f - s, b), range(10, 20), [0, 1])
            self.assertEqual(best, s, err); self.assertLess(err[s], 1e-6)


class TestPhysicsConfig(unittest.TestCase):
    ACTOR = dict(label="Miku", animation="/Game/A", baked="/Game/A_Baked", bones=["Hair"])

    def test_check_errors_and_warnings(self):
        ok = dict(actors=[dict(self.ACTOR, takes=[dict(start=10, end=20, take="fix1")])])
        self.assertEqual(physics.check(ok, (0, 30), cuts={10, 20}), ([], []))
        E, W = physics.check(ok, (0, 30), cuts={10})
        self.assertEqual(E, []); self.assertEqual(len(W), 1, W)
        bad = dict(main_take="中", actors=[dict(self.ACTOR, baked="/Game/A", bones=[], takes=[
            dict(start=10, end=20, take="a"), dict(start=15, end=40, take="b")])])
        E, _ = physics.check(bad, (0, 30))
        for word in ("main_take", "baked", "bones", "重叠", "超出"):
            self.assertTrue(any(word in e for e in E), (word, E))
        self.assertTrue(physics.check(dict(actors=[]))[0])
        self.assertEqual(physics.check(None), ([], []))

    def test_pieces_and_baked_assets(self):
        takes = [dict(start=0, end=5, take="a"), dict(start=10, end=20, take="b-2"), dict(start=20, end=25, take="a")]
        self.assertEqual(physics.pieces((0, 30), "main", takes),
                         [(0, 5, "a"), (5, 10, "main"), (10, 20, "b-2"), (20, 25, "a"), (25, 30, "main")])
        self.assertEqual(physics.baked_assets(dict(self.ACTOR, takes=takes), "main"),
                         {"main": "/Game/A_Baked", "a": "/Game/A_Baked_a", "b-2": "/Game/A_Baked_b_2"})


class TestMotionCheck(unittest.TestCase):
    LIMB = {"arm": (2, 3)}

    def _cross(self, path, cuts=()):
        """path：发束（竖直一段）每帧的 (x, y)；手臂是 x 轴上 0～30"""
        n = len(path)
        T = {0: [(x, y, 10) for x, y in path], 1: [(x, y, -10) for x, y in path],
             2: [(0, 0, 0)] * n, 3: [(30, 0, 0)] * n}
        return motioncheck.crossings(list(range(n)), T, {"hair": [0, 1]}, self.LIMB, cuts)

    def test_jump_found_and_cut_ignored(self):
        T = {0: [(0, 0, 0) if f < 5 else (50, 0, 0) for f in range(10)]}
        over, top = motioncheck.sudden(list(range(10)), T)
        self.assertEqual([e[0] for e in over], [4, 5]); self.assertEqual(top[2], 50)
        self.assertEqual(motioncheck.sudden(list(range(10)), T, cuts={5}), ([], (None, None, 0.0)))

    def test_strand_through_limb(self):
        through = [(15, y) for y in (6, 3, -3, -6)]
        self.assertEqual(self._cross(through), [(2, "hair", "arm")])
        self.assertEqual(self._cross(through, cuts={2}), [])
        around = [(15, 5), (25, 5), (40, 5), (40, 0), (40, -5), (25, -5), (15, -5)]
        self.assertEqual(self._cross(around), [])

    def test_group_chains(self):
        g = motioncheck.group_chains(["Hair_2", "Hair_1", "x", "Tail3"], [r"Hair_(?P<n>\d+)"])
        self.assertEqual(g, {"Hair_#": [1, 0]})


class TestKeylight(unittest.TestCase):
    def test_face_direction(self):
        f = keylight.face_direction((-8, -3, 163), (-8, 3, 163), (0, 0, 160), (0, 0, 150))
        for x, y in zip(f, (-1, 0, 0)): self.assertAlmostEqual(x, y)

    def test_face_is_lit(self):
        front = keylight.plan_shot([((-1, 0, 0), (1, 0, 0))])
        self.assertGreater(front["face"], .5)
        side = keylight.plan_shot([((0, 1, 0), (1, 0, 0))])
        self.assertGreater(side["face"], .3, side); self.assertLess(side["yaw"], 0)

    def test_toml_names_the_light(self):
        plan = {166: dict(yaw=-52.0, pitch=-20.0)}
        self.assertIn('"166" = { yaw = -52.0, pitch = -20.0 }', keylight.to_toml(plan))
        self.assertIn('lights = ["Key"] }', keylight.to_toml(plan, "Key"))

    def test_prefer_side(self):
        for side in (1, -1):
            self.assertGreater(keylight.plan_shot([((-1, 0, 0), (1, 0, 0))], prefer_side=side)["yaw"] * side, 0)


class _ToolProject(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory(); self.d = self._d.name
        os.makedirs(os.path.join(self.d, "styles"))
        _w(os.path.join(self.d, "styles", "x.toml"), "[render]\noutput_fps = 60\n")

    def tearDown(self):
        self._d.cleanup()

    def project(self, frames, extra="", audio_offset=0):
        p = os.path.join(self.d, "project.toml")
        _w(p, f"""[project]
name = "测 试"
[paths]
cache_dir = '{self.d}'
output_dir = '{os.path.join(self.d, "out")}'
[timing]
fps = 30
frame_range = [0, {frames}]
audio_offset_frames = {audio_offset}
[style]
profiles = ["x"]
{extra}""")
        return p

    def scene(self, take, actor, frames, cut=None):
        """相机看向 +x；cut 帧起整个挪开（硬切）"""
        cam = [[-300.0, 200.0 if cut is not None and f >= cut else 0.0, 150, 1, 0, 0, 0, 0, 1, 40] for f in range(frames)]
        folder = os.path.join(self.d, "takes", take); os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "scene.json"), "w", encoding="utf-8") as fh:
            json.dump(dict(first=0, camera=cam, actors={actor: [[0, 0, 0, 0, 0, 0, 1, 1]] * frames}), fh)


class TestCheckTakesCli(_ToolProject):
    ACTOR = """[[physics.actors]]
label = "Miku"
animation = "/Game/A"
baked = "/Game/B"
bones = ["Hair"]
"""

    def make(self, take, frames, jump=None, cut=10):
        bones, parents = ["root", "腕_L", "ひじ_L", "Hair_1", "Hair_2"], [-1, 0, 1, 0, 3]
        rows = [[_row((0, 0, 0)), _row((0, 10, 100)), _row((30, 0, 0)), _row((0, 60 if f == jump else 40, 160)), _row((0, 0, -10))]
                for f in range(frames)]
        boneio.save_take(os.path.join(self.d, "takes", take), "Miku", _take(bones, parents, rows))
        self.scene(take, "Miku", frames, cut)

    def cli(self, *args):
        return _run_cli(os.path.join(ROOT, "tools", "check_takes.py"), *args)

    def test_suggests_splice(self):
        self.make("main", 20, jump=15); self.make("fix1", 20)
        r = self.cli(self.project(20, self.ACTOR), "fix1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('takes = [ { start = 10, end = 20, take = "fix1" } ]', r.stdout)
        done = self.cli(self.project(20, self.ACTOR + 'takes = [{ start = 10, end = 20, take = "fix1" }]\n'), "fix1")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.cli(self.project(20, self.ACTOR), "--range", "0-10").returncode, 0)

    def test_parallel_matches_single(self):
        self.make("main", 1300, jump=650, cut=900)
        p = self.project(1300, self.ACTOR)
        one, two = self.cli(p, "--jobs", "1"), self.cli(p, "--jobs", "2")
        self.assertEqual(one.returncode, 1, one.stdout + one.stderr)
        self.assertEqual((one.returncode, one.stdout), (two.returncode, two.stdout), two.stderr)

    def test_missing_take(self):
        r = self.cli(self.project(20, self.ACTOR))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)


class TestPlanKeyLightCli(_ToolProject):
    def test_writes_shot_overrides(self):
        bones, parents = ["首", "頭", "目_L", "目_R"], [-1, 0, 1, 1]
        rows = [[_row((0, 0, 150)), _row((0, 0, 10)), _row((-8, -3, 3)), _row((-8, 3, 3))] for _ in range(20)]
        boneio.save_take(os.path.join(self.d, "takes", "main"), "Miku", _take(bones, parents, rows))
        self.scene("main", "Miku", 20, cut=10)
        out = os.path.join(self.d, "light.toml")
        r = _run_cli(os.path.join(ROOT, "tools", "plan_key_light.py"), self.project(20), "--out", out)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        from mmdkit.config.loader import load_file
        shots = load_file(out)["style_overrides"]["lighting"]["shot_overrides"]
        self.assertEqual(sorted(shots, key=int), ["0", "10"])
        self.assertTrue(all(set(v) == {"yaw", "pitch"} for v in shots.values()))


class TestFinishFramesCli(_ToolProject):
    def frames(self, numbers):
        folder = os.path.join(self.d, "out", "FinalImage"); os.makedirs(folder, exist_ok=True)
        for n in numbers:
            with open(os.path.join(folder, f"{n:04d}.png"), "wb") as fh:
                fh.write(b"\x89PNG\r\n\x1a\n" + b"data" + b"\0\0\0\0IEND\xaeB`\x82")
        return folder

    def cli(self, *args):
        return _run_cli(os.path.join(ROOT, "tools", "finish_frames.py"), *args)

    def test_command_and_audio_offset(self):
        folder = self.frames(range(20))                     # 10 帧 × 60 / 30
        audio = os.path.join(self.d, "歌 曲's.wav"); _w(audio, "x")
        r = self.cli(self.project(10, audio_offset=15), "--audio", audio)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cmd = r.stdout.strip().splitlines()[-1]
        for part in ("ffmpeg -framerate 60 -start_number 0", "%04d.png'", "adelay=500.000:all=1", "歌 曲''s.wav'",
                     "-crf 16", "-preset slow", "out_color_matrix=bt709", "-b:a 320k", "-shortest", "+faststart", "测 试.mp4'"):
            self.assertIn(part, cmd)
        cut = self.cli(self.project(10, audio_offset=-15), "--audio", audio, "--dir", folder)
        self.assertIn("-ss 0.500000 -i ", cut.stdout); self.assertNotIn("adelay", cut.stdout)

    def test_missing_and_broken(self):
        folder = self.frames([n for n in range(20) if n != 7])
        r = self.cli(self.project(10))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr); self.assertIn("缺号 1 帧：7", r.stdout)
        self.frames([7])
        with open(os.path.join(folder, "0003.png"), "wb") as fh: fh.write(b"\x89PNG\r\n\x1a\nhalf")
        open(os.path.join(folder, "0004.png"), "wb").close()
        r = self.cli(self.project(10))
        self.assertEqual(r.returncode, 1); self.assertIn("截断）2 帧：3～4", r.stdout)
        self.frames(range(18))
        os.remove(os.path.join(folder, "0018.png")); os.remove(os.path.join(folder, "0019.png"))
        r = self.cli(self.project(10))
        self.assertEqual(r.returncode, 1); self.assertIn("少 2 张", r.stdout)


    def overlay(self, **o):
        path = self.project(10); front = os.path.join(self.d, "上.avi"); _w(front, "x"); o.setdefault("front", front)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n[style_overrides.render]\nresolution = [2560, 1440]\noutput_fps = 60\n[overlay]\n" + "".join(f"{k} = {v!r}\n" for k, v in o.items()))
        return path

    def test_overlay(self):
        self.frames(range(20)); behind = os.path.join(self.d, "下.avi"); _w(behind, "x")
        r = self.cli(self.overlay()); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("-map '[v]' -filter_complex", r.stdout); self.assertIn("scale=2560:1440", r.stdout); self.assertNotIn("alphamerge", r.stdout)
        r = self.cli(self.overlay(behind=behind)); self.assertEqual(r.returncode, 2); self.assertIn("需要人物遮罩", r.stdout)
        masks = os.path.join(self.d, "out", "FinalImageM_Matte"); os.makedirs(masks)
        for n in range(19): shutil.copy(os.path.join(self.d, "out", "FinalImage", f"{n:04d}.png"), masks)
        r = self.cli(self.overlay(behind=behind)); self.assertEqual(r.returncode, 1); self.assertIn("人物遮罩缺 1 张：19", r.stdout)
        shutil.copy(os.path.join(self.d, "out", "FinalImage", "0019.png"), masks)
        r = self.cli(self.overlay(behind=behind, offset_frames=-5)); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for part in ("alphamerge", "trim=start_frame=5,", "FinalImageM_Matte", "[3:v]"): self.assertIn(part, r.stdout)


import contextlib                                                                                    # noqa: E402
import io                                                                                            # noqa: E402
import shutil                                                                                        # noqa: E402

sys.path.insert(0, os.path.join(ROOT, "tools"))
import check_video                                                                                   # noqa: E402
import watch_render                                                                                  # noqa: E402
from mmdkit import cutkeys                                                                           # noqa: E402


class TestCutKeys(unittest.TestCase):
    def test_jump(self):
        flat = [(f, 100.0 if f < 10 else 500.0, False) for f in range(20)]
        self.assertEqual(cutkeys.jumps(flat, {10}), {9}); self.assertEqual(cutkeys.jumps(flat, {12}), set())      # 不在切镜处不管
        self.assertEqual(cutkeys.jumps([(f, float(f), False) for f in range(20)], {10}), set())                   # 跨过切镜照常运动
        self.assertEqual(cutkeys.jumps([(0, 1.0, False), (10, 5.0, False)], {10}), set())                         # 不是相邻两帧：有意的渐变
        self.assertEqual(cutkeys.jumps([(9, 1.0, False), (10, 5.0, False)], {10}), {9})

    def test_jump_during_fast_push(self):
        """真实数值：切之前镜头在猛推，对焦每帧本来就变很多"""
        focus = [389.384, 414.528, 459.832, 642.648, 114.625, 657.504, 719.962, 749.583]
        self.assertEqual(cutkeys.jumps([(15 + i, v, False) for i, v in enumerate(focus)], {19}), {18})
        turn = [math.sin(f / 5) for f in range(60)]                                                               # 来回摆的头：每一帧当切镜都不该误报
        self.assertEqual(cutkeys.jumps([(f, v, False) for f, v in enumerate(turn)], set(range(60))) - {0, 58}, set())

    def test_channels_hold_together(self):
        red = [(8, 1.0, False), (9, 1.0, False), (10, 0.2, False)]; blue = [(8, .5, False), (9, .5, False), (10, .5, False)]
        self.assertEqual(cutkeys.to_hold({"R": red, "B": blue}, {10}), {"R": [9], "B": [9]})
        done = [(f, v, f == 9) for f, v, _ in red]
        self.assertEqual(cutkeys.to_hold({"R": done}, {10}), {})                                                  # 已经是保持的不再列


class TestCheckVideo(unittest.TestCase):
    def pics(self, n):
        import random
        rnd = random.Random(2); return [bytes(rnd.randrange(20, 230) for _ in range(400)) for _ in range(n)]

    def test_shift_and_repeat(self):
        p = self.pics(20); look = lambda v: check_video.judge([(k, *check_video.best_shift(v, p[k], k)) for k in range(len(v) - 2)])
        self.assertEqual(look(p), (None, [])); self.assertEqual(look(p[1:]), (-1, [])); self.assertEqual(look(p[:1] + p), (1, []))
        self.assertEqual(look([bytes(x + 5 for x in f) for f in p]), (None, []))                                  # 整体亮一点不算错
        blank = [bytes((x * 37 + (x % 7) * k) % 211 + 20 for x in range(400)) for k in range(20)]; text = blank[:10] + [bytes([255] * 120) + f[120:] for f in blank[10:]]
        self.assertEqual(check_video.judge([(10, *check_video.best_shift(text, blank[10], 10))]), (None, []))     # 第 10 张起跳出一块大字
        self.assertEqual(check_video.stuck(p), []); self.assertEqual(check_video.stuck(p[:10] + [p[9]] + p[11:]), [10])

    def test_sound_lag(self):
        import random
        from array import array
        rnd = random.Random(1); a = array("h", (rnd.randrange(-9000, 9000) for _ in range(check_video.RATE * 8)))
        late = array("h", [0] * 42) + a                                                                           # 21 毫秒
        self.assertEqual(check_video.lag(memoryview(a), memoryview(late), 2, 2, seconds=1), 21.0)
        self.assertIsNone(check_video.lag(memoryview(array("h", [0] * len(a))), memoryview(a), 2, 2, seconds=1))


class TestWatchRender(TestFinishFramesCli):
    test_command_and_audio_offset = test_missing_and_broken = test_overlay = None

    def watch(self, step, *args):
        """step(第几次等待)：模拟渲染写图；时间每次走 60 秒"""
        clock = [__import__("time").time()]; count = [0]

        def sleep(_): count[0] += 1; clock[0] += 60; step(count[0])
        out = io.StringIO()
        with contextlib.redirect_stdout(out): code = watch_render.main([self.project(10), "--free", "0", *args], sleep=sleep, now=lambda: clock[0])
        return code, out.getvalue()

    def test_done_stall_broken(self):
        code, text = self.watch(lambda k: self.frames(range(k * 5))); self.assertEqual(code, 0, text); self.assertIn("渲完了：20 张", text)
        shutil.rmtree(os.path.join(self.d, "out"))
        code, text = self.watch(lambda k: self.frames(range(3))); self.assertEqual(code, 1); self.assertIn("没有新图片，停在第 3 张", text)

        def broken(k):
            open(os.path.join(self.frames(range(k * 5)), "0001.png"), "wb").close()
        shutil.rmtree(os.path.join(self.d, "out")); code, text = self.watch(broken); self.assertEqual(code, 1); self.assertIn("坏图", text)


# ---------------------------------------------------------------------------------------------
# 联系表、换人换景、配置检查、scene 合并、后台启动器（都不启动 UE）
# ---------------------------------------------------------------------------------------------
from unittest import mock                                                                            # noqa: E402

import contact_sheet                                                                                 # noqa: E402
import ue_headless                                                                                   # noqa: E402
from mmdkit import particles                                                                         # noqa: E402
from mmdkit import switching                                                                         # noqa: E402


class _TempDir(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory(); self.d = self._d.name

    def tearDown(self):
        self._d.cleanup()

    def text(self, name, content=""):
        p = os.path.join(self.d, name); os.makedirs(os.path.dirname(p), exist_ok=True)
        _w(p, content)
        return p

    def toml(self, body):
        self.text("styles/x.toml", "")
        return self.text("project.toml", body + '\n[style]\nprofiles = ["x"]\n')


class TestContactSheet(_TempDir):
    CAMERA = [0, 0, 100, 1, 0, 0, 0, 0, 1, 90.0]          # 看向 +x；200 宽时焦距 100 像素

    def test_projection(self):
        box = contact_sheet.project_face(self.CAMERA, [100, 0, 94.5], (200, 200))
        self.assertEqual(box, (91, 91, 109, 109))
        right = contact_sheet.project_face(self.CAMERA, [100, 50, 94.5], (200, 200))
        self.assertEqual(right[0] + 9, 150)                # UE 左手系：+y 在画面右边
        self.assertIsNone(contact_sheet.project_face(self.CAMERA, [-100, 0, 94.5], (200, 200)))     # 背后
        self.assertIsNone(contact_sheet.project_face(self.CAMERA, [2000, 0, 94.5], (200, 200)))     # 太小

    def stills(self, colors):
        """colors：{帧: 脸框里的颜色}"""
        rows = []
        for f, color in colors.items():
            empty = [(0, 0, 60, 255)] * (200 * 200); alone = list(empty)
            for y in range(91, 109):
                for x in range(91, 109): alone[y * 200 + x] = (*color, 255)
            for name, px in ((f"{f:05d}.png", alone), (f"alone_{f:05d}.png", alone), (f"empty_{f:05d}.png", empty)):
                write_png(os.path.join(self.d, name), 200, 200, px)
            rows.append(dict(frame=f, file=f"{f:05d}.png", alone=f"alone_{f:05d}.png", empty=f"empty_{f:05d}.png", camera=self.CAMERA,
                             actors={"Miku": dict(visible=True, head=[100, 0, 94.5]), "Other": dict(visible=False, head=None)}))
        self.text("stills_00000.json", json.dumps(dict(size=[200, 200], frames=rows)))
        return rows

    def test_brightness(self):
        rows = self.stills({0: (200, 160, 140), 10: (40, 120, 220)})
        value, error = contact_sheet.measure((self.d, rows[0], [200, 200]))
        self.assertIsNone(error); self.assertAlmostEqual(value["Miku"], .2126 * 200 + .7152 * 160 + .0722 * 140, places=2)
        self.assertEqual(contact_sheet.measure((self.d, rows[1], [200, 200])), ({"Miku": None}, None))     # 蓝头发挡住

    def test_page(self):
        self.stills({0: (200, 160, 140), 10: (60, 40, 40), 20: (40, 120, 220)})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(contact_sheet.main([self.d, "--limit", "100", "--cols", "3"]), 0)
        with open(os.path.join(self.d, "contact_sheet.html"), encoding="utf-8") as fh: page = fh.read()
        self.assertEqual(page.count('class="dark"'), 1); self.assertEqual(page.count("<figure"), 3)
        self.assertIn('src="00010.png"', page); self.assertIn("repeat(3,1fr)", page); self.assertIn("Miku 不确定", page)
        self.assertIn("帧 10", out.getvalue())

    def test_no_stills(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(contact_sheet.main([self.d]), 2)


class TestSwitching(unittest.TestCase):
    SW = dict(hide=["A", "B"], park=["S"], shots=[dict(start=0, show=["A", "S"]), dict(start=10, show=["B", "S"]),
                                                  dict(start=20, show=["B"])])

    def test_check(self):
        self.assertEqual(switching.check(None), ([], []))
        self.assertEqual(switching.check(self.SW, (0, 30), {10, 20}), ([], []))
        E, W = switching.check(self.SW, (0, 30), {10})
        self.assertEqual(E, []); self.assertEqual(len(W), 1, W)
        bad = dict(hide=["A", "A", "C"], shots=[dict(start=5, show=["X"]), dict(start=5, show=[]), dict(start=40, show=["A"]), dict(start="1")])
        E, W = switching.check(bad, (0, 30))
        for word in ("重复", "起始帧", "递增", "超出", "X", "整数"):
            self.assertTrue(any(word in e for e in E), (word, E))
        self.assertTrue(any("什么都不显示" in w for w in W)); self.assertTrue(any("没出场" in w for w in W), W)
        self.assertEqual(len(switching.check(dict(shots=[]))[0]), 2)

    def test_keys(self):
        self.assertEqual(switching.keys(self.SW, "A"), [(0, True), (10, False)])
        self.assertEqual(switching.keys(self.SW, "B"), [(0, False), (10, True)])
        self.assertEqual(switching.keys(self.SW, "S"), [(0, True), (20, False)])


class TestParticles(unittest.TestCase):
    OK = [dict(name="Hair", kind="shed", actor="Miku", bones=["^Tail"], ranges=[[0, 10], [20, 30]]),
          dict(name="Shoe", kind="glint", mesh="/Game/SM", ranges=[[10, 20]]), dict(name="End", kind="release", actor="Miku", ranges=[[20, 30]])]

    def test_check(self):
        self.assertEqual(particles.check(None), ([], [])); self.assertEqual(particles.check(self.OK, [0, 30], {10, 20}), ([], []))
        E, W = particles.check(self.OK, [0, 30], {10}); self.assertEqual(E, []); self.assertEqual(len(W), 1, W)      # 20 不是硬切：粒子会突然消失
        self.assertTrue(particles.check(dict(name="A"))[0])
        bad = [dict(name="头发", kind="shed", ranges=[[5, 5]]), dict(name="B", kind="rain", ranges=[[0, 1]]), dict(name="W", kind="shed", actor="A", warmup=1.0, ranges=[[0, 1]]), dict(name="C", kind="glint", mesh="/Game/SM", bones=["("], ranges=[[0, 40], [30, 50]]),
               dict(name="C", kind="shed", actor="A", bones=["("], life=[2, 1], color=[1, 1], rate=-1, ranges=[]), "x"]
        E = particles.check(bad, [0, 30])[0]
        for word in ("英文", "止大于起", "缺 actor", "rain", "用不到", "超出", "重叠", "重复", "正则", "life", "三个数", "小于 0", "缺 ranges", "必须是表", "预热"): self.assertTrue(any(word in e for e in E), (word, E))
        self.assertTrue(any("很慢" in w for w in particles.check([dict(self.OK[0], rate=9000)], [0, 30])[1]))

    def test_defaults_and_bones(self):
        q = particles.resolve(self.OK[1]); self.assertEqual((q["star"], q["scale"]), (1.0, [1.0, 1.0, 1.0])); self.assertEqual(particles.resolve(dict(self.OK[0], rate=5))["rate"], 5)
        self.assertEqual(particles.pick_bones(["Hip", "Tail_2", "Tail_1"], ["^Tail"]), ["Tail_2", "Tail_1"]); self.assertEqual(particles.pick_bones(["A", "B"], None), ["A", "B"])

    def test_expressions(self):
        """CPU 粒子虚拟机不认识 smoothstep 等函数（UE 5.8 实测），写了整套粒子就编译不过"""
        for p in self.OK:
            for x in particles.expressions(particles.resolve(p)).values():
                self.assertNotRegex(x, r"smoothstep|step\(|atan2|refract"); self.assertEqual(x.count("("), x.count(")"))


class TestPhysicsExtraChecks(unittest.TestCase):
    ACTOR = dict(label="Miku", animation="/Game/A", baked="/Game/B", bones=["Hair"])

    def test_strands_limbs_and_missing_labels(self):
        ok = dict(actors=[dict(self.ACTOR, strands=[r"Hair_(?P<n>\d+)"])], limbs={"arm": ["a", "b"]})
        self.assertEqual(physics.check(ok), ([], []))
        for strand in ("(", r"Hair_(\d+)", 3):
            E, _ = physics.check(dict(actors=[dict(self.ACTOR, strands=[strand])]))
            self.assertEqual(len(E), 1, (strand, E)); self.assertIn("strands", E[0])
        for limb in (["a"], ["a", 2], "a"):
            E, _ = physics.check(dict(actors=[self.ACTOR], limbs={"arm": limb}))
            self.assertEqual(len(E), 1, (limb, E)); self.assertIn("limbs", E[0])
        E, _ = physics.check(dict(actors=[{}, {}]))         # 两个都没有 label：只报错，不崩
        self.assertTrue(any("label" in e for e in E), E)


class TestValidateNewKeys(_TempDir):
    def errors(self, extra):
        cfg = load_project(self.toml('[project]\nname = "t"\n[timing]\nfps = 30\nframe_range = [0, 30]\n' + extra))
        with contextlib.redirect_stdout(io.StringIO()):
            r = Report("t"); validate(cfg, r)
        return r

    def test_output_fps(self):
        def about(r, level): return [m for m in getattr(r, level) if "output_fps" in m]
        r = self.errors("[style_overrides.render]\noutput_fps = 60\n")
        self.assertEqual((about(r, "errors"), about(r, "warnings")), ([], []))
        self.assertEqual(len(about(self.errors("[style_overrides.render]\noutput_fps = 29.97\n"), "errors")), 1)
        self.assertEqual(len(about(self.errors("[style_overrides.render]\noutput_fps = 45\n"), "warnings")), 1)

    def test_camera_cuts(self):
        def about(extra): return [m for m in self.errors("[camera]\n" + extra).errors if "camera.cuts 必须" in m]
        self.assertEqual(about("cuts = [10, 20]\n"), [])
        for bad in ("[20, 10]", "[10, 10]", "[1.5]", "[true]", "5"):
            self.assertEqual(len(about(f"cuts = {bad}\n")), 1, bad)


class TestLoadScene(_TempDir):
    def part(self, name, when, first=0, n=2, **actors):
        self.text(name, json.dumps(dict(first=first, camera=[[0] * 10] * n, actors={k: [[v] * 8] * n for k, v in actors.items()})))
        os.utime(os.path.join(self.d, name), (when, when))

    def value(self): return {k: v[0][0] for k, v in boneio.load_scene(self.d)["actors"].items()}

    def test_merges_per_actor_files(self):
        self.assertIsNone(boneio.load_scene(os.path.join(self.d, "none")))
        self.part("scene_A.json", 100, A=1); self.part("scene_B.json", 101, B=1)
        self.assertEqual(self.value(), {"A": 1, "B": 1})

    def test_newest_wins_per_actor(self):
        self.part("scene.json", 100, A=1, B=1); self.part("scene_A.json", 200, A=2)      # 整份录过以后单独重录 A
        self.assertEqual(self.value(), {"A": 2, "B": 1})
        self.part("scene.json", 300, A=3, B=3)
        self.assertEqual(self.value(), {"A": 3, "B": 3})

    def test_old_range_is_ignored(self):
        self.part("scene_A.json", 100, n=3, A=1); self.part("scene_B.json", 200, B=2)
        self.assertEqual(self.value(), {"B": 2})


class TestUeHeadless(_TempDir):
    def test_particle_errors(self):
        bad = "x LogNiagaraCompiler: Error: 1\n\tA.usf(0): error: VM does not have a valid operation for float smoothstep\n" * 2
        self.assertEqual(ue_headless.particle_errors("LogNiagara: Display: ok"), []); self.assertEqual(ue_headless.particle_errors(bad), ["VM does not have a valid operation for float smoothstep"])

    def setUp(self):
        super().setUp()
        for exe in ("UnrealEditor.exe", "UnrealEditor-Cmd.exe"): self.text(f"engine/Engine/Binaries/Win64/{exe}")
        self.uproject = self.text("game/My.uproject", "{}")
        self.project = self.toml(f"[timing]\nfps = 30\n[ue]\nproject = '{os.path.join(self.d, 'game')}'\n"
                                 f"[headless]\neditor = '{os.path.join(self.d, 'engine')}'\n")
        self.cfg = load_project(self.project)

    def test_job_keeps_backslashes_and_quotes(self):
        self.assertEqual(ue_headless.job_args(r'stills --out="D:\\my pics\\a" --frames=1,2'.replace("\\\\", "\\")), ["stills", r"--out=D:\my pics\a", "--frames=1,2"])

    def test_editor_detection(self):
        lines = "11|C:\\UE\\UnrealEditor.exe D:\\x\\My.uproject\n12|C:\\UE\\UnrealEditor.exe D:\\x\\NotMy.uproject\n13|C:\\UE\\UnrealEditor.exe\n"
        run, name = ue_headless.subprocess.run, ue_headless.os.name
        try:
            ue_headless.subprocess.run = lambda *a, **k: type("R", (), dict(returncode=0, stdout=lines.encode()))()
            if name == "nt": self.assertEqual(ue_headless.editors_with(self.uproject), [11, 13])
        finally: ue_headless.subprocess.run = run

    def test_missing_value(self):
        for a in (["p.toml", "--job"], ["p.toml", "physics", "--timeout"]):
            with self.assertRaises(SystemExit): ue_headless.main(a)

    def test_job_args(self):
        self.assertEqual(ue_headless.job_args("record --actor=Miku"), ["record", "--actor=Miku"])
        for bad in ("Render", "quit", "", "record --actor=a|b"):
            with self.assertRaises(SystemExit, msg=bad): ue_headless.job_args(bad)

    def test_queue_needs_saved_asset(self):
        for step in ("render", "go"):
            with self.assertRaises(SystemExit): self.run_main([step])                       # 队列没有存成资产，退出后就没了
            self.assertEqual(self.run_main([step, "--dry-run"])[0], 0)
        with open(self.project, "a", encoding="utf-8") as fh: fh.write("[style_overrides.render]\nsave_queue_asset = true\n")
        self.assertEqual(self.run_main(["go"]), (0, [["go"]]))
        with self.assertRaises(SystemExit): self.run_main(["go"], [123])

    def test_build_steps_write(self):
        for step in ("materials", "camera", "lighting", "focus", "post"):
            with self.assertRaises(SystemExit): self.run_main([step], [123])                # 编辑器开着这个工程
            self.assertEqual(self.run_main([step, "--dry-run"], [123])[0], 0)

    def test_find_uproject(self):
        self.assertEqual(ue_headless.find_uproject(self.cfg), os.path.abspath(self.uproject))
        self.text("game/Other.uproject", "{}")
        with self.assertRaises(SystemExit): ue_headless.find_uproject(self.cfg)

    def test_command(self):
        draw = ue_headless.command(self.cfg, self.uproject, ["stills"], self.d)
        quiet = ue_headless.command(self.cfg, self.uproject, ["record"], self.d)
        self.assertTrue(draw[0].endswith("UnrealEditor.exe")); self.assertIn("-RenderOffscreen", draw); self.assertNotIn("-nullrhi", draw)
        self.assertTrue(quiet[0].endswith("UnrealEditor-Cmd.exe")); self.assertIn("-nullrhi", quiet); self.assertNotIn("-RenderOffscreen", quiet)
        for part in ("-UseFixedTimeStep", "-FPS=30", "-unattended"): self.assertIn(part, quiet)

    def run_main(self, args, editors=()):
        """不启动任何进程：start 换成假的，直接写结果文件。返回 (退出码, 启动过的任务)"""
        started = []

        class Done:
            returncode = 0
            def poll(self): return 0

        def start(cmd, project, job, work, affinity):
            started.append(job)
            with open(os.path.join(work, "result.json"), "w", encoding="utf-8") as fh: json.dump(dict(items=[]), fh)
            return Done()
        with mock.patch.object(ue_headless, "start", start), mock.patch.object(ue_headless, "editors_with", lambda up: editors if editors is None else list(editors)), \
                mock.patch.object(tempfile, "tempdir", self.d), contextlib.redirect_stdout(io.StringIO()):
            return ue_headless.main([self.project, *args]), started

    def test_saving_jobs_run_alone(self):
        for jobs in (("bake", "record"), ("physics --save", "bake"), ("preflight --save", "stills")):
            with self.assertRaises(SystemExit, msg=jobs): self.run_main(["--job", jobs[0], "--job", jobs[1]])
        code, started = self.run_main(["--job", "bake --dry-run", "--job", "record"])
        self.assertEqual((code, len(started)), (0, 2))

    def test_saving_needs_closed_editor(self):
        for args in (["bake"], ["shots", "--save"]):
            for editors in ([123], None):                   # 开着，或查不到
                with self.assertRaises(SystemExit, msg=(args, editors)): self.run_main(args, editors)
        self.assertEqual(self.run_main(["bake", "--dry-run"], [123]), (0, [["bake", "--dry-run"]]))
        self.assertEqual(self.run_main(["record"], [123])[0], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
