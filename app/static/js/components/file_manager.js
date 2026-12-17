/**
 * file_manager.js — the Files of a case or of a task: folders, moves, renames, upload (files or whole
 * folders, with progress), zip download, multi-selection. Same component for the case Files tab and the
 * task Files tab. Server: app/case/files_routes.py (+ files_core.py). Styles: css/components/file_manager.css.
 *
 *   <file_manager :case-id="12" :task-id="34" :can-edit="true" @changed="files => …" @note_change="loc => …">
 *
 * Case scope (no task-id) also shows a read-only "Tasks" folder with one sub-folder per task, so the whole
 * evidence of a case is in one place (zip "everything" includes it).
 *
 * Built from Vitrine's vt-tree (ARIA tree, keyboard) and vt-upload (drop zone, per-file progress), rewritten
 * as a Flowintel Vue component.
 */
import empty_state from './empty_state.js'
import list_pager, { use_pager } from './list_pager.js'
import { display_toast, create_message } from '/static/js/toaster.js'
import { confirmDelete } from '/static/js/confirm.js'
import { postWithCsrf } from '/static/js/csrf.js'
import { isNoteRasterFile } from '/static/js/case/note-image-actions.js'
import { url_get, url_set } from '/static/js/case/url_state.js'

const { ref, computed, reactive, watch, onMounted, nextTick } = Vue

