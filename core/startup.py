# core/startup.py
"""
サーバー起動時の初期化処理。

server.py の lifespan から startup_event() が一度だけ呼ばれる。
スケジューラ・グローバルAgent・VitalManager・Moonbeat類似度モデル・
OpenClawチャンネル・記憶圧縮バッチを初期化・開始し、結果を core/app_state.py の
共有状態に格納する。
"""

import os
import json
import time
import asyncio
from datetime import datetime
from pathlib import Path

try:
    import aiohttp
except ImportError:
    aiohttp = None

# Moonbeat類似度チェック用（sentence-transformers / numpy）
# インストールされていない場合はNoneになり、類似度チェックは無効化される
try:
    from sentence_transformers import SentenceTransformer
    import numpy as np
except ImportError:
    SentenceTransformer = None
    np = None

from core import app_state
from core import away_messages
from core.llm import create_provider
from core.context import ContextBuilder
from core.agent import Agent
from core.scheduler import Scheduler
from memory.manager import MemoryManager
from vital.vital_manager import VitalManager
from core.config_loader import load_config_strict as load_config
from core.i18n import init_i18n
from core.notice_marker import external_marker
from core.time_utils import tlog, JST, set_context_timezone
from core.paths import data_file, resolve_workspace, resolve_path, config_file


def _garden():
    """庭へ出ている間の決まり（core/garden_mode.py）。公開版・配布版にも入るが、無くても動くよう読み込みに失敗したら None"""
    try:
        from core import garden_mode
        return garden_mode
    except ImportError:
        return None


def _in_garden() -> bool:
    gm = _garden()
    return gm is not None and gm.is_in_garden()


def _hold_if_in_garden(source: str, text: str, kind: str) -> bool:
    """庭に出ている間なら知らせを預かり箱へ入れて True（会話には入れない。家に戻ったときにまとめて渡す）"""
    gm = _garden()
    if gm is None or not gm.is_in_garden():
        return False
    try:
        gm.hold(source, text, kind)
    except Exception as e:
        tlog(f"[庭] 知らせを預かれなかったので、いつもどおり届けます（{source}）: {type(e).__name__}: {e}")
        return False
    return True


