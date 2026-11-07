// 外部リンクを OS の既定ブラウザで開くときの入口を 1 つにまとめる。
//
// shell.openExternal は URL の種類を選ばない。file:// や ms-msdt: のような URL を渡すと、
// ブラウザではなくローカルのプログラムが起動しうる。タブの中身（ダッシュボード）は
// 自分のサーバだけを表示するが、万一そこに他所のページや細工された文字列が入っても、
// ここで http / https / mailto 以外は開かないようにしておく（2026-09-22 監査）。
import { shell } from 'electron'

const ALLOWED_PROTOCOLS = new Set(['http:', 'https:', 'mailto:'])

// 開いてよい URL なら true を返して開く。それ以外は何もしないで false。
export function openExternalSafely(url: string): boolean {
  let protocol = ''
  try {
    protocol = new URL(url).protocol
  } catch {
    console.warn('[safe-open] URL として読めないので開かない:', url)
    return false
  }
  if (!ALLOWED_PROTOCOLS.has(protocol)) {
    console.warn('[safe-open] この種類の URL は開かない:', protocol, url)
    return false
  }
  void shell.openExternal(url)
  return true
}
