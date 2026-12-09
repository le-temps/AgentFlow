/**
 * Adapted from dsh-desktop/dsh-plugin-desktop/src/client/layout-state.ts.
 * Copyright (c) 2026 Anywhere Labs. MIT license; see THIRD_PARTY_NOTICES.md.
 */
export type DesktopColumns = { sidebar: number; center: number; rightbar: number }

const SIDEBAR_COLLAPSED = 56
const SIDEBAR_MIN = 264
const SIDEBAR_MAX = 420
const RIGHTBAR_MIN = 300
const RIGHTBAR_MAX_RATIO = 0.7
const CENTER_MIN = 400

function clamp(value: number, min: number, max: number) {
  return Math.min(max, Math.max(min, Math.round(value)))
}

export function computeDesktopColumns(viewport: number, sidebar: number, rightbar: number,
                                      collapsedWidth = SIDEBAR_COLLAPSED): DesktopColumns {
  const sidebarWidth = sidebar === 0 ? collapsedWidth : clamp(sidebar, SIDEBAR_MIN, SIDEBAR_MAX)
  const available = viewport - sidebarWidth - CENTER_MIN
  const resolvedRightbar = rightbar === 0 || available < RIGHTBAR_MIN
    ? 0
    : Math.min(available, clamp(rightbar, RIGHTBAR_MIN, viewport * RIGHTBAR_MAX_RATIO))
  return { sidebar: sidebarWidth, center: Math.max(0, viewport - sidebarWidth - resolvedRightbar), rightbar: resolvedRightbar }
}
