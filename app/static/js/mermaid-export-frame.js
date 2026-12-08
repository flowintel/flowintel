// This script runs in the export iframe with an opaque origin.
async function rasterizeDiagram(source, index) {
    const { svg } = await window.mermaid.render('export-diagram-' + index, source)
    const sanitized = window.DOMPurify.sanitize(svg, {
        USE_PROFILES: { svg: true, svgFilters: true },
        FORBID_TAGS: ['foreignObject', 'image', 'a', 'script'],
    })
    const svgDocument = new DOMParser().parseFromString(sanitized, 'image/svg+xml')
    const root = svgDocument.documentElement
    const bounds = root.viewBox?.baseVal
    if (!bounds || !bounds.width || !bounds.height) return null
    const scale = Math.min(2, 2000 / Math.max(bounds.width, bounds.height))
    const width = Math.max(1, Math.ceil(bounds.width * scale))
    const height = Math.max(1, Math.ceil(bounds.height * scale))
    root.removeAttribute('style')
    root.setAttribute('width', width)
    root.setAttribute('height', height)

    const image = new Image()
    image.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(new XMLSerializer().serializeToString(root))
    await image.decode()
    const canvas = document.createElement('canvas')
    canvas.width = width
    canvas.height = height
    const context = canvas.getContext('2d')
    context.fillStyle = '#fff'
    context.fillRect(0, 0, width, height)
    context.drawImage(image, 0, 0, width, height)
    return canvas.toDataURL('image/png')
}

async function renderDiagrams(sources) {
    window.mermaid.initialize({
        startOnLoad: false,
        securityLevel: 'strict',
        theme: 'default',
        htmlLabels: false,
        flowchart: { htmlLabels: false },
        secure: ['secure', 'securityLevel', 'startOnLoad', 'maxTextSize', 'maxEdges', 'htmlLabels', 'flowchart'],
        maxTextSize: 32768,
        maxEdges: 500,
    })
    const rendered = []
    let remaining = 4 * 1024 * 1024
    for (const [index, source] of sources.entries()) {
        if (typeof source !== 'string' || source.length > 32768) continue
        try {
            const data = await rasterizeDiagram(source, index)
            if (data && data.length <= remaining) {
                remaining -= data.length
                rendered.push([source, data])
            }
        } catch {
            // A diagram that cannot be rasterized remains source in the document.
        }
    }
    return rendered
}

window.addEventListener('message', async event => {
    if (event.source !== window.parent || event.origin !== new URL(location.href).origin) return
    const port = event.ports[0]
    if (!port) return
    try {
        const sources = Array.isArray(event.data) ? event.data.slice(0, 12) : []
        port.postMessage(await renderDiagrams(sources))
    } catch {
        port.postMessage([])
    } finally {
        port.close()
    }
})
