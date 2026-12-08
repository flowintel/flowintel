/**
 * task_board.js — the tasks of a case as a board: one column per status, a card per task.
 * A card is moved to another column to change the status of its task, or up and down in its
 * column to change the order of the tasks.
 *
 *   <task_board :case-id="case.id" :status-info="status_info"
 *               :filter="{ q, mine, unassigned, late, hide_done }"
 *               @open-task="(t) => ..." @changed="..."></task_board>
 *
 * Order: the open tasks of a case are ordered (#1 first, the order has a meaning: what to do
 * first). A card shows its number; it is moved in the order by dragging it in its column, with
 * its ↑ ↓ / top / bottom buttons, or by typing a position on its number.
 * Columns can be dragged by their header to change their place on the screen only: kept in
 * the browser (localStorage), the order of the statuses themselves does not change.
 * Search and filters hide nothing: the matching cards are highlighted and the others dimmed,
 * so the board can still be reordered with every task in view (hide_done only hides the
 * Finished column).
 *
 * Rights: the server sends, for each task, the statuses the user may move it to
 * (GET /case/<cid>/task_board → allowed_status_ids, TaskCore.allowed_status_ids). The board only
 * accepts those drops, and the status / order routes check them again.
 * Server: app/case/task.py (task_board, change_task_status, change_order).
 * Hovering the small eye of a card (not the whole card) shows the case calendar's preview of
 * the task (case/task_preview.js).
 * Styles: /static/css/components/task_board.css, and case/case_calendar.css for the preview.
 * Needs Sortable (js/vendor/Sortable.min.js).
 */
import { create_message, display_toast } from '/static/js/toaster.js'
import { postWithCsrf } from '/static/js/csrf.js'
import user_chip from './user-chip.js'
import tag_badge from './tag-badge.js'
import loading_overlay from './loading_overlay.js'
import task_preview, { load_task_item, reset_task_items } from '/static/js/case/task_preview.js'

const { ref, computed, watch, nextTick, onMounted, onBeforeUnmount } = Vue

const STATUS_ICONS = {
    'Created': 'fa-regular fa-circle', 'Ongoing': 'fa-solid fa-spinner', 'Recurring': 'fa-solid fa-rotate',
    'Unavailable': 'fa-solid fa-ban', 'Rejected': 'fa-solid fa-xmark', 'Finished': 'fa-solid fa-flag-checkered',
    'Requested': 'fa-solid fa-inbox', 'Approved': 'fa-solid fa-check', 'Request Review': 'fa-solid fa-eye',
}

