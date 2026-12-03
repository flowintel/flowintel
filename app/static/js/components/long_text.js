/**
 * long_text.js — keeps a long block (a note, a description…) at a readable height and says, discreetly,
 * how much is left to read.
 *
 *   <long_text :max="420"><smart_render :code="note" language="markdown"></smart_render></long_text>
 *
 * Short content: shown as is, nothing added. Long content: the block scrolls inside itself, a soft fade
 * sits at the bottom and a small pill in the corner says "~40 lines left · 62%" (it updates while you
 * scroll, a click moves down one screen). The expand button shows everything; it collapses back.
 * The pill and the fade go away once the end is reached. Height changes of the content (mermaid,
 * images loading) are followed with a ResizeObserver.
 *
 * Props: max (px, default 420), line (px of a text line used for the estimate, default 22).
 * Styles: static/css/components/long_text.css
 */
export default {
    name: 'long_text',
    props: {
        max: { type: Number, default: 420 },
        line: { type: Number, default: 22 },
    },
    data() {
        return { overflow: false, expanded: false, left_px: 0, total_px: 0 }
    },
    computed: {
        at_end() { return this.left_px <= 4 },
        lines_left() { return Math.max(1, Math.round(this.left_px / this.line)) },
        percent_left() { return this.total_px ? Math.round(this.left_px / this.total_px * 100) : 0 },
        label() { return `~${this.lines_left} line${this.lines_left > 1 ? 's' : ''} left · ${this.percent_left}%` },
    },
    mounted() {
        this.ro = new ResizeObserver(() => this.measure())
        this.ro.observe(this.$refs.inner)
        this.measure()
    },
    unmounted() { this.ro?.disconnect() },
    methods: {
        measure() {
            const box = this.$refs.box, inner = this.$refs.inner
            if (!box || !inner) return
            const h = inner.scrollHeight
            this.overflow = h > this.max + 40           // a few lines over the limit are not worth a scroll
            this.total_px = h
            this.on_scroll()
        },
        on_scroll() {
            const box = this.$refs.box
            if (!box) return
            this.left_px = this.expanded || !this.overflow ? 0 : Math.max(0, box.scrollHeight - box.scrollTop - box.clientHeight)
        },
        page_down() {
            const box = this.$refs.box
            box?.scrollBy({ top: box.clientHeight * 0.8, behavior: 'smooth' })
        },
        toggle() {
            this.expanded = !this.expanded
            this.$nextTick(() => {
                this.on_scroll()
                if (!this.expanded) { this.$refs.box.scrollTop = 0; this.$el.scrollIntoView({ block: 'nearest', behavior: 'smooth' }) }
            })
        },
    },
    template: `
    <div :class="['lt', { 'lt--long': overflow, 'lt--open': expanded, 'lt--end': at_end }]">
        <div ref="box" class="lt-box" :style="overflow && !expanded ? { maxHeight: max + 'px' } : null" @scroll.passive="on_scroll">
            <div ref="inner"><slot></slot></div>
        </div>
        <template v-if="overflow">
            <div v-if="!expanded && !at_end" class="lt-fade" aria-hidden="true"></div>
            <div class="lt-tools">
                <button v-if="!expanded && !at_end" type="button" class="lt-left" @click="page_down" :title="'Scroll down (' + label + ')'">
                    <i class="fa-solid fa-arrow-down"></i>{{ label }}
                </button>
                <button type="button" class="lt-toggle" @click="toggle" :title="expanded ? 'Show less' : 'Show everything'">
                    <i :class="expanded ? 'fa-solid fa-down-left-and-up-right-to-center' : 'fa-solid fa-up-right-and-down-left-from-center'"></i>
                </button>
            </div>
        </template>
    </div>`
}
