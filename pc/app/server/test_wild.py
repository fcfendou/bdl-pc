"""Tests for scene-driven wild monsters, follow whitelist and outfits."""
import asyncio
import os
import unittest

import game_server as gs
import searchmon


class WildTableTest(unittest.TestCase):
    def test_school_has_only_school_monsters(self):
        rows = searchmon.scene_monsters("A", "School")
        self.assertTrue(rows)
        names = {r["name"] for r in rows}
        # 公园专属怪不能出在学校
        self.assertNotIn("D吊死鬼", names)
        self.assertNotIn("C老战神", names)

    def test_weights_are_normalised(self):
        for scene, rows in (searchmon.WILD.get("A") or {}).items():
            total = sum(float(r["weight"]) for r in rows["monsters"])
            self.assertAlmostEqual(total, 1.0, places=2,
                                   msg=f"{scene} 权重和应为 1")

    def test_unknown_scene_returns_none(self):
        self.assertIsNone(searchmon.pick_for_scene("NoSuchMap", "A"))

    def test_pick_stays_inside_scene(self):
        import random
        rng = random.Random(7)
        allowed = {r["race"] for r in searchmon.scene_monsters("A", "HotSpring")}
        for _ in range(50):
            row = searchmon.pick_for_scene("HotSpring", "A", rng)
            self.assertIn(row["race"], allowed)

    def test_tier_mapping(self):
        self.assertEqual(searchmon.tier_for_phone(1), "D")
        self.assertEqual(searchmon.tier_for_phone(2), "C")
        self.assertEqual(searchmon.tier_for_phone(3), "B")
        self.assertEqual(searchmon.tier_for_phone(4), "A")


class FollowWhitelistTest(unittest.TestCase):
    def test_only_races_with_skins(self):
        self.assertIn(72, gs.FOLLOW_RACES)      # stubs/a020072.swf
        self.assertIn(61, gs.FOLLOW_RACES)      # a020061[1].swf
        self.assertNotIn(1, gs.FOLLOW_RACES)    # 唐小妖 没有场景皮肤

    def test_handler_rejects_skinless_race(self):
        srv = gs.GameServer.__new__(gs.GameServer)
        player = gs.Player(1, "tester")
        player.pets = [srv.make_pet(1001, 1, 1, 1)]      # 唐小妖
        srv.save_player_state = lambda p: None
        sent = []

        class FakeSession:
            pass

        sess = FakeSession()
        sess.player = player

        async def reply(cmd, **fields):
            sent.append((cmd, fields))

        async def chat(text):
            sent.append(("chat", {"t": text}))

        sess.reply = reply
        sess.chat = chat
        asyncio.run(srv.h_pet_follow(sess, 5, "5_3_8", {"id": 1001}))
        self.assertEqual(dict(sent)["5_3_8"]["r"], 0)
        self.assertEqual(player.follow_pet_id, 0)


class OutfitTest(unittest.TestCase):
    def test_every_part_exists_in_dump(self):
        dump = "D:/bdl"
        if not os.path.isdir(dump):
            self.skipTest("dump not mounted")
        names = [n.lower() for n in os.listdir(dump)]
        for key, outfit in gs.OUTFITS.items():
            for cid in outfit["clothes"]:
                asset = f"a{cid:06d}"
                self.assertTrue(any(n.startswith(asset) for n in names),
                                f"{key} 缺少部件 {cid} ({asset})")

    def test_male_outfits_use_pants_not_skirts(self):
        for key in ("male_spiky", "male_coat"):
            self.assertIn(key, gs.OUTFITS)
            self.assertIn(287, gs.OUTFITS[key]["clothes"], "男装必须用长裤 287")
            self.assertNotIn(295, gs.OUTFITS[key]["clothes"], "295 是裙子")
            self.assertNotIn(280, gs.OUTFITS[key]["clothes"], "280 是女发型")


if __name__ == "__main__":
    unittest.main(verbosity=2)
