/**
 * tag-fit.js — v-tag-fit directive: a row of tag chips kept on ONE line, showing as many
 * chips as fit, then a "+N" button for the rest (as MISP's events index, events-index-cards.js).
 * Clicking "+N" lets the row wrap and show everything, "−" folds it back.
 *
 * Usage (on the element that directly holds the chips):
 *   <div class="tg-fit" v-tag-fit>
 *       <tag_badge ...></tag_badge> ...
 *   </div>
 *   app.directive('tag-fit', tag_fit)   or   directives: { 'tag-fit': tag_fit }
 *
 * The button is added by the directive itself; it stops the click so a row inside a link
 * (case cards) does not navigate.
 *
 * Popover mode (tables, where unfolding in the cell breaks the row):
 *   <div class="tg-fit" v-tag-fit="{ popover: true, title: 'Tags' }"> … </div>
 * "+N" then opens a small floating panel listing every chip (a copy of the row), closed by a click
 * outside, Escape, a scroll or a resize. Styles: .tg-pop in tag-chips.css.
 */

const MORE_CLASS = 'tg-more'

function chipsOf(el) {
    return [...el.children].filter(c => !c.classList.contains(MORE_CLASS))
}

function moreButton(el) {
    let btn = el.querySelector(':scope > .' + MORE_CLASS)
    if (!btn) {
        btn = document.createElement('button')
        btn.type = 'button'
        btn.className = MORE_CLASS
        btn.hidden = true
        btn.addEventListener('click', (e) => {
            e.preventDefault()
            e.stopPropagation()
            if (el._tgFitOpts?.popover) { toggle_popover(el, btn); return }
            el.classList.toggle('is-open')
            fit(el)
        })
        el.append(btn)
    }
    return btn
}

// ---- popover mode ----
let open_pop = null
function close_popover() {
    if (!open_pop) return
    open_pop.pop.remove()
    open_pop.btn.setAttribute('aria-expanded', 'false')
    document.removeEventListener('mousedown', on_outside, true)
    document.removeEventListener('keydown', on_key, true)
    window.removeEventListener('scroll', close_popover, true)
    window.removeEventListener('resize', close_popover)
    open_pop = null
}
function on_outside(e) { if (open_pop && !open_pop.pop.contains(e.target) && e.target !== open_pop.btn) close_popover() }
function on_key(e) { if (e.key === 'Escape') { e.stopPropagation(); close_popover() } }
function toggle_popover(el, btn) {
    if (open_pop && open_pop.btn === btn) { close_popover(); return }
    close_popover()
    const pop = document.createElement('div')
    pop.className = 'tg-pop'
    pop.setAttribute('role', 'dialog')
    const chips = chipsOf(el)
    const head = document.createElement('div')
    head.className = 'tg-pop-head'
    head.textContent = (el._tgFitOpts.title || 'All') + ' · ' + chips.length
    const body = document.createElement('div')
    body.className = 'tg-pop-body ' + (el.className || '').replace(/\btg-fit\b|\bis-open\b/g, '')
    chips.forEach(c => { const k = c.cloneNode(true); k.style.display = ''; body.append(k) })
    pop.append(head, body)
    pop.addEventListener('click', (e) => e.stopPropagation())   // a click inside must not open the row
    document.body.append(pop)
    // under the button, kept inside the window
    const r = btn.getBoundingClientRect()
    const w = pop.offsetWidth, h = pop.offsetHeight
    let left = Math.min(Math.max(8, r.right - w), window.innerWidth - w - 8)
    let top = r.bottom + 6
    if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 6)
    pop.style.left = left + 'px'
    pop.style.top = top + 'px'
    btn.setAttribute('aria-expanded', 'true')
    open_pop = { pop, btn }
    document.addEventListener('mousedown', on_outside, true)
    document.addEventListener('keydown', on_key, true)
    window.addEventListener('scroll', close_popover, true)
    window.addEventListener('resize', close_popover)
}

function fit(el) {
    const btn = moreButton(el)
    const chips = chipsOf(el)
    chips.forEach(c => { c.style.display = '' })
    // keep the button last, after chips Vue may have appended
    if (el.lastElementChild !== btn) el.append(btn)

    if (el.classList.contains('is-open')) {
        btn.hidden = false
        btn.textContent = '−'
        btn.title = 'Show less'
        btn.setAttribute('aria-expanded', 'true')
        return
    }
    btn.setAttribute('aria-expanded', 'false')
    btn.hidden = true
    if (!chips.length) return

    const right = el.getBoundingClientRect().right
    const overflows = (c) => c.getBoundingClientRect().right > right + 0.5
    if (!chips.some(overflows)) return

    // show the button, then hide chips from the end until the row (with the button) fits
    btn.hidden = false
    let hidden = 0
    for (let i = chips.length - 1; i >= 0; i--) {
        btn.textContent = '+' + (hidden + 1)
        if (!chips.slice(0, i + 1).some(overflows) && btn.getBoundingClientRect().right <= right + 0.5) break
        chips[i].style.display = 'none'
        hidden++
    }
    btn.textContent = '+' + hidden
    btn.title = hidden + ' more'
    if (!hidden) btn.hidden = true
}

export default {
    mounted(el, binding) {
        el._tgFitOpts = binding.value || {}
        el.classList.add('tg-fit')
        const run = () => requestAnimationFrame(() => fit(el))
        el._tgFitObserver = new ResizeObserver(run)
        el._tgFitObserver.observe(el)
        // chips added / removed by Vue
        el._tgFitMutation = new MutationObserver((records) => {
            if (records.some(r => [...r.addedNodes, ...r.removedNodes].some(n => !(n.classList && n.classList.contains(MORE_CLASS))))) run()
        })
        el._tgFitMutation.observe(el, { childList: true })
        run()
    },
    updated(el, binding) {
        el._tgFitOpts = binding.value || {}
        requestAnimationFrame(() => fit(el))
    },
    unmounted(el) {
        if (open_pop && el.contains(open_pop.btn)) close_popover()
        el._tgFitObserver?.disconnect()
        el._tgFitMutation?.disconnect()
    },
}
