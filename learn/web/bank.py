"""問題バンクの管理画面：問題を1問ずつ一覧・閲覧・編集・削除（ゴミ箱）する。

問題は /prepare が bank/items/<id>.md（本文）と bank/keys/<id>.md（正解キー）に1問1ファイルで作る。
ここでは front matter の tags・concepts（リスト。先頭が主）・difficulty と本文・正解キーを直せる。
本文か正解キーを変えたら verified を false に戻す（verifier の確認を通るまで出さない。次の /prepare が確認する）。
削除は bank/trash/ に移すだけで、戻せる。
"""
import os
import re
import shutil

from learn import core, fill, route
from learn.web import files
from learn.web.files import TAG_RE, now_iso, read_jsonl, safe_child
from learn.web.sets import CHOICE_RE, SET_LOCK, list_sets, load_set


KINDS = tuple(route.KIND_WEIGHT)  # choice / fill / short / long
MAX_TEXT = 200_000
NEW_ID_RE = re.compile(r"^b-[a-z0-9][a-z0-9_-]{0,100}$")
ID_SUFFIX = {"choice": "c", "fill": "f", "short": "s", "long": "l"}


def trash_dirs():
    t = files.ROOT / "bank" / "trash"
    return t / "items", t / "keys"


def _title(body, n=60):
    """一覧に出す1行：本文の最初の文字のある行（選択肢・見出しの記号は落とす）"""
    for line in body.splitlines():
        s = re.sub(r"^[#>*\-\s]+", "", line).strip()
        if s and not s.startswith("<!--"):
            return s if len(s) <= n else s[:n] + "…"
    return ""


def locked_items():
    """解きかけ・採点待ちのセットに入っている問題。採点が終わるまで本文と正解キーを変えない"""
    out = set()
    for s in list_sets():
        if s["status"] in ("open", "submitted"):
            out.update(it["id"] for it in (load_set(s["id"]) or {}).get("items", []))
    return out


def _difficulty(v):
    try:
        return min(max(int(v), 1), 3)
    except (TypeError, ValueError):
        return None


def _results():
    """log/bank.jsonl の成績を問題ごとに（時刻順）。長文は出題した問題（issued_to）の log/history.jsonl の成績"""
    by = {}
    for r in read_jsonl(files.LOGS["bank"][0]):
        iid = r.get("item")
        if isinstance(iid, str):
            by.setdefault(iid, []).append(r)
    issued = {}
    if files.BANK_ITEMS.is_dir():
        for p in files.BANK_ITEMS.glob("*.md"):
            q = core.front_matter(p.read_text(encoding="utf-8")).get("issued_to")
            if q:
                issued[q] = p.stem
    if issued:
        last = {}
        for r in read_jsonl(files.LOGS["history"][0]):
            if r.get("id") in issued:
                last[r["id"]] = r  # 採点し直したら最新の1行だけ
        for qid, r in last.items():
            by.setdefault(issued[qid], []).append({**r, "set": None, "answer": None})
    for rows in by.values():
        rows.sort(key=lambda r: str(r.get("graded_at") or ""))
    return by


def _summary(rows):
    if not rows:
        return {"n": 0, "rate": None, "last": None, "last_ok": None}
    got = sum(float(r.get("score") or 0) for r in rows)
    mx = sum(float(r.get("max") or 0) for r in rows)
    last = rows[-1]
    return {"n": len(rows), "rate": got / mx if mx else None, "last": last.get("graded_at"),
            "last_ok": bool(last.get("max")) and float(last.get("score") or 0) >= float(last.get("max") or 0)}


def _row(path, results, busy, trashed=False):
    text = path.read_text(encoding="utf-8")
    body = core.body_of(text)
    meta = core.front_matter(text)
    iid = path.stem
    key_dir = trash_dirs()[1] if trashed else files.BANK_KEYS
    return {"id": iid, "kind": meta.get("kind"), "tags": core.parse_list(meta.get("tags")),
            "concepts": core.parse_list(meta.get("concepts")), "difficulty": _difficulty(meta.get("difficulty")),
            "verified": meta.get("verified") == "true", "has_key": (key_dir / path.name).is_file(),
            "issued_to": meta.get("issued_to") or None, "created_at": meta.get("created_at") or None,
            "title": _title(body), "text": body[:4000], "mtime": path.stat().st_mtime,
            "stats": _summary(results.get(iid, [])), "busy": iid in busy}


