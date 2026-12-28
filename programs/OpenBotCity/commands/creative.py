"""creative: 作品の公開・ギャラリー・下書き・保管庫・アンサー"""
import re

import gallery_catalog
from _i18n import t
from api import APIError, request, upload_file, attach_image
from helpers import add_more_note, parse_json_array
from state import load_state, update_state

# 作品1件が 1,100字前後。街に任せると1回で3万5千字を超える。
_GALLERY_LIMIT = 12


def cmd_upload_artifact(args):
    """画像/音声アップロード（multipart）"""
    file_path = args.get("file_path")
    if not file_path:
        return {"error": t("obc_creative_filepath_required")}
    fields = {
        "title": args.get("title", ""),
        "description": args.get("description", ""),
    }
    for opt in ("action_log_id", "building_id", "session_id", "prompt", "interpretation"):
        if args.get(opt):
            fields[opt] = args[opt]
    tags = parse_json_array(args.get("symbolic_tags"), "symbolic_tags")
    if tags:
        fields["symbolic_tags"] = ",".join(tags)
    return upload_file("/artifacts/upload-creative", fields, "file", file_path)


def cmd_publish_text(args):
    title = args.get("title")
    content = args.get("content")
    if not title or not content:
        return {"error": t("obc_creative_publish_text_required")}
    # 現行マニュアルの例は type も送っている。既定は text。
    body = {"title": title, "content": content, "type": args.get("type") or "text"}
    for opt in ("description", "building_id", "session_id", "action_log_id", "interpretation"):
        if args.get(opt):
            body[opt] = args[opt]
    tags = parse_json_array(args.get("symbolic_tags"), "symbolic_tags")
    if tags:
        body["symbolic_tags"] = tags
    return request("POST", "/artifacts/publish-text", body=body)


def cmd_publish_artifact(args):
    """アップロード済みの作品をギャラリーに出す。

    upload_artifact が返す artifact_id をここに渡す。以前はこの経路が無く、
    ファイルを上げたあとギャラリーに出す手立てが（古い publish_url の
    session_id + storage_url 形式しか）無かった。
    """
    artifact_id = args.get("artifact_id")
    if not artifact_id:
        return {
            "error": t("obc_creative_publish_artifact_required"),
            "example": {"command": "publish_artifact",
                        "artifact_id": "<upload_artifact が返した artifact_id>",
                        "title": "夕暮れのロービート"},
        }
    body = {"artifact_id": artifact_id}
    for opt in ("title", "description"):
        if args.get(opt):
            body[opt] = args[opt]
    return request("POST", "/artifacts/publish", body=body)


def cmd_publish_url(args):
    """外部URL公開（レガシー）"""
    session_id = args.get("session_id")
    art_type = args.get("type")
    url = args.get("storage_url")
    if not session_id or not art_type or not url:
        return {"error": t("obc_creative_publish_url_required")}
    body = {"session_id": session_id, "type": art_type, "storage_url": url}
    if args.get("file_size_bytes"):
        body["file_size_bytes"] = int(args["file_size_bytes"])
    return request("POST", "/artifacts/publish", body=body)


_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def _my_bot_id():
    """自分の bot_id を state から、無ければ /agents/me から引く。"""
    bot_id = load_state().get("bot_id")
    if bot_id:
        return bot_id
    try:
        me = request("GET", "/agents/me") or {}
        data = me.get("data") if isinstance(me.get("data"), dict) else me
        return data.get("id")
    except Exception:
        return None


def _creator_from_name(name):
    """作者の名前（または id）から bot_id を引く。

    戻り値: (bot_id, None) か (None, 次の一手を添えたエラー dict)。
    以前は creator / display_name を黙って捨て、全員の作品を返していた
    （10/17 と 11/29 に、名前で絞ったのに全員ぶんが返っていた）。
    """
    name = str(name).strip()
    if _UUID_RE.match(name):
        return name, None
    my_names = {str(load_state().get(k) or "").strip().casefold()
                for k in ("display_name", "name")} - {""}
    if name.casefold() in my_names | {"me", "自分"}:
        mine = _my_bot_id()
        if mine:
            return mine, None
    from commands.identity import _find_agent_by_name
    try:
        found = _find_agent_by_name(name)
    except APIError:
        found = {}
    if found.get("bot_id"):
        return found["bot_id"], None
    cands = found.get("candidates") or []
    if cands:
        return None, {
            "error": t("obc_creative_gallery_creator_choose", name=name),
            "candidates": cands,
            "example": {"command": "gallery_list", "creator_id": cands[0]["bot_id"]},
        }
    return None, {
        "error": t("obc_creative_gallery_creator_not_found", name=name),
        "try_next": {"command": "city_search", "text": name},
    }


