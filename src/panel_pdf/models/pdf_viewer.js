// The web layer reads globalThis.pdfjsLib when its module is evaluated.
import { AnnotationMode, AnnotationType, getDocument, PDFDataRangeTransport, PDFWorker, version } from 'pdfjs-dist/build/pdf.mjs'
import { EventBus, FindState, PDFFindController, PDFLinkService, TextLayerBuilder } from 'pdfjs-dist/web/pdf_viewer.mjs'

const chunkSize = 65536
// Servers without range support send the whole file in one response.
const maxFullBytes = 128 * 1024 ** 2
// Thumbnail button height plus its bottom margin in pdf_viewer.css.
const thumbnailRow = 156

async function readBody(response, limit) {
  if (+response.headers.get('Content-Length') > limit) {
    void response.body?.cancel().catch(() => {})
    throw new Error('PDF response too large')
  }
  if (!response.body) return new Uint8Array(0)
  const reader = response.body.getReader()
  const chunks = []
  let size = 0
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    size += value.length
    if (size > limit) {
      void reader.cancel().catch(() => {})
      throw new Error('PDF response too large')
    }
    chunks.push(value)
  }
  const data = new Uint8Array(size)
  let offset = 0
  for (const chunk of chunks) {
    data.set(chunk, offset)
    offset += chunk.length
  }
  return data
}

async function readPDF(source, signal, failed) {
  // PDF.js transfers the buffer to its worker. Keep the model's copy intact.
  if (source instanceof Uint8Array) return { data: source.slice() }
  if (typeof source !== 'string') return { data: new Uint8Array(source.slice(0)) }
  const url = new URL(source, location.href)
  if (!['http:', 'https:'].includes(url.protocol) || url.origin !== location.origin) {
    throw new Error('Expected a same-origin URL')
  }
  let length, etag
  async function request(begin, end) {
    const headers = { Range: `bytes=${begin}-${end - 1}` }
    if (etag) headers['If-Range'] = etag
    const response = await fetch(url, {
      headers, signal, mode: 'same-origin', credentials: 'same-origin', redirect: 'error', cache: 'no-store',
    })
    if (!length && response.status === 200) return readBody(response, maxFullBytes)
    const match = /^bytes (\d+)-(\d+)\/(\d+)$/.exec(response.headers.get('Content-Range'))
    if (response.status !== 206 || !match || +match[1] !== begin ||
        +match[2] !== Math.min(end, +match[3]) - 1 || (length && +match[3] !== length)) {
      throw new Error('Invalid PDF range response')
    }
    length = +match[3]
    const tag = response.headers.get('ETag')
    if (etag && tag && tag !== etag) throw new Error('PDF changed during loading')
    if (tag?.startsWith('"')) etag = tag
    const data = await readBody(response, +match[2] + 1 - begin)
    if (data.length !== +match[2] + 1 - begin) throw new Error('Incomplete PDF range')
    return data
  }
  const first = await request(0, chunkSize)
  if (!length || length === first.length) return { data: first }
  const range = new PDFDataRangeTransport(length, first, true)
  // PDF.js can coalesce adjacent missing chunks into a single request.
  range.requestDataRange = async (begin, end) => {
    try {
      const stop = Math.min(end, length)
      const data = new Uint8Array(stop - begin)
      for (let offset = begin; offset < stop; offset += chunkSize) {
        data.set(await request(offset, Math.min(stop, offset + chunkSize)), offset - begin)
      }
      if (!signal.aborted) range.onDataRange(begin, data)
    } catch {
      failed()
    }
  }
  return { range, rangeChunkSize: chunkSize, disableStream: true, disableAutoFetch: true }
}

function resources(doc, files) {
  if (files) {
    const blob = new Blob([files['pdf.worker.js']], { type: 'text/javascript' })
    doc.workerURL = URL.createObjectURL(blob)
    return {
      useWorkerFetch: false,
      BinaryDataFactory: class {
        async fetch({ filename }) {
          const data = Object.hasOwn(files, filename) ? files[filename] : null
          if (!(data instanceof ArrayBuffer || data instanceof Uint8Array)) {
            throw new Error(`Missing PDF asset: ${filename}`)
          }
          return new Uint8Array(data.slice(0))
        }
      },
    }
  }
  const assets = new URL(`./${version}/`, import.meta.url)
  doc.workerURL = new URL('pdf.worker.js', assets)
  return {
    cMapUrl: `${assets}cmaps/`, standardFontDataUrl: `${assets}standard_fonts/`,
    wasmUrl: `${assets}wasm/`, iccUrl: `${assets}iccs/`,
  }
}

// Find offsets refer to the concatenated text, not individual text layer spans.
function highlighter({ bus, find }, pageIndex, signal) {
  let spans, strings
  function update() {
    const matches = find.highlightMatches && find.pageMatches[pageIndex] || []
    const lengths = find.pageMatchesLength[pageIndex]
    let offset = 0, index = 0, selected
    for (const [i, str] of strings.entries()) {
      const span = spans[i]
      if (span.childElementCount) span.textContent = str
      const end = offset + str.length
      let cursor = 0
      while (matches[index] < end) {
        const start = Math.max(0, matches[index] - offset)
        const stop = matches[index] + lengths[index] - offset
        if (!cursor) span.replaceChildren()
        const mark = document.createElement('span')
        mark.className = 'highlight appended'
        if (find.selected.pageIdx === pageIndex && find.selected.matchIdx === index) {
          mark.classList.add('selected')
          selected ??= mark
        }
        mark.textContent = str.slice(start, stop)
        span.append(str.slice(cursor, start), mark)
        cursor = stop
        if (stop > str.length) break
        index++
      }
      if (cursor) span.append(str.slice(cursor))
      offset = end
    }
    if (selected?.isConnected) {
      // PDF.js normally scrolls the entire notebook to the top of each match.
      const element = {
        scrollIntoView: () => selected.scrollIntoView({ block: 'nearest', inline: 'nearest', container: 'nearest' }),
      }
      find.scrollMatchIntoView({ element, pageIndex, matchIndex: find.selected.matchIdx })
    }
  }
  return {
    setTextMapping(divs, items) { spans = divs; strings = items },
    enable() {
      bus.on('updatetextlayermatches', event => {
        if (event.pageIndex === -1 || event.pageIndex === pageIndex) update()
      }, { signal })
    },
    disable() {}, // The page's abort signal removes the listener.
  }
}

