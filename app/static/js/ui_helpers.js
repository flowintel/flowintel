// Small UI helpers shared by every page.
(function () {
    const reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches
    const modalOpen = () => !!document.querySelector('.modal.show')

    function toast(text) {
        const t = document.createElement('div')
        t.textContent = text
        t.style.cssText = 'position:fixed;left:50%;bottom:32px;transform:translateX(-50%);z-index:2000;' +
            'background:var(--fi-accent,#1f3763);color:#fff;padding:10px 18px;border-radius:12px;' +
            'box-shadow:0 4px 16px rgba(0,0,0,.25);font-weight:500;max-width:90vw;text-align:center'
        document.body.appendChild(t)
        setTimeout(() => t.remove(), 4500)
    }

    // Confetti burst from a point
    function burst(x, y) {
        if (reduce) return
        const c = document.createElement('canvas')
        c.width = innerWidth; c.height = innerHeight
        c.style.cssText = 'position:fixed;inset:0;pointer-events:none;z-index:1999'
        document.body.appendChild(c)
        const g = c.getContext('2d'), cols = ['#1f3763', '#8fa8d8', '#198754', '#ffc107', '#dc3545', '#0dcaf0']
        const ps = Array.from({ length: 160 }, () => {
            const a = Math.random() * Math.PI * 2, v = 4 + Math.random() * 9
            return { x, y, vx: Math.cos(a) * v, vy: Math.sin(a) * v - 4, r: 3 + Math.random() * 4,
                     c: cols[Math.random() * cols.length | 0], s: Math.random() * 6 }
        })
        let n = 0
        ;(function step() {
            g.clearRect(0, 0, c.width, c.height)
            for (const p of ps) {
                p.vy += .25; p.vx *= .99; p.x += p.vx; p.y += p.vy; p.s += .2
                g.fillStyle = p.c; g.save(); g.translate(p.x, p.y); g.rotate(p.s)
                g.fillRect(-p.r, -p.r / 2, p.r * 2, p.r); g.restore()
            }
            if (++n < 180) requestAnimationFrame(step); else c.remove()
        })()
    }

    // Sidebar logo: several quick clicks
    const msgs = [
        'Are you crazy? You want to crash Flowintel? 🤯',
        'Stop clicking, the analysts are trying to work! 🕵️',
        'Incident #0 opened: someone is abusing the logo. 🚨',
        'Achievement unlocked: logo masher 🏆',
    ]
    const brand = document.getElementById('home_link')
    if (brand) {
        let count = 0, timer = null
        brand.addEventListener('click', e => {
            if (e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return
            e.preventDefault()
            count++
            clearTimeout(timer)
            if (count >= 7) {
                count = 0
                const r = brand.getBoundingClientRect()
                burst(r.left + r.width / 2, r.top + r.height / 2)
                toast(msgs[Math.random() * msgs.length | 0])
                return
            }
            timer = setTimeout(() => { if (count === 1) location.href = brand.href; count = 0 }, 350)
        })
    }

    // Home page only: ↑↑↓↓←→←→ B A
    if (location.pathname === '/') {
        const seq = ['ArrowUp', 'ArrowUp', 'ArrowDown', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'ArrowLeft', 'ArrowRight', 'b', 'a']
        let i = 0, stop = null
        document.addEventListener('keydown', e => {
            if (stop && e.key === 'Escape') { stop(); return }
            const el = e.target
            if (el && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName))) return
            const k = e.key.length === 1 ? e.key.toLowerCase() : e.key
            i = k === seq[i] ? i + 1 : (k === seq[0] ? 1 : 0)
            if (i === seq.length) { i = 0; if (!stop && !modalOpen()) stop = rain() }
        })
        function rain() {
            const c = document.createElement('canvas')
            c.style.cssText = 'position:fixed;inset:0;pointer-events:none;z-index:1998;opacity:.85;mix-blend-mode:screen;background:rgba(0,0,0,.55)'
            document.body.appendChild(c)
            const g = c.getContext('2d'), fs = 16, ch = 'アカサタナハマヤラワ0123456789FLOWINTEL<>{}#$'
            const fit = () => { c.width = innerWidth; c.height = innerHeight }
            fit(); addEventListener('resize', fit)
            const drops = Array(Math.ceil(innerWidth / fs)).fill(0).map(() => Math.random() * -50)
            let raf, alive = true
            ;(function draw() {
                g.fillStyle = 'rgba(0,0,0,.08)'; g.fillRect(0, 0, c.width, c.height)
                g.fillStyle = '#3cff6b'; g.font = fs + 'px monospace'
                drops.forEach((y, x) => {
                    g.fillText(ch[Math.random() * ch.length | 0], x * fs, y * fs)
                    drops[x] = y * fs > c.height && Math.random() > .975 ? 0 : y + (reduce ? 0 : 1)
                })
                if (alive) raf = setTimeout(() => requestAnimationFrame(draw), 45)
            })()
            toast('Wake up, analyst… the Matrix has you. (Esc to exit)')
            const end = () => { alive = false; clearTimeout(raf); c.remove(); removeEventListener('resize', fit); stop = null }
            setTimeout(() => stop && end(), 20000)
            return end
        }
    }

    // Case page: pedal on the creation date (its icon, then its value, three times in a row)
    ;(function () {
        let steps = 0, idle = null, busy = false
        document.addEventListener('click', e => {
            if (busy || reduce || !e.target.closest) return
            const el = e.target.closest('.case-meta-item[title^="Created"]')
            const side = !el ? null : e.target.closest('i') ? 0 : e.target.closest('.meta-value') ? 1 : null
            if (side === null) { steps = 0; return }
            steps = side === steps % 2 ? steps + 1 : (side === 0 ? 1 : 0)
            clearTimeout(idle); idle = setTimeout(() => steps = 0, 3000)
            if (steps >= 6) { steps = 0; busy = true; ride(() => busy = false) }
        })
        function ride(done) {
            // Rides along the row of the creation date: over the case card, under the navbar and menus
            const row = document.querySelector('.case-meta-grid') || document.querySelector('.case-meta-item[title^="Created"]')
            const b = document.createElement('div')
            b.textContent = '🚲'
            b.title = 'Dring dring'
            b.style.cssText = 'position:fixed;left:0;top:0;z-index:999;font-size:26px;line-height:1;pointer-events:none;' +
                'filter:drop-shadow(0 2px 2px rgba(0,0,0,.2))'
            const bell = document.createElement('span')
            bell.textContent = 'dring dring'
            bell.style.cssText = 'position:absolute;bottom:30px;left:0;font-size:11px;white-space:nowrap;padding:1px 6px;' +
                'border-radius:8px;background:var(--bs-body-bg);color:var(--bs-secondary-color);border:1px solid var(--bs-border-color);opacity:0;transition:opacity .3s'
            b.appendChild(bell)
            document.body.appendChild(b)
            const t0 = performance.now(), dur = 7000
            ;(function frame(now) {
                const p = Math.min(1, (now - t0) / dur), r = row.getBoundingClientRect()
                const x = innerWidth - p * (innerWidth + 60), bob = Math.floor((now - t0) / 180) % 2 ? -2 : 0
                b.style.transform = `translate(${x}px, ${r.top + r.height / 2 - 18 + bob}px)`
                bell.style.opacity = p > .2 && p < .45 ? 1 : 0
                if (p < 1 && b.isConnected) requestAnimationFrame(frame)
            })(t0)
            setTimeout(() => { b.remove(); done() }, dur)
        }
    })()

    // For the curious ones with the developer tools open (not-found page only)
    if (document.getElementById('nf-zero')) setTimeout(() => console.log(
        '%c  __ _               _       _       _ \n / _| | _____      _(_)_ __ | |_ ___| |\n| |_| |/ _ \\ \\ /\\ / / | \'_ \\| __/ _ \\ |\n|  _| | (_) \\ V  V /| | | | | ||  __/ |\n|_| |_|\\___/ \\_/\\_/ |_|_| |_|\\__\\___|_|\n' +
        '%c\nYou dug this far? You clearly belong in incident response. 🕵️\nFound a bug? Report it: https://github.com/flowintel/flowintel/issues 🐞\n',
        'color:#8fa8d8;font-family:monospace;font-weight:bold', 'color:inherit;font-size:12px'), 1500)
})()
