"""Duplicate cleanup and one-time, no-dual card sale rules."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from grader import accounts, cleanup, profiles  # noqa: E402
from PIL import Image  # noqa: E402


def small_png(color) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (12, 16), color).save(buf, "PNG")
    return buf.getvalue()


class CleanupAndSalesTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._env = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._env.start()
        self.addCleanup(self._env.stop)
        self.user = {"id": "user-1", "email": "user@example.com", "name": "User"}

    def payload(self, side="front", number="4", **extra):
        data = {
            "game": "pokemon", "set": "Base Set", "number": number, "name": "Charizard",
            "year": "1999", "scale": "bgs", "grade": 9.5, "side": side,
            "subgrades": {"centering": 9.5, "corners": 9.5, "edges": 9.5, "surface": 9.5},
            "photo": "", "flaws": [], "breakdown": {},
        }
        data.update(extra)
        return data

    def add_pair(self, number="4", game="pokemon", **extra):
        front = accounts.add(self.user["id"],
                             self.payload("front", number, game=game, **extra),
                             side="front")[0]
        back = accounts.add(self.user["id"],
                            self.payload("back", number, game=game, **extra),
                            side="back")[0]
        return front, back

    def test_cleanup_removes_duplicate_photos_and_card_records(self):
        key = accounts.key(self.user["id"])
        folder = accounts.root() / "pictures" / key
        folder.mkdir(parents=True, exist_ok=True)
        raw = small_png((200, 30, 30))
        other_raw = small_png((20, 200, 30))
        old_name = "20261217-010000_front_aaaaaaaaaaaaaaaa.png"
        new_name = "20261221-010000_front_aaaaaaaaaaaaaaaa.png"
        unused_name = "20261217-020000_front_bbbbbbbbbbbbbbbb.png"
        (folder / old_name).write_bytes(raw)
        (folder / new_name).write_bytes(raw)
        (folder / unused_name).write_bytes(other_raw)
        (folder / "leftover.png.tmp").write_bytes(raw)

        card = accounts.card_of(self.payload("front", photo=old_name), "front")
        other_card = accounts.card_of(
            self.payload("front", number="5", photo=new_name), "front")
        card["for_sale"] = True
        sold = {"method": "direct", "amount": "10.00", "paid_at": "2026-12-21T00:00:00Z"}
        duplicate = dict(card)
        duplicate["sold"] = sold
        card["price"] = 12.0
        list_path = accounts.folder() / (key + ".json")
        list_path.write_text(json.dumps({"cards": [card, other_card, duplicate, dict(card)]}),
                             encoding="utf-8")

        dry = cleanup.clean_all(apply=False)
        self.assertEqual(dry["duplicate_cards"], 2)
        self.assertEqual(dry["duplicate_photos"], 1)
        self.assertEqual(dry["leftover_photos"], 1)
        self.assertEqual(dry["temp_files"], 1)
        self.assertEqual(dry["photo_refs_updated"], 1)
        self.assertTrue((folder / old_name).exists())
        self.assertEqual(len(json.loads(list_path.read_text(encoding="utf-8"))["cards"]), 4)

        report = cleanup.clean_all(apply=True)
        self.assertEqual(report["duplicate_cards"], 2)
        self.assertEqual(report["duplicate_photos"], 1)
        self.assertEqual(report["leftover_photos"], 1)
        self.assertEqual(report["temp_files"], 1)
        self.assertEqual(report["photo_refs_updated"], 1)
        self.assertFalse((folder / old_name).exists())
        self.assertTrue((folder / new_name).exists())
        self.assertFalse((folder / unused_name).exists())
        self.assertFalse((folder / "leftover.png.tmp").exists())
        saved = json.loads(list_path.read_text(encoding="utf-8"))["cards"]
        self.assertEqual(len(saved), 2)
        kept = next(row for row in saved if row["id"] == card["id"])
        self.assertEqual(kept["photo"], new_name)
        self.assertEqual(kept["sold"], sold)
        self.assertTrue(kept["for_sale"])
        self.assertTrue(accounts.sold_ledger(self.user["id"]))

    def test_cleanup_writes_updated_photo_ref_without_duplicate_card_records(self):
        key = accounts.key(self.user["id"])
        folder = accounts.root() / "pictures" / key
        folder.mkdir(parents=True, exist_ok=True)
        raw = small_png((200, 30, 30))
        old_name = "20261217-010000_front_cccccccccccccccc.png"
        new_name = "20261221-010000_front_cccccccccccccccc.png"
        (folder / old_name).write_bytes(raw)
        (folder / new_name).write_bytes(raw)
        first = accounts.card_of(self.payload("front", photo=old_name), "front")
        second = accounts.card_of(
            self.payload("front", number="5", photo=new_name), "front")
        list_path = accounts.folder() / (key + ".json")
        list_path.write_text(json.dumps({"cards": [first, second]}), encoding="utf-8")

        report = cleanup.clean_all(apply=True)
        self.assertEqual(report["duplicate_cards"], 0)
        self.assertEqual(report["duplicate_photos"], 1)
        self.assertEqual(report["photo_refs_updated"], 1)
        self.assertTrue(report["details"][0]["list_updated"])
        self.assertFalse((folder / old_name).exists())
        self.assertTrue((folder / new_name).exists())
        saved = json.loads(list_path.read_text(encoding="utf-8"))["cards"]
        self.assertEqual(len(saved), 2)
        self.assertTrue(all(row["photo"] == new_name for row in saved))

    def test_cleanup_removes_duplicate_physical_card_groups(self):
        slab = {"slab_company": "PSA", "cert_number": "12345678"}
        first_front = accounts.card_of(
            self.payload("front", number="4", game="pokemon", **slab), "front")
        first_back = accounts.card_of(
            self.payload("back", number="4", game="pokemon", **slab), "back")
        second_front = accounts.card_of(
            self.payload("front", number="4", game="sports", **slab), "front")
        second_back = accounts.card_of(
            self.payload("back", number="4", game="sports", **slab), "back")
        for card in (first_front, first_back, second_front, second_back):
            card["for_sale"] = True
        key = accounts.key(self.user["id"])
        list_path = accounts.folder() / (key + ".json")
        list_path.write_text(json.dumps(
            {"cards": [first_front, first_back, second_front, second_back]}),
            encoding="utf-8")
        report = cleanup.clean_all(apply=True)
        self.assertEqual(report["duplicate_cards"], 2)
        saved = json.loads(list_path.read_text(encoding="utf-8"))["cards"]
        self.assertEqual(len(saved), 2)
        self.assertEqual({row["game"] for row in saved}, {"pokemon"})

    def test_cleanup_removes_ungraded_cards_and_leftover_photos(self):
        key = accounts.key(self.user["id"])
        folder = accounts.root() / "pictures" / key
        folder.mkdir(parents=True, exist_ok=True)
        used_name = "20261221-010000_front_eeeeeeeeeeeeeeee.png"
        ungraded_photo = "20261221-020000_front_ffffffffffffffff.png"
        orphan_name = "20261221-030000_front_1111111111111111.png"
        (folder / used_name).write_bytes(small_png((200, 30, 30)))
        (folder / ungraded_photo).write_bytes(small_png((30, 30, 200)))
        (folder / orphan_name).write_bytes(small_png((20, 200, 30)))
        graded_card = accounts.card_of(self.payload("front", photo=used_name), "front")
        ungraded = accounts.card_of(
            self.payload("front", number="9", grade=None, photo=ungraded_photo), "front")
        list_path = accounts.folder() / (key + ".json")
        list_path.write_text(json.dumps({"cards": [graded_card, ungraded]}), encoding="utf-8")

        report = cleanup.clean_all(apply=True)
        self.assertEqual(report["ungraded_cards"], 1)
        self.assertEqual(report["leftover_photos"], 2)
        saved = json.loads(list_path.read_text(encoding="utf-8"))["cards"]
        self.assertEqual([row["id"] for row in saved], [graded_card["id"]])
        self.assertTrue((folder / used_name).exists())
        self.assertFalse((folder / ungraded_photo).exists())
        self.assertFalse((folder / orphan_name).exists())

    def test_cleanup_clears_missing_photo_references(self):
        key = accounts.key(self.user["id"])
        folder = accounts.root() / "pictures" / key
        folder.mkdir(parents=True, exist_ok=True)
        missing_name = "20261221-010000_front_2222222222222222.png"
        card = accounts.card_of(self.payload("front", photo=missing_name), "front")
        list_path = accounts.folder() / (key + ".json")
        list_path.write_text(json.dumps({"cards": [card]}), encoding="utf-8")
        report = cleanup.clean_all(apply=True)
        self.assertEqual(report["missing_photo_refs"], 1)
        saved = json.loads(list_path.read_text(encoding="utf-8"))["cards"]
        self.assertEqual(saved[0]["photo"], "")

    def test_cleanup_keeps_unsaved_visitor_photo_without_a_list(self):
        guest_key = accounts.key("visitor:unsaved-probe")
        folder = accounts.root() / "pictures" / guest_key
        folder.mkdir(parents=True, exist_ok=True)
        photo = folder / "20261221-040000_front_3333333333333333.png"
        photo.write_bytes(small_png((70, 70, 70)))
        report = cleanup.clean_all(apply=True)
        self.assertEqual(report["leftover_photos"], 0)
        self.assertTrue(photo.exists())
        self.assertTrue(folder.is_dir())

    def test_cleanup_removes_guest_archive_that_duplicates_a_profile(self):
        profiles.save_profile(self.user)
        owner_key = accounts.key(self.user["id"])
        guest_key = accounts.key("visitor:guest123")
        folder = accounts.root() / "pictures" / owner_key
        folder.mkdir(parents=True, exist_ok=True)
        photo_name = "20261221-010000_front_dddddddddddddddd.png"
        raw = small_png((200, 30, 30))
        (folder / photo_name).write_bytes(raw)
        owner_card = accounts.card_of(self.payload("front", photo=photo_name), "front")
        list_path = accounts.folder() / (owner_key + ".json")
        list_path.write_text(json.dumps({"cards": [owner_card]}), encoding="utf-8")

        guest_folder = accounts.root() / "pictures" / guest_key
        guest_folder.mkdir(parents=True, exist_ok=True)
        (guest_folder / photo_name).write_bytes(raw)
        guest_list = accounts.folder() / (guest_key + ".json")
        guest_list.write_text(json.dumps({"cards": [dict(owner_card)]}), encoding="utf-8")

        report = cleanup.clean_all(apply=True)
        self.assertEqual(report["duplicate_archives"], 1)
        self.assertFalse(guest_list.exists())
        self.assertFalse(guest_folder.exists())
        self.assertTrue(list_path.exists())
        self.assertTrue((folder / photo_name).exists())

    def test_sold_card_cannot_be_listed_again_after_remove(self):
        front, back = self.add_pair()
        accounts.set_for_sale(self.user["id"], front["id"], True)
        accounts.mark_sold_direct(self.user["id"], front["id"])
        sold = accounts.sold_ledger(self.user["id"])
        self.assertTrue(sold)
        accounts.remove(self.user["id"], front["id"])
        accounts.add(self.user["id"], self.payload("front"), side="front")
        accounts.add(self.user["id"], self.payload("back"), side="back")
        saved = {row["side"]: row for row in accounts.read(self.user["id"])}
        self.assertIsNotNone(saved["front"]["sold"])
        with self.assertRaisesRegex(ValueError, "sold card"):
            accounts.set_for_sale(self.user["id"], saved["front"]["id"], True)
        self.assertEqual(accounts.active_for_sale(accounts.read(self.user["id"]), sold), [])

    def test_second_sale_does_not_overwrite_first_sale(self):
        front, back = self.add_pair()
        accounts.set_for_sale(self.user["id"], front["id"], True)
        key = accounts.key(self.user["id"])
        first = {"buyer_key": "b1", "amount": "10.00", "paid_at": "2026-12-21T00:00:00Z"}
        self.assertIsNotNone(accounts.mark_sold_by_key(key, front["id"], first))
        second = {"buyer_key": "b2", "amount": "10.00", "paid_at": "2026-12-21T00:01:00Z"}
        self.assertIsNone(accounts.mark_sold_by_key(key, back["id"], second))
        saved = accounts.get_by_key(key, front["id"])
        self.assertEqual(saved["sold"]["buyer_key"], "b1")

    def test_same_card_cannot_have_dual_active_sales(self):
        front, back = self.add_pair()
        accounts.set_for_sale(self.user["id"], front["id"], True)
        other_front, other_back = self.add_pair(game="sports")
        # A different card can be listed at the same time.
        accounts.set_for_sale(self.user["id"], other_front["id"], True)
        active = accounts.active_for_sale(accounts.read(self.user["id"]),
                                          accounts.sold_ledger(self.user["id"]))
        self.assertEqual(len(active), 2)

        # A second record with a new base id but the same slab cert is also blocked.
        accounts.set_details(self.user["id"], front["id"], price="50.00",
                             slab_company="PSA", cert_number="12345678")
        cert_front, cert_back = self.add_pair(number="99")
        accounts.set_details(self.user["id"], cert_front["id"], price="50.00",
                             slab_company="PSA", cert_number="12345678")
        with self.assertRaisesRegex(ValueError, "already for sale"):
            accounts.set_for_sale(self.user["id"], cert_front["id"], True)

    def test_same_slab_cert_cannot_be_sold_twice_under_another_card(self):
        front, back = self.add_pair()
        accounts.set_details(self.user["id"], front["id"], price="50.00",
                             slab_company="PSA", cert_number="87654321")
        accounts.set_for_sale(self.user["id"], front["id"], True)
        accounts.mark_sold_direct(self.user["id"], front["id"])
        other_front, other_back = self.add_pair(number="77")
        accounts.set_details(self.user["id"], other_front["id"], price="50.00",
                             slab_company="PSA", cert_number="87654321")
        with self.assertRaisesRegex(ValueError, "sold card"):
            accounts.set_for_sale(self.user["id"], other_front["id"], True)


if __name__ == "__main__":
    unittest.main()
