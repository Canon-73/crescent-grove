// 新しい版が公開されているかを GitHub Releases で確認する。
//
// 方針:
// - 通知するだけで、ダウンロードも自動更新もしない（electron-updater は使わない）。
//   利用者はダウンロードページを自分で開いてインストーラを入れ直す。
// - 現在のバージョンは package.json（app.getVersion()）が唯一の出どころ。
//   server.py 側はバージョンを持たないので、確認は Liner だけで完結する。
// - 通信に失敗しても何もしない（オフライン・API 制限・GitHub 障害はすべて「不明」扱い）。
//   起動やサーバ操作を止める理由にはならない。
// - GitHub API へ送るのは Liner のバージョン（User-Agent）だけ。個人情報は送らない。

import { app, net } from 'electron'

// リリースを公開している公開リポジトリ（OSS スナップショット）。
// 開発リポジトリ（CG_Yuzuki）ではなく、インストーラを添付している方を見る。
const RELEASE_REPO = 'Canon-73/crescent-grove'
const RELEASES_API_URL = `https://api.github.com/repos/${RELEASE_REPO}/releases/latest`
export const RELEASES_PAGE_URL = `https://github.com/${RELEASE_REPO}/releases/latest`

// 起動直後はサーバ起動とモデルロードで忙しいので、少し待ってから確認する。
const FIRST_CHECK_DELAY_MS = 30 * 1000
// Liner は何日も起動しっぱなしになるので、その間も 1 日 1 回は見に行く。
const CHECK_INTERVAL_MS = 24 * 60 * 60 * 1000
// GitHub が応答しない時に待ち続けないための打ち切り時間。
const FETCH_TIMEOUT_MS = 10 * 1000

export interface UpdateInfo {
  // 実行中の Liner のバージョン（package.json）
  current: string
  // GitHub の最新リリースのバージョン（先頭の v は除去済み）
  latest: string
  // 最新が現在より新しいか
  isNewer: boolean
  // 利用者に開いてもらうページ（リリースの html_url。無ければ releases/latest）
  url: string
}

// "v0.1.12" / "0.1.12-beta" → [0, 1, 12]。数字以外は無視する。
function parseVersion(text: string): number[] {
  const core = text.trim().replace(/^v/i, '').split(/[-+]/, 1)[0]
  return core.split('.').map((part) => {
    const n = parseInt(part, 10)
    return Number.isFinite(n) ? n : 0
  })
}

// a が b より新しければ正、同じなら 0、古ければ負。
export function compareVersions(a: string, b: string): number {
  const pa = parseVersion(a)
  const pb = parseVersion(b)
  const len = Math.max(pa.length, pb.length)
  for (let i = 0; i < len; i++) {
    const da = pa[i] ?? 0
    const db = pb[i] ?? 0
    if (da !== db) return da > db ? 1 : -1
  }
  return 0
}

// 最新リリースを 1 回だけ問い合わせる。失敗したら null。
export async function fetchLatestRelease(): Promise<UpdateInfo | null> {
  const current = app.getVersion()
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS)
  try {
    const res = await net.fetch(RELEASES_API_URL, {
      headers: {
        Accept: 'application/vnd.github+json',
        'User-Agent': `Crescent-Liner/${current}`
      },
      signal: controller.signal
    })
    if (!res.ok) {
      console.warn('[update] GitHub API responded', res.status)
      return null
    }
    const body = (await res.json()) as { tag_name?: unknown; html_url?: unknown }
    if (typeof body.tag_name !== 'string' || !body.tag_name) {
      console.warn('[update] tag_name missing in release payload')
      return null
    }
    const latest = body.tag_name.replace(/^v/i, '')
    // 開く先は応答の html_url をそのまま信じず、自分のリリースページ配下のときだけ使う。
    // 途中で応答を書き換えられても、別のサイトや file: に誘導されないようにする
    const releasesPrefix = `https://github.com/${RELEASE_REPO}/releases/`
    const url =
      typeof body.html_url === 'string' && body.html_url.startsWith(releasesPrefix)
        ? body.html_url
        : RELEASES_PAGE_URL
    const info: UpdateInfo = {
      current,
      latest,
      isNewer: compareVersions(latest, current) > 0,
      url
    }
    console.log('[update] current =', current, '/ latest =', latest, '/ newer =', info.isNewer)
    return info
  } catch (e) {
    // オフライン・タイムアウト・JSON 不正はすべてここ。静かに諦める。
    console.warn('[update] check failed:', e instanceof Error ? e.message : String(e))
    return null
  } finally {
    clearTimeout(timer)
  }
}

// 起動後に 1 回、以降は 1 日 1 回、新しい版が見つかった時だけ onNewer を呼ぶ。
// 戻り値の関数で停止できる（現状は app 終了まで動かしっぱなしでよい）。
export function startPeriodicUpdateCheck(onNewer: (info: UpdateInfo) => void): () => void {
  let stopped = false
  const run = async (): Promise<void> => {
    if (stopped) return
    const info = await fetchLatestRelease()
    if (!stopped && info && info.isNewer) onNewer(info)
  }
  const first = setTimeout(() => void run(), FIRST_CHECK_DELAY_MS)
  const interval = setInterval(() => void run(), CHECK_INTERVAL_MS)
  return () => {
    stopped = true
    clearTimeout(first)
    clearInterval(interval)
  }
}
