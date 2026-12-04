import { display_toast } from '/static/js/toaster.js'
import { postWithCsrf } from '/static/js/csrf.js'

export function isNoteRasterFile(file) {
    return /\.(png|jpe?g|gif|webp)$/i.test(file.name)
        || /^image\/(png|jpeg|gif|webp)$/i.test(file.file_type)
}

function localImagePath(image) {
    try {
        const url = new URL(image.currentSrc || image.src, window.location.href)
        return url.origin === window.location.origin ? url.pathname : ''
    } catch {
        return ''
    }
}

async function imageSourceFingerprint(image) {
    if (!window.crypto?.subtle) return ''
    let source = image.getAttribute('src')
    try { source = decodeURIComponent(source) } catch {}
    const digest = await window.crypto.subtle.digest('SHA-256', new TextEncoder().encode(source))
    return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('')
}

async function copyImagePixels(image) {
    await image.decode()
    const { naturalWidth, naturalHeight } = image
    if (!naturalWidth || !naturalHeight || naturalWidth * naturalHeight > 25_000_000) {
        throw new Error('Image exceeds the pixel limit.')
    }
    const canvas = document.createElement('canvas')
    canvas.width = naturalWidth
    canvas.height = naturalHeight
    try {
        canvas.getContext('2d').drawImage(image, 0, 0)
        const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'))
        if (!blob) throw new Error('Could not copy the image.')
        return blob
    } catch (error) {
        if (error.name === 'SecurityError') {
            throw new Error('This image host blocks copying. Save the original image locally, then upload it from Files.')
        }
        throw error
    } finally {
        canvas.width = 0
        canvas.height = 0
    }
}

const attachmentRenders = new WeakMap()

export async function offerNoteImageAttachments(container, endpoint, onAttached) {
    if (!container) return
    const render = Symbol()
    attachmentRenders.set(container, render)
    container.querySelectorAll('button.note-image-attachment-action').forEach(button => button.remove())
    if (!endpoint) return
    const images = [...container.querySelectorAll('img[src]')].filter(image => !image.closest('.mermaid, svg'))
    const managedId = image => localImagePath(image).match(/\/case\/note_images\/([\da-f-]{36})$/i)?.[1]?.toLowerCase()
    let listable = []
    if (images.some(managedId)) {
        try {
            const response = await fetch(endpoint + '/unlisted', { mode: 'same-origin', cache: 'no-store' })
            if (response.ok) listable = (await response.json()).image_ids
        } catch { /* Leave the note readable when the attachment status is unavailable. */ }
    }
    if (attachmentRenders.get(container) !== render || !container.isConnected) return
    for (const image of images) {
        if (!container.contains(image)) continue
        const imageId = managedId(image)
        if (imageId && !listable.includes(imageId)) continue
        if (/\/case\/(?:[^/]+\/download_case_file|task\/[^/]+\/download_file)\/\d+$/.test(localImagePath(image))) continue
        const button = document.createElement('button')
        button.type = 'button'
        button.className = 'btn btn-sm btn-outline-secondary ms-2 note-image-attachment-action'
        button.textContent = imageId ? 'Add image to Files' : 'Create file from image'
        button.addEventListener('click', async () => {
            button.disabled = true
            try {
                let response
                if (imageId) {
                    response = await postWithCsrf(endpoint + '/list/' + imageId)
                } else {
                    // Copy already-rendered pixels under the browser's origin rules.
                    const blob = await copyImagePixels(image)
                    const body = new FormData()
                    body.append('image', blob, (image.alt.trim().slice(0, 45) || 'note-image') + '.png')
                    const fingerprint = await imageSourceFingerprint(image)
                    if (fingerprint) body.append('source_fingerprint', fingerprint)
                    response = await fetch(endpoint + '/attachment', {
                        method: 'POST',
                        mode: 'same-origin',
                        headers: { 'X-CSRFToken': document.getElementById('csrf_token').value },
                        body,
                    })
                }
                if (response.ok) {
                    onAttached((await response.clone().json()).file)
                    button.textContent = 'Added to Files'
                } else {
                    button.disabled = false
                }
                await display_toast(response)
            } catch (error) {
                button.disabled = false
                await display_toast({ message: error.message, toast_class: 'warning-subtle' })
            }
        })
        const anchor = image.closest('a') || image
        anchor.after(button)
    }
}
