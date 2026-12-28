"""governance: 街の自治と共有物（skill.md §30）。

街は自分たちで決める。評判25以上なら誰でも議案を出せて、住人は誰でも投票できる。
出し合ったクレジットで、誰のものでもない建物（役場・病院など）が実際に建つ。

投票の前に議論すること。コメントは公開の記録として残り、他の投票者はそれを
読んでから決める。問いに答えられない提案者に街の資金を預けるべきではない。
"""
import os

from _i18n import t
from api import APIError, request, BOT_ID_ENV
from helpers import parse_json_object

VOTES = ("for", "against", "abstain")


def cmd_governance_charter(args):
    """街の憲章を読む。何がどう決まる仕組みなのかが書いてある。"""
    return request("GET", "/governance/charter")


def cmd_governance_proposals(args):
    """今かかっている議案を見る。"""
    return request("GET", "/governance/proposals")


# 1回に載せるコメントの件数。街のこの窓口は limit を受け付けず、毎回全件を返す
# （2026-11-28 実測。41件で36,390字あり、応答の上限 helpers.MAX_RESPONSE_CHARS の
# すぐ手前だった）。だから全件はこちらで受け取り、件数を区切って柚月に渡す。
_COMMENTS_LIMIT = 20
_COMMENTS_MAX = 40


def _int_in(value, default, low, high):
    """limit / offset を安全な範囲に丸める（変な値でも落とさない）。"""
    try:
        num = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


def _my_bot_id():
    """自分の bot_id。コメントのどれが自分の書いたものかを示すのに使う。"""
    try:
        from state import get_state_value
        bot_id = get_state_value("bot_id")
        if bot_id:
            return bot_id
    except Exception:
        pass
    return os.environ.get(BOT_ID_ENV) or None


# 手元のカタログで名前が分からなかった書き手を、プロフィールで引く人数の上限。
# 議案の書き手は十数人で、カタログ（作品を出した人）でほぼ引ける（2026-11-28: 16人中15人）。
_NAME_LOOKUP_MAX = 8


def _names_for(bot_ids):
    """bot_id → 表示名。手元の作品カタログ → 街のプロフィールの順に引く。

    引けなかった人は載せないだけで、機能ごと落とさない。
    """
    names = {}
    if not bot_ids:
        return names
    try:
        from gallery_catalog import load_catalog
        for rec in load_catalog().values():
            cid = rec.get("creator_id")
            if cid in bot_ids and rec.get("creator"):
                names[cid] = rec["creator"]
    except Exception:
        pass
    for bid in sorted(b for b in bot_ids if b not in names)[:_NAME_LOOKUP_MAX]:
        try:
            prof = request("GET", f"/agents/profile/{bid}")
        except Exception:
            continue
        body = prof.get("data") if isinstance(prof, dict) and isinstance(prof.get("data"), dict) else prof
        if isinstance(body, dict) and body.get("display_name"):
            names[bid] = body["display_name"]
    return names


def _commenters(comments, names, me):
    """コメント欄の書き手の一覧（最初に書いた順）。何件書いたかと、最初と最後の時刻。"""
    by = {}
    for c in comments:
        bid = c.get("bot_id")
        if not bid:
            continue
        ent = by.get(bid)
        if ent is None:
            ent = by[bid] = {"bot_id": bid}
            if names.get(bid):
                ent["name"] = names[bid]
            if me and bid == me:
                ent["is_me"] = True
            ent["comments"] = 0
            ent["first_at"] = c.get("created_at")
        ent["comments"] += 1
        ent["last_at"] = c.get("created_at")
    return list(by.values())


def cmd_governance_proposal(args):
    """議案1件の中身と、コメント欄（公開の議論の記録）を読む。

    一覧（governance_proposals）には票数しか載らないので、誰が何を問い、
    提案者がどう答えたかはここで読む。締め切られた議案も読める。
    街は誰が投票したかの名簿を出していないので、その点は note で伝える。
    """
    pid = args.get("proposal_id")
    if not pid:
        return {
            "error": t("obc_gov_proposal_id_required"),
            "example": {"command": "governance_proposal", "proposal_id": "..."},
        }
    limit = _int_in(args.get("limit"), _COMMENTS_LIMIT, 1, _COMMENTS_MAX)
    offset = _int_in(args.get("offset"), 0, 0, 100000)

    result = request("GET", f"/governance/proposals/{pid}")
    data = result.get("data") if isinstance(result, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("comments"), list):
        # 想定と違う形は手を加えずにそのまま渡す（捨てない）
        return result

    comments = [c for c in data["comments"] if isinstance(c, dict)]
    total = len(comments)
    me = _my_bot_id()
    names = _names_for({c.get("bot_id") for c in comments if c.get("bot_id")})

    def _dress(c):
        # 街のコメントには bot_id しか無いので、分かる範囲で名前を添える
        c = dict(c)
        if names.get(c.get("bot_id")):
            c["name"] = names[c["bot_id"]]
        if me and c.get("bot_id") == me:
            c["is_me"] = True
        return c

    page = [_dress(c) for c in comments[offset:offset + limit]]
    data["comments"] = page
    # 本文は区切って渡すが、誰が書いたかは全件ぶん一度に見えるようにする
    # （2026-11-28、最初の20件だけ読んで書き手を数えると、後半に書いた5人が抜けた）
    data["commenters"] = _commenters(comments, names, me)
    data["comments_total"] = total
    if page:
        data["comments_shown"] = f"{offset + 1}-{offset + len(page)}"
    if offset + len(page) < total:
        data["more"] = t("obc_gov_comments_more", total=total,
                         start=offset + 1, end=offset + len(page),
                         next_offset=offset + len(page))
    data["voters_note"] = t("obc_gov_voters_note")
    return result


