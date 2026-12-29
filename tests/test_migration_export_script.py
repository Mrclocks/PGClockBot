"""The command the operator runs on the old bot's server, run for real with stand-ins for its database, cron and network."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from app.services.bot_migration import transfer
from app.services.bot_migration.bundle import Bundle, read_bundle
from tests.bot_migration_support import (
    BUYER,
    MAIN_TOKEN,
    OWNER,
    REP,
    SHOP_BUYER,
    SHOP_TOKEN,
    dump,
    mirza_tables,
    pasarguardbot_tables,
)

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "migration_export.sh"
CRON = "*/1 * * * * curl https://old.example.com/cronbot/a.php\n0 0 * * * /usr/bin/other\n"
WEBHOOK = "https://old.example.com/index.php?secret=ab&x=1"
DATABASE_CLIENT = """#!/bin/bash
case "$*" in *"SHOW TABLES"*) cat "$FAKE/tables" ;; *"FROM botsaz"*) echo "$FAKE_SHOP_TOKEN" ;; *) exit 1 ;; esac
"""
DOCKER = """#!/bin/bash
case "$1 $*" in
  "ps "*ancestor=faoxima*) echo faoxima-app-1 ;;
  "ps "*service=db*) echo faoxima-db-1 ;;
  "ps "*pasarguardbot-mariadb*) echo pasarguardbot-mariadb ;;
  "ps "*pasarguardbot*) echo pasarguardbot ;;
  "ps ps") ;;
  "inspect "*Mounts*) echo "$FAKE_FOLDER" ;;
  "inspect "*project*) echo faoxima ;;
  "exec "*) shift 2; exec "$@" ;;
  "stop "*|"start "*) echo "$*" >>"$FAKE/docker" ;;
