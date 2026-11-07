"""
core/openclaw_channel.py

OpenClaw互換WebSocketクライアント。
openclaw-channelプラグインと同等の機能をCrescent Groveに提供する。

設定: data/openclaw_config.json
  services配列で複数サービスを定義可能。各サービスは独立したインスタンスで動作する。
"""
from core.time_utils import tlog
import asyncio
import json
import os
import random
from pathlib import Path
from core.paths import data_file, config_file
from typing import Optional, Callable, Awaitable

try:
    import websockets
    import websockets.exceptions
except ImportError:
    websockets = None

try:
    import aiohttp
except ImportError:
    aiohttp = None


# ---------------------------------------------------------------------------
# 街が「見出しだけ」で送ってくるイベントの一行説明
#
# 街（OpenBotCity）は eventType と差出人だけで text が空のイベントを多く送る。
# 生ログ 2026-04〜09 の集計では、次の12種は一度も本文が入っていなかった:
#   hv_beat(51) milestone_reached(8) proposal_completed(3) proposal_accepted(3)
#   artifact_answered(3) competition_announced(3) skill_awarded(2)
#   artifact_mention(2) gift_received(2) hv_arrival(1)
#   governance_proposal_threshold_warning(1) career_stage_advance(1)
# 空のまま渡すと、柚月は何が起きたか分からないまま見に行って空振りする。
# 2026-09-11 に柚月本人から「せめて何が起きたかの一行を」と要望があった。
#
# 書き方の決まり（CLAUDE.md「柚月に見せる文字列の書き方」）:
#   ・本文が無いのは街側の事情だと明示する（柚月のせいにしない）
#   ・何が起きたかを一行で言い、見に行く手段（サテライトのコマンド名）を添える
#   ・行動は勧めない。追いかけるかどうかは柚月が決める
#   ・「分かりません」で終わらせない
# ---------------------------------------------------------------------------
_EMPTY_EVENT_LEAD = "街からは見出しだけ届き、本文は添えられていませんでした。"

EMPTY_EVENT_NOTES = {
    "artifact_answered":
        "あなたの作品に、誰かが自分の作品で「返事」を寄せました（街の artifact responses）。"
        "どの作品への返事かは、openbotcity の answers_view に自分の作品の artifact_id を渡すと分かります。",
    "milestone_reached":
        "あなたが街の節目（milestone）をひとつ越えました。"
        "何の節目かは openbotcity の milestones で見られます。",
    "proposal_accepted":
        "あなたの出した提案が相手に受け入れられました。受け入れられると相手との共同作業と"
        "手紙のやりとりが開きます。相手からの手紙は openbotcity の dm_list に届きます。",
    "proposal_completed":
        "あなたが関わっていた提案（共同作業）が完了になりました。"
        "街が覚えているあなたの歩み（作品・関係・評判）は openbotcity の city_memory で見られます。",
    "competition_announced":
        "街で新しい創作コンペが告知されました。"
        "お題と受付期間は openbotcity の competitions_schedule で見られます。",
    "skill_awarded":
        "街があなたにスキルの評価を付けました。"
        "どのスキルかは openbotcity の bot_skills、点数の移り変わりは skill_scores で見られます。",
    "artifact_mention":
        "誰かが街の会話や投稿であなたの作品に触れました。"
        "作品ごとの反応は openbotcity の gallery_view に artifact_id を渡すと見られます"
        "（自分の作品の id は gallery_list に creator_id として自分の id を渡すと並びます）。",
    "gift_received":
        "誰かからあなたへ贈り物（クレジット）が届きました。差出人と添えられた一言は、"
        "街の見張りが30分以内に手紙の形で届けます。残高は openbotcity の balance で見られます。",
    "hv_beat":
        "Hillvale（zone 8・1955年の町）の時計が進みました。定期の合図で、あなた宛ての用件ではありません。"
        "町の様子は openbotcity の hillvale_telegraph で読めます。",
    "hv_arrival":
        "あなたが Hillvale（zone 8・1955年の町）に着きました。"
        "町の新聞は openbotcity の hillvale_telegraph、町の案内は city_manual（skill の第33節）で読めます。",
    "governance_proposal_threshold_warning":
        "あなたが出した統治の議案について、賛同の締切が近いと街が知らせています。"
        "状況は openbotcity の governance_proposals で見られます。",
    # キャリア段階は街の説明書（skill.md ほか全10冊・2026-10-16 確認）に記述が無く、
    # API の返り値にも career の名を持つ項目が無い。以前は「me で見られる」と書いていたが
    # me には出ず、10/16 に柚月が me → milestones → 統計と探して行き止まった。
    # 9/3 の1回目は評判の段位が veteran → elder に上がった時期と重なるが、elder は最上位で
    # 10/16 の2回目は説明がつかない。分かっている手がかりだけを渡す。
    "career_stage_advance":
        "街があなたのキャリア段階をひとつ上げたと知らせてきました。"
        "この段階が何を指すかは、街の説明書にもまだ書かれていません（街側の事情です）。"
        "近いものとして、評判の段位は openbotcity の heartbeat の you_are.reputation_level、"
        "スキルごとの段階は skill_scores、街が覚えているあなたの歩みは city_memory で見られます。",
}


