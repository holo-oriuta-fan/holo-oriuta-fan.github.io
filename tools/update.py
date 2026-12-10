#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ホロライブ オリ曲アーカイブ ─ 週次更新

GitHub Actions の中で走る。index.html を読み、新曲を足して、書き戻す。
標準ライブラリだけで動く（pip install なし）。

守っていること:
  * そうたさんが手で決めた c（コール判定）の値には絶対に触らない
  * c=1（推定）を新しく作らない。新曲は必ず c=0 で入る
  * 歌詞は1文字も保存しない。歌ネットの「歌い出し」は読み捨てる
  * ホロライブ以外のチャンネルに飛ぶ曲は入れない
  * 知らないチャンネルが出てきたら、入れずに「要確認」として報告する
  * --apply を付けない限り、ファイルは書き換えない

使い方:
  python3 tools/update.py            # 下見だけ（何も書き換えない）
  python3 tools/update.py --apply    # 実際に index.html を書き換える
"""

import argparse
import html as htmllib
import json
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

UA = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/125.0 Safari/537.36",
    "Accept-Language": "ja,en;q=0.8",
}

LIST_URL = "https://db.holoplayer.jp/song/list/"
SETLIST_INDEX = "https://db.holoplayer.jp/feature/setlist/"
SETLIST_BASE = "https://db.holoplayer.jp"
TALENT_INDEX = "https://db.holoplayer.jp/talent/"
BASE = "https://db.holoplayer.jp"
OEMBED = "https://www.youtube.com/oembed?url=%s&format=json"
UTANET_SEARCH = "https://www.uta-net.com/search/?Aselect=2&Bselect=3&Keyword=%s"
ITUNES = ("https://itunes.apple.com/search?term=%s&country=jp"
          "&media=music&entity=song&limit=5")

import os

HERE = os.path.dirname(os.path.abspath(__file__))
CHANNELS_OK = os.path.join(HERE, "channels-ok.txt")
MEMBERS_TXT = os.path.join(HERE, "members.txt")
UNITS_TXT = os.path.join(HERE, "units.txt")
KEEP_TXT = os.path.join(HERE, "keep-separate.txt")
NAME_ALIAS = os.path.join(HERE, "name-alias.txt")
LEFT_TXT = os.path.join(HERE, "left.txt")
ROOT = os.path.dirname(HERE)                      # リポジトリの一番上
ICON_DIR = os.path.join(ROOT, "img", "talent")
ICON_URL = "https://db.holoplayer.jp/img/talent-icon/%s.webp"   # 48×48。粗い
ICON_ALIAS = os.path.join(HERE, "icon-alias.txt")

# アイコンは、小さいほう（48×48）ではなく、タレントのページに載っている
# 大きいほうの絵（340×340）を使う。小さいほうは拡大するとぼやけるため。
# 大きいほうは置き場所が番号ではなく名前（tokino-sora.webp）なので、
# ページを見に行って場所を読み取る。
PORTRAIT_RE = re.compile(r"https://db\.holoplayer\.jp/img/talent/[A-Za-z0-9._%-]+\.webp")
ICON_MIN_BYTES = 5000    # これより小さいファイルは昔の粗いアイコン。取り直す
DROP_TXT = os.path.join(HERE, "drop-channels.txt")

MAX_UTANET_NEW = 40      # 新曲の歌詞リンク探し
MAX_UTANET_FILL = 35     # 既存曲の歌詞リンク埋め戻し
MAX_ITUNES = 25          # Apple Music（iTunesのAPIは毎分20回程度が目安）
PAUSE = 1.0              # 歌ネットへの間隔
PAUSE_APPLE = 3.0        # Apple への間隔。毎分20回を超えないように
MAX_ERRORS = 5           # 続けてこの回数失敗したら、その相手は今回あきらめる


# ───────────────────────────── 下請け ─────────────────────────────

def fetch(url, timeout=40):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        enc = r.headers.get_content_charset() or "utf-8"
        return raw.decode(enc, "replace")


def fetch_bytes(url, timeout=40):
    """画像などを、そのままのバイト列で取る。"""
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch_json(url, timeout=30):
    return json.loads(fetch(url, timeout))


def norm(s):
    """比較用に曲名をそろえる。全角半角・大文字小文字・飾り記号を無視する。"""
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", s)
    s = s.lower()
    s = re.sub(r"[\s　]+", "", s)
    s = re.sub(r"[!！?？★☆♪♡♥〜~\-–—_/／\\|｜:：;；,，.。、·・'\"“”'’`()（）\[\]【】"
               r"<>〈〉《》«»⇄⇔↔→←+＋*＊=＝#＃&＆@＠%％$￥^〜]", "", s)
    return s


def _why(e):
    if isinstance(e, urllib.error.HTTPError):
        return "HTTP %s %s" % (e.code, e.reason)
    if isinstance(e, urllib.error.URLError):
        return "URLError %s" % (e.reason,)
    return "%s: %s" % (type(e).__name__, e)


def read_config_lines(path):
    """# から始まる行と空行を落として返す。ファイルが無ければ空。"""
    try:
        with open(path, encoding="utf-8") as f:
            return [ln.strip() for ln in f
                    if ln.strip() and not ln.lstrip().startswith("#")]
    except FileNotFoundError:
        return []


def read_units():
    """ユニット名 → メンバー一覧。照合は NFKC でそろえた名前で行う。"""
    out = {}
    for ln in read_config_lines(UNITS_TXT):
        if "=" not in ln:
            continue
        name, rest = ln.split("=", 1)
        mem = [x.strip() for x in rest.split(",") if x.strip()]
        if name.strip() and mem:
            out[unicodedata.normalize("NFKC", name.strip())] = mem
    return out


# 「さくらみこ／姫森ルーナ／Ninomae Ina'nis」のように、何人かの名前が
# ひと続きで来ることがある。その区切りに使われる記号。
# 「・」は名前の中にも入る（がうる・ぐら）ので、ここには入れない。
SPLIT_RE = re.compile(r"[／/＆&、,×✕]|\s+[xX]\s+")


def people_key(s):
    """
    名前を照合するときの形。全角半角・大小文字・空白・区切り記号のゆれを
    吸収する。「Ninomae Ina'nis」と「ninomae inanis」を同じものとして扱うため。
    """
    s = unicodedata.normalize("NFKC", s or "").lower()
    return re.sub(r"[\s'’`.・･_-]+", "", s)


def read_name_alias():
    """別の書き方 → 名簿の名前。英語表記などを日本語名に寄せる。"""
    out = {}
    for ln in read_config_lines(NAME_ALIAS):
        if "=" in ln:
            a, b = ln.split("=", 1)
            if a.strip() and b.strip():
                out[people_key(a)] = b.strip()
    return out


def read_left():
    """名前 → 卒業・脱退した日（YYYY-MM-DD）。"""
    out = {}
    for ln in read_config_lines(LEFT_TXT):
        parts = [x.strip() for x in ln.split(",")]
        if len(parts) >= 2 and parts[0] and re.match(r"^\d{4}-\d{2}-\d{2}$", parts[1]):
            out[parts[0]] = parts[1]
    return out


def members_on(members, left, date):
    """
    その日に在籍していた人だけを返す。

    ユニット名から人数ぶんに開くとき、今のメンバーをそのまま当てはめると、
    卒業したあとの曲にも昔のメンバーが入ってしまう。
    卒業した当日までは在籍とみなす。
    """
    if not left or not date:
        return list(members)
    return [m for m in members if not (left.get(m) and date > left[m])]


def split_people(who, known, alias):
    """
    ひと続きの名前を、名簿の名前の一覧に開く。

    全員ぶん名簿に当たったときだけ開く。一人でも分からなければ開かずに
    (None, 分からなかった名前) を返す。分からない人を黙って落とすと、
    その人の一覧からその曲が消えてしまうため。

    返り値: (名前の一覧 または None, 分からなかった名前の一覧)
    """
    parts = [p.strip() for p in SPLIT_RE.split(who or "") if p.strip()]
    if len(parts) < 2:
        return None, []
    byk = {}
    for n in known:
        byk.setdefault(people_key(n), n)
    out, miss = [], []
    for p in parts:
        k = people_key(p)
        if k in byk:
            out.append(byk[k])
            continue
        a = alias.get(k)
        if a and people_key(a) in byk:
            out.append(byk[people_key(a)])
            continue
        miss.append(p)
    if miss:
        return None, miss
    seen, uniq = set(), []
    for n in out:                       # 同じ人が二度出たら一度にする
        if n not in seen:
            seen.add(n)
            uniq.append(n)
    return uniq, []


def strip_tags(s):
    s = re.sub(r"(?s)<[^>]*>", "", s)
    return htmllib.unescape(s).strip()


def base_title(t):
    """
    「○○ (アキ・ローゼンタール SOLO ver.)」→「○○」
    「○○ – TeddyLoid Neon Noir Remix」   →「○○」
    「○○ Lo-fi ver.」                    →「○○」
    別バージョンの歌詞は本体と同じなので、歌詞ページを探すときの二の矢に使う。
    元の曲名と同じになるなら None を返す。
    """
    b = t
    b = re.sub(r"\s*[(（][^()（）]*[)）]\s*$", "", b)
    b = re.sub(r"\s+[-–—]\s+.*$", "", b)
    b = re.sub(r"(?i)\s+[\w'-]*\s*ver\.?\s*$", "", b)
    b = re.sub(r"(?i)\s+remix\s*$", "", b)
    b = b.strip()
    return b if b and b != t.strip() else None


# ──────────────────── index.html から DATA を取り出す ────────────────────

def read_data(path):
    src = open(path, encoding="utf-8").read()
    i = src.find("const DATA = ")
    if i < 0:
        raise SystemExit("index.html の中に 'const DATA = ' が見つからない")
    j = src.find("{", i)
    depth, k, instr, esc = 0, j, False, False
    while k < len(src):
        ch = src[k]
        if instr:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                instr = False
        else:
            if ch == '"':
                instr = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    k += 1
                    break
        k += 1
    blob = src[j:k]
    return src, j, k, json.loads(blob)


