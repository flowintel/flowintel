import { use_fold, fold_click } from '/static/js/components/fold.js'
import list_pager, { use_pager } from '/static/js/components/list_pager.js'
import empty_state from '/static/js/components/empty_state.js'
import { display_toast, create_message } from '/static/js/toaster.js'
import { confirmDelete } from '/static/js/confirm.js'
import { touchTaskAndCaseLastModif } from '/static/js/case/helpers.js'
export default {
	delimiters: ['[[', ']]'],
	components: { empty_state, list_pager },
	props: {
		task: Object,
		cases_info: Object,
	},
	setup(props) {
		async function complete_subtask(task, subtask_id, completed) {
			const res = await fetch('/case/' + task.case_id + '/task/' + task.id + "/complete_subtask/" + subtask_id)

			if (await res.status == 200) {
				touchTaskAndCaseLastModif(task, props.cases_info)
				for (let i in task.subtasks) {
					if (task.subtasks[i].id == subtask_id) {
						task.subtasks[i].completed = !task.subtasks[i].completed
						if (completed) {
							task.nb_open_subtasks -= 1
						} else {
							task.nb_open_subtasks += 1
						}
						break
					}
				}
			}
			await display_toast(res)
		}

		// New subtask(s): one line by default; "Several subtasks" = one per line, created in that order
		const new_sub = Vue.ref('')
		const multi_sub = Vue.ref(false)
		const creating = Vue.ref(false)
		const new_sub_lines = Vue.computed(() => multi_sub.value
			? new_sub.value.split('\n').map(l => l.trim()).filter(Boolean)
			: (new_sub.value.trim() ? [new_sub.value.trim()] : []))
		function set_multi(v) {
			multi_sub.value = v
			// one line: keep the first line only
			if (!v) new_sub.value = (new_sub.value.split('\n').find(l => l.trim()) || '').trim()
			Vue.nextTick(() => document.getElementById('textarea-subtask-' + props.task.id)?.focus())
		}
		async function create_subtask(task) {
			$("#textarea-subtask-error-" + task.id).text("")
			const lines = new_sub_lines.value
			if (!lines.length) {
				$("#textarea-subtask-error-" + task.id).text("Cannot be empty...")
				return
			}
			creating.value = true
			let created = 0
			for (const description of lines) {
				const res = await fetch("/case/" + task.case_id + "/task/" + task.id + "/create_subtask", {
					method: "POST",
					headers: { "X-CSRFToken": $("#csrf_token").val(), "Content-Type": "application/json" },
					body: JSON.stringify({ "description": description })
				})
				if (res.status != 200) { await display_toast(res); break }
				const loc = await res.json()
				task.subtasks.push({ "id": loc["id"], "description": description, "task_id": task.id, "completed": false, "task_order_id": task.subtasks.length })
				task.nb_open_subtasks += 1
				created++
			}
			creating.value = false
			if (created) {
				touchTaskAndCaseLastModif(task, props.cases_info)
				create_message(created === 1 ? "Subtask created" : created + " subtasks created", "success-subtle", false, "fas fa-plus")
			}
			if (created === lines.length) {
				new_sub.value = ''
				$("#create_subtask_" + task.id).modal("hide")
			} else if (created && multi_sub.value) {
				// keep only the lines not created yet
				new_sub.value = lines.slice(created).join('\n')
			}
		}

		async function edit_subtask(task, subtask_id) {
			$("#edit-subtask-error-" + subtask_id).text("")
			let description = $("#edit-subtask-" + subtask_id).val()
			if (!description) {
				$("#edit-subtask-error-" + subtask_id).text("Cannot be empty...").css("color", "brown")
			}
			const res = await fetch("/case/" + task.case_id + "/task/" + task.id + "/edit_subtask/" + subtask_id, {
				method: "POST",
				headers: {
					"X-CSRFToken": $("#csrf_token").val(), "Content-Type": "application/json"
				},
				body: JSON.stringify({
					"description": description
				})
			});
			if (await res.status == 200) {
				for (let i in task.subtasks) {
					if (task.subtasks[i].id == subtask_id) {
						task.subtasks[i].description = description
						break
					}
				}
				touchTaskAndCaseLastModif(task, props.cases_info)
				$("#edit_subtask_" + subtask_id).modal("hide")
			}
			await display_toast(res)
		}

		async function delete_subtask(task, subtask_id) {
			const ok = await confirmDelete({
				title: 'Delete subtask?',
				message: 'Are you sure you want to delete this subtask? This cannot be undone.'
			})
			if (!ok) return
			const res = await fetch('/case/' + task.case_id + '/task/' + task.id + "/delete_subtask/" + subtask_id)

			if (await res.status == 200) {
				let loc_i
				for (let i in task.subtasks) {
					if (task.subtasks[i].id == subtask_id) {
						loc_i = i
						break
					}
				}
				task.subtasks.splice(loc_i, 1)
				touchTaskAndCaseLastModif(task, props.cases_info)
			}
			await display_toast(res)
		}

		async function move_subtask(task, subtask, up_down) {
			// Move the task up and down
			let cp = 0
			up_down ? cp = -1 : cp = 1

			const res = await fetch('/case/' + task.case_id + '/task/' + task.id + '/change_order_subtask/' + subtask.id + "?up_down=" + up_down)
			await display_toast(res)
			if (res.status == 200) {
				touchTaskAndCaseLastModif(task, props.cases_info)
			}
			for (let i in props.task.subtasks) {
				if (props.task.subtasks[i]["task_order_id"] == subtask.task_order_id + cp) {
					props.task.subtasks[i]["task_order_id"] = subtask.task_order_id
					subtask.task_order_id += cp
					break
				}
			}
			props.task.subtasks.sort(order_task)
		}

		function order_task(a, b) {
			// Helper for move_task function
			if (a.task_order_id > b.task_order_id) {
				return 1
			}
			if (a.task_order_id < b.task_order_id) {
				return -1
			}
			return 0
		}

		// Filter: all / open / done. The order is the real one (task_order_id); it is changed in "All" only,
		// because a move swaps with the neighbour in the full list, done subtasks included.
		const sub_filter = Vue.ref('all')
		const nb_done = Vue.computed(() => props.task.subtasks.filter(s => s.completed).length)
		const nb_open = Vue.computed(() => props.task.subtasks.length - nb_done.value)
		const shown = Vue.computed(() => props.task.subtasks.filter(s =>
			sub_filter.value === 'all' || (sub_filter.value === 'done' ? s.completed : !s.completed)))
		const shown_pos = Vue.computed(() => { const m = {}; shown.value.forEach((s, i) => { m[s.id] = i }); return m })
		const sub_pager = use_pager(() => shown.value, 10, [5, 10, 25, 50])
		function in_view(subtask) { const i = shown_pos.value[subtask.id]; return i !== undefined && sub_pager.has(i) }
		function set_filter(f) { sub_filter.value = f; sub_pager.page = 1 }
		function position(subtask) { return props.task.subtasks.indexOf(subtask) + 1 }

		// Drag and drop (All view, editors only): Sortable moves the row, we put it back and let Vue
		// re-render from the data, then the server places the subtask (one call, others renumbered).
		const sub_list = Vue.ref(null)
		const can_edit = Vue.computed(() => !!(props.task.can_edit && props.cases_info.present_in_case || props.cases_info.permission.admin))
		const can_drag = Vue.computed(() => can_edit.value && sub_filter.value === 'all' && props.task.subtasks.length > 1)
		let sortable = null
		let restore = null
		async function move_to(subtask, new_index) {
			const list = props.task.subtasks
			const from = list.indexOf(subtask)
			if (from < 0 || new_index === from) return
			list.splice(from, 1)
			list.splice(new_index, 0, subtask)
			list.forEach((s, i) => { s.task_order_id = i })
			const res = await fetch('/case/' + props.task.case_id + '/task/' + props.task.id + '/move_subtask/' + subtask.id, {
				method: 'POST',
				headers: { "X-CSRFToken": $("#csrf_token").val(), "Content-Type": "application/json" },
				body: JSON.stringify({ index: new_index })
			})
			if (res.status == 200) {
				touchTaskAndCaseLastModif(props.task, props.cases_info)
			} else {
				// put it back where it was
				list.splice(new_index, 1)
				list.splice(from, 0, subtask)
				list.forEach((s, i) => { s.task_order_id = i })
				display_toast(res)
			}
		}
		function setup_sortable() {
			if (!sub_list.value || typeof Sortable === 'undefined') return
			sortable = new Sortable(sub_list.value, {
				draggable: '.ct-subtask',
				handle: '.ct-sub-grip',
				animation: 150,
				ghostClass: 'ct-sub-ghost',
				disabled: !can_drag.value,
				onStart: (e) => { restore = { parent: e.item.parentNode, next: e.item.nextSibling } },
				onEnd: (e) => {
					const item = e.item
					const prev_row = item.previousElementSibling?.closest('.ct-subtask') ? item.previousElementSibling : null
					let next_row = item.nextElementSibling
					while (next_row && !next_row.classList.contains('ct-subtask')) next_row = next_row.nextElementSibling
					// undo the DOM move: Vue renders the new order from the data
					if (restore) restore.parent.insertBefore(item, restore.next)
					restore = null
					const list = props.task.subtasks
					const moved = list.find(s => String(s.id) === item.dataset.sid)
					if (!moved) return
					const from = list.indexOf(moved)
					const pos_of = (row) => list.findIndex(s => String(s.id) === row.dataset.sid)
					let to = from
					if (prev_row) { const p = pos_of(prev_row); to = p < from ? p + 1 : p }
					else if (next_row) { const n = pos_of(next_row); to = n < from ? n : n - 1 }
					move_to(moved, to)
				},
			})
		}
		Vue.onMounted(setup_sortable)
		Vue.watch(can_drag, (v) => sortable?.option('disabled', !v))
		Vue.onBeforeUnmount(() => sortable?.destroy())

		const subtasks_fold_ref = use_fold('task.subtasks')
		return {
			new_sub, multi_sub, creating, new_sub_lines, set_multi,
		    subtasks_fold: subtasks_fold_ref, fold_click,
			sub_list, can_drag,
			sub_filter, nb_done, nb_open, shown, sub_pager, in_view, set_filter, position,
			complete_subtask,
			create_subtask,
			edit_subtask,
			delete_subtask,
			move_subtask
		}
	},
	template: `
	<div>
		<div :class="['task-section', { 'is-folded': subtasks_fold }]">
			<div class="task-section-header fi-fold-head" @click="fold_click($event, 'task.subtasks')">
				<i class="fa-solid fa-list fa-sm me-1"></i><span class="section-title">Subtasks</span><span class="ct-section-badge">[[ task.subtasks.filter(s => s.completed).length ]]/[[ task.subtasks.length ]]</span>
				<template v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">
					<div class="fi-head-actions">
						<button class="btn btn-primary btn-sm" title="Add new subtask" data-bs-toggle="modal" :data-bs-target="'#create_subtask_'+task.id">
							<i class="fa-solid fa-plus"></i>
						</button>
					</div>
				</template>
				<button type="button" class="fi-fold-btn" @click="subtasks_fold = !subtasks_fold" :aria-expanded="!subtasks_fold" :title="subtasks_fold ? 'Show' : 'Fold'"><i class="fa-solid fa-chevron-down"></i></button>
			</div>
			<div class="task-section-body" v-show="!subtasks_fold">
				<empty_state v-if="!task.subtasks.length" compact icon="fa-solid fa-list" title="No subtasks yet" hint="Split the task into smaller steps with the + button"></empty_state>
				<template v-else>
					<div class="ct-sub-bar">
						<div class="cl-view" role="group" aria-label="Show subtasks">
							<button type="button" :class="{ 'is-active': sub_filter === 'all' }" @click="set_filter('all')">All <span class="ct-pill">[[ task.subtasks.length ]]</span></button>
							<button type="button" :class="{ 'is-active': sub_filter === 'open' }" @click="set_filter('open')"><i class="fa-regular fa-square"></i> Open <span class="ct-pill">[[ nb_open ]]</span></button>
							<button type="button" :class="{ 'is-active': sub_filter === 'done' }" @click="set_filter('done')"><i class="fa-regular fa-square-check"></i> Done <span class="ct-pill">[[ nb_done ]]</span></button>
						</div>
						<div class="ct-sub-progress" :title="nb_done + ' of ' + task.subtasks.length + ' done'">
							<div class="cl-bar"><span :style="{ width: (task.subtasks.length ? nb_done / task.subtasks.length * 100 : 0) + '%' }"></span></div>
							<small>[[ task.subtasks.length ? Math.round(nb_done / task.subtasks.length * 100) : 0 ]]%</small>
						</div>
					</div>
					<div v-if="sub_filter !== 'all' && (task.can_edit && cases_info.present_in_case || cases_info.permission.admin)" class="ct-sub-hint">
						<i class="fa-solid fa-arrow-down-1-9 me-1"></i>The order is kept here; switch to <a href="javascript:void(0)" @click="set_filter('all')">All</a> to reorder.
					</div>
					<div v-if="!shown.length" class="cl-none text-center py-3">[[ sub_filter === 'done' ? 'No subtask done yet' : 'Every subtask is done 🎉' ]]</div>
				</template>
				<div ref="sub_list" class="ct-sub-list">
				<template v-for="subtask in task.subtasks" :key="subtask.id">
					<div v-if="in_view(subtask)" class="ct-row ct-subtask" :class="{ 'is-done': subtask.completed }" :data-sid="subtask.id">
						<span v-if="can_drag" class="ct-sub-grip" title="Drag to reorder"><i class="fa-solid fa-grip-vertical"></i></span>
						<span class="ct-sub-num" :title="'Position ' + position(subtask) + ' in the order'">[[ position(subtask) ]]</span>
						<template v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">
							<input class="form-check-input mt-0" type="checkbox" :checked="subtask.completed" @click="complete_subtask(task, subtask.id, !subtask.completed)"/>
						</template>
						<i v-else :class="subtask.completed ? 'fa-regular fa-square-check' : 'fa-regular fa-square'"></i>
						<span class="ct-row-text">[[subtask.description]]</span>
						<div v-if="!subtask.completed && (task.can_edit && cases_info.present_in_case || cases_info.permission.admin)" class="ct-row-actions">
							<button class="ct-icon-btn" title="Edit subtask" data-bs-toggle="modal" :data-bs-target="'#edit_subtask_'+subtask.id"><i class="fa-solid fa-pen-to-square"></i></button>
							<template v-if="sub_filter === 'all'">
								<button class="ct-icon-btn" title="Move subtask up" @click="move_subtask(task,subtask,true)" :disabled="position(subtask) === 1"><i class="fa-solid fa-arrow-up"></i></button>
								<button class="ct-icon-btn" title="Move subtask down" @click="move_subtask(task,subtask,false)" :disabled="position(subtask) === task.subtasks.length"><i class="fa-solid fa-arrow-down"></i></button>
							</template>
							<button class="ct-icon-btn ct-icon-btn--danger" title="Delete subtask" @click="delete_subtask(task, subtask.id)"><i class="fa-solid fa-trash"></i></button>
						</div>
					</div>
					<!-- Modal edit subtask -->
					<div class="modal fade fi-modal" :id="'edit_subtask_'+subtask.id" tabindex="-1" aria-labelledby="edit_subtask_modal" aria-hidden="true">
						<div class="modal-dialog modal-lg">
							<div class="modal-content">
								<div class="modal-header">
									<span class="fi-modal-icon"><i class="fa-solid fa-pen"></i></span>
									<div class="fi-modal-heading">
									    <h1 class="modal-title" id="edit_subtask_modal">Edit subtask</h1>
									    <div class="fi-modal-sub">Change the text of this subtask</div>
									</div>
									<button class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
								</div>
								<div class="modal-body">
									<label class="fi-label" :for="'edit-subtask-'+subtask.id">Subtask</label>
									<textarea class="form-control" :value="subtask.description" :id="'edit-subtask-'+subtask.id" rows="3"/>
									<div class="text-danger small mt-1" :id="'edit-subtask-error-'+subtask.id"></div>
								</div>
								<div class="modal-footer">
									<button type="button" class="btn btn-outline-secondary" data-bs-dismiss="modal">Cancel</button>
									<button @click="edit_subtask(task, subtask.id)" class="btn btn-primary"><i class="fa-solid fa-floppy-disk me-1"></i> Save</button>
								</div>
							</div>
						</div>
					</div>
				</template>
				</div>
				<list_pager v-if="task.subtasks.length" :pager="sub_pager" noun="subtask"></list_pager>
			</div>
		</div>
	</div>

    <!-- Modal create subtask -->
    <div class="modal fade fi-modal" :id="'create_subtask_'+task.id" tabindex="-1" aria-labelledby="create_subtask_modal" aria-hidden="true">
        <div class="modal-dialog modal-lg">
            <div class="modal-content">
                <div class="modal-header">
                    <span class="fi-modal-icon"><i class="fa-solid fa-list-check"></i></span>
                    <div class="fi-modal-heading">
                        <h1 class="modal-title" id="create_subtask_modal">Create subtask</h1>
                        <div class="fi-modal-sub">A smaller step of this task</div>
                    </div>
                    <button class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
                </div>
                <div class="modal-body">
					<label class="fi-label" :for="'textarea-subtask-'+task.id">[[ multi_sub ? 'Subtasks (one per line)' : 'Subtask' ]]</label>
					<input v-if="!multi_sub" type="text" class="form-control" :id="'textarea-subtask-'+task.id" v-model="new_sub"
						   placeholder="e.g. Check the sign-in logs of the last 7 days" @keyup.enter="!creating && create_subtask(task)">
					<textarea v-else class="form-control" :id="'textarea-subtask-'+task.id" v-model="new_sub" rows="6"
							  placeholder="Check the sign-in logs&#10;Reset the password&#10;Remove the inbox rule"></textarea>
					<div class="text-danger small mt-1" :id="'textarea-subtask-error-'+task.id"></div>
					<div class="form-check form-switch mt-3">
						<input class="form-check-input" type="checkbox" role="switch" :id="'multi-subtask-'+task.id" :checked="multi_sub" @change="set_multi($event.target.checked)">
						<label class="form-check-label" :for="'multi-subtask-'+task.id">Several subtasks (one per line)</label>
					</div>
                </div>
                <div class="modal-footer">
                    <button type="button" class="btn btn-outline-secondary" data-bs-dismiss="modal">Cancel</button>
                    <button @click="create_subtask(task)" class="btn btn-primary" :disabled="creating || !new_sub_lines.length">
                        <span v-if="creating" class="spinner-border spinner-border-sm me-1"></span><i v-else class="fa-solid fa-plus me-1"></i>
                        [[ new_sub_lines.length > 1 ? 'Add ' + new_sub_lines.length + ' subtasks' : 'Add' ]]
                    </button>
                </div>
            </div>
        </div>
    </div>
    `
}
