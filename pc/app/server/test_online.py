"""Tests for 在线奖励 (16_1/16_2), 玩家改名 and 妖怪改名."""
import asyncio
import time
import unittest

import game_server as gs


class FakeSession:
    def __init__(self, player):
        self.player = player
        self.sent = []

    async def reply(self, cmd, **fields):
        self.sent.append((cmd, fields))

    async def chat(self, text):
        self.sent.append(("chat", {"t": text}))


class OnlineAwardTest(unittest.TestCase):
    def setUp(self):
        self.srv = gs.GameServer.__new__(gs.GameServer)
        self.player = gs.Player(1, "tester")
        self.srv.save_player_state = lambda p: None
        self.srv.by_name = {}
        self.player.pets = [self.srv.make_pet(1001, 1, 1, 1)]
        self.sess = FakeSession(self.player)

    def run_info(self):
        asyncio.run(self.srv.h_online_info(self.sess, 16, "16_1", {}))
        return dict(self.sess.sent)["16_1"]

    def run_gift(self, aid):
        before = len(self.sess.sent)
        asyncio.run(self.srv.h_online_gift(self.sess, 16, "16_2", {"gi": aid}))
        return dict(self.sess.sent[before:])["16_2"]

    def test_info_shape(self):
        info = self.run_info()
        self.assertIn("mot", info)
        for aid in gs.ONLINE_AWARD:
            self.assertIn(f"p{aid}", info)

    def test_cannot_claim_early(self):
        r = self.run_gift(1)
        self.assertEqual(r["r"], 0)

    def test_claim_after_threshold(self):
        self.player.online_since = int(time.time()) - 6 * 60   # 6 minutes
        before_gold = self.player.gold
        r = self.run_gift(1)
        self.assertEqual(r["r"], 1)
        self.assertEqual(self.player.gold, before_gold + 300)
        pushes = [c for c, _ in self.sess.sent]
        self.assertIn("2_0", pushes)
        r2 = self.run_gift(1)
        self.assertEqual(r2["r"], 0, "不能重复领")

    def test_item_award(self):
        self.player.online_since = int(time.time()) - 16 * 60
        before = self.player.items.get(1, 0)
        r = self.run_gift(2)
        self.assertEqual(r["r"], 1)
        self.assertEqual(self.player.items.get(1, 0), before + 2)


class RenameTest(unittest.TestCase):
    def setUp(self):
        self.srv = gs.GameServer.__new__(gs.GameServer)
        self.player = gs.Player(1, "tester")
        self.srv.save_player_state = lambda p: None
        self.srv.by_name = {}
        self.srv.users = {"tester": self.player}
        self.player.pets = [self.srv.make_pet(1001, 1, 1, 1)]
        self.sess = FakeSession(self.player)

    def test_pet_rename(self):
        asyncio.run(self.srv.h_rename_pet(self.sess, 5, "5_3_121",
                                          {"pi": 1001, "nn": "小黑"}))
        self.assertEqual(self.player.pets[0]["nna"], "小黑")
        self.assertEqual(dict(self.sess.sent)["5_3_121"]["r"], 1)
        self.assertIn("5_3_0", [c for c, _ in self.sess.sent])

    def test_pet_rename_rejects_empty(self):
        asyncio.run(self.srv.h_rename_pet(self.sess, 5, "5_3_121",
                                          {"pi": 1001, "nn": "  "}))
        self.assertEqual(dict(self.sess.sent)["5_3_121"]["r"], 0)

    def test_player_rename(self):
        ok = self.srv.apply_ui_command(
            {"user": "tester", "action": "rename_player", "name": "阿豪"})
        self.assertTrue(ok)
        self.assertEqual(self.player.display_name, "阿豪")
        self.assertEqual(self.player.to_user_vars()["nn"], "阿豪")

    def test_player_rename_rejects_long(self):
        self.srv.apply_ui_command(
            {"user": "tester", "action": "rename_player", "name": "x" * 20})
        self.assertNotEqual(self.player.display_name, "x" * 20)


if __name__ == "__main__":
    unittest.main(verbosity=2)