function addLinks(paper, annotations, viewport, doc, fail) {
  for (const { annotationType, dest, rect } of annotations) {
    if (annotationType !== AnnotationType.LINK || !dest) continue
    if (!Array.isArray(rect) || rect.length !== 4 || !rect.every(Number.isFinite)) continue
    const [x, y] = viewport.convertToViewportPoint(rect[0], rect[1])
    const [x2, y2] = viewport.convertToViewportPoint(rect[2], rect[3])
    const link = document.createElement('button')
    link.type = 'button'
    link.ariaLabel = 'Go to document destination'
    link.className = 'pdf-link'
    Object.assign(link.style, {
      left: `${Math.min(x, x2)}px`, top: `${Math.min(y, y2)}px`,
      width: `${Math.abs(x2 - x)}px`, height: `${Math.abs(y2 - y)}px`,
    })
    link.onclick = () => { void doc.links.goToDestination(dest).catch(() => fail(doc)) }
    paper.append(link)
  }
}

function getSelection(paper) {
  // In a Panel shadow root the document range may be retargeted to the host.
  return paper.getRootNode().getSelection?.() ?? document.getSelection()
}

function selectionDetail(paper, viewport, number) {
  const selection = getSelection(paper)
  if (!selection?.rangeCount || selection.isCollapsed) return
  const range = selection.getRangeAt(0)
  if (!paper.contains(range.commonAncestorContainer)) return
  const text = selection.toString()
  if (!text.trim()) return
  const bounds = paper.getBoundingClientRect()
  if (!bounds.width || !bounds.height) return
  const point = (x, y) => viewport.convertToPdfPoint(
    (x - bounds.left) * viewport.width / bounds.width,
    (y - bounds.top) * viewport.height / bounds.height,
  )
  const quads = []
  const seen = new Set()
  for (const { left, top, right, bottom } of range.getClientRects()) {
    if (left >= right || top >= bottom) continue
    // A fully selected span and its text node can produce the same rectangle.
    const key = `${left},${top},${right},${bottom}`
    if (seen.has(key)) continue
    seen.add(key)
    quads.push([...point(left, bottom), ...point(right, bottom), ...point(right, top), ...point(left, top)])
    if (quads.length === 256) break
  }
  if (quads.length) return { page: number, text: text.slice(0, 4096).toWellFormed(), quads }
}

// Project a unit square onto the four corners, then scale the input by the
// measured word size. For rectangular scans the perspective terms g and h vanish.
function wordTransform(viewport, quad, width, height) {
  if (width <= 0 || height <= 0) return null
  const point = i => viewport.convertToViewportPoint(quad[i], quad[i + 1])
  const [x, y] = point(0), [r, t] = point(2), [u, v] = point(4), [l, b] = point(6)
  const dx = x - r + u - l, dy = y - t + v - b
  const det = (r - u) * (b - v) - (l - u) * (t - v)
  if (!det || !Number.isFinite(det)) return null
  const g = (dx * (b - v) - dy * (l - u)) / det
  const h = (dy * (r - u) - dx * (t - v)) / det
  const matrix = [
    (r - x + g * r) / width, (t - y + g * t) / width, 0, g / width,
    (l - x + h * l) / height, (b - y + h * b) / height, 0, h / height,
    0, 0, 1, 0, x, y, 0, 1,
  ]
  return matrix.every(Number.isFinite) ? 'matrix3d(' + matrix.join(',') + ')' : null
}

function ocrLayer(div, viewport, words) {
  // PDF.js rotates native text as a group. Our coordinates already include
  // the rotation. Keep its selection and copy handlers and end-of-page marker.
  div.removeAttribute('data-main-rotation')
  div.style.width = div.style.height = '100%'
  // Client rectangles include ancestor scaling, but the matrix uses local page pixels.
  const bounds = div.getBoundingClientRect()
  if (!bounds.width || !bounds.height) return
  const sx = bounds.width / viewport.width, sy = bounds.height / viewport.height
  const container = document.createElement('div')
  container.className = 'pdf-ocr'
  const spans = []
  for (const { text } of words) {
    const span = document.createElement('span')
    span.textContent = text
    container.append(span)
    spans.push(span)
  }
  div.prepend(container)
  // Batch layout reads before applying transforms to avoid reflow per word.
  const transforms = spans.map((span, i) => {
    const { width, height } = span.getBoundingClientRect()
    return wordTransform(viewport, words[i].quad, width / sx, height / sy)
  })
  spans.forEach((span, i) => {
    if (transforms[i] === null) return span.remove()
    if (span.previousSibling) span.before(' ')
    span.style.transform = transforms[i]
  })
}

