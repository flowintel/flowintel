const DRAFT_RENEW_INTERVAL = 5 * 60 * 1000

function sendDraftImages(uploadUrl, action, tokens, keepalive = false) {
    return fetch(`${uploadUrl}/${action}`, {
        method: 'POST',
        mode: 'same-origin',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': document.getElementById('csrf_token').value,
        },
        body: JSON.stringify({ draft_image_tokens: tokens }),
        keepalive,
    })
}

export async function discardNoteImages(uploadUrl, tokens, { keepalive = false } = {}) {
    if (!tokens.length) return []

    const response = await sendDraftImages(uploadUrl, 'discard', tokens, keepalive)
    if (!response.ok) throw new Error('Could not discard draft note images')
    return (await response.json()).deleted_file_ids
}

export function keepNoteImageDraftsAlive(getUploadUrl, getTokens) {
    let renewing = false
    async function renew() {
        const tokens = getTokens()
        if (renewing || !tokens.length) return
        renewing = true
        try {
            await sendDraftImages(getUploadUrl(), 'renew', tokens)
        } catch {
            // Retry on the next tick or when the browser reconnects.
        } finally {
            renewing = false
        }
    }

    function renew_when_visible() {
        if (document.visibilityState === 'visible') renew()
    }

    const timer = setInterval(renew, DRAFT_RENEW_INTERVAL)
    document.addEventListener('visibilitychange', renew_when_visible)
    window.addEventListener('pageshow', renew)
    window.addEventListener('online', renew)
    return () => {
        clearInterval(timer)
        document.removeEventListener('visibilitychange', renew_when_visible)
        window.removeEventListener('pageshow', renew)
        window.removeEventListener('online', renew)
    }
}