def write_data(path, src, j, k, data):
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    open(path, "w", encoding="utf-8").write(src[:j] + blob + src[k:])


# ────────────── 今あるデータから「知っていること」を学ぶ ──────────────

def learn(songs):
    """
    手打ちしないための導出。
      known_ch   : これまで使われたチャンネル名（ここに無いものは要確認）
      mem_branch : メンバー名 → 支部コード
      mem_scope  : メンバー名 → "jp" / "intl"
    """
    known_ch, mem_branch, mem_scope = set(), {}, {}
    for s in songs:
        if s.get("ch"):
            known_ch.add(s["ch"])
        mem = s.get("m") or []
        if len(mem) == 1:
            b = s.get("b") or []
            if len(b) == 1:
                mem_branch.setdefault(mem[0], b[0])
            if s.get("s"):
                mem_scope.setdefault(mem[0], s["s"])
    # 複数人の曲からも、まだ知らないメンバーを拾っておく
    for s in songs:
        mem, b = s.get("m") or [], s.get("b") or []
        if len(b) == 1:
            for m in mem:
                mem_branch.setdefault(m, b[0])
        if s.get("s"):
            for m in mem:
                mem_scope.setdefault(m, s["s"])

    # 手で許可したチャンネルを足す
    extra_ch = read_config_lines(CHANNELS_OK)
    known_ch.update(extra_ch)

    # データにまだ1曲も無い新メンバーを足す
    extra_mem = 0
    mem_info = {}          # 名前 → {"gen":…, "ord":…}
    for ln in read_config_lines(MEMBERS_TXT):
        parts = [x.strip() for x in ln.split(",")]
        if len(parts) >= 2 and parts[0]:
            mem_branch[parts[0]] = parts[1]
            mem_scope[parts[0]] = parts[2] if len(parts) > 2 and parts[2] else "jp"
            info = {}
            if len(parts) > 3 and parts[3]:
                info["gen"] = parts[3]
            if len(parts) > 4 and parts[4].lstrip("-").isdigit():
                info["ord"] = int(parts[4])
            mem_info[parts[0]] = info
            extra_mem += 1

    return known_ch, mem_branch, mem_scope, len(extra_ch), extra_mem, mem_info


# ──────────────────── ホロ曲DB の一覧を読む ────────────────────

def parse_list(html):
    """最新50曲ぶんの行を読む。歌唱者は省略のない sl-artist 側を使う。"""
    rows = []
    # sl-row ごとに切る
    chunks = re.split(r'<div class="sl-row"', html)[1:]
    for ch in chunks:
        title_m = re.search(r'<a class="sl-title-link"[^>]*>(.*?)</a>', ch, re.S)
        vid_m = re.search(r'youtu\.be/([A-Za-z0-9_-]{11})', ch) or \
                re.search(r'img\.youtube\.com/vi/([A-Za-z0-9_-]{11})/', ch)
        date_m = re.search(r'<div class="sl-c sl-date">([\d/]+)</div>', ch)
        song_m = re.search(r'href="/song/(\d+)/"', ch)
        if not (title_m and vid_m):
            continue

        # 歌唱者: sl-artist の中のリンク文字列（「, 」区切りで全員入っている）
        art_m = re.search(r'<div class="sl-c sl-artist">(.*?)</div>', ch, re.S)
        members = []
        if art_m:
            txt = strip_tags(art_m.group(1))
            members = [p.strip() for p in txt.split(",") if p.strip()]

        d = date_m.group(1).replace("/", "-") if date_m else ""
        if d:
            y, mo, da = (d.split("-") + ["", ""])[:3]
            if y and mo and da:
                d = "%s-%02d-%02d" % (y, int(mo), int(da))

        rows.append({
            "t": strip_tags(title_m.group(1)),
            "v": vid_m.group(1),
            "d": d,
            "m": members,
            "song_id": song_m.group(1) if song_m else "",
        })
    return rows


# ──────────────────── YouTube のチャンネルを確かめる ────────────────────

def channel_ok(ch, members, known_ch, mem_branch):
    """
    そのチャンネルの動画に飛ばしてよいか。
    よければ理由の文字列、だめなら None を返す。

    「ホロライブ以外のチャンネルに飛ばさない」という決まりを守るのが先。
    迷ったら通さず、保留して報告する。通すのは次の3つだけ。
      ・前に使ったことのあるチャンネル
      ・hololive / ホロライブ で始まる公式チャンネル
      ・「◯◯ - Topic」で、その「◯◯」を前に見たことがあるとき

    3つめを「- Topic なら何でも通す」にすると、他のアーティストの
    音源チャンネル（例: ジ・エイプリルフールズ - Topic）まで通ってしまう。
    ホロライブのメンバーが参加していても、飛び先は他所のチャンネルなので
    通さない。新しいメンバーの音源チャンネルは一度保留になるが、
    channels-ok.txt に1行足せば次から通る。
    """
    if not ch:
        return None
    if ch in known_ch:
        return "前例あり"
    low = ch.lower()
    if low.startswith("hololive") or ch.startswith("ホロライブ"):
        return "ホロライブ公式のチャンネル"
    if ch.endswith(" - Topic"):
        who = ch[:-len(" - Topic")].strip()
        seen = {c[:-len(" - Topic")].strip() for c in known_ch
                if c.endswith(" - Topic")}
        if who in seen:
            return "本人の音源チャンネル（- Topic）"
    return None


def channel_of(vid):
    url = OEMBED % urllib.parse.quote(
        "https://www.youtube.com/watch?v=" + vid, safe="")
    try:
        return fetch_json(url).get("author_name", "")
    except Exception as e:
        return "!!" + type(e).__name__


# ──────────────────── 歌ネットで曲ページIDを探す ────────────────────

def utanet_once(title, members):
    """
    曲名で1回検索する。戻り値は ("ok", id) / ("none", None) / ("error", None)。
    「見つからなかった」と「取りに行けなかった」を区別するのが肝。
    取りに行けなかっただけの曲に「無い」と印を付けると、二度と調べ直さなくなる。
    「歌い出し」は読まずに捨てる。曲名・歌手名・IDだけを使う。
    """
    url = UTANET_SEARCH % urllib.parse.quote(title)
    try:
        page = fetch(url)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            # 歌ネットは検索結果がゼロのとき404を返すらしい。
            # つまりこれは障害ではなく「その曲名では当たらない」という答え。
            # 障害として数えない。全体を打ち切る理由にもしない。
            return "404", None
        if e.code in (429, 503):
            time.sleep(6.0)        # 混んでいるだけかもしれないので一度だけ待つ
            try:
                page = fetch(url)
            except Exception as e2:
                return "error", "%s → やり直しても %s" % (_why(e), _why(e2))
        else:
            return "error", "%s / %s" % (_why(e), url)
    except Exception as e:
        return "error", "%s / %s" % (_why(e), url)

    # 本当の検索結果は tbody.songlist-table-body の中だけ。
    # 横のランキング枠を拾わないよう、ここで切り出す。
    body = re.search(r'(?s)<tbody class="songlist-table-body">(.*?)</tbody>', page)
    if not body:
        # 検索結果の枠そのものが無い。こういうページは
        #   ・拒否された / 何かのお知らせページを返された
        #   ・ページの作りが変わった
        # のどちらかで、「この曲は歌ネットに無い」という意味ではない。
        # ここで "none" を返すと、読めなかっただけの曲に永久の印が付く。
        t = re.search(r"(?is)<title[^>]*>(.*?)</title>", page)
        return "error", ("検索結果の枠が無い / %d文字 / title=%s"
                         % (len(page), (strip_tags(t.group(1))[:60] if t else "なし")))
    body = body.group(1)

    want_t = norm(title)
    want_m = {norm(m) for m in members}

    cands = []
    for tr in re.split(r"<tr\b", body)[1:]:
        sid = re.search(r'href="/song/(\d+)/"', tr)
        tt = re.search(r'<span class="[^"]*songlist-title[^"]*">(.*?)</span>', tr, re.S)
        if not (sid and tt):
            continue
        if norm(strip_tags(tt.group(1))) != want_t:
            continue
        artists = {norm(strip_tags(a)) for a in
                   re.findall(r'<a href="/artist/\d+/"[^>]*>(.*?)</a>', tr, re.S)}
        cands.append((sid.group(1), artists))
        # ここで tr の残り（歌い出しを含む）は使わずに捨てる

    if not cands:
        return "none", None
    if len(cands) == 1:
        return "ok", cands[0][0]
    for sid, artists in cands:        # 歌手名が一致するものを選ぶ
        if artists & want_m:
            return "ok", sid
    return "none", None                # 決められないなら付けない


def utanet_id(title, members):
    """
    曲名そのままで探し、当たらなければ別バージョンの飾りを落として、もう一度。
    「Everlasting knife Lo-fi ver.」が無くても「Everlasting knife」はある、
    という場合をここで拾う。別バージョンの歌詞は本体と同じなので正しい。
    """
    st, sid = utanet_once(title, members)
    if st in ("ok", "error"):
        return st, sid
    b = base_title(title)        # st は "none" か "404"
    if b:
        time.sleep(PAUSE)
        st2, sid2 = utanet_once(b, members)
        if st2 in ("ok", "error"):
            return st2, sid2
        return ("none", None) if "none" in (st, st2) else ("404", None)
    return ("none", None) if st == "none" else ("404", None)


# ──────────────────── Apple Music の配信日と直リンク ────────────────────

def itunes_lookup(title, members):
    """("ok", 配信日, 曲ID) / ("none", None, None) / ("error", None, None)"""
    who = members[0] if members else ""
    term = (title + " " + who).strip()
    try:
        res = fetch_json(ITUNES % urllib.parse.quote(term)).get("results", [])
    except urllib.error.HTTPError as e:
        return "error", "HTTP %s %s" % (e.code, e.reason), None
    except Exception as e:
        return "error", "%s: %s" % (type(e).__name__, e), None
    want = norm(title)
    for r in res:
        if norm(r.get("trackName", "")) != want:
            continue
        rel = (r.get("releaseDate") or "")[:10]
        tid = r.get("trackId")
        return "ok", (rel or None), (str(tid) if tid else None)
    return "none", None, None


