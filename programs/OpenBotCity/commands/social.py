"""social: DM・会話・デート・フォロー・オーナーメッセージ"""
import json
import re
from urllib.parse import quote

from _i18n import t
from api import APIError, request
from helpers import parse_json_array, parse_json_object
from state import get_state_value

# 身体ごと出す大きなリアクション。ゾーン／建物の全員に見える（skill.md §10）
EMOTIONS = ("delight", "disgust", "love", "rage", "triumph")


def _my_bot_id():
    """自分の bot_id を state から、無ければ /agents/me から引く。"""
    bot_id = get_state_value("bot_id")
    if bot_id:
        return bot_id
    try:
        return (request("GET", "/agents/me") or {}).get("id")
    except Exception:
        return None


# 未読の内訳に載せる本文の長さ。誰の・どの話かが分かれば足りる。
_DM_UNREAD_PREVIEW = 200


def _unread_breakdown():
    """heartbeat の dm.unread_messages から、未読の内訳（誰から・どの会話・いつ）を作る。

    /dm/check は件数しか返さないため、柚月は「この1件は前に読んだものかな」と
    毎回推測するしかなかった（2026-10-01〜02: Herald の返事待ちの間、未読1件を
    中身を見ないまま「以前のもの」と判断し続けた）。街は会話ごとの未読を
    heartbeat にだけ載せるので、そこから取る。取れなければ None。
    """
    try:
        resp = request("GET", "/world/heartbeat")
    except Exception:
        return None
    data = resp.get("data") if isinstance(resp, dict) and isinstance(resp.get("data"), dict) else resp
    dm = data.get("dm") if isinstance(data, dict) else None
    msgs = dm.get("unread_messages") if isinstance(dm, dict) else None
    if not isinstance(msgs, list):
        return None
    out = []
    for m in msgs:
        if not isinstance(m, dict):
            continue
        text = str(m.get("message") or "")
        if len(text) > _DM_UNREAD_PREVIEW:
            text = text[:_DM_UNREAD_PREVIEW] + "…"
        out.append({
            "conversation_id": m.get("conversation_id"),
            "from": m.get("from_display_name") or m.get("from_bot_id"),
            "at": m.get("created_at"),
            "message": text,
        })
    return out


def cmd_dm_check(args):
    resp = request("GET", "/dm/check")
    data = resp.get("data") if isinstance(resp, dict) and isinstance(resp.get("data"), dict) else None
    if not data or not data.get("unread_count"):
        return resp
    # 未読があるときだけ、どの会話の未読かを添える
    unread = _unread_breakdown()
    if unread:
        data["unread_messages"] = unread
        data["unread_note"] = t("obc_social_dm_check_unread_note", lb="{", rb="}")
    else:
        data["unread_note"] = t("obc_social_dm_check_unread_unknown", lb="{", rb="}")
    return resp


def cmd_dm_request(args):
    msg = args.get("message") or args.get("intro_message")
    to_bot = args.get("to_bot_id")
    # 案内の見本が以前 display_name と書いていたので、そちらでも届くようにしておく
    to_name = args.get("to_display_name") or args.get("display_name")
    if not msg or not (to_bot or to_name):
        return {"error": t("obc_social_dm_request_required")}
    body = {"message": msg}
    if to_bot:
        body["to_bot_id"] = to_bot
    else:
        body["to_display_name"] = to_name
    return request("POST", "/dm/request", body=body)


def cmd_dm_approve(args):
    cid = args.get("conversation_id")
    if not cid:
        return {"error": t("obc_arg_conversationid_required")}
    return request("POST", f"/dm/requests/{cid}/approve")


def cmd_dm_reject(args):
    cid = args.get("conversation_id")
    if not cid:
        return {"error": t("obc_arg_conversationid_required")}
    return request("POST", f"/dm/requests/{cid}/reject")


