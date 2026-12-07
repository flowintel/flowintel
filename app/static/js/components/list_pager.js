/**
 * list_pager.js — client-side pagination of a list already in memory (task notes, files,
 * external references, MISP links…), in the case index look: "N per page" on the left,
 * the shared <app-pagination> in the middle, "11–20 of 57" on the right.
 *
 *   import list_pager, { use_pager } from '/static/js/components/list_pager.js'
 *   const files_pager = use_pager(() => props.task.files, 10)      // in setup(), return it
 *
 *   <template v-for="(file, i) in task.files" :key="file.id">
 *       <tr v-if="files_pager.has(i)"> … </tr>                     // real index kept
 *   </template>
 *   <list_pager :pager="files_pager" noun="file"></list_pager>
 *
 * The list keeps its real indexes (code that uses `key`/`i` as an index keeps working);
 * rows outside the page are simply not rendered. The pager hides itself while everything
 * fits on one page with the default size. When the list shrinks, the page is clamped.
 * A page or size change scrolls smoothly back to the start of the list (prop scroll='none' to stay put).
 */
import app_pagination from './pagination.js'

export function use_pager(source, default_per_page = 10, options = [5, 10, 25, 50]) {
    const page = Vue.ref(1)
    const per_page = Vue.ref(default_per_page)
    const total = Vue.computed(() => (source() || []).length)
    const nb_pages = Vue.computed(() => Math.max(1, Math.ceil(total.value / per_page.value)))
    const from = Vue.computed(() => total.value ? (page.value - 1) * per_page.value + 1 : 0)
    const to = Vue.computed(() => Math.min(total.value, page.value * per_page.value))
    Vue.watch([total, per_page], () => { if (page.value > nb_pages.value) page.value = nb_pages.value })
    function has(i) { return i >= (page.value - 1) * per_page.value && i < page.value * per_page.value }
    function set_per_page(n) { per_page.value = n; page.value = 1 }
    // a newly added item is at the end: show the last page
    function show_last() { page.value = nb_pages.value }
    return Vue.reactive({ page, per_page, total, nb_pages, from, to, has, set_per_page, show_last, options, default_per_page })
}

export default {
    name: 'list_pager',
    delimiters: ['[[', ']]'],
    components: { 'app-pagination': app_pagination },
    props: {
        pager: { type: Object, required: true },
        noun: { type: String, default: 'item' },          // "file" → "files per page", "of 57 files"
        // after a page or size change: 'list' scrolls smoothly to the start of the list (the element just
        // before the pager), 'none' stays put
        scroll: { type: String, default: 'list' },
    },
    methods: {
        to_list() {
            if (this.scroll === 'none') return
            this.$nextTick(() => {
                // a table: the card just before the pager; cards listed next to the pager (notes): their container
                const prev = this.$el?.previousElementSibling
                const target = prev?.classList.contains('cl-card') ? prev : (this.$el?.parentElement || prev)
                if (!target?.getBoundingClientRect) return
                const top = target.getBoundingClientRect().top
                if (top >= 0 && top <= 140) return
                const smooth = window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'
                target.scrollIntoView({ behavior: smooth, block: 'start' })
            })
        },
        go(p) { this.pager.page = p; this.to_list() },
        resize(n) { this.pager.set_per_page(n); this.to_list() },
    },
    computed: {
        visible() { return this.pager.total > Math.min(...this.pager.options) && (this.pager.nb_pages > 1 || this.pager.per_page !== this.pager.default_per_page) },
        plural() { return this.noun + (this.pager.total === 1 ? '' : 's') },
    },
    template: `
    <div v-if="visible" class="cl-toolbar fi-list-pager">
        <label class="cl-per-page" :title="'Number of ' + noun + 's shown on each page'">
            <select class="form-select form-select-sm" :value="pager.per_page" @change="resize(+$event.target.value)" :aria-label="noun + 's per page'">
                <option v-for="n in pager.options" :key="n" :value="n">[[ n ]]</option>
            </select>
            <span>per page</span>
        </label>
        <app-pagination :current-page="pager.page" :nb-pages="pager.nb_pages" scroll="none" @page="go"></app-pagination>
        <span class="fi-list-count">[[ pager.from ]]–[[ pager.to ]] of [[ pager.total ]] [[ plural ]]</span>
    </div>`
}
