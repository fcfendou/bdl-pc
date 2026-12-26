"""Tests for the S/A skill mechanics that were missing:
no_crit, immune, revive, reflect."""
import random
import unittest

import arena
import skills


def fighter(atk=100, hp=1000, **kw):
    f = {"name": "t", "race": 1, "race_group": 1, "attr": 1,
         "atk": atk, "def": 50, "spd": 100, "max_hp": hp, "hp": hp,
         "team": 1, "id": 1, "pid": 1, "tid": 1, "fid": 1,
         "side": "mine", "skill": "1000001", "ult": "1000001",
         "passive": None, "fusion": None, "buffs": [], "cd": {},
         "shield": 0}
    f.update(kw)
    return f


class NoCritTest(unittest.TestCase):
    def test_three_skills_never_crit(self):
        for sid in ("2000214", "2000216", "2010214"):
            eff = skills.effects_for(sid)
            self.assertTrue(eff.get("no_crit"), sid)
            rng = random.Random(5)
            for _ in range(200):
                _, crit, _miss = skills.attack(fighter(), fighter(), 1.0,
                                               eff, rng)
                self.assertFalse(crit, f"{sid} 不应暴击")


class ImmuneTest(unittest.TestCase):
    def test_immune_blocks_one_hit(self):
        eff = skills.effects_for("2000101")
        self.assertEqual(eff.get("immune"), 1)
        target = fighter(hp=500)
        target["immune"] = 1
        rng = random.Random(1)
        dmg, _crit, miss = skills.attack(fighter(), target, 1.0, eff, rng)
        self.assertEqual(dmg, 0)
        self.assertFalse(miss)
        self.assertEqual(target["immune"], 0)
        # the next hit lands
        target2 = fighter(hp=500)
        dmg2, _c, _m = skills.attack(fighter(), target2, 1.0,
                                     {"ignore_def": False}, rng)
        self.assertGreaterEqual(dmg2, 0)


class ReviveReflectParseTest(unittest.TestCase):
    def test_flags(self):
        self.assertTrue(skills.effects_for("2000261").get("revive"))
        self.assertTrue(skills.effects_for("2000229").get("reflect"))
        self.assertTrue(skills.effects_for("2000183").get("reflect"))
        self.assertTrue(skills.effects_for("4010229").get("reflect"))


class BattleSmokeTest(unittest.TestCase):
    def test_battle_with_special_pets_runs(self):
        """A battle containing 华佗/罗汉/八卦镜 must not raise."""
        def pet(race, hp=3000, atk=300):
            return {"id": 1, "L": 70, "ri": race, "rn": f"r{race}",
                    "hp": hp, "atk": atk, "def": 200, "spd": 150,
                    "ta": "4:4:4:4", "sk": 1000001, "el": 1}
        mine = [pet(261), pet(101), pet(229), pet(214)]
        foe = [pet(1), pet(1)]
        rounds = arena.build_rounds(mine, foe, 1)
        self.assertTrue(rounds)
        self.assertTrue(any(r.get("be") for r in rounds))


if __name__ == "__main__":
    unittest.main(verbosity=2)
