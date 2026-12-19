// The web layer reads globalThis.pdfjsLib when its module is evaluated.
import { AnnotationMode, getDocument, PDFWorker, version } from 'pdfjs-dist/build/pdf.mjs'
import { TextLayerBuilder } from 'pdfjs-dist/web/pdf_viewer.mjs'

const assets = new URL(`../../_resources/pdfjs/dist/${version}/`, import.meta.url)

async function readPDF(source, signal) {
  // PDF.js transfers the buffer to its worker. Keep the model's copy intact.
  if (source instanceof Uint8Array) return source.slice()
  if (typeof source !== 'string') return new Uint8Array(source.slice(0))
  const url = new URL(source, location.href)
  if (!['http:', 'https:'].includes(url.protocol) || url.origin !== location.origin) {
    throw new Error('Expected a same-origin URL')
  }
  const response = await fetch(url, { signal, mode: 'same-origin', redirect: 'error' })
  if (!response.ok) throw new Error(`HTTP ${response.status}`)
  return new Uint8Array(await response.arrayBuffer())
}

export function render({ model, el }) {
  el.innerHTML = `
    <section class="pdf-reader" aria-label="PDF viewer">
      <nav aria-label="PDF pages">
        <button type="button" aria-label="Previous page" disabled>‹</button>
        <output></output>
        <button type="button" aria-label="Next page" disabled>›</button>
      </nav>
      <div class="pdf-pages"></div>
    </section>`
  const [previous, next] = el.querySelectorAll('button')
  const label = el.querySelector('output')
  const pages = el.querySelector('.pdf-pages')
  let current, drawing, width

  function close() {
    drawing?.abort()
    const doc = current
    current = null
    if (!doc) return
    doc.controller.abort()
    // A worker still loading its module cannot acknowledge a destroy request.
    const destroyed = doc.loading?.destroy().catch(console.error)
    function terminate() {
      doc.worker?.destroy()
      doc.port?.terminate()
    }
    if (doc.pdf) destroyed.then(terminate)
    else terminate()
  }

  function fail(doc) {
    if (doc !== current) return
    close()
    previous.disabled = next.disabled = true
    label.textContent = 'Could not open PDF'
    pages.textContent = 'Check that the file is a valid PDF and the URL is on this site.'
  }

  async function draw() {
    const doc = current
    if (!doc?.pdf) return
    const count = doc.pdf.numPages
    if (count < 1) return fail(doc)
    const number = Math.max(1, Math.min(model.page, count))
    if (number !== model.page) {
      model.page = number
      return
    }
    previous.disabled = number === 1
    next.disabled = number === count
    label.textContent = `Page ${number} of ${count}`
    drawing?.abort()
    drawing = new AbortController()
    const { signal } = drawing
    pages.replaceChildren()
    pages.scrollTop = 0
    if (!width) return
    try {
      const page = await doc.pdf.getPage(number)
      if (signal.aborted) return
      const natural = page.getViewport({ scale: 1 })
      const scale = Math.min(width / natural.width, 2, 8192 / natural.height)
      const viewport = page.getViewport({ scale })
      const paper = document.createElement('div')
      paper.className = 'pdf-page'
      paper.style.setProperty('--total-scale-factor', scale * page.userUnit)
      paper.style.width = `${viewport.width}px`
      paper.style.height = `${viewport.height}px`
      const canvas = document.createElement('canvas')
      const ratio = Math.min(devicePixelRatio, 2, Math.sqrt(16e6 / (viewport.width * viewport.height)))
      canvas.width = Math.ceil(viewport.width * ratio)
      canvas.height = Math.ceil(viewport.height * ratio)
      const task = page.render({
        canvas, viewport, transform: [ratio, 0, 0, ratio, 0, 0],
        annotationMode: AnnotationMode.DISABLE,
      })
      const text = new TextLayerBuilder({ pdfPage: page })
      signal.addEventListener('abort', () => {
        task.cancel()
        text.cancel()
        page.cleanup()
      }, { once: true })
      await Promise.all([task.promise, text.render({ viewport })])
      if (signal.aborted) return
      paper.append(canvas, text.div)
      pages.append(paper)
    } catch (error) {
      if (!signal.aborted) {
        console.error('PDF page rendering failed', error)
        fail(doc)
      }
    }
  }

  async function open() {
    close()
    previous.disabled = next.disabled = true
    pages.replaceChildren()
    const source = model.object
    label.textContent = source == null ? 'No PDF' : 'Loading PDF…'
    if (source == null) return
    const doc = current = { controller: new AbortController() }
    const { signal } = doc.controller
    try {
      const data = await readPDF(source, signal)
      if (signal.aborted) return
      doc.port = new Worker(new URL('pdf.worker.js', assets), { type: 'module' })
      doc.port.addEventListener('error', () => {
        doc.pdf = null
        fail(doc)
      }, { signal })
      doc.worker = new PDFWorker({ port: doc.port })
      doc.loading = getDocument({
        data, worker: doc.worker, disableWorkerRendering: true, useSystemFonts: false,
        cMapUrl: `${assets}cmaps/`, standardFontDataUrl: `${assets}standard_fonts/`,
        wasmUrl: `${assets}wasm/`, iccUrl: `${assets}iccs/`,
      })
      doc.pdf = await doc.loading.promise
      if (!signal.aborted) draw()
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
  previous.onclick = () => {
    if (current?.pdf && model.page > 1) model.page--
  }
  next.onclick = () => {
    if (current?.pdf && model.page < current.pdf.numPages) model.page++
  }
  model.on('object', open)
  model.on('page', draw)
  model.on('remove', () => {
    observer.disconnect()
    previous.onclick = next.onclick = null
    close()
  })
  open()
}