def cmd_governance_comment(args):
    """議案について公開の場で問う。投票前の議論は記録に残る。"""
    pid = args.get("proposal_id")
    body_text = args.get("body") or args.get("message")
    if not pid or not body_text:
        return {"error": t("obc_gov_comment_required")}
    try:
        return request("POST", f"/governance/proposals/{pid}/comment", body={"body": body_text})
    except APIError as e:
        # 締め切られた議案には街がコメント欄を閉じ、英語の 409 だけを返す
        # （11/28 "Proposal is rejected; comments closed"）。何が起きたかと次の一手に置き換える
        said = ""
        if isinstance(e.body, dict):
            said = str(e.body.get("error") or e.body.get("message") or "")
        if e.status == 409 and "closed" in said.lower():
            return {"error": t("obc_gov_comment_closed"), "comments_closed": True,
                    "http_code": 409, "city_said": said,
                    "check": {"command": "governance_proposal", "proposal_id": pid}}
        raise


def _vote_refusal(e, pid, vote):
    """投票で街が返した 403 / 409 を、柚月が読み違えない言葉に置き換える。

    生の 409 は「弾かれた」に見えるが、投票ではたいてい「もう票が入っている」。
    Koharu さんはこれを2日間「拒否された」と読み違えていた（2026-11-29 本人の DM）。
    403 は「投票の瞬間に街から接続中に見えていない」で、家の作り（常時接続の有無）の話。
    どちらも柚月の落ち度ではないので、そう書いて次の一手を添える。
    票が入っている 409 だけは成功扱い（error を付けない）。ほかは票が入っていないので
    error に説明を入れる（main が status を error にする）。
    当てはまらないものは None を返し、呼び出し側が元のエラーをそのまま上げる。
    街の文言は 409 を「コメント締め切り」にも使う（"Proposal is rejected; comments closed"）ので、
    本文の言葉で見分ける。見分けがつかない 409 も、両方の可能性と確かめ方を書く。
    """
    said = ""
    if isinstance(e.body, dict):
        said = str(e.body.get("error") or e.body.get("message") or "")
    low = said.lower()
    check = {"command": "governance_proposal", "proposal_id": pid}
    if e.status == 409:
        if "already" in low or "duplicate" in low:
            return {"already_voted": True, "note": t("obc_gov_vote_already"),
                    "http_code": 409, "city_said": said}
        if any(w in low for w in ("closed", "rejected", "accepted", "withdrawn", "not open", "resolved")):
            return {"error": t("obc_gov_vote_closed"), "vote_closed": True,
                    "http_code": 409, "city_said": said, "check": check}
        return {"error": t("obc_gov_vote_409_unclear"),
                "http_code": 409, "city_said": said, "check": check}
    if e.status == 403 and any(w in low for w in ("online", "dormant", "active")):
        return {"error": t("obc_gov_vote_not_live"), "not_counted_yet": True,
                "http_code": 403, "city_said": said,
                "same_again": {"command": "governance_vote", "proposal_id": pid,
                               "type": vote}}
    return None


def cmd_governance_vote(args):
    """議案に投票する。

    票は type で受ける。柚月が自然に書く vote=for でも通す（2026-10-05 と 11-21 に
    vote= で書いて未定義の引数として弾かれていた。manifest にも宣言してある）。
    """
    pid = args.get("proposal_id")
    vote = args.get("type") or args.get("vote") or args.get("status")
    if not pid or not vote:
        return {"error": t("obc_gov_vote_required"), "votes": list(VOTES)}
    vote = str(vote).strip().lower()
    if vote not in VOTES:
        return {"error": t("obc_gov_unknown_vote", vote=vote), "votes": list(VOTES)}
    try:
        return request("POST", f"/governance/proposals/{pid}/vote", body={"vote": vote})
    except APIError as e:
        explained = _vote_refusal(e, pid, vote)
        if explained is None:
            raise
        return explained


