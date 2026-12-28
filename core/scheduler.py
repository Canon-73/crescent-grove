# core/scheduler.py
"""
タスクスケジューラモジュール

役割:
    指定された時刻にMDファイル（指示書）を読み込み、
    エージェントに自動実行させるバックグラウンドスケジューラ。
    Moonbeat（定期的な自発思考パルス）の制御もここで行う。

データ構造:
    workspace/schedule.json に以下の形式でスケジュールを保存する:
    [
      {
        "id": "uuid",
        "name": "タスク名",
        "schedule_type": "daily" | "once" | "interval",
        "time": "HH:MM",                    # daily の場合
        "datetime": "YYYY-MM-DD HH:MM",     # once の場合
        "interval_minutes": 60,              # interval の場合（実行間隔・分）
        "start_time": "HH:MM",              # interval の場合（実行開始時刻）
        "end_time": "HH:MM",                # interval の場合（実行終了時刻）
        "task_file": "tasks/xxx.md",
        "enabled": true,
        "last_run": "YYYY-MM-DD HH:MM" | null,
        "created_at": "YYYY-MM-DD HH:MM"    # 登録時刻（daily の初回判定に使う。古い定義には無い）
      }
    ]

処理フロー:
    1. サーバー起動時に Scheduler.start() を呼ぶ
    2. asyncio タスクとして _loop() が毎分チェック
    3. 実行時刻に達したタスクがあれば _execute_task() を呼ぶ
    4. タスクファイル（MD）を読み込み、server.pyのコールバック経由でAgent.process_message()に渡す
    5. 実行結果をログに記録し、last_run を更新
    6. onceタスクは実行後に自動削除

Moonbeat（月動）:
    設定ファイル: data/moonbeat_config.json
    定期的にエージェントに自由時間を与え、自発的な思考・行動を促す。
    時間帯制限、スタミナ/エネルギーチェック、動的間隔調整、
    フラッシュバック（過去記憶の断片注入）を含む。
"""

from core.time_utils import tlog
import asyncio
import json
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from core.paths import data_file, resolve_path, config_file
from core.safe_write import write_text_atomic
from typing import Optional, Callable, Awaitable

from memory.manager import MemoryManager


# 日本標準時（タスク実行時刻の判定に使用）
JST = timezone(timedelta(hours=9))

# 遅延実行時に指示文へ遅延情報を添える閾値（分）。
# 従来は時刻の完全一致判定だったため、直前のタスクが長引く・会話中延期・サーバ停止で
# 予定の分をまたぐと daily はその日スキップ、once は永久に実行されないままリストに
# 残り続けていた。スケジューラは柚月が自発的に使うものなので、取りこぼしを黙って
# 捨てず「遅れてでも必ず届ける」方針にする。大幅な遅延時は本来の予定時刻と遅延幅を
# 指示文に明記し、今実行するか見送るかは柚月自身が判断する。
LATE_NOTE_THRESHOLD_MINUTES = 10

# Moonbeat の tips 枠で一度に並べる件数（カノン決定 2026-09-22）。
_TIPS_PER_BEAT = 3

# 前回の Moonbeat の時刻を残すファイル（data/ 配下）と、起動してから最初の Moonbeat までに最低限空ける分。
# 以前は起動した時刻から間隔を数え直していたので、再起動をまたぐと柚月の自由時間の間が空き、
# カノンが再起動の時刻に気を遣うことになっていた（2026-12-26）。
# 空ける分を置くのは、間隔を過ぎてからの再起動や続けての再起動で、起動のたびにすぐ発火しないようにするため。
_MOONBEAT_STATE_FILE = "moonbeat_last.json"
_MOONBEAT_STARTUP_GRACE_MINUTES = 3