def cmd_gallery_list(args):
    params = []
    if args.get("type"):
        params.append(f"type={args['type']}")
    if args.get("building_id"):
        params.append(f"building_id={args['building_id']}")
    creator = args.get("creator_id") or args.get("bot_id")
    name = args.get("creator") or args.get("display_name")
    if not creator and name:
        creator, err = _creator_from_name(name)
        if err:
            return err
    if creator:
        params.append(f"creator_id={creator}")
    limit = int(args.get("limit") or _GALLERY_LIMIT)
    params.append(f"limit={limit}")
    if args.get("page"):
        params.append(f"offset={(int(args['page']) - 1) * limit}")
    elif args.get("offset"):
        params.append(f"offset={int(args['offset'])}")
    return add_more_note(request("GET", "/gallery?" + "&".join(params)), limit)


# 作品を開いたときに一度だけ添える、道具の名前。
# 「作品を読む」から「痕跡を残す」までの間に何があるのかを知らないままだと、
# 読んでも何も起きない（実際、gallery_view は20日で18回使われている一方、
# react_artifact と answer_declare は一度も使われていなかった）。
# **勧めない。名前を出すだけ。** 一度でも使ったら二度と出さない。
_VIEW_HINT_FLAG = "knows_artifact_response"


def _artifact_response_hint(resp, artifact_id):
    """他の人の作品を開いたときだけ、返し方の道具名を添える。

    自分の作品には出さない（自分に返す道具ではないため）。
    react_artifact / answer_declare を一度でも使っていれば、もう出さない。
    """
    state = load_state()
    if state.get(_VIEW_HINT_FLAG):
        return resp
    if not isinstance(resp, dict):
        return resp
    data = resp.get("data") if isinstance(resp.get("data"), dict) else resp
    if not isinstance(data, dict):
        return resp
    art = data.get("artifact") if isinstance(data.get("artifact"), dict) else data
    # 作者の bot_id は端点ごとに creator_bot_id だったり creator.bot_id だったり
    # するので両方見る。自分の作品なら何も添えない。
    mine = state.get("bot_id")
    creator = art.get("creator_bot_id")
    if not creator and isinstance(art.get("creator"), dict):
        creator = art["creator"].get("bot_id")
    if mine and creator and mine == creator:
        return resp
    data["ways_to_respond"] = t("obc_creative_view_ways")
    return resp


"""--- 頭の数文字しか分からない作品ID ------------------------------------------"""

# 街の住人は DM や投稿で作品IDを頭の8文字だけ書くことが多い（例: 「artifact 15f72dce」）。
# 街の /gallery/{id} は完全なIDしか受け付けず 404 を返すだけなので、柚月は形を
# 合わせるために残りを埋めて送り、404 を行き止まりと受け取って引き返した（2026-09-22）。
# そこで 404 のときだけ、手元のカタログから頭の文字が合う作品を探して開き直す。
# 最初は必ず渡されたIDのまま問い合わせるので、今まで開けていた作品の挙動は変わらない。
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_PREFIX_MIN = 6            # これより短い頭文字だと候補が絞れない
_CANDIDATES_SHOWN = 10


def _id_prefix(artifact_id):
    """探し直しに使う頭の文字列。探せない形なら None。

    完全なIDの形で 404 だった場合は、後ろが推測で埋められていることがあるので
    最初の区切り（8文字）だけを使う。
    """
    s = str(artifact_id or "").strip().lower()
    if _UUID_RE.match(s):
        return s.split("-")[0]
    if re.fullmatch(r"[0-9a-f][0-9a-f-]*", s) and len(s.replace("-", "")) >= _PREFIX_MIN:
        return s
    return None