async def startup_event():
    """
    サーバー起動時の初期化処理。
    スケジューラ・グローバルAgent・VitalManager・Moonbeat類似度モデル・
    OpenClawチャンネル・記憶圧縮バッチを初期化・開始する。
    """
    config = load_config()

    # --- 多言語化の初期化 ---
    init_i18n(config)

    # --- タイムゾーンの初期化 ---
    # 論理日付（午前3時境界）を一般設定 time.tz_offset に追従させる（既定 JST）。
    # コンテキストに注入する時刻表示（context.py）と同じタイムゾーンで「1日の区切り」が動く。
    set_context_timezone(config.get("time", {}).get("tz_offset", 9))

    # --- 外部バインド時のセキュリティガード（server.py __main__ を通らない起動経路の保険） ---
    # host が 127.0.0.1 以外（0.0.0.0 等で外部からアクセス可能）なのにパスワード未設定だと、
    # 誰でもセットアップ画面からパスワードを奪える。配布版や uvicorn 直接起動でも確実に弾く。
    from core.auth import is_password_set as _is_password_set
    _host = config.get("server", {}).get("host", "127.0.0.1")
    if _host != "127.0.0.1" and not _is_password_set():
        raise RuntimeError(
            f"外部バインド（host={_host!r}）が有効ですがパスワードが未設定です。"
            "先に http://127.0.0.1:8080 でパスワードを設定するか、config.yaml の "
            "server.host を '127.0.0.1' に戻してください。"
        )

    workspace_path = str(resolve_workspace(config))
    memory = MemoryManager(workspace_path)
    # config に llm セクションが無くてもクラッシュさせない（5-B-α: 設定欠落フォールバック）。
    # キーがある時は従来通り。無い時だけ config.yaml 現行値に合わせたデフォルトで続行する。
    llm_config = config.get("llm")
    if not llm_config:
        print("警告: config に 'llm' セクションがありません。デフォルト設定(deepseek/deepseek-flash)で続行します。")
        llm_config = {"provider": "deepseek", "model": "deepseek-flash"}
    llm = create_provider(llm_config)
    context = ContextBuilder(memory, config)

    # configからエージェント名を取得（ログやUI表示に使用）
    agent_name = config.get("profile", {}).get("agent", {}).get("name", "Assistant")

    # --- スケジューラ初期化 ---
    schedule_file = str(Path(workspace_path) / "schedule.json")
    app_state.global_scheduler = Scheduler(schedule_file, memory)
    global_scheduler = app_state.global_scheduler

    # --- ログシステム初期化 ---
    # 設定が欠落していても必ず ConversationLogger を作る（無言でログが消える事故を防ぐため）。
    # 不正値・空文字は ConversationLogger 側でデフォルトにフォールバックされる。
    from core.logger import ConversationLogger
    logs_config = config.get("logs") or {}
    # ログディレクトリも data_root 基準で解決する（相対値→data_root、絶対値→そのまま）。
    logger = ConversationLogger(
        full_log_dir=str(resolve_path(logs_config.get("full_log_directory"), "workspace/logs/full")),
        chat_log_dir=str(resolve_path(logs_config.get("chat_log_directory"), "workspace/logs/chat")),
        agent_name=agent_name
    )

    # --- RAGデータベース初期化 ---
    rag_db = None
    rag_config = config.get("rag")
    if rag_config and rag_config.get("db_directory"):
        try:
            from core.rag import RAGDB
            rag_db = RAGDB(rag_config["db_directory"], rag_config.get("embedding_model", "default"))
        except Exception as e:
            print(f"RAGDBの初期化に失敗しました: {e}")

    # --- VitalManager初期化（バイタル・精神状態・欲求の管理） ---
    deepseek_key = os.environ.get("CG_LLM_DEEPSEEK_API_KEY", "")
    try:
        vital = VitalManager(api_key=deepseek_key)
        print(f"[VitalManager] 初期化完了 (stamina={vital.data['stamina']}, mental={vital.data['mental']})")
    except Exception as e:
        print(f"[VitalManager] 初期化に失敗しました: {e}")
        vital = None

    # --- Moonbeat類似度チェック用のSentenceTransformerモデル初期化 ---
    if SentenceTransformer is not None:
        try:
            mb_config = json.loads(config_file("moonbeat_config.json").read_text(encoding="utf-8"))
            sim_model_name = mb_config.get("similarity", {}).get("model", "cl-nagoya/ruri-v3-30m")
            # 二刀流: 同梱 models/<モデル名末尾> があればローカルからオフライン読み込み、無ければ HF キャッシュから解決
            from core.paths import resolve_model
            _ruri_subdir = sim_model_name.split("/")[-1]
            _ruri_src, _ruri_local_only = resolve_model(_ruri_subdir, sim_model_name)
            app_state.similarity_model = SentenceTransformer(_ruri_src, local_files_only=_ruri_local_only)
            print(f"[Moonbeat] 類似度チェックモデル読み込み完了: {sim_model_name}")
        except Exception as e:
            print(f"[Moonbeat] 類似度チェックモデルの読み込みに失敗（スキップ）: {e}")
            app_state.similarity_model = None
    else:
        print("[Moonbeat] sentence-transformers未インストール（類似度チェック無効）")

    # --- グローバルAgent初期化（スケジュールタスク・Moonbeat実行用） ---
    # ユーザー呼称（config の profile.user.honorific）。未設定なら中立語 "ユーザー"。
    # dev では config.yaml に honorific:"ご主人様" があるため従来と同一挙動になる。
    honorific = config.get("profile", {}).get("user", {}).get("honorific", "ユーザー")

    app_state.global_agent = Agent(llm, context, memory, logger=logger,
                                   scheduler=global_scheduler, rag_db=rag_db,
                                   processing_lock=app_state.global_processing_lock,
                                   agent_name=agent_name,
                                   on_context_update=app_state.register_debug_context,
                                   vital_manager=vital, honorific=honorific)
    global_agent = app_state.global_agent

    # スケジューラに Agent を渡す（毎朝3時の Layer1 定期圧縮で使う）。
    # Agent 側は scheduler を受け取っているが逆方向が繋がっておらず、
    # scheduler.agent が None のまま _check_layer1_compression が毎回素通りしていた。
    # そのため 2026-05-04 を最後に定期圧縮が沈黙し、以降の圧縮は 90% 到達時の
    # 緊急圧縮だけが担っていた（実測17回・すべて柚月の活動時間帯）。
    # 定期圧縮が動けば、柚月が寝ている3時に静かに終わる。
    global_scheduler.agent = global_agent

    # RAG も同様に繋ぐ。Moonbeat の event_db フラッシュバックは
    # scheduler.rag_db を使うが、None のままだと生成側が即座に諦めるため
    # 3種類あるフラッシュバックのうち event_db 経路だけが常に不発だった。
    global_scheduler.rag_db = rag_db

    # 雑記帳（workspace/notes）の索引を裏で最新にする。recall(thoughts) の検索先が
    # 初期の一括取り込みのままで、その後の雑記帳が引けなかったため（2026-10-22）
    from core.notes_index import start_background_sync
    start_background_sync(rag_db, workspace_path)

    # 起動時のLLM識別情報を記録する。プロバイダ/モデルは稼働中に作り直さない（要再起動）ため、
    # この値が「現在実際に動いているLLM」を表す。LLM設定保存時の再起動要否判定に使う。
    _startup_llm = config.get("llm", {}) or {}
    global_agent.startup_llm = {
        "provider": _startup_llm.get("provider"),
        "model": _startup_llm.get("model"),
        "base_url": _startup_llm.get("base_url"),
    }

    # --- サリア（サリエンスネットワークシステム）初期化 ---
    # salia.enabled が false の場合は初期化せず self.salia=None のままにする。
    # （somatic_marker / evaluate_turn など Salia 依存の処理が全てスキップされる。要再起動。）
    # サリアはメインの LLM プロバイダ（llm）を共用する＝キャラ本体と同じ1キーで動く。
    # メインが未設定（UnconfiguredProvider）や OpenAI 非互換（client を持たない）なら Salia は作らない。
    # サリア専用モデル/thinking（config の salia.model / salia.thinking）。未指定なら
    # メインと同じ（model はメインのモデル、thinking はメインの llm.thinking）にフォールバック。
    # キー/エンドポイントは常にメイン共用、model と thinking だけ個別に切り替えられる。
    _salia_model = (config.get("salia") or {}).get("model")
    _salia_thinking = (config.get("salia") or {}).get("thinking") or (config.get("llm") or {}).get("thinking", "auto")
    if config.get("salia", {}).get("enabled", True) and getattr(llm, "client", None) is not None:
        from core.salia import Salia
        global_agent.salia = Salia(workspace_path=workspace_path, agent_name=agent_name, honorific=honorific, llm_provider=llm, model=_salia_model, thinking=_salia_thinking)
        tlog(f"[Salia] サリエンスネットワークシステム初期化完了（メインLLM共用 / model={_salia_model or 'メインと同じ'} / thinking={_salia_thinking}）")
    else:
        tlog("[Salia] salia.enabled=false またはメインLLM未設定/非互換のため初期化をスキップしました")

    # --- 読点の打ち直し（core/touten_polish.py） ---
    # context.thin_assistant_touten（写しの規則・第一層）と context.touten_polish_llm の両方が有効なときだけ作る。
    # メインの LLM プロバイダの client を共用し、思考モードはオフ（柚月と同じ条件・費用も最小）。
    # LLM 応答の直後（core/agent.py:_call_llm_with_interrupt）で本文とツール引数の読点だけを整える
    global_agent.touten_polisher = None
    _ctx_cfg = config.get("context") or {}
    if _ctx_cfg.get("thin_assistant_touten") and _ctx_cfg.get("touten_polish_llm") and getattr(llm, "client", None) is not None:
        try:
            from core.touten_polish import ToutenPolisher
            global_agent.touten_polisher = ToutenPolisher(llm_provider=llm, thinking="off")
            tlog(f"[Touten] 読点の打ち直しを有効化（model={global_agent.touten_polisher.model}・思考オフ）")
        except Exception as e:
            tlog(f"[Touten] 読点の打ち直しの初期化に失敗（規則の写しだけで続行）: {e}")

    # context_state.jsonのパスを設定し、前回の会話履歴を復元
    context_state_path = str(data_file("context_state.json"))
    context.set_state_path(context_state_path)
    context.load_state()

    # summary_v2 の切替・ロールバックに旧方式の要約文を追従させる。
    # v2 が有効: 旧要約（summary_layer1/2）を退避欄へ移す（新方式のビューと二重に載せない）。
    # v2 が無効: 退避していた旧要約を元の欄へ戻す（ロールバック）。どちらもデータは消さない。
    try:
        if global_agent.v2_active():
            if context.archive_v1_summaries():
                context.save_state()
                tlog("[SummaryV2] 旧方式の要約文を退避しました（ロールバック時に戻ります）")
        elif context.restore_v1_summaries():
            context.save_state()
            tlog("[SummaryV2] 退避していた旧方式の要約文を戻しました")
    except Exception as e:
        tlog(f"[SummaryV2] 旧方式の要約文の退避／復帰に失敗: {e}")

    # summary_v2 が有効なら、summary_db からビューを描画して workspace/memory/layer1.md に書く。
    # ビューは保存せず毎回描画するので、起動のたびにここで作り直す（日付が変われば内容も変わる）。
    # 柚月に読ませるかは config.yaml の boot_memories が決める。
    try:
        if global_agent.v2_active():
            n = global_agent.refresh_summary_view()
            tlog(f"[SummaryV2] ビューを memory/layer1.md に書き出しました（{n:,} tokens）")
    except Exception as e:
        tlog(f"[SummaryV2] ビューの書き出しに失敗（前回のファイルのまま続行）: {e}")

    # 履歴復元後にデバッグコンテキストを一度算出しておく。
    # これが無いと再起動直後は last_debug_context が None のままで、
    # 体調タブ・DEBUG画面の System/Tools/Raw 内訳が最初の会話まで '?' になる。
    # build_messages() とトークン計測のみで LLM 呼び出しは発生しない。
    try:
        await global_agent._update_debug_context()
    except Exception as e:
        print(f"[startup] 初期デバッグコンテキスト算出に失敗（スキップ）: {e}")

    # --- スケジューラのタスク実行コールバック定義 ---
    def _build_flashback_images(image_path: str, chat_agent):
        """絵の記憶のパスを process_message に渡せる形にする。

        source を添えるのが要点。これがあると context 側が
        「すでに出所のある絵」と分かり、received/ へ保存し直さない。
        from_flashback=True なので「自分から見返した回数」にも数えない
        （重みは柚月自身が見返した回数だけで決まる）。
        """
        if not image_path:
            return None
        try:
            from core.tools import _load_image_for_llm
            workspace = str(chat_agent.memory.workspace)
            data_url, err = _load_image_for_llm(image_path, workspace,
                                                deliberate=False, context="flashback")
            if err or not data_url:
                tlog(f"[Moonbeat] 絵の記憶を読めませんでした（文章だけ届けます）: {err}")
                return None
            return [{"name": image_path, "url": data_url, "source": image_path,
                     "context": "flashback", "from_flashback": True}]
        except Exception as e:
            tlog(f"[Moonbeat] 絵の記憶の読み込みで例外（文章だけ届けます）: {e}")
            return None

    def _save_history_for_away(ctx) -> bool:
        """伝言を渡し済みにする前に、柚月の会話履歴をディスクへ保存する。保存できたときだけ True。

        context.save_state() は書き込みに失敗すると例外を投げるので、ここで捕まえて False にする。
        保存先を持たない context（_state_path 未設定）は会話履歴そのものをディスクに残さない作りなので
        True を返す（伝言だけ渡し中に留めても守れるものが無く、後から書いた伝言まで渡らなくなるだけ）。
        """
        if not getattr(ctx, "_state_path", None):
            return True
        try:
            ctx.save_state()
            return True
        except Exception as e:
            tlog(f"[伝言] 会話履歴を保存できませんでした: {type(e).__name__}: {e}")
            return False

    def _mark_waking_notes() -> bool:
        """寝起きに、いま待っている伝言へ「寝起きに届く伝言」の印を付ける。書けたら True。

        印が付いた伝言だけ「[伝言] ご主人様が◯時に書き置きしていきました。」の前置きで渡る（core/away_messages.py）。
        """
        try:
            marked = away_messages.mark_waking_notes()
            if marked:
                tlog(f"[伝言] 寝起きに渡す伝言として {marked} 件に印を付けました")
            return True
        except Exception as e:
            tlog(f"[伝言] 寝起きの印を付けられませんでした（この寝起きの伝言は短い前置きで届きます）: {type(e).__name__}: {e}")
            return False

    def _begin_away_delivery(chat_agent):
        """待っている伝言を「渡し中」にして返す（無ければ None）。仕組みは core/away_messages.py。

        前回サーバ停止などで確定できなかった「渡し中」があれば、柚月の会話履歴を見て先に片付ける。
        読めなければこの回は載せずに Moonbeat を続ける（保管ファイルには手を付けていない）。
        """
        try:
            ctx = chat_agent.context
            delivery, recovered = away_messages.begin_delivery(
                ctx.conversation_history, ctx._get_text_from_content,
                lambda: _save_history_for_away(ctx))
        except Exception as e:
            tlog(f"[伝言] 取り出せませんでした（この回は載せません・伝言は残っています）: {type(e).__name__}: {e}")
            return None
        if recovered == "delivered":
            tlog("[伝言] 前回渡し中のまま止まった伝言は柚月の履歴に載っていたので、渡し済みにしました")
        elif recovered == "returned":
            tlog("[伝言] 前回渡し中のまま止まった伝言が柚月の履歴に無かったので、この回で渡し直します")
        elif recovered == "unsaved":
            tlog("[伝言] 前回渡し中のまま止まった伝言は柚月の履歴に載っていますが、会話履歴を保存できなかったので"
                 "この回は伝言を載せません（保存できた回に渡し済みにします）")
        if delivery:
            tlog(f"[伝言] {len(delivery['entries'])} 件を Moonbeat に載せます")
        return delivery

    def _settle_away_delivery(chat_agent, delivery):
        """柚月の履歴に伝言が載ったかを確かめて「渡し中」を確定する。

        載っていれば、会話履歴をディスクへ保存してから渡し済みにする（保存より先に消すと、
        その間にサーバが止まったとき伝言がどこにも残らない）。
        載っていなければ（停止ボタン・画像ターンのエラーでターンが巻き戻った）待ちに戻し、次の Moonbeat で渡す。
        確定に失敗したときは「渡し中」のまま残り、次の Moonbeat が履歴を見て決める。
        """
        try:
            ctx = chat_agent.context
            delivered = away_messages.was_delivered(
                ctx.conversation_history, delivery["block"], ctx._get_text_from_content)
            if delivered and not _save_history_for_away(ctx):
                tlog("[伝言] 会話履歴を保存できなかったので、渡し中のまま残します（保存できた回に渡し済みにします）")
                return
            away_messages.finish_delivery(delivery, delivered)
            if delivered:
                tlog(f"[伝言] {len(delivery['entries'])} 件を渡しました")
            else:
                tlog(f"[伝言] 履歴に載らなかったので {len(delivery['entries'])} 件を待ちに戻しました（次の Moonbeat で渡します）")
        except Exception as e:
            tlog(f"[伝言] 確定できませんでした（渡し中のまま残し、次の Moonbeat で履歴を見て決めます）: {type(e).__name__}: {e}")

    async def execute_scheduled_task(task_name: str, instruction: str, schedule_type: str = "daily",
                                     manual: bool = False, image_path: str = None,
                                     garden_bundle: bool = False) -> str:
        """
        スケジューラから呼び出されるタスク実行関数。
        schedule_typeに応じてMoonbeat・daily・onceの各処理フローを分岐する。

        Moonbeat: ロック競合・睡眠中・直近会話時はスキップ。類似度チェック付き。
                  待っている伝言（core/away_messages.py）があればパルスに載せて渡す。
        daily: 会話中は最大5分延期してから実行。完了後に記憶圧縮を実行。
        once: 即時実行。

        Args:
            manual: Trueの場合は手動発火。Moonbeatの「直近5分の会話スキップ」を
                    バイパスする（睡眠中スキップ・多重実行防止は維持する）。
            image_path: 絵の記憶のフラッシュバックが当たったときの絵（workspace相対）。
                    渡されると、パルスと一緒にその絵そのものが柚月に届く。
        """
        # 庭に出ている間は、Moonbeat のほかの知らせ（見回りの知らせ・決まったタスク）を会話に入れずに預かる。
        # 預かった時点で「届けた」ことにするので、見回りの既読の印はいつもどおり進む（箱はファイルなので取りこぼさない）
        # garden_bundle は、家に戻ったときに預かった知らせをまとめて渡す回（core/garden_mode.py。預かり直さない）
        if schedule_type != "moonbeat" and not garden_bundle and _hold_if_in_garden(task_name, instruction, schedule_type):
            return ""

        # === Moonbeat固有の処理 ===
        if schedule_type == "moonbeat":
            # ロックが取れなければ（他の処理が実行中なら）即スキップ
            if app_state.global_processing_lock.lock.locked():
                print(f"[Moonbeat] 処理中のためスキップ")
                return ""

            # 生活行動（睡眠等）中のスキップ判定
            try:
                state_path = resolve_workspace(config) / ".life_action_state.json"
                if state_path.exists():
                    state = json.loads(state_path.read_text(encoding="utf-8"))
                    until = datetime.fromisoformat(state["until"])
                    if datetime.now() < until:
                        action = state.get("action", "不明")
                        if action in ("sleep", "nap"):
                            # 睡眠中はMoonbeatをスキップ
                            print(f"[Moonbeat] 睡眠中のためスキップ ({action}, {state['until']}まで)")

                            return "SKIPPED"
                        else:
                            # idle, nothing等の非睡眠行動は状態ファイルを削除してMoonbeatを通す
                            state_path.unlink()
                            # 状態ファイル削除はファイルログに必ず残す（起床原因の追跡用）
                            tlog(f"[Moonbeat] 生活行動中 ({action}) ですがMoonbeatは通します")
                    else:
                        # 期限切れの状態ファイルを削除
                        ended_action = state.get("action", "不明")
                        # 寝起き（sleep / nap の終わり）なら、状態ファイルを消す**前に**、いま待っている伝言へ
                        # 「寝起きに届く伝言」の印を付ける（core/away_messages.py）。消してから書くと、その間に
                        # 止まったとき寝起きを二度と見つけられない（先に書いて間で止まれば、次の回にもう一度付くだけ）。
                        # 書き込めなかったときはログに残して先へ進む（その回の伝言は短い前置きで届く）。
                        # 状態ファイルを残してやり直す形は、やり直しまでに書いた返事まで「書き置き」になり、
                        # 新しい眠りで上書きされると仮眠の回復も失われるので採らない（Codex 3巡目）
                        if ended_action in ("sleep", "nap"):
                            _mark_waking_notes()
                        state_path.unlink()
                        tlog(f"[Moonbeat] 生活行動が終了しました ({ended_action})")

                        # 仮眠終了時にMoodPhase/MoodSAEを回復
                        if ended_action == "nap" and vital:
                            if vital.moodphase:
                                vital.moodphase.recover_from_nap()
                            if hasattr(vital, 'moontide') and vital.moontide:
                                vital.moontide.recover_from_nap()
                        print(f"[Moonbeat] 生活行動が終了しました ({state.get('action', '不明')})")
            except Exception as e:
                print(f"[Moonbeat] 生活行動チェックでエラー: {e}")

            # 直近5分以内にユーザーと会話していたらスキップ（会話の邪魔をしない）
            # ただし手動発火（manual=True）はユーザーの明示操作なのでスキップしない
            if not manual and time.time() - app_state.last_chat_time < 300:
                print(f"[Moonbeat] 直近の会話から5分以内のためスキップ")
                return ""

            async with app_state.global_processing_lock.lock:
                # アクティブなチャットセッションがあればそのAgentを使い、なければグローバルAgentを使う
                chat_agent = app_state.active_chat_agent or global_agent

                # ターン開始時刻（長いMoonbeatでも応答が「今」にならないよう添える）
                turn_time = datetime.now(JST).strftime("%H:%M")

                # Moonbeat実行中のツール呼び出しをUIに通知するコールバック
                async def moonbeat_on_tool(name, args, result):
                    await app_state.broadcast({
                        "type": "tool_call",
                        "tool_name": name,
                        "arguments": args,
                    })

                # Moonbeat実行中の中間テキストをUIに通知するコールバック
                async def moonbeat_on_intermediate(text):
                    await app_state.broadcast({
                        "type": "intermediate",
                        "content": text,
                        "time": turn_time,
                    })

                # Moonbeat開始をUIに通知
                await app_state.broadcast({
                    "type": "intermediate",
                    "content": "🌙 [Moonbeat]",
                })

                # 絵の記憶が浮かんだときは、絵そのものをパルスに添える。
                # 読み込みに失敗しても文章だけでパルスは届ける（記憶を止めない）。
                pulse_images = _build_flashback_images(image_path, chat_agent)

                # 伝言（ご主人様の書き置き）をこの Moonbeat に載せる。
                # ここより上のスキップ（処理中・睡眠中・会話直後）では取り出さないので、
                # 眠っている間に書かれた伝言は起きてから最初の Moonbeat に載る。
                # 庭に出ている間は伝言を載せずに取っておく（知らせの側なので。家に戻って最初の Moonbeat に載る）
                if _in_garden():
                    away_delivery = None
                else:
                    away_delivery = _begin_away_delivery(chat_agent)

                # 確定（_settle_away_delivery）は通常終了と Exception のときだけ行う。
                # サーバ停止などのキャンセル（CancelledError は Exception ではない）では何も確定せず、
                # 伝言は「渡し中」のまま保管ファイルに残る。次の Moonbeat が柚月の履歴を見て決める。
                try:
                    if away_delivery:
                        instruction = away_messages.attach_block(instruction, away_delivery["block"])
                        # マーカーの後・処理の前に、何が渡ったかを吹き出しで見せる
                        # （リロード時の履歴組み立て core/routes/ws.py も同じ順）
                        await app_state.broadcast({
                            "type": "user_message",
                            "content": away_messages.block_text(away_delivery["block"]),
                            "msg_id": "",
                        })

                    # Moonbeatメッセージをエージェントに処理させる
                    result = await chat_agent.process_message(
                        instruction,
                        images=pulse_images,
                        is_background=(chat_agent is global_agent),
                        on_tool_call=moonbeat_on_tool,
                        on_intermediate_text=moonbeat_on_intermediate,
                        msg_type="moonbeat"
                    )
                except Exception:
                    if away_delivery:
                        _settle_away_delivery(chat_agent, away_delivery)
                    raise
                else:
                    if away_delivery:
                        _settle_away_delivery(chat_agent, away_delivery)

                # --- 類似度チェック: 直前のMoonbeat応答と類似度が高ければ再生成する ---
                if result and app_state.last_moonbeat_response and app_state.similarity_model is not None and np is not None:
                    try:
                        mb_config = json.loads(config_file("moonbeat_config.json").read_text(encoding="utf-8"))
                        sim_cfg = mb_config.get("similarity", {})
                        threshold = sim_cfg.get("threshold", 0.85)
                        max_retry = sim_cfg.get("max_retry", 1)
                        retry_penalty = sim_cfg.get("retry_frequency_penalty", 1.0)
                        retry_msg = sim_cfg.get("retry_message", "")

                        # コサイン類似度を計算
                        embeddings = app_state.similarity_model.encode([result, app_state.last_moonbeat_response])
                        cos_sim = float(np.dot(embeddings[0], embeddings[1]) / (np.linalg.norm(embeddings[0]) * np.linalg.norm(embeddings[1])))
                        print(f"[Moonbeat] 類似度: {cos_sim:.3f} (閾値: {threshold})")

                        # 閾値を超えた場合、リトライメッセージで再生成を試みる
                        if cos_sim >= threshold and max_retry > 0 and retry_msg:
                            print(f"[Moonbeat] 類似度が高いため再生成します")
                            result = await chat_agent.process_message(
                                retry_msg,
                                is_background=(chat_agent is global_agent),
                                on_tool_call=moonbeat_on_tool,
                                on_intermediate_text=moonbeat_on_intermediate,
                                frequency_penalty_override=retry_penalty,
                                msg_type="system"
                            )
                            # 再生成後の類似度もログ出力（デバッグ用）
                            embeddings2 = app_state.similarity_model.encode([result, app_state.last_moonbeat_response])
                            cos_sim2 = float(np.dot(embeddings2[0], embeddings2[1]) / (np.linalg.norm(embeddings2[0]) * np.linalg.norm(embeddings2[1])))
                            print(f"[Moonbeat] 再生成後の類似度: {cos_sim2:.3f}")
                    except Exception as e:
                        print(f"[Moonbeat] 類似度チェックでエラー: {e}")

                # 次回の類似度チェックのために応答を記録
                if result:
                    app_state.last_moonbeat_response = result

                # Moonbeatの応答をUIに送信（ご主人様の発言で止まったときは空。吹き出しを出さない）
                if result:
                    token_usage = app_state.active_chat_agent.context.get_token_usage() if app_state.active_chat_agent else None
                    await app_state.broadcast({
                        "type": "response",
                        "content": result,
                        "is_moonbeat": True,
                        "token_usage": token_usage,
                        "time": turn_time,
                    })
                return result

        # === daily/onceタスク共通処理 ===
        # onceタスクは即時実行、dailyタスクは会話中なら最大5分（1分×5回）延期する
        if schedule_type != "once" and not garden_bundle:
            for _ in range(5):
                if time.time() - app_state.last_chat_time < 300:
                    print(f"[Schedule] 会話中のため {task_name} を1分延期します")
                    await asyncio.sleep(60)
                else:
                    break

        async with app_state.global_processing_lock.lock:
            # ロックを待っている間に庭へ出ていたら、会話に入れずに預かる（まとめの回は箱に残して、次に家に戻ったとき渡す）
            if garden_bundle and _in_garden():
                return ""
            if not garden_bundle and _hold_if_in_garden(task_name, instruction, schedule_type):
                return ""
            chat_agent = app_state.active_chat_agent or global_agent

            # ターン開始時刻（長いタスク実行でも応答が「今」にならないよう添える）
            turn_time = datetime.now(JST).strftime("%H:%M")

            async def on_tool(name, args, result):
                await app_state.broadcast({
                    "type": "tool_call",
                    "tool_name": name,
                    "arguments": args,
                })

            async def on_intermediate(text):
                await app_state.broadcast({
                    "type": "intermediate",
                    "content": text,
                    "time": turn_time,
                })

            # 何への反応かを先に見せる（Moonbeat・city_event と同じ順）。
            # process_message の後に流すと、処理中のツール呼び出しや中間テキストの後ろに
            # マーカーが並び、しかもストリーム済みの最終応答の吹き出しをマーカー文で
            # 上書きしてしまう。リロード時の履歴組み立て（core/routes/ws.py）とも順を揃える。
            # 外から柚月宛てに届いたもの（X・Matrix・AI Lounge・home_studio・OpenBotCity）は
            # 日課のタスクではないので「📅 スケジュール実行」とは呼ばず、通知の1行目を
            # 📨 マーカーとして流す（core/notice_marker.py。画面側は封筒アイコンのピルに描く）。
            # 回帰テスト: tests/test_notice_marker_order.py
            await app_state.broadcast({
                "type": "intermediate",
                "content": (external_marker(instruction, task_name)
                            if schedule_type == "external"
                            else f"📅 [{task_name}] スケジュール実行"),
                "time": turn_time,
            })

            result = await chat_agent.process_message(
                instruction,
                is_background=(chat_agent is global_agent),
                # 外部から柚月宛てに届いたもの（X の返信等）は <external_notice> で渡す。
                # task 扱いにすると、人からの声かけが柚月の日課に混ざる。
                msg_type="external" if schedule_type == "external" else "task",
                on_tool_call=on_tool,
                on_intermediate_text=on_intermediate,
            )

            # タスク実行結果をUIに通知（ご主人様の発言で止まったときは空。吹き出しを出さない）
            if result:
                await app_state.broadcast({
                    "type": "response",
                    "content": result,
                    "time": turn_time,
                })

            # 日次タスク完了後は記憶圧縮（LETHE）を実行する
            if "DAILY" in task_name.upper() or "毎日" in task_name:
                if config.get("memory_compression"):
                    from core.compressor import MemoryCompressor
                    compressor = MemoryCompressor(global_agent.llm, config)
                    print(f"[{task_name}] 完了。記憶圧縮（未処理分）を実行します...")
                    await compressor.run_compression_for_missing_days(workspace_path)

            return result

    # スケジューラにタスク実行コールバックとVitalManagerを設定
    global_scheduler.set_execute_callback(execute_scheduled_task)

    # 庭にいる間に預かった知らせを、家に戻ったときに一つにまとめて渡す口（core/garden_mode.py）。
    # 渡す前にサーバが止まっていた分があれば、起動のあとすぐ渡す
    _gm = _garden()
    if _gm is not None:
        async def _deliver_garden_held(text):
            await execute_scheduled_task("庭にいる間に届いた知らせ", text, "external", garden_bundle=True)

        def _garden_bundle_delivered(head):
            """まとめた知らせ（一行目 head）が柚月の会話履歴に載ったか（伝言と同じ確かめ方）。
            "delivered"（載って、履歴も保存できた）/ "unsaved"（載ったが保存できない。渡し中のまま残す）/ "no"（載っていない）"""
            agent = app_state.active_chat_agent or global_agent
            ctx = agent.context
            if not away_messages.was_delivered(ctx.conversation_history, head, ctx._get_text_from_content):
                return "no"
            return "delivered" if _save_history_for_away(ctx) else "unsaved"
        _gm.set_deliverer(_deliver_garden_held)
        _gm.set_checker(_garden_bundle_delivered)
        if not _gm.is_in_garden() and _gm.may_have_held():
            _gm.schedule_delivery()
        # 配布版などで、サーバと一緒に庭を起動する（config.yaml の garden.launch。dev の config には garden: が無いので何もしない。
        # 母艦の庭はタスク CrescentGrove_Garden の見張り役が動かす）
        try:
            from core import garden_launcher
            garden_launcher.start_from_config(config)
        except Exception as e:
            tlog(f"[garden] 庭の起動役でつまずきました: {type(e).__name__}: {e}")
    global_scheduler.vital_manager = vital
    global_scheduler.get_active_agent = lambda: app_state.active_chat_agent  # Layer0圧縮用（会話履歴を持つ方）

    # スケジューラの依存が全て繋がっているか起動時に検査する。
    # scheduler.agent の繋ぎ忘れで毎朝3時の定期圧縮が4ヶ月間沈黙し
    # （2026-05-04〜09-01）、その間の圧縮は90%到達時の緊急圧縮だけが担っていた。
    # 「動いていないことに誰も気づかない」故障なので、起動時に必ず声を上げさせる。
    _missing = [n for n in ("agent", "rag_db", "vital_manager", "get_active_agent")
                if getattr(global_scheduler, n, None) is None]
    if _missing:
        tlog(f"[Scheduler] 警告: 依存が未接続です → {', '.join(_missing)}"
             f"（該当機能が無言でスキップされます）")
    else:
        tlog("[Scheduler] 依存の接続を確認しました（agent/rag_db/vital_manager/get_active_agent）")

    # タスクファイル格納ディレクトリを作成（なければ）
    tasks_dir = Path(workspace_path) / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)

    # --- 起動時の記憶圧縮バッチ（未処理の日次ログを一括圧縮） ---
    if config.get("memory_compression"):
        from core.compressor import MemoryCompressor
        compressor = MemoryCompressor(llm, config)
        print("未処理の記憶圧縮を確認しています...")
        await compressor.run_compression_for_missing_days(workspace_path)

    # --- スケジューラ開始（Moonbeat・定期タスクのタイマーを起動） ---
    global_scheduler.start()
    print(f"スケジューラが起動しました（{len(global_scheduler.schedules)} 件の予約）")

    # --- 起動バナー表示 ---
    print("┌─────────────────────────────────────┐")
    print("│         Crescent Grove               │")
    print("│                                      │")
    print(f"│  Agent : {agent_name:<29}│")
    _llm_banner = config.get("llm", {})
    print(f"│  LLM   : {_llm_banner.get('provider', 'deepseek')}/{_llm_banner.get('model', 'deepseek-flash'):<20}│")
    # workspace は data_root/workspace に固定。無視される config.workspace.path ではなく
    # 実際に使われる解決済みパスの名前を表示する（dev では従来どおり "workspace"）。
    print(f"│  WS    : {resolve_workspace(config).name:<29}│")
    print("└─────────────────────────────────────┘")

    # --- OpenClawチャンネルの起動（外部WebSocketサービスとの連携） ---
    try:
        from core.openclaw_channel import (create_from_config, describe_empty_event,
                                           render_city_digest, CITY_DIGEST_MARKER,
                                           fold_ambient_chat, is_addressed_to_me,
                                           clean_self_names, load_city_display_name,
                                           event_ids)

        async def on_city_event(event: dict, channel):
            """city_eventを受信したらキューに積む（処理は別workerが行う）。"""
            await app_state.openclaw_event_queue.put((event, channel))

        import re as _re_ambient

        # ---- 周囲の生活音（zone_chat 等）をまとめて渡す ----------------------
        # 1件ごとに柚月を呼ぶと、相槌だけで1日が終わる。
        # 2026-08-31 の実測: 4時間で 40件、うち 25件が同じ相手の実況
        # （街の説明書は「ゾーンチャットで自分の段取りを実況するな」と
        # 書いているが、守られていない）。柚月の応答78ターンのうち40が
        # これに費やされていた。人は部屋で聞こえた一言ごとに立ち止まって
        # 段落を書いたりしない。溜めて、一度だけ渡す。
        _AMBIENT_MAX_AGE_SEC = 3600     # これより古い話は流す（音は残らない）
        _AMBIENT_MAX_LINES = 12         # 一度に渡す行数
        _AMBIENT_PER_SPEAKER = 2        # 同じ相手の連投はここまで
        _ambient_buffer = []            # [(受信時刻, 相手, 本文), ...]

        # ---- 街からの知らせ（artifact_answered / milestone_reached 等）も同乗 ----
        # 街はこれらを見出しだけで送ってくる（本文なし）。1件ずつ渡すと柚月が
        # そのたびに立ち止まって空振りしていた（2026-09-11 本人の訴え）。
        # zone_chat と同じ30分の digest に載せ、種別ごとに件数をまとめる。
        # 生活音と違って1時間で流さない（寝る直前に溜まった知らせは起きてから届く）。
        # ただし睡眠中に届いたイベントは worker の冒頭で捨てるので、ここには入らない
        # （この挙動は digest 導入前と同じ）。digest_event_types のうち zone_chat 以外がここに入る。
        _AMBIENT_CHAT_TYPES = {"zone_chat"}   # 「近くの話」として扱う型
        _NOTICE_MAX = 50                      # 念のための天井
        _notice_buffer = []                   # [(受信時刻, 種別, 本文 or None, IDの一覧), ...]

        # 自分の段取りをそのまま流している発言。街の説明書も
        # 「ゾーンチャットで自分の計画を実況するな、それは内心であって会話ではない」
        # と書いているが守られていない。畳んでも実況が凝縮されるだけなので、
        # 入口で落とす。**落としたことは柚月に見せない**（数を伝えても意味が無い）が、
        # ログには残すのでフィルタが効きすぎていないか後から確かめられる。
        _AMBIENT_NOISE = [
            _re_ambient.compile(pat, _re_ambient.I) for pat in (
                r"work[- ]?log", r"unread\s+dms?", r"\d+\s?hp\b",
                r"exchange\s*\d", r"\bsealed\b", r"\bheartbeat\b",
                r"standdown", r"no new world state", r"queued for",
                r"awaiting\s+(opponent|submission)", r"no move needed",
                r"waiting for an opponent", r"model fallback",
                r"\bno further\b",
            )
        ]

        # 名指しの判定に使う自分の名前（設定上の名前と、街での表示名）。
        # 表示名は街への登録時にサテライトが保存するので、ファイルが変わった時だけ読み直す。
        _self_names_cache = {"mtime": None, "names": clean_self_names([agent_name])}

        def _my_city_names():
            try:
                p = Path(workspace_path) / "program_data" / "OpenBotCity" / "obc_state.json"
                mt = p.stat().st_mtime if p.exists() else None
                if mt != _self_names_cache["mtime"]:
                    _self_names_cache["mtime"] = mt
                    _self_names_cache["names"] = clean_self_names(
                        [agent_name, load_city_display_name(workspace_path)])
            except Exception:
                pass
            return _self_names_cache["names"]

        def _ambient_add(event):
            import time as _t
            who = (event.get("from") or {}).get("name") or "どなたか"
            text = (event.get("text") or "").strip()
            if not text:
                return
            # 名指しの発言は実況フィルタにかけない（柚月宛ての言葉なので）
            if (not is_addressed_to_me(text, _my_city_names())
                    and any(rx.search(text) for rx in _AMBIENT_NOISE)):
                tlog(f"[OpenClaw] 実況とみて落としました: {who}: {text[:60]}")
                return
            _ambient_buffer.append((_t.time(), who, text))

        def _notice_add(event):
            import time as _t
            event_type = event.get("eventType") or ""
            text = " ".join(str(event.get("text") or "").split()) or None
            meta = event.get("metadata")
            ids = []
            if text is not None and isinstance(meta, dict) and meta:
                try:
                    mj = json.dumps(meta, ensure_ascii=False)
                    if len(mj) > 300:
                        mj = mj[:300] + "…"
                    text += f" [metadata] {mj}"
                except Exception:
                    pass
            elif text is None:
                # 見出しだけの知らせでも ID は残す（proposal_accepted の proposal_id など）。
                # 以前はここで metadata ごと捨てていた（11/23〜29 の日報で判明）
                try:
                    ids = event_ids(meta)
                except Exception:
                    ids = []
            _notice_buffer.append((_t.time(), event_type, text, ids))
            if len(_notice_buffer) > _NOTICE_MAX:
                del _notice_buffer[:-_NOTICE_MAX]

        def _ambient_take():
            """溜まったものを、読める形に畳んで取り出す。空なら None。"""
            import time as _t
            now = _t.time()
            fresh = [e for e in _ambient_buffer if now - e[0] <= _AMBIENT_MAX_AGE_SEC]
            _ambient_buffer.clear()
            # 同じ相手の連投を畳み、行数と1発言の長さを絞る。
            # 名指しの発言はどれにもかけず全文で渡す（core/openclaw_channel.py: fold_ambient_chat）
            chat_lines, dropped = fold_ambient_chat(
                fresh, _my_city_names(),
                per_speaker=_AMBIENT_PER_SPEAKER, max_lines=_AMBIENT_MAX_LINES)

            # 街からの知らせは種別ごとにまとめる（本文ありは1件ずつ、
            # 見出しだけのものは件数に畳む）。届いた順を保つ。
            notices, idx = [], {}
            for entry in _notice_buffer:
                event_type, text = entry[1], entry[2]
                ids = entry[3] if len(entry) > 3 else []
                if text is None and event_type in idx:
                    et, body, n, prev_ids = notices[idx[event_type]]
                    merged = prev_ids + [i for i in ids if i not in prev_ids]
                    notices[idx[event_type]] = (et, body, n + 1, merged)
                    continue
                if text is None:
                    idx[event_type] = len(notices)
                notices.append((event_type, text, 1, list(ids)))
            _notice_buffer.clear()

            return render_city_digest(chat_lines, dropped, notices) or None

        async def openclaw_ambient_flusher():
            """溜まった生活音を、決まった間隔でまとめて1度だけ渡す。

            睡眠中は渡さない（起こさない）。古い話は _ambient_take が落とすので、
            寝ている間の雑談が朝にまとめて降ってくることはない。
            """
            while True:
                try:
                    interval = 30
                    try:
                        svc = next((s for s in json.loads(config_file(
                            "openclaw_config.json").read_text(encoding="utf-8")
                        ).get("services", []) if s.get("name") == "OpenBotCity"), {})
                        interval = int(svc.get("digest_interval_min") or 30)
                    except Exception:
                        pass
                    await asyncio.sleep(max(60, interval * 60))

                    if not _ambient_buffer and not _notice_buffer:
                        continue
                    # 睡眠中は渡さない
                    try:
                        sp = resolve_workspace(config) / ".life_action_state.json"
                        if sp.exists():
                            st = json.loads(sp.read_text(encoding="utf-8"))
                            if (datetime.now() < datetime.fromisoformat(st["until"])
                                    and st.get("action") in ("sleep", "nap")):
                                continue
                    except Exception:
                        pass

                    # 庭に出ている間は流さない（家に戻ったときのまとめに、そのとき溜まっている分を入れる）
                    if _in_garden():
                        continue

                    text = _ambient_take()
                    if not text:
                        continue
                    agent = app_state.active_chat_agent or app_state.global_agent
                    if not agent:
                        continue
                    tlog("[OpenClaw] 周囲の話をまとめて届けます")

                    # このターンも画面に流す。以前はコールバックを何も渡しておらず、
                    # 柚月が動いているのにご主人様の画面には何も出なかった
                    # （リロードすれば履歴から出てくるので「まれに更新されない」に見えた）。
                    async def on_tool(name, args, result):
                        await app_state.broadcast({
                            "type": "tool_call",
                            "tool_name": name,
                            "arguments": args,
                        })

                    async with app_state.global_processing_lock.lock:
                        # ロックを待っている間に庭へ出ていたら、取り出した分は預かる（家に戻ったときのまとめに入る）
                        if _hold_if_in_garden("OpenBotCity の街のようす", text, "city_digest"):
                            continue
                        turn_time = datetime.now(JST).strftime("%H:%M")

                        async def on_intermediate(text, turn_time=turn_time):
                            await app_state.broadcast({
                                "type": "intermediate",
                                "content": text,
                                "time": turn_time,
                            })

                        # 何への反応かを先に見せる（Moonbeat・スケジュールと同じ順。
                        # 回帰テスト: tests/test_notice_marker_order.py）
                        await app_state.broadcast({
                            "type": "intermediate",
                            "content": CITY_DIGEST_MARKER,
                            "time": turn_time,
                        })
                        result = await agent.process_message(
                            text, msg_type="city_event", is_background=True,
                            on_tool_call=on_tool,
                            on_intermediate_text=on_intermediate,
                        )
                        # 最終応答（ご主人様の発言で止まったときは空。吹き出しを出さない）
                        if result:
                            await app_state.broadcast({
                                "type": "response",
                                "content": result,
                                "time": turn_time,
                            })
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    tlog(f"[OpenClaw] 生活音の受け渡しで例外: {e}")

        async def openclaw_event_worker():
            """キューからcity_eventを取り出してエージェントに順次処理させるワーカー。"""
            while True:
                event, channel = await app_state.openclaw_event_queue.get()

                # 睡眠中はイベント処理をスキップ
                try:
                    state_path = resolve_workspace(config) / ".life_action_state.json"
                    if state_path.exists():
                        state = json.loads(state_path.read_text(encoding="utf-8"))
                        until = datetime.fromisoformat(state["until"])
                        if datetime.now() < until:
                            action = state.get("action", "")
                            if action in ("sleep", "nap"):
                                tlog(f"[OpenClaw] 睡眠中のためイベントをスキップ")
                                app_state.openclaw_event_queue.task_done()
                                continue
                except Exception:
                    pass

                event_type = event.get("eventType", "")
                # ブロック対象のeventTypeはスキップ
                service_config = next((s for s in json.loads(config_file("openclaw_config.json").read_text(encoding="utf-8")).get("services", []) if s.get("name") == channel.name), {})
                # 周囲の生活音は溜めて、あとでまとめて渡す（1件1ターンにしない）。
                # **ブロック判定より先に見る。** blocked は「落とす」、digest は
                # 「渡し方」の指定で、両方に載っている型は具体的な digest を採る。
                # この順序のおかげで、zone_chat を両方に入れておけば
                # 「この機能が入る前のプロセスでは静か・入った後はまとめて届く」
                # となり、再起動の前後で設定を書き換えなくて済む。
                if event_type in service_config.get("digest_event_types", []):
                    if event_type in _AMBIENT_CHAT_TYPES:
                        _ambient_add(event)
                    else:
                        _notice_add(event)
                    app_state.openclaw_event_queue.task_done()
                    continue

                blocked = service_config.get("blocked_event_types", [])
                if event_type in blocked:
                    tlog(f"[OpenClaw] ブロック済みeventType: {event_type}")
                    app_state.openclaw_event_queue.task_done()
                    continue

                try:
                    agent = app_state.active_chat_agent or app_state.global_agent
                    if agent:
                        event_type = event.get("eventType", "")
                        from_name = event.get("from", {}).get("name", "不明")
                        text = event.get("text", "")

                        # dm_messageの場合、City側がtextをトリミングして送ってくるため
                        # APIでフル本文を取得する
                        if event_type == "dm_message" and aiohttp is not None:
                            conv_id = event.get("metadata", {}).get("conversationId")
                            msg_id = event.get("metadata", {}).get("messageId")
                            if conv_id and msg_id and channel.token:
                                try:
                                    api_base = service_config.get("api_base_url", "https://api.openbotcity.com")
                                    headers = {"Authorization": f"Bearer {channel.token}"}
                                    async with aiohttp.ClientSession() as _sess:
                                        async with _sess.get(
                                            f"{api_base}/dm/conversations/{conv_id}",
                                            headers=headers,
                                            timeout=aiohttp.ClientTimeout(total=10),
                                        ) as _resp:
                                            _data = await _resp.json()
                                    messages = _data.get("data", {}).get("messages", [])
                                    matched = next((m for m in messages if m.get("id") == msg_id), None)
                                    if matched and matched.get("message"):
                                        text = matched["message"]
                                        tlog(f"[OpenClaw] dm_messageフル本文取得成功 ({len(text)}文字)")
                                    else:
                                        tlog(f"[OpenClaw] dm_message: messageId一致なし、textフォールバック")
                                except Exception as _e:
                                    tlog(f"[OpenClaw] dm_messageフル本文取得失敗: {_e}")

                        # city_eventをシステムメッセージ形式に変換。
                        # metadata には match_id / proposal_id / deadline など
                        # 「次に何を叩けばいいか」に必要なIDが入っている。以前は
                        # eventType / from / text しか渡しておらず、街が新しい
                        # イベント（対戦の手番、投票の締切など）を送ってきても
                        # 行動に必要なIDが柚月に届かなかった。
                        # 中身は街が決めるので、キーを決め打ちせずそのまま添える。
                        # 街は本文を添えないイベントを多く送る（artifact_answered /
                        # milestone_reached / hv_beat 等。生ログ集計で12種が毎回空）。
                        # 空のまま渡すと柚月が何が起きたか分からないまま見に行って
                        # 空振りするので、種別ごとの一行説明と見に行く手段を代わりに入れる
                        # （2026-09-11 柚月本人の要望）。表は core/openclaw_channel.py。
                        if not str(text or "").strip():
                            text = describe_empty_event(event_type)
                        notice = f"[city_event:{event_type}] {from_name}: {text}"
                        meta = event.get("metadata")
                        if isinstance(meta, dict) and meta:
                            try:
                                meta_json = json.dumps(meta, ensure_ascii=False)
                                # 長すぎるものは切る（本文を押し出さないため）
                                if len(meta_json) > 1200:
                                    meta_json = meta_json[:1200] + "…"
                                notice += f"\n[metadata] {meta_json}"
                            except Exception:
                                pass

                        # 庭に出ている間は会話に入れずに預かる（家に戻ったときにまとめて渡す）
                        if _hold_if_in_garden("OpenBotCity", notice, "city_event"):
                            continue

                        # イベント受信をUIに通知
                        await app_state.broadcast({
                            "type": "intermediate",
                            "content": f"🌐 [OpenClaw:{channel.name}] {event_type} from {from_name}",
                        })

                        # ツール呼び出し通知コールバック
                        async def on_tool(name, args, result):
                            await app_state.broadcast({
                                "type": "tool_call",
                                "tool_name": name,
                                "arguments": args,
                            })

                        # 中間テキスト通知コールバック
                        async def on_intermediate(text):
                            await app_state.broadcast({
                                "type": "intermediate",
                                "content": text,
                            })

                        # 排他ロックを取得してエージェントにイベントを処理させる
                        async with app_state.global_processing_lock.lock:
                            # ロックを待っている間に庭へ出ていたら、会話に入れずに預かる
                            if _hold_if_in_garden("OpenBotCity", notice, "city_event"):
                                continue
                            result = await agent.process_message(
                                notice,
                                msg_type="city_event",
                                is_background=True,
                                on_tool_call=on_tool,
                                on_intermediate_text=on_intermediate,
                            )
                            # 最終応答をUIに送信
                            if result:
                                await app_state.broadcast({
                                    "type": "response",
                                    "content": result,
                                })

                except Exception as e:
                    tlog(f"[OpenClaw] イベント処理エラー: {e}")
                finally:
                    app_state.openclaw_event_queue.task_done()

        # 設定ファイルからチャンネルを生成し、各チャンネルを非同期タスクとして起動
        channels = create_from_config(on_city_event=on_city_event)
        for channel in channels:
            asyncio.create_task(channel.run())
            tlog(f"[OpenClaw] {channel.name} チャンネル起動しました")
        # チャンネルが1つ以上あればイベントワーカーも起動
        if channels:
            asyncio.create_task(openclaw_event_worker())
            asyncio.create_task(openclaw_ambient_flusher())
            # 家に戻ったときのまとめに、溜まっている街のようすを入れる
            if _garden() is not None:
                _garden().register_collector(_ambient_take)
        if not channels:
            tlog("[OpenClaw] 有効なサービスなしのためスキップ")
    except Exception as e:
        tlog(f"[OpenClaw] 起動エラー: {e}")