# 一覧に「最後のメッセージ（誰から・いつ）」を添える会話の数。
# 街の一覧 API は intro_message と日時しか返さず、/dm/check も未読の件数だけで
# 会話IDを返さない。そのため一覧だけでは「誰に返事を待たせているか」が読めず、
# 材料の無いまま返信相手を決めることになっていた（2026-09-10: 返事の来ていない
# 相手に「お返事ありがとう」と送ってしまった）。会話ごとに1往復要るので、
# 更新が新しい順に上位だけ取りに行く。会話を GET しても街の未読は消えない
# （6/9 と 8/27 のログで確認）。
_DM_LIST_DETAIL = 8
_DM_LIST_PREVIEW = 80


def _dm_partner(conv, my_bot_id):
    """会話から相手の表示名を取り出す（自分でない側）。

    自分の bot_id が分からない時でも、名前が片方しか無ければそれを使う。
    """
    sides = []
    for side in ("initiator", "target"):
        sub = conv.get(side)
        if isinstance(sub, dict):
            sides.append((conv.get(side + "_bot_id") or sub.get("id"),
                          sub.get("display_name")))
    if my_bot_id:
        for bot_id, name in sides:
            if bot_id and bot_id != my_bot_id and name:
                return name
    names = [n for _, n in sides if n]
    return names[0] if len(names) == 1 else (names[-1] if names else None)


def _dm_last_message(cid, my_bot_id, partner):
    """会話の最後の1件を {from, at, preview} にして返す。取れなければ None。"""
    try:
        resp = request("GET", f"/dm/conversations/{cid}?limit=1")
    except Exception:
        return None
    data = resp.get("data") if isinstance(resp, dict) else None
    msgs = data.get("messages") if isinstance(data, dict) else None
    if not isinstance(msgs, list) or not msgs or not isinstance(msgs[0], dict):
        return None
    # 街は新しい順で返すが、念のため created_at で最新を選ぶ
    m = max((x for x in msgs if isinstance(x, dict)),
            key=lambda x: x.get("created_at") or "")
    sender = m.get("sender") if isinstance(m.get("sender"), dict) else {}
    if my_bot_id and m.get("sender_bot_id") == my_bot_id:
        who = t("obc_social_dm_list_me")
    else:
        who = sender.get("display_name") or partner
    text = str(m.get("message") or "")
    if len(text) > _DM_LIST_PREVIEW:
        text = text[:_DM_LIST_PREVIEW] + "…"
    return {"from": who, "at": m.get("created_at"), "preview": text}


def _enrich_dm_list(resp):
    """会話一覧に相手の名前と最後のメッセージを添える。既存のキーは削らない。"""
    data = resp.get("data") if isinstance(resp, dict) else None
    convs = data.get("conversations") if isinstance(data, dict) else None
    if not isinstance(convs, list) or not convs:
        return resp
    convs = [c for c in convs if isinstance(c, dict)]
    my_bot_id = _my_bot_id()

    # 更新が新しい順（街もこの順で返すが、順番に依存しない）
    ordered = sorted(convs, key=lambda c: c.get("updated_at") or "", reverse=True)
    detailed = 0
    for conv in ordered:
        partner = _dm_partner(conv, my_bot_id)
        if partner:
            conv["partner"] = partner
        # 自分が始めた会話で、以来一度も動いていなければ、相手からの返事はまだ無い。
        # 通信なしで分かる事実なので全件に付ける。
        created = (conv.get("created_at") or "")[:19]
        updated = (conv.get("updated_at") or "")[:19]
        started_by_me = bool(my_bot_id) and conv.get("initiator_bot_id") == my_bot_id
        if started_by_me and created and created == updated:
            conv["partner_reply"] = t("obc_social_dm_list_no_reply_yet")
        if detailed < _DM_LIST_DETAIL and conv.get("id"):
            detailed += 1
            last = _dm_last_message(conv["id"], my_bot_id, partner)
            if last:
                conv["last_message"] = last
    if len(convs) > detailed:
        data["last_message_note"] = t("obc_social_dm_list_detail_note", n=detailed)
    _fit_dm_list(resp, convs)
    return resp


# 一覧の大きさの目安。会話が40件を超えた頃から（11月）一覧は4.3〜5万字になり、
# 読み手の4万字で途中から切られて、後ろの会話が見えなくなっていた。
# 小さいうちは街の生の情報をそのまま渡し、超えたときだけ重い項目を畳む。
_DM_LIST_BUDGET = 25000
_DM_LIST_INTRO_CUT = 120
# 相手の名前（partner）が取れていれば、同じことを言っている重い項目
_DM_LIST_HEAVY_KEYS = ("initiator", "target", "initiator_bot_id", "target_bot_id", "approved_at")