const KINDS = [
    [/pdf/, 'fa-solid fa-file-pdf', 'pdf', 'PDF'],
    [/^image\//, 'fa-solid fa-file-image', 'img', 'Image'],
    [/word|wordprocessing|opendocument\.text|rtf/, 'fa-solid fa-file-word', 'doc', 'Document'],
    [/excel|spreadsheet|csv/, 'fa-solid fa-file-csv', 'sheet', 'Sheet'],
    [/zip|compressed|x-7z|x-rar|x-tar|gzip/, 'fa-solid fa-file-zipper', 'zip', 'Archive'],
    [/json|xml|javascript|x-python|x-sh|yaml/, 'fa-solid fa-file-code', 'code', 'Code'],
    [/rfc822|message\//, 'fa-solid fa-envelope', 'mail', 'E-mail'],
    [/^text\//, 'fa-solid fa-file-lines', 'txt', 'Text'],
    [/^audio\//, 'fa-solid fa-file-audio', 'media', 'Audio'],
    [/^video\//, 'fa-solid fa-file-video', 'media', 'Video'],
]
const EXT_KIND = { pdf: 'application/pdf', png: 'image/', jpg: 'image/', jpeg: 'image/', gif: 'image/', svg: 'image/', webp: 'image/',
    doc: 'word', docx: 'word', odt: 'word', xls: 'excel', xlsx: 'excel', csv: 'csv', zip: 'zip', '7z': 'zip', rar: 'zip', gz: 'zip', tar: 'zip',
    json: 'json', xml: 'xml', js: 'javascript', py: 'x-python', sh: 'x-sh', yml: 'yaml', yaml: 'yaml', eml: 'message/', msg: 'message/',
    txt: 'text/', log: 'text/', md: 'text/', evtx: '', exe: '', bin: '' }

export function file_kind(file) {
    let t = (file.file_type || '').toLowerCase()
    if (!t || t === 'unknown' || t === 'application/octet-stream') t = EXT_KIND[(file.name.split('.').pop() || '').toLowerCase()] || t
    for (const [re, icon, cls, label] of KINDS) if (re.test(t)) return { icon, cls, label }
    const ext = (file.name.split('.').pop() || '').toUpperCase()
    return { icon: 'fa-solid fa-file', cls: 'other', label: ext && ext.length <= 5 && file.name.includes('.') ? ext : 'File' }
}

export function human_size(bytes) {
    if (bytes === 'Unknown' || bytes == null || isNaN(bytes)) return '—'
    const u = ['B', 'KB', 'MB', 'GB']; let n = Number(bytes), i = 0
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++ }
    return (i ? n.toFixed(n < 10 ? 1 : 0) : n) + ' ' + u[i]
}

const csrf = () => $("#csrf_token").val()

export default {
    name: 'file_manager',
    delimiters: ['[[', ']]'],
    components: { empty_state, list_pager },
    props: {
        caseId: { type: [Number, String], required: true },
        taskId: { type: [Number, String], default: null },
        canEdit: { type: Boolean, default: false },
    },
    emits: ['changed', 'note_change', 'misp_change'],
    setup(props, { emit }) {
        const uid = 'fm' + Math.random().toString(36).slice(2, 8)
        const loading = ref(true)
        const data = reactive({ folders: [], files: [], tasks: [], can_download_case: false, can_download_tasks: false })
        // current place: { kind: 'own', id: folderId|null } or { kind: 'tasks' } or { kind: 'task', task_id, id }
        const here = ref({ kind: 'own', id: null })
        const expanded = reactive({})          // tree nodes open: key -> true
        const query = ref('')
        const view = ref((() => { try { return localStorage.getItem('fi-fm-view') || 'list' } catch (e) { return 'list' } })())
        const selected = reactive(new Set())    // 'd:<id>' folders, 'f:<id>' files (own scope only)
        const busy = ref(false)
        const drop_over = ref(false)
        const drag_target = ref(null)
        const uploads = ref([])                 // { name, size, loaded, status }
        const tree_open = ref(true)
        const highlighted = ref(null)           // a file clicked in the tree, highlighted in the list
        // default: a flat list of the files, as before; the Folders switch shows the tree, the breadcrumb…
        const folders_mode = ref((() => { try { return localStorage.getItem('fi-fm-folders') === '1' } catch (e) { return false } })())
        function set_folders_mode(v) {
            folders_mode.value = v
            try { localStorage.setItem('fi-fm-folders', v ? '1' : '0') } catch (e) {}
            selected.clear(); query.value = ''
            if (!v) here.value = { kind: 'own', id: null }
        }

        const base = computed(() => '/case/' + props.caseId + '/files')
        const qs = computed(() => props.taskId ? '?task_id=' + props.taskId : '')
        const url_key = computed(() => props.taskId ? 'files_folder_' + props.taskId : 'files_folder')

        // ---------- data ----------
        async function load() {
            const res = await fetch(base.value + '/tree' + qs.value)
            if (res.status !== 200) { loading.value = false; display_toast(res); return }
            Object.assign(data, await res.json())
            loading.value = false
            // folder kept in the URL
            const v = url_get(url_key.value)
            if (v && folders_mode.value && here.value.kind === 'own' && here.value.id == null && data.folders.some(f => String(f.id) === v)) open_folder(+v, false)
            emit('changed', data.files)
        }
        onMounted(load)

        // ---------- own folders ----------
        const by_id = computed(() => Object.fromEntries(data.folders.map(f => [f.id, f])))
        const children_of = (pid) => data.folders.filter(f => (f.parent_id ?? null) === pid).sort((a, b) => a.name.localeCompare(b.name))
        const files_in = (fid) => data.files.filter(f => (f.folder_id ?? null) === fid)
        function descendants(fid) {
            const out = new Set(); const stack = [fid]
            while (stack.length) { const cur = stack.pop(); for (const c of children_of(cur)) if (!out.has(c.id)) { out.add(c.id); stack.push(c.id) } }
            return out
        }
        function folder_stats(fid) {
            const ids = descendants(fid); ids.add(fid)
            const files = data.files.filter(f => ids.has(f.folder_id))
            return { files: files.length, size: files.reduce((s, f) => s + (Number(f.file_size) || 0), 0) }
        }
        function path_to(fid) {
            const out = []; let cur = by_id.value[fid]; let guard = 0
            while (cur && guard++ < 40) { out.unshift(cur); cur = by_id.value[cur.parent_id] }
            return out
        }

        // ---------- task folders (case scope, read only) ----------
        const task_of = (tid) => data.tasks.find(t => t.id === tid)
        const task_children = (t, pid) => (t?.folders || []).filter(f => (f.parent_id ?? null) === pid).sort((a, b) => a.name.localeCompare(b.name))
        const task_files_in = (t, fid) => (t?.files || []).filter(f => (f.folder_id ?? null) === fid)
        const tasks_total = computed(() => data.tasks.reduce((s, t) => s + t.files.length, 0))

        // ---------- navigation ----------
        function open_folder(id, push = true) {
            here.value = { kind: 'own', id }
            selected.clear(); query.value = ''
            for (const f of path_to(id)) expanded['d' + f.id] = true
            if (push) url_set(url_key.value, id == null ? null : String(id))
        }
        function open_tasks() { here.value = { kind: 'tasks' }; selected.clear(); expanded.tasks = true }
        function open_task(task_id, id = null) { here.value = { kind: 'task', task_id, id }; selected.clear(); expanded.tasks = true; expanded['t' + task_id] = true }
        const read_only_here = computed(() => here.value.kind !== 'own' || !props.canEdit)

        const crumbs = computed(() => {
            const out = [{ label: 'Files', icon: 'fa-solid fa-folder-tree', go: () => open_folder(null) }]
            if (here.value.kind === 'own') {
                for (const f of path_to(here.value.id)) out.push({ label: f.name, go: () => open_folder(f.id) })
            } else {
                out.push({ label: 'Tasks', icon: 'fa-solid fa-list-check', go: open_tasks })
                if (here.value.kind === 'task') {
                    const t = task_of(here.value.task_id)
                    out.push({ label: '#' + t?.number + ' ' + (t?.title || ''), go: () => open_task(here.value.task_id) })
                    let cur = (t?.folders || []).find(f => f.id === here.value.id); const chain = []
                    while (cur) { chain.unshift(cur); cur = (t.folders || []).find(f => f.id === cur.parent_id) }
                    for (const f of chain) out.push({ label: f.name, go: () => open_task(here.value.task_id, f.id) })
                }
            }
            return out
        })

        // ---------- tree (flattened, ARIA tree) ----------
        const tree_rows = computed(() => {
            const rows = []
            // like the VS Code explorer: each open folder lists its sub-folders, then its files, one under the other
            const walk = (pid, depth) => {
                for (const f of children_of(pid)) {
                    const has = children_of(f.id).length > 0 || files_in(f.id).length > 0
                    const open = !!expanded['d' + f.id]
                    rows.push({ key: 'd' + f.id, kind: 'folder', depth, label: f.name, icon: open ? 'fa-solid fa-folder-open' : 'fa-solid fa-folder', has, open,
                        count: folder_stats(f.id).files, active: here.value.kind === 'own' && here.value.id === f.id, folder_id: f.id,
                        go: () => { open_folder(f.id); if (has) expanded['d' + f.id] = true }, drop: f.id, drag: { file_ids: [], folder_ids: [f.id] } })
                    if (open) walk(f.id, depth + 1)
                }
                for (const file of files_in(pid).sort((a, b) => a.name.localeCompare(b.name))) {
                    const k = file_kind(file)
                    rows.push({ key: 'f' + file.id, kind: 'file', depth, label: file.name, icon: k.icon, kcls: k.cls, has: false, open: false,
                        active: highlighted.value === file.id, file,
                        go: () => { open_folder(pid); reveal(file.id) },
                        drop: pid == null ? 'root' : pid,       // dropping on a file = into its folder
                        drag: { file_ids: [file.id], folder_ids: [] } })
                }
            }
            rows.push({ key: 'root', kind: 'root', depth: 0, label: props.taskId ? 'Task files' : 'Case files', icon: 'fa-solid fa-folder-tree', has: false, open: true,
                count: data.files.length, active: here.value.kind === 'own' && here.value.id == null, go: () => open_folder(null), drop: 'root' })
            walk(null, 1)
            if (!props.taskId) {
                rows.push({ key: 'tasks', depth: 0, label: 'Tasks', icon: 'fa-solid fa-list-check', has: data.tasks.length > 0, open: !!expanded.tasks,
                    count: tasks_total.value, active: here.value.kind === 'tasks', go: open_tasks, ro: true })
                if (expanded.tasks) {
                    for (const t of data.tasks) {
                        const tk = 't' + t.id
                        const has = (t.folders || []).length > 0 || t.files.length > 0
                        rows.push({ key: tk, depth: 1, label: '#' + t.number + ' ' + t.title, icon: 'fa-regular fa-folder', has, open: !!expanded[tk],
                            count: t.files.length, active: here.value.kind === 'task' && here.value.task_id === t.id && here.value.id == null,
                            go: () => open_task(t.id), ro: true, done: t.completed })
                        if (has && expanded[tk]) {
                            const walk_t = (pid, depth) => {
                                for (const f of task_children(t, pid)) {
                                    const k = 'tf' + f.id
                                    const h = task_children(t, f.id).length > 0 || task_files_in(t, f.id).length > 0
                                    rows.push({ key: k, depth, label: f.name, icon: 'fa-regular fa-folder', has: h, open: !!expanded[k],
                                        count: task_files_in(t, f.id).length, active: here.value.kind === 'task' && here.value.id === f.id,
                                        go: () => open_task(t.id, f.id), ro: true })
                                    if (h && expanded[k]) walk_t(f.id, depth + 1)
                                }
                                for (const file of task_files_in(t, pid)) {
                                    const kk = file_kind(file)
                                    rows.push({ key: 'tF' + file.id, kind: 'file', depth, label: file.name, icon: kk.icon, kcls: kk.cls, ro: true, file,
                                        active: highlighted.value === file.id, go: () => { open_task(t.id, pid); highlighted.value = file.id } })
                                }
                            }
                            walk_t(null, 2)
                        }
                    }
                }
            }
            return rows
        })
        function toggle_node(row) { if (row.has) expanded[row.key] = !expanded[row.key] }
        function tree_key(e, row, i) {
            const rows = tree_rows.value
            const focus = (j) => nextTick(() => document.querySelectorAll('#' + uid + '-tree [role="treeitem"]')[j]?.focus())
            if (e.key === 'ArrowDown') { e.preventDefault(); focus(Math.min(rows.length - 1, i + 1)) }
            else if (e.key === 'ArrowUp') { e.preventDefault(); focus(Math.max(0, i - 1)) }
            else if (e.key === 'ArrowRight') { e.preventDefault(); if (row.has && !row.open) expanded[row.key] = true; else focus(i + 1) }
            else if (e.key === 'ArrowLeft') { e.preventDefault(); if (row.has && row.open) expanded[row.key] = false }
            else if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); row.go() }
            else if (e.key === 'Home') { e.preventDefault(); focus(0) }
            else if (e.key === 'End') { e.preventDefault(); focus(rows.length - 1) }
        }

        // ---------- what is listed here ----------
        const items = computed(() => {
            const q = query.value.trim().toLowerCase()
            let folders = [], files = []
            if (!folders_mode.value) {
                return data.files.filter(f => !q || f.name.toLowerCase().includes(q))
                    .map(f => ({ type: 'file', key: 'f:' + f.id, item: f, path: path_to(f.folder_id).map(p => p.name).join(' / ') }))
            }
            if (here.value.kind === 'own') {
                if (q) {
                    // search in this folder and below
                    const ids = descendants(here.value.id ?? -1); if (here.value.id != null) ids.add(here.value.id)
                    const scope_f = here.value.id == null ? data.files : data.files.filter(f => ids.has(f.folder_id))
                    const scope_d = here.value.id == null ? data.folders : data.folders.filter(f => ids.has(f.id) && f.id !== here.value.id)
                    folders = scope_d.filter(f => f.name.toLowerCase().includes(q))
                    files = scope_f.filter(f => f.name.toLowerCase().includes(q))
                } else {
                    folders = children_of(here.value.id)
                    files = files_in(here.value.id)
                }
                return [...folders.map(f => ({ type: 'folder', key: 'd:' + f.id, item: f, ...folder_stats(f.id) })),
                        ...files.sort((a, b) => a.name.localeCompare(b.name)).map(f => ({ type: 'file', key: 'f:' + f.id, item: f }))]
            }
            if (here.value.kind === 'tasks') {
                return data.tasks.filter(t => !q || t.title.toLowerCase().includes(q))
                    .map(t => ({ type: 'task', key: 't:' + t.id, item: t, files: t.files.length, size: t.files.reduce((s, f) => s + (Number(f.file_size) || 0), 0) }))
            }
            const t = task_of(here.value.task_id)
            folders = task_children(t, here.value.id).filter(f => !q || f.name.toLowerCase().includes(q))
            files = task_files_in(t, here.value.id).filter(f => !q || f.name.toLowerCase().includes(q))
            return [...folders.map(f => ({ type: 'tfolder', key: 'tf:' + f.id, item: f, files: task_files_in(t, f.id).length, size: 0 })),
                    ...files.map(f => ({ type: 'tfile', key: 'tF:' + f.id, item: f }))]
        })
        const pager = use_pager(() => items.value, 25, [10, 25, 50, 100])
        watch(here, () => { pager.page = 1 })

        // ---------- selection ----------
        const can_download_own = computed(() => props.taskId ? data.can_download_tasks : data.can_download_case)
        const can_zip_here = computed(() => here.value.kind === 'own' ? can_download_own.value : data.can_download_tasks)
        const selectable = computed(() => can_download_own.value ? items.value.filter(i => i.type === 'folder' || i.type === 'file') : [])
        const all_selected = computed(() => selectable.value.length > 0 && selectable.value.every(i => selected.has(i.key)))
        function toggle_all() { if (all_selected.value) selected.clear(); else selectable.value.forEach(i => selected.add(i.key)) }
        let last_clicked = null
        function toggle_select(it, e) {
            const keys = selectable.value.map(i => i.key)
            if (e?.shiftKey && last_clicked && keys.includes(last_clicked)) {
                const [a, b] = [keys.indexOf(last_clicked), keys.indexOf(it.key)].sort((x, y) => x - y)
                keys.slice(a, b + 1).forEach(k => selected.add(k))
            } else if (selected.has(it.key)) selected.delete(it.key)
            else selected.add(it.key)
            last_clicked = it.key
        }
        const sel_ids = () => ({
            file_ids: [...selected].filter(k => k.startsWith('f:')).map(k => +k.slice(2)),
            folder_ids: [...selected].filter(k => k.startsWith('d:')).map(k => +k.slice(2)),
        })

        // ---------- server calls ----------
        async function post(path, body, task_id = props.taskId) {
            const res = await fetch(base.value + path, {
                method: 'POST', headers: { 'X-CSRFToken': csrf(), 'Content-Type': 'application/json' },
                body: JSON.stringify({ ...body, task_id }),
            })
            return res
        }
        async function do_move(file_ids, folder_ids, target_id) {
            if (!file_ids.length && !folder_ids.length) return
            const res = await post('/move', { file_ids, folder_ids, target_id })
            if (res.status === 200) { selected.clear(); await load() }
            display_toast(res)
        }

        // ---------- modals ----------
        const modal = reactive({ kind: null, name: '', target: null, item: null, counts: null, mode: 'move', error: '', move_query: '' })
        function open_modal(kind, extra = {}) {
            Object.assign(modal, { kind, name: '', target: kind === 'move' ? undefined : null, item: null, counts: null, mode: 'move', error: '', move_query: '' }, extra)
            nextTick(() => {
                const el = document.getElementById(uid + '-modal')
                bootstrap.Modal.getOrCreateInstance(el).show()
                setTimeout(() => el.querySelector('input[type=text]')?.focus(), 250)
            })
        }
        function open_import() {
            uploads.value = uploads.value.filter(u => u.status !== 'done')
            nextTick(() => bootstrap.Modal.getOrCreateInstance(document.getElementById(uid + '-import')).show())
        }
        function close_modal() { bootstrap.Modal.getInstance(document.getElementById(uid + '-modal'))?.hide() }
        async function submit_modal() {
            modal.error = ''
            let res
            if (modal.kind === 'new') res = await post('/folder', { name: modal.name, parent_id: here.value.id })
            else if (modal.kind === 'rename_folder') res = await post('/folder/' + modal.item.id + '/rename', { name: modal.name })
            else if (modal.kind === 'rename_file') res = await post('/file/' + modal.item.id + '/rename', { name: modal.name })
            else if (modal.kind === 'move') {
                const { file_ids, folder_ids } = modal.item || sel_ids()
                close_modal(); await do_move(file_ids, folder_ids, modal.target); return
            } else if (modal.kind === 'delete_folder') res = await post('/folder/' + modal.item.id + '/delete', { mode: modal.mode })
            if (!res) return
            if (res.status === 200) { close_modal(); await load(); display_toast(res) }
            else { try { modal.error = (await res.json()).message } catch (e) { modal.error = 'Error' } }
        }
        async function ask_delete_folder(folder) {
            const res = await fetch(base.value + '/folder/' + folder.id + '/content' + qs.value)
            const counts = res.status === 200 ? await res.json() : null
            if (counts && !counts.files && !counts.folders) {
                const r = await post('/folder/' + folder.id + '/delete', { mode: 'move' })
                if (r.status === 200) await load(); display_toast(r); return
            }
            open_modal('delete_folder', { item: folder, counts })
        }
        // folders the selection may go to (not into itself or below)
        const move_targets = computed(() => {
            const moving = modal.item ? modal.item.folder_ids : sel_ids().folder_ids
            const banned = new Set(); moving.forEach(id => { banned.add(id); descendants(id).forEach(d => banned.add(d)) })
            const q = modal.move_query.trim().toLowerCase()
            const out = [{ id: null, label: 'Files (root)', depth: 0 }]
            const walk = (pid, depth) => { for (const f of children_of(pid)) { if (!banned.has(f.id)) { out.push({ id: f.id, label: f.name, depth, path: path_to(f.id).map(p => p.name).join(' / ') }) ; walk(f.id, depth + 1) } } }
            walk(null, 1)
            return q ? out.filter(o => (o.path || o.label).toLowerCase().includes(q)) : out
        })

        // ---------- files: download / preview / delete / convert ----------
        const can_download_file = (f) => f.task_id ? data.can_download_tasks : data.can_download_case
        const file_url = (f) => f.task_id ? '/case/task/' + f.task_id + '/download_file/' + f.id : '/case/' + props.caseId + '/download_case_file/' + f.id
        const can_preview_email = (file) => can_download_file(file) && (
            /\.eml$/i.test(file.name) || ['message/rfc822', 'eml'].includes((file.file_type || '').split(';', 1)[0].trim().toLowerCase())
        )
        const email_preview = ref(null)

        async function open_email_preview(file) {
            const state = reactive({ loading: true, data: null, error: '' })
            email_preview.value = state
            open_modal('email_preview', { item: file })
            const task_query = file.task_id ? '?task_id=' + file.task_id : ''
            try {
                const res = await fetch(base.value + '/file/' + file.id + '/email_preview' + task_query)
                const result = await res.json()
                if (res.ok) state.data = result
                else state.error = result.message || 'Could not load the email preview.'
            } catch {
                state.error = 'Could not load the email preview.'
            } finally {
                state.loading = false
            }
        }

        onMounted(() => {
            document.getElementById(uid + '-modal').addEventListener('hidden.bs.modal', () => {
                email_preview.value = null
            })
        })

        const convertible = (f) => /\.(txt|csv|json)$/i.test(f.name)
        async function delete_file(f, ask = true) {
            if (ask) {
                const ok = await confirmDelete({ title: 'Delete file?', message: 'Delete "' + f.name + '"? This cannot be undone.' })
                if (!ok) return false
            }
            const url = f.task_id ? '/case/task/' + f.task_id + '/delete_file/' + f.id : '/case/' + props.caseId + '/delete_case_file/' + f.id
            const res = await postWithCsrf(url)
            if (ask) { if (res.status === 200) await load(); display_toast(res) }
            return res.status === 200
        }
        async function delete_selection() {
            const { file_ids, folder_ids } = sel_ids()
            if (folder_ids.length) { create_message('Delete folders one by one (to choose what happens to their content)', 'warning-subtle', false, 'fas fa-folder'); return }
            const ok = await confirmDelete({ title: 'Delete ' + file_ids.length + ' file(s)?', message: 'The selected files will be deleted. This cannot be undone.' })
            if (!ok) return
            busy.value = true
            let n = 0
            for (const id of file_ids) { const f = data.files.find(x => x.id === id); if (f && await delete_file(f, false)) n++ }
            busy.value = false; selected.clear(); await load()
            create_message(n + ' file(s) deleted', 'success-subtle', false, 'fas fa-trash')
        }
        async function convert_to_note(f) {
            if (!confirm('Convert "' + f.name + '" to a ' + (f.task_id ? 'task' : 'case') + ' note?')) return
            const url = f.task_id ? '/case/task/' + f.task_id + '/convert_file_to_note/' + f.id : '/case/' + props.caseId + '/convert_case_file_to_note/' + f.id
            const res = await postWithCsrf(url)
            const loc = await res.clone().json().catch(() => ({}))
            if (res.ok) {
                await load()
                emit('note_change', loc)
            }
            display_toast(res)
        }

        async function convert_to_misp(file) {
            if (file.converting_to_misp) return
            file.converting_to_misp = true
            try {
                const res = await post('/file/' + file.id + '/misp_object', {})
                if (res.ok) {
                    const result = await res.clone().json()
                    file.misp_object_id = result.object_id
                    emit('misp_change', result)
                }
                display_toast(res)
            } catch {
                create_message('Could not convert the file to a MISP object', 'danger-subtle')
            } finally {
                file.converting_to_misp = false
            }
        }

        function view_misp_object(object_id) {
            window.dispatchEvent(new CustomEvent('navigate-to-misp-object', { detail: { object_id } }))
        }

        async function import_image(file) {
            file.importing = true
            const scope = '/case/' + props.caseId + (props.taskId ? '/task/' + props.taskId : '')
            try {
                const res = await postWithCsrf(scope + '/note_images/from_file/' + file.id)
                if (res.ok) {
                    const result = await res.clone().json()
                    file.in_note = true
                    await load()
                    emit('note_change', result)
                }
                await display_toast(res)
            } finally {
                file.importing = false
            }
        }

        // ---------- zip ----------
        async function zip(body, name, task_id = props.taskId) {
            busy.value = true
            try {
                const res = await post('/zip', { ...body, name }, task_id)
                if (res.status !== 200) { display_toast(res); return }
                const blob = await res.blob()
                const disp = res.headers.get('content-disposition') || ''
                const m = disp.match(/filename\*?=(?:UTF-8'')?"?([^";]+)"?/i)
                const a = document.createElement('a')
                a.href = URL.createObjectURL(blob); a.download = m ? decodeURIComponent(m[1]) : (name || 'files') + '.zip'
                a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 5000)
            } finally { busy.value = false }
        }
        const zip_selection = () => zip(sel_ids(), 'selection')
        const zip_folder = (f) => zip({ folder_ids: [f.id] }, f.name)
        const zip_here = () => {
            if (here.value.kind === 'own') return here.value.id == null ? zip({ include_tasks: !props.taskId && data.can_download_tasks }) : zip({ folder_ids: [here.value.id] }, by_id.value[here.value.id]?.name)
            if (here.value.kind === 'task') return zip(here.value.id ? { folder_ids: [here.value.id] } : {}, null, here.value.task_id)
            return zip({ include_tasks: true })
        }
        const zip_task = (t) => zip({}, null, t.id)

        // ---------- upload (files or a dropped folder), one request per file for its progress ----------
        const max_size = window.FLOWINTEL_FILE_MAX_SIZE || null
        function upload_one(file, path, folder_id) {
            return new Promise((resolve) => {
                const entry = reactive({ name: path || file.name, size: file.size, loaded: 0, status: 'uploading', error: '' })
                uploads.value.push(entry)
                const fd = new FormData()
                fd.append('files0', file, file.name)
                if (folder_id != null) fd.append('folder_id', folder_id)
                if (props.taskId) fd.append('task_id', props.taskId)
                fd.append('paths', JSON.stringify([file.name]))
                const xhr = new XMLHttpRequest()
                xhr.open('POST', base.value + '/upload')
                xhr.setRequestHeader('X-CSRFToken', csrf())
                xhr.upload.onprogress = (e) => { if (e.lengthComputable) entry.loaded = e.loaded }
                xhr.onload = () => {
                    entry.loaded = entry.size
                    if (xhr.status === 200) entry.status = 'done'
                    else { entry.status = 'error'; try { entry.error = JSON.parse(xhr.responseText).message } catch (e) { entry.error = 'Upload failed' } }
                    resolve(xhr.status === 200)
                }
                xhr.onerror = () => { entry.status = 'error'; entry.error = 'Network error'; resolve(false) }
                xhr.send(fd)
            })
        }
        async function upload(list, target = undefined) {      // list: [{ file, path }]; target: a folder id (null = root)
            if (!list.length || !props.canEdit) return
            if (target === undefined && read_only_here.value) return
            // flat view: everything at the root, no folder created; folder view: in the open folder (or the drop target)
            const base_id = target !== undefined ? target : (folders_mode.value ? here.value.id : null)
            // a dropped / chosen folder: create its whole structure first (one call), so the parallel
            // uploads below never race to create the same folder twice
            const dir_of = (p) => { const i = (p || '').lastIndexOf('/'); return i > 0 ? p.slice(0, i) : '' }
            const dirs = folders_mode.value ? [...new Set(list.map(it => dir_of(it.path)).filter(Boolean))] : []
            let dir_ids = {}
            if (dirs.length) {
                const res = await post('/folders/ensure', { parent_id: base_id, dirs })
                if (res.status !== 200) { display_toast(res); return }
                dir_ids = (await res.json()).dirs || {}
            }
            uploads.value = uploads.value.filter(u => u.status === 'uploading')
            const queue = [...list]
            const workers = Array.from({ length: Math.min(3, queue.length) }, async () => {
                while (queue.length) {
                    const it = queue.shift()
                    const d = dir_of(it.path)
                    await upload_one(it.file, it.path, d && dir_ids[d] != null ? dir_ids[d] : base_id)
                }
            })
            await Promise.all(workers)
            await load()
            const done = uploads.value.filter(u => u.status === 'done').length
            const failed = uploads.value.filter(u => u.status === 'error').length
            create_message(done + ' file(s) uploaded' + (failed ? ', ' + failed + ' failed' : ''), failed ? 'warning-subtle' : 'success-subtle', false, 'fas fa-upload')
            if (!failed) setTimeout(() => { uploads.value = uploads.value.filter(u => u.status !== 'done') }, 2500)
        }
        function on_pick(e) {
            const files = Array.from(e.target.files || [])
            upload(files.map(f => ({ file: f, path: f.webkitRelativePath || f.name })))
            e.target.value = ''
        }
        async function read_entry(entry, prefix, out) {
            if (entry.isFile) {
                await new Promise((res) => entry.file((f) => { out.push({ file: f, path: prefix + f.name }); res() }, res))
            } else if (entry.isDirectory) {
                const reader = entry.createReader()
                let batch
                do {
                    batch = await new Promise((res) => reader.readEntries(res, () => res([])))
                    for (const child of batch) await read_entry(child, prefix + entry.name + '/', out)
                } while (batch.length)
            }
        }
        async function collect_dropped(e) {
            const items_dt = Array.from(e.dataTransfer.items || [])
            const out = []
            if (items_dt.length && items_dt[0].webkitGetAsEntry) {
                const entries = items_dt.map(it => it.webkitGetAsEntry()).filter(Boolean)
                for (const en of entries) await read_entry(en, '', out)
            } else {
                Array.from(e.dataTransfer.files || []).forEach(f => out.push({ file: f, path: f.name }))
            }
            return out
        }
        async function on_drop(e) {
            drop_over.value = false
            if (read_only_here.value) return
            // internal drag (moving items) is handled by the folder targets
            if (e.dataTransfer.types.includes('application/x-fi-files')) return
            upload(await collect_dropped(e))
        }

        // ---------- drag items onto folders ----------
        function drag_start(e, it) {
            if (read_only_here.value) return
            if (!selected.has(it.key)) { selected.clear(); selected.add(it.key) }
            e.dataTransfer.setData('application/x-fi-files', JSON.stringify(sel_ids()))
            e.dataTransfer.effectAllowed = 'move'
        }
        // a file clicked in the tree: its page of the list, scrolled to and highlighted
        function reveal(file_id) {
            highlighted.value = file_id
            nextTick(() => {
                const idx = items.value.findIndex(i => i.type === 'file' && i.item.id === file_id)
                if (idx >= 0) pager.page = Math.floor(idx / pager.per_page) + 1
                nextTick(() => document.querySelector('#' + uid + '-list .is-highlight')?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }))
            })
        }
        function tree_drag_start(e, row) {
            if (!row.drag || row.ro || !props.canEdit) { e.preventDefault(); return }
            // a row that is part of the selection drags the whole selection
            const key = row.kind === 'file' ? 'f:' + row.file.id : 'd:' + row.folder_id
            const ids = selected.has(key) ? sel_ids() : row.drag
            e.dataTransfer.setData('application/x-fi-files', JSON.stringify(ids))
            e.dataTransfer.effectAllowed = 'move'
        }
        function drag_over_target(e, target) {
            if (!e.dataTransfer.types.includes('application/x-fi-files') && !e.dataTransfer.types.includes('Files')) return
            e.preventDefault(); e.dataTransfer.dropEffect = 'move'; drag_target.value = target
        }
        async function drop_on(e, target_id) {
            drag_target.value = null
            const raw = e.dataTransfer.getData('application/x-fi-files')
            if (!raw) {
                // files / a folder from the computer dropped on a folder: uploaded into it
                if (!e.dataTransfer.files?.length || !props.canEdit) return
                e.preventDefault(); e.stopPropagation()
                const out = await collect_dropped(e)
                return upload(out, target_id)
            }
            e.preventDefault(); e.stopPropagation()
            const ids = JSON.parse(raw)
            if (target_id != null && ids.folder_ids.includes(target_id)) return
            await do_move(ids.file_ids, ids.folder_ids, target_id)
        }

        function location_href(u) { window.location.href = u }
        function set_view(v) { view.value = v; try { localStorage.setItem('fi-fm-view', v) } catch (e) {} }
        const since = (d) => d && d !== 'Unknown' ? dayjs.utc(d).fromNow() : '—'
        const total_size = computed(() => data.files.reduce((s, f) => s + (Number(f.file_size) || 0), 0))
        const upload_percent = (u) => u.size ? Math.min(100, Math.round(u.loaded / u.size * 100)) : 100

        return {
            uid, loading, data, here, open_import, folders_mode, set_folders_mode, highlighted, tree_drag_start, expanded, query, view, selected, busy, drop_over, drag_target, uploads, tree_open,
            read_only_here, crumbs, tree_rows, toggle_node, tree_key, items, pager, selectable, all_selected, toggle_all, toggle_select,
            open_folder, open_tasks, open_task, task_of, modal, open_modal, submit_modal, ask_delete_folder, move_targets, sel_ids,
            can_download_own, can_download_file, can_zip_here, file_url, convertible, delete_file, delete_selection,
            can_preview_email, email_preview, open_email_preview,
            convert_to_note, convert_to_misp, view_misp_object,
            isNoteRasterFile, import_image, zip_selection, zip_folder, zip_here, zip_task,
            on_pick, on_drop, drag_start, drag_over_target, drop_on, set_view, since, total_size, upload_percent,
            file_kind, human_size, max_size, location_href,
        }
    },
    template: `
    <div class="fm" :class="{ 'is-busy': busy }">
        <!-- intro strip -->
        <div class="ct-tab-bar ct-actbar">
            <div class="d-inline-flex gap-1">
                <button v-if="canEdit && !read_only_here" class="btn btn-sm btn-primary" @click="open_import()"><i class="fa-solid fa-file-import me-1"></i> Import</button>
                <button v-if="folders_mode && !read_only_here" class="btn btn-sm btn-outline-primary" @click="open_modal('new')"><i class="fa-solid fa-folder-plus me-1"></i> New folder</button>
                <button v-if="can_zip_here" class="btn btn-sm btn-outline-primary" :disabled="busy || (!data.files.length && !(data.can_download_tasks && data.tasks.some(t => t.files.length)))" @click="zip_here()" title="Download what is shown here as a zip">
                    <span v-if="busy" class="spinner-border spinner-border-sm me-1"></span><i v-else class="fa-solid fa-file-zipper me-1"></i> Download zip
                </button>
            </div>
            <div class="ct-search fm-search">
                <i class="fa-solid fa-magnifying-glass ct-search-icon"></i>
                <input v-model="query" type="search" class="form-control form-control-sm" :placeholder="folders_mode ? 'Search here and below…' : 'Search a file…'">
            </div>
            <div class="fm-bar-right">
                <button type="button" :class="['btn btn-sm fm-folders-toggle', folders_mode ? 'btn-primary' : 'btn-outline-primary']" @click="set_folders_mode(!folders_mode)"
                        :aria-pressed="String(folders_mode)" :title="folders_mode ? 'Back to the simple list of files' : 'Organise the files in folders'">
                    <i class="fa-solid fa-folder-tree me-1"></i> Folders<span v-if="!folders_mode && data.folders.length" class="fm-folders-count">[[ data.folders.length ]]</span>
                </button>
                <div class="cl-view" role="group" aria-label="Display">
                    <button type="button" :class="{ 'is-active': view === 'list' }" @click="set_view('list')" title="List"><i class="fa-solid fa-list"></i></button>
                    <button type="button" :class="{ 'is-active': view === 'grid' }" @click="set_view('grid')" title="Grid"><i class="fa-solid fa-grip"></i></button>
                </div>
            </div>
        </div>

        <div :class="['fm-body', { 'fm-body--flat': !folders_mode }]">
            <!-- folder tree (Folders view only) -->
            <nav v-if="folders_mode" :class="['fm-tree', { 'is-folded': !tree_open }]" aria-label="Folders">
                <div class="fm-tree-head">
                    <span>Folders</span>
                    <button type="button" class="fi-fold-btn" @click="tree_open = !tree_open" :title="tree_open ? 'Hide the folders' : 'Show the folders'"><i class="fa-solid fa-chevron-down"></i></button>
                </div>
                <ul v-show="tree_open" :id="uid + '-tree'" role="tree" class="fm-tree-list">
                    <li v-for="(row, i) in tree_rows" :key="row.key" role="treeitem" :aria-expanded="row.has ? String(row.open) : null"
                        :aria-selected="String(row.active)" :tabindex="row.active ? 0 : -1"
                        :class="['fm-node', 'fm-node--' + (row.kind || 'folder'), { 'is-active': row.active, 'is-ro': row.ro, 'is-target': row.kind !== 'file' && drag_target === row.drop && row.drop !== undefined, 'is-done': row.done }]"
                        :style="{ '--d': row.depth }" :draggable="!!row.drag && !row.ro && canEdit" @dragstart="tree_drag_start($event, row)"
                        @click="row.kind === 'folder' && row.active && row.has ? toggle_node(row) : row.go()"
                        @dblclick="row.kind === 'file' && row.file && can_download_file(row.file) && location_href(file_url(row.file))" @keydown="tree_key($event, row, i)"
                        @dragover="row.drop !== undefined && canEdit && drag_over_target($event, row.drop)" @dragleave="drag_target = null"
                        @drop="row.drop !== undefined && drop_on($event, row.drop === 'root' ? null : row.drop)">
                        <button v-if="row.has" type="button" class="fm-twisty" tabindex="-1" @click.stop="toggle_node(row)" :aria-label="row.open ? 'Close' : 'Open'">
                            <i :class="row.open ? 'fa-solid fa-chevron-down' : 'fa-solid fa-chevron-right'"></i>
                        </button>
                        <span v-else class="fm-twisty"></span>
                        <i :class="[row.icon, 'fm-node-icon', row.kcls ? 'is-' + row.kcls : '']"></i>
                        <span class="fm-node-label" :title="row.label">[[ row.label ]]</span>
                        <span v-if="row.kind !== 'file'" class="fm-node-count">[[ row.count ]]</span>
                        <small v-else class="fm-node-size">[[ human_size(row.file.file_size) ]]</small>
                    </li>
                </ul>
            </nav>

            <!-- content -->
            <section class="fm-main">
                <div v-if="folders_mode" class="fm-bar">
                    <ol v-if="folders_mode" class="fm-crumbs" aria-label="Path">
                        <li v-for="(c, i) in crumbs" :key="i">
                            <button type="button" @click="c.go()" :aria-current="i === crumbs.length - 1 ? 'location' : null"
                                    @dragover="i === 0 && drag_over_target($event, 'root')" @drop="i === 0 && drop_on($event, null)">
                                <i v-if="c.icon" :class="c.icon + ' me-1'"></i>[[ c.label ]]
                            </button>
                        </li>
                    </ol>

                </div>

                <!-- selection bar -->
                <div v-if="selected.size" class="fm-selbar">
                    <span><b>[[ selected.size ]]</b> selected</span>
                    <button class="btn btn-sm btn-outline-primary" @click="zip_selection()" :disabled="busy"><i class="fa-solid fa-file-zipper me-1"></i> Download zip</button>
                    <button v-if="!read_only_here && folders_mode" class="btn btn-sm btn-outline-primary" @click="open_modal('move')"><i class="fa-solid fa-folder-tree me-1"></i> Move to…</button>
                    <button v-if="!read_only_here" class="btn btn-sm fi-btn-danger" @click="delete_selection()"><i class="fa-solid fa-trash me-1"></i> Delete</button>
                    <button class="btn btn-sm btn-link ms-auto" @click="selected.clear()">Clear</button>
                </div>

                <div v-if="loading" class="fm-loading"><span class="spinner-border spinner-border-sm me-2"></span>Loading the files…</div>
                <template v-else-if="items.length">
                    <!-- list -->
                    <div v-if="view === 'list'" class="cl-card" :id="uid + '-list'">
                        <table class="table cl-table fm-table">
                            <thead><tr>
                                <th class="fm-col-check"><input v-if="selectable.length" class="form-check-input" type="checkbox" :checked="all_selected" @change="toggle_all" aria-label="Select all"></th>
                                <th>Name</th><th class="ct-nowrap">Type</th><th class="ct-nowrap text-end">Size</th><th class="ct-nowrap">Modified</th><th class="cl-col-actions">Actions</th>
                            </tr></thead>
                            <tbody>
                            <template v-for="(it, idx) in items" :key="it.key">
                                <tr v-if="pager.has(idx)" :class="['cl-row', 'fm-row', { 'is-selected': selected.has(it.key), 'is-target': drag_target === it.item.id && it.type === 'folder', 'is-highlight': (it.type === 'file' || it.type === 'tfile') && highlighted === it.item.id }]"
                                    :draggable="!read_only_here && (it.type === 'file' || it.type === 'folder')" @dragstart="drag_start($event, it)"
                                    @dragover="it.type === 'folder' && drag_over_target($event, it.item.id)" @dragleave="drag_target = null" @drop="it.type === 'folder' && drop_on($event, it.item.id)"
                                    @dblclick="it.type === 'folder' ? open_folder(it.item.id) : it.type === 'tfolder' ? open_task(here.task_id, it.item.id) : it.type === 'task' ? open_task(it.item.id) : null">
                                    <td class="fm-col-check"><input v-if="can_download_own && (it.type === 'file' || it.type === 'folder')" class="form-check-input" type="checkbox" :checked="selected.has(it.key)" @click="toggle_select(it, $event)" :aria-label="'Select ' + (it.item.name || it.item.title)"></td>
                                    <td>
                                        <div class="ct-file-name">
                                            <template v-if="it.type === 'folder' || it.type === 'tfolder'">
                                                <span class="ct-file-icon fm-folder-icon"><i class="fa-solid fa-folder"></i></span>
                                                <a href="javascript:void(0)" @click="it.type === 'folder' ? open_folder(it.item.id) : open_task(here.task_id, it.item.id)">[[ it.item.name ]]</a>
                                            </template>
                                            <template v-else-if="it.type === 'task'">
                                                <span class="ct-file-icon fm-folder-icon is-task"><i class="fa-solid fa-list-check"></i></span>
                                                <a href="javascript:void(0)" @click="open_task(it.item.id)"><span class="cl-id me-1">#[[ it.item.number ]]</span>[[ it.item.title ]]</a>
                                            </template>
                                            <template v-else>
                                                <span :class="['ct-file-icon', 'is-' + file_kind(it.item).cls]"><i :class="file_kind(it.item).icon"></i></span>
                                                <span class="fm-name-cell">
                                                    <a v-if="can_download_file(it.item)" :href="file_url(it.item)" :title="'Download ' + it.item.name">[[ it.item.name ]]</a>
                                                    <span v-else>[[ it.item.name ]]</span>
                                                    <small v-if="!folders_mode && it.path" class="fm-in" :title="'In ' + it.path"><i class="fa-solid fa-folder"></i>[[ it.path ]]</small>
                                                    <small v-if="it.item.in_note" class="fm-in">In note</small>
                                                </span>
                                            </template>
                                        </div>
                                    </td>
                                    <td class="ct-nowrap">
                                        <span v-if="it.type === 'file' || it.type === 'tfile'" class="ct-file-type" :title="it.item.file_type">[[ file_kind(it.item).label ]]</span>
                                        <span v-else class="ct-file-type">[[ it.files ]] file<span v-if="it.files !== 1">s</span></span>
                                    </td>
                                    <td class="ct-nowrap text-end ct-num-cell">[[ it.type === 'file' || it.type === 'tfile' ? human_size(it.item.file_size) : (it.size ? human_size(it.size) : '—') ]]</td>
                                    <td class="ct-nowrap text-body-secondary" :title="it.item.upload_date || it.item.creation_date">[[ since(it.item.upload_date || it.item.creation_date) ]]</td>
                                    <td class="cl-col-actions">
                                        <div class="cl-actions fm-actions">
                                            <template v-if="it.type === 'folder'">
                                                <button v-if="can_download_own" class="ct-icon-btn" @click="zip_folder(it.item)" title="Download the folder as a zip"><i class="fa-solid fa-file-zipper"></i></button>
                                                <template v-if="!read_only_here">
                                                    <button class="ct-icon-btn" @click="open_modal('rename_folder', { item: it.item, name: it.item.name })" title="Rename"><i class="fa-solid fa-pen"></i></button>
                                                    <button class="ct-icon-btn" @click="open_modal('move', { item: { file_ids: [], folder_ids: [it.item.id] } })" title="Move to…"><i class="fa-solid fa-folder-tree"></i></button>
                                                    <button class="ct-icon-btn ct-icon-btn--danger" @click="ask_delete_folder(it.item)" title="Delete the folder"><i class="fa-solid fa-trash"></i></button>
                                                </template>
                                            </template>
                                            <template v-else-if="it.type === 'task'">
                                                <button v-if="data.can_download_tasks" class="ct-icon-btn" @click="zip_task(it.item)" :disabled="!it.files" title="Download the task files as a zip"><i class="fa-solid fa-file-zipper"></i></button>
                                            </template>
                                            <template v-else-if="it.type === 'file' || it.type === 'tfile'">
                                                <button v-if="can_preview_email(it.item)" type="button" class="ct-icon-btn" @click="open_email_preview(it.item)" title="Preview email" aria-label="Preview email"><i class="fa-solid fa-eye"></i></button>
                                                <a v-if="can_download_file(it.item)" class="ct-icon-btn" :href="file_url(it.item)" title="Download"><i class="fa-solid fa-download"></i></a>
                                                <button v-if="it.item.misp_object_id" type="button" class="ct-icon-btn ct-icon-btn--success" @click="view_misp_object(it.item.misp_object_id)" title="Open linked MISP object" aria-label="Open linked MISP object"><i class="misp-icon misp-icon-object misp-simple"></i></button>
                                                <template v-if="!read_only_here">
                                                    <button v-if="convertible(it.item)" class="ct-icon-btn ct-icon-btn--success" @click="convert_to_note(it.item)" title="Attempt to convert TXT, CSV or JSON to a note"><i class="fa-solid fa-file-export"></i></button>
                                                    <button v-if="!it.item.misp_object_id" type="button" class="ct-icon-btn" :disabled="it.item.converting_to_misp" @click="convert_to_misp(it.item)" title="Convert to MISP file object" aria-label="Convert to MISP file object"><i class="misp-icon misp-icon-object misp-simple"></i></button>
                                                    <button v-if="isNoteRasterFile(it.item) && !it.item.in_note" class="ct-icon-btn ct-icon-btn--success" @click="import_image(it.item)" :disabled="it.item.importing" title="Add image to note" aria-label="Add image to note"><i class="fa-solid fa-image"></i></button>
                                                    <button class="ct-icon-btn" @click="open_modal('rename_file', { item: it.item, name: it.item.name })" title="Rename"><i class="fa-solid fa-pen"></i></button>
                                                    <button v-if="folders_mode" class="ct-icon-btn" @click="open_modal('move', { item: { file_ids: [it.item.id], folder_ids: [] } })" title="Move to…"><i class="fa-solid fa-folder-tree"></i></button>
                                                    <button class="ct-icon-btn ct-icon-btn--danger" @click="delete_file(it.item)" title="Delete file"><i class="fa-solid fa-trash"></i></button>
                                                </template>
                                            </template>
                                        </div>
                                    </td>
                                </tr>
                            </template>
                            </tbody>
                        </table>
                    </div>
                    <!-- grid -->
                    <div v-else class="fm-grid">
                        <template v-for="(it, idx) in items" :key="it.key">
                            <div v-if="pager.has(idx)" :class="['fm-card', { 'is-selected': selected.has(it.key), 'is-target': drag_target === it.item.id && it.type === 'folder' }]"
                                 :draggable="!read_only_here && (it.type === 'file' || it.type === 'folder')" @dragstart="drag_start($event, it)"
                                 @dragover="it.type === 'folder' && drag_over_target($event, it.item.id)" @dragleave="drag_target = null" @drop="it.type === 'folder' && drop_on($event, it.item.id)"
                                 @click="it.type === 'folder' ? open_folder(it.item.id) : it.type === 'tfolder' ? open_task(here.task_id, it.item.id) : it.type === 'task' ? open_task(it.item.id) : null">
                                <input v-if="can_download_own && (it.type === 'file' || it.type === 'folder')" class="form-check-input fm-card-check" type="checkbox" :checked="selected.has(it.key)" @click.stop="toggle_select(it, $event)">
                                <span :class="['fm-card-icon', it.type === 'file' || it.type === 'tfile' ? 'is-' + file_kind(it.item).cls : 'is-folder']">
                                    <i :class="it.type === 'file' || it.type === 'tfile' ? file_kind(it.item).icon : it.type === 'task' ? 'fa-solid fa-list-check' : 'fa-solid fa-folder'"></i>
                                </span>
                                <a v-if="(it.type === 'file' || it.type === 'tfile') && can_download_file(it.item)" class="fm-card-name" :href="file_url(it.item)" @click.stop :title="it.item.name">[[ it.item.name ]]</a>
                                <span v-else class="fm-card-name" :title="it.item.name || it.item.title">[[ it.type === 'task' ? '#' + it.item.number + ' ' + it.item.title : it.item.name ]]</span>
                                <small class="fm-card-meta">[[ it.type === 'file' || it.type === 'tfile' ? human_size(it.item.file_size) : it.files + ' file' + (it.files === 1 ? '' : 's') ]]</small>
                                <small v-if="it.item.in_note" class="fm-card-meta">In note</small>
                                <button v-if="(it.type === 'file' || it.type === 'tfile') && can_preview_email(it.item)" type="button" class="ct-icon-btn" @click.stop="open_email_preview(it.item)" title="Preview email" aria-label="Preview email"><i class="fa-solid fa-eye"></i></button>
                                <button v-if="it.item.misp_object_id" type="button" class="ct-icon-btn ct-icon-btn--success" @click.stop="view_misp_object(it.item.misp_object_id)" title="Open linked MISP object" aria-label="Open linked MISP object"><i class="misp-icon misp-icon-object misp-simple"></i></button>
                                <button v-else-if="it.type === 'file' && !read_only_here" type="button" class="ct-icon-btn" :disabled="it.item.converting_to_misp" @click.stop="convert_to_misp(it.item)" title="Convert to MISP file object" aria-label="Convert to MISP file object"><i class="misp-icon misp-icon-object misp-simple"></i></button>
                                <button v-if="it.type === 'file' && !read_only_here && isNoteRasterFile(it.item) && !it.item.in_note" class="ct-icon-btn ct-icon-btn--success" @click.stop="import_image(it.item)" :disabled="it.item.importing" title="Add image to note" aria-label="Add image to note"><i class="fa-solid fa-image"></i></button>
                            </div>
                        </template>
                    </div>
                    <list_pager :pager="pager" noun="item"></list_pager>
                </template>
                <empty_state v-else-if="query" compact icon="fa-solid fa-magnifying-glass" :title="'Nothing matches “' + query + '”'" hint="The search looks in this folder and the ones below"></empty_state>
                <empty_state v-else-if="here.kind === 'tasks'" compact icon="fa-solid fa-list-check" title="No task in this case"></empty_state>
                <empty_state v-else compact icon="fa-solid fa-folder-open" :title="here.kind === 'own' && here.id == null ? 'No files yet' : 'This folder is empty'"
                             :hint="read_only_here ? '' : (folders_mode ? 'Drop files or a folder above, or create a folder' : 'Drop files above, or choose them')"></empty_state>
            </section>
        </div>


        <!-- Import: drop zone in a modal -->
        <div class="modal fade fi-modal" :id="uid + '-import'" tabindex="-1" aria-hidden="true">
            <div class="modal-dialog modal-lg">
                <div class="modal-content">
                    <div class="modal-header">
                        <span class="fi-modal-icon"><i class="fa-solid fa-file-import"></i></span>
                        <div class="fi-modal-heading">
                            <h1 class="modal-title">Import files</h1>
                            <div class="fi-modal-sub">
                                <template v-if="folders_mode">Into <b>[[ crumbs[crumbs.length - 1].label ]]</b> · a dropped folder keeps its sub-folders</template>
                                <template v-else>Added to the list of files</template>
                            </div>
                        </div>
                        <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
                    </div>
                    <div class="modal-body">
        <div class="fm-drop fm-drop--modal" :class="{ 'is-over': drop_over, 'is-disabled': read_only_here }"
             @dragover.prevent="!read_only_here && (drop_over = true)" @dragleave.prevent="drop_over = false" @drop.prevent="on_drop">
            <i class="fa-solid fa-cloud-arrow-up fm-drop-icon"></i>
            <div class="fm-drop-text">
                <template v-if="read_only_here">Files of a task are added from the task itself</template>
                <template v-else>
                    Drop files or a whole folder here, or
                    <label :for="uid + '-pick'" class="fm-link">choose files</label> ·
                    <label :for="uid + '-pickdir'" class="fm-link">choose a folder</label>
                    <small class="d-block">
                        <template v-if="folders_mode">Added to <b>[[ crumbs[crumbs.length - 1].label ]]</b>, a dropped folder keeps its sub-folders</template>
                        <template v-else>Added to the list (switch to <a href="javascript:void(0)" @click="set_folders_mode(true)">Folders</a> to keep the sub-folders of a dropped folder)</template>
                        <template v-if="max_size"> · [[ human_size(max_size) ]] max per file</template>
                    </small>
                </template>
            </div>
            <input :id="uid + '-pick'" class="visually-hidden" type="file" multiple @change="on_pick">
            <input :id="uid + '-pickdir'" class="visually-hidden" type="file" webkitdirectory directory multiple @change="on_pick">
        </div>
        <div v-if="uploads.length" class="fm-uploads">
            <div v-for="(u, i) in uploads" :key="i" :class="['fm-up', 'is-' + u.status]">
                <i :class="u.status === 'done' ? 'fa-solid fa-circle-check' : u.status === 'error' ? 'fa-solid fa-circle-exclamation' : 'fa-solid fa-arrow-up-from-bracket'"></i>
                <span class="fm-up-name" :title="u.name">[[ u.name ]]</span>
                <span v-if="u.status === 'error'" class="fm-up-err">[[ u.error ]]</span>
                <div v-else class="cl-bar fm-up-bar"><span :style="{ width: upload_percent(u) + '%' }"></span></div>
                <small>[[ human_size(u.size) ]]</small>
            </div>
        </div>

                    </div>
                    <div class="modal-footer">
                        <span v-if="uploads.some(u => u.status === 'uploading')" class="me-auto small text-body-secondary"><span class="spinner-border spinner-border-sm me-1"></span>Uploading…</span>
                        <button type="button" class="btn btn-primary" data-bs-dismiss="modal">Done</button>
                    </div>
                </div>
            </div>
        </div>
        <!-- one modal for every action (fi-modal) -->
        <div class="modal fade fi-modal" :id="uid + '-modal'" :aria-labelledby="uid + '-modal-title'" tabindex="-1" aria-hidden="true">
            <div :class="['modal-dialog', ['move', 'email_preview'].includes(modal.kind) ? 'modal-lg modal-dialog-scrollable' : '']">
                <div class="modal-content">
                    <div class="modal-header">
                        <span :class="['fi-modal-icon', { 'fi-modal-icon--danger': modal.kind === 'delete_folder' }]">
                            <i :class="{ new: 'fa-solid fa-folder-plus', rename_folder: 'fa-solid fa-pen', rename_file: 'fa-solid fa-pen', move: 'fa-solid fa-folder-tree', delete_folder: 'fa-solid fa-trash', email_preview: 'fa-solid fa-envelope' }[modal.kind]"></i>
                        </span>
                        <div class="fi-modal-heading">
                            <h1 class="modal-title" :id="uid + '-modal-title'">[[ { new: 'New folder', rename_folder: 'Rename the folder', rename_file: 'Rename the file', move: 'Move to…', delete_folder: 'Delete “' + (modal.item && modal.item.name) + '”?', email_preview: 'Email preview' }[modal.kind] ]]</h1>
                            <div class="fi-modal-sub">[[ { new: 'Created in ' + crumbs[crumbs.length - 1].label, rename_folder: 'The files inside do not change', rename_file: 'Only the displayed and downloaded name changes', move: 'Pick the folder where the selection goes', delete_folder: 'Choose what happens to what is inside', email_preview: modal.item?.name }[modal.kind] ]]</div>
                        </div>
                        <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
                    </div>
                    <div class="modal-body">
                        <template v-if="modal.kind === 'new' || modal.kind === 'rename_folder' || modal.kind === 'rename_file'">
                            <label class="fi-label" :for="uid + '-name'">Name</label>
                            <input :id="uid + '-name'" type="text" class="form-control" v-model="modal.name" maxlength="255"
                                   :class="{ 'is-invalid': modal.error }" @keyup.enter="modal.name.trim() && submit_modal()" placeholder="e.g. Evidence, Emails, Screenshots…">
                            <div class="invalid-feedback">[[ modal.error ]]</div>
                        </template>
                        <template v-else-if="modal.kind === 'move'">
                            <div class="ct-search mb-3" style="max-width:none">
                                <i class="fa-solid fa-magnifying-glass ct-search-icon"></i>
                                <input v-model="modal.move_query" type="text" class="form-control form-control-sm" placeholder="Search a folder…">
                            </div>
                            <div class="ct-pick-list">
                                <button v-for="t in move_targets" :key="String(t.id)" type="button" :class="['ct-pick', 'fm-move-pick', { 'is-linked': modal.target === t.id }]"
                                        :style="{ paddingLeft: (12 + (modal.move_query ? 0 : t.depth * 16)) + 'px' }" @click="modal.target = t.id" @dblclick="modal.target = t.id; submit_modal()">
                                    <i :class="t.id == null ? 'fa-solid fa-folder-tree' : 'fa-solid fa-folder'"></i>
                                    <span class="ct-pick-text">[[ modal.move_query && t.path ? t.path : t.label ]]</span>
                                    <i v-if="modal.target === t.id" class="fa-solid fa-check text-success"></i>
                                </button>
                            </div>
                        </template>
                        <template v-else-if="modal.kind === 'email_preview' && email_preview">
                            <p v-if="email_preview.loading" class="text-body-secondary mb-0" role="status">Loading email preview…</p>
                            <p v-else-if="email_preview.error" class="text-danger mb-0" role="alert">[[ email_preview.error ]]</p>
                            <template v-else-if="email_preview.data">
                                <dl v-if="email_preview.data.headers.length" class="row small mb-3">
                                    <template v-for="(header, i) in email_preview.data.headers" :key="i">
                                        <dt class="col-sm-3">[[ header.name ]]</dt>
                                        <dd class="col-sm-9 fm-email-text">[[ header.value ]]</dd>
                                    </template>
                                </dl>
                                <pre v-if="email_preview.data.body" class="fm-email-text bg-body-tertiary border rounded p-3 mb-0">[[ email_preview.data.body ]]</pre>
                                <p v-else class="text-body-secondary mb-0">No email body text is available.</p>
                                <p v-if="email_preview.data.truncated" class="small text-body-secondary mt-2 mb-0">This preview shows part of the message.</p>
                            </template>
                        </template>
                        <template v-else-if="modal.kind === 'delete_folder'">
                            <p v-if="modal.counts" class="mb-3">It holds <b>[[ modal.counts.files ]] file<span v-if="modal.counts.files !== 1">s</span></b><template v-if="modal.counts.folders"> in <b>[[ modal.counts.folders + 1 ]] folders</b></template> ([[ human_size(modal.counts.size) ]]).</p>
                            <div class="ct-sort-grid fm-del-grid">
                                <input class="ct-sort-input" type="radio" :id="uid + '-dm'" value="move" v-model="modal.mode">
                                <label class="ct-sort-card" :for="uid + '-dm'"><i class="fa-solid fa-turn-up"></i><span><strong>Keep the content</strong><small>Files and folders go to the parent folder</small></span></label>
                                <input class="ct-sort-input" type="radio" :id="uid + '-da'" value="all" v-model="modal.mode">
                                <label class="ct-sort-card fm-del-all" :for="uid + '-da'"><i class="fa-solid fa-trash"></i><span><strong>Delete everything</strong><small>Files are removed from the server, no undo</small></span></label>
                            </div>
                            <div v-if="modal.error" class="text-danger small mt-2">[[ modal.error ]]</div>
                        </template>
                    </div>
                    <div class="modal-footer">
                        <a v-if="modal.kind === 'email_preview'" class="btn btn-outline-primary me-auto" :href="file_url(modal.item)">Download original</a>
                        <button type="button" class="btn btn-outline-secondary" data-bs-dismiss="modal">[[ modal.kind === 'email_preview' ? 'Close' : 'Cancel' ]]</button>
                        <button v-if="modal.kind === 'delete_folder'" class="btn btn-danger" @click="submit_modal()"><i class="fa-solid fa-trash me-1"></i> [[ modal.mode === 'all' ? 'Delete everything' : 'Delete the folder' ]]</button>
                        <button v-else-if="modal.kind === 'move'" class="btn btn-primary" :disabled="modal.target === undefined" @click="submit_modal()"><i class="fa-solid fa-folder-tree me-1"></i> Move here</button>
                        <button v-else-if="modal.kind !== 'email_preview'" class="btn btn-primary" :disabled="!modal.name.trim()" @click="submit_modal()"><i :class="modal.kind === 'new' ? 'fa-solid fa-plus me-1' : 'fa-solid fa-floppy-disk me-1'"></i> [[ modal.kind === 'new' ? 'Create' : 'Save' ]]</button>
                    </div>
                </div>
            </div>
        </div>
    </div>`
}
