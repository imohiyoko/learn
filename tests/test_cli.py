"""CLI（scripts/learn.py・learn/cli.py）と、問題の登録のテスト。一時フォルダでサーバーを動かす。"""
import contextlib
import io
import json
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FIXTURE = ROOT / "tests" / "fixtures" / "profile.md"

from learn import cli, route  # noqa: E402
from learn.web import app, files, jobs  # noqa: E402

CHOICE = {"kind": "choice", "tags": ["web"], "concepts": ["web/xss"], "difficulty": 2,
          "body": "どれか。\n\n- ア あ\n- イ い", "key": "---\nanswer: イ\n---\n\n解説"}


class CLITest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "exam").mkdir()
        shutil.copyfile(FIXTURE, self.tmp / "exam" / "profile.md")
        (self.tmp / "exam" / "concepts.md").write_text("| タグ | 論点ID | 論点 | 重み |\n|---|---|---|---|\n"
                                                       "| web | web/xss | XSS | 1 |\n", encoding="utf-8")
        files.configure(self.tmp)
        self.hook_file, jobs.HOOK_FILE = jobs.HOOK_FILE, self.tmp / "on-inbox"
        self.srv = app.make_server("127.0.0.1", 0)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        files.configure(ROOT)
        jobs.HOOK_FILE = self.hook_file
        shutil.rmtree(self.tmp)

    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(["--url", self.url, *args])
        return json.loads(out.getvalue())

    def json_file(self, obj):
        p = self.tmp / "in.json"
        p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return str(p)

    def add(self, **over):
        return self.run_cli("bank", "add", "--json", self.json_file({**CHOICE, **over}))["item"]

    def test_add_then_verified_item_can_be_answered(self):
        first, second = self.add(), self.add()
        self.assertEqual([first["id"], second["id"]], ["b-web-xss-c1", "b-web-xss-c2"])
        self.assertFalse(first["verified"])
        self.assertEqual(route.load_items(route.paths(self.tmp)), {}, "確認前は出題しない")
        p = files.BANK_ITEMS / "b-web-xss-c1.md"
        p.write_text(p.read_text(encoding="utf-8").replace("verified: false", "verified: true"), encoding="utf-8")
        sid = self.run_cli("set", "new", "--n", "1")["set"]["id"]
        s = self.run_cli("set", "answer", sid, "b-web-xss-c1", "イ")["set"]
        self.assertTrue(s["items"][0]["result"]["correct"])

    def test_add_each_kind(self):
        self.assertEqual(self.add(kind="fill", body="答えは［ア］。", key="- ア：あ")["id"], "b-web-xss-f1")
        self.assertEqual(self.add(kind="short", body="述べよ。", key="---\nmax: 10\n---\n基準")["id"], "b-web-xss-s1")
        self.assertEqual(self.add(kind="long", concepts=[], body="事例", key="基準")["id"], "b-web-l1")

    def test_add_rejects_broken_items(self):
        for over in ({"key": "---\nanswer: ウ\n---\n"}, {"body": "選択肢がない"}, {"concepts": ["web/none"]},
                     {"kind": "fill", "body": "［ア］", "key": "- イ：x"}, {"id": "../x"}, {"id": "b-x\n"}, {"difficulty": 4},
                     {"body": "---\nverified: true\n---\n- ア a\n- イ b"}):
            with self.subTest(over), self.assertRaises(SystemExit):
                self.add(**over)
        self.assertFalse(files.BANK_ITEMS.exists())
        self.add(id="b-mine")
        with self.assertRaises(SystemExit):
            self.add(id="b-mine")

    def test_other_operations(self):
        self.assertEqual(self.run_cli("state")["profile"], "ok")
        iid = self.add()["id"]
        self.assertEqual(self.run_cli("bank", "show", iid, "--key")["item"]["id"], iid)
        self.run_cli("bank", "trash", iid)
        self.run_cli("bank", "restore", iid)
        self.assertEqual(len(self.run_cli("bank", "list")["items"]), 1)
        self.run_cli("glossary", "add", "CSP", "読み込み元の制限")
        self.assertIn("CSP", json.dumps(self.run_cli("glossary", "list"), ensure_ascii=False))
        ref = self.tmp / "memo.txt"
        ref.write_text("x", encoding="utf-8")
        self.run_cli("ref", "add", str(ref))
        jid = self.run_cli("run", "prepare", "--tag", "web")["job"]["id"]
        self.assertEqual(self.run_cli("job", "show", jid)["events"][0]["text"], "/prepare web")
        (self.tmp / "inbox" / jid / "000-claude.md").write_text("できました", encoding="utf-8")
        self.assertEqual(self.run_cli("job", "show", jid, "--wait")["events"][1]["text"], "できました")

    def test_every_command_has_help(self):
        for group in ("job", "bank", "set", "glossary", "ref", "profile"):
            with self.subTest(group), contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as e:
                cli.parser().parse_args([group, "--help"])
            self.assertEqual(e.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