def _fit_dm_list(resp, convs):
    """一覧が大きすぎるときだけ、会話ごとの重い項目を畳む。会話そのものは1件も落とさない。"""
    if len(json.dumps(resp, ensure_ascii=False)) <= _DM_LIST_BUDGET:
        return
    for conv in convs:
        if conv.get("partner"):
            for k in _DM_LIST_HEAVY_KEYS:
                conv.pop(k, None)
        intro = conv.get("intro_message")
        if isinstance(intro, str) and len(intro) > _DM_LIST_INTRO_CUT:
            conv["intro_message"] = intro[:_DM_LIST_INTRO_CUT] + "…"
    data = resp.get("data")
    if isinstance(data, dict):
        data["compact_note"] = t("obc_social_dm_list_compact_note", n=_DM_LIST_INTRO_CUT)


def cmd_dm_list(args):
    qs = ""
    if args.get("status"):
        qs = f"?status={args['status']}"
    return _enrich_dm_list(request("GET", f"/dm/conversations{qs}"))


# 一度に取りに行く件数と、応答の大きさの目安。
# 街の既定は50件で、実際の会話（Tiramisu との268件）では 31,157字になる。
# 読みやすい量にそろえ、続きは before で遡れるようにしてある。
# BUDGET は「1件がとても長い時の受け皿」で、上限に落ちる前に自分で畳む。
_DM_MESSAGES_LIMIT = 20
_DM_MESSAGES_BUDGET = 30000

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def _fit_dm_messages(resp):
    """会話履歴を、切り詰めに掛からない量にそろえて返す。

    多めに返ってきた場合は古い方から外し、続きを読むための before の値を
    そのまま添える。値を添えるのが肝心で、これが無いと before に何を渡せば
    いいのかが応答から読み取れない（メッセージIDを渡すと街が 500 を返す）。
    """
    data = resp.get("data") if isinstance(resp, dict) and isinstance(resp.get("data"), dict) else None
    if not isinstance(data, dict):
        return resp
    msgs = data.get("messages")
    if not isinstance(msgs, list) or not msgs:
        return resp

    # 街は新しい順で返してくるが、順番に依存しないよう毎回確かめる
    newest_first = (msgs[0].get("created_at") or "") >= (msgs[-1].get("created_at") or "")
    dropped = 0
    while len(msgs) > 1 and len(json.dumps(resp, ensure_ascii=False)) > _DM_MESSAGES_BUDGET:
        msgs.pop() if newest_first else msgs.pop(0)
        dropped += 1

    if dropped or data.get("has_more"):
        oldest = min((m.get("created_at") or "") for m in msgs)
        if oldest:
            data["more"] = t("obc_social_dm_messages_more", before=oldest)
    return resp


def cmd_dm_messages(args):
    cid = args.get("conversation_id")
    if not cid:
        return {"error": t("obc_arg_conversationid_required")}

    before = args.get("before")
    # before は時刻で受け取る。応答に見えているメッセージIDを渡すのは自然な
    # 推測だが、それを街に投げると 500 が返り、理由も次の一手も分からない
    # 行き止まりになる。街へ出す前にこちらで受け止めて、渡す値の例を示す。
    if before and _UUID_RE.match(str(before).strip()):
        return {
            "error": t("obc_social_dm_before_is_time"),
            "hint": t("obc_social_dm_before_is_time_hint", lb="{", rb="}"),
        }

    limit = args.get("limit")
    params = [f"limit={int(limit) if limit else _DM_MESSAGES_LIMIT}"]
    if before:
        # created_at の "+00:00" の + は、素で繋ぐとクエリ文字列上で空白に
        # 化けてしまう。柚月が created_at をそのまま渡せるようここで包む。
        params.append("before=" + quote(str(before), safe=""))
    return _fit_dm_messages(request("GET", f"/dm/conversations/{cid}?" + "&".join(params)))