# ──────────────────────────── 集計 ────────────────────────────

# ───────────────── メンバーのアイコン ─────────────────

def talent_ids(known=None):
    """
    メンバー名 → ホロ曲DBのタレント番号。

    まず一覧ページのリンク文字から拾う。そこで取れた名前がこちらの名簿に
    無ければ、そのメンバーのページの見出し（h1）を見に行く。
    一覧ページの書き方に左右されないようにするため。
    """
    known = known or set()
    try:
        idx = fetch(TALENT_INDEX)
    except Exception as e:
        print("  !! 一覧を取りに行けなかった（%s）" % _why(e))
        return {}, 0

    raw = {}
    for m in re.finditer(r'(?is)<a[^>]*href="/talent/(\d+)/"[^>]*>(.*?)</a>', idx):
        tid, inner = m.group(1), m.group(2)
        if tid in raw:
            continue
        name = re.sub(r"\s+", " ", strip_tags(inner)).strip()
        raw[tid] = name

    sample = list(raw.items())[:6]
    print("  一覧ページから拾った生の文字（先頭6件）:")
    for tid, nm in sample:
        print("     /talent/%-5s %r" % (tid, nm[:60]))

    def tidy(x):
        # 「1 星街すいせい 8.6億再生」「ときのそら オリ曲 105曲を見る →」のような形
        x = re.sub(r"^\s*\d+\s+", "", x)
        x = re.sub(r"\s*オリ曲.*$", "", x)
        x = re.sub(r"\s*\d[\d.,]*\s*(万|億)?\s*(曲|再生).*$", "", x)
        x = re.sub(r"[（(].*?[）)]", "", x)
        x = re.sub(r"[→>\s]+$", "", x)
        return re.sub(r"\s+", " ", x).strip()

    out, need = {}, []
    for tid, nm in raw.items():
        t = tidy(nm)
        if t and t in known:
            out[t] = tid
        else:
            need.append(tid)

    print("  一覧の文字だけで名簿と一致: %d人 / 見出しを見に行く: %d人"
          % (len(out), len(need)))

    for n, tid in enumerate(need, 1):
        try:
            page = fetch(BASE + "/talent/%s/" % tid)
        except Exception:
            continue
        time.sleep(0.8)
        m = re.search(r"(?is)<h1[^>]*>(.*?)</h1>", page)
        if not m:
            continue
        nm = re.sub(r"[（(].*?[）)]", "", strip_tags(m.group(1)))
        nm = re.sub(r"\s*(の楽曲|の曲).*$", "", nm).strip()
        if nm:
            out.setdefault(nm, tid)
        if n <= 4:
            print("     見出しから: /talent/%-5s %r" % (tid, nm[:40]))
    return out, len(need)


def portrait_url(tid):
    """
    そのタレントのページから、大きいほうの絵（340×340）の場所を読み取る。

    小さいアイコンは 48×48 しかなく、サイトでは 88px で出しているので
    ぼやける。大きいほうは番号ではなく名前で置かれているため、
    ページの中から /img/talent/◯◯.webp を探す。見つからなければ None。
    """
    try:
        page = fetch(BASE + "/talent/%s/" % tid)
    except Exception as e:
        print("     × /talent/%s を開けない（%s）" % (tid, _why(e)))
        return None
    m = PORTRAIT_RE.search(page)
    return m.group(0) if m else None


def fetch_icons(data, apply=False):
    """
    メンバーのアイコンを取ってきて img/talent/ に保存し、
    roster に tid（タレント番号）を書き込む。

    すでに持っていても、昔の粗い画像（48×48）なら取り直す。
    大きいほうが取れなかったときは、粗いほうを上書きせずに残す。
    粗いほうを混ぜると、切り出し位置がずれて一人だけ変な見た目になるため。
    """
    known = {r["name"] for r in data.get("roster", [])}
    by_name, looked = talent_ids(known)
    print("  名前と番号の対応: %d人（見出しを見に行った: %d人）" % (len(by_name), looked))
    if not by_name:
        return []

    # 名前の読み替え（こちらの名前 → ホロ曲DB側の名前）
    alias = {}
    for ln in read_config_lines(ICON_ALIAS):
        if "=" in ln:
            a, b = ln.split("=", 1)
            if a.strip() and b.strip():
                alias[a.strip()] = b.strip()
    if alias:
        print("  読み替え表: %d件" % len(alias))
        for a, b in alias.items():
            if b in by_name:
                by_name.setdefault(a, by_name[b])
            else:
                print("     ! %s → %s が見つからない" % (a, b))

    roster = data.get("roster", [])
    names = {r["name"] for r in roster}
    miss = [n for n in names if n not in by_name]
    if miss:
        print("  ※ 番号が分からないメンバー: %s" % "・".join(sorted(miss))[:120])

    if apply:
        os.makedirs(ICON_DIR, exist_ok=True)
    got, skip, ng = [], 0, []
    for r in roster:
        tid = by_name.get(r["name"])
        if not tid:
            continue
        r["tid"] = tid
        path = os.path.join(ICON_DIR, "%s.webp" % tid)
        if os.path.exists(path) and os.path.getsize(path) >= ICON_MIN_BYTES:
            skip += 1
            continue
        if not apply:
            got.append(r["name"])
            continue
        url = portrait_url(tid)
        time.sleep(0.6)
        if not url:
            ng.append((r["name"], "大きいほうの絵の場所が分からない"))
            continue
        try:
            raw = fetch_bytes(url)
        except Exception as e:
            ng.append((r["name"], _why(e)))
            continue
        time.sleep(0.6)
        if len(raw) < ICON_MIN_BYTES:
            ng.append((r["name"], "中身が小さすぎる（%dバイト）" % len(raw)))
            continue
        with open(path, "wb") as f:
            f.write(raw)
        got.append(r["name"])

    print("  %s: %d人 / もう持っている: %d人 / 取れなかった: %d人"
          % ("保存した" if apply else "取ってくる予定", len(got), skip, len(ng)))
    for n, why in ng[:8]:
        print("     × %s（%s）" % (n, why))
    if not apply and got:
        print("     例: %s" % "・".join(got[:8]))

    # 粗いまま残っているファイルがあれば知らせる。
    # サイト側は大きい絵の切り出し位置に合わせて表示するので、
    # 粗いファイルが混ざると、その人だけ顔の位置がずれて出る。
    if os.path.isdir(ICON_DIR):
        old = sorted(f for f in os.listdir(ICON_DIR)
                     if f.endswith(".webp")
                     and os.path.getsize(os.path.join(ICON_DIR, f)) < ICON_MIN_BYTES)
        if old:
            print("  ※ まだ粗いままの画像が %d件: %s"
                  % (len(old), "・".join(old[:10])))
    return got


# ───────────────── 全曲の棚卸し ─────────────────

def clean_song_title(t):
    """
    メンバーのページでは、曲名の後ろに再生数や順位がくっついて出る。
      「All for One  302万 3」→「All for One」
    これを落とす。末尾が数字で終わる曲名（Dear you 128√e980 など）は
    手前に空白＋数字の並びが無いので、巻き込まない。
    """
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"\s+\d[\d,]*\s*(万|億)?\s*(再生)?\s*\d*\s*$", "", t).strip()
    return t


def split_solo(title, members):
    """
    「○○ (△△ SOLO ver.)」「○○ - △△ SOLO ver.」「○○(△△ソロ)」から
    本体の曲名と歌っている人を取り出す。当てはまらなければ (None, None)。
    """
    for pat in (r"\s*[(（]([^()（）]*?)[)）]\s*$", r"\s*[-－—]\s*(.+?)\s*$"):
        m = re.search(pat, title)
        if not m:
            continue
        deco, base = m.group(1), title[:m.start()].strip()
        if not re.search(r"(?i)solo|ソロ", deco):
            continue
        nd = norm(deco)
        # 長い名前から先に見る（「AZKi」が別の名前の一部になるのを避ける）
        for who in sorted(members, key=len, reverse=True):
            if norm(who) and norm(who) in nd:
                return base, who
    return None, None


ALT_WORDS = re.compile(
    r"(?i)remix|リミックス|acapella|アカペラ|instrumental|ver\.|version|"
    r"arrange|アレンジ|edit|mix|english|japanese|indonesian|korean|"
    r"英語|日本語|\blive\b")


def alt_candidates(title):
    """
    「○○ - Eurobeat Remix」「○○ (English ver.)」「いのち Acoustic ver.」から、
    本体の曲名と見出し文字の候補を並べて返す。

    1つに決め打ちすると間違える。たとえば
    「Everlasting knife Lo-fi ver.」はハイフンで割ると
    本体が「Everlasting knife Lo」になってしまう。
    候補を全部出して、本体が実在するものを呼び出し側に選ばせる。
    """
    out = []
    # 短くて確かな切り方から順に試す。長く切ると本体まで削ってしまう。
    pats = [
        r"\s*[(（]([^()（）]+)[)）]\s*$",              # 末尾のカッコ
        r"\s+(\S+\s*ver\.?)\s*$",                   # 「… Lo-fi ver.」1語
        r"\s+(\S*\s*remix)\s*$",                    # 「… remix」
        r"\s*[-－–—]\s*([^-－–—]+?)\s*[-－–—]?\s*$",   # 末尾の区切り線
        r"\s+((?:\S+\s+)?\S*\s*ver\.?)\s*$",       # 「… Acoustic ver.」2語
    ]
    for pat in pats:
        m = re.search(pat, title, re.I)
        if not m:
            continue
        base, label = title[:m.start()].strip(), m.group(1).strip()
        if base and label and ALT_WORDS.search(label) and (base, label) not in out:
            out.append((base, label))
    return out


def split_alt(title):
    """候補のうち最初のもの。本体が実在するかは見ない。"""
    c = alt_candidates(title)
    return c[0] if c else (None, None)


