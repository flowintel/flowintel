import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { Script, createContext } from 'node:vm'

const source = await readFile(new URL('../../app/static/js/components/task_board.js', import.meta.url), 'utf8')
const script = new Script(source.replace(/^import .*$/gm, '').replace('export default', 'globalThis.component ='))

function make_column(statusId, ids) {
    const column = {
        dataset: { statusId },
        children: [],
        insertBefore(item, next) {
            item.parentNode.children.splice(item.parentNode.children.indexOf(item), 1)
            item.parentNode = this
            this.children.splice(next ? this.children.indexOf(next) : this.children.length, 0, item)
        },
    }
    column.children = ids.map(id => ({
        dataset: { taskId: id },
        parentNode: column,
        get nextSibling() { return this.parentNode.children[this.parentNode.children.indexOf(this) + 1] ?? null },
    }))
    return column
}

async function setup(post) {
    const rows = [1, 2, 3].map(id => ({
        id, title: 'Task ' + id, status_id: 1, completed: false, case_order_id: id,
        allowed_status_ids: [2],
    }))
    const columns = [make_column(1, [1, 2, 3]), make_column(2, [])]
    const sortables = new Map()
    const requests = []
    const watchers = []
    const context = createContext({
        Vue: {
            ref: value => ({ value }),
            computed: get => ({ get value() { return get() } }),
            watch: (source, callback) => watchers.push(callback),
            nextTick: fn => Promise.resolve().then(fn),
            onMounted() {},
            onBeforeUnmount() {},
        },
        Sortable: class {
            constructor(element, options) { sortables.set(element, options) }
        },
        localStorage: { getItem: () => '[]' },
        clearTimeout,
        fetch: async () => ({ ok: true, json: async () => ({ tasks: structuredClone(rows), can_edit: true }) }),
        postWithCsrf: async (url, body) => {
            requests.push({ url, body })
            const status = post(url, body, rows)
            return { status, ok: status === 200 }
        },
        display_toast() {},
        create_message() {},
        reset_task_items() {},
        user_chip: {}, tag_badge: {}, loading_overlay: {}, task_preview: {},
    })
    script.runInContext(context)
    const status = [{ id: 1, name: 'Ongoing' }, { id: 2, name: 'Request Review' }]
    const api = context.component.setup({ caseId: 7, statusInfo: { status } }, { emit() {}, expose() {} })
    api.columns_el.value = { querySelectorAll: () => columns }
    await api.load()
    await watchers[0]()
    async function drop(from, to, oldIndex, newIndex) {
        const item = from.children[oldIndex]
        const options = sortables.get(from)
        options.onStart({ item })
        const neighbors = to.children.filter(child => child !== item)
        to.insertBefore(item, neighbors[newIndex] ?? null)
        await options.onEnd({ item, from, to, oldIndex, newIndex })
    }
    return { api, columns, drop, requests }
}

test('a one-way status change leaves earlier changes available to undo and redo', async () => {
    const { api, columns, drop, requests } = await setup((url, body, rows) => {
        if (url.includes('/change_task_status/')) {
            rows[1].status_id = body.status
            rows[1].allowed_status_ids = []
        }
        return 200
    })
    await api.move_to(api.tasks.value[0], 2)
    await drop(columns[0], columns[1], 1, 0)
    assert.equal(api.tasks.value[1].status_id, 2)
    assert.equal(api.done.value.length, 1)
    assert.equal(api.done.value[0].kind, 'order')
    await api.undo()
    await api.redo()
    assert.equal(requests.length, 4)
    assert.equal(requests[2].body['new-index'], 0)
    assert.equal(requests[3].body['new-index'], 2)
})

test('a reversible status change can still be undone and redone', async () => {
    const { api, columns, drop, requests } = await setup((url, body, rows) => {
        rows[1].status_id = body.status
        rows[1].allowed_status_ids = [body.status === 1 ? 2 : 1]
        return 200
    })
    await drop(columns[0], columns[1], 1, 0)
    await api.undo()
    assert.equal(api.tasks.value[1].status_id, 1)
    await api.redo()
    assert.equal(api.tasks.value[1].status_id, 2)
    assert.deepEqual(requests.map(request => request.body.status), [2, 1, 2])
})

test('undo skips a rejected change and retries a transient failure', async () => {
    const responses = [200, 200, 403, 503, 200]
    const { api, requests } = await setup(() => responses.shift())
    await api.move_to(api.tasks.value[0], 2)
    await api.move_to(api.tasks.value[1], 0)
    await api.undo()
    assert.equal(api.done.value.length, 1)
    assert.equal(api.undone.value.length, 0)
    await api.undo()
    assert.equal(api.done.value.length, 1)
    await api.undo()
    assert.equal(api.done.value.length, 0)
    assert.equal(api.undone.value.length, 1)
    assert.match(requests.at(-1).url, /\/change_order\/1$/)
})

test('an upward drag restores the original DOM when the server rejects the order', async () => {
    const { api, columns, drop, requests } = await setup(() => 403)
    await drop(columns[0], columns[0], 2, 0)
    assert.deepEqual(columns[0].children.map(card => card.dataset.taskId), [1, 2, 3])
    assert.equal(requests[0].body['new-index'], 0)
    assert.equal(api.done.value.length, 0)
})
