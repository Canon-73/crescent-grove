"""通知マーカー（画面だけの目印）の文字列を作る。

外から柚月宛てに届いたもの（X の返信・Matrix・AI Lounge・home_studio・OpenBotCity）は
スケジューラの見回り（core/scheduler.py）で拾い、schedule_type="external" として
core/startup.py の実行コールバックへ渡る。経路は日課のタスクと同じだが、中身は
人からの声かけや頼んでいた仕事の知らせで、日課ではない。だからダッシュボードには
「📅 [X] スケジュール実行」ではなく、通知の1行目（"[X] 自分宛ての返信が届いています。"
のように発信元を名乗る文）を 📨 マーカーとして流す。

ライブ表示（core/startup.py）とリロード時の履歴組み立て（core/routes/ws.py）の両方が
ここを使い、文言を揃える。画面側（web/static/dashboard.js・log_viewer.js）は先頭の
📨 を目印にして、Moonbeat と同じ中央のピルに自作の封筒アイコンで描く
（絵文字そのものは表示しない。UI のアイコンは絵文字ではなく自作 SVG を使う約束）。

先頭の絵文字は画面側の判定と対になっているので、変えるときは JS 側も合わせること。
"""

# 外部通知マーカーの先頭。web/static/dashboard.js・log_viewer.js の EXTERNAL_MARKER_PREFIX と同じ値
EXTERNAL_MARKER_PREFIX = "📨 "

# マーカーに載せる1行目の長さ。ピル型の目印なので、長い通知は頭だけ見せる
_HEADLINE_MAX = 60


def notice_headline(body: str, fallback: str = "") -> str:
    """通知本文の1行目（空行は飛ばす）を返す。長すぎれば末尾を「…」で切る。

    本文が空なら "[fallback]"（発信元名）を返す。
    """
    for line in (body or "").splitlines():
        s = line.strip()
        if s:
            if len(s) > _HEADLINE_MAX:
                s = s[:_HEADLINE_MAX - 1] + "…"
            return s
    return f"[{fallback}]" if fallback else ""


def external_marker(body: str, source: str = "") -> str:
    """外部通知のマーカー文字列（"📨 [X] 自分宛ての返信が届いています。" の形）。"""
    return EXTERNAL_MARKER_PREFIX + notice_headline(body, source)