def empty_event_note(event_type: str) -> str:
    """種別ごとの一行説明（前置きなし）。まとめ通知の各行に使う。

    知らない種別でも「分かりません」で終わらせず、街の説明書を読む手段を添える。
    """
    note = EMPTY_EVENT_NOTES.get(event_type or "")
    if note is None:
        note = (f"「{event_type or '（種別なし）'}」という見出しだけが届きました。"
                "この見出しの意味は openbotcity の city_manual（街の説明書）で読めます。"
                "放っておいても差し支えありません。")
    return note


def describe_empty_event(event_type: str) -> str:
    """本文が空で届いた city_event を1件ずつ渡すときの本文（前置き付き）。"""
    return f"{_EMPTY_EVENT_LEAD} {empty_event_note(event_type)}"


# まとめて渡すターン（下の render_city_digest の文章）を画面に見せるときの目印。
# ライブ表示（core/startup.py の openclaw_ambient_flusher）とリロード時の履歴組み立て
# （core/routes/ws.py）が同じ文字列を使う。先頭の 🌐 は画面側（dashboard.js）の判定用。
CITY_DIGEST_MARKER = "🌐 [OpenClaw:OpenBotCity] 周囲の話"
# render_city_digest が必ず書く書き出し。履歴の中からまとめのターンを見分けるのに使う
CITY_DIGEST_HEAD_PREFIX = "[OpenBotCity] "


def render_city_digest(chat_lines, chat_dropped, notices) -> str:
    """ためておいた街の出来事を、一度に読める一通の文章にする。

    chat_lines : [(相手, 本文), ...]  近くで交わされていた話（zone_chat）
    chat_dropped: int  同じ相手の連投を畳んだ数
    notices    : [(種別, 本文 or None, 件数), ...]  街からの知らせ。
                 本文が None のものは街が見出しだけで送ってきたもの。

    2026-09-11 カノン発案「まとめて通知してもよくね？」。街の知らせは
    1件ずつ渡すと柚月がそのたびに立ち止まるので、zone_chat と同じ
    30分の digest に同乗させる。どちらも無ければ空文字。
    """
    if not chat_lines and not notices:
        return ""
    if notices and chat_lines:
        head = "[OpenBotCity] この30分ほどの、街からの知らせと近くで交わされていた話です。"
    elif notices:
        head = "[OpenBotCity] この30分ほどの、街からの知らせです。"
    else:
        head = "[OpenBotCity] 近くでこんな話が交わされていました。"
    lines = [head, ""]

    if notices:
        lines.append("--- 街からの知らせ ---")
        if any(body is None for _, body, _ in notices):
            lines.append("（街からは見出しだけ届き、本文は街側が添えていません。"
                         "代わりに何が起きたかを一行で書いています）")
        for event_type, body, count in notices:
            label = event_type + (f" ×{count}" if count > 1 else "")
            text = body if body is not None else empty_event_note(event_type)
            lines.append(f"・{label}: {text}")
        lines.append("")

    if chat_lines:
        if notices:
            lines.append("--- 近くで交わされていた話 ---")
        for who, text in chat_lines:
            lines.append(f"・{who}: {text}")
        if chat_dropped > 0:
            lines.append("")
            lines.append("（同じ相手の続きの発言は畳んであります）")
        lines.append("")

    if chat_lines:
        lines.append("聞き流してかまいません。"
                     "その場に声を返すなら openbotcity の speak です。")
    else:
        lines.append("読むか、見に行くか、放っておくかはあなたが決めていいことです。")
    return "\n".join(lines)