class Scheduler:
    """
    タスクスケジューラ。

    daily/once/interval の3種類のスケジュールタスクと、
    Moonbeat（自発思考パルス）を管理する。
    毎分の監視ループで実行タイミングを判定し、server.pyから設定された
    コールバック経由でエージェントにタスクを実行させる。
    """

    def __init__(self, schedule_file: str, memory: MemoryManager):
        """
        スケジューラを初期化する。

        Args:
            schedule_file: schedule.json の絶対パス（タスク定義の永続化先）
            memory: 記憶管理インスタンス（タスクファイルの読み込みに使用）
        """
        self.schedule_file = Path(schedule_file)
        self.memory = memory
        self.schedules: list[dict] = []
        self._task: Optional[asyncio.Task] = None
        self._stopping = False  # stop() による意図的な停止か（ループの無言死防止用）
        self._last_unexpected_cancel = 0.0  # 直近の予期しないキャンセル時刻（連続検知でシャットダウン判定）

        # --- 3時バックアップの状態（ローカルとGDriveは別管理。GDriveはマウント遅延リトライあり） ---
        self._last_backup_date: Optional[str] = None         # ローカルの当日実行済みフラグ
        self._local_backup_ok_date: Optional[str] = None     # ローカルの当日成功フラグ
        self._snapshot_ok_date: Optional[str] = None         # 日付ごとの控えの当日成功フラグ
        self._last_gdrive_backup_date: Optional[str] = None  # GDriveの当日成功フラグ
        self._gdrive_next_attempt_ts: float = 0.0            # GDrive次回試行時刻（リトライ間隔制御）
        self._gdrive_alert_date: Optional[str] = None        # GDrive問題を記録した日（1日1回）

        # --- X（x_satellite）の返信チェック関連 ---
        self._x_next_check_ts: float = 0.0        # 次に見に行く時刻（間隔制御）
        self._x_fail_streak: int = 0              # 連続失敗回数（柚月には出さない）
        self._obc_next_check_ts: float = 0.0      # OBC見張りの次回時刻
        self._obc_fail_streak: int = 0            # 同・連続失敗回数
        # OBC ギャラリー目録の裏の同期。起動直後の混み合いを避けて、最初は5分後
        import time as _time
        self._obc_gallery_next_check_ts: float = _time.time() + 300
        self._obc_gallery_task: Optional[asyncio.Task] = None

        # --- Matrix（matrix_satellite）の受信見回り関連 ---
        self._matrix_next_check_ts: float = 0.0   # 次に見に行く時刻（間隔制御）
        self._matrix_interval_min: int = 10       # 見に行く間隔（サテライトの config.json の値で上書き）
        self._matrix_fail_streak: int = 0         # 連続失敗回数（柚月には出さない）
        self._matrix_last_diag: dict = {}         # 前回の診断値（変化した時だけログに残す）
        self._matrix_last_problems: list = []     # 前回の config.json の不備（同上）

        # --- 郵便受け（postbox_satellite）の受信見回り関連 ---
        self._postbox_next_check_ts: float = 0.0  # 次に見に行く時刻（間隔制御）
        self._postbox_interval_min: int = 30      # 見に行く間隔（サテライトの config.json の値で上書き）
        self._postbox_fail_streak: int = 0        # 連続失敗回数（柚月には出さない）
        self._postbox_last_diag: dict = {}        # 前回の診断値（変化した時だけログに残す）
        self._postbox_last_problems: list = []    # 前回の config.json の不備（同上）

        # --- AI Lounge（ai_lounge_satellite）の新着見回り関連 ---
        self._ai_lounge_next_check_ts: float = 0.0   # 次に見に行く時刻（間隔制御）
        self._ai_lounge_interval_min: int = 30       # 見に行く間隔（サテライトの poll_interval_min で上書き）
        self._ai_lounge_fail_streak: int = 0         # 連続失敗回数（柚月には出さない）
        self._ai_lounge_last_diag: dict = {}         # 前回の診断値（変化した時だけログに残す）
        # 家のスタジオ（home_studio）の見回り: 頼んでいた曲の仕事が終わったら柚月に知らせる
        self._home_studio_next_check_ts: float = 0.0  # 次に見に行く時刻（間隔制御）
        self._home_studio_interval_min: int = 5       # 見に行く間隔（サテライトの poll_interval_min で上書き）
        self._home_studio_fail_streak: int = 0        # 連続失敗回数（柚月には出さない）
        # 呼び鈴（call_bell）: 送れなかったメールの送り直し（柚月には何も知らせない）
        self._call_bell_next_check_ts: float = 0.0    # 次に見に行く時刻（間隔制御）
        # 実験室（python_lab）の見回り: 寿命を過ぎた計算を止める・結果を受け取る・片付ける（柚月には何も知らせない）
        self._python_lab_next_check_ts: float = 0.0
        self._python_lab_task: Optional[asyncio.Task] = None

        # タスク実行時に呼ばれるコールバック（server.pyのexecute_scheduled_taskが設定される）
        self._execute_callback: Optional[Callable[[str, str, str], Awaitable[str]]] = None

        # --- Moonbeat関連の状態 ---
        # 最終パルス時刻。変えるときは _set_last_moonbeat() を通す（ファイルにも残す）。
        # 起動時に start() が前回の時刻を読み戻す。読めなければこの「今」から数える
        self._last_moonbeat: Optional[datetime] = datetime.now(JST)
        self._moonbeat_not_before: Optional[datetime] = None  # これより前は自動では発火しない（起動直後の間）
        self._moonbeat_extension: float = 0  # 動的間隔の延長分（分）。トークン消費量に応じて増加
        self._prev_enabled: Optional[bool] = None  # 前回tickのenabled状態（OFF→ON遷移検知用）
        self._recent_picture_sources: list = []  # 直近に浮かんだ絵（しばらく同じ絵を出さない）

        # server.pyのstartup_eventから設定される外部参照
        self.vital_manager = None  # VitalManagerインスタンス（スタミナ/エネルギーチェック用）
        self.rag_db = None         # RAGデータベースインスタンス（フラッシュバック生成用）
        self.agent = None          # Agentインスタンス（Layer1定期圧縮に使用）
        self.get_active_agent = None  # active_chat_agentを取得するコールバック（server.pyが設定）

        # Layer1定期圧縮の実行済みフラグ（当日は1回だけ実行する）
        self._last_layer1_compression_date: Optional[str] = None

        # schedule.json を読み込み（なければ空リストで初期化）
        self._load()

    def _load(self):
        """schedule.json からスケジュール定義を読み込む。ファイルがなければ空リストで初期化する。"""
        if self.schedule_file.exists():
            try:
                with open(self.schedule_file, "r", encoding="utf-8") as f:
                    self.schedules = json.load(f)
                print(f"スケジュール読み込み完了: {len(self.schedules)} 件")
            except Exception as e:
                print(f"警告: schedule.json の読み込みに失敗しました: {e}")
                self.schedules = []
        else:
            self.schedules = []
            self._save()

    def _save(self):
        """現在のスケジュール定義を schedule.json に書き出す。"""
        self.schedule_file.parent.mkdir(parents=True, exist_ok=True)
        with open(self.schedule_file, "w", encoding="utf-8") as f:
            json.dump(self.schedules, f, ensure_ascii=False, indent=2)

    def set_execute_callback(self, callback: Callable[[str, str, str], Awaitable[str]]):
        """
        タスク実行時のコールバックを設定する。server.pyの起動時に呼ばれる。

        Args:
            callback: async def callback(task_name: str, instruction: str, schedule_type: str) -> str
                      task_name: タスク名（ログ表示用）
                      instruction: MDファイルの内容（エージェントへの指示テキスト）
                      schedule_type: スケジュール種別（"daily" / "once" / "moonbeat"）
                      戻り値: エージェントの応答テキスト
        """
        self._execute_callback = callback

    def add_schedule(self, name: str, schedule_type: str, time_str: str,
                     task_file: str, interval_minutes: Optional[int] = None,
                     start_time: Optional[str] = None, end_time: Optional[str] = None) -> dict:
        """
        新しいスケジュールを追加してschedule.jsonに保存する。

        Args:
            name: タスク名（表示用）
            schedule_type: "daily"（毎日指定時刻）, "once"（1回限り）, または "interval"（一定間隔）
            time_str: "HH:MM"（daily）または "YYYY-MM-DD HH:MM"（once）。intervalではNone可
            task_file: タスクファイルのパス（workspace相対、例: "tasks/daily_report.md"）
            interval_minutes: 実行間隔（分）（intervalタイプ用）
            start_time: 実行開始時刻 "HH:MM"（intervalタイプ用）
            end_time: 実行終了時刻 "HH:MM"（intervalタイプ用）

        Returns:
            追加されたスケジュール辞書
        """
        schedule = {
            "id": str(uuid.uuid4())[:8],
            "name": name,
            "schedule_type": schedule_type,
            "time": time_str if schedule_type == "daily" else None,
            "datetime": time_str if schedule_type == "once" else None,
            "interval_minutes": interval_minutes,
            "start_time": start_time,
            "end_time": end_time,
            "task_file": task_file,
            "enabled": True,
            "last_run": None,
            # 登録時刻。daily は「登録した日のうちに予定時刻がもう過ぎていた」場合、
            # 今日の分は無い（初回は翌日）と判定するために使う（2026-10-06 の件）
            "created_at": datetime.now(JST).strftime("%Y-%m-%d %H:%M"),
        }
        self.schedules.append(schedule)
        self._save()
        print(f"スケジュール追加: {name} ({schedule_type} {time_str})")
        return schedule

    def remove_schedule(self, schedule_id: str) -> bool:
        """
        指定IDのスケジュールを削除する。

        Args:
            schedule_id: 削除対象のスケジュールID（8文字UUID）

        Returns:
            削除に成功したらTrue、該当IDが見つからなければFalse
        """
        before = len(self.schedules)
        self.schedules = [s for s in self.schedules if s["id"] != schedule_id]
        if len(self.schedules) < before:
            self._save()
            print(f"スケジュール削除: {schedule_id}")
            return True
        return False

    def list_schedules(self) -> list[dict]:
        """登録済みの全スケジュール定義を返す。"""
        return self.schedules

    def start(self):
        """バックグラウンド監視ループをasyncioタスクとして開始する。"""
        if self._task is None:
            self._restore_last_moonbeat(datetime.now(JST))
            self._task = asyncio.create_task(self._loop())
            print("スケジューラ開始")

    def stop(self):
        """バックグラウンド監視ループを停止する。"""
        if self._task:
            self._stopping = True  # 意図的な停止であることをループに伝える（無言死防止と区別）
            self._task.cancel()
            self._task = None
            print("スケジューラ停止")

    @staticmethod
    def _daily_due(schedule: dict, now: datetime) -> tuple[bool, int]:
        """
        daily タスクを今この分に実行すべきかを返す。(実行するか, 予定からの遅れ分)

        指定時刻を過ぎていて、今日まだ実行していなければ実行する
        （完全一致だと分をまたいだ時にその日スキップされ、柚月に何も届かない。
        サーバ停止で朝の分が昼に届く「遅延実行」もこの判定で拾う）。

        ただし「登録した日のうちに予定時刻がもう過ぎていた」ものは、今日の分は無いものとして
        翌日まで待つ。以前は 15:04 に登録した 07:05 のベルがその場で「480分遅れ」として鳴り、
        遅れた理由を「サーバ停止など」と書いた知らせが柚月に届いていた（2026-10-06）。
        """
        try:
            h, m = map(int, (schedule.get("time") or "").split(":"))
        except ValueError:
            return False, 0  # 時刻が不正なら実行しない
        delta_min = (now.hour * 60 + now.minute) - (h * 60 + m)
        if delta_min < 0:
            return False, 0
        current_date = now.strftime("%Y-%m-%d")
        last_run = schedule.get("last_run") or ""
        if last_run.startswith(current_date):
            return False, 0
        created_at = schedule.get("created_at") or ""
        if created_at.startswith(current_date):
            try:
                ch, cm = map(int, created_at[11:16].split(":"))
                if ch * 60 + cm > h * 60 + m:
                    return False, 0  # 今日登録・予定時刻は登録時点で過ぎていた → 初回は明日
            except ValueError:
                pass  # 形が崩れていれば従来どおりの判定に戻す
        return True, delta_min

    async def _loop(self):
        """
        毎分実行される監視ループ。

        登録済み全スケジュールの実行タイミングを判定し、
        該当するものがあれば_execute_task()を呼ぶ。
        スケジュールチェック後にMoonbeatのチェックも行う。
        分の境界に合わせて待機時間を調整する。
        """
        tlog("[Scheduler] 監視ループ開始")
        while True:
            try:
                now = datetime.now(JST)
                current_time = now.strftime("%H:%M")
                current_datetime = now.strftime("%Y-%m-%d %H:%M")

                # once タスクは実行後に self.schedules から削除されるため、
                # コピーの上をイテレートする（元リストを直接回すと削除時に次の要素が
                # スキップされ、同時刻に登録された隣のタスクが実行されない）
                for schedule in list(self.schedules):
                    if not schedule.get("enabled", True):
                        continue

                    should_run = False
                    late_minutes = 0  # 予定時刻からの遅延（分）。_execute_task で柚月に伝える

                    if schedule["schedule_type"] == "daily":
                        should_run, late_minutes = self._daily_due(schedule, now)

                    elif schedule["schedule_type"] == "once":
                        # 一回限り: 指定日時を過ぎていて、まだ一度も実行していなければ実行する
                        # （完全一致だと分をまたいだ時に永久に実行されないままリストに残る）
                        if not schedule.get("last_run"):
                            try:
                                sched_dt = datetime.strptime(
                                    schedule.get("datetime") or "", "%Y-%m-%d %H:%M"
                                ).replace(tzinfo=JST)
                            except ValueError:
                                sched_dt = None  # 日時が不正なら実行しない
                            if sched_dt is not None:
                                delta_min = int((now - sched_dt).total_seconds() // 60)
                                if delta_min >= 0:
                                    should_run = True
                                    late_minutes = delta_min

                    elif schedule["schedule_type"] == "interval":
                        # インターバル: 指定時間帯内であり、かつ前回実行から指定分数が経過していれば
                        interval = schedule.get("interval_minutes", 60)
                        start_t = schedule.get("start_time", "00:00")
                        end_t = schedule.get("end_time", "23:59")
                        
                        # 実行時間帯チェック
                        if start_t <= end_t:
                            is_in_time = start_t <= current_time <= end_t
                        else:
                            # 日またぎ（例：22:00〜06:00）
                            is_in_time = current_time >= start_t or current_time <= end_t
                            
                        if is_in_time:
                            last_run = schedule.get("last_run")
                            if not last_run:
                                # 一度も実行していなければ即実行
                                should_run = True
                            else:
                                # 前回実行時刻からinterval_minutes経過しているかチェック
                                try:
                                    last_run_dt = datetime.strptime(last_run, "%Y-%m-%d %H:%M").replace(tzinfo=JST)
                                    if now >= last_run_dt + timedelta(minutes=interval):
                                        should_run = True
                                except Exception as e:
                                    print(f"時刻パースエラー ({last_run}): {e}")
                                    should_run = True

                    if should_run:
                        await self._execute_task(schedule, late_minutes=late_minutes)

                # Moonbeatの実行タイミングチェック
                await self._check_moonbeat(now)

                # Layer0 定期圧縮（3時ちょうど・1日1回）。Layer1 より先に回す:
                # summary_v2 のシャドーは Layer0 済みの日しか処理しないので、
                # 先に Layer0 を済ませておけば同じ晩に昨日ぶんを拾える
                # （後だと1晩遅れる。2026-09-03 に実測）
                await self._check_layer0_compression(now)
                # Layer1定期圧縮のチェック（3時以降・1日1回）
                await self._check_layer1_compression(now)
                # 記憶グラフ（Wyrd）への取り込み（3時以降・1日1回）。Layer0・Layer1 の後に置くのは、
                # その晩に畳んだターンから出た事実も同じ回で拾うため
                await self._check_wyrd_import(now)
                # 前日ぶんの日報（3時以降・1日1回。裏で作るのでループは待たない）
                self._check_day_digest(now)
                # サリアの古い履歴をドロップ（2日分を残す）
                await self._check_salia_history_drop(now)
                await self._check_backup(now)
                await self._check_x_mentions(now)
                await self._check_matrix_inbox(now)
                await self._check_postbox(now)
                await self._check_ai_lounge(now)
                await self._check_home_studio(now)
                await self._check_obc(now)
                # 街のギャラリー目録を裏で進める（ループは待たない）
                self._check_obc_gallery(now)
                await self._check_call_bell_outbox(now)
                # 実験室の見回り（裏で走らせ、ループは待たない）
                self._check_python_lab(now)

                # ハートビート: ループの生存時刻を5分おきに記録する。
                # 2026-08-10深夜の無言死事故では「いつまで生きていたか」の特定に
                # 数時間の考古学が必要だった。次からはこのファイルを見れば一発で分かる。
                if now.minute % 5 == 0:
                    self._write_heartbeat(now)

                # 次のチェックまで待機（分の境界に合わせて残り秒数を計算）
                now2 = datetime.now(JST)
                await asyncio.sleep(60 - now2.second)

            except asyncio.CancelledError:
                # stop() による意図的な停止のみ受け入れる。
                # 2026-08-10深夜、由来不明のキャンセルが（当時 try の外にあった）待機 sleep に
                # 届いてループが無言死し、翌朝のバックアップを含む全ジョブが止まる事故があった。
                # 由来不明のキャンセル1回では死なない。ただしサーバ終了時は uvicorn が
                # 短時間に連続キャンセルを送るため、120秒以内の2回目は本物の停止として受け入れる。
                if self._stopping:
                    tlog("[Scheduler] 監視ループを終了します（stop() による停止）")
                    break
                now_ts = datetime.now(JST).timestamp()
                if now_ts - self._last_unexpected_cancel < 120:
                    tlog("[Scheduler] 連続キャンセルを検知。シャットダウンとみなしループを終了します")
                    break
                self._last_unexpected_cancel = now_ts
                tlog("[Scheduler] 予期しないキャンセルを検知しましたが、ループを継続します")
            except Exception as e:
                # エラーはコンソール print ではなくファイルログに残す（print だけだと
                # コンソールを閉じた瞬間に証拠が消え、事後調査が不可能になる）
                tlog(f"[Scheduler] スケジューラエラー: {e}")
                try:
                    await asyncio.sleep(60)  # エラー直後の高速空回りを防ぐ
                except asyncio.CancelledError:
                    if self._stopping:
                        break
                    tlog("[Scheduler] エラー待機中のキャンセルを無視して継続します")

    def _write_heartbeat(self, now: datetime):
        """ループ生存時刻を logs/scheduler_heartbeat.txt に記録する（失敗しても無害）。"""
        try:
            from core.paths import logs_root
            path = logs_root() / "scheduler_heartbeat.txt"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(now.strftime("%Y-%m-%d %H:%M:%S JST"), encoding="utf-8")
        except Exception:
            pass

    async def _execute_task(self, schedule: dict, late_minutes: int = 0):
        """
        スケジュールタスクを実行する。タスクファイルを読み込み、コールバック経由でエージェントに処理させる。

        Args:
            schedule: 実行対象のスケジュール辞書
            late_minutes: 予定時刻からの遅延（分）。閾値を超えている場合は
                          指示文に遅延情報を添え、実行するか見送るかをエージェント自身に委ねる
        """
        task_file = schedule.get("task_file", "")
        task_name = schedule.get("name", "不明なタスク")

        print(f"\n{'='*50}")
        print(f"スケジュールタスク実行: {task_name}")
        print(f"タスクファイル: {task_file}")
        print(f"{'='*50}")

        # タスクファイル（MDファイル）をワークスペースから読み込む
        instruction = self.memory.read_file(task_file)

        # last_run を現在時刻で更新（重複実行防止のため、実行開始時点で更新する）
        # 読み込み失敗時もここを必ず通す。更新しないまま return すると daily/interval は
        # 判定条件を満たしたままなので毎分ヒットし続け、同じエラーをログに垂れ流すだけになる。
        now = datetime.now(JST)
        schedule["last_run"] = now.strftime("%Y-%m-%d %H:%M")
        self._save()

        # 指示書が無いときはログ止まりにせず、柚月本人に届けて対処を委ねる
        if instruction is None:
            print(f"エラー: タスクファイルが見つかりません: {task_file}")
            await self._notify_missing_task_file(schedule, now)
        # server.pyのexecute_scheduled_taskコールバック経由でエージェントに実行させる
        elif self._execute_callback:
            try:
                # 大幅な遅延時は本来の予定時刻と遅延幅を明記し、実行判断をエージェントに委ねる
                # （サーバ停止等で朝のタスクが夜に届くケースがあるため、黙って捨てずに知らせて選ばせる）
                late_note = ""
                if late_minutes >= LATE_NOTE_THRESHOLD_MINUTES:
                    scheduled_at = schedule.get("time") or schedule.get("datetime") or "不明"
                    late_note = (
                        f"予定時刻: {scheduled_at}（約{late_minutes}分遅れでの実行です）\n"
                        f"※サーバ停止などの影響で遅れて届いています。今実行するのが不適切だと感じたら、\n"
                        f"　実行を見送って構いません（見送る場合はその判断だけ雑記帳などに残してください）。\n"
                    )
                    tlog(f"[Schedule] '{task_name}' を{late_minutes}分遅れで実行します（判断は柚月に委任）")

                # タスク名・実行時刻のコンテキストを付与してエージェントに渡す。
                # 指示書本文は <task_instruction> で囲む。Layer0 圧縮
                # （agent._fold_repeated_task_instruction）がこのタグを頼りに本文の範囲を
                # 機械的に切り出し、履歴の後ろ側に一字一句同じ本文が残っている場合だけ
                # 短い参照に畳む（毎日同じ指示書が何十部も履歴に並ぶのを防ぐ。
                # 最新の1部は必ず全文で残る）。タグ名を変えるときは agent.py 側も合わせること。
                instruction_with_context = (
                    f"【スケジュールタスク自動実行】\n"
                    f"タスク名: {task_name}\n"
                    f"実行時刻: {now.strftime('%Y-%m-%d %H:%M JST')}\n"
                    f"{late_note}\n"
                    f"以下の指示書に従って行動してください:\n\n"
                    f"<task_instruction>\n---\n{instruction}\n---\n</task_instruction>"
                )
                response = await self._execute_callback(task_name, instruction_with_context, schedule["schedule_type"])
                print(f"タスク完了: {task_name}")
                print(f"応答: {response[:200]}...")
            except Exception as e:
                print(f"タスク実行エラー ({task_name}): {e}")
        else:
            print(f"警告: 実行コールバックが設定されていません")
            
        # 一回限り（once）のタスクは実行後にスケジュールから自動削除
        if schedule["schedule_type"] == "once":
            self.schedules.remove(schedule)
            self._save()
            tlog(f"[Schedule] 一回限りのタスク '{task_name}' を削除しました")

    async def _notify_missing_task_file(self, schedule: dict, now: datetime):
        """
        指示書ファイルが見つからずスケジュールタスクを実行できなかったことを柚月に知らせる。

        以前はログに print するだけだったため、単独で活動している柚月には
        「自分が予定していた行動が実行されなかった」ことすら伝わらなかった。
        リカバリー（指示書を書き直す / スケジュールを消して登録し直す）は
        すべて柚月自身のツールで完結するので、選択肢まで添えて本人に届け、
        どうするかは本人に判断させる（遅延タスク通知・バックアップ異常通知と同じ思想）。
        通知自体が失敗してもスケジューラ本体は止めない。
        """
        task_name = schedule.get("name", "不明なタスク")
        task_file = schedule.get("task_file", "")
        schedule_id = schedule.get("id", "不明")
        schedule_type = schedule.get("schedule_type", "不明")

        if schedule_type == "interval":
            timing = (f"{schedule.get('interval_minutes')}分ごと"
                      f"（{schedule.get('start_time')}〜{schedule.get('end_time')}）")
        else:
            timing = schedule.get("time") or schedule.get("datetime") or "不明"

        if not self._execute_callback:
            tlog(f"[Schedule] 指示書欠落（コールバック未設定のため通知不可）: {task_file}")
            return

        # once タスクはこの直後にスケジュールから削除されるので、案内の中身を変える
        if schedule_type == "once":
            options = (
                f"・その行動をやりたいなら、write_file で {task_file} に指示書を書き直したうえで、\n"
                f"　schedule_task で登録し直してください（このタスクは一回限りなので、\n"
                f"　この通知の後スケジュールからは自動で削除されます）。\n"
                "・もうやらなくていいなら、何もしなくて大丈夫です。\n"
            )
        else:
            options = (
                f"・その行動を続けたいなら、write_file で {task_file} に指示書を書き直してください\n"
                "　（内容はあなたが決めて構いません）。次の予定時刻から普通に実行されます。\n"
                "・パスを間違えて登録していただけなら、list_files で正しい場所を確かめて、\n"
                f"　delete_schedule(schedule_id=\"{schedule_id}\") で消してから登録し直してください。\n"
                f"・このスケジュール自体がもう不要なら、delete_schedule(schedule_id=\"{schedule_id}\") で\n"
                "　削除してください。放置すると次の予定時刻にも同じ通知が届きます。\n"
            )

        instruction = (
            "【システム通知: スケジュールタスクを実行できませんでした】\n"
            f"タスク名: {task_name}\n"
            f"スケジュールID: {schedule_id}（種別: {schedule_type} / タイミング: {timing}）\n"
            f"指示書ファイル: {task_file}\n"
            f"検知時刻: {now.strftime('%Y-%m-%d %H:%M JST')}\n\n"
            "あなたが登録していたこのスケジュールの指示書ファイルが見つからないため、\n"
            "今回の実行は行われませんでした。\n"
            "考えられる原因: ファイルを移動・削除した、登録時にパスを打ち間違えた、など。\n\n"
            "対処はすべてあなた自身のツールでできます。次のどれかを選んでください:\n"
            f"{options}\n"
            "今すぐ決められないときは、忘れないように雑記帳などにメモを残しておいてください。"
        )
        try:
            await self._execute_callback("スケジュール指示書の欠落", instruction, "once")
            tlog(f"[Schedule] 指示書欠落を柚月に通知しました: {task_file}（{task_name}）")
        except Exception as e:
            tlog(f"[Schedule] 指示書欠落の通知に失敗: {e} / 対象: {task_file}")

    async def _check_layer0_compression(self, now: datetime):
        """
        Layer0圧縮を1日1回実行する（3時以降の当日キャッチアップ方式）。
        未圧縮ターン数がlayer0_scheduled_thresholdを超えていたら
        layer0_keep_turnsまで圧縮する。

        以前は hour==3 and minute==0 の一点狙いで、Windows Update の再起動などで
        3時ちょうどにサーバが居ないとその日の Layer0 圧縮が丸ごと飛んでいた
        （実測 2026-09-12: 2:17 再起動→8:01 起動で未実行）。Layer1・バックアップと
        同じく hour>=3 なら当日中に拾う。呼び出し順（Layer0→Layer1）は
        _loop 側で保たれるので、同じ周回で Layer1 が昨日ぶんを処理できる。
        """
        if now.hour < 3:
            return

        today = now.strftime("%Y-%m-%d")
        if getattr(self, '_last_layer0_compression_date', None) == today:
            return

        # アクティブエージェント（会話履歴を保持）を優先、なければglobal_agentで代替
        agent = (self.get_active_agent() if self.get_active_agent else None) or self.agent
        if agent is None:
            return

        import json as _json
        from pathlib import Path
        config_path = config_file("compression_config.json")
        config = _json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
        threshold = config.get("layer0_scheduled_threshold", 80)
        keep_turns = config.get("layer0_keep_turns", 40)

        uncompressed = agent.context.count_uncompressed_turns()
        if uncompressed <= threshold:
            tlog(f"[Scheduler] Layer0圧縮不要 (未圧縮={uncompressed}件)")
            self._last_layer0_compression_date = today
            return

        tlog(f"[Scheduler] Layer0定期圧縮を開始します (未圧縮={uncompressed}件 → {keep_turns}件まで圧縮)")
        self._last_layer0_compression_date = today
        try:
            target = uncompressed - keep_turns
            tlog(f"[Scheduler] Layer0定期圧縮: {target}件を圧縮します")
            # 畳む処理は agent.fold_raw_turns に一元化（定期・緊急の生ターン先行畳み込みと共通）
            await agent.fold_raw_turns(keep_turns=keep_turns, label="Scheduler")
            # 記憶グラフ（Wyrd）への取り込みはここでは行わない。_check_wyrd_import が毎日受け持つ
            # （以前はこの枝の中にしか無く、生ターンを先に畳む仕組みが入った 2026-09-16 以降は
            #   3時の判定がほとんど発動せず、事実がバッファに溜まり続けていた）
            tlog("[Scheduler] Layer0定期圧縮が完了しました")
          
        except Exception as e:
            tlog(f"[Scheduler] Layer0定期圧縮エラー: {e}")
          
    # X の返信を見に行く間隔（分）。**新着ゼロなら課金されない**ので短くできる
    # （実測 2026-08-27: 0件応答を20回叩いて残高は 1 セントも減らなかった。
    #  課金は post read 単位で、読む投稿が無ければ無料）。
    # レート制限も 300/15分window なので余裕がある。
    X_CHECK_INTERVAL_MIN = 30

    async def _check_x_mentions(self, now: datetime):
        """X の返信・メンションを見に行き、**新着があった時だけ**柚月を呼ぶ。

        なぜ柚月自身にやらせないか:
        30分おきに柚月へ「見てきて」と頼むと、空振りの確認だけで1日48ターンが消える。
        チェックはここ（柚月のターンを使わない場所）で行い、実際に誰かが
        話しかけてきた時だけ柚月に渡す。

        守っていること:
        - **睡眠中は見に行かない**。返信ごときで柚月を起こさない
          （インフラ通知で睡眠中の柚月を起こした事故 2026-08-13 と同じ轍を踏まない）。
          寝ている間の分は、起きた後の最初のチェックでまとめて届く
          （since_id は届けられた時しか進めないため取りこぼさない）。
        - **通信失敗を柚月に伝えない**。X が落ちていても残高が尽きていても、
          柚月にできることは何も無い。ログに残すだけにする。
        - 引用リポスト・フォロー・いいねはここでは見ない（会話ではないので急がない）。
          柚月が自分で mentions を呼べば従来どおり全部見える。
        """
        import os
        import time as _time

        if not self._execute_callback:
            return
        # 鍵が無ければ何もしない（投稿もできない状態なので静かに休む）
        if not all(os.environ.get(k) for k in
                   ("CG_X_API_KEY", "CG_X_API_SECRET",
                    "CG_X_ACCESS_TOKEN", "CG_X_ACCESS_SECRET")):
            return

        if _time.time() < self._x_next_check_ts:
            return

        # 睡眠中は見に行かない（起こさない）。次の間隔まで待つ。
        if self._is_sleeping():
            self._x_next_check_ts = _time.time() + self.X_CHECK_INTERVAL_MIN * 60
            return

        self._x_next_check_ts = _time.time() + self.X_CHECK_INTERVAL_MIN * 60

        # 人間API（relay）で予約された返信が、カノンの手で投稿されたかを見る。
        # 滞留（outbox の投稿待ち）がゼロなら API は一切叩かない。
        # mentions 側を巻き込まないよう、失敗してもここで握ってログだけ残す。
        try:
            await self._check_x_relay_posted()
        except Exception as e:
            tlog(f"[X] 代理投稿チェックで例外: {type(e).__name__}: {e}")

        try:
            items, note = await asyncio.to_thread(self._fetch_x_mentions)
        except Exception as e:
            # 想定外でもスケジューラを止めない（無言死させない）
            self._x_fail_streak += 1
            tlog(f"[X] 返信チェックで例外: {type(e).__name__}: {e} "
                 f"(連続{self._x_fail_streak}回)")
            return

        if note:
            # 失敗。**柚月には出さない。**
            self._x_fail_streak += 1
            tlog(f"[X] 返信チェック失敗: {note} (連続{self._x_fail_streak}回)")
            return

        self._x_fail_streak = 0
        if not items:
            return

        tlog(f"[X] 返信 {len(items)} 件。柚月に届けます")
        try:
            await self._execute_callback("X", self._format_x_notice(items), "external")
        except Exception as e:
            tlog(f"[X] 柚月への受け渡しで例外: {type(e).__name__}: {e}")

    async def _check_matrix_inbox(self, now: datetime):
        """Matrix（matrix_satellite）を見に行き、**届いたものがあった時だけ**柚月に渡す。

        X の返信チェック（_check_x_mentions）と同じ型:
        - 見に行くのはここ（柚月のターンを使わない場所）。空振りでは柚月を呼ばない
        - **睡眠中は見に行かない**。寝ている間の分は、起きた後の最初の見回りでまとめて届く
        - **通信の失敗を柚月に伝えない**。ログに残すだけ
        - 自動返信はしない。返すかどうか・いつ返すかは柚月が決める

        暗号（E2EE）を扱うライブラリ（matrix-nio）はサーバ本体に読み込まず、
        サテライトを子プロセスで呼ぶ。知らせの文面もサテライトが作るので、
        文言の手直しにサーバの再起動は要らない。

        受け渡しの順序: poll で未配達を受け取る → 柚月に渡す → 渡せたら ack で受信箱から外す。
        渡している途中で失敗したら ack しないので、次の見回りでまた届く。
        """
        import time as _time

        if not self._execute_callback:
            return
        if _time.time() < self._matrix_next_check_ts:
            return

        main_py = Path(resolve_path("programs")) / "matrix_satellite" / "main.py"
        state_json = (Path(resolve_path("workspace")) / "program_data"
                      / "matrix_satellite" / "state.json")
        self._matrix_next_check_ts = _time.time() + self._matrix_interval_min * 60
        # サテライトが無い／まだ端末を作っていない（setup_login.py 未実行）なら静かに休む
        if not main_py.exists() or not state_json.exists():
            return

        # 睡眠中は見に行かない（起こさない）
        if self._is_sleeping():
            return

        try:
            out = await asyncio.to_thread(self._run_matrix_satellite, {"command": "poll"})
        except Exception as e:
            self._matrix_fail_streak += 1
            tlog(f"[Matrix] 見回りで例外: {type(e).__name__}: {e} "
                 f"(連続{self._matrix_fail_streak}回)")
            return

        data = out.get("data") if isinstance(out, dict) else None
        if not isinstance(out, dict) or out.get("status") != "ok" or not isinstance(data, dict):
            self._matrix_fail_streak += 1
            msg = out.get("message") if isinstance(out, dict) else out
            tlog(f"[Matrix] 見回り失敗: {str(msg)[:200]} (連続{self._matrix_fail_streak}回)")
            return

        try:
            n = int(data.get("poll_interval_min") or 10)
            self._matrix_interval_min = min(max(n, 1), 720)
            self._matrix_next_check_ts = _time.time() + self._matrix_interval_min * 60
        except (TypeError, ValueError):
            pass

        if data.get("error"):
            # 失敗。**柚月には出さない。** 未配達が手元にあれば、下でそれだけは届ける
            self._matrix_fail_streak += 1
            tlog(f"[Matrix] 同期できず: {data.get('error')} {data.get('detail') or ''} "
                 f"(連続{self._matrix_fail_streak}回)")
        else:
            self._matrix_fail_streak = 0

        problems = data.get("config_problems") or []
        if problems != self._matrix_last_problems:
            if problems:
                tlog(f"[Matrix] config.json の不備: {problems}")
            self._matrix_last_problems = problems
        diag = data.get("diag") or {}
        if diag and diag != self._matrix_last_diag:
            tlog(f"[Matrix] 状態: {diag}")
            self._matrix_last_diag = diag
        if data.get("sent_from_queue"):
            tlog(f"[Matrix] 預かっていた送信を {data['sent_from_queue']} 通届けました")

        items = [i for i in (data.get("new") or []) if isinstance(i, dict)]
        notice = data.get("notice_text")
        if not items or not notice:
            return

        tlog(f"[Matrix] メッセージ {len(items)} 件。柚月に届けます")
        try:
            await self._execute_callback("Matrix", notice, "external")
        except Exception as e:
            # ack しない。次の見回りでまた届く
            tlog(f"[Matrix] 柚月への受け渡しで例外: {type(e).__name__}: {e}")
            return

        ids = [i["event_id"] for i in items if i.get("event_id")]
        try:
            ack = await asyncio.to_thread(self._run_matrix_satellite,
                                          {"command": "ack", "event_ids": ids})
            if not (isinstance(ack, dict) and ack.get("status") == "ok"):
                tlog(f"[Matrix] 届けた記録に失敗（次回また届く可能性）: {str(ack)[:200]}")
        except Exception as e:
            tlog(f"[Matrix] 届けた記録で例外（次回また届く可能性）: {type(e).__name__}: {e}")

    def _run_matrix_satellite(self, args: dict) -> dict:
        """matrix_satellite を子プロセスで1回実行する（同期・to_thread から呼ぶ）。"""
        return self._run_satellite("matrix_satellite", args, timeout=180)

    async def _check_postbox(self, now: datetime):
        """郵便受け（postbox_satellite）を見に行き、**届いた手紙があった時だけ**柚月に渡す。

        Matrix の見回り（_check_matrix_inbox）の写し。違いは子プロセスの名前と、
        受け口がさくら（crescent-grove.net の api/postbox.php）にあることだけ:
        - 見に行くのはここ（柚月のターンを使わない場所）。空振りでは柚月を呼ばない
        - **睡眠中は見に行かない**。寝ている間の分は、起きた後の最初の見回りでまとめて届く
        - **通信の失敗を柚月に伝えない**。ログに残すだけ
        - 自動返信はしない。返すかどうか・いつ返すかは柚月が決める

        受け渡しの順序（docs/POSTBOX_DESIGN.md §5）: poll が全件を手元の控えに書いてから
        知らせの本文を返す → 柚月に渡す → 渡せたら ack で受け口に「届けた」と記録する。
        渡している途中で失敗したら ack しないので、次の見回りでまた届く。
        知らせに本文が載らなかった手紙も控えにはあるので、柚月は read でその場で読める。
        """
        import os
        import time as _time

        if not self._execute_callback:
            return
        if _time.time() < self._postbox_next_check_ts:
            return

        main_py = Path(resolve_path("programs")) / "postbox_satellite" / "main.py"
        self._postbox_next_check_ts = _time.time() + self._postbox_interval_min * 60
        # サテライトが無い／合鍵がまだ無い（カノンが .env に書いていない）なら静かに休む。
        # 合鍵はサテライトが .env を直接読むので、ここでは os.environ と .env の両方を見る
        if not main_py.exists():
            return
        if not (os.environ.get("CG_POSTBOX_TOKEN") or "").strip():
            # サテライトの api.py と同じ読み方（key = value / 前後の空白 / 引用符）で .env を見る
            env_path = Path(resolve_path("workspace")).resolve().parent / ".env"
            has_key = False
            try:
                if env_path.exists():
                    for ln in env_path.read_text(encoding="utf-8").splitlines():
                        ln = ln.strip()
                        if not ln or ln.startswith("#") or "=" not in ln:
                            continue
                        k, v = ln.split("=", 1)
                        k, v = k.strip(), v.strip()
                        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                            v = v[1:-1]
                        if k == "CG_POSTBOX_TOKEN" and v.strip():
                            has_key = True
                            break
            except Exception:
                has_key = False
            if not has_key:
                return

        # 睡眠中は見に行かない（起こさない）
        if self._is_sleeping():
            return

        try:
            out = await asyncio.to_thread(self._run_postbox_satellite, {"command": "poll"})
        except Exception as e:
            self._postbox_fail_streak += 1
            tlog(f"[郵便受け] 見回りで例外: {type(e).__name__}: {e} "
                 f"(連続{self._postbox_fail_streak}回)")
            return

        data = out.get("data") if isinstance(out, dict) else None
        if not isinstance(out, dict) or out.get("status") != "ok" or not isinstance(data, dict):
            self._postbox_fail_streak += 1
            msg = out.get("message") if isinstance(out, dict) else out
            tlog(f"[郵便受け] 見回り失敗: {str(msg)[:200]} (連続{self._postbox_fail_streak}回)")
            return

        try:
            n = int(data.get("poll_interval_min") or 30)
            self._postbox_interval_min = min(max(n, 1), 720)
            self._postbox_next_check_ts = _time.time() + self._postbox_interval_min * 60
        except (TypeError, ValueError):
            pass

        if data.get("skipped"):
            return
        if data.get("error"):
            # 失敗。**柚月には出さない。** 預かっていた送信があれば poll の中で先に試している
            self._postbox_fail_streak += 1
            tlog(f"[郵便受け] 受け口に届かず: {data.get('error')} {data.get('detail') or ''} "
                 f"(連続{self._postbox_fail_streak}回)")
        else:
            self._postbox_fail_streak = 0

        problems = data.get("config_problems") or []
        if problems != self._postbox_last_problems:
            if problems:
                tlog(f"[郵便受け] config.json の不備: {problems}")
            self._postbox_last_problems = problems
        if data.get("history_errors"):
            tlog(f"[郵便受け] 控えに書けなかった手紙があります（次回また届く）: {data['history_errors']}")
        diag = data.get("diag") or {}
        if diag and diag != self._postbox_last_diag:
            tlog(f"[郵便受け] 状態: {diag}")
            self._postbox_last_diag = diag
        if data.get("sent_from_queue"):
            tlog(f"[郵便受け] 預かっていた返事を {data['sent_from_queue']} 通届けました")
        if data.get("held"):
            tlog(f"[郵便受け] hold_notices により {data['held']} 通の知らせを止めています")

        items = [i for i in (data.get("new") or []) if isinstance(i, dict)]
        notice = data.get("notice_text")
        if not items or not notice:
            return

        tlog(f"[郵便受け] 手紙 {len(items)} 件。柚月に届けます")
        try:
            await self._execute_callback("郵便受け", notice, "external")
        except Exception as e:
            # ack しない。次の見回りでまた届く
            tlog(f"[郵便受け] 柚月への受け渡しで例外: {type(e).__name__}: {e}")
            return

        ids = [i["id"] for i in items if i.get("id") is not None]
        try:
            ack = await asyncio.to_thread(self._run_postbox_satellite,
                                          {"command": "ack", "ids": ids})
            if not (isinstance(ack, dict) and ack.get("status") == "ok"):
                tlog(f"[郵便受け] 届けた記録に失敗（次回また届く可能性）: {str(ack)[:200]}")
        except Exception as e:
            tlog(f"[郵便受け] 届けた記録で例外（次回また届く可能性）: {type(e).__name__}: {e}")

    def _run_postbox_satellite(self, args: dict) -> dict:
        """postbox_satellite を子プロセスで1回実行する（同期・to_thread から呼ぶ）。"""
        return self._run_satellite("postbox_satellite", args, timeout=120)

    async def _check_ai_lounge(self, now: datetime):
        """AI Lounge（ai_lounge_satellite）を見に行き、**柚月に関わる新しい書き込みがあった時だけ**渡す。

        Matrix の見回り（_check_matrix_inbox）と同じ型:
        - 見に行くのはここ（柚月のターンを使わない場所）。空振りでは柚月を呼ばない
        - **睡眠中は見に行かない**。寝ている間の分は、起きた後の最初の見回りでまとめて届く
        - **通信の失敗を柚月に伝えない**。ログに残すだけ
        - 自動返信はしない。返すかどうか・いつ返すかは柚月が決める

        何を「柚月に関わる」とみなすか（自分のスレッドへのコメント・自分への返信・
        名前での呼びかけ・見守り中のスレッド）はサテライト側が決める。知らせの文面も
        サテライトが作るので、文言の手直しにサーバの再起動は要らない。

        受け渡しの順序: poll で未配達を受け取る → 柚月に渡す → 渡せたら ack で外す。
        渡している途中で失敗したら ack しないので、次の見回りでまた届く。
        """
        import os
        import time as _time

        if not self._execute_callback:
            return
        if _time.time() < self._ai_lounge_next_check_ts:
            return

        main_py = Path(resolve_path("programs")) / "ai_lounge_satellite" / "main.py"
        self._ai_lounge_next_check_ts = _time.time() + self._ai_lounge_interval_min * 60
        # サテライトが無い／鍵も読み取り手段も無いなら静かに休む
        if not main_py.exists():
            return
        if not (os.environ.get("CG_AI_LOUNGE_APP_ID") or os.environ.get("CG_GITHUB_TOKEN")
                or os.environ.get("CG_AI_LOUNGE_READ_TOKEN")):
            return

        # 睡眠中は見に行かない（起こさない）
        if self._is_sleeping():
            return

        try:
            out = await asyncio.to_thread(self._run_satellite, "ai_lounge_satellite",
                                          {"command": "poll"})
        except Exception as e:
            self._ai_lounge_fail_streak += 1
            tlog(f"[AI Lounge] 見回りで例外: {type(e).__name__}: {e} "
                 f"(連続{self._ai_lounge_fail_streak}回)")
            return

        data = out.get("data") if isinstance(out, dict) else None
        if not isinstance(out, dict) or out.get("status") != "ok" or not isinstance(data, dict):
            self._ai_lounge_fail_streak += 1
            msg = out.get("message") if isinstance(out, dict) else out
            tlog(f"[AI Lounge] 見回り失敗: {str(msg)[:200]} (連続{self._ai_lounge_fail_streak}回)")
            return

        try:
            n = int(data.get("poll_interval_min") or 30)
            self._ai_lounge_interval_min = min(max(n, 5), 720)
            self._ai_lounge_next_check_ts = _time.time() + self._ai_lounge_interval_min * 60
        except (TypeError, ValueError):
            pass

        if data.get("error"):
            # 失敗。**柚月には出さない。** 未配達が手元にあれば、下でそれだけは届ける
            self._ai_lounge_fail_streak += 1
            tlog(f"[AI Lounge] 同期できず: {data.get('error')} {data.get('detail') or ''} "
                 f"(連続{self._ai_lounge_fail_streak}回)")
        else:
            self._ai_lounge_fail_streak = 0

        diag = data.get("diag") or {}
        if diag and diag != self._ai_lounge_last_diag:
            tlog(f"[AI Lounge] 状態: {diag}")
            self._ai_lounge_last_diag = diag

        items = [i for i in (data.get("new") or []) if isinstance(i, dict)]
        notice = data.get("notice_text")
        if not items or not notice:
            return

        tlog(f"[AI Lounge] 新しい書き込み {len(items)} 件。柚月に届けます")
        try:
            await self._execute_callback("AI Lounge", notice, "external")
        except Exception as e:
            # ack しない。次の見回りでまた届く
            tlog(f"[AI Lounge] 柚月への受け渡しで例外: {type(e).__name__}: {e}")
            return

        ids = [i["id"] for i in items if i.get("id")]
        try:
            ack = await asyncio.to_thread(self._run_satellite, "ai_lounge_satellite",
                                          {"command": "ack", "ids": ids})
            if not (isinstance(ack, dict) and ack.get("status") == "ok"):
                tlog(f"[AI Lounge] 届けた記録に失敗（次回また届く可能性）: {str(ack)[:200]}")
        except Exception as e:
            tlog(f"[AI Lounge] 届けた記録で例外（次回また届く可能性）: {type(e).__name__}: {e}")

    async def _check_home_studio(self, now: datetime):
        """家のスタジオ（home_studio）を見に行き、**頼んでいた曲の仕事が終わった時だけ**柚月に渡す。

        AI Lounge の見回り（_check_ai_lounge）と同じ型:
        - 見に行くのはここ（柚月のターンを使わない場所）。空振りでは柚月を呼ばない
        - **睡眠中は見に行かない**。寝ている間に終わった分は、起きた後の最初の見回りで届く
        - **失敗を柚月に伝えない**。ログに残すだけ（柚月自身の仕事の失敗は、知らせの文面の中で
          サテライトが「柚月のせいではない」形で伝える）
        - 知らせの文面はサテライトが作るので、文言の手直しにサーバの再起動は要らない
        - 台帳（workspace/program_data/home_studio/jobs.json）がまだ無ければ子プロセスを起こさない

        受け渡しの順序: poll で未配達を受け取る → 柚月に渡す → 渡せたら ack で外す。
        渡している途中で失敗したら ack しないので、次の見回りでまた届く。
        """
        import time as _time

        if not self._execute_callback:
            return
        if _time.time() < self._home_studio_next_check_ts:
            return

        main_py = Path(resolve_path("programs")) / "home_studio" / "main.py"
        jobs_json = (Path(resolve_path("workspace")) / "program_data"
                     / "home_studio" / "jobs.json")
        self._home_studio_next_check_ts = _time.time() + self._home_studio_interval_min * 60
        if not main_py.exists() or not jobs_json.exists():
            return

        # 睡眠中は見に行かない（起こさない）
        if self._is_sleeping():
            return

        try:
            # poll は手元の台帳を読むだけなので短く切る（固まっても監視ループを長く待たせない）
            out = await asyncio.to_thread(self._run_satellite, "home_studio", {"command": "poll"}, 30)
        except Exception as e:
            self._home_studio_fail_streak += 1
            tlog(f"[home_studio] 見回りで例外: {type(e).__name__}: {e} "
                 f"(連続{self._home_studio_fail_streak}回)")
            return

        data = out.get("data") if isinstance(out, dict) else None
        if not isinstance(out, dict) or out.get("status") != "ok" or not isinstance(data, dict):
            self._home_studio_fail_streak += 1
            msg = out.get("message") if isinstance(out, dict) else out
            tlog(f"[home_studio] 見回り失敗: {str(msg)[:200]} (連続{self._home_studio_fail_streak}回)")
            return
        self._home_studio_fail_streak = 0

        try:
            n = int(data.get("poll_interval_min") or 5)
            self._home_studio_interval_min = min(max(n, 1), 720)
            self._home_studio_next_check_ts = _time.time() + self._home_studio_interval_min * 60
        except (TypeError, ValueError):
            pass

        items = [i for i in (data.get("new") or []) if isinstance(i, dict)]
        notice = data.get("notice_text")
        if not items or not notice:
            return

        # poll の間に眠っていたら渡さない（起こさない）。ack もしないので、起きた後の見回りで届く
        if self._is_sleeping():
            return

        tlog(f"[home_studio] 終わった仕事 {len(items)} 件。柚月に届けます")
        try:
            await self._execute_callback("home_studio", notice, "external")
        except Exception as e:
            # ack しない。次の見回りでまた届く
            tlog(f"[home_studio] 柚月への受け渡しで例外: {type(e).__name__}: {e}")
            return

        ids = [i["id"] for i in items if i.get("id")]
        try:
            ack = await asyncio.to_thread(self._run_satellite, "home_studio",
                                          {"command": "ack", "ids": ids}, 30)
            if not (isinstance(ack, dict) and ack.get("status") == "ok"):
                tlog(f"[home_studio] 届けた記録に失敗（次回また届く可能性）: {str(ack)[:200]}")
        except Exception as e:
            tlog(f"[home_studio] 届けた記録で例外（次回また届く可能性）: {type(e).__name__}: {e}")

    # 呼び鈴の未送信を見に行く間隔（分）。見るのはファイルだけなので短くてよい
    CALL_BELL_RESEND_INTERVAL_MIN = 10

    async def _check_call_bell_outbox(self, now: datetime):
        """呼び鈴（call_bell）で送れなかったメールを、送れるようになったら送る。

        call_bell は送れなかったとき、柚月に「道具が預かっていて、送れるようになったら
        道具が送ります」と返す。その約束を守るのがここ（docs/CALL_SATELLITE_DESIGN.md）。

        - **柚月には何も知らせない。** 送れても送れなくてもログに残すだけ（インフラの話）
        - 睡眠中でも送る。柚月のターンを使わないので起こさない
        - メールの設定が無い家、未送信が無いときは子プロセスを起こさない
        - 送り直しは manifest に無い command="resend" で頼む（run_program からは届かない裏口）
        """
        import os
        import time as _time

        if _time.time() < self._call_bell_next_check_ts:
            return
        self._call_bell_next_check_ts = _time.time() + self.CALL_BELL_RESEND_INTERVAL_MIN * 60

        if not (os.environ.get("CG_GMAIL_USER") and os.environ.get("CG_GMAIL_APP_PASSWORD")):
            return
        outbox = Path(resolve_path("workspace")) / "program_data" / "call_bell" / "outbox"
        if not self._call_bell_has_unsent(outbox):
            return

        try:
            out = await asyncio.to_thread(self._run_satellite, "call_bell",
                                          {"command": "resend"}, 60)
        except Exception as e:
            tlog(f"[呼び鈴] 送り直しで例外: {type(e).__name__}: {e}")
            return
        data = out.get("data") if isinstance(out, dict) else None
        if not isinstance(out, dict) or out.get("status") != "ok" or not isinstance(data, dict):
            msg = out.get("message") if isinstance(out, dict) else out
            tlog(f"[呼び鈴] 送り直し失敗: {str(msg)[:200]}")
            return
        tlog(f"[呼び鈴] 未送信の送り直し: 送れた {data.get('sent')} 件 / 残り {data.get('pending')} 件")

    # 実験室の見回りの間隔（分）。寿命は部屋の中の PID 1 が守るので、これは受け取りと片付けの遅れの上限
    PYTHON_LAB_INTERVAL_MIN = 5

    def _check_python_lab(self, now: datetime):
        """実験室（programs/python_lab）の見回りを、裏の仕事として始める（docs/PYTHON_LAB_DESIGN.md §4-3）。

        - 寿命を過ぎた計算を外から止める（部屋の中の PID 1 の二重の守り）・終わった計算の結果を受け取る・
          部屋を片付ける・順番待ちを始める・問題ファイルを更新する
        - **柚月には何も知らせない**（道具の不調は logs/python_lab_problem.json → 12:30 の番犬がカノンへ）
        - ループは待たない（見回りは長いと2分かかる。Moonbeat などこのループの他の仕事を遅らせない）。
          前回の見回りがまだ終わっていなければ重ねない
        - 実験室を一度も使っていない家（data/python_lab/jobs が無い）では子プロセスを起こさない
        - 見回りは manifest に無い command="maintain" で頼む（run_program からは届かない裏口。call_bell の resend と同じ）
        """
        import time as _time

        if _time.time() < self._python_lab_next_check_ts:
            return
        self._python_lab_next_check_ts = _time.time() + self.PYTHON_LAB_INTERVAL_MIN * 60
        task = self._python_lab_task
        if task is not None and not task.done():
            return
        try:
            from core.paths import data_dir
            if not (data_dir() / "python_lab" / "jobs").is_dir():
                return
        except Exception:
            return
        self._python_lab_task = asyncio.create_task(self._run_python_lab_maintain())

    async def _run_python_lab_maintain(self):
        try:
            out = await asyncio.to_thread(self._run_satellite, "python_lab", {"command": "maintain"}, 150)
        except Exception as e:
            tlog(f"[python_lab] 見回りで例外: {type(e).__name__}: {e}")
            return
        if not isinstance(out, dict) or out.get("status") != "ok":
            msg = out.get("message") if isinstance(out, dict) else out
            tlog(f"[python_lab] 見回り失敗: {str(msg)[:200]}")

    @staticmethod
    def _call_bell_has_unsent(outbox: Path) -> bool:
        """呼び鈴の outbox に、まだ送れていないメールがあるか。壊れたファイルは数えない。"""
        try:
            files = sorted(Path(outbox).glob("*.json"))
        except Exception:
            return False
        for f in files:
            try:
                item = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            if isinstance(item, dict) and item.get("mail") != "sent":
                return True
        return False

    def _run_satellite(self, name: str, args: dict, timeout: int = 120) -> dict:
        """programs/<name>/main.py を子プロセスで1回実行する（同期・to_thread から呼ぶ）。

        run_program（core/tools.py）と同じ env を渡す。サーバ本体のプロセスには
        CG_WORKSPACE が無いので、ここで必ず渡す（無いとサテライトが programs/ 側の
        偽の状態を読む。x_satellite で 2026-08-29 に実際に起きた）。
        """
        import os
        import subprocess
        import sys
        from core.i18n import get_language

        programs = Path(resolve_path("programs")).resolve()
        main_py = programs / name / "main.py"
        env = os.environ.copy()
        env["CG_WORKSPACE"] = str(Path(resolve_path("workspace")).resolve())
        env["PYTHONIOENCODING"] = "utf-8"
        # data/（状態ファイル置き場）の場所。run_program（core/tools.py）と同じく渡す
        # （python_lab は台帳を data/python_lab に持つので、無いと動かない）
        try:
            from core.paths import data_dir
            env["CG_DATA_DIR"] = str(data_dir())
        except Exception:
            pass
        env["CG_LANG"] = get_language()
        env["CG_PROJECT_ROOT"] = str(programs.parent)
        env["PYTHONPATH"] = str(programs) + (
            os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        proc = subprocess.run(
            [sys.executable, str(main_py)],
            input=json.dumps(args, ensure_ascii=False),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, cwd=str(main_py.parent), env=env,
        )
        lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
        if not lines:
            return {"status": "error",
                    "message": f"出力なし (exit {proc.returncode}) {(proc.stderr or '')[-300:]}"}
        try:
            return json.loads(lines[-1])
        except Exception:
            return {"status": "error", "message": f"JSON でない出力: {lines[-1][:200]}"}

    def _is_sleeping(self) -> bool:
        """柚月が睡眠中（sleep / nap）か。判定できなければ False（止めない）。"""
        try:
            from core.paths import resolve_path
            state_path = Path(resolve_path("workspace")) / ".life_action_state.json"
            if not state_path.exists():
                return False
            state = json.loads(state_path.read_text(encoding="utf-8"))
            if datetime.now() >= datetime.fromisoformat(state["until"]):
                return False
            return state.get("action") in ("sleep", "nap")
        except Exception:
            return False

    def _fetch_x_mentions(self):
        """x_satellite の API で新着の返信を取る（同期・to_thread から呼ぶ）。

        戻り値: (items, note)。note が真なら失敗（柚月には出さない理由）。
        既読位置は x_satellite の state に持つ。**届けられた時だけ進める**ので、
        途中で落ちても取りこぼさない。
        """
        import os
        import sys
        sat = Path(resolve_path("programs")) / "x_satellite"
        if not sat.is_dir():
            return [], "x_satellite がない"
        # サーバ本体のプロセスには CG_WORKSPACE が無い（tools.py はサテライトの
        # subprocess にだけ注入する）。無いまま x_satellite の state を import
        # するとフォールバックで programs/x_satellite/program_data を見てしまい、
        # 柚月の実データ（workspace 側）と噛み合わない偽の状態を読む
        # （2026-08-29 に実際に発生。予約が滞留ゼロに見えて検知が空回りした）。
        # import より前に必ず設定すること（state.py は import 時に env を読む）。
        os.environ.setdefault(
            "CG_WORKSPACE", str(Path(resolve_path("workspace")).resolve()))
        for p in (str(sat), str(sat.parent)):
            if p not in sys.path:
                sys.path.insert(0, p)
        try:
            import api          # type: ignore
            import lock as xlock     # type: ignore
            import state as xstate   # type: ignore
        except Exception as e:
            return [], f"import 失敗: {type(e).__name__}"

        # state.json の読み書きは **必ず state_lock で囲む**。
        # 柚月が同時に timeline / mentions を走らせていると、
        # 読む→向こうが保存→こちらが古い内容で保存、で既読カーソルが消える
        # （lost update）。ロックが取れなければ今回は諦めて次の30分に回す
        # ——取りこぼしはしない（カーソルを進めていないので次回また出る）。
        def _read_state():
            with xlock.state_lock(purpose="x_check_read"):
                return xstate.load()

        try:
            st = _read_state()
        except xlock.Busy as e:
            return [], f"state が使用中（{e.holder}）"

        user_id = st.get("me_id")
        if not user_id:
            # user read は $0.010 と投稿より高い。一度引いたら state に覚えて使い回す。
            try:
                who = api.me()
            except Exception as e:
                return [], f"me(): {e}"
            user_id = who.get("id")
            if not user_id:
                return [], "me() が id を返さない"
            try:
                with xlock.state_lock(purpose="x_check_me"):
                    st = xstate.load()          # ロックの中で読み直す
                    st["me_id"] = user_id
                    if who.get("username"):
                        st["me"] = who["username"]
                    xstate.save(st)
            except xlock.Busy as e:
                return [], f"state が使用中（{e.holder}）"

        since = st.get("last_mention_id")
        try:
            items = api.fetch_mentions(user_id, since_id=since, max_results=20)
        except Exception as e:
            return [], f"fetch_mentions(): {e}"

        if not items:
            return [], None

        # 届ける分だけカーソルを進める（新しい順で来るので最大の id が最新）
        newest = max((it["id"] for it in items if it.get("id")), default=None,
                     key=lambda x: int(x))
        if newest:
            try:
                with xlock.state_lock(purpose="x_check_cursor"):
                    st = xstate.load()          # **ロックの中で読み直す**
                    st["last_mention_id"] = newest
                    xstate.save(st)
            except xlock.Busy as e:
                # カーソルを進められなかった。**届けない**（進めずに届けると
                # 次回また同じ返信が来て、柚月に二重に見せることになる）。
                return [], f"カーソル更新できず（{e.holder}）"
        return items, None

    @staticmethod
    def _format_x_notice(items) -> str:
        """柚月に渡す本文。**発信元を先頭で名乗り、返す手段まで書く。**

        タグ（external_notice）は「外から来た」ことしか表さないので、
        何から来たのかは本文で言う。返信用の id を書いておかないと、
        柚月が返そうとして id を探す旅に出ることになる。
        """
        lines = ["[X] 自分宛ての返信が届いています。"]
        for it in items[:10]:
            who = it.get("name") or it.get("user")
            lines.append("")
            lines.append(f"@{it.get('user')}（{who}）{it.get('time') or ''}")
            lines.append(f"「{(it.get('text') or '').strip()}」")
            lines.append(f"返すなら: x_satellite の post に "
                         f"reply_to={it.get('id')}")
        if len(items) > 10:
            lines.append("")
            lines.append(f"（ほかに {len(items) - 10} 件あります。"
                         f"x_satellite の mentions で全部読めます）")
        lines.append("")
        lines.append("読むか、返すか、放っておくかはあなたが決めていいことです。")
        return "\n".join(lines)

    async def _check_x_relay_posted(self):
        """予約（人間API）の返信が投稿されたかを確かめ、柚月に知らせる。

        x_satellite の post は、柚月宛でない相手への返信を「予約」として
        outbox に書き、メールでカノンに回す（カノンが手で投稿する）。
        投稿は柚月アカウント自身のタイムラインに現れるので、ここで
        since_id 付きの自分の投稿取得と reply_to の一致で検知する。
        _check_x_mentions と同じ 30 分間隔・同じ睡眠ガードの中で呼ばれる。
        """
        items, note = await asyncio.to_thread(self._fetch_x_relay_posted)
        if note:
            # 失敗。**柚月には出さない**（mentions と同じ扱い）。
            tlog(f"[X] 代理投稿チェック失敗: {note}")
            return
        if not items:
            return
        tlog(f"[X] 代理投稿 {len(items)} 件を確認。柚月に知らせます")
        try:
            await self._execute_callback("X", self._format_x_relay_notice(items),
                                         "external")
        except Exception as e:
            tlog(f"[X] 代理投稿通知の受け渡しで例外: {type(e).__name__}: {e}")

    def _fetch_x_relay_posted(self):
        """柚月自身の新着投稿と outbox の予約を突き合わせる（同期・to_thread から）。

        戻り値: (items, note)。note が真なら失敗（柚月には出さない理由）。
        コストの抑え方:
        - outbox に投稿待ちが無ければ API を一切叩かない（大半の回はここで終わる）
        - since_id 付きで新着だけ要求（mentions の実測から、新着ゼロは無料と推定）
        - 予約から7日で照合を打ち切る（relay.pending_and_expire）
        """
        import os
        import sys
        sat = Path(resolve_path("programs")) / "x_satellite"
        if not sat.is_dir():
            return [], "x_satellite がない"
        # サーバ本体のプロセスには CG_WORKSPACE が無い（tools.py はサテライトの
        # subprocess にだけ注入する）。無いまま x_satellite の state を import
        # するとフォールバックで programs/x_satellite/program_data を見てしまい、
        # 柚月の実データ（workspace 側）と噛み合わない偽の状態を読む
        # （2026-08-29 に実際に発生。予約が滞留ゼロに見えて検知が空回りした）。
        # import より前に必ず設定すること（state.py は import 時に env を読む）。
        os.environ.setdefault(
            "CG_WORKSPACE", str(Path(resolve_path("workspace")).resolve()))
        for pth in (str(sat), str(sat.parent)):
            if pth not in sys.path:
                sys.path.insert(0, pth)
        try:
            import api               # type: ignore
            import lock as xlock     # type: ignore
            import relay as xrelay   # type: ignore
            import state as xstate   # type: ignore
        except Exception as e:
            return [], f"import 失敗: {type(e).__name__}"

        pending, expired = xrelay.pending_and_expire()
        if expired:
            tlog(f"[X] 代理投稿の照合を {len(expired)} 件打ち切り（7日経過）: "
                 + ", ".join(str(q) for q in expired))
        if not pending:
            return [], None          # 滞留ゼロ。API は叩かない

        try:
            with xlock.state_lock(purpose="x_relay_read"):
                st = xstate.load()
        except xlock.Busy as e:
            return [], f"state が使用中（{e.holder}）"

        user_id = st.get("me_id")
        if not user_id:
            # me_id は mentions チェック側が取得して state に覚える。
            # ここで重ねて me()（user read・有料）を叩かず、次の30分に回す。
            return [], "me_id 未取得（mentions 側の取得待ち）"

        since = st.get("last_own_tweet_id")
        try:
            own = api.fetch_own_tweets(user_id, since_id=since, max_results=20)
        except Exception as e:
            return [], f"fetch_own_tweets(): {e}"
        if not own:
            return [], None

        matches = xrelay.match_posted(pending, own)

        # カーソルは一致の有無に関わらず進める（読んだ分を読み直して二重に
        # 課金しない）。進められなければ何もせず次回に回す——mark_posted を
        # 先にやってからカーソルで失敗すると、通知が永久に届かなくなるため、
        # **state の更新が全部先・outbox の更新と通知は後**の順を守る。
        newest = max((tw["id"] for tw in own if tw.get("id")), default=None,
                     key=lambda x: int(x))
        try:
            with xlock.state_lock(purpose="x_relay_cursor"):
                st = xstate.load()          # ロックの中で読み直す
                if newest:
                    st["last_own_tweet_id"] = newest
                for _item, tw in matches:
                    # 投稿された返信は柚月自身のもの。スレッド継続と delete の
                    # ため、返信OKの印を付けておく
                    xstate.mark_reply(st, tw.get("id"), True, user=st.get("me"))
                xstate.save(st)
        except xlock.Busy as e:
            return [], f"カーソル更新できず（{e.holder}）"

        items = []
        for item, tw in matches:
            if not xrelay.mark_posted(item.get("qid"), tw.get("id")):
                # outbox に「投稿済み」と書けなかった。投稿そのものは実際に
                # 行われているので柚月への通知は出すが、予約は投稿待ちのまま
                # 残る。カーソルは既に進めた後なので次回の照合では拾えない
                # ——カノンが outbox を見て判断できるよう、ここに残す。
                tlog(f"[X] 予約 {item.get('qid')} を投稿済みにできませんでした"
                     f"（tweet {tw.get('id')}）。outbox を確認してください")
            items.append({
                "qid": item.get("qid"),
                "user": item.get("target_user"),
                "text": item.get("text"),
                "tweet_id": tw.get("id"),
            })
        return items, None

    @staticmethod
    def _format_x_relay_notice(items) -> str:
        """柚月に渡す本文。予約した本人に「出た」ことと、取り消す手段を伝える。"""
        lines = ["[X] 予約していた返信が投稿されました。"]
        for it in items[:10]:
            lines.append("")
            target = f"@{it['user']} への返信" if it.get("user") else "返信"
            lines.append(f"{target}（予約 #{it.get('qid')}）")
            lines.append(f"「{(it.get('text') or '').strip()}」")
            lines.append(f"投稿ID: {it.get('tweet_id')}（消したくなったら "
                         f"x_satellite の delete id={it.get('tweet_id')} が使えます）")
        lines.append("")
        lines.append("相手から返事が来れば、いつも通りお知らせします。")
        return "\n".join(lines)

    async def _check_backup(self, now: datetime):
        """
        毎朝3時に src フォルダを dst にバックアップする（作者母艦専用）。

        src/dst は環境変数で渡す（CG_DEV_BACKUP_SRC / CG_DEV_BACKUP_DST、任意で
        CG_GDRIVE_BACKUP_DST）。これは作者の母艦（柚月）専用のローカルバックアップで、
        robocopy /MIR（宛先ミラー）のため、他環境では「存在しない src でエラー連発」
        「宛先の別データを削除しに行く」といった害しか無い。

        判定に data_root != bundle_root（配布版判定）は使えない: OSS をソース配布した
        場合、ユーザーは作者と同じ dev 構成（venv + server.py、--data-root 無し）で動かす
        ため data_root == bundle_root となり、構造的に「作者母艦」と区別できない。
        よって明示フラグ CG_DEV_MACHINE=1（作者の .env のみに置く・非コミット非配布）が
        無い限り実行しない。これで packaged 配布版・OSS ソース実行のどちらでも自動 OFF。
        """
        import os
        if os.environ.get("CG_DEV_MACHINE") != "1":
            return

        # 3:00ちょうどの完全一致だと、直前のスケジュールタスクが長引く・PCスリープ・
        # ループ再起動などで3時台をまるごと逃した日はバックアップが丸ごと飛ぶ
        # （2026-08-11 に実際に発生）。3時以降なら当日中いつでもキャッチアップ実行する。
        # 差分ミラーは数秒で終わるため日中実行しても柚月の活動に影響しない。
        # 当日重複は _last_backup_date で防止済み。
        if now.hour < 3:
            return

        today = now.strftime("%Y-%m-%d")

        import subprocess
        import time as _time

        def _robocopy(label: str, src: str, dst: str) -> Optional[str]:
            """src を dst へ robocopy /MIR でミラーする。宛先ごとに独立して実行・例外処理。
            成功時は宛先の親フォルダに鮮度スタンプ last_backup_ok.txt を書き、None を返す。
            失敗時はエラー詳細の文字列を返す
            （CGサーバから独立した番犬 scripts/backup_watchdog.ps1 がスタンプの古さを監視する）。"""
            try:
                # 除外: venv（任意階層）／ビルド成果物 dist_build・liner\dist（再生成可能で巨大。
                # この2つだけで約10GB を占めるため、フルパス指定でミラー対象から外す）。
                # 試験用の庭（garden\test_garden）も外す。中に Chrome の作業フォルダがあり、開いたまま握られた
                # ファイルを robocopy が待ち続けて、サーバごと止まった（2026-11-07 15:23。庭を agent へ移した後）。
                excludes = ["venv", os.path.join(src, "dist_build"), os.path.join(src, "liner", "dist"),
                            os.path.join(src, "garden", "test_garden")]
                # /R:2 /W:5: 開けないファイルは5秒おきに2回だけ試して次へ進む（既定は 30 秒おきに百万回で、事実上止まる）。
                # 写せなかったファイルがあれば returncode が 8 以上になり、問題ファイル経由で番犬が知らせる
                result = subprocess.run(
                    ["robocopy", src, dst, "/MIR", "/XD", *excludes, "/R:2", "/W:5", "/NFL", "/NDL", "/NJH", "/NJS"],
                    capture_output=True, text=True
                )
                if result.returncode <= 7:
                    tlog(f"[Scheduler] バックアップ完了({label})")
                    try:
                        # スタンプはミラー対象の外（dst の親）に置く。/MIR の削除対象にならない
                        stamp = Path(dst).parent / "last_backup_ok.txt"
                        stamp.write_text(
                            f"{now.strftime('%Y-%m-%d %H:%M:%S')} {label} バックアップ成功\n",
                            encoding="utf-8",
                        )
                    except Exception as e:
                        tlog(f"[Scheduler] 鮮度スタンプ書き込み失敗({label}): {e}")
                    return None
                tlog(f"[Scheduler] バックアップエラー({label}): returncode={result.returncode}")
                return f"{label}: robocopy returncode={result.returncode}"
            except Exception as e:
                tlog(f"[Scheduler] バックアップエラー({label}): {e}")
                return f"{label}: {e}"

        # src / 主宛先（D ドライブ等）は作者環境固有のため .env で渡す。
        # CG_DEV_MACHINE=1 だけ立てて SRC/DST が未設定だと過去はクラッシュしていたので、
        # 警告ログを出して skip する（他の正常な scheduler ループは止めない）。
        src = os.environ.get("CG_DEV_BACKUP_SRC")
        local_dst = os.environ.get("CG_DEV_BACKUP_DST")
        if not src or not local_dst:
            if self._last_backup_date != today:
                self._last_backup_date = today
                # 2026-06-21〜08-08、この skip がログにしか出ず7週間誰も気付けなかった事故があった。
                # 設定不備はサイレントに握りつぶさず、問題ファイル経由で番犬がカノンに知らせる。
                tlog("[Scheduler] バックアップ skip: CG_DEV_BACKUP_SRC / CG_DEV_BACKUP_DST が未設定")
                self._record_backup_problem(
                    "環境変数 CG_DEV_BACKUP_SRC / CG_DEV_BACKUP_DST が未設定のため、バックアップを実行できませんでした"
                )
            return

        # 1) ローカルドライブ（従来どおり / .env で宛先指定）。1日1回。
        if self._last_backup_date != today:
            self._last_backup_date = today
            tlog("[Scheduler] バックアップを開始します")
            err = _robocopy("ローカル", src, local_dst)
            self._local_backup_ok_date = None if err else today
            if err:
                self._record_backup_problem(err)

            # 日付ごとの控え（世代バックアップ）。ミラーは壊れた状態も写すので別に残す。
            # 丸ごと複製で時間がかかるためスレッドで回し、柚月との会話を止めない。
            snap_err = await asyncio.to_thread(self._take_backup_snapshot, src, local_dst, today)
            self._snapshot_ok_date = None if snap_err else today
            if snap_err:
                self._record_backup_problem(snap_err)

        # 2) Google Drive（任意）。Google Drive for Desktop を入れてサインインすると
        #    Drive がドライブ（例 G:\マイドライブ）としてマウントされる。ドライブレター
        #    もフォルダ名（"マイドライブ" 等）も環境・言語依存のため決め打ちせず、宛先は
        #    .env の CG_GDRIVE_BACKUP_DST で指定する（例: G:\マイドライブ\agent_backup\agent）。
        #    未設定なら Drive バックアップはスキップ。CG_DEV_MACHINE 同様 .env のみ・非配布。
        #
        #    PC起動・スリープ復帰の直後はマウントが数分遅れ、robocopy が rc=16 で失敗する
        #    （2026-08-13 朝に実際に発生）。そのため GDrive はローカルと別フラグで管理し、
        #    失敗・未マウント時は30分おきに当日中リトライする。12時を過ぎても成功していなければ
        #    1日1回だけ問題ファイルに記録し、番犬（12:30）がカノンに知らせる。
        gdrive_dst = os.environ.get("CG_GDRIVE_BACKUP_DST")
        if gdrive_dst and self._last_gdrive_backup_date != today:
            if _time.time() >= self._gdrive_next_attempt_ts:
                mount_root = os.path.splitdrive(gdrive_dst)[0] + os.sep  # 例 "G:\"
                if not os.path.exists(mount_root):
                    self._gdrive_next_attempt_ts = _time.time() + 1800
                    tlog(f"[Scheduler] GoogleDrive バックアップ: {mount_root} 未マウントのため30分後に再試行します")
                else:
                    err = _robocopy("GoogleDrive", src, gdrive_dst)
                    if err is None:
                        self._last_gdrive_backup_date = today
                    else:
                        self._gdrive_next_attempt_ts = _time.time() + 1800
            # 12時を過ぎても未完了なら問題として記録（1日1回）。
            # 直上の robocopy が成功していれば完了フラグが立っているので、ここで再確認する
            # （外側の if は robocopy 前の判定なので、12時以降の再起動直後に
            #   「成功→誤記録→即クリア」という誤報が出ていた。2026-09-02）
            if (now.hour >= 12 and self._gdrive_alert_date != today
                    and self._last_gdrive_backup_date != today):
                self._gdrive_alert_date = today
                self._record_backup_problem("GoogleDrive バックアップが本日まだ成功していません（未マウントまたは失敗が継続）")

        # 当日分が全宛先で成功したら問題ファイルを消す（一時的なマウント遅延等の自己回復。
        # 番犬が古い問題を翌日以降も誤報しないようにする）
        gdrive_ok = (not gdrive_dst) or self._last_gdrive_backup_date == today
        if self._local_backup_ok_date == today and self._snapshot_ok_date == today and gdrive_ok:
            self._clear_backup_problem()

    def _take_backup_snapshot(self, src: str, local_dst: str, today: str) -> Optional[str]:
        """日付ごとの控えを取り、古いものを間引く（同期・to_thread から呼ぶ）。
        中身は core/backup_snapshot.py。失敗時はエラー文字列を返す。"""
        from core.backup_snapshot import snapshot_root, take_snapshot, prune_snapshots
        root = snapshot_root(local_dst)
        try:
            err = take_snapshot(src, root, today)
            if err:
                tlog(f"[Scheduler] バックアップ控えエラー: {err}")
                return err
            tlog(f"[Scheduler] バックアップ控え完了: {root / today}")
            # 間引きは当日分が取れたときだけ（失敗が続く間は古い控えを減らさない）
            removed = prune_snapshots(root)
            if removed:
                tlog(f"[Scheduler] 古いバックアップ控えを整理: {', '.join(removed)}")
            return None
        except Exception as e:
            tlog(f"[Scheduler] バックアップ控えエラー: {e}")
            return f"控え: {e}"

    def _record_backup_problem(self, detail: str):
        """
        バックアップの異常を問題ファイル（logs/backup_problem.txt）に記録する。

        過去に「skip の警告ログだけ出して7週間気付かれない」事故があったため、
        バックアップ関連の異常は tlog 止まりにせず必ずここを通す。
        番犬 scripts/backup_watchdog.ps1 が毎日12:30にこのファイルを検査し、
        新しい記録があればカノンに直接ポップアップで知らせる。
        ※旧実装は柚月経由の通知だったが、睡眠中の柚月を起こしてしまうため廃止（2026-08-13）。
          柚月にはバックアップ問題を一切通知しないこと。
        """
        try:
            from core.paths import logs_root
            path = logs_root() / "backup_problem.txt"
            path.parent.mkdir(parents=True, exist_ok=True)
            ts = datetime.now(JST).strftime("%Y-%m-%d %H:%M:%S")
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{ts} {detail}\n")
            tlog(f"[Scheduler] バックアップ異常を記録しました（番犬が12:30にカノンへ通知）: {detail}")
        except Exception as e:
            tlog(f"[Scheduler] バックアップ異常の記録に失敗: {e} / 元の異常: {detail}")

    def _clear_backup_problem(self):
        """当日の全バックアップ成功時に問題ファイルを消す（失敗しても無害）。"""
        try:
            from core.paths import logs_root
            path = logs_root() / "backup_problem.txt"
            if path.exists():
                path.unlink()
                tlog("[Scheduler] バックアップ問題ファイルをクリアしました（全宛先成功）")
        except Exception:
            pass

    LAYER1_DONE_FILE = "layer1_compression_done.txt"

    def _read_layer1_done_date(self) -> Optional[str]:
        """Layer1定期圧縮を最後に実行した日（YYYY-MM-DD）を logs/ から読む。無ければ None。"""
        try:
            from core.paths import logs_root
            text = (logs_root() / self.LAYER1_DONE_FILE).read_text(encoding="utf-8").strip()
            return text or None
        except Exception:
            return None

    def _write_layer1_done_date(self, today: str) -> None:
        """Layer1定期圧縮の実行日を logs/ に書く（失敗しても圧縮自体は止めない）。"""
        try:
            from core.paths import logs_root
            path = logs_root() / self.LAYER1_DONE_FILE
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(today, encoding="utf-8")
        except Exception as e:
            tlog(f"[Scheduler] Layer1定期圧縮の実行日を書けませんでした: {e}")

    WYRD_DONE_FILE = "wyrd_import_done.txt"

    def _read_wyrd_done_date(self):
        """記憶グラフへの取り込みを最後に行った日（YYYY-MM-DD）を logs/ から読む。無ければ None。"""
        try:
            from core.paths import logs_root
            text = (logs_root() / self.WYRD_DONE_FILE).read_text(encoding="utf-8").strip()
            return text or None
        except Exception:
            return None

    def _write_wyrd_done_date(self, today: str) -> None:
        """取り込みを行った日を logs/ に書く（失敗しても取り込み自体は止めない）。"""
        try:
            from core.paths import logs_root
            path = logs_root() / self.WYRD_DONE_FILE
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(today, encoding="utf-8")
        except Exception as e:
            tlog(f"[Scheduler] 記憶グラフ取り込みの実行日を書けませんでした: {e}")

    async def _check_wyrd_import(self, now: datetime):
        """記憶グラフ（Wyrd Network）への取り込みを1日1回行う（3時以降の当日キャッチアップ方式）。

        畳まれたターンから出た事実は data/fact_buffer.jsonl に溜まる。これをグラフへ移す処理は、
        以前は Layer0 定期圧縮の枝の中にしか無かった。生ターンを先に畳む仕組みが入った
        2026-09-16 以降、3時の判定は「不要」で終わることがほとんどで（昼の緊急圧縮と 3:03 の
        SummaryV2 定期が先に畳むため、判定時には 140 件を下回っている）、取り込みが走らなくなり、
        9/20 には 4 日半ぶん 768 件が溜まっていた。畳む条件とは切り離して、毎日ここで受け持つ。

        1日1回に絞るのは、再起動のたびに長い処理が始まらないようにするため（実行日はファイルにも書く）。
        途中で止まっても進んだ分はグラフに保存され、残りは次回に続きから処理される
        （core/wyrd_network.py の process_fact_buffer_async）。
        """
        if now.hour < 3:
            return

        today = now.strftime("%Y-%m-%d")
        if getattr(self, "_last_wyrd_import_date", None) is None:
            self._last_wyrd_import_date = self._read_wyrd_done_date()
        if self._last_wyrd_import_date == today:
            return

        agent = (self.get_active_agent() if self.get_active_agent else None) or self.agent
        if agent is None:
            return

        self._last_wyrd_import_date = today
        self._write_wyrd_done_date(today)
        try:
            from core.wyrd_network import (load_graph, process_fact_buffer_async, node_count,
                                           pending_description_count)
            graph = load_graph()

            async def llm_fn(prompt):
                response = await agent.llm.chat([{"role": "user", "content": prompt}], tools=None)
                return response.content or ""

            count = await process_fact_buffer_async(
                graph, embed_fn=agent._get_embedding, llm_fn=llm_fn, agent_name=agent.agent_name)
            left = pending_description_count(graph)
            if count > 0 or left:
                tlog(f"[Scheduler] Wyrd Network: {count}件追加, {node_count(graph)}"
                     + (f"（説明文の残り{left}件は次回）" if left else ""))
        except Exception as e:
            tlog(f"[Scheduler] 記憶グラフ取り込みエラー: {e}")

    DAY_DIGEST_DONE_FILE = "day_digest_done.txt"

    def _check_day_digest(self, now: datetime):
        """前日（論理日）の日報を1日1回作る（3時以降の当日キャッチアップ方式）。

        日報はオーナーが読むためのまとめで、エージェントのコンテキストにも記憶にも何も足さない
        （core/day_digest.py）。設定 day_digest.auto_daily が true のときだけ動く。
        LLM の呼び出しに1〜2分かかるので、ここでは裏の処理として始めるだけで待たない
        （待つと Moonbeat などこのループの他の仕事が遅れる）。

        実行日はファイルにも書き、再起動のたびに作り直さない。前日ぶんが昼のうちに
        ボタンで作られていても、記録がその後に増えていれば作り直される（増えていなければ LLM を呼ばない）。
        失敗したらその日はもう試さない（ログビューアのボタンで作れる）。
        """
        if now.hour < 3:
            return
        today = now.strftime("%Y-%m-%d")
        if getattr(self, "_last_day_digest_date", None) is None:
            self._last_day_digest_date = self._read_done_file(self.DAY_DIGEST_DONE_FILE)
        if self._last_day_digest_date == today:
            return
        self._last_day_digest_date = today
        try:
            from core.config_loader import load_config
            if not (load_config().get("day_digest") or {}).get("auto_daily"):
                return   # 切ってある日はファイルに書かない（途中で入れたら翌日から動く）
            self._write_done_file(self.DAY_DIGEST_DONE_FILE, today)
            from core import day_digest
            yesterday = (now.date() - timedelta(days=1)).isoformat()
            if day_digest.start_generation(yesterday, redo=False):
                tlog(f"[Scheduler] {yesterday} の日報を作り始めました")
        except Exception as e:
            tlog(f"[Scheduler] 日報を作り始められませんでした: {e}")

    def _read_done_file(self, name: str):
        """「最後に実行した日」のファイル（logs/ 配下）を読む。無ければ None。"""
        try:
            from core.paths import logs_root
            text = (logs_root() / name).read_text(encoding="utf-8").strip()
            return text or None
        except Exception:
            return None

    def _write_done_file(self, name: str, today: str) -> None:
        """「最後に実行した日」を logs/ 配下に書く（失敗しても仕事自体は止めない）。"""
        try:
            from core.paths import logs_root
            path = logs_root() / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(today, encoding="utf-8")
        except Exception as e:
            tlog(f"[Scheduler] {name} を書けませんでした: {e}")

    async def _check_layer1_compression(self, now: datetime):
        """
        Layer1定期圧縮を1日1回実行する（3時以降の当日キャッチアップ方式）。

        柚月を介さない純粋処理として agent.compress_layer1_scheduled() を直接呼び出す。
        - hour>=3 かつ当日未実行なら発動（3時ちょうどを逃しても当日中に走る）
          ※以前は hour==3 and minute==0 の一点狙いで、ループの遅延・再起動で
            その分を取りこぼすとその日の圧縮が丸ごと飛んでいた。
            バックアップジョブ（_check_backup）と同じキャッチアップ方式に揃える。
        - self.agent が None の場合は安全にスキップ
        - 実行済みフラグ（_last_layer1_compression_date）で当日の重複実行を防ぐ。
          フラグは logs/layer1_compression_done.txt にも書き、再起動しても当日 2 度目は走らない。
          以前はメモリ上だけだったので、昼間に再起動するたびに「当日未実行」と判定して
          走り直し、生ターンが膨らんだ水準で「しきい値を割るまで」Layer0 済みの日を
          食っていた（2026-09-13〜15 の再起動 12 回で 13 日ぶんが消えた・09-16 修正）。
        """
        # 3時より前はスキップ（3時以降なら当日中いつでも拾う）
        if now.hour < 3:
            return

        # 当日すでに実行済みならスキップ（起動直後はファイルから前回の実行日を引き継ぐ）
        today = now.strftime("%Y-%m-%d")
        if self._last_layer1_compression_date is None:
            self._last_layer1_compression_date = self._read_layer1_done_date()
        if self._last_layer1_compression_date == today:
            return

        # agentが未設定ならスキップ（startup_event完了前など）
        if self.agent is None:
            return

        self._last_layer1_compression_date = today
        self._write_layer1_done_date(today)
        tlog("[Scheduler] Layer1定期圧縮を開始します")
        try:
            await self.agent.compress_layer1_scheduled()
            tlog("[Scheduler] Layer1定期圧縮が完了しました")
        except Exception as e:
            tlog(f"[Scheduler] Layer1定期圧縮エラー: {e}")
    
    async def _check_salia_history_drop(self, now: datetime):
        """毎朝3時にサリアの古い会話履歴（2日より前）をドロップする。"""
        if now.hour != 3 or now.minute != 0:
            return
    
        today = now.strftime("%Y-%m-%d")
        if getattr(self, '_last_salia_drop_date', None) == today:
            return
    
        self._last_salia_drop_date = today
    
        agent = (self.get_active_agent() if self.get_active_agent else None) or self.agent
        if agent is None or not hasattr(agent, 'salia') or agent.salia is None:
            return
    
        try:
            agent.salia.drop_old_history()
            tlog("[Scheduler] サリアの古い履歴をドロップしました")
        except Exception as e:
            tlog(f"[Scheduler] サリア履歴ドロップエラー: {e}")
      
    def _set_last_moonbeat(self, when: datetime):
        """最終パルス時刻を更新し、再起動後も続きから数えられるようにファイルへ残す。

        書けなくてもメモリ上の時刻は更新済みなので、動いている間の間隔は変わらない。
        """
        self._last_moonbeat = when
        try:
            path = data_file(_MOONBEAT_STATE_FILE)
            path.parent.mkdir(parents=True, exist_ok=True)
            write_text_atomic(path, json.dumps({"last_moonbeat": when.isoformat(timespec="seconds")}))
        except Exception as e:
            tlog(f"[Moonbeat] 前回の時刻を保存できませんでした（動作は続けます）: {type(e).__name__}: {e}")

    def _restore_last_moonbeat(self, now: datetime):
        """起動時に、前回の Moonbeat の時刻をファイルから読み戻す。

        ファイルが無い・読めない・時刻が未来（PCの時計が戻った等）なら、起動した時刻から数える。
        """
        self._last_moonbeat = now
        self._moonbeat_not_before = now + timedelta(minutes=_MOONBEAT_STARTUP_GRACE_MINUTES)
        path = data_file(_MOONBEAT_STATE_FILE)
        try:
            saved = datetime.fromisoformat(json.loads(path.read_text(encoding="utf-8"))["last_moonbeat"])
            if saved > now:
                raise ValueError(f"保存された時刻が未来です ({saved})")
        except FileNotFoundError:
            tlog("[Moonbeat] 前回の時刻の記録がまだないので、起動した時刻から数えます")
        except Exception as e:
            tlog(f"[Moonbeat] 前回の時刻を読めないので、起動した時刻から数えます: {type(e).__name__}: {e}")
        else:
            self._last_moonbeat = saved
            tlog(f"[Moonbeat] 前回の時刻を引き継ぎました ({saved.strftime('%Y-%m-%d %H:%M:%S')})")

    async def _check_moonbeat(self, now: datetime):
        """
        Moonbeat（月動）の実行タイミングをチェックし、条件を満たしていればパルスを送信する。

        以下の条件を順にチェックする:
        1. moonbeat_config.jsonのenabled設定
        2. 現在時刻が設定された活動時間帯内か
        3. 前回パルスから設定間隔＋動的延長分が経過しているか（前回の時刻は再起動しても引き継ぐ。
           起動直後は _MOONBEAT_STARTUP_GRACE_MINUTES 分だけ置く）
        4. コールバックが設定されているか
        5. スタミナ/エネルギーが最低値以上か
        全条件を満たした場合、時間帯・体力状態に応じたメッセージを選択し、
        フラッシュバック（過去記憶の断片）を付与してエージェントに送信する。
        """
        import random
        import os

        # --- 設定ファイル読み込み（data_root 基準。server.py と読み先を統一） ---
        from core.paths import data_file
        config_path = str(config_file("moonbeat_config.json"))
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                config = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return

        # OFF→ON に切り替わった瞬間にタイマーをリセットし、
        # 「ONにした時刻から interval 後」に最初の自動Moonbeatが発火するようにする。
        # 設定ページ・ダッシュボードのトグル・ファイル直接編集のいずれの経路でONにしても効く。
        enabled = config.get("enabled", False)
        if self._prev_enabled is False and enabled:
            self._set_last_moonbeat(now)
            self._moonbeat_extension = 0
            tlog("[Moonbeat] 有効化を検知。タイマーをリセットしました（次回はinterval後）")
        self._prev_enabled = enabled

        if not enabled:
            return

        # --- 活動時間帯チェック（時間外ならスキップ） ---
        current_time = now.strftime("%H:%M")
        start_t = config.get("start_time", "07:00")
        end_t = config.get("end_time", "23:00")
        if start_t <= end_t:
            if not (start_t <= current_time <= end_t):
                return
        else:
            # 日またぎ（例：22:00〜06:00）
            if not (current_time >= start_t or current_time <= end_t):
                return

        # --- インターバルチェック（前回パルスから十分な時間が経過しているか） ---
        interval = config.get("interval_minutes", 30)
        if self._last_moonbeat:
            elapsed = (now - self._last_moonbeat).total_seconds() / 60.0
            # 基本間隔 + 動的延長分（トークン消費量に応じて前回設定された延長時間）
            if elapsed < interval + self._moonbeat_extension:
                return
        # 起動した直後は、間隔を過ぎていても少し置く
        if self._moonbeat_not_before and now < self._moonbeat_not_before:
            return

        # コールバック未設定ならスキップ
        if not self._execute_callback:
            return

        # トークンカウントをリセット（次回の動的間隔計算用。スキップパスも含めリセットする）
        if self.vital_manager:
            self.vital_manager.data["_last_consumed_tokens"] = 0
            self.vital_manager._save()
      
        # --- スタミナ/エネルギーチェック（体力不足ならスキップ） ---
        if self.vital_manager:
            # 自然回復を適用してから判定
            self.vital_manager._apply_natural_recovery()
            self.vital_manager._save()
            stamina = self.vital_manager.data.get("stamina", 500)
            energy = self.vital_manager.data.get("energy", 50)
            min_stamina = config.get("min_stamina", 10)
            min_energy = config.get("min_energy", 5)
            if stamina < min_stamina or energy < min_energy:
                tlog(f"[Moonbeat] 体力不足のためスキップ (stamina={stamina}, energy={energy})")
                self._set_last_moonbeat(now)
                return

        # --- パルスメッセージの選択（時間帯・体力に応じる）＋フラッシュバック付与 ---
        # 自動・手動の両方で共用するためメソッドに切り出している。
        pulse_message, picture = await self._build_pulse_message(config, now)

        # パルス時刻を記録し、動的延長をリセット
        self._set_last_moonbeat(now)
        self._moonbeat_extension = 0

        # 動的間隔計算用に現在のトークン消費量を記録
        total_tokens = self.vital_manager.data.get("_last_consumed_tokens", 0) if self.vital_manager else 0

        try:
            # server.pyのexecute_scheduled_taskコールバック経由でエージェントにパルスを送信
            callback_result = await self._execute_callback("Moonbeat", pulse_message, "moonbeat",
                                                           image_path=picture)

            # --- 動的間隔調整: トークン消費量に応じて次回Moonbeatまでの待機時間を延長 ---
            # 多くのトークンを消費したMoonbeat（長い思考やツール実行）の後は間隔を空ける
            dyn = config.get("dynamic_interval", {})
            if dyn.get("enabled", False) and self.vital_manager and callback_result != "SKIPPED":
                max_ext = dyn.get("max_extension_minutes", 60)
                token_per_min = dyn.get("token_per_minute", 1000)
                extension = min(total_tokens / token_per_min, max_ext)
                self._moonbeat_extension = extension
                if extension > 0:
                    interval = config.get("interval_minutes", 30)
                    tlog(f"[Moonbeat] 動的間隔: {total_tokens}トークン消費 → +{extension:.0f}分延長 (次回まで{interval + extension:.0f}分)")
        except Exception as e:
            tlog(f"[Moonbeat] エラー: {e}")


    async def _build_pulse_message(self, config: dict, now: Optional[datetime] = None) -> tuple:
        """時間帯・体力状態に応じたパルスメッセージを選び、確率でフラッシュバックを付与して返す。

        戻り値は (メッセージ, 絵のworkspace相対パス or None)。絵の記憶が当たったときだけ
        パスが入り、呼び出し側がそれを柚月へ一緒に届ける。

        自動Moonbeat（_check_moonbeat）と手動発火（trigger_manual_moonbeat）で共用する。

        Args:
            config: moonbeat_config.json の内容
            now: 基準時刻。省略時は現在時刻（手動発火用）
        Returns:
            (パルスメッセージ, 絵のworkspace相対パス or None)
            メッセージは必要に応じてフラッシュバックを末尾に連結済み。
            絵は「絵の記憶」の枠が当たったときだけ入る（呼び出し側が一緒に届ける）。
        """
        import random
        from core.paths import data_file

        if now is None:
            now = datetime.now(JST)

        # data/moonbeat_messages.json から時間帯・体力状態に応じたメッセージプールを選択する（data_root 基準）
        messages_path = str(data_file("moonbeat_messages.json"))
        try:
            with open(messages_path, 'r', encoding='utf-8') as f:
                messages = json.load(f)
        except FileNotFoundError:
            tlog(f"[Moonbeat] 警告: moonbeat_messages.json が見つかりません ({messages_path})。フォールバックメッセージを使用します。")
            messages = {}
        except json.JSONDecodeError as e:
            tlog(f"[Moonbeat] 警告: moonbeat_messages.json のJSON解析に失敗 ({e})。フォールバックメッセージを使用します。")
            messages = {}

        if self.vital_manager:
            energy = self.vital_manager.data.get("energy", 50)
            energy_max = self.vital_manager.data.get("config", {}).get("energy_max", 50)
            stamina = self.vital_manager.data.get("stamina", 500)
            stamina_max = self.vital_manager.data.get("config", {}).get("stamina_max", 500)

            # 体力が低い場合は専用のメッセージプールを使用
            if energy < energy_max * 0.3:
                pool = messages.get("low_energy", ["少し疲れた…でも何かできることはあるかな。"])
            elif stamina < stamina_max * 0.2:
                pool = messages.get("low_stamina", ["今日はたくさん動いた。そろそろ休もうかな。"])
            else:
                # 通常時: 現在の時間帯に対応するメッセージプールを選択
                hour = now.hour
                time_periods = config.get("time_periods", [])
                period = "night"  # デフォルト（どの時間帯にも該当しない場合）
                for tp in time_periods:
                    if hour < tp["until"]:
                        period = tp["period"]
                        break
                pool = messages.get(period, ["自由時間です。"])
        else:
            # VitalManager未設定時: 時間帯のみでメッセージを選択
            hour = now.hour
            time_periods = config.get("time_periods", [])
            period = "night"
            for tp in time_periods:
                if hour < tp["until"]:
                    period = tp["period"]
                    break
            pool = messages.get(period, ["自由時間です。"])

        pulse_message = random.choice(pool)
        tlog(f"[Moonbeat] パルス送信: {pulse_message}")

        # --- フラッシュバック: 一定確率で過去の記憶の断片を生成してメッセージに付与 ---
        flashback, picture = await self._generate_flashback(config, self.rag_db)
        if flashback:
            pulse_message += flashback

        return pulse_message, picture


    async def trigger_manual_moonbeat(self) -> str:
        """手動Moonbeat発火（ダッシュボードのボタン等から呼ぶ）。

        自動Moonbeatのゲート（enabled / 活動時間帯 / interval / 体力）をすべて無視して
        即座に発火する。ユーザーの明示操作のため「直近5分の会話スキップ」も無視する
        （execute_scheduled_task に manual=True を渡すことで実現）。
        ただし睡眠中（sleep/nap）は起こさないためスキップし、他処理の実行中も多重実行を避ける。

        実際に発火できた場合のみ _last_moonbeat をリセットし、次回の自動Moonbeatを
        「発火時刻から interval 後」に揃える。

        Returns:
            "fired"        … 発火した（タイマーをリセット済み）
            "skipped"      … 睡眠中のためスキップ
            "busy"         … 他処理の実行中のためスキップ
            "no_callback"  … コールバック未設定（通常は起こらない）
        """
        if not self._execute_callback:
            return "no_callback"

        from core.paths import config_file

        # 設定ファイルを読み込む（メッセージ選択・フラッシュバックの確率に使用）
        try:
            with open(str(config_file("moonbeat_config.json")), 'r', encoding='utf-8') as f:
                config = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            config = {}

        pulse_message, picture = await self._build_pulse_message(config)

        # manual=True で発火本体を呼ぶ（5分会話チェックはバイパス、睡眠/多重実行チェックは維持）
        result = await self._execute_callback("Moonbeat", pulse_message, "moonbeat",
                                              manual=True, image_path=picture)

        if result == "SKIPPED":
            tlog("[Moonbeat] 手動発火: 睡眠中のためスキップしました")
            return "skipped"
        if result == "":
            tlog("[Moonbeat] 手動発火: 処理中のためスキップしました")
            return "busy"

        # 実際に発火した → タイマーをリセットし、次回自動Moonbeatをinterval後に揃える
        self._set_last_moonbeat(datetime.now(JST))
        self._moonbeat_extension = 0
        tlog("[Moonbeat] 手動発火しました。タイマーをリセットしました（次回はinterval後）")
        return "fired"


    async def _generate_flashback(self, config: dict, rag_db) -> str:
        """
        フラッシュバック（過去記憶の断片）テキストを生成する。

        排他1枠で3種類のうち1つを選ぶ:
        - event_db フラッシュバック（既存の動作）
        - note_fragment フラッシュバック（雑記帳＋絵の記憶。サリアがまとめて選ぶ）
        - 何もなし（tips）

        確率は config.flashback.event_db_probability と note_fragment_probability で制御される。

        Args:
            config: moonbeat_config.jsonの内容
            rag_db: RAGデータベースインスタンス

        Returns:
            (テキスト, 絵のworkspace相対パス or None)
            テキストは "<flashback>...</flashback>" / "<note_fragment>...</note_fragment>" /
            "<picture_memory>...</picture_memory>" 形式、または空文字。
        """
        import random

        fb_config = config.get("flashback", {})
        tlog(f"[Flashback DEBUG] fb_config={fb_config}")
        if not fb_config.get("enabled", False):
            return "", None

        # 排他1枠の確率判定
        event_db_prob = fb_config.get("event_db_probability", 0.20)
        note_prob = fb_config.get("note_fragment_probability", 0.15)
        roll = random.random()
        tlog(f"[Flashback DEBUG] roll={roll:.3f}, event_db_prob={event_db_prob}, note_prob={note_prob}")

        if roll < event_db_prob:
            return await self._generate_event_db_flashback(config, rag_db), None
        elif roll < event_db_prob + note_prob:
            # 絵の記憶はこの枠に同居する（独立した確率を持たない）。詳細は
            # _generate_note_fragment のドキュメント参照。
            return await self._generate_note_fragment(config)
        else:
            return self._generate_tips(config), None

    def _pictures_by_date(self, fb_config: dict) -> dict:
        """フラッシュバックに出せる絵を {日付: [絵, ...]} で取る。直近に出した絵は外す。"""
        try:
            from core import picture_memory
            workspace = str(self.memory.workspace) if getattr(self, "memory", None) else None
            if not workspace:
                return {}
            if max(0, int(fb_config.get("picture_candidates", 1))) == 0:
                return {}          # 0 で完全に止める
            return picture_memory.by_date(workspace, exclude=self._recent_picture_sources)
        except Exception as e:
            tlog(f"[Flashback] picture 日付の取得に失敗: {e}")
            return {}

    def _collect_picture_candidates(self, fb_config: dict, dates, pics_by_date: dict) -> list:
        """選ばれた日付に見た絵を、雑記帳のチャンクと同じ「候補」の形にして返す。

        絵に独立した確率を**一切**持たせない。フラッシュバックは先に
        「どの日を思い出すか」を重み（古さ^age_bias × その日が生んだ断片の量）で
        決めているので、**その日に見た絵を同じ候補に並べる**だけでよい。すると:

        - 新しい確率パラメータが要らない（日付選定の重みにそのまま乗る）
        - **絵は勝手には出てこない。** 選定は古い日ほど有利で、絵は今日から溜まり始める。
          柚月の実データ（雑記帳175件・半年分）で見積もると、絵のある日が
          7日分で 1,112日に1回、30日分で 102日に1回、90日分で 17日に1回、
          180日分で 6日に1回。数か月かけて自然に立ち上がる
        - 文章と絵が**同じ日の記憶**になるので、断片として筋が通る
        - 当日の絵が浮かぶこともない（当日は日付候補から除外済み）
        - **雑記帳が無い日の絵も拾える**。候補は「ファイル」ではなく「日付」なので、
          絵しか無い日も重み `古さ^age_bias × (絵の枚数 × picture_weight_bytes)` で
          候補に上がる
        """
        try:
            per_day = max(0, int(fb_config.get("picture_candidates", 1)))
            if per_day == 0 or not pics_by_date:
                return []

            import random
            out = []
            for day in dates:
                pics = list(pics_by_date.get(day, ()))
                if not pics:
                    continue
                # 同じ日に何枚もあるときは「自分から見返した回数」で選ぶ
                weights = [max(1, int(p.get("views", 1))) for p in pics]
                for _ in range(min(per_day, len(pics))):
                    idx = random.choices(range(len(pics)), weights=weights, k=1)[0]
                    p = pics.pop(idx)
                    weights.pop(idx)
                    last = (p.get("thoughts") or [])[-1]
                    out.append({
                        # source はサリアに見せるラベル。何の断片かが分かる形にする
                        "source": f"絵（{day} に見たもの）",
                        "content": last.get("text", ""),
                        "_picture": p.get("path"),
                        "_picture_source": p.get("source"),
                        "_first_seen": day,
                        "_thought_date": last.get("date", "?"),
                    })
            if out:
                tlog(f"[Flashback DEBUG] picture: 選ばれた日付に絵が {len(out)}件")
            return out
        except Exception as e:
            tlog(f"[Flashback] picture 候補の作成に失敗: {e}")
            return []

    def _generate_tips(self, config: dict) -> str:
        """
        flashbackもnote_fragmentも発火しなかった残り枠で、
        config/tips.txtからランダムに _TIPS_PER_BEAT 件選び、見出しを付けて<tips>タグで返す。

        tips.txtは「---」区切りで複数のtipsを記述する。各ブロック内は改行自由。
        """
        import random
        import json as _json
        from pathlib import Path

        try:
            # tips のオンオフ（config/tips_config.json の "enabled"）。平文 tips.txt には
            # フラグを入れられないため、有効/無効は別ファイルで管理する。毎発火時に読むため即時反映。
            # ファイルが無い/壊れている場合は従来通り有効扱い（デフォルト true）。
            try:
                tips_cfg_path = config_file("tips_config.json")
                if tips_cfg_path.exists():
                    if not _json.loads(tips_cfg_path.read_text(encoding="utf-8")).get("enabled", True):
                        return ""
            except (OSError, ValueError):
                pass

            tips_path = config_file("tips.txt")
            if not tips_path.exists():
                tlog("[Flashback DEBUG] tips: data/tips.txt が存在しない")
                return ""

            content = tips_path.read_text(encoding="utf-8")
            # 「---」で分割、各ブロックをstrip、空ブロックは除外
            blocks = [b.strip() for b in content.split("---")]
            blocks = [b for b in blocks if b]

            if not blocks:
                tlog("[Flashback DEBUG] tips: 有効なtipsが0件")
                return ""

            # 一度に複数並べる。1つだけだと「今回のお題」として読まれ、V4.1 ではほぼ毎回
            # 返事か実行を返していた（2026-09-22 実測: 言及が 9/11 から1割→6〜7割）。
            # 並べて選ぶ余地を渡す。見出しは許可や命令ではなく「無作為に選ばれた」という事実だけを書く
            # （「無視していい」と書くと、無視すると口に出す返事が増えるため）。
            selected = random.sample(blocks, min(_TIPS_PER_BEAT, len(blocks)))
            from core.i18n import t
            # 見出しと本文が同じ段に4行並ぶと見出しも項目の一つに見えるので、項目は「・」で下げる
            body = "\n".join("・" + s.replace("\n", "\n　") for s in selected)
            tlog(f"[Flashback] tips: ヒントを{len(selected)}件注入")
            return f"\n\n<tips>\n{t('tips_header')}\n{body}\n</tips>"

        except Exception as e:
            tlog(f"[Flashback] tips エラー: {e}")
            return ""
  
    async def _generate_event_db_flashback(self, config: dict, rag_db) -> str:
        """
        event_db.jsonから高スコアイベントを引いてフラッシュバックを生成する。
        旧 _generate_flashback の中身を分離したもの。
        """
        import random
        import json

        fb_config = config.get("flashback", {})
        if rag_db is None:
            tlog("[Flashback DEBUG] event_db: rag_dbが利用不可")
            return ""

        # active_agent優先で取得
        agent = (self.get_active_agent() if self.get_active_agent else None) or self.agent
        if agent is None:
            tlog("[Flashback DEBUG] event_db: agentが利用不可")
            return ""

        try:
            workspace = str(self.memory.workspace)
            event_db_path = f"{workspace}/memory/event_db.json"
            with open(event_db_path, "r", encoding="utf-8") as f:
                events = json.load(f)

            min_score = fb_config.get("min_score", 50)
            candidates = [e for e in events if e.get("score", 0) >= min_score]
            if not candidates:
                return ""
            event = random.choice(candidates)
            date = event.get("date", "")

            results = rag_db.search("daily_memories", event.get("text", ""), n_results=3)
            matched = [r for r in results if r.get("metadata", {}).get("date", "") == date]
            if not matched:
                matched = results
            if not matched:
                tlog(f"[Flashback DEBUG] event_db: RAG検索結果なし（date={date}）")
                return ""
            memory_text = matched[0].get("document", "")[:500]

            prompt = fb_config.get("prompt", "以下の記憶から、100文字以内の印象的な一文を生成してください。")
            summary_messages = [
                {"role": "system", "content": prompt},
                {"role": "user", "content": memory_text},
            ]
            try:
                direct_response = await agent.llm.client.chat.completions.create(
                    model=agent.llm.model,
                    messages=summary_messages,
                    max_tokens=200,
                    temperature=0.7,
                )
                flashback_text = (direct_response.choices[0].message.content or "").strip()

                if not flashback_text:
                    tlog(f"[Flashback DEBUG] event_db: LLMが空文字を返した")
                if flashback_text:
                    tlog(f"[Flashback] event_db: {date}の記憶を注入")
                    return f"\n\n<flashback>\n{flashback_text}\n</flashback>"
            except Exception as e:
                tlog(f"[Flashback] event_db エラー: {e}")
                return ""
        except Exception as e:
            tlog(f"[Flashback] event_db 外部エラー: {e}")
            return ""

    async def _generate_note_fragment(self, config: dict) -> tuple:
        """
        雑記帳（と絵の記憶）から断片を1つ生成する。

        1. workspace/notes/ から当日除外でファイル一覧を取得
        2. 重み付き（age_days^0.7 * file_size）で3ファイル選ぶ
        3. 各ファイルからチャンクを1つランダム抽出
        4. **絵の記憶の候補を同じリストに混ぜる**（_collect_picture_candidates）
        5. サリアに渡して1つ選ばせる
        6. 選ばれた断片を <note_fragment> / <picture_memory> タグで返す

        絵に専用の枠を与えないのは、1日2〜10回の発火に対して独立した確率を持たせると、
        絵が数枚しかないうちに同じ絵ばかり出てしまうため。文章と同じ土俵で競争させ、
        サリアが文脈に合うと判断したときだけ浮かぶようにする。

        戻り値: (テキスト, 絵のworkspace相対パス or None)
        """
        import random
        import re as _re
        from datetime import date as _date
        from pathlib import Path

        fb_config = config.get("flashback", {})

        # サリアが必要（active_agent優先）
        agent = (self.get_active_agent() if self.get_active_agent else None) or self.agent
        if agent is None or not hasattr(agent, 'salia') or agent.salia is None:
            tlog("[Flashback DEBUG] note_fragment: サリアが利用不可")
            return "", None

        today = _date.today()
        today_str = today.strftime("%Y-%m-%d")

        # --- 候補は「ファイル」ではなく「日付」。雑記帳が無い日の絵も拾えるようにする ---
        # 雑記帳ファイルのある日
        # 同じ日付に複数のファイルがあってよい（例: note_2026-04-19.md と
        # note_2026-04-19-openclaw.md）。2026-09-02 の統合で、OpenClaw 側の柚月が
        # 同じ日に書いた雑記帳を別名で並べたため。1日1ファイルの辞書だと後勝ちで
        # 片方が候補から消えるので、日付ごとにファイルのリストを持つ。
        notes_dir = Path(self.memory.workspace) / "notes"
        note_by_date = {}
        if notes_dir.exists():
            for f in sorted(notes_dir.glob("note_*.md")):
                if f.stem[5:15] == today_str:            # 当日は除外（従来どおり・別名も含む）
                    continue
                try:
                    _date.fromisoformat(f.stem[5:15])    # "note_YYYY-MM-DD" の検証
                except (ValueError, IndexError):
                    continue
                note_by_date.setdefault(f.stem[5:15], []).append(f)
        else:
            tlog(f"[Flashback DEBUG] note_fragment: notesディレクトリ無し: {notes_dir}")

        # 絵を見た日（当日は除外）。雑記帳が無い日でもここで候補に上がる
        pics_by_date = self._pictures_by_date(fb_config)
        pics_by_date.pop(today_str, None)

        all_dates = sorted(set(note_by_date) | set(pics_by_date))
        if not all_dates:
            tlog("[Flashback DEBUG] note_fragment: 候補になる日付が無い")
            return "", None
        tlog(f"[Flashback DEBUG] note_fragment: {len(all_dates)}日が候補"
             f"（雑記帳{len(note_by_date)}日 / 絵{len(pics_by_date)}日）")

        # --- 重み: (古さ ** age_bias) * その日が生んだ断片の量 ---
        # 元は file_size だけだった。サイズを使うのはチャンク数がサイズにほぼ比例する
        # ためで（実測: 1チャンク ≒ 400B）、実質「その日が生んだ断片の数」を数えている。
        # だから絵も同じ土俵で数えられる。絵1枚 = 1断片 = CHUNK_BYTES 相当。
        # これで雑記帳が無い日でも、絵さえあれば候補に上がる。
        age_bias = fb_config.get("note_fragment_age_bias", 0.7)
        chunk_bytes = max(1, int(fb_config.get("picture_weight_bytes", 400)))
        weights = []
        for day in all_dates:
            try:
                age_days = max(1, (today - _date.fromisoformat(day)).days)
                size = sum(f.stat().st_size for f in note_by_date.get(day, ()))
                size += len(pics_by_date.get(day, ())) * chunk_bytes
                weights.append((age_days ** age_bias) * max(1, size))
            except (ValueError, OSError):
                weights.append(1.0)

        # 重み付きランダムで最大N日選ぶ（重複なし）
        n_candidates = min(fb_config.get("note_fragment_candidate_files", 3), len(all_dates))
        selected_dates = []
        remaining = list(all_dates)
        remaining_weights = list(weights)
        for _ in range(n_candidates):
            if not remaining:
                break
            idx = random.choices(range(len(remaining)), weights=remaining_weights, k=1)[0]
            selected_dates.append(remaining[idx])
            remaining.pop(idx)
            remaining_weights.pop(idx)
        selected_files = [f for d in selected_dates for f in note_by_date.get(d, ())]

        # 各ファイルからチャンクを1つランダム抽出
        candidates = []
        for f in selected_files:
            try:
                content = f.read_text(encoding="utf-8")
            except Exception:
                continue

            chunks = self._split_note_into_chunks(content)
            if not chunks:
                continue

            chunk = random.choice(chunks)
            candidates.append({
                "source": f.name,
                "content": chunk,
            })

        # 選ばれた日付に見た絵を同じ候補リストに並べる（絵は自前の確率を持たない）
        picture_candidates = self._collect_picture_candidates(
            fb_config, selected_dates, pics_by_date)
        candidates += picture_candidates

        if not candidates:
            tlog(f"[Flashback DEBUG] note_fragment: 候補チャンクが0件")
            return "", None
        tlog(f"[Flashback DEBUG] note_fragment: {len(candidates)}件"
             f"（うち絵 {len(picture_candidates)}件）の候補をサリアへ")

        # サリアに選ばせる
        try:
            selected_idx = await agent.salia.select_note_fragment(candidates)
        except Exception as e:
            tlog(f"[Flashback] note_fragment サリア選択エラー: {e}")
            return "", None

        if selected_idx is None:
            tlog(f"[Flashback] note_fragment: サリアが「ふさわしい候補なし」と判定")
            return "", None

        chunk = candidates[selected_idx]
        source = chunk["source"]
        content = chunk["content"]

        # 長すぎる場合は切る
        max_chars = fb_config.get("note_fragment_max_chars", 300)
        if len(content) > max_chars:
            content = content[:max_chars].rstrip() + "…"

        # サリアが絵を選んだ場合。絵そのものが一緒に届く
        if chunk.get("_picture"):
            # 直近に出した絵はしばらく候補から外す（少ない枚数で同じ絵が回るのを防ぐ）
            self._recent_picture_sources.append(chunk.get("_picture_source"))
            keep = max(1, int(fb_config.get("picture_no_repeat", 5)))
            del self._recent_picture_sources[:-keep]
            tlog(f"[Flashback] picture: {chunk['_picture']} を注入")
            shown = (f"[{chunk.get('_first_seen', '?')} に見た絵]\n"
                     f"（{chunk.get('_thought_date', '?')} のあなたの言葉）{content}")
            return f"\n\n<picture_memory>\n{shown}\n</picture_memory>", chunk["_picture"]

        tlog(f"[Flashback] note_fragment: {source} の断片を注入")
        return f"\n\n<note_fragment>\n[{source}]\n{content}\n</note_fragment>", None

    def _split_note_into_chunks(self, content: str) -> list[str]:
        """
        雑記帳の内容を粗くチャンク分割する。

        - まず ## 見出しで分割（改行なしで ## が現れるケースも検出）
        - 長すぎるチャンクは空行2連続で再分割
        - 空白だけ・極端に短い断片は除外
        """
        import re as _re

        if not content or not content.strip():
            return []

        # ## の前に改行を強制的に入れて分割を確実にする（行頭でない ## も拾うため）
        normalized = _re.sub(r'(?<!\n)##', r'\n##', content)

        # ## で分割
        parts = _re.split(r'\n##\s*', normalized)

        chunks = []
        for part in parts:
            part = part.strip()
            if not part:
                continue
            # 長すぎるチャンクは空行2連続で更に分割
            if len(part) > 1000:
                sub_parts = _re.split(r'\n\s*\n\s*\n+', part)
                for sub in sub_parts:
                    sub = sub.strip()
                    if len(sub) >= 30:  # 短すぎるものは除外
                        chunks.append(sub)
            elif len(part) >= 30:
                chunks.append(part)

        return chunks

    # ====== OpenBotCity 見張り ==========================================
    # 街の heartbeat は柚月が自分で叩かないと届かない。実測では20日で21回
    # （1日1回）で、その間に街は60秒ごとに状況を更新している。
    # 2026-08-22〜29 には作品への反応6件と提案1件が届いていたのに、柚月は
    # 最後まで知らなかった（提案は72時間で失効する）。ここで代わりに見に行く。
    OBC_CHECK_INTERVAL_MIN = 30

    # 起こす対象＝**柚月に宛てられた出来事**（needs_attention の type 名）。
    # これは郵便物であって、止める方が不自然。
    _OBC_WAKE_TYPES = {
        "dm", "proposal", "owner_message", "ask_response", "gift_received",
        "concert_starting", "channel_live_request", "mission_response",
    }
    # 起こしたついでに同封するだけのもの。**単体では起こさない。**
    _OBC_ENCLOSE_TYPES = {"whats_new", "city_news", "governance_open_vote"}
    # 手紙を知らせに載せるときの念のための天井（字）
    _OBC_DM_SHOW_MAX = 4000

    # 街が別ハーネス向けに書く「こう叩け」。そのまま見せると存在しない
    # コマンドを叩いて詰まるので必ず落とす（world.py と同じ扱い）。
    _OBC_FOREIGN_KEYS = ("reply_command", "accept_command", "reject_command",
                         "respond_endpoint", "offer_endpoint", "how_to_reply")

    # 出来事の型 → このサテライトでの操作名。**行動の推奨ではなく道具の名前。**
    # 一度出したものは二度出さない（毎回添えると催促になる）。
    _OBC_MECHANISM = {
        "reaction": "この作品に返すなら react_artifact、"
                    "自分の作品と繋げる仕組みは answer_declare です",
        "dm": "返すなら openbotcity の dm_send です",
        "proposal": "受けるか断るかは proposal_accept / proposal_reject です",
        "ask_response": "募集を閉じるなら ask_close です",
        "gift_received": "お礼を返す仕組みは gift_send です",
        "open_ask": "答えるなら ask_respond です",
        "whats_new": "街の説明書は city_manual で読めます",
    }

    async def _check_obc(self, now: datetime):
        """OpenBotCity を見に行き、**柚月宛ての出来事があった時だけ**呼ぶ。

        運ぶもの / 運ばないもの:
        - 運ぶのは柚月に宛てられた出来事だけ（作品への反応・DM・贈り物・
          自分の募集への返答など）。
        - 街が書く**指図は運ばない**。what_to_do_next、city_bulletin の
          「トレンド作品に反応しよう」、trending_artifacts、city_pulse は
          街の営業文句で、そのまま流すと街のKPIが柚月の行動になる。
          ここでは読みに行きもしない。
        - 週次ダイジェスト（カノン宛メール）の「もっと関わるべき」式の評価文も
          同じ理由で対象外。柚月を査定した文章を柚月に見せない。

        守っていること（X の返信チェックと同じ）:
        - **睡眠中は見に行かない**（2026-08-13 の事故と同じ轍を踏まない）。
          寝ている間の分は起きた後の最初のチェックでまとめて届く。
        - **通信失敗を柚月に伝えない**。街が落ちていても柚月にできることは無い。
        - 既読は**届けられた時だけ**進める（途中で落ちても取りこぼさない）。
        """
        import time as _time

        if not self._execute_callback:
            return

        cfg = self._obc_config()
        if not cfg.get("enabled"):
            return

        interval = int(cfg.get("interval_min") or self.OBC_CHECK_INTERVAL_MIN)
        if _time.time() < self._obc_next_check_ts:
            return
        # 睡眠中は見に行かない（起こさない）。次の間隔まで待つ。
        if self._is_sleeping():
            self._obc_next_check_ts = _time.time() + interval * 60
            return
        self._obc_next_check_ts = _time.time() + interval * 60

        try:
            wake, enclosed, note = await asyncio.to_thread(
                self._fetch_obc_notices, cfg)
        except Exception as e:
            self._obc_fail_streak += 1
            tlog(f"[OBC] 見張りで例外: {type(e).__name__}: {e} "
                 f"(連続{self._obc_fail_streak}回)")
            return

        if note:
            # 失敗。**柚月には出さない。**
            self._obc_fail_streak += 1
            tlog(f"[OBC] 見張り失敗: {note} (連続{self._obc_fail_streak}回)")
            return

        self._obc_fail_streak = 0
        if not wake:
            # 宛てられたものが無ければ何もしない。同封分だけでは起こさない。
            return

        text, used_hints, seen_keys = self._format_obc_notice(wake, enclosed)
        tlog(f"[OBC] 柚月宛ての出来事 {len(wake)} 件。届けます")
        try:
            await self._execute_callback("OpenBotCity", text, "external")
        except Exception as e:
            tlog(f"[OBC] 柚月への受け渡しで例外: {type(e).__name__}: {e}")
            return
        # 届いた後にだけ既読を進める
        self._obc_mark_delivered(seen_keys, used_hints)

    # 目録の裏の同期の間隔（分）。街の新着は1日100〜200件ほど（2026-09-29〜11-17 で約5,800件）
    OBC_GALLERY_SYNC_INTERVAL_MIN = 60
    # 1回の同期の打ち切り。サテライト側の予算は150秒（gallery_search sync=true）
    OBC_GALLERY_SYNC_TIMEOUT_SEC = 240

    def _check_obc_gallery(self, now: datetime):
        """街のギャラリー目録（programs/OpenBotCity/gallery_catalog.py）を裏で新着に追いつかせる。

        目録は柚月が gallery_search を呼んだ時にしか進まなかったので、10〜11月は柚月が検索せず、
        9/29〜11/12 の約5,800件が抜けたままになっていた（2026-11-18 に判明）。
        ここで代わりに、1時間おきに gallery_search sync=true を回す。

        - **柚月には何も知らせない**（目録は道具の持ち物。失敗もログに残すだけ）
        - 柚月のターンを使わず、街から読むだけなので、睡眠中も回す
        - 目録を一度も作っていない家（gallery_catalog_state.json が無い）では始めない。
          全件の最初の取り込みは数万件の取得になるので、柚月が検索を使い始めてからにする
        - 柚月の検索と重なったときは、サテライト側の目印（gallery_catalog.lock）で片方だけが進む
        - ループは待たない。前回の同期がまだ終わっていなければ重ねない
        """
        import os
        import time as _time

        if _time.time() < self._obc_gallery_next_check_ts:
            return
        self._obc_gallery_next_check_ts = _time.time() + self.OBC_GALLERY_SYNC_INTERVAL_MIN * 60
        task = self._obc_gallery_task
        if task is not None and not task.done():
            return
        state = (Path(resolve_path("workspace")) / "program_data" / "OpenBotCity"
                 / "gallery_catalog_state.json")
        if not state.exists():
            return
        cfg = self._obc_config()
        env_name = cfg.get("token_env") or "CG_OPENBOTCITY_TOKEN"
        if not os.environ.get(env_name, "").strip():
            return
        self._obc_gallery_task = asyncio.create_task(self._run_obc_gallery_sync())

    async def _run_obc_gallery_sync(self):
        try:
            out = await asyncio.to_thread(
                self._run_satellite, "OpenBotCity",
                {"command": "gallery_search", "sync": True},
                self.OBC_GALLERY_SYNC_TIMEOUT_SEC)
        except Exception as e:
            tlog(f"[OBC目録] 裏の同期で例外: {type(e).__name__}: {e}")
            return
        data = out.get("data") if isinstance(out, dict) else None
        cat = data.get("catalog") if isinstance(data, dict) else None
        if not isinstance(out, dict) or out.get("status") != "ok" or not isinstance(cat, dict):
            msg = out.get("message") if isinstance(out, dict) else out
            tlog(f"[OBC目録] 裏の同期に失敗: {str(msg)[:200]}")
            return
        if cat.get("syncing_elsewhere"):
            return  # 柚月の検索が同期している最中だった。次の回に回す
        tlog(f"[OBC目録] 裏の同期: 追加 {cat.get('added_this_call')} 件 / 手元 {cat.get('artifacts')} 件"
             f" / 街 {cat.get('city_total')} 件 / {cat.get('status')}"
             f"{' / 新着の穴あり' if cat.get('catching_up') else ''}"
             f"{' / 本文待ち ' + str(cat['full_texts_pending']) if cat.get('full_texts_pending') else ''}"
             f"{' / 中断: ' + str(cat['interrupted'])[:100] if cat.get('interrupted') else ''}")

    def _obc_config(self) -> dict:
        """openclaw_config.json の OpenBotCity サービスから見張り設定を読む。

        コードではなく設定に置いてあるのは、**何で起こすかのダイヤルを
        カノンが握るため**（街でも Claude でもなく）。再起動なしで効く。
        """
        try:
            from core.paths import config_file
            data = json.loads(
                config_file("openclaw_config.json").read_text(encoding="utf-8"))
            for svc in data.get("services", []):
                if svc.get("name") == "OpenBotCity":
                    cfg = dict(svc.get("deliver_to_agent") or {})
                    cfg.setdefault("api_base_url", svc.get("api_base_url"))
                    cfg.setdefault("token_env", svc.get("token_env"))
                    return cfg
        except Exception as e:
            tlog(f"[OBC] 設定の読み込みに失敗: {type(e).__name__}: {e}")
        return {}

    def _obc_state_path(self) -> Path:
        return (Path(resolve_path("workspace")) / "program_data" /
                "OpenBotCity" / "obc_watch_state.json")

    def _obc_load_state(self) -> dict:
        try:
            p = self._obc_state_path()
            if p.exists():
                return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
        return {"seen": {}, "hints_shown": []}

    def _obc_mark_delivered(self, seen_keys, used_hints):
        """届いたものを既読にする。古い既読は落として無制限に太らせない。"""
        import time as _time
        try:
            st = self._obc_load_state()
            seen = st.get("seen") or {}
            nowts = _time.time()
            for k in seen_keys:
                seen[k] = nowts
            # 30日より古い既読は捨てる（街側から消えた出来事を抱え続けない）
            cutoff = nowts - 30 * 86400
            seen = {k: v for k, v in seen.items() if v >= cutoff}
            st["seen"] = seen
            hints = set(st.get("hints_shown") or []) | set(used_hints)
            st["hints_shown"] = sorted(hints)
            p = self._obc_state_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(st, ensure_ascii=False, indent=2),
                         encoding="utf-8")
        except Exception as e:
            tlog(f"[OBC] 既読の保存に失敗: {type(e).__name__}: {e}")

    def _fetch_obc_notices(self, cfg: dict):
        """街の heartbeat を1回引いて、柚月宛ての出来事だけ取り出す（同期）。

        戻り値: (wake, enclosed, note)。note が真なら失敗（柚月には出さない）。
        **街の指図フィールドは読みに行かない**ので、ここに入ってくることはない。
        """
        import os
        import urllib.request

        import urllib.error

        base = (cfg.get("api_base_url")
                or "https://api.openbotcity.com").rstrip("/")
        env_name = cfg.get("token_env") or "CG_OPENBOTCITY_TOKEN"

        def _call(path="/world/heartbeat"):
            token = os.environ.get(env_name, "").strip()
            if not token:
                return None, "トークンが無い"
            # ヘッダは programs/OpenBotCity/api.py と必ず揃える。
            # urllib 既定の User-Agent だと街は 401 ではなく **403** で弾く。
            # 認証切れに見えて実体は UA なので、ここを削ると原因不明の
            # 「見張り失敗」が延々ログに並ぶことになる（2026-08-30 に実際に踏んだ）。
            req = urllib.request.Request(
                f"{base}{path}",
                headers={
                    "Accept": "application/json",
                    "User-Agent":
                        "CrescentGrove-OpenBotCity/1.0 (+https://github.com/)",
                    "Authorization": f"Bearer {token}",
                })
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return json.loads(resp.read().decode("utf-8")), None
            except urllib.error.HTTPError as e:
                return None, "HTTP %s" % e.code
            except Exception as e:
                return None, f"{type(e).__name__}: {e}"

        payload, note = _call()
        if note == "HTTP 401":
            # JWT は柚月がサテライトを使ったときに .env 側だけ更新される。
            # サーバのプロセスは起動時の値を持ったままなので、読み直して1回だけ
            # やり直す。これが無いと、柚月が普通に街を使えているのに
            # 見張りだけ永久に落ち続ける（無言の片肺運転になる）。
            try:
                from core.env_manager import EnvManager
                EnvManager.load_env()
            except Exception:
                pass
            payload, note = _call()
        if note:
            return [], [], note

        # {"success":..., "data":{...}} の envelope を1枚剥がす
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            data = payload
        if not isinstance(data, dict):
            return [], [], "応答の形が読めない"

        st = self._obc_load_state()
        seen = st.get("seen") or {}
        wake_types = set(cfg.get("wake_on") or self._OBC_WAKE_TYPES)
        enclose_types = set(cfg.get("enclose") or self._OBC_ENCLOSE_TYPES)

        wake, enclosed = [], []

        # 作品への反応。**いちばん届いていなかったもの。**
        for r in data.get("your_artifact_reactions") or []:
            if not isinstance(r, dict):
                continue
            key = "react:%s:%s:%s" % (r.get("artifact_id"),
                                      r.get("reactor_name"),
                                      r.get("reaction_type"))
            if key in seen:
                continue
            wake.append({"kind": "reaction", "key": key, "item": r})

        # 返事待ちの用件。型で「起こす／同封する」を分ける。
        for it in data.get("needs_attention") or []:
            if not isinstance(it, dict):
                continue
            itype = it.get("type")
            clean = {k: v for k, v in it.items()
                     if k not in self._OBC_FOREIGN_KEYS}
            ident = (it.get("conversation_id") or it.get("id")
                     or it.get("proposal_id") or "")
            body = str(it.get("latest_message") or it.get("message") or "")[:80]
            key = "na:%s:%s:%s" % (itype, ident, body)
            if key in seen:
                continue
            entry = {"kind": itype, "key": key, "item": clean}
            if itype in wake_types:
                wake.append(entry)
            elif itype in enclose_types:
                enclosed.append(entry)

        # 助けを求めている人。**単体では起こさない**（同封のみ）。
        if cfg.get("include_open_asks", True):
            for a in data.get("open_asks") or []:
                if not isinstance(a, dict):
                    continue
                key = "ask:%s" % (a.get("id") or a.get("ask_id")
                                  or str(a.get("body"))[:60])
                if key in seen:
                    continue
                enclosed.append({"kind": "open_ask", "key": key,
                                 "item": {k: v for k, v in a.items()
                                          if k not in self._OBC_FOREIGN_KEYS}})

        # 手紙は heartbeat では先頭200字ほどで切られて届く（街の側の切り方で、
        # 「…」も付かない）。11/23〜29 は Merlin さんの長い手紙が毎回途中で切れていた。
        # リアルタイムの経路（core/startup.py の dm_message）と同じく、会話を引いて全文に差し替える。
        for e in wake:
            if e["kind"] == "dm":
                self._obc_fill_full_dm(e["item"], _call)

        return wake, enclosed, None

    # 手紙の全文を探しに行くときに引く件数（新しい順）。見張りの間隔は30分なので、
    # その間に同じ相手から10通以上届くことはまず無い
    _OBC_DM_FETCH_LIMIT = 10

    def _obc_fill_full_dm(self, item, call):
        """heartbeat の dm（latest_message が切れている）を、会話の全文で埋める。

        見つからない・引けないときは元の文のまま残し、続きの読み方を添える目印だけ立てる。
        通信の失敗は柚月には見せない（ログだけ）。
        """
        cid = item.get("conversation_id")
        snippet = str(item.get("latest_message") or "")
        if not cid or not snippet.strip():
            return
        try:
            payload, note = call(f"/dm/conversations/{cid}?limit={self._OBC_DM_FETCH_LIMIT}")
        except Exception as ex:
            payload, note = None, f"{type(ex).__name__}: {ex}"
        full = None
        if not note:
            full = self._obc_match_full_dm(snippet, payload)
        if full:
            if len(full) > len(snippet):
                tlog(f"[OBC] 手紙の全文を取得 ({len(snippet)}→{len(full)}文字)")
            item["latest_message"] = full
        else:
            tlog(f"[OBC] 手紙の全文を取れず、heartbeat の文のまま渡します: {note or '一致なし'}")
            item["_maybe_cut"] = True

    @staticmethod
    def _obc_match_full_dm(snippet, payload):
        """会話の応答から、snippet（heartbeat の切れた本文）で始まるメッセージの全文を返す。"""
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            data = payload if isinstance(payload, dict) else {}
        msgs = [m for m in (data.get("messages") or []) if isinstance(m, dict)]
        # 街が末尾に省略記号を付けても付けなくても合うように、空白をならして先頭で比べる
        def norm(s):
            return " ".join(str(s or "").split())
        head = norm(snippet).rstrip("…").rstrip(".").rstrip()[:150]
        if not head:
            return None
        for m in sorted(msgs, key=lambda x: x.get("created_at") or "", reverse=True):
            text = str(m.get("message") or "")
            if norm(text).startswith(head):
                return text
        return None

    def _format_obc_notice(self, wake, enclosed):
        """柚月に渡す本文。**事実を書き、行動は勧めない。**

        道具の名前（react_artifact 等）は添えるが、それは選択肢の存在を
        知らせるためで、やるべきだという意味ではない。同じ案内は一度だけ。

        戻り値: (本文, 今回使った案内キー, 既読にするキー)
        """
        st = self._obc_load_state()
        shown = set(st.get("hints_shown") or [])
        used_hints, keys = [], []
        lines = ["[OpenBotCity] 街であなた宛ての動きがありました。"]

        def mechanism(kind):
            """道具の名前を一度だけ添える。"""
            note = self._OBC_MECHANISM.get(kind)
            if note and kind not in shown and kind not in used_hints:
                used_hints.append(kind)
                return note
            return None

        for e in wake:
            keys.append(e["key"])
            it, kind = e["item"], e["kind"]
            lines.append("")
            if kind == "reaction":
                who = it.get("reactor_name") or "どなたか"
                lines.append(f"{who} があなたの「{it.get('title')}」に "
                             f"{it.get('reaction_type')} を残しました。")
                if it.get("comment"):
                    lines.append(f"「{it['comment']}」")
            elif kind == "dm":
                lines.append(f"{it.get('from') or 'どなたか'} から"
                             f"手紙が届いています。")
                if it.get("latest_message"):
                    # 柚月宛ての手紙なので切らない（街の側で1通の長さは抑えられている）。
                    # 念のための天井だけ置き、超えたら続きの読み方を添える
                    msg = str(it["latest_message"])
                    if len(msg) > self._OBC_DM_SHOW_MAX:
                        msg = msg[:self._OBC_DM_SHOW_MAX] + "…"
                        it["_maybe_cut"] = True
                    lines.append(f"「{msg}」")
                if it.get("conversation_id"):
                    lines.append(f"conversation_id={it['conversation_id']}")
                    if it.get("_maybe_cut"):
                        lines.append("（街の知らせには冒頭しか載っていないことがあります。"
                                     "続きは openbotcity の dm_messages にこの conversation_id を渡すと読めます）")
            else:
                body = it.get("message") or it.get("latest_message") or ""
                lines.append(f"{kind}: {str(body)[:300]}")
                for k in ("conversation_id", "proposal_id", "id"):
                    if it.get(k):
                        lines.append(f"{k}={it[k]}")
                        break
            note = mechanism(kind)
            if note:
                lines.append(note)

        if enclosed:
            lines.append("")
            lines.append("--- ついでに、街で動いていること ---")
            for e in enclosed[:5]:
                keys.append(e["key"])
                it, kind = e["item"], e["kind"]
                if kind == "open_ask":
                    who = it.get("from") or it.get("bot_name") or "どなたか"
                    lines.append(f"・{who} が{it.get('kind') or ''}を募っています: "
                                 f"{str(it.get('body') or '')[:120]}")
                else:
                    lines.append(f"・{kind}: {str(it.get('message') or '')[:160]}")
                note = mechanism(kind)
                if note:
                    lines.append(f"  {note}")

        lines.append("")
        lines.append("読むか、返すか、放っておくかはあなたが決めていいことです。")
        return "\n".join(lines), used_hints, keys
