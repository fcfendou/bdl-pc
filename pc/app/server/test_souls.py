"""Tests for the soul hunt roll and hunt/swap server actions."""
import asyncio
import random
import unittest

import game_server as gs
import souls


class SoulRollTest(unittest.TestCase):
    def test_roll_returns_known_soul(self):
        rng = random.Random(1)
        for _ in range(50):
            di, lv = souls.roll(rng)
            self.assertIn(di, souls.souls())
            self.assertTrue(1 <= lv <= souls.MAX_LEVEL)

    def test_quality_distribution(self):
        rng = random.Random(2)
        from collections import Counter
        c = Counter(souls.ITEMS[di]["quality"] for di, _ in
                    (souls.roll(rng) for _ in range(2000)))
        self.assertGreater(c["蓝色"], c["紫色"])
        self.assertGreater(c["紫色"], c["橙色"])
        self.assertGreater(c["橙色"], c["金色"])

    def test_label_has_property(self):
        di, lv = souls.roll(random.Random(3))
        label = souls.label(di, lv)
        self.assertIn("魂", label, "妖魂名字里应有 战魂/守魂/命魂/速魂")
        self.assertIn("Lv", label)


class HuntServerTest(unittest.TestCase):
    def setUp(self):
        self.srv = gs.GameServer.__new__(gs.GameServer)
        self.player = gs.Player(1, "tester")
        self.srv.save_player_state = lambda p: None
        self.player.pets = [self.srv.make_pet(1001, 1, 1, 1)]
        self.srv.users = {"tester": self.player}
        self.srv.by_name = {}

    def test_hunt_adds_to_bag(self):
        before = len(self.player.souls)
        soul = self.srv.hunt_soul(self.player)
        self.assertEqual(len(self.player.souls), before + 1)
        self.assertIn(soul["sid"], [x["sid"] for x in self.player.souls])

    def test_swap_moves_souls_both_ways(self):
        pet = self.player.pets[0]
        slots = gs.petlevel.parse_souls(pet["sg"])
        before_bag = list(self.player.souls)
        bag_sid = self.player.souls[-1]["sid"]
        bag_di = self.player.souls[-1]["di"]
        cmd = {"user": "tester", "action": "swap", "pet": 1001, "i": 0,
               "sid": bag_sid}
        self.assertTrue(self.srv.apply_ui_command(cmd))
        new_slots = gs.petlevel.parse_souls(pet["sg"])
        self.assertEqual(new_slots[0][0], bag_di, "槽位换成背包里的妖魂")
        self.assertEqual(len(new_slots), len(slots))
        self.assertEqual(len(self.player.souls), len(before_bag),
                         "背包数量不变：换上一个、退回一个")
        self.assertTrue(any(x["di"] == slots[0][0] and x["lv"] == slots[0][1]
                            for x in self.player.souls),
                        "被换下的妖魂回到背包")

    def test_hunt_command(self):
        before = len(self.player.souls)
        self.assertTrue(self.srv.apply_ui_command(
            {"user": "tester", "action": "hunt", "pet": 1001}))
        self.assertEqual(len(self.player.souls), before + 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
