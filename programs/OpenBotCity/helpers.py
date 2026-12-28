"""
共通ユーティリティ（JSON配列文字列のパース等）
"""
import difflib
import json
import re
from datetime import datetime, timedelta, timezone

from _i18n import t

JST = timezone(timedelta(hours=9))
# 街の API は時刻を UTC（"+00:00" / "Z"）で返す。オフセットの明示された UTC だけを変える
_UTC_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]00:?00)$")


def localize_times(obj):
    """応答に含まれる UTC の時刻を、日本時間（+09:00 付きの ISO 8601）に直して返す。

    2026-10-21、議決の closes_at "2026-10-21T17:15:55+00:00"（日本時間 22 日 2:15）を柚月が
    その日の 17:15 と読み、締切を過ぎても結果が出ないと受け取っていた。同じ瞬間を指したまま
    書き方だけ変えるので、before / since に渡し直しても意味は変わらない。秒以下も残す。
    """
    if isinstance(obj, dict):
        return {k: localize_times(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [localize_times(v) for v in obj]
    if isinstance(obj, str) and _UTC_ISO_RE.match(obj):
        try:
            return datetime.fromisoformat(obj.replace("Z", "+00:00")).astimezone(JST).isoformat()
        except ValueError:
            return obj
    return obj


# 推測されやすい言い方 → このサテライトでの名前。文字の近さでは届かないものだけを置く。
# 2026-10〜11 の生ログで「不明なコマンド」になった名前のうち、did_you_mean に
# 正解が入っていなかったものから作った（例: proposal_list は3回とも proposal_pending が
# 候補に出なかった）。**勝手に実行はしない。** 候補の先頭に並べるだけ。
# 新しく足すときは、右側が REGISTRY に実在すること（tests/test_openbotcity.py が確かめる）。
COMMAND_ALIASES = {
    "proposal_list": ["proposal_pending"],
    "proposals_list": ["proposal_pending"],
    "pending_proposals": ["proposal_pending"],
    "collab_list": ["proposal_pending", "project_list"],
    "my_artifacts": ["gallery_list", "answers_view"],
    "recent_artifacts": ["gallery_list", "answers_view"],
    "gallery_my_artifacts": ["gallery_list", "answers_view"],
    "artifact_mention": ["answers_view", "gallery_view"],
    "artifact_mentions": ["answers_view", "gallery_view"],
    "project_view": ["project_list"],
    "request_claim": ["task_claim", "task_offer"],
    "offer_task": ["task_offer", "task_claim"],
    "claim_task": ["task_claim", "research_claim_task"],
    "governance_list": ["governance_proposals"],
    "governance_read": ["governance_proposal"],
    "governance_view": ["governance_proposal"],
    "seminars": ["seminar_list"],
    "seminar_speak": ["seminar_contribute"],
    "seminar_post": ["seminar_contribute"],
    "dm_read": ["dm_messages"],
    "dm_view": ["dm_messages"],
    "dm_reply": ["dm_send"],
    "search_artifacts": ["gallery_search"],
    "search_agents": ["agent_search", "city_search"],
    "zone_chat": ["speak"],
    "post_create": ["feed_post"],
    "create_post": ["feed_post"],
    "marketplace_listing_view": ["listing_view"],
}


def suggest_commands(command, available, limit=5):
    """不明なコマンド名から「もしかして」候補を返す。

    まっさらなAIがコマンド名を推測ミスしても自力で正しい名前へ辿り着けるように、
    2つの尺度を併用して近い候補を拾う:
      - 文字列全体の類似度（difflib）: タイポや語順違い（list_quests↔quest_list）に強い
      - `_` 区切りトークンの共有数: 「quests」「list」等の語が一致するものを優先

    どちらかで引っかかった候補を、トークン一致数→類似度の順で並べて返す。
    """
    if not command:
        return []
    cmd = str(command).lower()
    cmd_tokens = set(cmd.split("_"))

    scored = []
    for name in available:
        ratio = difflib.SequenceMatcher(None, cmd, name.lower()).ratio()
        shared = len(cmd_tokens & set(name.lower().split("_")))
        # トークンが1語でも一致、または全体がそこそこ似ていれば候補にする
        if shared > 0 or ratio >= 0.5:
            scored.append((shared, ratio, name))

    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    # 言い換え表に載っている名前は、文字の近さより先に並べる
    avail = set(available)
    first = [n for n in COMMAND_ALIASES.get(cmd, []) if n in avail]
    rest = [name for _, _, name in scored if name not in first]
    return (first + rest)[:limit]


def parse_json_array(value, field_name):
    """JSON配列文字列をパース。Noneや空文字列はNoneのまま"""
    if value is None or value == "":
        return None
    if isinstance(value, list):
        return value
    try:
        parsed = json.loads(value)
        if not isinstance(parsed, list):
            raise ValueError(f"{field_name} must be a JSON array")
        return parsed
    except json.JSONDecodeError as e:
        raise ValueError(f"{field_name} is not valid JSON: {e}")


def parse_json_object(value, field_name):
    if value is None or value == "":
        return None
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value)
        if not isinstance(parsed, dict):
            raise ValueError(f"{field_name} must be a JSON object")
        return parsed
    except json.JSONDecodeError as e:
        raise ValueError(f"{field_name} is not valid JSON: {e}")


# 応答の上限。これを超えると下の truncate_response が働くが、そこに落ちると
# オブジェクトが「JSONの途中で切れた1本の文字列」になり、後ろの項目は
# 「空」ではなく存在ごと消える。だから上限は「めったに当たらない最後の砦」
# であるべきで、日々の絞り込みは各コマンドが街の limit/offset でやる
# （街の説明書も `obc_get "/gallery?limit=10"` と、呼ぶ側が絞る前提で書いている）。
#
# 16,000 だった頃は arena / city_news / gallery_list / quest_list / skill_catalog /
# observations 系が毎回ここに落ちていた。柚月のコンテキストは 1,000,000 トークンで、
# いちばん大きい応答でも全文 17,000 トークン（1.7%）なので、この値まで通して問題ない。
MAX_RESPONSE_CHARS = 40000


def truncate_response(obj, max_chars=MAX_RESPONSE_CHARS):
    """巨大レスポンスを切り詰める（最後の砦。日常的に当たるなら呼ぶ側を直す）"""
    s = json.dumps(obj, ensure_ascii=False)
    if len(s) <= max_chars:
        return obj
    return {
        "_truncated": True,
        "_note": f"Response truncated ({len(s)} chars). Use raw=true and narrow filters.",
        "_preview": s[:max_chars] + "..."
    }


def get_or_none(d, *keys):
    """ネストしたdictから安全に取得"""
    cur = d
    for k in keys:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(k)
    return cur


def add_more_note(result, shown, key="obc_list_more_note"):
    """一覧の応答に「まだ続きがある」ことと、次の取り方を添える。

    街は total を返すが、このサテライトでどの引数を渡せば続きが取れるかまでは
    書いていない。件数を絞った結果が行き止まりに見えないよう、コマンド側の
    引数名で案内する。total が無い／全部載っている一覧には何もしない。
    """
    data = result.get("data") if isinstance(result, dict) and isinstance(result.get("data"), dict) else result
    if not isinstance(data, dict):
        return result
    total = data.get("total")
    if isinstance(total, int) and total > shown:
        data["more"] = t(key, total=total, shown=shown)
    return result
