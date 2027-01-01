"""ブラウザでできる操作を、ターミナルやエージェントから行う CLI。入口は scripts/learn.py。

起動中のサーバー（webui/server.py）の HTTP API を呼ぶだけなので、検査はすべてサーバー側で行う。
結果は JSON で標準出力に出す。失敗すると終了コード 1。

接続先は --url か LEARN_URL（既定：http://127.0.0.1:4870）。トークンを決めて起動したサーバーには LEARN_TOKEN を渡す。

使い方の例:
  python3 scripts/learn.py state
  python3 scripts/learn.py bank add --json question.json      問題を1問登録する（- なら標準入力）
  python3 scripts/learn.py run prepare --tag <タグ> --wait     Claude に依頼して返事を待つ
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote, urlencode, urlparse

DEFAULT_URL = "http://127.0.0.1:4870"


class Client:
    def __init__(self, url, token=None):
        if urlparse(url).scheme not in ("http", "https"):
            raise SystemExit("--url は http:// か https:// で始めてください")
        self.url, self.token = url.rstrip("/"), token

    def call(self, method, path, body=None, raw=None, query=None):
        query = {k: v for k, v in (query or {}).items() if v not in (None, "")}
        url = self.url + path + ("?" + urlencode(query) if query else "")
        data = raw if raw is not None else None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, method=method, headers={"X-Learn": "1"})
        if self.token:
            req.add_unredirected_header("X-Learn-Token", self.token)
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read())["error"]
            except (ValueError, KeyError, TypeError):
                msg = e.reason
            raise SystemExit(f"失敗（{e.code}）：{msg}")
        except urllib.error.URLError as e:
            raise SystemExit(f"{self.url} につながりません（{e.reason}）。python3 webui/server.py で起動してください")

    def wait(self, jid, timeout):
        """返事が届くか、timeout 秒たつまで待つ"""
        deadline, seen, events = time.monotonic() + timeout, 0, []
        while True:
            r = self.call("GET", f"/api/jobs/{seg(jid)}", query={"after": seen, "wait": 5})
            events += r["events"]
            seen += len(r["events"])
            if r["job"]["status"] != "running":
                return {"job": r["job"], "events": events}
            if time.monotonic() >= deadline:
                raise SystemExit(f"{timeout}秒待っても返事がありません。あとで job show {jid} で確かめてください")
            time.sleep(0.5)


def seg(v):
    return quote(v, safe="")


def read_text(src):
    """ファイルの中身。- なら標準入力"""
    return sys.stdin.read() if src == "-" else Path(src).read_text(encoding="utf-8")


def read_object(src):
    try:
        v = json.loads(read_text(src))
    except ValueError as e:
        raise SystemExit(f"JSON が読めません：{e}")
    if not isinstance(v, dict):
        raise SystemExit("JSON はオブジェクトで書いてください")
    return v


def pick(a, *names):
    return {n: getattr(a, n) for n in names if getattr(a, n) not in (None, "")}


def started(c, a, r):
    """依頼を出したあと、--wait なら返事まで待つ"""
    return c.wait(r["job"]["id"], a.timeout) if a.wait and r.get("job") else r


def parser():
    ap = argparse.ArgumentParser(prog="learn.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=os.environ.get("LEARN_URL", DEFAULT_URL))
    top = ap.add_subparsers(dest="cmd", required=True)

    def cmd(sub, name, func, help, *args, wait=False):
        p = sub.add_parser(name, help=help, description=help)
        for flags, kw in args:
            p.add_argument(*flags, **kw)
        if wait:
            p.add_argument("--wait", action="store_true", help="Claude の返事が届くまで待つ")
            p.add_argument("--timeout", type=int, default=900, help="--wait で待つ秒数（既定：900）")
        p.set_defaults(func=func)

    def group(name, help):
        return top.add_parser(name, help=help, description=help).add_subparsers(dest="sub", required=True)

    def arg(*flags, **kw):
        return flags, kw

    get = lambda path: lambda c, a: c.call("GET", path)

    cmd(top, "state", get("/api/state"), "いまの状態（試験の設定・おすすめ・依頼）")
    cmd(top, "analysis", get("/api/analysis"), "得意・不得意の分析")
    cmd(top, "items", get("/api/items"), "出題した問題の一覧")
    cmd(top, "show", lambda c, a: c.call("GET", "/api/file", query=pick(a, "kind", "id")), "問題・解答・結果を読む",
        arg("kind", choices=["questions", "answers", "results"]), arg("id"))
    cmd(top, "answer", lambda c, a: c.call("PUT", f"/api/answers/{seg(a.id)}", {"text": read_text(a.file)}),
        "記述式の解答を保存する", arg("id"), arg("file", help="解答のファイル（- なら標準入力）"))
    cmd(top, "run", lambda c, a: started(c, a, c.call("POST", "/api/run", pick(a, "action", "tag", "past", "id", "year",
                                                                               "q", "terms", "count", "exam"))),
        "Claude への依頼（出題・採点・問題の準備など）",
        arg("action", choices=["question", "grade", "review", "import", "glossary", "grade-set", "prepare", "setup"]),
        arg("--tag"), arg("--past"), arg("--id"), arg("--year"), arg("--q"), arg("--terms"), arg("--count", type=int),
        arg("--exam"), wait=True)

    job = group("job", "Claude への依頼の確認・返信")
    cmd(job, "list", get("/api/jobs"), "依頼の一覧")
    cmd(job, "show", lambda c, a: c.wait(a.job, a.timeout) if a.wait else c.call("GET", f"/api/jobs/{seg(a.job)}"),
        "依頼のやり取りを読む", arg("job"), wait=True)
    cmd(job, "reply", lambda c, a: started(c, a, c.call("POST", f"/api/jobs/{seg(a.job)}/reply", {"text": a.text})),
        "返事に返信する", arg("job"), arg("text"), wait=True)
    cmd(job, "ask", lambda c, a: started(c, a, c.call("POST", "/api/ask", pick(a, "job", "id", "part", "kind", "text"))),
        "解答中の質問を送る", arg("job"), arg("id"), arg("kind"), arg("text"), arg("--part"), wait=True)
    cmd(job, "stop", lambda c, a: c.call("POST", f"/api/jobs/{seg(a.job)}/stop", {}), "依頼を止める", arg("job"))

    bank = group("bank", "問題バンク")
    cmd(bank, "status", get("/api/bank"), "在庫と足りない数")
    cmd(bank, "list", get("/api/bank/items"), "問題の一覧（論点の一覧も）")
    cmd(bank, "show", lambda c, a: c.call("GET", f"/api/bank/items/{seg(a.item)}", query={"key": "1" if a.key else ""}),
        "問題を1問読む", arg("item"), arg("--key", action="store_true", help="正解キーも読む"))
    cmd(bank, "add", lambda c, a: c.call("POST", "/api/bank/items", read_object(a.json)),
        "問題を登録する（kind・tags・concepts・difficulty・body・key の JSON）",
        arg("--json", required=True, help="JSON のファイル（- なら標準入力）"))
    cmd(bank, "edit", lambda c, a: c.call("PUT", f"/api/bank/items/{seg(a.item)}", read_object(a.json)),
        "問題を直す（直すキーだけの JSON）", arg("item"), arg("--json", required=True, help="JSON のファイル（- なら標準入力）"))
    for name, help in (("trash", "問題をゴミ箱へ"), ("restore", "ゴミ箱から戻す")):
        cmd(bank, name, lambda c, a: c.call("POST", f"/api/bank/items/{seg(a.item)}/{a.sub}", {}), help, arg("item"))

    st = group("set", "セット（まとめて解く）")
    cmd(st, "list", get("/api/sets"), "セットの一覧")
    cmd(st, "show", lambda c, a: c.call("GET", f"/api/sets/{seg(a.set)}"), "セットを読む", arg("set"))
    cmd(st, "new", lambda c, a: c.call("POST", "/api/sets", pick(a, "n", "tag", "kind")), "セットを作る",
        arg("--n", type=int), arg("--tag"), arg("--kind", choices=["mixed", "choice"]))

    def set_answer(c, a):
        # 穴埋めは {"ア": "..."}、ほかは文字列
        value = read_object(a.value) if a.fill else a.value
        body = {"item": a.item, "value": value, **({"unsure": a.unsure} if a.unsure else {})}
        return c.call("POST", f"/api/sets/{seg(a.set)}/answer", body)

    cmd(st, "answer", set_answer, "セットの1問に答える", arg("set"), arg("item"),
        arg("value", help="選択肢の記号か解答の文章。--fill のときは空欄ごとの JSON のファイル（- なら標準入力）"),
        arg("--fill", action="store_true"), arg("--unsure", action="append", help="不安な選択肢の記号（何度でも）"))
    cmd(st, "ask", lambda c, a: started(c, a, c.call("POST", f"/api/sets/{seg(a.set)}/ask",
                                                     {"item": a.item, "term": a.term, "again": a.again})),
        "わからない言葉を聞く", arg("set"), arg("item"), arg("term"), arg("--again", action="store_true"), wait=True)
    cmd(st, "submit", lambda c, a: started(c, a, c.call("POST", f"/api/sets/{seg(a.set)}/submit", {})),
        "セットを提出して採点を依頼する", arg("set"), wait=True)

    gl = group("glossary", "単語帳")
    cmd(gl, "list", get("/api/glossary"), "単語帳を読む")
    cmd(gl, "add", lambda c, a: c.call("POST", "/api/glossary", {"term": a.term, "meaning": a.meaning, "tags": a.tag or []}),
        "言葉を登録する", arg("term"), arg("meaning"), arg("--tag", action="append"))
    cmd(gl, "state", lambda c, a: c.call("POST", "/api/glossary/state", {"term": a.term, **read_object(a.json)}),
        "「覚えた」などの記録を変える", arg("term"), arg("--json", required=True, help="JSON のファイル（- なら標準入力）"))

    ref = group("ref", "過去問などの資料（refs/）")
    cmd(ref, "list", get("/api/refs"), "資料の一覧")

    def upload(c, a):
        path = Path(a.file)
        return c.call("POST", "/api/refs", raw=path.read_bytes(),
                      query={"dir": a.dir, "name": a.name or path.name, "overwrite": "1" if a.overwrite else ""})

    cmd(ref, "add", upload, "資料をアップロードする", arg("file"), arg("--dir", default="past"), arg("--name"),
        arg("--overwrite", action="store_true"))

    pr = group("profile", "試験の設定（exam/profile.md）")
    cmd(pr, "show", get("/api/profile"), "設定を読む")
    cmd(pr, "save", lambda c, a: c.call("PUT", "/api/profile", {"text": read_text(a.file)}), "設定を書き換える",
        arg("file", help="- なら標準入力"))
    cmd(pr, "example", lambda c, a: c.call("POST", "/api/setup-example", {"key": a.key, "overwrite": a.overwrite}),
        "例の設定を使う", arg("key"), arg("--overwrite", action="store_true"))
    return ap


def main(argv=None):
    a = parser().parse_args(argv)
    try:
        out = a.func(Client(a.url, os.environ.get("LEARN_TOKEN")), a)
    except (OSError, UnicodeError) as e:
        raise SystemExit(f"失敗：{e}")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0