function highlightLayer(model, reader, paper, viewport, number, generation, signal) {
  const svg = tag => document.createElementNS('http://www.w3.org/2000/svg', tag)
  const layer = svg('svg')
  layer.classList.add('pdf-highlight-layer')
  layer.setAttribute('viewBox', `0 0 ${viewport.width} ${viewport.height}`)
  paper.querySelector('.textLayer').before(layer)
  const groups = new Map()
  let hovered, start, selectionFrame

  function send(name, detail) {
    model.send_event(name, new CustomEvent(name, { detail }))
  }

  function activate(id) {
    send('highlight_click', { id, page: number, generation })
  }

  function markActive() {
    const active = groups.get(model.active_highlight)
    for (const group of groups.values()) {
      group.classList.toggle('active', group === active)
    }
    return active
  }

  function center() {
    const active = markActive()
    if (!active) return
    const scroller = paper.parentElement
    const target = active.getBoundingClientRect()
    const area = scroller.getBoundingClientRect()
    scroller.scrollBy({
      left: target.left + target.width / 2 - area.left - area.width / 2,
      top: target.top + target.height / 2 - area.top - area.height / 2,
    })
    if (!matchMedia('(prefers-reduced-motion: reduce)').matches) {
      active.animate([{ strokeWidth: 4 }, { strokeWidth: 1.5 }], { duration: 600 })
    }
  }

  function paint() {
    layer.replaceChildren()
    groups.clear()
    hovered = null
    for (const { id, page, label, quads, color, opacity } of model.highlights) {
      if (page !== number) continue
      const group = svg('g')
      group.dataset.id = id
      group.setAttribute('role', 'button')
      group.setAttribute('tabindex', '0')
      group.setAttribute('aria-label', label)
      group.setAttribute('fill', color)
      group.setAttribute('fill-opacity', opacity)
      group.onkeydown = event => {
        if (event.key !== 'Enter' && event.key !== ' ') return
        event.preventDefault()
        if (!event.repeat) activate(id)
      }
      for (const quad of quads) {
        const points = []
        for (let i = 0; i < quad.length; i += 2) {
          points.push(viewport.convertToViewportPoint(quad[i], quad[i + 1]).join(','))
        }
        const polygon = svg('polygon')
        polygon.setAttribute('points', points.join(' '))
        group.append(polygon)
      }
      groups.set(id, group)
      layer.append(group)
    }
    markActive()
  }

  // Keep the text layer as the pointer target. Test the actual polygons in
  // reverse paint order, so a slanted edge or a gap between lines is not a hit.
  function hit(event) {
    if (!groups.size || event.target?.closest?.('.pdf-link')) return
    const ctm = layer.getScreenCTM()
    if (!ctm || ctm.a * ctm.d === ctm.b * ctm.c) return
    const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(ctm.inverse())
    for (let group = layer.lastElementChild; group; group = group.previousElementSibling) {
      for (const polygon of group.children) {
        if (polygon.isPointInFill(point)) return group.dataset.id
      }
    }
  }

  paper.onpointermove = event => {
    if (event.buttons) return
    const id = hit(event)
    if (id && id !== hovered) send('highlight_hover', { id, page: number, generation })
    hovered = id
  }
  paper.onpointerleave = () => { hovered = null }
  paper.onpointerdown = event => {
    if (event.button !== 0) return
    cancelAnimationFrame(selectionFrame)
    start = event
    document.addEventListener('pointerup', () => {
      // A click inside selected text collapses the range on mouseup, after pointerup.
      selectionFrame = requestAnimationFrame(() => { if (!signal.aborted) selected() })
    }, { once: true, signal })
  }
  paper.onclick = event => {
    if (!start || Math.hypot(start.clientX - event.clientX, start.clientY - event.clientY) > 4 ||
        !(getSelection(paper)?.isCollapsed ?? true)) return
    const id = hit(event)
    if (id) activate(id)
  }
  function selected() {
    const detail = selectionDetail(paper, viewport, number)
    if (detail) send('text_select', { ...detail, generation })
  }
  reader.addEventListener('keyup', event => {
    if (event.shiftKey && event.key.startsWith('Arrow')) selected()
  }, { signal })
  paint()
  center()
  return { paint, center }
}

function renderCanvas(page, viewport, signal) {
  const canvas = document.createElement('canvas')
  const ratio = Math.min(devicePixelRatio, 2, Math.sqrt(16e6 / (viewport.width * viewport.height)))
  canvas.width = Math.ceil(viewport.width * ratio)
  canvas.height = Math.ceil(viewport.height * ratio)
  const task = page.render({
    canvas, viewport, transform: [ratio, 0, 0, ratio, 0, 0], annotationMode: AnnotationMode.DISABLE,
  })
  signal.addEventListener('abort', () => {
    task.cancel()
    page.cleanup()
  }, { once: true })
  return task.promise.then(() => canvas)
}

// Material Icons (Apache 2.0) paths, as panel.ui renders them.
const ICONS = {
  thumbnails: 'M2 4v16h20V4zm18 4.67h-2.5V6H20zm-2.5 2H20v2.67h-2.5zM4 6h11.5v12H4zm13.5 12v-2.67H20V18z',
  previous: 'M15.41 7.41 14 6l-6 6 6 6 1.41-1.41L10.83 12z',
  next: 'M10 6 8.59 7.41 13.17 12l-4.58 4.59L10 18l6-6z',
  zoomOut: 'M19 13H5v-2h14z',
  zoomIn: 'M19 13h-6v6h-2v-6H5v-2h6V5h2v6h6z',
  rotate: 'M15.55 5.55 11 1v3.07C7.06 4.56 4 7.92 4 12s3.05 7.44 7 7.93v-2.02c-2.84-.48-5-2.94-5-5.91s2.16-5.43 5-5.91V10zM19.93 11c-.17-1.39-.72-2.73-1.62-3.89l-1.42 1.42c.54.75.88 1.6 1.02 2.47zM13 17.9v2.02c1.39-.17 2.74-.71 3.9-1.61l-1.44-1.44c-.75.54-1.59.89-2.46 1.03m3.89-2.42 1.42 1.41c.9-1.16 1.45-2.5 1.62-3.89h-2.02c-.14.87-.48 1.72-1.02 2.48',
  search: 'M15.5 14h-.79l-.28-.27C15.41 12.59 16 11.11 16 9.5 16 5.91 13.09 3 9.5 3S3 5.91 3 9.5 5.91 16 9.5 16c1.61 0 3.09-.59 4.23-1.57l.27.28v.79l5 4.99L20.49 19zm-6 0C7.01 14 5 11.99 5 9.5S7.01 5 9.5 5 14 7.01 14 9.5 11.99 14 9.5 14',
  up: 'M7.41 15.41 12 10.83l4.59 4.58L18 14l-6-6-6 6z',
  down: 'M7.41 8.59 12 13.17l4.59-4.58L18 10l-6 6-6-6z',
  menu: 'M3 17v2h6v-2zM3 5v2h10V5zm10 16v-2h8v-2h-8v-2h-2v6zM7 9v2H3v2h4v2h2V9zm14 4v-2H11v2zm-6-4h2V7h4V5h-4V3h-2z',
  caret: 'm7 10 5 5 5-5z',
}
// The thumbnail rail opens on the left, so mirror the sidebar icon.
const MIRRORED = new Set(['thumbnails'])
const icon = (name, className = '') =>
  `<svg class="pdf-icon ${className}" viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="${ICONS[name]}"${MIRRORED.has(name) ? ' transform="matrix(-1 0 0 1 24 0)"' : ''}/></svg>`