esac
"""
CURL = """#!/bin/bash
sent=""
while [ $# -gt 0 ]; do case "$1" in -T) cp "$2" "$FAKE/sent"; sent=1; shift ;; -H) echo "$2" >>"$FAKE/headers"; shift ;; esac; shift; done
if [ -n "$sent" ]; then printf 200; exit; fi
config="$(cat)"; echo "$config" >>"$FAKE/telegram"
[ -n "${FAKE_TELEGRAM_DOWN:-}" ] && exit 22
[ -n "${FAKE_DEAD_TOKEN:-}" ] && [[ "$config" == *"$FAKE_DEAD_TOKEN"* ]] && exit 22
[[ "$config" == *getWebhookInfo* ]] && echo '{"ok":true,"result":{"url":"https:\\/\\/old.example.com\\/index.php?secret=ab&x=1"}}'
exit 0
"""
CRONTAB = """#!/bin/bash
file="$FAKE/cron.$2"
case "$3" in -l) cat "$file" 2>/dev/null ;; -) cat >"$file" ;; *) cat "$3" >"$file" ;; esac
"""


@unittest.skipUnless(shutil.which("bash") and shutil.which("openssl"), "needs bash and openssl")
class ExportScriptTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name in ("bin", "fake", "www", "out"):
            (self.root / name).mkdir()
        self.fake = self.root / "fake"
        dumper = '#!/bin/bash\ncat "$FAKE/dump.sql"; echo "$*" >"$FAKE/dumped"\n'
        for name, text in {
            "mariadb": DATABASE_CLIENT, "mariadb-dump": dumper, "curl": CURL, "crontab": CRONTAB,
            "docker": '#!/bin/bash\nexit 1\n',
        }.items():
            self.command(name, text)
        (self.fake / "cron.www-data").write_text(CRON, encoding="utf-8")

    def command(self, name: str, text: str) -> None:
        path = self.root / "bin" / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def database(self, tables: dict) -> None:
        (self.fake / "dump.sql").write_text(dump(tables), encoding="utf-8")
        (self.fake / "tables").write_text("\n".join([*tables, "secrets_of_another_kind"]) + "\n", encoding="utf-8")

    def mirza(self) -> Path:
        bot = self.root / "www" / "mirzaprobotconfig"
        wallet = bot / "vpnbot" / f"{REP}RepShopBot" / "data" / str(SHOP_BUYER)
        wallet.mkdir(parents=True)
        (wallet / f"{SHOP_BUYER}.json").write_text('{"Balance": 15000}', encoding="utf-8")
        (bot / "botapi.php").write_text("<?php", encoding="utf-8")
        (bot / "config.php").write_text(
            "<?php\n$dbhost = 'localhost';\n$dbname = 'mirza';\n$usernamedb = 'mir';\n$passworddb = 'pa$s w0rd';\n"
            f"$APIKEY = '{MAIN_TOKEN}';\n$adminnumber = '{OWNER}';\n$domainhosts = 'old.example.com';\n$usernamebot = 'OldShopBot';\n",
            encoding="utf-8",
        )
        self.database(mirza_tables())
        return bot

    def run_script(self, *args: str, folder: Path | None = None, answer: str = "", **extra: str) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}", "FAKE": str(self.fake), "FAKE_FOLDER": str(folder or ""),
            "FAKE_SHOP_TOKEN": SHOP_TOKEN, "PGCLOCK_EXPORT_ANY_USER": "1", "PGCLOCK_EXPORT_SETTLE_SEC": "0", "PGCLOCK_EXPORT_WEB_ROOT": str(self.root / "www"),
            "PGCLOCK_EXPORT_OUT_DIR": str(self.root / "out"), "PGCLOCK_EXPORT_STATE_DIR": str(self.root / "state"),
            "PGCLOCK_EXPORT_PASARGUARDBOT_DIR": str(self.root / "pasarguardbot"), **extra,
        }
        return subprocess.run(["bash", str(SCRIPT), *args], env=env, input=answer, capture_output=True, text=True, check=False)

    def exported(self) -> Bundle:
        (file,) = (self.root / "out").iterdir()
        self.assertEqual(file.stat().st_mode & 0o077, 0, "only the owner may read the export")
        return read_bundle(file)

    def test_a_mirza_export_is_complete_and_names_no_password_in_the_output(self) -> None:
        self.mirza()
        done = self.run_script("--keep-running")
        self.assertEqual(done.returncode, 0, done.stderr)
        bundle = self.exported()
        self.assertEqual((len(bundle.data.users), bundle.data.users[BUYER].balance), (6, 25000))
        self.assertEqual(bundle.data.representatives[REP].shop_balances, {SHOP_BUYER: 15000})
        self.assertEqual(bundle.data.link_domain, "old.example.com")
        self.assertEqual((bundle.identity.token, bundle.identity.admin_ids), (MAIN_TOKEN, [OWNER]))
        self.assertNotIn("w0rd", done.stdout + done.stderr)
        self.assertNotIn(MAIN_TOKEN, done.stdout + done.stderr)
        self.assertNotIn("secrets_of_another_kind", (self.fake / "dumped").read_text(encoding="utf-8"))
        self.assertEqual((self.fake / "cron.www-data").read_text(encoding="utf-8"), CRON)

    def test_a_domain_the_bots_settings_tidy_in_a_second_line_is_still_read(self) -> None:
        config = self.mirza() / "config.php"
        with config.open("a", encoding="utf-8") as handle:
            handle.write("$domainhosts                = rtrim(preg_replace('#^https?://#', '', $domainhosts), '/');\n")
        self.assertEqual(self.run_script("--keep-running").returncode, 0)
        self.assertEqual(self.exported().data.link_domain, "old.example.com")

    def test_what_is_sent_opens_with_the_code_and_only_with_it(self) -> None:
        self.mirza()
        code = "ab" * 32
        for address in ("http://203.0.113.9:9000", "https://panel.example.com", "http://[2001:db8::1]:9000/"):
            with self.subTest(address=address):
                done = self.run_script("--to", address, "--code", code, "--keep-running")
                self.assertEqual(done.returncode, 0, done.stderr)
        headers = dict(line.split(": ", 1) for line in (self.fake / "headers").read_text(encoding="utf-8").splitlines())
        live = transfer.TransferCode(code, 0)
        opened = self.root / "opened"
        with patch.object(transfer, "current_code", return_value=live):
            self.assertTrue(transfer.sender_known(headers["X-Transfer-Id"]))
            transfer.open_sealed(self.fake / "sent", opened, headers["X-Transfer-Seal"])
        self.assertEqual(len(read_bundle(opened).data.users), 6)
        self.assertNotIn(code, str(headers))

    def test_an_address_that_is_not_one_is_refused_before_anything_is_read(self) -> None:
        self.mirza()
        for address in ("ftp://x", "http://a b", "http://x/$(id)", ""):
            with self.subTest(address=address):
                self.assertNotEqual(self.run_script("--to", address, "--code", "ab" * 32, "--keep-running").returncode, 0)
        self.assertEqual(list((self.root / "out").iterdir()), [])

    def test_the_final_move_stops_the_bot_and_undo_puts_everything_back(self) -> None:
        self.mirza()
        self.assertEqual(self.run_script(answer="2\n").returncode, 0)
        self.assertEqual((self.fake / "cron.www-data").read_text(encoding="utf-8"), "#pgclock# " + CRON)
        stopped = (self.fake / "telegram").read_text(encoding="utf-8")
        self.assertIn(f"bot{MAIN_TOKEN}/deleteWebhook", stopped)
        self.assertIn(f"bot{SHOP_TOKEN}/deleteWebhook", stopped)
        self.assertEqual(self.run_script("--undo").returncode, 0)
        self.assertEqual((self.fake / "cron.www-data").read_text(encoding="utf-8"), CRON)
        self.assertEqual((self.fake / "telegram").read_text(encoding="utf-8").count(f'"url={WEBHOOK}"'), 2)

    def test_a_stopped_bot_closes_every_page_but_the_subscription_links(self) -> None:
        config = self.mirza() / "config.php"
        config.chmod(0o640)
        before = config.read_text(encoding="utf-8")
        self.assertEqual(self.run_script("--stop").returncode, 0)
        shut = config.read_text(encoding="utf-8")
        self.assertEqual(self.run_script("--stop").returncode, 0)
        self.assertEqual(config.read_text(encoding="utf-8"), shut, "closing twice changes nothing")
        if php := shutil.which("php"):
            for page, code in (("payment/zarinpal.php", 503), ("index.php", 503), ("sub/index.php", 200)):
                script = "$_SERVER['SCRIPT_FILENAME'] = $argv[1]; http_response_code(200);" \
                    "register_shutdown_function(fn () => print(http_response_code())); include $argv[2];"
                done = subprocess.run([php, "-r", script, f"/www/bot/{page}", str(config)], capture_output=True, text=True, check=False)
                with self.subTest(page=page):
                    self.assertEqual(done.stdout[-3:], str(code), done.stderr)
        self.assertEqual(self.run_script("--undo").returncode, 0)
        self.assertEqual((config.read_text(encoding="utf-8"), config.stat().st_mode & 0o777), (before, 0o640))

    def test_a_bot_with_an_unusual_config_is_not_called_stopped(self) -> None:
        config = self.mirza() / "config.php"
        config.write_text("\n" + config.read_text(encoding="utf-8"), encoding="utf-8")
        self.assertNotEqual(self.run_script("--stop").returncode, 0)
        self.assertEqual((self.fake / "cron.www-data").read_text(encoding="utf-8"), CRON)

    def test_undo_gives_faoxima_its_webhook_secrets_back(self) -> None:
        """Without them the old bot would refuse every message although it runs again."""
        bot = self.mirza()
        (bot / "lib").mkdir()
        (bot / "lib" / "WebhookAuth.php").write_text("<?php", encoding="utf-8")
        (bot / ".env").write_text("TELEGRAM_WEBHOOK_SECRET=chosen-by-owner\n", encoding="utf-8")
        self.assertEqual(self.run_script("--stop").returncode, 0)
        self.assertEqual(self.run_script("--undo").returncode, 0)
        sent = (self.fake / "telegram").read_text(encoding="utf-8")
        self.assertIn('"secret_token=chosen-by-owner"', sent)
        self.assertIn(f'"secret_token={sha256(f"{SHOP_TOKEN}_faoxima_webhook_secret".encode()).hexdigest()}"', sent)

    def test_a_bot_that_could_not_be_stopped_is_never_called_stopped(self) -> None:
        self.mirza()
        done = self.run_script("--stop", FAKE_TELEGRAM_DOWN="1")
        self.assertNotEqual(done.returncode, 0)
        self.assertNotIn("The old bot is stopped", done.stdout)
        self.assertEqual(list((self.root / "out").iterdir()), [])
        again = self.run_script("--stop")
        self.assertNotEqual(again.returncode, 0, "a half-finished stop must not pass for a stopped bot")
        self.assertEqual(self.run_script("--undo").returncode, 0)
        self.assertEqual((self.fake / "cron.www-data").read_text(encoding="utf-8"), CRON)

    def test_the_export_says_whether_the_old_bot_was_still_selling(self) -> None:
        self.mirza()
        for args, expected in (("--keep-running", False), ("--stop", True), ("--keep-running", True)):
            with self.subTest(args=args):
                done = self.run_script(args)
                self.assertEqual(done.returncode, 0, done.stderr)
                bundle = self.exported()
                self.assertEqual(bundle.export.is_bot_stopped, expected)
                self.assertIsNotNone(bundle.export.exported_at)
                for file in (self.root / "out").iterdir():
                    file.unlink()

    def test_a_second_bot_of_the_same_server_is_stopped_and_started_on_its_own(self) -> None:
        first = self.mirza()
        second = first.with_name("secondbot")
        shutil.copytree(first, second)
        config = second / "config.php"
        config.write_text(config.read_text(encoding="utf-8").replace("old.example.com", "two.example.com"), encoding="utf-8")
        both = CRON + "*/5 * * * * curl https://two.example.com/cronbot/b.php\n"
        cron = self.fake / "cron.www-data"
        cron.write_text(both, encoding="utf-8")
        for number in ("1", "2"):
            self.assertEqual(self.run_script("--stop", answer=f"{number}\n").returncode, 0)
        self.assertEqual(cron.read_text(encoding="utf-8").count("#pgclock# "), 2)
        cron.write_text(cron.read_text(encoding="utf-8") + "0 1 * * * /usr/bin/added-later\n", encoding="utf-8")
        undone = self.run_script("--undo", answer="1\n")
        self.assertEqual(undone.returncode, 0, undone.stderr)
        text = cron.read_text(encoding="utf-8")
        self.assertEqual(text.count("#pgclock# "), 1, "the other bot stays stopped")
        self.assertIn("added-later", text)
        self.assertEqual(self.run_script("--undo").returncode, 0)
        self.assertEqual(cron.read_text(encoding="utf-8"), both + "0 1 * * * /usr/bin/added-later\n")

    def test_a_bot_with_a_similar_address_keeps_its_cron_lines(self) -> None:
        config = self.mirza() / "config.php"
        config.write_text(config.read_text(encoding="utf-8").replace("'old.example.com'", "'old.example.com/shop'"), encoding="utf-8")
        cron, own = self.fake / "cron.www-data", "* * * * * curl https://old.example.com/shop/cronbot/a.php\n"
        other = own.replace("/shop/", "/shop2/")
        cron.write_text(own + other, encoding="utf-8")
        self.assertEqual(self.run_script("--stop").returncode, 0)
        self.assertEqual(cron.read_text(encoding="utf-8"), f"#pgclock# {own}{other}")

    def test_undo_goes_on_when_a_representative_changed_their_token(self) -> None:
        self.mirza()
        self.assertEqual(self.run_script("--stop").returncode, 0)
        undone = self.run_script("--undo", FAKE_DEAD_TOKEN=SHOP_TOKEN)
        self.assertEqual(undone.returncode, 0, undone.stderr)
        self.assertIn("is running again", undone.stdout)
        self.assertNotIn(SHOP_TOKEN, undone.stdout + undone.stderr)

    def test_a_faoxima_bot_that_is_already_stopped_is_still_found(self) -> None:
        bot = self.root / "faoxima"
        bot.mkdir()
        (bot / ".env").write_text(f"DB_NAME=faoxima_two\nTELEGRAM_BOT_TOKEN={MAIN_TOKEN}\n", encoding="utf-8")
        (bot / "config.php").write_text("<?php\n", encoding="utf-8")
        listed_when_stopped = DOCKER.replace('"ps "*ancestor=faoxima*)', '"ps "*-a*ancestor=faoxima*)')
        self.command("docker", listed_when_stopped)
        self.database({**mirza_tables(), "wallet_ledger": [{"id": 1}]})
        done = self.run_script("--keep-running", folder=bot)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_a_database_password_arrives_whole(self) -> None:
        self.command("mariadb", '#!/bin/bash\nprintf %s "$MYSQL_PWD" >"$FAKE/password"\n' + DATABASE_CLIENT.split("\n", 1)[1])
        config = self.mirza() / "config.php"
        text = config.read_text(encoding="utf-8")
        config.write_text(text.replace("'pa$s w0rd';", "'a;b\"c'; // it's; set"), encoding="utf-8")
        self.assertEqual(self.run_script("--keep-running").returncode, 0)
        self.assertEqual((self.fake / "password").read_text(encoding="utf-8"), 'a;b"c')

    def test_a_cut_database_export_is_never_saved(self) -> None:
        self.mirza()
        text = dump(mirza_tables())
        (self.fake / "dump.sql").write_text(text[: len(text) // 2], encoding="utf-8")
        self.assertNotEqual(self.run_script("--keep-running").returncode, 0)
        self.assertEqual(list((self.root / "out").iterdir()), [])

    def test_faoxima_in_docker_is_exported_and_its_app_stopped(self) -> None:
        bot = self.root / "faoxima"
        bot.mkdir()
        (bot / ".env").write_text(
            f"MYSQL_DATABASE=faoxima\nTELEGRAM_BOT_TOKEN={MAIN_TOKEN}\nTELEGRAM_ADMIN_ID={OWNER}\n", encoding="utf-8")
        (bot / "config.php").write_text("<?php\n$usernamebot = getenv('X');\n", encoding="utf-8")
        self.command("docker", DOCKER)
        self.database({**mirza_tables(), "wallet_ledger": [{"id": 1}]})
        done = self.run_script("--stop", folder=bot)
        self.assertEqual(done.returncode, 0, done.stderr)
        bundle = self.exported()
        self.assertEqual((bundle.data.kind, bundle.identity.token), ("faoxima", MAIN_TOKEN))
        stopped = (self.fake / "telegram").read_text(encoding="utf-8")
        for token in (MAIN_TOKEN, SHOP_TOKEN):
            self.assertIn(f"bot{token}/deleteWebhook", stopped, "the wizard refuses a bot whose webhook is still set")
        self.assertEqual(self.run_script("--undo", folder=bot).returncode, 0)
        self.assertEqual((self.fake / "telegram").read_text(encoding="utf-8").count(f'"url={WEBHOOK}"'), 2)
        self.assertEqual((self.fake / "docker").read_text(encoding="utf-8").split("\n")[:2], ["stop faoxima-app-1", "start faoxima-app-1"])

    def test_pasarguardbot_in_docker_is_exported(self) -> None:
        bot = self.root / "pasarguardbot"
        bot.mkdir()
        (bot / ".env").write_text(
            f"BOT_TOKEN={MAIN_TOKEN}\nADMIN_ID={OWNER},5\nSQLALCHEMY_DATABASE_URL=mysql+asyncmy://u:p@localhost:6162/pasarguardbot\n",
            encoding="utf-8")
        self.command("docker", DOCKER.replace('"ps "*ancestor=faoxima*) echo faoxima-app-1 ;;', '"ps "*ancestor=faoxima*) ;;'))
        self.database(pasarguardbot_tables())
        done = self.run_script("--keep-running")
        self.assertEqual(done.returncode, 0, done.stderr)
        bundle = self.exported()
        self.assertEqual((bundle.data.kind, bundle.identity.admin_ids), ("pasarguardbot", [OWNER, 5]))


if __name__ == "__main__":
    unittest.main()
