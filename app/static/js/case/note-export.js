import { postWithCsrf } from '/static/js/csrf.js'
import { loadMarked } from '/static/js/components/markdown-render.js'

async function renderMermaidForExport(markdown) {
    if (window.ENABLE_MERMAID_EXPORT === false || !markdown?.includes('mermaid')) return []
    const marked = await loadMarked()
    const sources = new Set()
    marked.walkTokens(marked.lexer(markdown), token => {
        if (token.type === 'code' && token.lang?.trim().split(/\s+/, 1)[0] === 'mermaid'
            && token.text.length <= 32768 && sources.size < 12) {
            sources.add(token.text.trim())
        }
    })
    if (!sources.size) return []

    const frame = document.createElement('iframe')
    frame.src = new URL('../../mermaid-export.html', import.meta.url)
    frame.setAttribute('sandbox', 'allow-scripts')
    frame.title = 'Mermaid export renderer'
    frame.style.cssText = 'position:fixed;left:-10000px;top:0;width:1200px;height:800px;border:0'
    const channel = new MessageChannel()
    return new Promise(resolve => {
        const finish = images => {
            clearTimeout(timeout)
            channel.port1.close()
            channel.port2.close()
            frame.remove()
            resolve(images)
        }
        const timeout = setTimeout(() => finish([]), 12000)
        channel.port1.onmessage = event => finish(Array.isArray(event.data) ? event.data : [])
        frame.addEventListener('load', () => {
            frame.contentWindow.postMessage([...sources], '*', [channel.port2])
        }, { once: true })
        document.body.append(frame)
    })
}

export async function postNoteExport(url, markdown, payload = {}) {
    const diagrams = await renderMermaidForExport(markdown).catch(() => [])
    if (diagrams.length) return postWithCsrf(url, { ...payload, mermaid_diagrams: Object.fromEntries(diagrams) })
    return postWithCsrf(url, Object.keys(payload).length ? payload : undefined)
}