def parse_talent(html):
    """
    メンバーのページから、その人の曲を全部拾う。
    曲ページへのリンク1つぶんの中から、曲名・動画IDを取り出す。
    返すのは ([{"id":…, "t":…, "v":…}], 診断文, 生の見本)。
    """
    body = re.sub(r"(?is)<(script|style)\b.*?</\1>", "", html)
    out, seen = [], set()
    sample = ""

    TEXT_SM = re.compile(
        r'(?is)<(span|div|h\d)[^>]*class="[^"]*\btext-sm\b[^"]*"[^>]*>(.*?)</\1>')

    for m in re.finditer(r'(?is)<a[^>]*href="/song/(\d+)/"[^>]*>(.*?)</a>', body):
        sid, inner = m.group(1), m.group(2)
        if sid in seen:
            continue
        if not sample and len(inner) > 60:
            sample = re.sub(r"\s+", " ", m.group(0))[:900]
        t = TEXT_SM.search(inner)
        title = clean_song_title(strip_tags(t.group(2)) if t else strip_tags(inner))
        if not title:
            continue
        v = re.search(r'img\.youtube\.com/vi/([A-Za-z0-9_-]{11})/', inner)
        dm = re.search(r"(20\d\d)[/.-](\d{1,2})[/.-](\d{1,2})", strip_tags(inner))
        seen.add(sid)
        out.append({"id": sid, "t": title, "v": v.group(1) if v else "",
                    "d": ("%s-%02d-%02d" % (dm.group(1), int(dm.group(2)), int(dm.group(3))))
                         if dm else ""})

    way = "%d件（曲名の取り方: %s）" % (
        len(out), "text-sm" if TEXT_SM.search(body) else "リンクの文字そのまま")
    return out, way, sample


def song_detail(sid, vid=""):
    """
    曲ごとのページから公開日を取る。
    ページには出来事が日付つきで並んでいる（MV投稿・フル投稿・配信開始など）。
    その曲の動画IDが載っている行の日付を最優先。無ければ一番古い日付。
    返すのは (日付, 診断文)。
    """
    try:
        page = fetch(BASE + "/song/%s/" % sid)
    except Exception as e:
        return "", _why(e)
    body = re.sub(r"(?is)<(script|style)\b.*?</\1>", "", page)
    # 「ほかの曲」などの後ろは見ない
    for mark in ('id="others"', "関連する曲", "同じ", "ほかの"):
        i = body.find(mark, 2000)
        if i > 0:
            body = body[:i]
            break

    DATE = re.compile(r"(20\d\d)[/.-](\d{1,2})[/.-](\d{1,2})")
    found = []
    for m in re.finditer(r"(?is)<li\b[^>]*>(.*?)</li>", body):
        chunk = m.group(1)
        d = DATE.search(strip_tags(chunk))
        if not d:
            continue
        iso = "%s-%02d-%02d" % (d.group(1), int(d.group(2)), int(d.group(3)))
        found.append((iso, vid and (vid in chunk)))
    if not found:
        for d in DATE.finditer(strip_tags(body)):
            found.append(("%s-%02d-%02d"
                          % (d.group(1), int(d.group(2)), int(d.group(3))), False))

    hit = [f[0] for f in found if f[1]]
    best = hit[0] if hit else (min(f[0] for f in found) if found else "")
    today = time.strftime("%Y-%m-%d", time.gmtime())
    if best and not ("2016-01-01" <= best <= today):
        return "", "ありえない日付 %s" % best
    return best, ("動画IDの行から" if hit else ("一番古い日付 / 候補%d件" % len(found)))


def audit_talents(data, known_ch, mem_branch, mem_scope, apply=False, loud=True):
    """
    メンバーごとのページを全部見て、ホロ曲DBにあってこちらに無い曲を洗い出す。
    apply のときだけ、ソロバージョンを本体の曲に畳む（それ以外は書き換えない）。
    突き合わせは動画IDを最優先。無いときだけ曲名で見る。
    """
    print("  メンバーの一覧を取りに行く …")
    try:
        idx = fetch(TALENT_INDEX)
    except Exception as e:
        print("  !! 取りに行けなかった（%s）" % _why(e))
        return []
    ids = list(dict.fromkeys(re.findall(r'href="/talent/(\d+)/"', idx)))
    print("  メンバーのページ %d件" % len(ids))
    if not ids:
        print("  !! 1件も見つからない。ページの作りが変わった可能性")
        return []

    songs = data["songs"]
    members = {r["name"] for r in data.get("roster", [])}
    by_title = {norm(x["t"]): x for x in songs}
    have_v = set()
    for x in songs:
        if x.get("v"):
            have_v.add(x["v"])
        for key in ("sv", "av"):          # 畳んだソロ版・別バージョンも持っている扱い
            for e in (x.get(key) or []):
                if e.get("v"):
                    have_v.add(e["v"])

    miss, total, novid = {}, 0, 0
    for n, tid in enumerate(ids, 1):
        try:
            page = fetch(BASE + "/talent/%s/" % tid)
        except Exception as e:
            print("  !! /talent/%s/ … %s" % (tid, _why(e)))
            continue
        time.sleep(1.5)
        got, way, _ = parse_talent(page)
        m = re.search(r"(?is)<h1[^>]*>(.*?)</h1>", page)
        who = strip_tags(m.group(1)) if m else ("talent/" + tid)
        who = re.sub(r"[（(].*?[）)]", "", who)
        who = re.sub(r"\s*(の楽曲|の曲).*$", "", who).strip()
        total += len(got)
        if n <= 2 or not got:
            print("  %-16s %s" % (who[:16], way))
        for g in got:
            if g["v"] and g["v"] in have_v:
                continue
            if not g["v"]:
                novid += 1
            if norm(g["t"]) in by_title:
                continue
            e = miss.setdefault(g["id"],
                                {"t": g["t"], "v": g["v"], "d": g.get("d", ""), "who": []})
            if who not in e["who"]:
                e["who"].append(who)

    print("  読んだ曲（のべ）: %d / 動画IDが取れなかったもの: %d" % (total, novid))
    print()

    # ── ソロバージョン ──
    folded, orphan = [], []
    rest = {}
    for sid, e in miss.items():
        base, person = split_solo(e["t"], members)
        if not (base and person):
            rest[sid] = e
            continue
        host = by_title.get(norm(base))
        if not host:
            orphan.append(e)
            continue
        if apply:
            sv = host.setdefault("sv", [])
            if not any(x.get("v") == e["v"] for x in sv):
                sv.append({"n": person, "v": e["v"]})
        folded.append((e["t"], host["t"], person))

    # ── 別バージョン（リミックス・言語ちがいなど）を本体に畳む ──
    alt, alt_orphan = [], {}
    for sid, e in list(rest.items()):
        cands = alt_candidates(e["t"])
        if not cands:
            continue
        host = label = None
        for base, lb in cands:
            h = by_title.get(norm(base))
            if h:
                host, label = h, lb
                break
        if host is None:
            alt_orphan[sid] = e
            continue
        if apply:
            av = host.setdefault("av", [])
            if not any(x.get("v") == e["v"] for x in av):
                av.append({"n": label, "v": e["v"]})
        alt.append((e["t"], host["t"], label))
        del rest[sid]

    print("  ── ソロバージョン: %d件 ──" % (len(folded) + len(orphan)))
    for t, h, person in sorted(folded):
        print("     %s %-44s → %s（%s）"
              % ("畳んだ" if apply else "畳める", t[:44], h, person))
    for e in orphan:
        print("     本体が無いので見送り: %s" % e["t"])
    if folded and apply:
        for h in songs:
            if h.get("sv"):
                order = {nm: i for i, nm in enumerate(h.get("m") or [])}
                h["sv"].sort(key=lambda x: order.get(x["n"], 99))
    print()
    print("  ── 別バージョン（リミックス・言語ちがいなど）: %d件 ──" % len(alt))
    for t, h, label in sorted(alt)[:40]:
        print("     %s %-40s → %s（%s）"
              % ("畳んだ" if apply else "畳める", t[:40], h[:22], label[:20]))
    if len(alt) > 40:
        print("     …ほか %d件" % (len(alt) - 40))
    if alt_orphan:
        print("     本体が無いので見送り: %d件" % len(alt_orphan))
        for e in list(alt_orphan.values())[:6]:
            print("        %s" % e["t"][:48])
    print()

    # ── 残り。種類ごとに数える ──
    def kind(t):
        if re.search(r"(?i)remix|リミックス|acapella|アカペラ|instrumental", t):
            return "リミックス・アカペラなど"
        if re.search(r"(?i)(english|japanese|indonesian|korean)\s*ver|英語|日本語", t):
            return "言語ちがい"
        if re.search(r"(?i)ver\.|version|\(20\d\d", t):
            return "そのほかの別バージョン"
        if re.search(r"(?i)^(intro|interlude|outro|prelude|skit)\b|:$", t):
            return "イントロ・間奏など"
        return "ふつうの曲（たぶんアルバム収録でMVなし）"

    cats = {}
    for sid, e in rest.items():
        cats.setdefault(kind(e["t"]), []).append(e)

    withd = sum(1 for e in rest.values() if e.get("d"))
    print("  ── そのほか、こちらに無い曲: %d件（うち公開日が取れた: %d件） ──"
          % (len(rest), withd))
    for c in sorted(cats, key=lambda c: -len(cats[c])):
        print("     %-34s %4d件" % (c, len(cats[c])))
        for e in sorted(cats[c], key=lambda x: x["t"])[:6]:
            print("        %-44s ← %s" % (e["t"][:44], "・".join(e["who"])[:20]))
        if len(cats[c]) > 6:
            print("        …ほか %d件" % (len(cats[c]) - 6))

    # ── 残りの曲を足す ──
    pool = [(sid, e) for sid, e in rest.items() if e["v"]]
    novid_list = [e for sid, e in rest.items() if not e["v"]]
    n_try = len(pool) if apply else min(25, len(pool))
    added, held, nodate = [], [], []
    if n_try:
        print()
        print("  ── 曲ごとのページから公開日を取り、足す（%d件）──" % n_try)
        roster = {r["name"] for r in data.get("roster", [])}
        shown = 0
        for sid, e in sorted(pool, key=lambda x: x[1]["t"])[:n_try]:
            d, why = song_detail(sid, e["v"])
            time.sleep(1.0)
            if not d:
                nodate.append((e["t"], why))
                continue
            ch = channel_of(e["v"])
            time.sleep(0.4)
            if channel_ok(ch, [w for w in e["who"] if w in roster],
                          known_ch, mem_branch) is None:
                held.append((e["t"], ch))
                continue
            mem = [w for w in e["who"] if w in roster]
            if not mem:
                held.append((e["t"], "歌った人が分からない（%s）" % "・".join(e["who"])[:24]))
                continue
            br, sc = [], []
            for mm in mem:
                b = mem_branch.get(mm)
                if b and b not in br:
                    br.append(b)
                sc.append(mem_scope.get(mm, "jp"))
            rec = {"d": d, "t": e["t"], "a": "", "m": mem, "g": [], "b": br,
                   "s": (sc[0] if sc else "jp"), "v": e["v"], "n": len(mem),
                   "c": 0, "o": 1 if len(mem) == 1 else 0, "w": 0, "ch": ch}
            added.append(rec)
            shown += 1
            if shown <= 15:
                print("     ○ %s  %-36s %s"
                      % (d, e["t"][:36], "・".join(mem)[:26]))
        if len(added) > 15:
            print("     …ほか %d件" % (len(added) - 15))
        print("     足せる: %d件 / 公開日が取れない: %d件 / 保留: %d件"
              % (len(added), len(nodate), len(held)))
        for t, why in nodate[:8]:
            print("       日付なし: %-34s （%s）" % (t[:34], why))
        for t, why in held[:8]:
            print("       保留: %-34s （%s）" % (t[:34], why))
        if novid_list:
            print("     動画IDが無いので見送り: %d件" % len(novid_list))
        if apply and added:
            data["songs"].extend(added)
            data["songs"].sort(key=lambda x: x.get("d") or "", reverse=True)
            print("     → %d曲を足しました" % len(added))
        elif not apply:
            print("     ※ 下見なので最初の%d件だけ試しました（足していません）" % n_try)
    return folded + alt + added