export default {
    name: 'task_board',
    delimiters: ['[[', ']]'],
    components: { user_chip, tag_badge, loading_overlay, task_preview },
    props: {
        caseId: { type: Number, required: true },
        statusInfo: { type: Object, default: null },
        filter: { type: Object, default: () => ({}) },   // { q, mine, unassigned, late, hide_done }
        active: { type: Boolean, default: true },
    },
    emits: ['open-task', 'changed'],
    setup(props, { emit, expose }) {
        const tasks = ref([])
        const can_edit = ref(false)
        const loading = ref(false)
        const loaded = ref(false)
        const dragging = ref(null)          // the task being moved
        const columns_el = ref(null)
        let sortables = []
        let load_request = 0

        function deadline_state(t) {
            if (!t.deadline || t.completed) return ''
            const days = (new Date(t.deadline.replace(' ', 'T')) - new Date()) / 86400000
            return days < 0 ? 'is-late' : days < 2 ? 'is-soon' : ''
        }

        const filtering = computed(() => { const f = props.filter || {}; return !!(f.q || f.mine || f.unassigned || f.late) })
        function matches(t) {
            const f = props.filter || {}
            if (f.q && !t.title.toLowerCase().includes(f.q.trim().toLowerCase())) return false
            if (f.mine && !t.is_current_user_assigned) return false
            if (f.unassigned && t.users.length) return false
            if (f.late && !deadline_state(t)) return false
            return true
        }

        // Place of the columns on the screen, chosen by the user (status ids), kept in this browser
        const COLS_KEY = 'fi-task-board-columns'
        const column_order = ref((() => { try { return JSON.parse(localStorage.getItem(COLS_KEY) || '[]') } catch (e) { return [] } })())
        function save_column_order(ids) {
            column_order.value = ids
            try { ids.length ? localStorage.setItem(COLS_KEY, JSON.stringify(ids)) : localStorage.removeItem(COLS_KEY) } catch (e) {}
        }
        const reset_columns = () => save_column_order([])

        const columns = computed(() => {
            // Every status is a column, in the order of the status list of a task (Status.order),
            // unless the user moved the columns (a status not placed yet keeps its place at the end)
            const place = (s) => { const i = column_order.value.indexOf(s.id); return i === -1 ? Infinity : i }
            const statuses = props.statusInfo?.status || []
            return [...statuses]
                .sort((a, b) => column_order.value.length ? place(a) - place(b) || statuses.indexOf(a) - statuses.indexOf(b) : 0)
                .filter(s => !(props.filter?.hide_done && s.name === 'Finished'))
                .map(s => ({
                    status: s,
                    icon: STATUS_ICONS[s.name] || 'fa-solid fa-circle',
                    tasks: tasks.value.filter(t => t.status_id === s.id),
                    matching: filtering.value ? tasks.value.filter(t => t.status_id === s.id && matches(t)).length : null,
                }))
        })

        // Open tasks in the order of the case (what change_order counts in)
        const open_order = computed(() => tasks.value.filter(t => !t.completed)
            .sort((a, b) => (a.case_order_id ?? 0) - (b.case_order_id ?? 0) || a.id - b.id))

        // Number shown on a card: its place in the order of the open tasks, as in the list (#1, #2…)
        const order_number = computed(() => Object.fromEntries(open_order.value.map((t, i) => [t.id, i + 1])))

        async function load() {
            const request = ++load_request
            loading.value = true
            try {
                const res = await fetch('/case/' + props.caseId + '/task_board')
                if (!res.ok) {
                    if (request === load_request) display_toast(res)
                    return false
                }
                const data = await res.json()
                if (request !== load_request) return false
                tasks.value = data.tasks || []
                can_edit.value = !!data.can_edit
                loaded.value = true
                return true
            } catch {
                if (request === load_request) create_message('Could not load the task board.', 'danger-subtle')
                return false
            } finally {
                if (request === load_request) loading.value = false
            }
        }

        // Hover a card: the case calendar's preview card of that task, placed next to the pointer
        const preview = ref(null)          // { item, pos }
        let preview_timer = null
        function show_preview(task, e) {
            clearTimeout(preview_timer)
            if (dragging.value) return
            const x0 = e.clientX, y0 = e.clientY
            preview_timer = setTimeout(async () => {
                const item = await load_task_item(props.caseId, task.id)
                if (!item || dragging.value) return
                const w = 320, margin = 14
                let x = x0 + margin, y = y0 + margin
                if (x + w > window.innerWidth - 8) x = x0 - w - margin
                if (y + 260 > window.innerHeight) y = Math.max(8, y0 - 260 - margin)
                preview.value = { item, pos: { x, y } }
            }, 250)
        }
        function hide_preview() {
            clearTimeout(preview_timer)
            preview.value = null
        }
        function open_task(task) {
            hide_preview()
            emit('open-task', task)
        }

        function find_task(id) { return tasks.value.find(t => t.id === Number(id)) }

        // Whether the dragged task may be dropped in a column
        function drop_state(column) {
            const t = dragging.value
            if (!t) return ''
            if (t.status_id === column.status.id) return t.completed ? '' : 'is-allowed'
            return t.allowed_status_ids.includes(column.status.id) ? 'is-allowed' : 'is-blocked'
        }

        async function post(url, body) {
            try {
                const res = await postWithCsrf(url, body)
                if (!res.ok) display_toast(res)
                return res
            } catch {
                create_message('Could not save the board change. Try again.', 'danger-subtle')
                return null
            }
        }

        // ── Changes, saved at once, with undo / redo ──
        // A change: { kind: 'status', task_id, title, from, to, from_index } or
        //           { kind: 'order',  task_id, title, from, to } (indexes in the order of the open tasks)
        // Undo / redo replay it through the same routes, so the rights are checked again.
        const done = ref([])            // changes that can be undone, the last one at the end
        const undone = ref([])          // changes that can be redone
        const saved_at = ref(null)      // time of the last change saved
        const busy = ref(false)

        const api_status = (task_id, status_id) => post('/case/' + props.caseId + '/change_task_status/' + task_id, { status: status_id })
        const api_order = (task_id, index) => post('/case/' + props.caseId + '/change_order/' + task_id, { 'new-index': index })
        const status_name = (id) => props.statusInfo?.status?.find(s => s.id === id)?.name || id

        async function run(change, side) {
            if (change.kind === 'status') {
                const res = await api_status(change.task_id, change[side])
                if (res?.ok && side === 'from' && change.from_index != null) {
                    await api_order(change.task_id, change.from_index)
                }
                return res
            }
            return api_order(change.task_id, change[side])
        }

        function can_replay(change, side) {
            const task = find_task(change.task_id)
            if (!can_edit.value || !task) return false
            if (change.kind === 'order') return !task.completed
            const expected = side === 'from' ? change.to : change.from
            return task.status_id === expected && task.allowed_status_ids.includes(change[side])
        }

        async function after_save() {
            saved_at.value = new Date()
            reset_task_items(props.caseId)     // the hover preview shows the new state
            emit('changed')
            return load()
        }
        async function apply(change) {
            if (busy.value) return
            busy.value = true
            try {
                const res = await run(change, 'to')
                if (res?.ok) {
                    undone.value = []
                    const refreshed = await after_save()
                    if (change.kind === 'order' || (refreshed && can_replay(change, 'from'))) {
                        done.value.push(change)
                    }
                } else await load()
            } finally { busy.value = false }
        }
        async function replay(history, destination, side) {
            const change = history.at(-1)
            if (!change || busy.value) return
            if (!can_replay(change, side)) {
                history.pop()
                create_message('This board change can no longer be replayed.', 'warning-subtle')
                return
            }
            busy.value = true
            try {
                const res = await run(change, side)
                if (res?.ok) {
                    history.pop()
                    const refreshed = await after_save()
                    const opposite = side === 'from' ? 'to' : 'from'
                    if (change.kind === 'order' || (refreshed && can_replay(change, opposite))) {
                        destination.push(change)
                    }
                } else {
                    // A rejected change should not block the rest of the history. Keep transient failures retryable.
                    if ([400, 403, 404, 409].includes(res?.status)) history.pop()
                    await load()
                }
            } finally { busy.value = false }
        }
        const undo = () => replay(done.value, undone.value, 'from')
        const redo = () => replay(undone.value, done.value, 'to')
        function describe(change) {
            if (!change) return ''
            if (change.kind === 'status') return `"${change.title}": ${status_name(change.from)} → ${status_name(change.to)}`
            return `"${change.title}": #${change.from + 1} → #${change.to + 1}`
        }
        const saved_label = computed(() => saved_at.value
            ? saved_at.value.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '')

        function change_status(task, status_id) {
            // Only finishing a task removes it from the open task order.
            const from_index = !task.completed && status_name(status_id) === 'Finished'
                ? order_number.value[task.id] - 1 : null
            return apply({ kind: 'status', task_id: task.id, title: task.title, from: task.status_id, to: status_id, from_index })
        }

        // Dropped at position `index` of its own column: same place in the case order as the
        // task now just after it (or just before it, at the end of the column)
        // Move a task to a place in the order of the case (0 = first)
        async function move_to(task, new_index) {
            const max = open_order.value.length - 1
            new_index = Math.max(0, Math.min(max, new_index))
            const from = open_order.value.findIndex(t => t.id === task.id)
            if (task.completed || new_index === from) return
            await apply({ kind: 'order', task_id: task.id, title: task.title, from, to: new_index })
        }
        function move_by(task, delta) { move_to(task, order_number.value[task.id] - 1 + delta) }

        // Type a position on the number of a card
        const editing_pos = ref(null)      // task id
        const pos_value = ref('')
        function edit_pos(task) {
            if (!can_edit.value || task.completed) return
            editing_pos.value = task.id
            pos_value.value = String(order_number.value[task.id])
            nextTick(() => document.getElementById('tb-pos-' + task.id)?.select())
        }
        function save_pos(task) {
            if (editing_pos.value !== task.id) return
            editing_pos.value = null
            const n = parseInt(pos_value.value, 10)
            if (!isNaN(n)) move_to(task, n - 1)
        }

        async function reorder(task, column_tasks, index) {
            const others = column_tasks.filter(t => t.id !== task.id && !t.completed)
            if (!others.length) return
            const order = open_order.value.filter(t => t.id !== task.id)
            let new_index
            if (index < others.length) new_index = order.findIndex(t => t.id === others[index].id)
            else new_index = order.findIndex(t => t.id === others[others.length - 1].id) + 1
            if (new_index < 0) return
            await move_to(task, new_index)
        }

        // Columns: dragged by their header, for everyone (it only changes the screen)
        let col_sortable = null
        function setup_column_sortable() {
            col_sortable?.destroy()
            col_sortable = null
            if (!columns_el.value || typeof Sortable === 'undefined') return
            col_sortable = new Sortable(columns_el.value, {
                animation: 150,
                draggable: '.tb-col',
                handle: '.tb-col-head',
                ghostClass: 'tb-col-ghost',
                direction: 'horizontal',
                scroll: true,
                forceAutoScrollFallback: true,
                scrollSensitivity: 120,
                scrollSpeed: 18,
                onStart: hide_preview,
                onEnd(e) {
                    if (e.oldIndex === e.newIndex) return
                    const ids = [...columns_el.value.querySelectorAll(':scope > .tb-col')].map(el => Number(el.dataset.statusId))
                    // put the DOM back as Vue drew it, Vue draws the new order
                    e.from.insertBefore(e.item, e.from.children[e.oldIndex + (e.oldIndex > e.newIndex ? 1 : 0)] || null)
                    // keep the place of the hidden Finished column, if any
                    const all = (props.statusInfo?.status || []).map(s => s.id)
                    save_column_order([...ids, ...all.filter(id => !ids.includes(id))])
                },
            })
        }

        function setup_sortable() {
            sortables.forEach(s => s.destroy())
            sortables = []
            if (!can_edit.value || !columns_el.value || typeof Sortable === 'undefined') return
            for (const list of columns_el.value.querySelectorAll('.tb-cards')) {
                let original_next
                sortables.push(new Sortable(list, {
                    group: 'task-board-' + props.caseId,
                    animation: 150,
                    draggable: '.tb-card.is-movable',
                    ghostClass: 'tb-ghost',
                    filter: '.tb-order, .tb-num, .tb-pos-input, .tb-peek',   // the order buttons stay clickable
                    // Near an edge while dragging: the board scrolls sideways, a column up / down
                    // (Sortable's own auto scroll: the browser's one does not scroll the board)
                    scroll: true,
                    bubbleScroll: true,
                    forceAutoScrollFallback: true,
                    scrollSensitivity: 120,
                    scrollSpeed: 18,
                    preventOnFilter: false,
                    fallbackOnBody: true,
                    onStart(e) {
                        original_next = e.item.nextSibling
                        hide_preview()
                        dragging.value = find_task(e.item.dataset.taskId)
                    },
                    onMove(e) {
                        const t = dragging.value
                        const to = Number(e.to.dataset.statusId)
                        if (!t || busy.value) return false
                        if (to === t.status_id) return !t.completed
                        return t.allowed_status_ids.includes(to)
                    },
                    async onEnd(e) {
                        const t = dragging.value
                        dragging.value = null
                        const moved = e.from !== e.to || e.oldIndex !== e.newIndex
                        if (!moved) return
                        // Restore the original DOM before Vue applies the saved order.
                        e.from.insertBefore(e.item, original_next?.parentNode === e.from ? original_next : null)
                        if (!t) return
                        const to = Number(e.to.dataset.statusId)
                        if (to !== t.status_id) await change_status(t, to)
                        else await reorder(t, columns.value.find(c => c.status.id === to).tasks, e.newIndex)
                    },
                }))
            }
        }

        watch([can_edit, () => columns.value.length], async () => { await nextTick(); setup_sortable() })
        watch(() => loaded.value, async () => { await nextTick(); setup_column_sortable() })
        watch(() => props.caseId, load)
        function on_key(e) {
            if (!props.active || !(e.ctrlKey || e.metaKey) || e.altKey) return
            if (e.target.closest?.('input, textarea, select, [contenteditable="true"], .cm-editor')) return
            const key = e.key.toLowerCase()
            if (key === 'z' && !e.shiftKey && done.value.length) { e.preventDefault(); undo() }
            else if ((key === 'y' || (key === 'z' && e.shiftKey)) && undone.value.length) { e.preventDefault(); redo() }
        }
        onMounted(() => { load(); document.addEventListener('keydown', on_key) })
        onBeforeUnmount(() => { hide_preview(); document.removeEventListener('keydown', on_key); sortables.forEach(s => s.destroy()); col_sortable?.destroy() })

        function short_date(s) { return s ? s.slice(0, 10) : '' }

        expose({ reload: load })
        return { column_order, reset_columns, done, undone, saved_at, saved_label, busy, undo, redo, describe, matches, filtering, move_to, move_by, editing_pos, pos_value, edit_pos, save_pos, open_count: computed(() => open_order.value.length), order_number, preview, show_preview, hide_preview, open_task, tasks, can_edit, loading, loaded, columns, columns_el, dragging, drop_state, deadline_state, short_date, load }
    },
    template: `
    <div class="tb-root">
    <loading_overlay :loading="loading" :empty="!loaded" label="Loading the board…">
        <template #skeleton>
            <div class="tb-board">
                <div v-for="c in 4" :key="c" class="tb-col">
                    <div class="tb-col-head"><span class="lo-sk lo-sk-pill" style="width:90px"></span></div>
                    <div class="tb-cards">
                        <div v-for="i in 3" :key="i" class="tb-card"><span class="lo-sk" style="width:80%"></span><span class="lo-sk lo-sk-sm mt-2" style="width:50%"></span></div>
                    </div>
                </div>
            </div>
        </template>

        <p v-if="loaded && !can_edit && tasks.length" class="tb-readonly"><i class="fa-solid fa-lock"></i> Read only: you cannot move the tasks of this case.</p>
        <div class="tb-savebar">
            <template v-if="can_edit">
            <div class="cl-view" role="group" aria-label="Undo or redo">
                <button type="button" :disabled="!done.length || busy" @click="undo"
                        :title="done.length ? 'Undo ' + describe(done[done.length - 1]) + ' (Ctrl+Z)' : 'Nothing to undo'"><i class="fa-solid fa-arrow-left"></i></button>
                <button type="button" :disabled="!undone.length || busy" @click="redo"
                        :title="undone.length ? 'Redo ' + describe(undone[undone.length - 1]) + ' (Ctrl+Shift+Z)' : 'Nothing to redo'"><i class="fa-solid fa-arrow-right"></i></button>
            </div>
            <span v-if="busy" class="tb-saved"><i class="fa-solid fa-spinner fa-spin"></i> Saving…</span>
            <span v-else-if="saved_at" class="tb-saved is-ok"><i class="fa-solid fa-circle-check"></i> Saved at [[ saved_label ]]</span>
            <span v-else class="tb-saved">Every move is saved at once</span>
            </template>
            <button v-if="column_order.length" type="button" class="tb-reset-cols" @click="reset_columns"
                    title="Put the columns back in the order of the statuses"><i class="fa-solid fa-rotate-left"></i> Reset columns</button>
        </div>
        <div ref="columns_el" class="tb-board" :class="{ 'is-dragging': dragging }">
            <section v-for="col in columns" :key="col.status.id" :class="['tb-col', drop_state(col)]" :data-status-id="col.status.id">
                <header class="tb-col-head" title="Drag to move the column (only on your screen)">
                    <span :class="['cl-status', 'cl-status--' + (col.status.bootstrap_style || 'secondary')]"><i :class="col.icon"></i>[[ col.status.name ]]</span>
                    <span :class="['tb-count', { 'has-match': col.matching }]" :title="filtering ? col.matching + ' matching of ' + col.tasks.length : col.tasks.length + ' tasks'">[[ filtering ? col.matching + '/' + col.tasks.length : col.tasks.length ]]</span>
                </header>
                <div class="tb-cards" :data-status-id="col.status.id">
                    <article v-for="t in col.tasks" :key="t.id" :data-task-id="t.id"
                             :class="['tb-card', { 'is-movable': can_edit && (t.allowed_status_ids.length || !t.completed), 'is-done': t.completed,
                                       'is-match': filtering && matches(t), 'is-dimmed': filtering && !matches(t) }]"
                             tabindex="0" @click="open_task(t)" @keydown.enter.self="open_task(t)"
>
                        <div class="tb-card-head">
                            <input v-if="editing_pos === t.id" :id="'tb-pos-' + t.id" v-model="pos_value" class="tb-pos-input" type="number" min="1" :max="open_count"
                                   @click.stop @keydown.enter.prevent="save_pos(t)" @keydown.esc.prevent="editing_pos = null" @blur="save_pos(t)"
                                   :title="'New position, 1 to ' + open_count">
                            <button v-else-if="order_number[t.id]" type="button" class="cl-id tb-num" :disabled="!can_edit"
                                    @click.stop="edit_pos(t)" :title="can_edit ? 'Position in the order of the case: click to type a new one' : 'Position in the order of the case'">#[[ order_number[t.id] ]]</button>
                            <span class="tb-card-title">[[ t.title ]]</span>
                            <span class="tb-peek" @mouseenter="show_preview(t, $event)" @mouseleave="hide_preview" @click.stop
                                  aria-label="Preview of the task"><i class="fa-regular fa-eye"></i></span>
                            <i v-if="can_edit && !t.completed" class="fa-solid fa-grip-vertical tb-grip" title="Drag to change the order or the status"></i>
                        </div>
                        <div v-if="can_edit && !t.completed" class="tb-order" @click.stop>
                            <button type="button" title="First in the order" :disabled="order_number[t.id] === 1" @click="move_to(t, 0)"><i class="fa-solid fa-angles-up"></i></button>
                            <button type="button" title="One place up" :disabled="order_number[t.id] === 1" @click="move_by(t, -1)"><i class="fa-solid fa-angle-up"></i></button>
                            <button type="button" title="One place down" :disabled="order_number[t.id] === open_count" @click="move_by(t, 1)"><i class="fa-solid fa-angle-down"></i></button>
                            <button type="button" title="Last in the order" :disabled="order_number[t.id] === open_count" @click="move_to(t, open_count - 1)"><i class="fa-solid fa-angles-down"></i></button>
                        </div>
                        <div v-if="t.tags.length || t.custom_tags.length" class="tb-card-tags">
                            <tag_badge v-for="c in t.custom_tags" :key="'c' + c.id" kind="custom" :label="c.name" :color="c.color" :icon-class="c.icon"></tag_badge>
                            <tag_badge v-for="g in t.tags" :key="'t' + g.id" kind="taxonomy" :label="g.name" :color="g.color" :title="g.description || g.name"></tag_badge>
                        </div>
                        <footer class="tb-card-foot">
                            <span v-if="t.deadline" :class="['tb-meta', deadline_state(t)]" :title="'Deadline: ' + t.deadline"><i class="fa-regular fa-calendar"></i>[[ short_date(t.deadline) ]]</span>
                            <span v-if="t.nb_subtasks" class="tb-meta" title="Subtasks done"><i class="fa-solid fa-list-check"></i>[[ t.nb_subtasks - t.nb_open_subtasks ]]/[[ t.nb_subtasks ]]</span>
                            <span v-if="t.nb_notes" class="tb-meta" title="Notes"><i class="fa-regular fa-note-sticky"></i>[[ t.nb_notes ]]</span>
                            <span v-if="t.nb_files" class="tb-meta" title="Files"><i class="fa-solid fa-paperclip"></i>[[ t.nb_files ]]</span>
                            <span class="tb-users">
                                <user_chip v-for="u in t.users.slice(0, 3)" :key="u.id" :user="u" variant="avatar" size="sm"></user_chip>
                                <span v-if="t.users.length > 3" class="tb-meta">+[[ t.users.length - 3 ]]</span>
                            </span>
                        </footer>
                    </article>
                    <div v-if="!col.tasks.length" class="tb-empty">
                        <span>No task</span>
                        <a v-if="can_edit" class="tb-add" :href="'/case/' + caseId + '/create_task?status=' + col.status.id + '&from=board'"
                           :title="'Create a task in ' + col.status.name"><i class="fa-solid fa-plus"></i> Add a task</a>
                    </div>
                </div>
            </section>
        </div>
    </loading_overlay>
    <task_preview v-if="preview" :item="preview.item" :pos="preview.pos"></task_preview>
    </div>
    `
}
