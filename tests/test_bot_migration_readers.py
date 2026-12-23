"""Reading another bot's export: its SQL text, the three bots' tables, and files that must be refused."""

from __future__ import annotations

import gzip
import io
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from app.services.bot_migration.bundle import BundleError, read_bundle
from app.services.bot_migration.mysql_dump import DumpError, read_tables
from tests.bot_migration_support import (
    BUYER,
    CREDIT_REP,
    MAIN_TOKEN,
    OWNER,
    REP,
    SHOP_BUYER,
    dump,
    mirza_tables,
    pasarguardbot_tables,
    write_mirza_archive,
    write_zip,
)

WANTED = {"t": {"a", "b"}}


def read(text: str) -> list[dict[str, str | None]]:
    return read_tables(io.StringIO(text), WANTED).get("t", [])


class DumpReaderTests(unittest.TestCase):
    def test_quotes_escapes_and_separators_inside_text_do_not_cut_a_row(self) -> None:
        rows = read(r"""INSERT INTO `t` (`a`,`b`) VALUES (1,'it\'s; a ''quote''),(2'),(NULL,0x6162),(-2.5,'x\\');""")
        self.assertEqual(rows, [{"a": "1", "b": "it's; a 'quote'),(2"}, {"a": None, "b": "ab"}, {"a": "-2.5", "b": "x\\"}])

    def test_rows_without_column_names_follow_the_table_structure(self) -> None:
        text = "CREATE TABLE `t` (\n  `b` int(11) NOT NULL,\n  `skip` text,\n  `a` text,\n  PRIMARY KEY (`b`)\n);\nINSERT INTO `t` VALUES (1,'s','x');"
        self.assertEqual(read(text), [{"b": "1", "a": "x"}])

    def test_a_statement_longer_than_one_read_is_kept_whole(self) -> None:
        long = "x" * 3_000_000
        self.assertEqual(read(f"INSERT INTO t (a,b) VALUES (1,'{long}');\n")[0]["b"], long)

    def test_a_dump_that_stops_in_the_middle_is_refused(self) -> None:
        for text in ("INSERT INTO `t` (`a`,`b`) VALUES (1,'x'),(2,'y", "INSERT INTO `t` (`a`,`b`) VALUES (1,'x'),(2"):
            with self.subTest(text=text), self.assertRaises(DumpError):
                read(text)


class BundleTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_a_mirza_export_gives_people_balances_services_and_representatives(self) -> None:
        bundle = read_bundle(write_mirza_archive(self.folder / "e.tar.gz"))
        data = bundle.data
        self.assertEqual(data.kind, "mirza")
        self.assertEqual((bundle.identity.token, bundle.identity.username, bundle.identity.admin_ids), (MAIN_TOKEN, "OldShopBot", [OWNER]))
        self.assertEqual({tid: user.balance for tid, user in data.users.items()},
                         {OWNER: 1000, BUYER: 25000, REP: 700000, SHOP_BUYER: 0, CREDIT_REP: -30000, 1006: -500})
        self.assertEqual(data.users[BUYER].referrer_id, OWNER)
        self.assertTrue(data.users[BUYER].trial_used)
        self.assertEqual(data.users[1006].block_reason, "اسپم' <b>")
        self.assertEqual([s.username for s in data.services], ["Buyer_1", "shop_1", "gone_1", "other_1", "trial_1"])
        self.assertEqual(data.services[1].shop_owner_id, REP)
        self.assertEqual(sorted(o.kind for o in data.orders), ["addon", *["purchase"] * 4, "renewal"])
        # The old bot writes Tehran time.
        self.assertEqual(data.topups[0].at, datetime(2024, 3, 1, 6, 30, tzinfo=timezone.utc))
        self.assertEqual(data.representatives[REP].shop_balances, {SHOP_BUYER: 15000})
        self.assertEqual(data.representatives[REP].gb_price, 2500)
        self.assertEqual(data.representatives[CREDIT_REP].credit_limit, 100000)
        self.assertEqual([issue.kind for issue in data.issues], ["pending_payment"])

    def test_the_wallets_of_a_representative_bot_are_reported_when_the_file_lacks_them(self) -> None:
        path = self.folder / "db.sql"
        path.write_text(dump(mirza_tables()), encoding="utf-8")
        self.assertIn("shop_balances_missing", [issue.kind for issue in read_bundle(path).data.issues])

    def test_faoxima_is_recognised_by_its_ledgers_and_read_from_its_backup(self) -> None:
        text = dump({**mirza_tables(), "wallet_ledger": [{"id": 1}]})
        path = write_zip(self.folder / "f.zip", {"backup.sql": text, ".env": f"TELEGRAM_BOT_TOKEN={MAIN_TOKEN}\nTELEGRAM_ADMIN_ID={OWNER}\n"})
        bundle = read_bundle(path)
        self.assertEqual((bundle.data.kind, len(bundle.data.users), bundle.identity.token), ("faoxima", 6, MAIN_TOKEN))

    def test_a_pasarguardbot_backup_gives_panel_ids_and_representatives(self) -> None:
        path = write_zip(self.folder / "p.zip", {"database.sql": dump(pasarguardbot_tables()), ".env": f"BOT_TOKEN='{MAIN_TOKEN}'\nADMIN_ID=1,2\n"})
        bundle = read_bundle(path)
        data = bundle.data
        self.assertEqual((data.kind, bundle.identity.admin_ids), ("pasarguardbot", [1, 2]))
        self.assertEqual((data.services[0].panel_user_id, data.users[BUYER].balance), (11, 40000))
        self.assertEqual((data.representatives[REP].gb_price, data.representatives[REP].panel_users), (1800, [("5", 12)]))
        self.assertEqual(data.representatives[1009].panel_admins, ["rep_admin"])
        self.assertEqual(data.plans[0].name, "۲۰ گیگ ۳۰ روزه")

    def test_a_packed_sql_file_is_read(self) -> None:
        path = self.folder / "db.sql.gz"
        path.write_bytes(gzip.compress(dump(mirza_tables()).encode()))
        self.assertEqual(len(read_bundle(path).data.users), 6)

    def test_a_digit_like_sign_in_an_id_is_reported_not_a_crash(self) -> None:
        tables = mirza_tables()
        tables["user"].append({**tables["user"][0], "id": "12²"})
        path = self.folder / "odd.sql"
        path.write_text(dump(tables), encoding="utf-8")
        data = read_bundle(path).data
        self.assertEqual((len(data.users), [i.subject for i in data.issues if i.kind == "bad_user"]), (6, ["12²"]))

    def test_files_that_are_not_an_export_are_refused_with_a_message(self) -> None:
        broken = write_mirza_archive(self.folder / "cut.tar.gz").read_bytes()[:-400]
        cases = {
            "text.sql": b"hello", "empty.sql": b"", "cut.tar.gz": broken, "other.sql": dump({"wp_posts": [{"id": 1}]}).encode(),
        }
        for name, raw in cases.items():
            path = self.folder / f"case-{name}"
            path.write_bytes(raw)
            with self.subTest(name=name), self.assertRaises(BundleError) as caught:
                read_bundle(path)
            self.assertNotIn(str(self.folder), str(caught.exception))
        with self.assertRaises(BundleError):
            read_bundle(write_zip(self.folder / "no-sql.zip", {"a.txt": "x"}))


if __name__ == "__main__":
    unittest.main()
