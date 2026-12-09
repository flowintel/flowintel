import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { Script, createContext } from 'node:vm'

const source = await readFile(new URL('../../app/static/js/case/TaskComponent/subtask.js', import.meta.url), 'utf8')
const script = new Script(source.replace(/^import .*$/gm, '').replace('export default', 'globalThis.component ='))

test('switching task pages does not destroy subtask sortables until the task drag ends', () => {
    const mounted = []
    const unmounting = []
    const frames = []
    const destroyed = []

    class Sortable {
        static active = null

        destroy() {
            destroyed.push(this)
            Sortable.active = null
        }
    }

    const context = createContext({
        Vue: {
            ref: value => ({ value }),
            computed: get => ({ get value() { return get() } }),
            watch() {},
            onMounted: callback => mounted.push(callback),
            onBeforeUnmount: callback => unmounting.push(callback),
        },
        Sortable,
        requestAnimationFrame: callback => frames.push(callback),
        empty_state: {},
        list_pager: {},
        use_pager: () => ({}),
        use_fold: () => ({}),
        fold_click() {},
    })
    script.runInContext(context)

    const api = context.component.setup({
        task: { subtasks: [], can_edit: true },
        cases_info: { present_in_case: true, permission: { admin: false } },
    })
    api.sub_list.value = {}
    mounted[0]()

    const taskSort = new Sortable()
    Sortable.active = taskSort
    unmounting[0]()
    frames.shift()()
    assert.equal(destroyed.length, 0)
    assert.equal(Sortable.active, taskSort)

    Sortable.active = null
    frames.shift()()
    assert.equal(destroyed.length, 1)
    assert.notEqual(destroyed[0], taskSort)
    assert.equal(frames.length, 0)
})