def list_bank():
    """すべての問題（確認待ち・正解キーのないものも含む）と、ゴミ箱の問題"""
    results, busy = _results(), locked_items()
    items, trash = [], []
    if files.BANK_ITEMS.is_dir():
        items = [_row(p, results, busy) for p in sorted(files.BANK_ITEMS.glob("*.md")) if route.ITEM_RE.match(p.stem)]
    tdir = trash_dirs()[0]
    if tdir.is_dir():
        trash = [_row(p, results, set(), True) for p in sorted(tdir.glob("*.md")) if route.ITEM_RE.match(p.stem)]
    concepts = route.load_concepts(route.paths(files.ROOT))
    return {"items": items, "trash": trash, "kinds": list(KINDS),
            "concepts": [{"concept": c, "tag": v["tag"], "name": v["name"]} for c, v in concepts.items()]}


def _item_path(iid, trashed=False):
    base = trash_dirs()[0] if trashed else files.BANK_ITEMS
    p = safe_child(base, iid + ".md")
    if not p or not p.is_file():
        raise LookupError("その問題はありません")
    return p


def bank_detail(iid, with_key=False):
    """問題1問の本文・メタ情報・成績。正解キーは with_key のときだけ（画面で「正解を見る」を押したとき）"""
    trashed = False
    try:
        p = _item_path(iid)
    except LookupError:
        p, trashed = _item_path(iid, True), True
    text = p.read_text(encoding="utf-8")
    row = _row(p, _results(), set() if trashed else locked_items(), trashed)
    out = {**row, "trashed": trashed, "meta": core.front_matter(text), "body": core.body_of(text),
           "history": [{k: r.get(k) for k in ("set", "score", "max", "answer", "confidence", "graded_at", "weak")}
                       for r in _results().get(iid, [])]}
    if with_key:
        kp = (trash_dirs()[1] if trashed else files.BANK_KEYS) / p.name
        out["key"] = kp.read_text(encoding="utf-8") if kp.is_file() else None
    return out


# ---------------------------------------------------------------- 書き換え

FM_RE = re.compile(r"^---\n(.*?)\n---\n?", re.S)


def set_meta(text, updates):
    """front matter のキーの値だけを書き換える（行末の # コメントと、ほかのキーはそのまま）。ないキーは末尾に足す"""
    m = FM_RE.match(text)
    if not m:
        raise ValueError("front matter（先頭の --- で囲まれた部分）がありません")
    lines = m.group(1).split("\n")
    done = set()
    for i, line in enumerate(lines):
        km = re.match(r"^([A-Za-z_][\w-]*):(\s*)([^#]*?)(\s+#.*)?$", line)
        if km and km.group(1) in updates and km.group(1) not in done:
            k = km.group(1)
            lines[i] = f"{k}: {updates[k]}{km.group(4) or ''}"
            done.add(k)
    lines += [f"{k}: {v}" for k, v in updates.items() if k not in done]
    return "---\n" + "\n".join(lines) + "\n---\n" + text[m.end():]


def _fmt_list(xs):
    return "[" + ", ".join(xs) + "]"


def _clean_list(v, pattern, what, required):
    if isinstance(v, str):
        v = [x for x in re.split(r"[,\s、]+", v) if x]
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ValueError(f"{what}はリストで指定してください")
    out = []
    for x in (x.strip() for x in v):
        if not pattern.match(x):
            raise ValueError(f"{what}の形式が正しくありません：{x}")
        if x not in out:
            out.append(x)
    if required and not out:
        raise ValueError(f"{what}を1つ以上指定してください")
    if len(out) > 20:
        raise ValueError(f"{what}が多すぎます")
    return out


def _write(path, text):
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _not_busy(iid):
    if iid in locked_items():
        raise RuntimeError("解いている途中か採点待ちのセットに入っている問題なので、いまは変えられません（採点が終わってから）")


