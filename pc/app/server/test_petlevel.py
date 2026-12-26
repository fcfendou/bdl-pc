"""Tests for the level/exp model and the 5_3_105 biscuit handler.

Run: cd server && python -m unittest test_petlevel -v
"""
import asyncio
import unittest

import petlevel


class CurveTest(unittest.TestCase):
    def test_curve_is_monotonic(self):
        needs = [petlevel.need(lv) for lv in range(1, 70)]
        self.assertTrue(all(b > a for a, b in zip(needs, needs[1:])),
                        "每级需求必须递增")
        self.assertEqual(petlevel.need(70), 0, "满级后不再需要经验")

    def test_cum_matches_need(self):
        for lv in range(2, 71):
            self.assertEqual(petlevel.cum(lv) - petlevel.cum(lv - 1),
                             petlevel.need(lv - 1))
        self.assertEqual(petlevel.cum(1), 0)

    def test_apply_exp_levels_up(self):
        level, exp, used = petlevel.apply_exp(1, 0, petlevel.need(1))
        self.assertEqual((level, exp), (2, 0))
        self.assertEqual(used, petlevel.need(1))

    def test_apply_exp_partial(self):
        level, exp, used = petlevel.apply_exp(1, 0, 10)
        self.assertEqual((level, exp, used), (1, 10, 10))

    def test_apply_exp_caps_at_max(self):
        level, exp, used = petlevel.apply_exp(69, 0, 10 ** 9)
        self.assertEqual((level, exp), (70, 0))

    def test_lue_window_is_relative_prefix_sum(self):
        lue = petlevel.lue_window(68)
        self.assertEqual(len(lue), 3)                     # 68, 69, 70
        self.assertEqual(lue[0], petlevel.cum(68))
        self.assertEqual(lue[1] - lue[0], petlevel.need(68))
        self.assertEqual(lue[2] - lue[1], petlevel.need(69))


class PanelTest(unittest.TestCase):
    def test_linear_growth_and_fixed_rates(self):
        p1 = petlevel.panel(1, 1, practice_level=0)
        p30 = petlevel.panel(1, 30, practice_level=0)
        p50 = petlevel.panel(1, 50, practice_level=0)
        p70 = petlevel.panel(1, 70, practice_level=0)
        for key in ("hp", "atk", "def", "spd"):
            self.assertLess(p1[key], p30[key])
            self.assertLess(p30[key], p50[key])
            self.assertLess(p50[key], p70[key])
        # 7k panel for 唐小妖: L1 43hp, L30 1294hp, L70 3020hp (linear, 6% talent)
        for key in ("crit", "hit", "dodge", "block", "resist"):
            self.assertEqual(p1[key], p70[key], "百分比不随等级变化")

    def test_layers_stack(self):
        plain = petlevel.panel(1, 70, practice_level=0)
        talent = petlevel.panel(1, 70, practice_level=0,
                                talent="10:10:10:10")
        practice = petlevel.panel(1, 70, practice_level=6)
        souls = petlevel.panel(1, 70, practice_level=0,
                               souls=[(1, 1)])
        self.assertGreater(talent["hp"], plain["hp"], "天赋按百分比加成")
        self.assertEqual(practice["hp"] - plain["hp"], 1000, "六重修炼 +1000血")
        self.assertGreaterEqual(souls["hp"], plain["hp"], "妖魂为叠加层")

    def test_power_tracks_stats(self):
        lo = petlevel.panel(1, 10, practice_level=0)
        hi = petlevel.panel(1, 60, practice_level=0)
        self.assertLess(lo["power"], hi["power"])


