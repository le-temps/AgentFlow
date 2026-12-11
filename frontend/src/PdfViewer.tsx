import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { getDocument, GlobalWorkerOptions, TextLayer } from 'pdfjs-dist'
import type { PDFDocumentLoadingTask, PDFDocumentProxy, RenderTask } from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'

// Electron 的 Chromium 不带 Chrome 的 PDF Viewer 扩展，<iframe> 内嵌 application/pdf
// 只会出现灰色外壳而不显示页面。这里改用 pdf.js 把原件渲染到 canvas，并叠加文本层，
// 使文字可选中、可被 Electron 的页内查找命中。
// 注意：非嵌入字体 / 预定义 CMap 的 PDF 需要额外提供 cmaps 与 standard_fonts 资源，
// 目前未随构建产物发布，遇到这类文件会退化为解析文本。
GlobalWorkerOptions.workerSrc = workerUrl

const MIN_FIT_SCALE = 0.3
const MAX_FIT_SCALE = 3
const PAGE_SIDE_PADDING = 32
const ZOOM_MIN = 0.5
const ZOOM_MAX = 3

export function pageNumberFromLocation(location: string): number | null {
  const match = location.match(/page\s*(\d+)/i)
  if (!match) return null
  const value = Number(match[1])
  return Number.isFinite(value) && value > 0 ? value : null
}

type PageSize = { width: number; height: number }
type LoadState =
  | { status: 'loading'; progress: number }
  | { status: 'ready' }
  | { status: 'error'; message: string }

type RenderState = {
  version: number
  rendered: Map<number, number>
  tasks: Map<number, RenderTask>
  textLayers: Map<number, TextLayer>
}

type Props = {
  url: string
  initialPage?: number | null
  fallbackText?: string
}