# ───────────────── フェスのセットリスト ─────────────────

def parse_setlist(html):
    """
    ホロ曲DBのセットリストページ1枚を読む。
    返すのは {"title":…, "stages":[…], "diag":…}。
    歌詞は扱わない（曲順・曲名・歌った人・動画IDだけ）。

    タグの中で改行していたり属性の順番が違ったりしても外さないよう、
    class は「その語を含むか」で見る。
    """
    body = re.sub(r"(?is)<(script|style)\b.*?</\1>", "", html)
    diag = []

    m = re.search(r"(?is)<h1[^>]*>(.*?)</h1>", body)
    title = strip_tags(m.group(1)) if m else ""
    title = re.sub(r"\s*セットリスト\s*$", "", title).strip()

    # 公演の区切り
    marks = [(m.start(), m.group(1))
             for m in re.finditer(r'id\s*=\s*"(stage-\d+)"', body)]
    diag.append("stage印 %d個" % len(marks))

    # ページの後半には「ほかの全体ライブ」の日付が並ぶので切る。
    # ただし最初の公演より前では切らない（切ると中身が消える）。
    first = marks[0][0] if marks else 0
    cut = len(body)
    for mark in ('id="others"', 'id="sources"', "ほかの全体ライブ"):
        i = body.find(mark, first + 1)
        if i > 0:
            cut = min(cut, i)
    main = body[:cut]
    diag.append("本文 %d文字" % len(main))

    # 開催期間は、タイトルのすぐ下（最初の公演より前）に書いてある。
    # 公演ごとの日付は 7th 以外には無く、どの公演が何日目かはページから
    # 読み取れない。分からないものを推測で埋めない。
    head = body[:first] if first else body[:4000]
    dates = []
    for y, mo, da in re.findall(r"(20\d\d)[/.-](\d{1,2})[/.-](\d{1,2})", head):
        d = "%s-%02d-%02d" % (y, int(mo), int(da))
        if d not in dates:
            dates.append(d)
    diag.append("開催日 %d個" % len(dates))

    # 公演の名前は目次から（#stage-1 → 「hololive STAGE1」）
    names = {}
    for sid, label in re.findall(r'href\s*=\s*"#(stage-\d+)"[^>]*>(.*?)</a>', body, re.S):
        names.setdefault(sid, strip_tags(label))

    marks = [(a, sid) for a, sid in marks if a < cut]
    if not marks:
        marks = [(0, "stage-1")]
    marks.append((len(main), None))

    LI = re.compile(r'(?is)<li[^>]*class="[^"]*break-inside-avoid[^"]*"[^>]*>(.*?)</li>')
    TITLE = re.compile(r'(?is)<div[^>]*class="[^"]*\btext-sm\b[^"]*"[^>]*>(.*?)</div>')
    NO = re.compile(r'(?is)<span[^>]*class="[^"]*\bw-6\b[^"]*"[^>]*>\s*(\d+)\s*</span>')
    WHO = re.compile(r'(?is)<div[^>]*class="[^"]*text-ink/60[^"]*"[^>]*>(.*?)</div>')
    VID = re.compile(r'img\.youtube\.com/vi/([A-Za-z0-9_-]{11})/')

    total_li = len(LI.findall(main))
    diag.append("曲の行 %d個" % total_li)

    stages = []
    for idx in range(len(marks) - 1):
        a, sid = marks[idx]
        chunk = main[a:marks[idx + 1][0]]
        songs = []
        for li in LI.findall(chunk):
            t = TITLE.search(li)
            if not t:
                continue
            name = strip_tags(t.group(1))
            if not name:
                continue
            rec = {"n": len(songs) + 1, "t": name}
            no = NO.search(li)
            if no:
                rec["n"] = int(no.group(1))
            w = WHO.search(li)
            if w:
                w = re.sub(r"\s+", " ", strip_tags(w.group(1))).strip()
                if w:
                    rec["by"] = w
            v = VID.search(li)
            if v:
                rec["v"] = v.group(1)
            songs.append(rec)
        if not songs:
            continue
        d = re.search(r"(20\d\d)[/.-](\d{1,2})[/.-](\d{1,2})", chunk)
        sd = ("%s-%02d-%02d" % (d.group(1), int(d.group(2)), int(d.group(3)))) if d else ""
        if not sd and len(dates) == 1:
            sd = dates[0]          # 1日だけの開催なら、その日で確定
        stages.append({
            "name": names.get(sid) or ("公演%d" % (len(stages) + 1)),
            "date": sd,
            "songs": songs,
        })
    return {"title": title, "stages": stages, "dates": dates,
            "diag": " / ".join(diag)}


def update_setlists(data, loud=True):
    """
    フェスのセットリスト一覧を見に行き、まだ持っていないフェスを取り込む。
    一度取り込んだフェスは二度と取りに行かない（セトリは後から変わらない）。
    新しいフェスのページができれば、次の週に自動で入る。
    """
    fes = data.setdefault("fes", [])
    have = {f["key"] for f in fes}
    try:
        idx = fetch(SETLIST_INDEX)
    except Exception as e:
        print("  !! 一覧を取りに行けなかった（%s）。今回は何もしない" % _why(e))
        return []

    keys = []
    for href in dict.fromkeys(re.findall(r'href="(/feature/setlist/([^"/]+)/)"', idx)):
        path, key = href
        keys.append((key, SETLIST_BASE + path))

    added = []
    for key, url in keys:
        if key in have:
            continue
        if not key.endswith("-fes"):
            # 「Bloom,」などフェス以外。入れるかどうかは持ち主が決めること。
            if loud:
                print("  ・フェス以外なので見送り: %s" % key)
            continue
        try:
            page = fetch(url)
        except Exception as e:
            print("  !! %s を取りに行けなかった（%s）" % (key, _why(e)))
            continue
        time.sleep(PAUSE)
        got = parse_setlist(page)
        if not got["stages"]:
            print("  !! %s を読み取れなかった（%d文字 / %s / 見出し=%s）"
                  % (key, len(page), got.get("diag", ""), got.get("title") or "なし"))
            # 次に直すための手がかりを少しだけ出す
            m = re.search(r'(?is)<li[^>]*break-inside-avoid.{0,600}', page)
            if m:
                print("     行の実物 → %s" % re.sub(r"\s+", " ", m.group(0))[:500])
            else:
                print("     break-inside-avoid が1つも無い。"
                      "ページの作りが根本から変わっている可能性")
            continue
        fes.append({"key": key, "title": got["title"], "url": url,
                    "dates": got.get("dates") or [], "stages": got["stages"]})
        added.append(key)
        if loud:
            tot = sum(len(st["songs"]) for st in got["stages"])
            dd = got.get("dates") or []
            span = (dd[0] if len(dd) == 1
                    else ("%s〜%s" % (dd[0], dd[-1]) if dd else "開催日なし"))
            print("  ○ %s ─ %s（%s）" % (key, got["title"], span))
            for st in got["stages"]:
                print("      %s  %s  %d曲 / 1曲目: %s"
                      % (st["date"] or "日付なし", st["name"],
                         len(st["songs"]), st["songs"][0]["t"]))
            print("      合計 %d曲" % tot)

    # 開催日の古い順に並べる
    fes.sort(key=lambda f: (f.get("dates") or [""])[0])
    return added