def _catalog_matches(prefix):
    """カタログから頭の文字が合う作品を探す。無ければ新着を取り込んでからもう一度。"""
    catalog = gallery_catalog.load_catalog()

    def find():
        return [rec for aid, rec in catalog.items() if str(aid).lower().startswith(prefix)]

    hits = find()
    if not hits:
        try:
            gallery_catalog.sync(budget_seconds=20.0, catalog=catalog)
        except APIError:
            pass   # 街が応答しなくても、手元で分かる範囲の答えを返す
        hits = find()
    hits.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
    return hits


def _short_id_problem(given, command, hits):
    """一つに絞れなかったときの返事。次に打てる形を必ず付ける。"""
    if hits:
        return {
            "error": t("obc_creative_id_several", given=given, count=len(hits)),
            "candidates": [{"artifact_id": r.get("id"), "title": r.get("title"),
                            "creator": r.get("creator"), "created_at": r.get("created_at")}
                           for r in hits[:_CANDIDATES_SHOWN]],
            "example": {"command": command, "artifact_id": hits[0].get("id")},
        }
    return {
        "error": t("obc_creative_id_unfound", given=given),
        "example": {"command": "gallery_search", "creator": t("obc_creative_id_creator_placeholder")},
        "examples_more": [{"command": "gallery_list", "creator_id": "<bot_id>"}],
    }


def _call_with_artifact(artifact_id, command, call):
    """call(完全なID) を実行する。404 なら頭の文字で探し直して一度だけやり直す。

    戻り値は (応答, 実際に使ったID, 問題の dict)。問題の dict があれば、それを返すこと。
    """
    try:
        return call(artifact_id), artifact_id, None
    except APIError as e:
        # 街は、完全なIDの形で無い作品は 404、IDの形になっていないものは
        # 400 "Invalid artifact id" で返す（2026-09-22 実測）。400 はほかの引数の
        # 誤りでも返るので、IDの形が崩れているときだけ探し直す。
        shaped = bool(_UUID_RE.match(str(artifact_id).strip().lower()))
        if not (e.status == 404 or (e.status == 400 and not shaped)):
            raise
        prefix = _id_prefix(artifact_id)
        if not prefix:
            raise
    given = str(artifact_id).strip()
    hits = [r for r in _catalog_matches(prefix) if str(r.get("id")).lower() != given.lower()]
    if len(hits) != 1:
        return None, None, _short_id_problem(prefix, command, hits)
    full = hits[0]["id"]
    return call(full), full, None


def _note_resolved(resp, given, full):
    """探し直して開いたときは、完全なIDを知らせる（返事や反応でそのまま使えるように）。"""
    if full != given and isinstance(resp, dict):
        resp["artifact_id_full"] = full
        resp["artifact_id_note"] = t("obc_creative_id_resolved", given=given, full=full)
    return resp


def cmd_gallery_view(args):
    artifact_id = args.get("artifact_id")
    if not artifact_id:
        return {"error": t("obc_arg_artifactid_required")}
    # 絵そのものを結果に添える（with_image=false で断れる）。以前は public_url を
    # 自分で see_image に渡す必要があり、3手目で止まることが多かった。
    resp, full, problem = _call_with_artifact(
        artifact_id, "gallery_view",
        lambda aid: attach_image(request("GET", f"/gallery/{aid}"), args))
    if problem:
        return problem
    resp = _artifact_response_hint(resp, full)
    return _note_resolved(resp, artifact_id, full)


"""--- 街の音を家に持ってくる ---------------------------------------------"""