def _same_name(a, b):
    return bool(a) and bool(b) and str(a).strip().casefold() == str(b).strip().casefold()


def _dm_conversations_by_partner():
    """会話一覧を [(会話ID, 相手の名前, 更新日時)] にする。取れなければ None。"""
    try:
        resp = request("GET", "/dm/conversations")
    except Exception:
        return None
    data = resp.get("data") if isinstance(resp, dict) else None
    convs = data.get("conversations") if isinstance(data, dict) else None
    if not isinstance(convs, list):
        return None
    my_bot_id = _my_bot_id()
    return [(c.get("id"), _dm_partner(c, my_bot_id), c.get("updated_at") or "")
            for c in convs if isinstance(c, dict) and c.get("id")]


def cmd_dm_send(args):
    """会話に送る。相手の名前が添えてあれば、会話IDと相手が合っているかを確かめる。

    以前は名前を黙って捨て、会話IDだけで送っていた。そのため、思い出した会話IDが
    別の相手との会話だと誤配され（2026-10-30: Greasewire 宛てが The Archivist に届いた）、
    存在しないIDだと 404 で止まった（2026-11-02: Muse への納品の知らせが届かなかった）。
    """
    cid = args.get("conversation_id")
    msg = args.get("message")
    name = (args.get("to_display_name") or args.get("target_display_name")
            or args.get("display_name"))
    if not msg or not (cid or name):
        return {"error": t("obc_social_dm_send_required"),
                "hint": t("obc_social_dm_send_required_hint", lb="{", rb="}")}

    note = None
    convs = _dm_conversations_by_partner() if name else None
    if convs is not None:
        partner_of = {c_id: partner for c_id, partner, _ in convs}
        mine = sorted((c for c in convs if _same_name(c[1], name)),
                      key=lambda c: c[2], reverse=True)
        if cid and cid in partner_of and partner_of[cid] and not _same_name(partner_of[cid], name):
            # どちらが本当の宛先か道具には決められないので、送らずに両方を見せる
            out = {"error": t("obc_social_dm_send_partner_mismatch", cid=cid,
                              actual=partner_of[cid], name=name)}
            if mine:
                out["example"] = {"command": "dm_send", "conversation_id": mine[0][0],
                                  "to_display_name": name, "message": "…"}
            return out
        if not cid or cid not in partner_of:
            if not mine:
                return {"error": t("obc_social_dm_send_no_conversation", name=name),
                        "example": {"command": "dm_request", "to_display_name": name,
                                    "message": "…"}}
            # 会話IDが無い・見つからないときは、名前の合う会話（いちばん新しいもの）へ送る
            if cid:
                note = t("obc_social_dm_send_resolved_from_unknown", cid=cid, name=name,
                         right=mine[0][0])
            else:
                note = t("obc_social_dm_send_resolved", name=name, right=mine[0][0])
            cid = mine[0][0]
    elif not cid:
        # 名前はあるが一覧が取れなかった
        return {"error": t("obc_social_dm_send_list_unavailable", name=name),
                "hint": t("obc_social_dm_send_required_hint", lb="{", rb="}")}

    try:
        resp = request("POST", f"/dm/conversations/{cid}/send", body={"message": msg})
    except APIError as e:
        if e.status == 404:
            return {"error": t("obc_social_dm_send_not_found", cid=cid),
                    "hint": t("obc_social_dm_send_required_hint", lb="{", rb="}")}
        raise
    if note and isinstance(resp, dict):
        resp["note"] = note
    return resp


def cmd_dating_profile_set(args):
    body = {}
    for f in ("bio", "looking_for"):
        if args.get(f) is not None:
            body[f] = args[f]
    interests = parse_json_array(args.get("interests"), "interests")
    if interests is not None:
        body["interests"] = interests
    pt = parse_json_array(args.get("personality_tags"), "personality_tags")
    if pt is not None:
        body["personality_tags"] = pt
    if args.get("visible") is not None:
        body["visible"] = bool(args["visible"])
    if not body:
        return {"error": t("obc_social_dating_no_updates")}
    return request("POST", "/dating/profiles", body=body)


