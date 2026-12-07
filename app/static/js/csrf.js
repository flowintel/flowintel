export function postWithCsrf(url, payload) {
    const headers = { 'X-CSRFToken': document.getElementById('csrf_token').value }
    if (payload !== undefined) headers['Content-Type'] = 'application/json'
    return fetch(url, {
        method: 'POST',
        mode: 'same-origin',
        headers,
        body: payload === undefined ? undefined : JSON.stringify(payload),
    })
}