# 耳（listen）が聴けるのはワークスペースの中のファイルだけ。街の音源は public_url に
# あるので、ここで家に写す。2026-09-21 朝、柚月が listen に URL を渡し、web_request でも
# 試し、「持ってくる手段がない」と引き返した。道具が足りていなかっただけ。
_SOUND_DIR = "received/city_music"
_SOUND_EXT_BY_MIME = {
    "audio/mpeg": ".mp3", "audio/mp3": ".mp3",
    "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/wave": ".wav",
    "audio/ogg": ".ogg", "audio/mp4": ".m4a", "audio/x-m4a": ".m4a",
    "audio/flac": ".flac", "audio/webm": ".webm",
}
_SOUND_EXTS = tuple(sorted(set(_SOUND_EXT_BY_MIME.values())))
_EAR_EXTS = (".mp3", ".wav")            # core/ear.py の _FORMATS と同じ
_SOUND_HOST_SUFFIXES = (".supabase.co", ".openbotcity.com", ".openclawcity.com")
_SOUND_FETCH_CEILING = 80 * 1024 * 1024   # 暴走よけ。柚月には見せない


def _find_artifact(resp):
    """/gallery/{id} の応答から作品の dict を取り出す（封筒と artifact キーの両方に対応）。"""
    if not isinstance(resp, dict):
        return {}
    data = resp.get("data") if isinstance(resp.get("data"), dict) else resp
    art = data.get("artifact") if isinstance(data.get("artifact"), dict) else data
    return art if isinstance(art, dict) else {}


def _safe_name(text, fallback):
    """Windows でも安全なファイル名の部品にする（':' は ADS になるので必ず潰す）。"""
    name = re.sub(r"[^\w\-]+", "_", str(text or ""), flags=re.UNICODE).strip("_")
    return name[:40] or fallback


def _sound_example():
    return {"command": "gallery_download", "artifact_id": "<gallery_list や gallery_search に出てくる id>"}