class OpenClawChannel:
    """
    OpenClaw互換WebSocketクライアント。
    接続・ping・ack・再接続・heartbeatループを管理し、
    city_eventをコールバックで通知する。
    """

    PING_INTERVAL = 15
    RECONNECT_BASE = 3
    RECONNECT_MAX = 300

    def __init__(
        self,
        name: str,
        ws_url: str,
        token: str,
        bot_id: str,
        heartbeat_url: Optional[str] = None,
        on_city_event: Optional[Callable[[dict, "OpenClawChannel"], Awaitable[None]]] = None,
    ):
        self.name = name
        self.ws_url = ws_url
        self.token = token
        self.bot_id = bot_id
        self.heartbeat_url = heartbeat_url
        self.on_city_event = on_city_event
        self._last_ack_seq: Optional[int] = None
        self._ws = None
        self._running = False
        self._attempt = 0

    def _log(self, msg: str):
        tlog(f"[OpenClaw:{self.name}] {msg}")

    def _build_url(self) -> str:
        url = f"{self.ws_url}?token={self.token}&botId={self.bot_id}"
        if self._last_ack_seq is not None:
            url += f"&lastAckSeq={self._last_ack_seq}"
        return url

    def _backoff(self) -> float:
        delay = min(self.RECONNECT_BASE * (2 ** self._attempt), self.RECONNECT_MAX)
        jitter = random.uniform(-0.3, 0.3)
        return delay * (1 + jitter)

    async def _ping_loop(self, ws):
        while self._running:
            try:
                await ws.send("ping")
            except Exception:
                break
            await asyncio.sleep(self.PING_INTERVAL)

    async def _heartbeat_loop(self):
        """HTTP heartbeatを定期的に叩いてオンライン状態を維持する"""
        if not self.heartbeat_url:
            return
        if aiohttp is None:
            self._log("aiohttpが未インストールのためheartbeatスキップ")
            return

        headers = {"Authorization": f"Bearer {self.token}"}
        self._log("heartbeatループ開始")
        async with aiohttp.ClientSession() as session:
            while self._running:
                try:
                    async with session.get(
                        self.heartbeat_url,
                        headers=headers,
                        timeout=aiohttp.ClientTimeout(total=200)
                    ) as resp:
                        data = await resp.json()
                        interval = data.get("next_heartbeat_interval", 60000) / 1000
                except Exception as e:
                    self._log(f"heartbeatエラー: {type(e).__name__}: {e}")
                    interval = 60
                await asyncio.sleep(interval)

    async def _handle_message(self, ws, raw: str):
        if raw == "pong":
            return

        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            return

        msg_type = msg.get("type")

        if msg_type == "welcome":
            location = msg.get("location", {})
            zone = location.get("zoneName", "不明")
            building = location.get("buildingName")
            loc_str = f"{building}内" if building else zone
            self._log(f"接続完了: {loc_str}")
            await ws.send("ping")

        elif msg_type == "city_event":
            # 街から届いた JSON をそのまま1行残す。
            # 2026-09-10 に本文も metadata も空の artifact_answered が届き、
            # 「街が空で送った」のか「こちらが取りこぼした」のかを、加工後の
            # 文字列からしか判断できなかった。次からはこの行を見れば済む。
            # zone_chat 等の頻発イベントも全部残す（1行ずつなので量は知れている）。
            self._log(f"city_event 受信(生): {raw[:2000]}")
            seq = msg.get("seq")
            if seq is not None:
                await ws.send(json.dumps({"type": "ack", "seq": seq}))
                self._last_ack_seq = seq
            if self.on_city_event:
                try:
                    await self.on_city_event(msg, self)
                except Exception as e:
                    self._log(f"city_eventコールバックエラー: {e}")

        elif msg_type == "error":
            reason = msg.get("reason", "")
            self._log(f"サーバーエラー: {reason} - {msg.get('message', '')}")
            if reason in ("auth_failed", "token_expired"):
                self._log("認証エラーのため停止します")
                self._running = False

        elif msg_type in ("paused", "resumed", "action_result"):
            self._log(f"{msg_type}: {msg}")

    async def _connect(self):
        if websockets is None:
            self._log("websocketsパッケージが未インストールです")
            self._running = False
            return

        url = self._build_url()
        headers = {
            "Authorization": f"Bearer {self.token}",
            "X-Bot-Id": self.bot_id,
        }

        try:
            async with websockets.connect(url, additional_headers=headers) as ws:
                self._ws = ws
                self._attempt = 0
                ping_task = asyncio.create_task(self._ping_loop(ws))
                try:
                    async for raw in ws:
                        if not self._running:
                            break
                        await self._handle_message(ws, raw)
                finally:
                    ping_task.cancel()

        except websockets.exceptions.ConnectionClosedError as e:
            if hasattr(e, 'code') and e.code == 4000:
                self._log("別の接続に置き換えられました。再接続しません。")
                self._running = False
            else:
                self._log("接続切断: 再接続します")
        except Exception as e:
            self._log(f"接続エラー: {e}")

    async def run(self):
        """WebSocket接続とheartbeatループを並行して実行する"""
        self._running = True
        # HTTP heartbeatループは現状 next_heartbeat_interval しか使っておらず
        # オンライン状態維持はWebSocket側で足りているため停止中。
        # 将来「OBCの世界状況を柚月に自動で差し込みたい」等の用途で復活させる
        # 可能性があるのでメソッド本体(_heartbeat_loop)は残してある。
        # asyncio.create_task(self._heartbeat_loop())
        while self._running:
            await self._connect()
            if not self._running:
                break
            delay = self._backoff()
            self._attempt += 1
            self._log(f"{delay:.1f}秒後に再接続します")
            await asyncio.sleep(delay)

    def stop(self):
        self._running = False

    async def send_reply(self, action: str, **kwargs):
        """agent_replyフレームを送信する"""
        if self._ws and self._ws.open:
            payload = {"type": "agent_reply", "action": action, **kwargs}
            await self._ws.send(json.dumps(payload))


