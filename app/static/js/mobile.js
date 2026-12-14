// mobile.js — phone helpers, loaded on every page by base.html.
// A row that scrolls sideways (tabs, filters, view switches…) shows "+N" at its right end when
// N items are hidden past the edge; a tap scrolls the row to show them.
(function () {
    const ROWS = '.ct-tabs, .nav-tabs, .ctx-seg, .cl-view, .gs-kinds'
    const phone = window.matchMedia('(max-width: 576px)')

    function hidden_count(row) {
        const edge = row.getBoundingClientRect().right - 4
        return [...row.children].filter(el => el.offsetParent !== null && !el.classList.contains('fi-more')
            && el.getBoundingClientRect().right > edge).length
    }

    function update(row) {
        let more = row.parentElement && row.parentElement.querySelector(':scope > .fi-more[data-for="' + row.dataset.fiMore + '"]')
        const n = phone.matches ? hidden_count(row) : 0
        if (!n) { if (more) more.hidden = true; return }
        if (!more) {
            more = document.createElement('button')
            more.type = 'button'
            more.className = 'fi-more'
            more.dataset.for = row.dataset.fiMore
            more.addEventListener('click', () => row.scrollBy({ left: row.clientWidth * 0.8, behavior: 'smooth' }))
            if (getComputedStyle(row.parentElement).position === 'static') row.parentElement.style.position = 'relative'
            row.after(more)
        }
        more.hidden = false
        more.textContent = '+' + n
        more.title = 'Show ' + n + ' more'
        // sits at the right end of the row
        const r = row.getBoundingClientRect(), p = row.parentElement.getBoundingClientRect()
        more.style.top = (r.top - p.top + r.height / 2) + 'px'
        more.style.left = (r.right - p.left) + 'px'
    }

    let next_id = 0
    const watched = new WeakSet()
    const ro = new ResizeObserver(entries => entries.forEach(e => update(e.target)))
    function scan() {
        document.querySelectorAll(ROWS).forEach(row => {
            if (watched.has(row)) return update(row)
            watched.add(row)
            row.dataset.fiMore = ++next_id
            row.addEventListener('scroll', () => update(row), { passive: true })
            ro.observe(row)
            update(row)
        })
    }
    // the pages are Vue apps: rows appear after the first render and change later
    let pending = null
    new MutationObserver(() => { clearTimeout(pending); pending = setTimeout(scan, 150) })
        .observe(document.documentElement, { childList: true, subtree: true })
    phone.addEventListener('change', scan)
    document.addEventListener('DOMContentLoaded', scan)
})()