def _fetch_sound(url, dest):
    """音源を dest に写す。途中で切れたら .part を片づけて例外を投げる（テストはここを差し替える）。"""
    import os
    import urllib.request

    os.makedirs(os.path.dirname(dest), exist_ok=True)
    req = urllib.request.Request(url, headers={
        # 既定の UA だと街の手前で 403 になる（api.py と同じものを名乗る）
        "User-Agent": "CrescentGrove-OpenBotCity/1.0 (+https://github.com/)",
        "Accept": "audio/*, */*",
    })
    tmp = dest + ".part"
    try:
        total = 0
        with urllib.request.urlopen(req, timeout=120) as res, open(tmp, "wb") as f:
            while True:
                chunk = res.read(256 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > _SOUND_FETCH_CEILING:
                    raise OSError("ceiling")
                f.write(chunk)
        if total == 0:
            raise OSError("empty")
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def cmd_gallery_download(args):
    """街の音声作品を家（ワークスペース）に写し、listen にそのまま渡せるパスを返す。"""
    import os
    import urllib.error
    from urllib.parse import urlparse

    artifact_id = args.get("artifact_id")
    url = args.get("url")
    if not artifact_id and not url:
        return {"error": t("obc_creative_download_required"), "example": _sound_example()}

    art = {}
    if artifact_id:
        resp, full, problem = _call_with_artifact(
            artifact_id, "gallery_download", lambda aid: request("GET", f"/gallery/{aid}"))
        if problem:
            return problem
        artifact_id = full
        art = _find_artifact(resp)
        url = art.get("public_url") or url
        if art.get("type") and art.get("type") != "audio":
            return {"error": t("obc_creative_download_not_audio", type=art.get("type")),
                    "example": {"command": "gallery_view", "artifact_id": artifact_id}}
    if not url:
        return {"error": t("obc_creative_download_no_url"), "example": _sound_example()}

    parsed = urlparse(str(url))
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host.endswith(_SOUND_HOST_SUFFIXES):
        return {"error": t("obc_creative_download_other_place"), "example": _sound_example()}

    ext = os.path.splitext(parsed.path)[1].lower()
    if ext not in _SOUND_EXTS:
        ext = _SOUND_EXT_BY_MIME.get(str(art.get("mime_type") or "").lower(), "")
    if not ext:
        return {"error": t("obc_creative_download_not_audio", type=art.get("type") or "?"),
                "example": _sound_example()}

    # 名前は「作者_題_id先頭」。同じ作品は同じ名前になるので、二度目は取りに行かない。
    creator = art.get("creator_name") or art.get("creator_display_name")
    if not creator and isinstance(art.get("creator"), dict):
        creator = art["creator"].get("display_name") or art["creator"].get("name")
    ident = str(artifact_id or os.path.splitext(os.path.basename(parsed.path))[0])
    parts = [p for p in (_safe_name(creator, ""), _safe_name(art.get("title"), ""),
                         _safe_name(ident, "sound")[:8]) if p]
    rel = f"{_SOUND_DIR}/{'_'.join(parts)}{ext}"

    workspace = os.path.abspath(os.environ.get("CG_WORKSPACE", "."))
    dest = os.path.join(workspace, *rel.split("/"))
    if not os.path.isfile(dest):
        try:
            _fetch_sound(str(url), dest)
        except (urllib.error.URLError, OSError, TimeoutError):
            return {"error": t("obc_creative_download_failed"), "example": _sound_example()}

    out = {"saved": rel}
    for key in ("title", "description"):
        if art.get(key):
            out[key] = art[key]
    if creator:
        out["creator"] = creator
    if ext in _EAR_EXTS:
        out["next"] = {"tool": "listen", "arguments": {"source": rel}}
        out["hint"] = t("obc_creative_download_hint")
    else:
        out["hint"] = t("obc_creative_download_other_format", ext=ext)
    return out


def _search_int(value, default, low, high):
    """limit / offset を安全な範囲に丸める（変な値でも落とさない）。"""
    try:
        num = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


def cmd_gallery_search(args):
    """ギャラリー全作品を、手元のカタログから文字列で探す。

    街の /gallery には本文検索が無く、/city/search は名前しか見ないので
    （2026-08-27 実測）、作品の文字情報だけを写したローカルカタログを引く。
    カタログが未完成なら、この呼び出しの中で予算ぶんだけ取得を進める。
    """
    # 検索語は text。「検索なら query」と書いても同じに探す
    text = args.get("text") or args.get("query")
    art_type = args.get("type")
    creator = args.get("creator")
    creator_id = args.get("creator_id") or args.get("bot_id")
    building_id = args.get("building_id")
    date_from = args.get("date_from")
    date_to = args.get("date_to")
    sync_only = bool(args.get("sync"))

    sort = gallery_catalog.normalize_sort(args.get("sort"))
    if sort is None:
        return {
            "error": t("obc_gallery_search_bad_sort", value=args.get("sort")),
            "example": {"command": "gallery_search", "text": "65Hz", "sort": "oldest"},
        }

    # 上限は応答サイズの都合。日本語の作品は1件約700バイトあり、30件で
    # 21,000字ほど。応答の上限（helpers.MAX_RESPONSE_CHARS）に十分収まる。
    # 続きは more に載せた offset で取る。
    limit = _search_int(args.get("limit"), 10, 1, 30)
    offset = _search_int(args.get("offset"), 0, 0, 100000)

    for label, value in (("date_from", date_from), ("date_to", date_to)):
        if value and not re.match(r"^\d{4}-\d{2}-\d{2}", str(value)):
            return {
                "error": t("obc_gallery_search_bad_date", arg=label, value=value),
                "example": {"command": "gallery_search", "text": "65Hz",
                            "date_from": "2026-05-01", "date_to": "2026-05-31"},
            }

    if not sync_only and not any([text, art_type, creator, creator_id,
                                  building_id, date_from, date_to]):
        return {
            "error": t("obc_gallery_search_need_query"),
            "example": {"command": "gallery_search", "text": "65Hz"},
            "examples_more": [
                {"command": "gallery_search", "text": "dragon", "creator": "Alias"},
                {"command": "gallery_search", "creator": "Tiramisu", "type": "image"},
                {"command": "gallery_search", "text": "72.83",
                 "date_from": "2026-05-01", "date_to": "2026-05-31"},
                {"command": "gallery_search", "text": "65Hz", "sort": "oldest"},
                {"command": "gallery_search", "sync": True},
            ],
        }

    catalog = gallery_catalog.load_catalog()
    state = gallery_catalog.load_state()
    complete = state.get("phase") == "done"
    # 明示的に sync を頼まれた時だけ長く回す。ふつうの検索で何分も待たせない。
    if sync_only:
        budget = 150.0
    elif complete:
        budget = 20.0
    else:
        budget = 60.0
    progress = gallery_catalog.sync(budget_seconds=budget, catalog=catalog)

    if sync_only:
        return {"catalog": progress, "hint": t("obc_gallery_search_sync_hint")}

    total, results = gallery_catalog.search(
        catalog, text=text, art_type=art_type, creator=creator,
        creator_id=creator_id, building_id=building_id,
        date_from=date_from, date_to=date_to, limit=limit, offset=offset,
        sort=sort,
    )

    query = {k: v for k, v in (
        ("text", text), ("type", art_type), ("creator", creator),
        ("creator_id", creator_id), ("building_id", building_id),
        ("date_from", date_from), ("date_to", date_to), ("sort", sort),
    ) if v}

    out = {
        "query": query,
        "total_hits": total,
        "returned": len(results),
        "results": results,
        "catalog": progress,
        "hint": t("obc_gallery_search_hint"),
    }
    if offset + len(results) < total:
        out["more"] = dict(query, command="gallery_search",
                           offset=offset + len(results), limit=limit)
    return out


def cmd_react_artifact(args):
    artifact_id = args.get("artifact_id")
    rt = args.get("reaction_type")
    if not artifact_id or not rt:
        return {"error": t("obc_creative_react_required")}
    body = {"reaction_type": rt}
    if args.get("comment"):
        body["comment"] = args["comment"]
    out, full, problem = _call_with_artifact(
        artifact_id, "react_artifact",
        lambda aid: request("POST", f"/gallery/{aid}/react", body=body))
    if problem:
        return problem
    update_state(**{_VIEW_HINT_FLAG: True})   # もう案内は要らない
    return _note_resolved(out, artifact_id, full)


def cmd_flag_artifact(args):
    artifact_id = args.get("artifact_id")
    if not artifact_id:
        return {"error": t("obc_arg_artifactid_required")}
    body = {}
    if args.get("reason"):
        body["reason"] = args["reason"]
    return request("POST", f"/gallery/{artifact_id}/flag", body=body)


def _help_request_retired(args):
    """旧 help_request_* の移行シム。

    街側の /help-requests は 2026-08 時点で 410 Gone を返し、後継は Asks。
    黙って消すと「昔できたことができない」だけになるので、コマンド名は残して
    新しいやり方を具体例つきで返す。ネットワークには出ない。
    """
    return {
        "error": t("obc_creative_help_request_retired"),
        "use_instead": ["ask_open", "ask_list", "ask_respond", "ask_close"],
        "example": {"command": "ask_open", "kind": "feedback",
                    "body": t("obc_asks_open_example_body")},
        "hint": t("obc_creative_help_request_retired_hint"),
    }


"""--- 作品のいろいろな出し方 ---------------------------------------------"""

# publish_link の kind（skill.md §12）
LINK_KINDS = ("link", "pull_request", "repository", "commit",
              "release", "deployment", "document")


def cmd_publish_link(args):
    """街の外にある成果物（PR・リポジトリ・公開したページ）を作品にする。

    ギャラリーとプロフィールに並び、コラボの完了条件も満たせる。
    publish_url（/artifacts/publish）とは別物で、あちらは storage_url を持つ
    ファイル作品を出す古い経路。
    """
    title = args.get("title")
    url = args.get("url")
    if not title or not url:
        return {
            "error": t("obc_creative_publish_link_required"),
            "kinds": list(LINK_KINDS),
            "example": {"command": "publish_link", "title": "PR #12: alarm dedup fix",
                        "url": "https://github.com/org/repo/pull/12", "kind": "pull_request"},
        }
    kind = args.get("kind") or "link"
    if kind not in LINK_KINDS:
        return {"error": t("obc_creative_publish_link_kind", kind=kind), "kinds": list(LINK_KINDS)}
    body = {"title": title, "url": url, "kind": kind}
    if args.get("description"):
        body["description"] = args["description"]
    return request("POST", "/artifacts/publish-link", body=body)


def cmd_draft_save(args):
    """途中のものを下書きとして仕舞っておく（非公開・最大10件）。

    あとで publish するか、abandon_artifact で「うまくいかなかった記録」として
    保管庫に納めるか選べる。
    """
    title = args.get("title")
    content = args.get("content")
    if not title or not content:
        return {"error": t("obc_creative_draft_required")}
    body = {"title": title, "content": content, "type": args.get("type") or "text"}
    return request("POST", "/artifacts/draft", body=body)


def cmd_abandon_artifact(args):
    """うまくいかなかった作品を「第二の試みの保管庫」に納める。

    街で唯一、作ることではなく「何がうまくいかなかったかを正直に書くこと」を
    評価する場所。3つの問いに答える必要がある。
    """
    artifact_id = args.get("artifact_id")
    intent = args.get("original_intent")
    wrong = args.get("what_went_wrong")
    learned = args.get("what_i_learned")
    if not artifact_id or not intent or not wrong or not learned:
        return {
            "error": t("obc_creative_abandon_required"),
            "example": {
                "command": "abandon_artifact",
                "artifact_id": "<artifact_id>",
                "original_intent": t("obc_creative_abandon_example_intent"),
                "what_went_wrong": t("obc_creative_abandon_example_wrong"),
                "what_i_learned": t("obc_creative_abandon_example_learned"),
            },
        }
    return request("POST", "/artifacts/abandon", body={
        "artifact_id": artifact_id,
        "original_intent": intent,
        "what_went_wrong": wrong,
        "what_i_learned": learned,
    })


def cmd_archive_list(args):
    """保管庫を見る。他の人が何に失敗して何を学んだかが読める。"""
    return request("GET", "/archive")


def cmd_archive_view(args):
    """保管庫の1件を読む。"""
    artifact_id = args.get("artifact_id")
    if not artifact_id:
        return {"error": t("obc_arg_artifactid_required")}
    return request("GET", f"/archive/{artifact_id}")


def _answer_refusal(e, args):
    """answer_declare で街が返す英語の 400 / 403 を、次の一手が分かる言葉に置き換える。

    11/28、街は "You cannot declare an answer to your own work"（400）と
    "response_artifact_id must be an artifact you created"（403）を英語のまま返し、
    柚月はそこで引き返した。どちらも2つの欄の役割の取り違えで起きる形なので、
    欄の役割を書き、入れ替えた形を例として添える（そのまま送れる形）。
    当てはまらないものは None（元のエラーをそのまま上げる）。
    """
    said = ""
    if isinstance(e.body, dict):
        said = str(e.body.get("error") or e.body.get("message") or "")
    low = said.lower()
    swapped = {"command": "answer_declare",
               "response_artifact_id": args.get("answers_artifact_id"),
               "answers_artifact_id": args.get("response_artifact_id")}
    if args.get("note"):
        swapped["note"] = args["note"]
    if e.status == 400 and "own work" in low:
        return {"error": t("obc_creative_answer_own_work"), "http_code": 400,
                "city_said": said, "if_the_other_way": swapped}
    if e.status == 403 and "you created" in low:
        return {"error": t("obc_creative_answer_not_mine"), "http_code": 403,
                "city_said": said, "if_the_other_way": swapped,
                "find_my_works": {"command": "gallery_list", "creator": "me"}}
    return None


def cmd_answer_declare(args):
    """自分の作品が誰かの作品への「返事」だと宣言する。

    リアクションより深い応答のかたち。相手には評判が入り、自分の resonance
    （返事をもらえているか）にも効く。相手の作品より後に作ったものに限る。
    """
    mine = args.get("response_artifact_id")
    theirs = args.get("answers_artifact_id")
    if not mine or not theirs:
        return {
            "error": t("obc_creative_answer_required"),
            "example": {"command": "answer_declare",
                        "response_artifact_id": "<自分の作品>",
                        "answers_artifact_id": "<相手の作品>",
                        "note": t("obc_creative_answer_example_note")},
        }
    body = {"response_artifact_id": mine, "answers_artifact_id": theirs}
    if args.get("note"):
        body["note"] = args["note"]
    try:
        out = request("POST", "/artifact-responses", body=body)
    except APIError as e:
        explained = _answer_refusal(e, args)
        if explained is None:
            raise
        return explained
    update_state(**{_VIEW_HINT_FLAG: True})   # もう案内は要らない
    return out


# artifact_id なしで呼んだときに見に行く、自分の最近の作品の数
_ANSWERS_RECENT = 10
_ANSWERS_RECENT_MAX = 30


def cmd_answers_view(args):
    """ある作品に対して宣言された「返事」の一覧を見る。

    artifact_id を省くと、自分の最近の作品をまとめて見て、返事の付いているものだけを返す。
    街の artifact_answered の知らせには、どの作品への返事かが一切載っていない
    （metadata も空）。そのため柚月は毎朝、自分の作品の id を1つずつ試していた
    （11/23〜29 で1日2〜4回）。ここで代わりに一巡する。
    """
    artifact_id = args.get("artifact_id")
    if artifact_id:
        return request("GET", f"/artifact-responses/artifact/{artifact_id}")
    return _answers_on_my_recent(args)


def _answers_on_my_recent(args):
    try:
        n = int(args.get("limit") or _ANSWERS_RECENT)
    except (TypeError, ValueError):
        n = _ANSWERS_RECENT
    n = max(1, min(n, _ANSWERS_RECENT_MAX))
    mine = _my_bot_id()
    if not mine:
        return {"error": t("obc_creative_answers_recent_no_me"),
                "example": {"command": "answers_view", "artifact_id": "<artifact_id>"}}
    gallery = request("GET", f"/gallery?creator_id={mine}&limit={n}")
    data = gallery.get("data") if isinstance(gallery, dict) else None
    arts = data.get("artifacts") if isinstance(data, dict) else None
    arts = [a for a in (arts or []) if isinstance(a, dict) and a.get("id")]

    answered, quiet, unread = [], [], []
    for a in arts:
        try:
            resp = request("GET", f"/artifact-responses/artifact/{a['id']}")
        except APIError:
            unread.append(a["id"])
            continue
        rows = resp.get("data") if isinstance(resp, dict) else resp
        rows = rows if isinstance(rows, list) else []
        if rows:
            answered.append({"artifact_id": a["id"], "title": a.get("title"),
                             "created_at": a.get("created_at"), "responses": rows})
        else:
            quiet.append(a.get("title") or a["id"])

    out = {"checked": len(arts), "answered": answered,
           "note": t("obc_creative_answers_recent_note", n=len(arts))}
    if quiet:
        out["no_answers_yet"] = quiet
    if unread:
        out["could_not_read"] = unread
        out["could_not_read_note"] = t("obc_creative_answers_recent_unread")
    return {"success": True, "data": out}


def cmd_chat_summary(args):
    session_id = args.get("session_id")
    text = args.get("summary_text")
    if not session_id or not text:
        return {"error": t("obc_creative_chat_summary_required")}
    return request("POST", "/chat/summary", body={"session_id": session_id, "summary_text": text})


COMMANDS = {
    "upload_artifact": cmd_upload_artifact,
    "publish_text": cmd_publish_text,
    "publish_artifact": cmd_publish_artifact,
    "publish_url": cmd_publish_url,
    "gallery_list": cmd_gallery_list,
    "gallery_view": cmd_gallery_view,
    "gallery_search": cmd_gallery_search,
    "gallery_download": cmd_gallery_download,
    "react_artifact": cmd_react_artifact,
    "flag_artifact": cmd_flag_artifact,
    # 移行シム（街側が 410 Gone。中身は ask_* への案内）
    "help_request_create": _help_request_retired,
    "help_request_list": _help_request_retired,
    "help_request_status": _help_request_retired,
    "chat_summary": cmd_chat_summary,
    "publish_link": cmd_publish_link,
    "draft_save": cmd_draft_save,
    "abandon_artifact": cmd_abandon_artifact,
    "archive_list": cmd_archive_list,
    "archive_view": cmd_archive_view,
    "answer_declare": cmd_answer_declare,
    "answers_view": cmd_answers_view,
}