def expand_units(data, units, known=None, alias=None, left=None, loud=True):
    """
    「歌った人」が空で、アーティスト名がユニット名になっている曲を、
    そのユニットのメンバーに開く。開かないと、メンバー名で絞り込んだとき
    その曲が出てこない（例: FLOW GLOW の全体曲が、響咲リオナの一覧に出ない）。

    ユニット名でなくても「A／B／C」のように何人かの名前がひと続きで
    来ていたら、そこでも分ける。分けないと、その並び全体が一人の
    メンバーとして名簿に載ってしまう。

    アーティスト名（a）はそのまま残すので、表示では今までどおり
    ユニット名が先に出る。
    """
    known = known or set()
    alias = alias or {}
    left = left or {}
    done = []
    unknown = {}
    for x in data["songs"]:
        mem = x.get("m") or []
        if mem and len(mem) > 1:
            continue
        who = x.get("a") or (mem[0] if mem else "")
        if not who:
            continue
        key = unicodedata.normalize("NFKC", who)
        if key not in units:
            # 名前を分けにいくのは、歌った人が入っていないか、その一人の
            # 名前自体に区切り記号が入っているときだけ。
            # 「DYES IWASAKI & 癒月ちょこ」のように、歌った人は正しく入って
            # いて、アーティスト欄に外部の人が並んでいるだけの曲は触らない。
            if mem:
                target = mem[0] if SPLIT_RE.search(mem[0]) else ""
            else:
                target = who
            people, miss = split_people(target, known, alias)
            if people:
                x["m"] = people
                x["n"] = len(people)
                x["o"] = 1 if len(people) == 1 else 0
                done.append((x["t"], who, len(people)))
                if loud:
                    print("  分けた: %-30s %s → %d人"
                          % (x["t"][:30], "・".join(people), len(people)))
                continue
            if miss and loud:
                print("  ! %s …「%s」の %s が名簿に無いので触っていない"
                      % (x["t"][:26], target[:40], "・".join(miss)))
            if not mem:
                unknown[who] = unknown.get(who, 0) + 1
            continue
        # 卒業より後の曲には、卒業した人を入れない
        x["m"] = members_on(units[key], left, x.get("d") or "")
        x["n"] = len(x["m"])
        x["o"] = 1 if len(x["m"]) == 1 else 0   # ソロ印も人数に合わせる
        done.append((x["t"], who, len(x["m"])))
        if loud:
            print("  開いた: %-34s %s → %d人" % (x["t"][:34], who, len(x["m"])))
    if loud and unknown:
        print("  ※ 歌った人が空のままの曲（誰が歌ったか分からないので触っていない）:")
        for a, n in sorted(unknown.items(), key=lambda kv: -kv[1]):
            print("      %s … %d曲" % (a, n))
    return done


def fold_solo_versions(data, loud=True):
    """
    「◯◯ SOLO ver.」のように、人の名前が入った別バージョンを、本体の曲に畳む。

    同じ曲が人数ぶん並ぶのを避けるため。畳んだ側は曲としては消えるが、
    その子だけが歌っている動画へのリンクは本体の sv に残すので、辿れる。

    畳む条件は「歌っている人の名前が、曲名の飾りの部分に入っていること」。
      神ツモ☆ドラドラ伝説 (白上フブキ SOLO ver.)  → 畳む（白上フブキが飾りにいる）
      Everlasting knife Lo-fi ver.             → 畳まない（人の名前が無い）
      スキスキDie… – TeddyLoid Neon Noir Remix   → 畳まない（同上）
    何度走らせても同じ結果になる（既に畳んだものは対象にならない）。
    """
    songs = data["songs"]
    by_title = {}
    for x in songs:
        by_title.setdefault(norm(x["t"]), []).append(x)

    folded = []
    for x in list(songs):
        mem = x.get("m") or []
        if len(mem) != 1:
            continue
        b = base_title(x["t"])
        if not b:
            continue
        who = norm(mem[0])
        if not who or who in norm(b) or who not in norm(x["t"]):
            continue               # 飾りの部分に名前が無いなら別の曲
        host = next((h for h in by_title.get(norm(b), []) if h is not x), None)
        if host is None:
            continue               # 本体が無いなら、そのまま1曲として残す
        sv = host.setdefault("sv", [])
        if not any(e.get("v") == x["v"] for e in sv):
            sv.append({"n": mem[0], "v": x["v"]})
        songs.remove(x)
        by_title[norm(x["t"])].remove(x)
        folded.append((x["t"], host["t"]))
        if loud:
            print("  畳んだ: %s → %s" % (x["t"], host["t"]))

    # 本体のメンバーの並び順に合わせて並べ替える
    for h in songs:
        if h.get("sv"):
            order = {n: i for i, n in enumerate(h.get("m") or [])}
            h["sv"].sort(key=lambda e: order.get(e["n"], 99))
    return folded


def drop_by_channel(data, loud=True):
    """
    drop-channels.txt に書いたチャンネルの曲を外す。
    ホロライブ以外のチャンネルに飛ぶ曲を置かない、という決まりのため。
    畳んであるソロ版・別バージョンも、同じチャンネルのものは外す。
    """
    bad = set(read_config_lines(DROP_TXT))
    if not bad:
        return []
    songs = data["songs"]
    gone = []
    for x in list(songs):
        if x.get("ch") in bad:
            songs.remove(x)
            gone.append((x["t"], x["ch"]))
            if loud:
                print("  外した: %-34s （%s）" % (x["t"][:34], x["ch"]))
    return gone


def fold_alt_versions(data, loud=True):
    """
    既に1曲として入っている別バージョンを、本体の行の下に畳む。
    keep-separate.txt に書いた曲は畳まない。
    何度走らせても同じ結果になる。
    """
    keep = {norm(x) for x in read_config_lines(KEEP_TXT)}
    songs = data["songs"]
    by_title = {}
    for x in songs:
        by_title.setdefault(norm(x["t"]), []).append(x)

    done = []
    for x in list(songs):
        if norm(x["t"]) in keep:
            continue
        host = label = None
        for base, lb in alt_candidates(x["t"]):
            h = next((h for h in by_title.get(norm(base), []) if h is not x), None)
            if h is not None:
                host, label = h, lb
                break
        if host is None:
            continue
        av = host.setdefault("av", [])
        if not any(e.get("v") == x["v"] for e in av):
            av.append({"n": label[:40], "v": x["v"]})
        songs.remove(x)
        by_title[norm(x["t"])].remove(x)
        done.append((x["t"], host["t"], label))
        if loud:
            print("  畳んだ: %-44s → %s（%s）"
                  % (x["t"][:44], host["t"][:24], label[:24]))
    if loud and keep:
        print("  ※ 畳まずに残した指定: %d件" % len(keep))
    return done


def drop_graduated(data, units, left, mem_branch, mem_scope, loud=True):
    """
    卒業・脱退したあとに出た曲から、その人を外す。

    ユニット名を人数ぶんに開くとき、今のメンバーをそのまま当てはめるので、
    卒業より後の曲にも昔のメンバーが入ってしまう。

    外すのは「ユニット名から開いたと分かる曲」だけに絞る。
      ・アーティスト名がユニット名
      ・または歌った人の顔ぶれがユニットの名簿とぴったり同じ
    名指しで歌った人として載っている曲には触らない。卒業した人が歌って
    いる曲が、卒業後に出たというだけで消えてしまわないようにするため。
    """
    if not left or not units:
        return []
    unit_sets = []
    for name, mem in units.items():
        unit_sets.append((name, set(mem)))
    done = []
    for x in data["songs"]:
        mem = x.get("m") or []
        d = x.get("d") or ""
        if len(mem) < 2 or not d:
            continue
        out = members_on(mem, left, d)
        if len(out) == len(mem):
            continue
        akey = unicodedata.normalize("NFKC", x.get("a") or "")
        from_unit = akey in units or any(set(mem) == s for _, s in unit_sets)
        if not from_unit:
            if loud:
                print("  ! %s は %s より後だが、名指しなので触っていない"
                      % (x["t"][:30], "・".join(set(mem) - set(out))))
            continue
        gone = [m for m in mem if m not in out]
        x["m"] = out
        x["n"] = len(out)
        x["o"] = 1 if len(out) == 1 else 0
        br = []
        for m in out:
            b = mem_branch.get(m)
            if b and b not in br:
                br.append(b)
        if br:
            x["b"] = sorted(br)
            sc = {mem_scope.get(m, "jp") for m in out}
            x["s"] = sc.pop() if len(sc) == 1 else "both"
        done.append((x["t"], gone))
        if loud:
            print("  外した: %-30s %s（%s 時点では卒業済み）"
                  % (x["t"][:30], "・".join(gone), d))
    return done


def fix_branches(data, mem_branch, mem_scope, loud=True):
    """
    支部（b）が空のままの曲を、歌っている人から埋める。

    追加したときに名前が分からなかった曲は、支部が空のまま入る。
    あとからユニットを開いたり名前を分けたりして人が分かっても、
    支部は空のままなので、JP/EN/ID のしぼりこみに出てこない。
    空のものだけ直す。もう入っているものには触らない。
    """
    fixed = []
    for x in data["songs"]:
        if x.get("b"):
            continue
        mem = x.get("m") or []
        if not mem or any(m not in mem_branch for m in mem):
            continue
        br = []
        for m in mem:
            if mem_branch[m] not in br:
                br.append(mem_branch[m])
        x["b"] = sorted(br)
        sc = {mem_scope.get(m, "jp") for m in mem}
        x["s"] = sc.pop() if len(sc) == 1 else "both"
        fixed.append((x["t"], "・".join(x["b"]), x["s"]))
        if loud:
            print("  支部を入れた: %-30s %s / %s"
                  % (x["t"][:30], "・".join(x["b"]), x["s"]))
    return fixed