class HandlerTest(unittest.TestCase):
    def setUp(self):
        import game_server as gs
        self.gs = gs
        self.srv = gs.GameServer.__new__(gs.GameServer)
        self.player = gs.Player(1, "tester")
        self.player.items = {3: 5}
        self.pet = self.srv.make_pet(1001, 1, 1, 1, level=1,
                                     practice_level=0, with_souls=False)
        self.player.pets = [self.pet]

        class FakeSession:
            player = self.player
            sent = []

            async def reply(self, cmd, **fields):
                self.sent.append((cmd, fields))

        self.session = FakeSession()
        self.srv.save_player_state = lambda p: None

    def run_cmd(self, cmd, **params):
        asyncio.run(self.srv.h_pet_level_up(self.session, 5, cmd, params))
        return self.session.sent

    def test_window_and_consumption(self):
        sent = self.run_cmd("5_3_105", t=0, pi=1001, m="4:3:2")
        cmds = [c for c, _ in sent]
        self.assertIn("5_3_105", cmds)
        self.assertIn("5_3_0", cmds)
        self.assertIn("2_0", cmds)
        self.assertEqual(self.player.items[3], 3, "两个超级饼干被扣掉")
        self.assertEqual(self.pet["ce"], 4000, "总经验 = 2 x 2000")
        self.assertGreater(self.pet["L"], 1)
        push = dict(sent)["5_3_0"]["pts"][0]
        self.assertEqual(push["id"], 1001)
        self.assertEqual(push["ce"], self.pet["ce"])
        self.assertEqual(dict(sent)["2_0"]["l"], [{"i": 3, "n": -2}])

    def test_rejects_when_not_enough(self):
        sent = self.run_cmd("5_3_105", t=0, pi=1001, m="4:3:99")
        self.assertEqual(dict(sent)["5_3_105"]["r"], 0)
        self.assertEqual(self.player.items[3], 5, "不足时不能扣道具")

    def test_rejects_unknown_item(self):
        sent = self.run_cmd("5_3_105", t=0, pi=1001, m="4:999:1")
        self.assertEqual(dict(sent)["5_3_105"]["r"], 0)

    def test_level_info_window(self):
        sent = []
        session = self.session
        session.sent = sent
        asyncio.run(self.srv.h_pet_level_info(session, 5, "5_3_104",
                                              {"pi": 1001}))
        lue = dict(sent)["5_3_104"]["lue"]
        self.assertEqual(lue[0], petlevel.cum(1))
        self.assertEqual(len(lue), 70)


class TalentSoulTest(unittest.TestCase):
    def setUp(self):
        import game_server as gs
        self.gs = gs
        self.srv = gs.GameServer.__new__(gs.GameServer)
        self.player = gs.Player(1, "tester")
        self.pet = self.srv.make_pet(1001, 1, 1, 1)
        self.player.pets = [self.pet]
        self.player.formation = [1001]
        self.srv.save_player_state = lambda p: None

        class FakeSession:
            player = self.player
            sent = []
            async def reply(self, cmd, **fields):
                self.sent.append((cmd, fields))

        self.session = FakeSession()

    def call(self, fn, **params):
        asyncio.run(fn(self.session, 5, "x", params))
        return self.session.sent

    def test_talent_alloc_valid(self):
        before = self.pet["TP"]
        sent = self.call(self.srv.h_talent_alloc, pi=1001, ta="6:6:4:0")
        self.assertEqual(dict(sent)["x"]["r"], 1)
        self.assertEqual(self.pet["ta"], "6:6:4:0")
        self.assertNotEqual(self.pet["TP"], before, "天赋变化要重算妖力")

    def test_talent_alloc_rejects_bad_total(self):
        sent = self.call(self.srv.h_talent_alloc, pi=1001, ta="6:6:6:6")
        self.assertEqual(dict(sent)["x"]["r"], 0)
        sent = self.call(self.srv.h_talent_alloc, pi=1001, ta="7:7:1:1")
        self.assertEqual(dict(sent)["x"]["r"], 0)

    def test_soul_unequip_then_equip(self):
        slots = gs_souls = petlevel.parse_souls(self.pet["sg"])
        self.assertGreater(len(slots), 0)
        bag_before = len(self.player.souls)
        sent = self.call(self.srv.h_soul_unequip, pi=1001, i=0)
        self.assertEqual(dict(sent)["x"]["r"], 1)
        self.assertEqual(len(self.player.souls), bag_before + 1)
        self.assertEqual(len(petlevel.parse_souls(self.pet["sg"])), len(slots) - 1)
        sid = self.player.souls[-1]["sid"]
        sent = self.call(self.srv.h_soul_equip, pi=1001, sid=sid)
        self.assertEqual(dict(sent)["x"]["r"], 1)
        self.assertEqual(len(petlevel.parse_souls(self.pet["sg"])), len(slots))
        self.assertEqual(len(self.player.souls), bag_before)

    def test_soul_list_payload(self):
        sent = self.call(self.srv.h_soul_list, pi=1001)
        body = dict(sent)["x"]
        self.assertEqual(body["r"], 1)
        self.assertTrue(body["slots"])
        self.assertTrue(body["bag"])
        self.assertEqual(body["limits"], [0, 15, 30])


if __name__ == "__main__":
    unittest.main(verbosity=2)
