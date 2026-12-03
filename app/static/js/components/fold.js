/**
 * fold.js — remember whether a block is folded, per browser (localStorage), shared by every task.
 *
 *   import { use_fold } from '/static/js/components/fold.js'
 *   const assign_fold = use_fold('task.assign')      // ref(true) when folded; return it from setup()
 *
 *   <div :class="['task-section', { 'is-folded': assign_fold }]">
 *     <div class="task-section-header fi-fold-head" @click="assign_fold = !assign_fold">
 *       … <button class="fi-fold-btn" …><i class="fa-solid fa-chevron-down"></i></button>
 *     </div>
 *     <div class="task-section-body" v-show="!assign_fold">…</div>
 *
 * Every component using the same key folds/unfolds together (one shared ref per key).
 *
 * The title bar must ignore clicks on its own buttons/links (+, Analyze, Link…) WITHOUT @click.stop:
 * Bootstrap opens modals with a listener on the document, a stopped click never reaches it.
 *   <div class="… fi-fold-head" @click="fold_click($event, 'task.assign')">   (fold_click returned from setup)
 */
const folds = {}

export function use_fold(key, default_folded = false) {
    if (folds[key]) return folds[key]
    let initial = default_folded
    try {
        const v = localStorage.getItem('fi-fold:' + key)
        if (v !== null) initial = v === '1'
    } catch (e) {}
    const r = Vue.ref(initial)
    Vue.watch(r, (v) => { try { localStorage.setItem('fi-fold:' + key, v ? '1' : '0') } catch (e) {} })
    folds[key] = r
    return r
}

// Toggle a fold from a title-bar click, unless the click started on a control inside the bar.
// `key` is the use_fold key ('task.notes'): refs are unwrapped in templates, so pass the key, not the ref.
export function fold_click(e, key) {
    if (e.target.closest('button, a, input, select, label, textarea, .dropdown-menu')) return
    const r = folds[key]
    if (r) r.value = !r.value
}