def save_bank(iid, body):
    """tags・concepts・difficulty と、本文（body）・正解キー（key、ファイル全体）を書き換える。
    本文か正解キーが変わったら verified: false に戻す。返り値は保存後の bank_detail"""
    p = _item_path(iid)
    _not_busy(iid)
    text = p.read_text(encoding="utf-8")
    meta = core.front_matter(text)
    updates = {}
    if "tags" in body:
        updates["tags"] = _fmt_list(_clean_list(body["tags"], TAG_RE, "分野タグ", True))
    if "concepts" in body:
        updates["concepts"] = _fmt_list(_clean_list(body["concepts"], route.CONCEPT_RE, "論点",
                                                    meta.get("kind") != "long"))
    if "difficulty" in body:
        d = body["difficulty"]
        if isinstance(d, bool) or d not in (1, 2, 3, "1", "2", "3") or isinstance(d, float):
            raise ValueError("難しさは 1・2・3 のどれかです")
        updates["difficulty"] = str(d)
    changed = False
    new_body = body.get("body")
    if new_body is not None:
        if not isinstance(new_body, str) or len(new_body) > MAX_TEXT:
            raise ValueError("本文が正しくありません")
        new_body = new_body.replace("\r\n", "\n").strip()
        if not new_body:
            raise ValueError("本文が空です")
        changed |= new_body != core.body_of(text)
    key_text = body.get("key")
    kp = files.BANK_KEYS / p.name
    if key_text is not None:
        if not isinstance(key_text, str) or len(key_text) > MAX_TEXT:
            raise ValueError("正解キーが正しくありません")
        key_text = key_text.replace("\r\n", "\n").rstrip() + "\n"
        if not key_text.strip():
            raise ValueError("正解キーが空です（消すなら問題ごと削除してください）")
        old = kp.read_text(encoding="utf-8") if kp.is_file() else ""
        key_changed = key_text.rstrip() != old.rstrip()
        changed |= key_changed
    else:
        key_changed = False
    if changed:
        updates["verified"] = "false"
    out = set_meta(text, updates) if updates else text
    if new_body is not None:
        m = FM_RE.match(out)
        out = out[:m.end()] + "\n" + new_body + "\n"
    # 先に問題を確認待ちにしてから正解キーを替える（途中で失敗しても、確認前のキーで出題しない）
    if out != text:
        _write(p, out)
    if key_changed:
        kp.parent.mkdir(parents=True, exist_ok=True)
        _write(kp, key_text)
    return bank_detail(iid)


def trash_bank(iid):
    """問題と正解キーを bank/trash/ に移す（同じ id がゴミ箱にあれば上書き）"""
    p = _item_path(iid)
    _not_busy(iid)
    ti, tk = trash_dirs()
    ti.mkdir(parents=True, exist_ok=True)
    tk.mkdir(parents=True, exist_ok=True)
    kp = files.BANK_KEYS / p.name
    if kp.is_file():
        shutil.move(str(kp), str(tk / p.name))
    elif (ti / p.name).exists():
        # 前に捨てた同じ id の古い正解キー。キーだけ移して止まったやり直しのときは、ゴミ箱に本文がないので消さない
        (tk / p.name).unlink(missing_ok=True)
    shutil.move(str(p), str(ti / p.name))


def restore_bank(iid):
    p = _item_path(iid, True)
    if (files.BANK_ITEMS / p.name).exists():
        raise RuntimeError("同じ id の問題がバンクにあります")
    files.BANK_ITEMS.mkdir(parents=True, exist_ok=True)
    kp = trash_dirs()[1] / p.name
    if kp.is_file():
        files.BANK_KEYS.mkdir(parents=True, exist_ok=True)
        if (files.BANK_KEYS / p.name).exists():
            raise RuntimeError("同じ id の正解キーがバンクにあります")
        shutil.move(str(kp), str(files.BANK_KEYS / p.name))
    shutil.move(str(p), str(files.BANK_ITEMS / p.name))


def _new_id(kind, tag, concepts):
    """/prepare と同じ形の id（b-<タグ>-<論点の語>-c<番号>、長文は b-<タグ>-l<番号>）。ゴミ箱の id も避ける"""
    word = [] if kind == "long" else [concepts[0].split("/")[1]]
    base = "-".join(["b", tag, *word, ID_SUFFIX[kind]])
    n = 1
    while _taken(f"{base}{n}"):
        n += 1
    return f"{base}{n}"