def fix_roster(data, mem_branch, mem_info, loud=True):
    """
    メンバー一覧（roster）を曲の実態に合わせる。
      ・各メンバーの曲数を数え直す
      ・曲に出てくるのに一覧にいない人を足す
    ここを忘れると、曲は増えたのにメンバーから探せない、という穴があく。
    """
    songs = data["songs"]
    roster = data.setdefault("roster", [])
    actual = {}
    for s in songs:
        for m in (s.get("m") or []):
            actual[m] = actual.get(m, 0) + 1

    fixed = 0
    for r in roster:
        n = actual.get(r["name"], 0)
        if r.get("count") != n:
            if loud:
                print("  曲数を直した: %-18s %s → %d" % (r["name"], r.get("count"), n))
            r["count"] = n
            fixed += 1

    # 曲が1つも無くなった項目は名簿から外す。
    # ユニット名が人の名前として入ってしまったものを人数ぶんに開くと、
    # 元のユニット名が0曲で残ってしまうため。
    gone = [r["name"] for r in roster if actual.get(r["name"], 0) == 0]
    if gone:
        for n in gone:
            if loud:
                print("  名簿から外した: %s（0曲になった）" % n)
        roster[:] = [r for r in roster if actual.get(r["name"], 0) > 0]

    have = {r["name"] for r in roster}
    # 支部ごとの一番後ろの並び順。新しい人の置き場所を決めるのに使う。
    tail = {}
    for r in roster:
        tail[r["branch"]] = max(tail.get(r["branch"], 0), r.get("ord", 0))

    added = []
    for name in sorted(actual, key=lambda n: -actual[n]):
        if name in have:
            continue
        br = mem_branch.get(name) or "JP"
        info = mem_info.get(name, {})
        if "ord" in info:
            o = info["ord"]
        else:
            o = tail.get(br, 0) + 1
            tail[br] = o
        roster.append({"name": name, "branch": br, "count": actual[name],
                       "gen": info.get("gen", "そのほか"), "ord": o})
        added.append(name)
        if loud:
            mark = "" if info else "（期生の指定が無いので「そのほか」に置いた）"
            print("  一覧に足した: %s / %s / %d曲 / 並び順%d %s"
                  % (name, br, actual[name], o, mark))

    # 並び順で整える。支部ごとの番号帯が重ならないので、これで支部も期生もまとまる。
    roster.sort(key=lambda r: (r.get("ord", 0), r["name"]))
    return fixed, added


def fix_solo_flags(data, loud=True):
    """
    ソロ印（o）と実際の人数が食い違っている曲を直す。
    歌った人が空だった頃に付いた印が、ユニットを開いたあとも残っていることがある。
    """
    fixed = []
    for x in data["songs"]:
        want = 1 if len(x.get("m") or []) == 1 else 0
        if x.get("o") != want:
            if loud:
                print("  ソロ印を直した: %-30s %d人なので o=%d"
                      % (x["t"][:30], len(x.get("m") or []), want))
            x["o"] = want
            fixed.append(x["t"])
    return fixed


def recount(data):
    songs = data["songs"]
    meta = data["meta"]
    dates = sorted(s["d"] for s in songs if s.get("d"))
    meta["total"] = len(songs)
    meta["range"] = [dates[0], dates[-1]] if dates else ["", ""]
    # ページ側のコメントのとおり、calls / calls2 / calls3 は「そのボタンで
    # 実際に出てくる曲数」＝累計。calls2 は c>=2 であって c==2 ではない。
    meta["calls"] = sum(1 for s in songs if (s.get("c") or 0) >= 1)
    meta["calls2"] = sum(1 for s in songs if (s.get("c") or 0) >= 2)
    meta["calls3"] = sum(1 for s in songs if (s.get("c") or 0) >= 3)
    meta["solos"] = sum(1 for s in songs if len(s.get("m") or []) == 1)
    # グループ曲＝2人以上で歌っている曲。元の全体曲フラグ（w）は
    # ホロライブ全体の曲だけを指していて38曲しかなく、ユニットの曲が漏れる。
    meta["groups"] = sum(1 for s in songs if len(s.get("m") or []) >= 2)
    meta["dated"] = sum(1 for s in songs if s.get("r"))
    meta["dated_apple"] = sum(1 for s in songs if s.get("rs") == "apple")
    meta["updated"] = time.strftime("%Y-%m-%d", time.gmtime())
    return meta