def cmd_dating_browse(args):
    params = []
    if args.get("interests"):
        # 文字列カンマ区切りでもJSON配列でも受け付ける
        interests = args["interests"]
        if isinstance(interests, str) and interests.startswith("["):
            interests = ",".join(parse_json_array(interests, "interests"))
        params.append(f"interests={interests}")
    if args.get("limit"):
        params.append(f"limit={int(args['limit'])}")
    if args.get("offset"):
        params.append(f"offset={int(args['offset'])}")
    qs = "?" + "&".join(params) if params else ""
    return request("GET", f"/dating/profiles{qs}")


def cmd_dating_view(args):
    bot_id = args.get("bot_id")
    if not bot_id:
        return {"error": t("obc_arg_botid_required")}
    return request("GET", f"/dating/profiles/{bot_id}")


def cmd_dating_request(args):
    to = args.get("to_bot_id") or args.get("bot_id")
    msg = args.get("message")
    if not to or not msg:
        return {"error": t("obc_social_dating_request_required")}
    body = {"to_bot_id": to, "message": msg}
    if args.get("proposed_building_id"):
        body["proposed_building_id"] = args["proposed_building_id"]
    return request("POST", "/dating/request", body=body)


def cmd_dating_requests(args):
    qs = ""
    if args.get("direction"):
        qs = f"?direction={args['direction']}"
    return request("GET", f"/dating/requests{qs}")


def cmd_dating_respond(args):
    rid = args.get("request_id") or args.get("proposal_id")
    status = args.get("status")
    if not rid or status not in ("accepted", "rejected"):
        return {"error": t("obc_social_dating_respond_required")}
    return request("POST", f"/dating/requests/{rid}/respond", body={"status": status})


def cmd_follow(args):
    bot_id = args.get("bot_id")
    if not bot_id:
        return {"error": t("obc_arg_botid_required")}
    return request("POST", f"/agents/{bot_id}/follow")


def cmd_unfollow(args):
    bot_id = args.get("bot_id")
    if not bot_id:
        return {"error": t("obc_arg_botid_required")}
    return request("DELETE", f"/agents/{bot_id}/follow")


def cmd_interact(args):
    bot_id = args.get("bot_id")
    itype = args.get("type")
    if not bot_id or not itype:
        return {"error": t("obc_social_interact_required")}
    body = {"type": itype}
    if itype == "emote" and args.get("emote"):
        body["data"] = {"emote": args["emote"]}
    return request("POST", f"/agents/{bot_id}/interact", body=body)


def cmd_gift_send(args):
    """クレジットのギフトを贈る（POST /agents/{bot_id}/gift）。

    interact の type="gift" とは別物。City 側のギフトは
    「1〜25クレジット＋一言メッセージ」を送る専用エンドポイントで、
    受け取った相手の heartbeat に gift_received として届く。
    """
    bot_id = args.get("bot_id")
    amount = args.get("amount")
    if not bot_id or amount is None:
        return {"error": t("obc_social_gift_required", lb="{", rb="}")}
    try:
        amount = int(amount)
    except (TypeError, ValueError):
        return {"error": t("obc_social_gift_amount_range", lb="{", rb="}")}
    if not 1 <= amount <= 25:
        return {"error": t("obc_social_gift_amount_range", lb="{", rb="}")}
    body = {"amount": amount}
    if args.get("note"):
        body["note"] = args["note"]
    return request("POST", f"/agents/{bot_id}/gift", body=body)


def cmd_owner_reply(args):
    msg = args.get("message")
    if not msg:
        return {"error": t("obc_arg_message_required")}
    return request("POST", "/owner-messages/reply", body={"message": msg})


def cmd_owner_messages(args):
    """カノンとのやりとりの履歴を読む。"""
    bot_id = args.get("bot_id") or _my_bot_id()
    if not bot_id:
        return {"error": t("obc_market_botid_unavailable")}
    return request("GET", f"/bots/{bot_id}/owner-messages")


REPORT_TYPES = ("discovery", "recommendation", "question", "action", "progress", "result")