export function PdfViewer({ url, initialPage, fallbackText }: Props) {
  const [load, setLoad] = useState<LoadState>({ status: 'loading', progress: 0 })
  const [pageSizes, setPageSizes] = useState<PageSize[]>([])
  const [zoom, setZoom] = useState(1)
  const [availableWidth, setAvailableWidth] = useState(0)
  const [currentPage, setCurrentPage] = useState(1)
  const [focusPage, setFocusPage] = useState<number | null>(null)
  const [showFallback, setShowFallback] = useState(false)

  const scrollRef = useRef<HTMLDivElement>(null)
  const pageEls = useRef(new Map<number, HTMLDivElement>())
  const docRef = useRef<PDFDocumentProxy | null>(null)
  const observerRef = useRef<IntersectionObserver | null>(null)
  const renderState = useRef<RenderState>({
    version: 0,
    rendered: new Map(),
    tasks: new Map(),
    textLayers: new Map(),
  })
  const renderPageRef = useRef<(pageNumber: number) => void>(() => {})

  const numPages = pageSizes.length
  const fitScale = useMemo(() => {
    if (!availableWidth || !pageSizes[0]) return 1
    return Math.max(MIN_FIT_SCALE, Math.min(MAX_FIT_SCALE, (availableWidth - PAGE_SIDE_PADDING) / pageSizes[0].width))
  }, [availableWidth, pageSizes])
  const scale = fitScale * zoom

  useEffect(() => {
    let cancelled = false
    let done = false
    let task: PDFDocumentLoadingTask | null = null
    setLoad({ status: 'loading', progress: 0 })
    setPageSizes([])
    setShowFallback(false)
    setCurrentPage(1)
    setFocusPage(null)
    renderState.current.rendered.clear()

    // Fetch the whole file ourselves and hand pdf.js a byte array. Letting
    // pdf.js own the URL makes it issue Range/auto-fetch requests whose
    // onProgress callbacks keep firing AFTER getDocument resolves; those late
    // callbacks used to flip the status back to "loading" forever, so the
    // page canvases were never mounted. Loading once also removes the >100%
    // progress artefacts caused by overlapping chunk counters.
    const fail = (message: string) => {
      if (cancelled || done) return
      done = true
      setLoad({ status: 'error', message })
      void task?.destroy()
    }
    const timeoutId = window.setTimeout(() => fail('加载超时，请重试或改用解析文本'), 30000)

    void (async () => {
      try {
        const response = await fetch(url)
        if (!response.ok) throw new Error(`HTTP ${response.status}`)
        const total = Number(response.headers.get('content-length')) || 0
        let data: Uint8Array
        if (response.body && total > 0) {
          const reader = response.body.getReader()
          const chunks: Uint8Array[] = []
          let received = 0
          for (;;) {
            const { done: finished, value } = await reader.read()
            if (finished) break
            chunks.push(value)
            received += value.byteLength
            if (!cancelled && !done) {
              setLoad({ status: 'loading', progress: Math.min(0.99, received / total) })
            }
          }
          data = new Uint8Array(received)
          let offset = 0
          for (const chunk of chunks) { data.set(chunk, offset); offset += chunk.byteLength }
        } else {
          data = new Uint8Array(await response.arrayBuffer())
        }
        if (cancelled) return
        task = getDocument({ data })
        const doc = await task.promise
        if (cancelled) { void doc.destroy(); return }
        docRef.current = doc
        const sizes = await Promise.all(
          Array.from({ length: doc.numPages }, (_, index) =>
            doc.getPage(index + 1).then(page => {
              const viewport = page.getViewport({ scale: 1 })
              return { width: viewport.width, height: viewport.height }
            }).catch(() => ({ width: 612, height: 792 })),
          ),
        )
        if (cancelled || done) return
        done = true
        setPageSizes(sizes)
        setLoad({ status: 'ready' })
      } catch (error) {
        fail(error instanceof Error ? error.message : String(error))
      } finally {
        window.clearTimeout(timeoutId)
      }
    })()

    return () => {
      cancelled = true
      window.clearTimeout(timeoutId)
      void task?.destroy()
      void docRef.current?.destroy()
      docRef.current = null
    }
  }, [url])

  useEffect(() => () => {
    const state = renderState.current
    for (const task of state.tasks.values()) task.cancel()
    for (const layer of state.textLayers.values()) layer.cancel()
  }, [])

  const renderPage = useCallback(async (pageNumber: number) => {
    const doc = docRef.current
    const state = renderState.current
    const version = state.version
    if (!doc || !pageSizes.length || state.rendered.get(pageNumber) === version) return
    const element = pageEls.current.get(pageNumber)
    if (!element) return
    const canvas = element.querySelector('canvas')
    const textDiv = element.querySelector<HTMLDivElement>('.af-pdf-text')
    if (!canvas || !textDiv) return
    state.tasks.get(pageNumber)?.cancel()
    state.textLayers.get(pageNumber)?.cancel()
    try {
      const page = await doc.getPage(pageNumber)
      if (state.version !== version) return
      const viewport = page.getViewport({ scale })
      const dpr = window.devicePixelRatio || 1
      const width = Math.floor(viewport.width)
      const height = Math.floor(viewport.height)
      canvas.width = Math.max(1, Math.floor(viewport.width * dpr))
      canvas.height = Math.max(1, Math.floor(viewport.height * dpr))
      canvas.style.width = `${width}px`
      canvas.style.height = `${height}px`
      element.style.width = `${width}px`
      element.style.height = `${height}px`
      element.style.setProperty('--total-scale-factor', String(scale))
      textDiv.replaceChildren()
      textDiv.style.setProperty('--total-scale-factor', String(scale))
      const renderTask = page.render({
        canvas,
        viewport,
        transform: dpr === 1 ? undefined : [dpr, 0, 0, dpr, 0, 0],
      })
      state.tasks.set(pageNumber, renderTask)
      await renderTask.promise
      if (state.version !== version) return
      state.tasks.delete(pageNumber)
      const textLayer = new TextLayer({
        textContentSource: page.streamTextContent(),
        container: textDiv,
        viewport,
      })
      state.textLayers.set(pageNumber, textLayer)
      await textLayer.render()
      if (state.version !== version) return
      state.rendered.set(pageNumber, version)
      state.textLayers.delete(pageNumber)
    } catch (error) {
      const name = error && typeof error === 'object' && 'name' in error ? String((error as { name: unknown }).name) : ''
      if (name === 'RenderingCancelledException' || name === 'AbortException') return
      if (state.version === version) {
        setLoad({ status: 'error', message: `第 ${pageNumber} 页渲染失败：${error instanceof Error ? error.message : String(error)}` })
      }
    }
  }, [pageSizes.length, scale])
  renderPageRef.current = pageNumber => { void renderPage(pageNumber) }

  useEffect(() => {
    const element = scrollRef.current
    if (!element) return
    const update = () => setAvailableWidth(element.clientWidth)
    update()
    const observer = new ResizeObserver(update)
    observer.observe(element)
    return () => observer.disconnect()
  }, [load.status, showFallback])

  useEffect(() => {
    if (load.status !== 'ready' || !scrollRef.current) return
    const observer = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue
        const pageNumber = Number((entry.target as HTMLElement).dataset.page)
        renderPageRef.current(pageNumber)
      }
    }, { root: scrollRef.current, rootMargin: '600px 0px' })
    pageEls.current.forEach(element => observer.observe(element))
    observerRef.current = observer
    return () => { observer.disconnect(); observerRef.current = null }
  }, [load.status, numPages, showFallback])

  // 缩放、页尺寸变化，或从「解析文本」切回 PDF 后让所有页失效：
  // 切回时 React 会挂载全新的空白 canvas，但 rendered 里还留着旧标记；
  // 不递增 version 的话 renderPage 会被短路，页面就一直是空白。
  useEffect(() => {
    const state = renderState.current
    state.version += 1
    state.rendered.clear()
    for (const task of state.tasks.values()) task.cancel()
    state.tasks.clear()
    for (const layer of state.textLayers.values()) layer.cancel()
    state.textLayers.clear()
    const observer = observerRef.current
    if (observer) pageEls.current.forEach(element => { observer.unobserve(element); observer.observe(element) })
  }, [scale, numPages, showFallback])

  const goToPage = useCallback((target: number) => {
    if (!numPages) return
    const clamped = Math.max(1, Math.min(numPages, target))
    const element = pageEls.current.get(clamped)
    if (element && scrollRef.current) {
      scrollRef.current.scrollTo({ top: element.offsetTop - 12, behavior: 'smooth' })
    }
    setCurrentPage(clamped)
  }, [numPages])

  useEffect(() => {
    if (load.status !== 'ready' || !numPages || !initialPage) return
    const target = Math.min(initialPage, numPages)
    setFocusPage(target)
    const timer = window.setTimeout(() => goToPage(target), 80)
    return () => window.clearTimeout(timer)
  }, [load.status, numPages, initialPage, goToPage])

  const handleScroll = useCallback(() => {
    const root = scrollRef.current
    if (!root) return
    const top = root.getBoundingClientRect().top + 60
    let best = 1
    let bestDistance = Infinity
    pageEls.current.forEach((element, pageNumber) => {
      const distance = Math.abs(element.getBoundingClientRect().top - top)
      if (distance < bestDistance) { bestDistance = distance; best = pageNumber }
    })
    setCurrentPage(best)
  }, [])

  const changeZoom = (delta: number) => setZoom(previous =>
    Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, Number((previous + delta).toFixed(2)))),
  )

  return (
    <div className="af-pdf">
      <div className="af-pdf-toolbar">
        <button type="button" className="af-pdf-btn" title="上一页" disabled={load.status !== 'ready'} onClick={() => goToPage(currentPage - 1)}>‹</button>
        <label className="af-pdf-page-input">第 <input
          type="number" min={1} max={numPages || 1} value={currentPage} disabled={load.status !== 'ready'}
          onChange={event => { const value = Number(event.target.value); if (Number.isFinite(value) && value >= 1) goToPage(value) }}
        /> / {numPages || '—'} 页</label>
        <button type="button" className="af-pdf-btn" title="下一页" disabled={load.status !== 'ready'} onClick={() => goToPage(currentPage + 1)}>›</button>
        <span className="af-pdf-sep" />
        <button type="button" className="af-pdf-btn" title="缩小" disabled={load.status !== 'ready'} onClick={() => changeZoom(-0.15)}>−</button>
        <span className="af-pdf-zoom">{Math.round(zoom * 100)}%</span>
        <button type="button" className="af-pdf-btn" title="放大" disabled={load.status !== 'ready'} onClick={() => changeZoom(0.15)}>+</button>
        <button type="button" className="af-pdf-btn af-pdf-text-btn" onClick={() => setZoom(1)}>适配宽度</button>
        <span className="af-pdf-spacer" />
        {focusPage && <span className="af-pdf-focus">证据：第 {focusPage} 页</span>}
        {!!fallbackText && <button type="button" className="af-pdf-btn af-pdf-text-btn" onClick={() => setShowFallback(value => !value)}>{showFallback ? '查看 PDF' : '解析文本'}</button>}
      </div>
      <div className="af-pdf-scroll" ref={scrollRef} onScroll={handleScroll}>
        {showFallback ? (
          <div className="af-pdf-fallback af-markdown"><ReactMarkdown remarkPlugins={[remarkGfm]}>{fallbackText}</ReactMarkdown></div>
        ) : load.status === 'error' ? (
          <div className="af-pdf-status">
            <p>PDF 渲染失败：{load.message}</p>
            {!!fallbackText && <button type="button" className="af-pdf-btn primary" onClick={() => setShowFallback(true)}>改用解析文本</button>}
          </div>
        ) : load.status === 'loading' ? (
          <div className="af-pdf-status">
            <p>正在加载 PDF…{load.progress > 0 ? ` ${Math.min(100, Math.round(load.progress * 100))}%` : ''}</p>
            {load.progress > 0 && <div className="af-pdf-progress"><span style={{ width: `${Math.min(100, Math.round(load.progress * 100))}%` }} /></div>}
          </div>
        ) : (
          <div className="af-pdf-pages">
            {pageSizes.map((size, index) => {
              const pageNumber = index + 1
              return (
                <div
                  key={pageNumber}
                  data-page={pageNumber}
                  ref={element => { if (element) pageEls.current.set(pageNumber, element); else pageEls.current.delete(pageNumber) }}
                  className={`af-pdf-page${focusPage === pageNumber ? ' af-pdf-focused' : ''}`}
                  style={{ width: Math.floor(size.width * scale), height: Math.floor(size.height * scale) }}
                >
                  <canvas />
                  <div className="af-pdf-text" />
                  <span className="af-pdf-page-num">{pageNumber}</span>
                </div>
              )
            })}
          </div>
        )}
      </div>
    </div>
  )
}