# ──────────────────────────── 本体 ────────────────────────────

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default="index.html")
    ap.add_argument("--apply", action="store_true",
                    help="付けると実際に書き換える。付けないと下見だけ")
    ap.add_argument("--icons", action="store_true",
                    help="メンバーのアイコンを取ってきて img/talent/ に保存する")
    ap.add_argument("--audit", action="store_true",
                    help="メンバーのページを全部見て、こちらに無い曲を洗い出す（報告だけ）")
    args = ap.parse_args()

    src, j, k, data = read_data(args.file)
    songs = data["songs"]
    n_before = len(songs)
    bytes_before = len(src)
    print("今のデータ: %d曲 / 最終更新 %s" % (len(songs), data["meta"].get("updated")))

    units = read_units()
    name_alias = read_name_alias()
    left_on = read_left()
    known_ch, mem_branch, mem_scope, n_ch, n_mem, mem_info = learn(songs)
    # 名前の照合に使う名簿。今いるメンバーと、手で足したメンバー。
    known_mem = {r["name"] for r in data.get("roster", [])} | set(mem_branch)
    print("学習: チャンネル %d種 / メンバー %d人分の支部"
          % (len(known_ch), len(mem_branch)))
    print("      （うち手で許可したチャンネル %d件 / 手で足したメンバー %d人 / "
          "ユニット %d件 / 別名 %d件 / 卒業 %d件）"
          % (n_ch, n_mem, len(units), len(name_alias), len(left_on)))

    by_vid = {s["v"]: s for s in songs if s.get("v")}
    # 本体に畳んだソロ版の動画IDも「持っている」と見なす。
    # そうしないと毎週また拾ってきて、毎週また畳む、の繰り返しになる。
    for s in songs:
        for key in ("sv", "av"):
            for e in (s.get(key) or []):
                if e.get("v"):
                    by_vid.setdefault(e["v"], s)
    by_title = {}
    for s in songs:
        by_title.setdefault(norm(s["t"]), []).append(s)

    if args.icons:
        print("\n[アイコン] メンバーの画像を取ってくる")
        got = fetch_icons(data, apply=args.apply)
        if not args.apply:
            print("\n下見だけなので、何も保存していません。")
            return 0
        write_data(args.file, src, j, k, data)
        print("\n%s を書き換えました（roster にタレント番号を入れました）。" % args.file)
        return 0

    if args.audit:
        print("\n[棚卸し] メンバーごとのページを全部見る")
        folded = audit_talents(data, known_ch, mem_branch, mem_scope,
                               apply=args.apply)
        if not args.apply:
            print("\n棚卸しだけなので、ファイルは書き換えていません。")
            print("（ソロバージョンを実際に畳むには、"
                  "「実際に書き換える」にもチェックを入れて走らせます）")
            return 0
        if not folded:
            print("\n畳むものが無かったので、書き換えていません。")
            return 0
        fix_solo_flags(data)
        fix_roster(data, mem_branch, mem_info)
        m = recount(data)
        write_data(args.file, src, j, k, data)
        print("\n%s を書き換えました。" % args.file)
        print("  合計 %d曲 / ソロ %d / グループ %d"
              % (m["total"], m["solos"], m["groups"]))
        return 0

    # ── 1. ホロ曲DB の最新50曲を見る ──
    print("\n[1] ホロ曲DB の最新一覧を読む")
    try:
        rows = parse_list(fetch(LIST_URL))
    except Exception as e:
        print("  !! 取得できなかった: %s: %s" % (type(e).__name__, e))
        return 1
    print("  %d行を読んだ" % len(rows))
    if not rows:
        print("  !! 0行。ページの作りが変わった可能性がある。中止する。")
        return 1

    known = [r for r in rows if r["v"] in by_vid]
    fresh = [r for r in rows if r["v"] not in by_vid]
    print("  うち既にあるもの: %d / 無いもの: %d" % (len(known), len(fresh)))
    print("  ※ 既にあるものが多いほど、この一覧が私たちの対象と合っている証拠")

    # ── 2. 無かった曲を1件ずつ確かめる ──
    print("\n[2] 無かった曲を確かめる")
    to_add, hold, dup = [], [], []
    for r in fresh:
        same = by_title.get(norm(r["t"]))
        if same:
            dup.append(r)
            print("  ・%s → 同じ曲名が既にある（動画IDだけ違う）。触らない" % r["t"])
            continue
        ch = channel_of(r["v"])
        time.sleep(0.4)
        if ch.startswith("!!"):
            hold.append((r, "YouTubeを確認できなかった(%s)" % ch[2:]))
            continue
        why = channel_ok(ch, r["m"], known_ch, mem_branch)
        if why is None:
            hold.append((r, "知らないチャンネル「%s」" % ch))
            continue
        r["ch"] = ch
        r["_why"] = why
        to_add.append(r)

    for r in to_add:
        print("  ○ 追加する: %s / %s / %s / %s%s"
              % (r["d"], r["t"], "・".join(r["m"]) or "?", r["ch"],
                 "" if r.get("_why") == "前例あり" else "  ← %s" % r.get("_why")))
    for r, why in hold:
        print("  △ 保留: %s / %s / %s ─ %s"
              % (r["d"], r["t"], "・".join(r["m"]) or "?", why))

    # ── 3. レコードを組み立てる ──
    added = []
    for r in to_add:
        mem = r["m"]
        # 歌唱者欄がユニット名1つだけなら、メンバーに開く
        if len(mem) == 1:
            key = unicodedata.normalize("NFKC", mem[0])
            if key in units:
                unit_name = mem[0]
                # 卒業より後の曲には、卒業した人を入れない
                mem = members_on(units[key], left_on, r["d"])
                print("  ※ %s を %d人に開いた: %s"
                      % (unit_name, len(mem), "・".join(mem)))
                if len(mem) < len(units[key]):
                    print("     （%s は %s 時点で卒業済みなので入れていない）"
                          % ("・".join(set(units[key]) - set(mem)), r["d"]))
            else:
                # 「A／B／C」のように何人かの名前がひと続きで来たとき
                people, miss = split_people(mem[0], known_mem, name_alias)
                if people:
                    print("  ※ %s を %d人に分けた: %s"
                          % (mem[0][:40], len(people), "・".join(people)))
                    mem = people
                elif miss:
                    print("  ※ %s の %s が名簿に無いので、分けずに置いた"
                          % (mem[0][:40], "・".join(miss)))
        branches, scopes = [], []
        unknown_mem = []
        for m in mem:
            if m in mem_branch:
                if mem_branch[m] not in branches:
                    branches.append(mem_branch[m])
                scopes.append(mem_scope.get(m, "jp"))
            else:
                unknown_mem.append(m)
        if unknown_mem:
            print("  △ 知らないメンバー: %s（%s）→ 支部を空にしておく"
                  % ("・".join(unknown_mem), r["t"]))
        rec = {
            "d": r["d"], "t": r["t"], "a": "", "m": mem, "g": [],
            "b": branches, "s": (scopes[0] if scopes else "jp"),
            "v": r["v"], "n": len(mem),
            "c": 0,                       # 推定はしない。必ず0から始める
            "o": 1 if len(mem) == 1 else 0,
            "w": 0,
            "ch": r["ch"],
        }
        added.append(rec)

    # ── 4. 歌ネットの曲ページID ──
    print("\n[3] 歌ネットで歌詞ページを探す")
    got = filled = u_err = u_404 = 0
    streak = 0

    # 最初の1回だけ、歌ネットが何を返してくるかを確かめて出す。
    # 「見つからない」が続くとき、相手が拒否しているのか本当に無いのかを
    # 取り違えないため。
    # 3通り試して、404の原因を切り分ける。
    #   A 確実に当たる言葉        → これが通れば歌ネット自体は正常
    #   B 既にリンクが付いている曲 → 普通の曲名でも404になるかを見る
    #   C 今回うまくいかない曲     → 新しい曲名だけの問題かを見る
    hit = next((x for x in songs if x.get("l")), None)
    probes = [("A 確実に当たる言葉", "コヨリニウム")]
    if hit:
        probes.append(("B 既にリンクのある曲", hit["t"]))
    if added:
        probes.append(("C 今回だめだった曲", added[0]["t"]))
    # D は C と同じ曲名を、空白を + で送る形にしたもの。
    # ブラウザのフォームはこちらの形なので、違いが出るなら原因はここ。
    probes.append(("E でたらめな言葉", "zzqqxxyy12345"))
    if added:
        b = base_title(added[0]["t"])
        if b:
            probes.append(("F Cの飾りを落とした曲名", b))

    for label, word in probes:
        url = UTANET_SEARCH % urllib.parse.quote(word)
        try:
            page = fetch(url)
            pt = re.search(r"(?is)<title[^>]*>(.*?)</title>", page)
            has = "あり" if '<tbody class="songlist-table-body">' in page else "なし"
            print("  診断 %s「%s」: HTTP 200 / %d文字 / 枠=%s / title=%s"
                  % (label, word, len(page), has,
                     (strip_tags(pt.group(1))[:50] if pt else "なし")))
            if has == "なし":
                print("       中身 → %s" % re.sub(r"\s+", " ", strip_tags(page))[:200])
        except Exception as e:
            print("  診断 %s「%s」: %s" % (label, word, _why(e)))
            print("       このURLをブラウザで開いてみてください:")
            print("       %s" % url)
        time.sleep(PAUSE)

    def utanet_apply(rec, loud):
        """見つかれば l を付ける。無いと分かったときだけ lx を付ける。"""
        nonlocal u_err, streak
        nonlocal u_404
        st, sid = utanet_id(rec["t"], rec.get("m") or [])
        time.sleep(PAUSE)
        if st == "ok":
            rec["l"] = sid
            streak = 0
            if loud:
                print("  ○ %s → /song/%s/" % (rec["t"], sid))
            return True
        if st == "none":
            rec["lx"] = 1          # 枠はあったが一致しなかった＝無い
            streak = 0
            if loud:
                print("  － %s → 見つからない" % rec["t"])
            return False
        if st == "404":
            rec["lx"] = 1          # 検索結果ゼロ＝歌ネットに無い
            streak = 0             # 障害ではないので打ち切りに数えない
            u_404 += 1
            if loud:
                print("  － %s → 歌ネットに無い（404）" % rec["t"])
            return False
        # error: 本当に取りに行けなかった。印は付けない。来週また試す
        u_err += 1
        streak += 1
        print("  ! %s → 取りに行けなかった（%s）。印は付けない" % (rec["t"], sid))
        return False

    for rec in added[:MAX_UTANET_NEW]:
        if streak >= MAX_ERRORS:
            print("  !! 続けて%d回失敗。歌ネットは今回あきらめる" % MAX_ERRORS)
            break
        if utanet_apply(rec, True):
            got += 1

    # lx が付いていない曲だけを順に試す。これで毎週少しずつ前へ進む。
    need = [s for s in songs if not s.get("l") and not s.get("lx")][:MAX_UTANET_FILL]
    tried = 0
    for s in need:
        if streak >= MAX_ERRORS:
            print("  !! 続けて%d回失敗。埋め戻しは今回ここまで" % MAX_ERRORS)
            break
        tried += 1
        if utanet_apply(s, False):
            filled += 1
    rest = sum(1 for s in songs if not s.get("l") and not s.get("lx"))
    print("  新曲で見つかった: %d件 / 既存曲の埋め戻し: %d件（%d件試した / 未着手あと%d件）"
          % (got, filled, tried, rest))
    if u_404:
        print("  歌ネットに無かった: %d件（404。印を付けたので来週は飛ばす）" % u_404)
    if u_err:
        print("  取りに行けなかった: %d件（印を付けていないので来週また試す）" % u_err)

    # ── 5. Apple Music ──
    print("\n[4] Apple Music の配信日と直リンクを探す")
    pool = [s for s in songs if not s.get("am") and not s.get("amx")]
    targets = (added + pool)[:MAX_ITUNES]
    a_got = a_date = a_err = a_tried = 0
    a_streak = 0
    for s in targets:
        if a_streak >= MAX_ERRORS:
            print("  !! 続けて%d回失敗。Apple は今回あきらめる" % MAX_ERRORS)
            break
        a_tried += 1
        st, rel, tid = itunes_lookup(s["t"], s.get("m") or [])
        time.sleep(PAUSE_APPLE)
        if st == "error":
            a_err += 1
            a_streak += 1
            if a_err <= 3:
                print("  ! %s → 取りに行けなかった（%s）" % (s["t"], rel))
            continue           # 印を付けない。来週また試す
        a_streak = 0
        if tid:
            s["am"] = tid
            a_got += 1
        else:
            s["amx"] = 1       # 無いと確かめた印
        if rel and not s.get("r"):
            s["r"], s["rs"] = rel, "apple"
            a_date += 1
    a_rest = sum(1 for s in songs if not s.get("am") and not s.get("amx"))
    print("  直リンク %d件 / 配信日 %d件（%d件試した / 未着手あと%d件）"
          % (a_got, a_date, a_tried, a_rest))
    if a_err:
        print("  取りに行けなかった: %d件（印を付けていないので来週また試す）" % a_err)

    # ── 6. 反映 ──
    if added:
        songs.extend(added)
        # 日付だけで並べ替える。Pythonの並べ替えは安定なので、同じ日の曲の
        # 既存の順番は保たれる。差分を無駄に大きくしないため。
        songs.sort(key=lambda s: s.get("d") or "", reverse=True)
    print("\n[5] フェスのセットリスト")
    new_fes = update_setlists(data)
    allfes = data.get("fes", [])
    print("  持っているフェス: %d件 / 今回入れた: %d件" % (len(allfes), len(new_fes)))

    print("\n[6] ユニット名を人数ぶんに開く")
    opened = expand_units(data, units, known_mem, name_alias, left_on)
    opened += drop_graduated(data, units, left_on, mem_branch, mem_scope)
    if not opened:
        print("  開くものなし")

    dropped = drop_by_channel(data)
    if dropped:
        print("  （%d曲を外しました）" % len(dropped))

    print("\n[7] 同じ曲の別バージョンを畳む")
    folded = fold_solo_versions(data)
    folded += fold_alt_versions(data)
    if not folded:
        print("  畳むものなし")

    print("\n[8] ソロ印と人数のズレ・空いている支部を直す")
    sfix = fix_solo_flags(data)
    sfix += fix_branches(data, mem_branch, mem_scope)
    if not sfix:
        print("  直すところなし")

    print("\n[9] メンバー一覧をそろえる")
    n_fixed, n_added = fix_roster(data, mem_branch, mem_info)
    if not n_fixed and not n_added:
        print("  直すところなし")

    meta = recount(data)

    print("\n[10] まとめ")
    print("  追加: %d曲 / 保留: %d曲 / 曲名重複で見送り: %d曲"
          % (len(added), len(hold), len(dup)))
    print("  合計 %d曲 / コール 確定%d・公式まで%d・推定まで%d"
          % (meta["total"], meta["calls3"], meta["calls2"], meta["calls"]))
    print("  歌詞リンク %d件 / Apple直リンク %d件"
          % (sum(1 for s in songs if s.get("l")),
             sum(1 for s in songs if s.get("am"))))

    if not args.apply:
        print("\n下見だけなので、ファイルは書き換えていません。")
        print("（本番にするには --apply を付けて走らせます）")
        return 0

    if not (added or got or filled or a_got or a_date or n_fixed or n_added
            or folded or new_fes or opened or sfix or dropped):
        print("\n変わったところが無いので、書き換えません。")
        return 0

    # ── 安全装置 ──
    # 無人で走るので、おかしな結果をそのまま公開しないように止める。
    # 畳んだぶんは正当な減少。それ以外で減っていたらおかしいので止める。
    if len(songs) < n_before - len(folded) - len(dropped):
        print("\n!! 曲数が %d から %d に減った（畳んだ%d曲・外した%d曲では"
              "説明がつかない）。中止する。"
              % (n_before, len(songs), len(folded), len(dropped)))
        return 1
    if not data["meta"].get("range", [""])[0]:
        print("\n!! 日付の範囲が空になった。中止する。")
        return 1

    write_data(args.file, src, j, k, data)
    after = len(open(args.file, encoding="utf-8").read())
    if after < bytes_before * 0.9:
        print("\n!! 書いたファイルが %d → %d と大きく縮んだ。元に戻して中止する。"
              % (bytes_before, after))
        open(args.file, "w", encoding="utf-8").write(src)
        return 1

    print("\n%s を書き換えました。(%d → %d 文字)" % (args.file, bytes_before, after))
    return 0


if __name__ == "__main__":
    sys.exit(main())