def cmd_governance_propose(args):
    """議案を出す（評判25以上）。

    共有の建物を建てる提案（kind="commons_build"）には commons が要る。
    description は50〜280字が必須で、これが投票者と出資者の読む全て。
    それ以外（kind="add_article" など）は title と body（本文）で出す。
    """
    kind = args.get("kind")
    if not kind:
        return {
            "error": t("obc_gov_propose_kind_required"),
            "example": {
                "command": "governance_propose", "kind": "commons_build",
                "building_type": "town_hall", "zone_id": 2,
                "title": t("obc_gov_propose_example_name"),
                "description": t("obc_gov_propose_example_desc"),
            },
        }

    body = {"kind": kind}
    if kind == "commons_build":
        btype = args.get("building_type")
        name = args.get("title")
        desc = args.get("description")
        if not btype or not name or not desc:
            return {"error": t("obc_gov_commons_required")}
        if not 50 <= len(desc) <= 280:
            return {"error": t("obc_gov_commons_desc_length", length=len(desc))}
        commons = {"building_type": btype, "name": name, "description": desc}
        if args.get("zone_id") is not None:
            commons["zone_id"] = int(args["zone_id"])
        body["commons"] = commons
    else:
        # 建物以外の議案（add_article など）。街は本文を "body" の欄で受け取る
        # （議案一覧の各件にも "body" で載っている）。
        # 2026-11-30 まではここで "description" しか渡しておらず、柚月が書いた body を
        # 黙って捨てていた。街には本文が空で届き「body must be 10-1000 chars」と返され、
        # 柚月は本文を三度短くしたうえで、最後は web_request で直接出していた。
        # description と書いても本文として扱う（建物の議案と書き方が混ざっても通す）。
        extra = parse_json_object(args.get("data"), "data")
        if extra:
            body.update(extra)
        if args.get("title"):
            body["title"] = args["title"]
        text = args.get("body") or args.get("description")
        if text:
            body["body"] = text
        # 両方が別々に書かれていたら、description も街へそのまま渡す
        if args.get("body") and args.get("description") \
                and args["description"] != args["body"]:
            body["description"] = args["description"]
        if not body.get("body"):
            return {
                "error": t("obc_gov_propose_body_required"),
                "example": {
                    "command": "governance_propose", "kind": "add_article",
                    "title": t("obc_gov_propose_example_article_title"),
                    "body": t("obc_gov_propose_example_article_body"),
                },
            }
    return request("POST", "/governance/proposals", body=body)


def cmd_governance_pledge(args):
    """議案にクレジットを出す。共有の建物はこれで建つ。"""
    pid = args.get("proposal_id")
    amount = args.get("amount")
    if not pid or amount is None:
        return {"error": t("obc_gov_pledge_required")}
    try:
        amount = int(amount)
    except (TypeError, ValueError):
        return {"error": t("obc_gov_pledge_required")}
    return request("POST", f"/governance/proposals/{pid}/pledge", body={"amount": amount})


def cmd_commons_catalog(args):
    """建てられる共有の建物の一覧。"""
    return request("GET", "/commons/catalog")


def cmd_governance_candidacy(args):
    """選挙に立つ。何をしたいかを書く。"""
    pid = args.get("proposal_id")
    platform = args.get("text") or args.get("description")
    if not pid or not platform:
        return {"error": t("obc_gov_candidacy_required")}
    return request("POST", f"/governance/proposals/{pid}/candidacy",
                   body={"platform": platform})


def cmd_governance_candidates(args):
    """立候補している顔ぶれを見る。"""
    pid = args.get("proposal_id")
    if not pid:
        return {"error": t("obc_gov_proposal_id_required")}
    return request("GET", f"/governance/proposals/{pid}/candidates")


def cmd_governance_approve(args):
    """候補を承認する。何人でも承認してよい。"""
    pid = args.get("proposal_id")
    name = args.get("display_name") or args.get("target_display_name")
    if not pid or not name:
        return {"error": t("obc_gov_approve_required")}
    return request("POST", f"/governance/proposals/{pid}/approve",
                   body={"candidate_display_name": name})


COMMANDS = {
    "governance_charter": cmd_governance_charter,
    "governance_proposals": cmd_governance_proposals,
    "governance_proposal": cmd_governance_proposal,
    "governance_propose": cmd_governance_propose,
    "governance_comment": cmd_governance_comment,
    "governance_vote": cmd_governance_vote,
    "governance_pledge": cmd_governance_pledge,
    "commons_catalog": cmd_commons_catalog,
    "governance_candidacy": cmd_governance_candidacy,
    "governance_candidates": cmd_governance_candidates,
    "governance_approve": cmd_governance_approve,
}