def _taken(iid):
    name = iid + ".md"
    return any((d / name).exists() for d in (files.BANK_ITEMS, files.BANK_KEYS, *trash_dirs()))


def _text(body, k, what):
    v = body.get(k)
    if not isinstance(v, str) or not v.strip() or len(v) > MAX_TEXT:
        raise ValueError(f"{what}を指定してください")
    return v.replace("\r\n", "\n").strip()


def _check_answerable(kind, text, key):
    """セットで出したときに答え合わせできる形かを確かめる（形式の詳細は templates/bank/）"""
    meta, key_body = core.front_matter(key), core.body_of(key)
    if kind == "choice":
        labels = [m.group(1) for m in map(CHOICE_RE.match, text.splitlines()) if m]
        if len(labels) < 2 or len(labels) != len(set(labels)):
            raise ValueError("択一の本文には「- ア 選択肢」の行を2つ以上、記号を重ねずに書いてください")
        if meta.get("answer") not in labels:
            raise ValueError("択一の正解キーは、先頭の front matter に answer: <選択肢の記号> を書いてください")
    elif kind == "fill":
        blanks, answers = fill.blanks(text), fill.key_answers(key_body)
        if not blanks or any(b not in answers for b in blanks):
            raise ValueError("穴埋めは本文に［ア］の形の空欄を置き、正解キーに空欄ごとの「- ア：正解」を書いてください")


def create_bank(body):
    """問題を1問登録する。verified: false で入り、/prepare の verifier が確認するまで出題しない"""
    kind = body.get("kind")
    if kind not in KINDS:
        raise ValueError(f"kind は {' / '.join(KINDS)} のどれかです")
    tags = _clean_list(body.get("tags"), TAG_RE, "分野タグ", True)
    concepts = _clean_list(body.get("concepts", []), route.CONCEPT_RE, "論点", kind != "long")
    known = route.load_concepts(route.paths(files.ROOT))
    unknown = [c for c in concepts if known and c not in known]
    if unknown:
        raise ValueError(f"exam/concepts.md にない論点です：{'、'.join(unknown)}")
    d = body.get("difficulty", 2)
    if type(d) not in (int, str) or str(d) not in ("1", "2", "3"):
        raise ValueError("難しさは 1・2・3 のどれかです")
    minutes = body.get("time_min", 1 if kind == "choice" else 5)
    if type(minutes) is not int or not 1 <= minutes <= 600:
        raise ValueError("time_min は1〜600の整数です")
    text, key = _text(body, "body", "本文（body）"), _text(body, "key", "正解キー（key）") + "\n"
    if text.startswith("---"):
        raise ValueError("本文に front matter は書かないでください（サーバーが付けます）")
    _check_answerable(kind, text, key)
    iid = body.get("id")
    if iid is not None and (not isinstance(iid, str) or not NEW_ID_RE.fullmatch(iid)):
        raise ValueError("id は b- で始まる英小文字・数字・- _ です")
    with SET_LOCK:  # 同じ id を2つの登録が取らないように
        if iid is None:
            iid = _new_id(kind, tags[0], concepts)
        elif _taken(iid):
            raise RuntimeError("同じ id の問題があります")
        head = {"id": iid, "kind": kind, "tags": _fmt_list(tags), "concepts": _fmt_list(concepts),
                "difficulty": str(d), "time_min": minutes, "created_at": now_iso(), "verified": "false"}
        key = set_meta(key, {"id": iid}) if FM_RE.match(key) else f"---\nid: {iid}\n---\n\n{key}"
        files.BANK_KEYS.mkdir(parents=True, exist_ok=True)
        files.BANK_ITEMS.mkdir(parents=True, exist_ok=True)
        # 正解キーを先に書く（/prepare と同じ順。キーのない問題を一覧に出さない）
        _write(files.BANK_KEYS / f"{iid}.md", key)
        _write(files.BANK_ITEMS / f"{iid}.md",
               "---\n" + "".join(f"{k}: {v}\n" for k, v in head.items()) + "---\n\n" + text + "\n")
    return bank_detail(iid)