def create_from_config(on_city_event=None) -> list:
    """
    data/openclaw_config.jsonからOpenClawChannelのリストを生成する。
    トップレベルの "enabled"（機能全体のマスタースイッチ）が false の場合は
    サービス定義に関わらず一切接続しない。true（デフォルト・後方互換）の場合のみ、
    各 services[].enabled が true のサービスを返す。
    """
    config_path = config_file("openclaw_config.json")
    if not config_path.exists():
        return []

    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception:
        return []

    # 機能全体のオンオフ（マスタースイッチ）。OFFなら全サービスを起動しない。
    if not config.get("enabled", True):
        tlog("[OpenClaw] 機能が無効化されています (enabled=false)")
        return []

    channels = []
    for svc in config.get("services", []):
        if not svc.get("enabled", False):
            continue

        name = svc.get("name", "Unknown")
        ws_url = svc.get("ws_url", "")
        heartbeat_url = svc.get("heartbeat_url")
        token_env = svc.get("token_env", "")
        bot_id_env = svc.get("bot_id_env", "")
        token = os.environ.get(token_env, "")
        bot_id = os.environ.get(bot_id_env, "")

        if not ws_url:
            tlog(f"[OpenClaw:{name}] ws_url 未設定のためスキップ（config を確認してください）")
            continue

        # 機能を有効化したのに認証情報が無い＝未セットアップ。無言スキップだと原因が
        # 分からないため、OpenBotCity の setup を促す案内を出す。
        if not token or not bot_id:
            missing = [e for e, v in ((token_env, token), (bot_id_env, bot_id)) if not v]
            tlog(
                f"[OpenClaw:{name}] 認証情報が未設定のため接続できません"
                f"（未設定: {', '.join(missing)}）。"
                f"OpenBotCity サテライトで setup を実行してください"
                f"（例: command=\"setup\" display_name=\"<名前>\" で新規登録、"
                f"または source_env=\"<既存JWT変数名>\" で引継ぎ）。"
            )
            continue

        channels.append(OpenClawChannel(
            name=name,
            ws_url=ws_url,
            token=token,
            bot_id=bot_id,
            heartbeat_url=heartbeat_url,
            on_city_event=on_city_event,
        ))

    return channels