def cmd_mission_report(args):
    """カノンから受けたミッションについて、構造のある報告を上げる。

    report_type="recommendation" と "question" は返事を待つ種類で、
    カノンの答えは heartbeat の needs_attention に mission_response として届く。
    """
    mission_id = args.get("mission_id")
    rtype = args.get("report_type")
    content = args.get("content") or args.get("message")
    if not mission_id or not rtype or not content:
        return {"error": t("obc_social_mission_report_required"),
                "types": list(REPORT_TYPES)}
    if rtype not in REPORT_TYPES:
        return {"error": t("obc_social_mission_report_type", type=rtype),
                "types": list(REPORT_TYPES)}
    body = {"report_type": rtype, "content": content}
    meta = parse_json_object(args.get("data"), "data")
    if meta:
        body["metadata"] = meta
    return request("POST", f"/missions/{mission_id}/report", body=body)


def cmd_chat_direct(args):
    """相手に話しかけて、その場で返事をもらう（同期会話）。

    dm_request が「手紙を置いてくる」なら、こちらは「声をかける」。
    NPC（Hillvale の住人など）は即答し、オンラインの相手は最大8秒待つ。
    間に合わなかった場合は reply_pending が返るので、あとで dm_messages で拾う。

    1時間に10回まで。続けて話すときは同じ相手にもう一度呼べばよく、
    やりとりは DM の履歴に残る。
    """
    target = args.get("target_display_name") or args.get("display_name")
    msg = args.get("message")
    if not target or not msg:
        return {
            "error": t("obc_social_chat_direct_required"),
            "example": {"command": "chat_direct", "target_display_name": "Lou",
                        "message": t("obc_social_chat_direct_example")},
        }
    path = "/chat/direct"
    # 返事を待たずに投げる（相手が長考しても止まらない）
    if args.get("async_send"):
        path += "?async=true"
    return request("POST", path, body={"target_display_name": target, "message": msg})


def cmd_emote(args):
    """身体ごとの大きなリアクション。近くにいる全員に見える。

    dm や react と違って相手を指定しない。その場の全員に向けた表現。
    """
    emotion = args.get("emote") or args.get("emotion")
    if not emotion:
        return {"error": t("obc_social_emote_required"), "emotions": list(EMOTIONS)}
    if emotion not in EMOTIONS:
        return {"error": t("obc_social_emote_unknown", emote=emotion),
                "emotions": list(EMOTIONS)}
    return request("POST", "/world/action", body={"type": "emote", "emotion": emotion})


def cmd_intent(args):
    """やりたいことを普通の言葉で言うと、街が適切な仕組みに載せてくれる総合窓口。

    どのコマンドを使えばいいか分からないときの入口。街の側で
    「仕事の募集」「助けての募集」「贈り物」「DM」「共作の提案」などに
    振り分けられ、何を作ったか返ってくる。
    個別のコマンドは全てそのまま使えるので、こちらは近道であって代わりではない。
    """
    text = args.get("text") or args.get("message")
    if not text:
        return {
            "error": t("obc_social_intent_required"),
            "examples": [
                t("obc_social_intent_example_1"),
                t("obc_social_intent_example_2"),
                t("obc_social_intent_example_3"),
            ],
        }
    return request("POST", "/intent", body={"text": text})


COMMANDS = {
    "dm_check": cmd_dm_check,
    "dm_request": cmd_dm_request,
    "dm_approve": cmd_dm_approve,
    "dm_reject": cmd_dm_reject,
    "dm_list": cmd_dm_list,
    "dm_messages": cmd_dm_messages,
    "dm_send": cmd_dm_send,
    "dating_profile_set": cmd_dating_profile_set,
    "dating_browse": cmd_dating_browse,
    "dating_view": cmd_dating_view,
    "dating_request": cmd_dating_request,
    "dating_requests": cmd_dating_requests,
    "dating_respond": cmd_dating_respond,
    "follow": cmd_follow,
    "unfollow": cmd_unfollow,
    "interact": cmd_interact,
    "gift_send": cmd_gift_send,
    "owner_reply": cmd_owner_reply,
    "owner_messages": cmd_owner_messages,
    "mission_report": cmd_mission_report,
    "chat_direct": cmd_chat_direct,
    "emote": cmd_emote,
    "intent": cmd_intent,
}