export function render({ model, el, view }) {
  el.innerHTML = `
    <section class="pdf-reader" aria-label="PDF viewer" tabindex="0">
      <nav aria-label="PDF pages">
        <button type="button" disabled aria-label="Thumbnails" aria-expanded="false">${icon('thumbnails')}</button>
        <div class="pdf-page-controls">
          <button type="button" disabled aria-label="Previous page">${icon('previous')}</button>
          <output>Loading PDF…</output>
          <button type="button" disabled aria-label="Next page">${icon('next')}</button>
        </div>
        <div class="pdf-view-controls">
          <button type="button" disabled class="pdf-view-toggle" aria-label="Zoom and rotate" aria-expanded="false" hidden><span class="pdf-view-label"></span>${icon('caret', 'pdf-view-caret')}${icon('menu', 'pdf-view-icon')}</button>
          <div class="pdf-zoom-controls" role="group" aria-label="Zoom and rotate">
            <button type="button" disabled aria-label="Zoom out">${icon('zoomOut')}</button>
            <button type="button" disabled aria-label="Fit width" class="pdf-zoom"></button>
            <button type="button" disabled aria-label="Zoom in">${icon('zoomIn')}</button>
            <button type="button" disabled aria-label="Rotate clockwise">${icon('rotate')}</button>
          </div>
        </div>
        <div class="pdf-find">
          <button type="button" disabled class="pdf-find-toggle" aria-label="Find in PDF" aria-expanded="false">${icon('search')}</button>
          <input type="search" aria-label="Find in PDF" placeholder="Find in PDF" hidden>
          <output hidden></output>
          <button type="button" disabled aria-label="Previous match" hidden>${icon('up')}</button>
          <button type="button" disabled aria-label="Next match" hidden>${icon('down')}</button>
        </div>
        <small class="pdf-standalone" hidden>Browser only</small>
      </nav>
      <div class="pdf-body">
        <aside aria-label="Page thumbnails" hidden></aside>
        <div class="pdf-pages"></div>
      </div>
      <div class="pdf-font-probe" aria-hidden="true"></div>
    </section>`
  const reader = el.querySelector('section')
  const nav = el.querySelector('nav')
  const viewControls = el.querySelector('.pdf-view-controls')
  const zoomControls = el.querySelector('.pdf-zoom-controls')
  const find = el.querySelector('.pdf-find')
  const [toggle, previous, next, viewToggle, minus, zoom, plus, rotate, findToggle, up, down] = el.querySelectorAll('nav button')
  const viewLabel = viewToggle.querySelector('.pdf-view-label')
  const [label, matches] = el.querySelectorAll('output')
  const query = el.querySelector('input')
  const pages = el.querySelector('.pdf-pages')
  const rail = el.querySelector('aside')
  const { files, dark, static: standalone } = model.esm_constants
  // Panel UI switches the enclosing component's theme without changing the document.
  let parent = view.parent
  while (parent && (!parent.model_proxy || parent.model.data?.dark_theme == null)) parent = parent.parent
  function syncTheme() {
    const { vscodeThemeKind, jpThemeLight } = document.body.dataset
    const { theme } = document.documentElement.dataset
    if (vscodeThemeKind) {
      reader.style.colorScheme = ['vscode-dark', 'vscode-high-contrast'].includes(vscodeThemeKind) ? 'dark' : 'light'
    } else if (jpThemeLight != null) {
      reader.style.colorScheme = jpThemeLight === 'false' ? 'dark' : 'light'
    } else if (theme === 'light' || theme === 'dark') {
      reader.style.colorScheme = theme
    } else if (parent) {
      reader.style.colorScheme = parent.model.data.dark_theme ? 'dark' : 'light'
    } else {
      reader.style.colorScheme = dark ? 'dark' : ''
    }
  }
  const themeObserver = new MutationObserver(syncTheme)
  themeObserver.observe(document.body, { attributeFilter: ['data-jp-theme-light', 'data-vscode-theme-kind'] })
  themeObserver.observe(document.documentElement, { attributeFilter: ['data-theme'] })
  parent?.model_proxy.on('dark_theme', syncTheme)
  if (dark) reader.style.colorScheme = 'dark'
  else syncTheme()
  el.querySelector('small').hidden = !standalone
  reader.classList.toggle('pdf-frameless', !model.frame)
  let current, drawing, overlay, updateOCR, width, visible = false, needsOpen = true, finding = false
  let zoomInMenu = false, viewMenuOpen = false, thumbsInMenu = false, compactLabel = false, shortCounts = false
  let pageInfo = null, matchInfo = null, statusText = 'Loading PDF…'

  // One unconstrained copy of every label text in every font the toolbar tiers use, so any width change of the real text refits the toolbar.
  const probeBox = el.querySelector('.pdf-font-probe')
  const probeFonts = ['body', 'caption', 'small', 'tiny']
  const probeSize = new ResizeObserver(() => syncToolbar())
  let probeLabel = [], probeMatches = [], probeZoom = ''
  function syncProbes() {
    const texts = [...probeLabel, ...probeMatches, probeZoom, ...(standalone ? ['Browser only'] : [])].filter(Boolean)
    const needed = texts.length * probeFonts.length
    while (probeBox.children.length < needed) {
      const probe = document.createElement('span')
      probe.className = `pdf-probe-${probeFonts[probeBox.children.length % probeFonts.length]}`
      probeBox.append(probe)
      probeSize.observe(probe)
    }
    const probes = [...probeBox.children]
    probes.forEach((probe, i) => {
      const text = texts[Math.floor(i / probeFonts.length)] ?? ''
      if (probe.dataset.text !== text) probe.dataset.text = text
    })
  }

  function renderLabel(compact, short = shortCounts) {
    compactLabel = compact
    shortCounts = short
    if (pageInfo) {
      const full = `Page ${pageInfo.number} of ${pageInfo.count}`
      label.textContent = short ? String(pageInfo.number) : compact ? `${pageInfo.number}/${pageInfo.count}` : full
      label.ariaLabel = full
      label.title = full
      probeLabel = [full, `${pageInfo.number}/${pageInfo.count}`, String(pageInfo.number)]
    } else {
      label.textContent = statusText
      label.removeAttribute('aria-label')
      label.title = statusText
      probeLabel = [statusText]
    }
    syncProbes()
  }

  function renderMatches(short = shortCounts) {
    probeMatches = matchInfo && !matchInfo.pending ? [`${matchInfo.index}/${matchInfo.total}`, String(matchInfo.index), '0'] : ['…']
    syncProbes()
    if (!matchInfo) {
      matches.textContent = ''
      matches.removeAttribute('aria-label')
      matches.removeAttribute('title')
    } else if (matchInfo.pending) {
      matches.textContent = '…'
      matches.ariaLabel = 'Searching'
      matches.title = 'Searching'
    } else {
      const { index, total } = matchInfo
      const full = total ? `Match ${index} of ${total}` : 'No matches'
      matches.textContent = short ? (total ? String(index) : '0') : `${index}/${total}`
      matches.ariaLabel = full
      matches.title = full
    }
  }

  function setStatus(text) {
    pageInfo = null
    statusText = text
    renderLabel(compactLabel)
    syncToolbar()
  }

  function positionViewMenu() {
    if (!viewMenuOpen || !zoomInMenu) {
      zoomControls.style.left = ''
      return
    }
    zoomControls.style.left = '0px'
    const readerBox = reader.getBoundingClientRect()
    const menuBox = zoomControls.getBoundingClientRect()
    const margin = 4
    let shift = 0
    if (menuBox.right > readerBox.right - margin) shift = (readerBox.right - margin) - menuBox.right
    if (menuBox.left + shift < readerBox.left + margin) shift = (readerBox.left + margin) - menuBox.left
    if (shift) zoomControls.style.left = `${Math.round(shift)}px`
  }

  function setViewMenuOpen(open, { focus = false } = {}) {
    const nextOpen = Boolean(open && zoomInMenu)
    if (viewMenuOpen === nextOpen) {
      if (nextOpen) positionViewMenu()
      return
    }
    const focusedInside = !nextOpen && zoomControls.contains(el.getRootNode().activeElement)
    viewMenuOpen = nextOpen
    viewToggle.ariaExpanded = String(nextOpen)
    zoomControls.hidden = zoomInMenu && !nextOpen
    if (nextOpen) {
      positionViewMenu()
      if (focus) {
        const target = [...zoomControls.querySelectorAll('button')].find(button => !button.disabled)
        target?.focus()
      }
    } else {
      zoomControls.style.left = ''
      if ((focus || focusedInside) && !viewToggle.hidden && !viewToggle.disabled) viewToggle.focus()
    }
  }

  function applyToolbarTier({ corner, compact, menu, narrow, moveThumbs, shortCounts: short, clipCounts }, openMenu) {
    reader.classList.toggle('pdf-standalone-corner', corner)
    nav.classList.toggle('pdf-compact', compact)
    nav.classList.toggle('pdf-zoom-menu', menu)
    nav.classList.toggle('pdf-narrow', narrow)
    nav.classList.toggle('pdf-clip-counts', clipCounts)
    zoomInMenu = menu
    if (moveThumbs !== thumbsInMenu) {
      thumbsInMenu = moveThumbs
      if (moveThumbs) zoomControls.prepend(toggle)
      else nav.prepend(toggle)
    }
    const menuLabel = moveThumbs ? 'Thumbnails, zoom and rotate' : 'Zoom and rotate'
    viewToggle.ariaLabel = menuLabel
    zoomControls.ariaLabel = menuLabel
    viewToggle.hidden = !menu
    zoomControls.hidden = menu && !openMenu
    renderLabel(compact, short)
    renderMatches(short)
  }

  function syncToolbar() {
    if (!nav.clientWidth) return
    const root = el.getRootNode()
    const active = root.activeElement
    const wasInZoom = zoomControls.contains(active)
    const wasOnViewToggle = active === viewToggle
    const wasOnThumbs = active === toggle
    const wasMenuOpen = viewMenuOpen
    const overflow = () => nav.scrollWidth > nav.clientWidth + 1 || (finding && find.scrollWidth > find.clientWidth + 1)
    const tiers = [
      { corner: false, compact: false, menu: false, narrow: false, moveThumbs: false, shortCounts: false, clipCounts: false },
      ...(standalone ? [{ corner: true, compact: false, menu: false, narrow: false, moveThumbs: false, shortCounts: false, clipCounts: false }] : []),
      { corner: standalone, compact: true, menu: false, narrow: false, moveThumbs: false, shortCounts: false, clipCounts: false },
      { corner: standalone, compact: true, menu: true, narrow: false, moveThumbs: false, shortCounts: false, clipCounts: false },
      { corner: standalone, compact: true, menu: true, narrow: true, moveThumbs: false, shortCounts: false, clipCounts: false },
      { corner: standalone, compact: true, menu: true, narrow: true, moveThumbs: true, shortCounts: false, clipCounts: false },
      { corner: standalone, compact: true, menu: true, narrow: true, moveThumbs: true, shortCounts: true, clipCounts: false },
      { corner: standalone, compact: true, menu: true, narrow: true, moveThumbs: true, shortCounts: true, clipCounts: true },
    ]
    for (const tier of tiers) {
      applyToolbarTier(tier, false)
      if (!overflow()) break
    }
    viewMenuOpen = zoomInMenu && wasMenuOpen
    viewToggle.ariaExpanded = String(viewMenuOpen)
    zoomControls.hidden = zoomInMenu && !viewMenuOpen
    if (viewMenuOpen) positionViewMenu()
    else zoomControls.style.left = ''
    if (wasInZoom) {
      if (!zoomControls.hidden) {
        if (root.activeElement !== active && !active.disabled) active.focus({ preventScroll: true })
      } else if (!viewToggle.hidden && !viewToggle.disabled) {
        viewToggle.focus({ preventScroll: true })
      }
    } else if (wasOnViewToggle) {
      if (viewToggle.hidden) {
        const target = !zoom.disabled ? zoom : [...zoomControls.querySelectorAll('button')].find(b => !b.disabled)
        target?.focus({ preventScroll: true })
      } else if (root.activeElement !== viewToggle && !viewToggle.disabled) {
        viewToggle.focus({ preventScroll: true })
      }
    } else if (wasOnThumbs) {
      if (thumbsInMenu && zoomControls.hidden && !viewToggle.hidden && !viewToggle.disabled) {
        viewToggle.focus({ preventScroll: true })
      } else if (root.activeElement !== toggle && !toggle.disabled) {
        toggle.focus({ preventScroll: true })
      }
    } else if (active && nav.contains(active) && root.activeElement !== active && !active.hidden && !active.disabled) {
      active.focus({ preventScroll: true })
    }
  }

  function setFindOpen(open, { focus = false } = {}) {
    if (finding !== open) {
      const focusedInside = !open && find.contains(el.getRootNode().activeElement)
      finding = open
      nav.classList.toggle('pdf-finding', open)
      findToggle.ariaExpanded = String(open)
      query.hidden = matches.hidden = up.hidden = down.hidden = !open
      syncToolbar()
      if (focusedInside && !findToggle.disabled) findToggle.focus()
    }
    if (open && focus) {
      query.focus()
      query.select()
    }
  }

  function closeFind() {
    if (model.search_query) model.search_query = ''
    else query.value = ''
    setFindOpen(false)
  }
  const thumbnails = new Map()
  // Only the rows near the visible part of the rail exist, between two spacers.
  const shown = new Map()
  let shownRange
  const [before, after] = [document.createElement('div'), document.createElement('div')]

  function resetThumbnails() {
    lazy.disconnect()
    for (const task of thumbnails.values()) task.abort()
    thumbnails.clear()
    shown.clear()
    shownRange = null
    rail.replaceChildren()
  }

  function close() {
    drawing?.abort()
    overlay = updateOCR = null
    resetThumbnails()
    pages.replaceChildren()
    matchInfo = null
    renderMatches()
    setViewMenuOpen(false)
    for (const button of reader.querySelectorAll('nav button')) button.disabled = true
    if (!model.search_query) setFindOpen(false)
    const doc = current
    current = null
    if (!doc) return
    doc.controller.abort()
    doc.find?.setDocument(null)
    // A worker still loading its module cannot acknowledge a destroy request.
    const destroyed = doc.loading?.destroy().catch(console.error)
    function terminate() {
      doc.worker?.destroy()
      doc.port?.terminate()
      if (files && doc.workerURL) URL.revokeObjectURL(doc.workerURL)
    }
    if (doc.pdf) destroyed.then(terminate)
    else terminate()
  }

  function fail(doc) {
    if (doc !== current) return
    close()
    setStatus('Could not open PDF')
    pages.textContent = 'Check that the file is a valid PDF and the URL is on this site.'
  }

  async function thumbnail(button) {
    const doc = current
    const task = new AbortController()
    thumbnails.set(button, task)
    try {
      const page = await doc.pdf.getPage(Number(button.value))
      if (task.signal.aborted) return
      const rotation = (page.rotate + model.rotation) % 360
      const natural = page.getViewport({ scale: 1, rotation })
      const scale = Math.min(96 / natural.width, 120 / natural.height)
      const canvas = await renderCanvas(page, page.getViewport({ scale, rotation }), task.signal)
      canvas.style.width = `${natural.width * scale}px`
      if (!task.signal.aborted) button.prepend(canvas)
    } catch {
      if (!task.signal.aborted) fail(doc)
    }
  }

  const lazy = new IntersectionObserver(entries => {
    for (const { target, isIntersecting } of entries) {
      if (!rail.contains(target)) continue
      if (!isIntersecting) {
        thumbnails.get(target)?.abort()
        thumbnails.delete(target)
        target.querySelector('canvas')?.remove()
      } else if (!thumbnails.has(target)) thumbnail(target)
    }
  }, { root: rail })

  function showThumbnails() {
    resetThumbnails()
    if (rail.hidden || !visible || !current?.pdf) return
    rail.append(before, after)
    layoutThumbnails()
    selectThumbnail()
  }

  function layoutThumbnails() {
    if (!before.isConnected || !current?.pdf) return
    const count = current.pdf.numPages
    const top = rail.scrollTop - before.offsetTop
    const first = Math.min(count, Math.max(1, Math.floor(top / thumbnailRow) - 4))
    const last = Math.max(first, Math.min(count, Math.ceil((top + rail.clientHeight) / thumbnailRow) + 5))
    if (shownRange === `${first}-${last}`) return
    shownRange = `${first}-${last}`
    for (const [number, button] of shown) {
      if (number >= first && number <= last) continue
      lazy.unobserve(button)
      thumbnails.get(button)?.abort()
      thumbnails.delete(button)
      button.remove()
      shown.delete(number)
    }
    // Keep mounted buttons in place so a focused thumbnail keeps its focus.
    let firstKept = Infinity
    for (const number of shown.keys()) firstKept = Math.min(firstKept, number)
    const prepend = []
    const append = []
    for (let number = first; number <= last; number++) {
      if (shown.has(number)) continue
      const button = document.createElement('button')
      button.type = 'button'
      button.value = button.textContent = number
      button.ariaLabel = `Show page ${number}`
      if (number === model.page) button.ariaCurrent = 'page'
      button.onclick = () => model.page = number
      shown.set(number, button)
      lazy.observe(button)
      ;(number < firstKept ? prepend : append).push(button)
    }
    before.style.height = `${(first - 1) * thumbnailRow}px`
    after.style.height = `${(count - last) * thumbnailRow}px`
    if (prepend.length) before.after(...prepend)
    if (append.length) after.before(...append)
  }

  function selectThumbnail() {
    rail.querySelector('[aria-current]')?.removeAttribute('aria-current')
    if (!before.isConnected) return
    const top = before.offsetTop + (model.page - 1) * thumbnailRow
    if (top < rail.scrollTop || top + thumbnailRow > rail.scrollTop + rail.clientHeight) {
      rail.scrollTop = top - (rail.clientHeight - thumbnailRow) / 2
    }
    layoutThumbnails()
    const selected = shown.get(model.page)
    if (selected) selected.ariaCurrent = 'page'
  }

  async function draw() {
    drawing?.abort()
    overlay = updateOCR = null
    const doc = current
    if (!doc?.pdf) return
    const count = doc.pdf.numPages
    const number = Math.max(1, Math.min(model.page, count))
    if (number !== model.page) {
      model.page = number
      return
    }
    const active = el.getRootNode().activeElement
    previous.disabled = number === 1
    next.disabled = number === count
    minus.disabled = model.zoom <= 0.25
    plus.disabled = model.zoom >= 4
    if ((active === minus && minus.disabled) || (active === plus && plus.disabled)) {
      zoom.focus({ preventScroll: true })
    }
    const zoomText = `${Math.round(model.zoom * 100)}%`
    zoom.textContent = zoomText
    viewLabel.textContent = zoomText
    viewToggle.title = `Zoom and rotate (${zoomText})`
    probeZoom = zoomText
    pageInfo = { number, count }
    renderLabel(compactLabel)
    syncToolbar()
    selectThumbnail()
    pages.replaceChildren()
    if (doc.requested !== number || !width || !visible) doc.requested = null
    if (!width || !visible) return
    drawing = new AbortController()
    const { signal } = drawing
    try {
      const page = await doc.pdf.getPage(number)
      if (signal.aborted) return
      const rotation = (page.rotate + model.rotation) % 360
      const natural = page.getViewport({ scale: 1, rotation })
      const scale = Math.min(width * model.zoom / natural.width, 8192 / Math.max(natural.width, natural.height))
      const viewport = page.getViewport({ scale, rotation })
      const paper = document.createElement('div')
      paper.className = 'pdf-page'
      paper.style.setProperty('--total-scale-factor', scale * page.userUnit)
      paper.style.width = `${viewport.width}px`
      paper.style.height = `${viewport.height}px`
      const text = new TextLayerBuilder({ pdfPage: page, highlighter: highlighter(doc, number - 1, signal) })
      signal.addEventListener('abort', () => text.cancel(), { once: true })
      const [canvas, annotations] = await Promise.all([
        renderCanvas(page, viewport, signal), page.getAnnotations(), text.render({ viewport }),
      ])
      if (signal.aborted) return
      paper.append(canvas, text.div)
      addLinks(paper, annotations, viewport, doc, fail)
      pages.append(paper)
      pages.scrollTo(0, 0)
      doc.bus.dispatch('updatetextlayermatches', { pageIndex: number - 1 })
      doc.bus.dispatch('textlayerrendered', { pageNumber: number, source: { textLayer: text } })
      if (signal.aborted) return
      const { generation } = doc
      overlay = highlightLayer(model, reader, paper, viewport, number, generation, signal)
      if (text.div.textContent.trim()) return
      updateOCR = () => {
        text.div.querySelector('.pdf-ocr')?.remove()
        const layer = model.ocr_text_layers[number]
        if (layer?.generation !== generation) return false
        if (layer.words.length) ocrLayer(text.div, viewport, layer.words)
        return true
      }
      const supplied = updateOCR()
      if (!standalone && doc.requested !== number && !supplied) {
        doc.requested = number
        model.send_event('ocr_request', new CustomEvent('ocr_request', { detail: { page: number, generation } }))
      }
    } catch (error) {
      if (!signal.aborted) {
        console.error('PDF page rendering failed', error)
        fail(doc)
      }
    }
  }

  function search(again = false, findPrevious = false) {
    query.value = model.search_query
    if (query.value) setFindOpen(true)
    else if (!again) setFindOpen(false)
    const doc = current
    if (!doc?.find) return
    up.disabled = down.disabled = !query.value
    if (!query.value) {
      doc.bus.dispatch('findbarclose', {})
      matchInfo = null
      renderMatches()
      syncToolbar()
      return
    }
    doc.bus.dispatch('find', { query: query.value, type: again ? 'again' : '', findPrevious, highlightAll: true })
  }

  function navigation(doc) {
    const bus = doc.bus = new EventBus()
    const links = doc.links = new PDFLinkService({ eventBus: bus })
    links.setDocument(doc.pdf)
    links.setViewer({
      get currentPageNumber() { return model.page },
      set currentPageNumber(number) { if (doc === current) model.page = number },
      scrollPageIntoView({ pageNumber }) { this.currentPageNumber = pageNumber },
    })
    doc.find = new PDFFindController({ eventBus: bus, linkService: links })
    doc.find.onIsPageVisible = number => model.page === number
    doc.find.setDocument(doc.pdf)
    function update({ matchesCount: { current: index, total }, state }) {
      if (doc !== current || !model.search_query) return
      matchInfo = state === FindState.PENDING ? { pending: true } : { index, total }
      renderMatches()
      syncToolbar()
    }
    bus.on('updatefindmatchescount', update)
    bus.on('updatefindcontrolstate', update)
  }

  async function open() {
    close()
    const source = model.object
    setStatus(source == null ? 'No PDF' : 'Loading PDF…')
    needsOpen = source != null && !visible
    if (source == null || needsOpen) return
    const doc = current = { controller: new AbortController(), generation: model.document_generation }
    const { signal } = doc.controller
    try {
      const input = await readPDF(source, signal, () => fail(doc))
      if (signal.aborted) return
      const options = resources(doc, files)
      doc.port = new Worker(doc.workerURL, { type: files ? 'classic' : 'module' })
      doc.port.addEventListener('error', () => {
        doc.pdf = null
        fail(doc)
      }, { signal })
      doc.worker = new PDFWorker({ port: doc.port })
      doc.loading = getDocument({
        ...input, ...options, worker: doc.worker, disableWorkerRendering: true, useSystemFonts: false,
      })
      doc.pdf = await doc.loading.promise
      if (signal.aborted) return
      if (!doc.pdf.numPages) return fail(doc)
      for (const button of reader.querySelectorAll('nav button')) button.disabled = false
      navigation(doc)
      draw()
      showThumbnails()
      search()
    } catch {
      fail(doc)
    }
  }

  const observer = new ResizeObserver(([entry]) => {
    const available = Math.floor(entry.contentRect.width)
    if (width === available) return
    width = available
    draw()
  })
  observer.observe(pages)
  const navSize = new ResizeObserver(syncToolbar)
  navSize.observe(reader)
  const railSize = new ResizeObserver(layoutThumbnails)
  railSize.observe(rail)
  rail.onscroll = layoutThumbnails
  function closeMenuOnOutsidePointer(event) {
    if (viewMenuOpen && !event.composedPath().includes(viewControls)) setViewMenuOpen(false)
  }
  document.addEventListener('pointerdown', closeMenuOnOutsidePointer)
  reader.addEventListener('focusin', event => {
    if (viewMenuOpen && !viewControls.contains(event.target)) setViewMenuOpen(false)
  })
  let intersecting = false
  function updateVisibility() {
    if (visible === (intersecting && !document.hidden)) return
    visible = intersecting && !document.hidden
    if (visible && needsOpen) open()
    else {
      draw()
      showThumbnails()
    }
  }
  const visibility = new IntersectionObserver(([entry]) => {
    intersecting = entry.isIntersecting
    updateVisibility()
  })
  document.addEventListener('visibilitychange', updateVisibility)
  visibility.observe(reader)
  toggle.onclick = () => {
    rail.hidden = !rail.hidden
    toggle.ariaExpanded = String(!rail.hidden)
    if (thumbsInMenu && viewMenuOpen) setViewMenuOpen(false, { focus: true })
    showThumbnails()
  }
  viewToggle.onclick = event => setViewMenuOpen(!viewMenuOpen, { focus: event.detail === 0 })
  previous.onclick = () => { if (current?.pdf && model.page > 1) model.page-- }
  next.onclick = () => { if (current?.pdf && model.page < current.pdf.numPages) model.page++ }
  minus.onclick = () => model.zoom = Math.max(0.25, model.zoom - 0.25)
  plus.onclick = () => model.zoom = Math.min(4, model.zoom + 0.25)
  zoom.onclick = () => model.zoom = 1
  rotate.onclick = () => model.rotation = (model.rotation + 90) % 360
  findToggle.onclick = () => {
    if (finding) closeFind()
    else setFindOpen(true, { focus: true })
  }
  query.value = model.search_query
  if (query.value) setFindOpen(true)
  query.oninput = () => {
    model.search_query = query.value
    if (!query.value) setFindOpen(false)
  }
  up.onclick = () => search(true, true)
  down.onclick = () => search(true)
  reader.onkeydown = event => {
    const { key, ctrlKey, metaKey, altKey, shiftKey, target } = event
    if (altKey) return
    if (ctrlKey || metaKey) {
      if (shiftKey || key.toLowerCase() !== 'f' || findToggle.disabled) return
      setViewMenuOpen(false)
      setFindOpen(true, { focus: true })
    } else if (key === 'Escape' && viewMenuOpen) {
      setViewMenuOpen(false, { focus: true })
    } else if (key === 'Escape' && finding) {
      closeFind()
    } else if (target === query) {
      if (key !== 'Enter') return
      search(true, shiftKey)
    } else {
      if (shiftKey && key.startsWith('Arrow')) return
      const button = { ArrowRight: next, PageDown: next, ArrowLeft: previous, PageUp: previous,
        '+': plus, '=': plus, '-': minus, '0': zoom, r: rotate, R: rotate }[key]
      if (!button) return
      button.click()
    }
    event.preventDefault()
    event.stopPropagation()
  }
  model.on('frame', () => {
    reader.classList.toggle('pdf-frameless', !model.frame)
    syncToolbar()
  })
  model.on('ocr_text_layers', () => updateOCR?.())
  model.on('highlights', () => overlay?.paint())
  model.on('active_highlight', () => {
    // The matching regions may arrive later in the same update.
    const layer = overlay
    if (layer) requestAnimationFrame(() => { if (layer === overlay) layer.center() })
  })
  model.on('msg:custom', data => {
    if (data.scroll_to_highlight === model.active_highlight) overlay?.center()
  })
  model.on('object', open)
  model.on('page', draw)
  model.on('zoom', draw)
  model.on('rotation', () => { draw(); showThumbnails() })
  model.on('search_query', () => search())
  model.on('remove', () => {
    observer.disconnect()
    navSize.disconnect()
    probeSize.disconnect()
    railSize.disconnect()
    visibility.disconnect()
    themeObserver.disconnect()
    parent?.model_proxy.off('dark_theme', syncTheme)
    document.removeEventListener('visibilitychange', updateVisibility)
    document.removeEventListener('pointerdown', closeMenuOnOutsidePointer)
    close()
  })
}
