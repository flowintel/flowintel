import { postWithCsrf } from '/static/js/csrf.js'
import { display_toast } from '/static/js/toaster.js'
import tabMain from './TaskComponent/tab-main.js'
import tabNote from './TaskComponent/tab-note.js'
import tabFile from './TaskComponent/tab-file.js'
import tabExternalRef from './TaskComponent/tab-external-ref.js'
import tabMispObjects from './TaskComponent/tab-misp-objects.js'
import tabInfo from './TaskComponent/tab-info.js'
import caseconnectors from './CaseConnectors.js'
import smart_render from '/static/js/components/smart-render.js'
import user_chip from '/static/js/components/user-chip.js'
import { truncateText, getTextColor, mapIcon } from '/static/js/utils.js'
import tag_badge from '/static/js/components/tag-badge.js'
import tag_fit from '/static/js/components/tag-fit.js'
import { isCompleteTaskDisabled, getCompleteTaskTooltip, touchTaskAndCaseLastModif } from './helpers.js'
import { confirmDelete } from '/static/js/confirm.js'
import { url_set, url_get, url_list, url_list_toggle } from './url_state.js'
const { ref, computed, nextTick } = Vue
export default {
	delimiters: ['[[', ']]'],
	emits: ['note-files-deleted', 'task-deleted'],
	props: {
		cases_info: Object,
		status_info: Object,
		users_in_case: Object,
		task: Object,
		key_loop: Number,
		open_closed: Object,
		all_connectors_list: Object,
		task_modules: Object,
		can_drag_reorder: {
			type: Boolean,
			default: true
		},
		// 'cards' (tile) or 'table' (compact row under the header row of case_view.html)
		view: { type: String, default: 'cards' },
	},
	directives: { 'tag-fit': tag_fit },
	components: {
		tag_badge,
		tabMain,
		tabNote,
		tabFile,
		tabExternalRef,
		tabMispObjects,
		tabInfo,
		caseconnectors,
		smart_render,
		user_chip
	},
	setup(props) {
		// Variables part
		let is_mounted = false		// Boolean use to know if the app is mount to initialize mermaid
		const selected_tab = ref("main")

		const module_loader = ref(false)
		const task_instances_selected = ref([])
		const task_module_selected = ref()
		const expandedTasks = ref({});

		async function complete_task(task) {
			// Complete a task
			const res = await postWithCsrf('/case/complete_task/' + task.id)
			if (await res.status == 200) {
				if (task.completed) {
					props.open_closed["open"] += 1
					props.open_closed["closed"] -= 1
				} else {
					props.open_closed["closed"] += 1
					props.open_closed["open"] -= 1
				}
				touchTaskAndCaseLastModif(task, props.cases_info)
				task.completed = !task.completed
				let status = task.status_id
				if (props.status_info.status.find(s => s.id === task.status_id)?.name == 'Finished') {
					for (let i in props.status_info.status) {
						if (props.status_info.status[i].name == 'Created')
							task.status_id = props.status_info.status[i].id
					}
					if (task.status_id == status)
						task.status_id = 1

				} else {
					for (let i in props.status_info.status) {
						if (props.status_info.status[i].name == 'Finished') {
							task.status_id = props.status_info.status[i].id
							break
						}
					}
				}
				let index = props.cases_info.tasks.indexOf(task)
				// After toggling, if task is completed remove it from current list,
				// if revived remove from closed list or insert into open list.
				if (task.completed) {
					if (index > -1) props.cases_info.tasks.splice(index, 1)
				} else {
					if (index > -1) {
						// remove revived task from this list
						props.cases_info.tasks.splice(index, 1)
					} else {
						// ensure revived task is visible
						props.cases_info.tasks.unshift(task)
					}
					// If the case itself was marked completed, update its UI state to created
					if (props.cases_info.case && props.cases_info.case.completed) {
						props.cases_info.case.completed = false
						const created = props.status_info.status.find(s => s.name === 'Created')
						if (created) props.cases_info.case.status_id = created.id
						props.cases_info.case.finish_date = null
					}
				}
			}
			await display_toast(res)
		}


		function present_user_in_task(task_user_list, user) {
			// Check if user is already assign
			let index = -1

			for (let i = 0; i < task_user_list.length; i++) {
				if (task_user_list[i].id == user.id)
					index = i
			}
			return index
		}

		async function remove_assign_task(task, current_user) {
			const ok = await confirmDelete({
				title: 'Remove your assignment?',
				message: 'Are you sure you want to remove yourself from this task?',
				confirmText: 'Remove'
			})
			if (!ok) return
			// Remove current user from assignment to the task
			const res = await postWithCsrf('/case/' + task.case_id + '/remove_assignment/' + task.id)

			if (await res.status == 200) {
				touchTaskAndCaseLastModif(task, props.cases_info)
				task.is_current_user_assigned = false

				let index = -1

				for (let i = 0; i < task.users.length; i++) {
					if (task.users[i].id == current_user.id)
						index = i
				}

				if (index > -1)
					task.users.splice(index, 1)
			}
			await display_toast(res)
		}

		async function take_task(task, current_user) {
			// Assign the task to the current user
			const res = await postWithCsrf('/case/' + task.case_id + '/take_task/' + task.id)

			if (await res.status == 200) {
				touchTaskAndCaseLastModif(task, props.cases_info)
				task.is_current_user_assigned = true
				task.users.push(current_user)
			}
			await display_toast(res)
		}



		// Utils function
		function formatNow(dt) {
			return dayjs.utc(dt).from(dayjs.utc())
		}

		function endOf(dt) {
			return dayjs.utc(dt).endOf().from(dayjs.utc())
		}


		async function select_tab_task(tab_name) {
			url_set('task_tab_' + props.task.id, tab_name, 'main')
			if (tab_name == 'main') {
				selected_tab.value = 'main'
				if (!document.getElementById("tab-task-main-" + props.task.id).classList.contains("active")) {
					document.getElementById("tab-task-main-" + props.task.id).classList.add("active")
					document.getElementById("tab-task-notes-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-files-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-external-ref-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-misp-objects-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-info-" + props.task.id).classList.remove("active")
				}
			} else if (tab_name == 'notes') {
				selected_tab.value = 'notes'
				if (!document.getElementById("tab-task-notes-" + props.task.id).classList.contains("active")) {
					document.getElementById("tab-task-notes-" + props.task.id).classList.add("active")
					document.getElementById("tab-task-main-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-files-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-external-ref-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-misp-objects-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-info-" + props.task.id).classList.remove("active")
				}
			} else if (tab_name == 'files') {
				selected_tab.value = 'files'
				if (!document.getElementById("tab-task-files-" + props.task.id).classList.contains("active")) {
					document.getElementById("tab-task-files-" + props.task.id).classList.add("active")
					document.getElementById("tab-task-main-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-notes-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-external-ref-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-misp-objects-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-info-" + props.task.id).classList.remove("active")
				}
			} else if (tab_name == 'external-ref') {
				selected_tab.value = 'external-ref'
				if (!document.getElementById("tab-task-external-ref-" + props.task.id).classList.contains("active")) {
					document.getElementById("tab-task-external-ref-" + props.task.id).classList.add("active")
					document.getElementById("tab-task-main-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-notes-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-files-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-misp-objects-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-info-" + props.task.id).classList.remove("active")
				}
			} else if (tab_name == 'misp-objects') {
				selected_tab.value = 'misp-objects'
				if (!document.getElementById("tab-task-misp-objects-" + props.task.id).classList.contains("active")) {
					document.getElementById("tab-task-misp-objects-" + props.task.id).classList.add("active")
					document.getElementById("tab-task-main-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-notes-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-files-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-external-ref-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-info-" + props.task.id).classList.remove("active")
				}
			} else if (tab_name == 'info') {
				selected_tab.value = 'info'
				if (!document.getElementById("tab-task-info-" + props.task.id).classList.contains("active")) {
					document.getElementById("tab-task-info-" + props.task.id).classList.add("active")
					document.getElementById("tab-task-main-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-notes-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-files-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-external-ref-" + props.task.id).classList.remove("active")
					document.getElementById("tab-task-misp-objects-" + props.task.id).classList.remove("active")
				}
			}

		}

		// Opens the Calendar panel of the case on this task (case_view.html listens)
		function see_in_calendar(task) {
			window.dispatchEvent(new CustomEvent('calendar-focus-task', { detail: { task: task.id } }))
		}

		function toggleCollapse(id) {
			const collapseEl = document.getElementById('collapse' + id);
			const collapse = bootstrap.Collapse.getOrCreateInstance(collapseEl);
			collapse.toggle();
		}


		// Vue function
		// Open/closed state and tab of the task kept in the URL (url_state.js)
		// Focus mode: the task full screen above the page (Escape, the button or the backdrop to leave)
		const is_focus = ref(false)
		function on_focus_key(e) {
			if (e.key !== 'Escape' || !is_focus.value) return
			if (document.querySelector('.modal.show')) return		// Escape closes the modal first
			toggle_focus(false)
		}
		function on_focus_backdrop(e) {
			if (is_focus.value && e.target === document.getElementById('ct-focus-backdrop')) toggle_focus(false)
		}
		function toggle_focus(force) {
			const el = document.getElementById('task-' + props.task.id)
			if (!el) return
			const on = typeof force === 'boolean' ? force : !is_focus.value
			is_focus.value = on
			el.classList.toggle('is-focus', on)
			document.body.classList.toggle('ct-focus-open', on)
			let bd = document.getElementById('ct-focus-backdrop')
			if (on) {
				if (!bd) {
					bd = document.createElement('div')
					bd.id = 'ct-focus-backdrop'
					document.body.appendChild(bd)
				}
				bd.addEventListener('click', on_focus_backdrop)
				document.addEventListener('keydown', on_focus_key)
				// open the task panel if it is closed
				const collapseEl = document.getElementById('collapse' + props.task.id)
				if (collapseEl && !collapseEl.classList.contains('show')) bootstrap.Collapse.getOrCreateInstance(collapseEl, { toggle: false }).show()
				el.scrollTop = 0
			} else {
				bd?.removeEventListener('click', on_focus_backdrop)
				bd?.remove()
				document.removeEventListener('keydown', on_focus_key)
				Vue.nextTick(() => el.scrollIntoView({ block: 'nearest' }))
			}
		}
		Vue.onBeforeUnmount(() => { if (is_focus.value) toggle_focus(false) })

		let skip_scroll = false
		function scroll_to_me() {
			const el = document.getElementById('task-' + props.task.id)
			if (!el) return
			// already well in view (header near the top): don't move the page
			const top = el.getBoundingClientRect().top
			if (top >= 0 && top < window.innerHeight * 0.25) return
			el.scrollIntoView({ behavior: 'smooth', block: 'start' })
		}
		function on_task_shown(e) {
			if (e.target.id !== 'collapse' + props.task.id) return
			url_list_toggle('task', props.task.id, true)
			if (skip_scroll) { skip_scroll = false; return }
			if (location.hash === '#task-' + props.task.id) return	// case_view scrolls for #task-<id>
			scroll_to_me()
		}
		function on_task_hidden(e) {
			if (e.target.id !== 'collapse' + props.task.id) return
			url_list_toggle('task', props.task.id, false)
			// A closed task reopens on its main tab
			select_tab_task('main')
		}

		Vue.onMounted(async () => {
			// select2_change(props.task.id)
			is_mounted = true

			const collapseEl = document.getElementById('collapse' + props.task.id)
			if (collapseEl) {
				collapseEl.addEventListener('shown.bs.collapse', on_task_shown)
				collapseEl.addEventListener('hidden.bs.collapse', on_task_hidden)
				if (url_list('task').includes(String(props.task.id)) && !url_list('hide').includes('tasks')) {
					// several tasks open in the URL: only the first one brings the page to it
					skip_scroll = url_list('task')[0] !== String(props.task.id)
					bootstrap.Collapse.getOrCreateInstance(collapseEl, { toggle: false }).show()
					const saved_tab = url_get('task_tab_' + props.task.id)
					if (saved_tab) {
						await Vue.nextTick()
						select_tab_task(saved_tab)
					}
				}
			}

			// Listen for newly created standalone attributes and update task link list
			window.addEventListener('misp-attribute-created', on_misp_attribute_created)
			window.addEventListener('misp-attribute-deleted', on_misp_attribute_deleted)

		})
		Vue.onUpdated(() => {
			// do not initialize mermaid before the page is mounted
			if (is_mounted) {
				$('#task_modules_select_' + props.task.id).on('change.select2', function (e) {
					if ($(this).select2('data').map(item => item.id)[0] == "None") {
						task_module_selected.value = []
					} else {
						fetch_module_selected($(this).select2('data').map(item => item.id))
					}
				})
			}
		})


		// Handle newly created standalone attributes globally for this task
		Vue.onBeforeUnmount(() => {
			try { window.removeEventListener('misp-attribute-created', on_misp_attribute_created) } catch(e) {}
			try { window.removeEventListener('misp-attribute-deleted', on_misp_attribute_deleted) } catch(e) {}
		})

		function on_misp_attribute_created(e) {
			try {
				const attr = e && e.detail && e.detail.attribute
				const task_ids = e && e.detail && e.detail.task_ids ? e.detail.task_ids : []
				if (!attr || !task_ids || !Array.isArray(task_ids)) return
				const tid = props.task.id
				if (task_ids.map(x => parseInt(x)).includes(parseInt(tid))) {
					if (!props.task.misp_attribute_links) props.task.misp_attribute_links = []
					props.task.misp_attribute_links.push({
						"misp_attribute_id": attr.id,
						"misp_attribute_value": attr.value,
						"misp_attribute_type": attr.type,
						"misp_attribute_object_relation": attr.object_relation || null
					})
				}
			} catch (e) {}
		}

		function on_misp_attribute_deleted(e) {
			try {
				const aid = e && e.detail && e.detail.attribute_id
				const task_ids = e && e.detail && e.detail.task_ids ? e.detail.task_ids : []
				if (!aid) return
				const tid = props.task.id
				if (!task_ids || !Array.isArray(task_ids)) return
				if (task_ids.map(x => parseInt(x)).includes(parseInt(tid))) {
					if (!props.task.misp_attribute_links) return
					const idx = props.task.misp_attribute_links.findIndex(l => parseInt(l.misp_attribute_id) === parseInt(aid))
					if (idx > -1) props.task.misp_attribute_links.splice(idx, 1)
				}
			} catch (e) {}
		}

		const can_use_connectors = computed(() => {
			if (!props.cases_info) return false
			const permission = props.cases_info.permission
			if (permission && permission.admin) return true
			if (permission && permission.misp_editor) return true
			return false
		})

		const can_reorder = computed(() => {
			if (!props.cases_info) return false
			const permission = props.cases_info.permission
			if (permission && permission.read_only) return false
			if (permission && permission.admin) return true
			return !!props.cases_info.present_in_case
		})

		const STATUS_ICONS = {
			'Created': 'fa-solid fa-plus', 'Ongoing': 'fa-solid fa-play', 'Recurring': 'fa-solid fa-repeat',
			'Unavailable': 'fa-solid fa-ban', 'Rejected': 'fa-solid fa-xmark', 'Finished': 'fa-solid fa-flag-checkered',
			'Requested': 'fa-solid fa-inbox', 'Approved': 'fa-solid fa-check', 'Request Review': 'fa-solid fa-eye',
		}
		// Status pill (same look as the case and assignment lists)
		const task_status = computed(() => {
			const s = props.status_info?.status?.find(s => s.id === props.task.status_id)
			const name = s?.name || ''
			return { name, style: s?.bootstrap_style || 'secondary', icon: STATUS_ICONS[name] || 'fa-solid fa-circle' }
		})
		// Deadline colour: late (red) / within 7 days (orange)
		const task_due = computed(() => {
			const t = props.task
			if (!t.deadline) return { state: '', title: '' }
			const d = dayjs.utc(t.deadline)
			const days = d.startOf('day').diff(dayjs.utc().startOf('day'), 'day')
			let state = ''
			if (!t.completed) {
				if (days < 0 || (days === 0 && d.isBefore(dayjs.utc()))) state = 'is-late'
				else if (days <= 7) state = 'is-soon'
			}
			return { state, title: 'Deadline: ' + t.deadline + (state === 'is-late' ? ' (overdue)' : state === 'is-soon' ? ' (less than 7 days)' : '') }
		})
		// every tag of the task, for the title (hover) of the Tags cell of the table
		const all_tags_title = computed(() => {
			const t = props.task
			const names = [
				...(t.custom_tags || []).map(x => x.name),
				...(t.tags || []).map(x => x.name),
				...(t.galaxies || []).map(x => x.name),
				...(t.clusters || []).map(x => x.tag || x.name),
			]
			return names.length ? names.join('\n') : 'No tag'
		})
		const has_tags = computed(() => ['custom_tags', 'tags', 'galaxies', 'clusters'].some(k => props.task[k] && props.task[k].length))

		// open subtasks shown on the card: the first 15, then "View N more"
		const SUBTASKS_SHOWN = 15
		const show_all_subtasks = ref(false)
		const open_subtasks = computed(() => (props.task.subtasks || []).filter(s => !s.completed))

		return {
			all_tags_title,
			SUBTASKS_SHOWN, show_all_subtasks, open_subtasks,
			is_focus,
			toggle_focus,
			task_status,
			task_due,
			has_tags,
			can_use_connectors,
			can_reorder,
			getTextColor,
			mapIcon,
			module_loader,
			task_instances_selected,
			task_module_selected,
			selected_tab,
			see_in_calendar,
			expandedTasks,

			take_task,
			remove_assign_task,
			complete_task,
			isCompleteTaskDisabled,
			getCompleteTaskTooltip,
			formatNow,
			endOf,
			present_user_in_task,

			select_tab_task,
			truncateText,
			toggleCollapse
		}
	},
	template: `
	<!-- Table mode: one compact row (same data and actions as the card). Focus mode always uses the card head. -->
	<div v-if="view === 'table' && !is_focus" class="ct-trow" :class="{ 'is-completed': task.completed }" role="button" tabindex="0"
		 :aria-controls="'collapse'+task.id" @click="toggleCollapse(task.id)" @keydown.enter.self="toggleCollapse(task.id)">
		<button v-if="is_focus" type="button" class="btn-close ct-focus-close" @click.stop="toggle_focus(false)" aria-label="Close focus mode" title="Close (Esc)"></button>
		<span class="ct-tcell-grip">
			<span v-if="!task.completed && can_reorder && can_drag_reorder" class="task-drag-handle" title="Drag to reorder" @click.stop><i class="fa-solid fa-grip-vertical"></i></span>
		</span>
		<span class="cl-id ct-num">#[[ key_loop + 1 ]]</span>
		<span class="ct-tcell-title">
			<i class="fa-solid fa-angle-right ct-chevron"></i>
			<span class="ct-title">[[ task.title ]]</span>
			<small v-if="open_subtasks.length || task.subtasks.length" class="ct-tcell-sub" :title="(task.subtasks.length - open_subtasks.length) + ' of ' + task.subtasks.length + ' subtasks done'">
				<i class="fa-regular fa-square-check"></i>[[ task.subtasks.length - open_subtasks.length ]]/[[ task.subtasks.length ]]
			</small>
		</span>
		<span><span v-if="status_info" :class="['cl-status', 'cl-status--' + task_status.style]"><i :class="task_status.icon"></i>[[ task_status.name ]]</span></span>
		<span class="ct-hide-md ct-tcell-tags" :title="all_tags_title">
			<span v-if="has_tags" class="tg-row tg-fit" v-tag-fit="{ popover: true, title: 'Tags' }">
				<tag_badge v-for="t in task.custom_tags" kind="custom" :label="t.name" :color="t.color" :icon-class="t.icon"></tag_badge>
				<tag_badge v-for="t in task.tags" kind="taxonomy" :label="t.name" :color="t.color" :title="t.description || t.name"></tag_badge>
				<tag_badge v-for="c in task.clusters" kind="cluster" :label="c.tag" :icon-name="c.icon" :title="c.description || c.tag" :meta="c.meta || ''"></tag_badge>
			</span>
			<span v-else class="cl-none">—</span>
		</span>
		<span class="ct-tcell-users ct-hide-sm" :title="task.users.map(u => ((u.first_name || '') + ' ' + (u.last_name || '')).trim()).join(', ') || 'No one assigned'">
			<span v-if="task.users.length" class="ma-users tg-fit" v-tag-fit="{ popover: true, title: 'Assignees' }">
				<user_chip v-for="user in task.users" :key="user.id" :user="user" size="sm"></user_chip>
			</span>
			<span v-else class="cl-none">—</span>
		</span>
		<span class="ct-hide-sm">
			<span v-if="task.deadline" :class="['cl-deadline', task_due.state]" :title="task_due.title"><i class="fa-solid fa-hourglass-half"></i>[[ endOf(task.deadline) ]]</span>
			<span v-else class="cl-none">—</span>
		</span>
		<span class="ct-hide-md cl-counts">
			<span title="Notes"><i class="fa-solid fa-note-sticky"></i>[[ task.notes ? task.notes.length : 0 ]]</span>
			<span title="Files"><i class="fa-solid fa-file-lines"></i>[[ task.files ? task.files.length : 0 ]]</span>
			<span title="MISP objects and attributes"><i class="misp-icon misp-icon-object misp-simple"></i>[[ (task.misp_object_links ? task.misp_object_links.length : 0) + (task.misp_attribute_links ? task.misp_attribute_links.length : 0) ]]</span>
		</span>
		<span class="ct-hide-md cl-none" :title="'Changed: ' + task.last_modif">[[ formatNow(task.last_modif) ]]</span>
		<span class="ct-actions" @click.stop @keydown.stop>
			<template v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">
				<span v-if="task.completed" title="Revive the task" class="d-inline-block">
					<button class="ct-icon-btn ct-act ct-act--revive" @click="complete_task(task)"><i class="fa-solid fa-backward fa-fw"></i></button>
				</span>
				<span v-else :title="getCompleteTaskTooltip(task, cases_info, status_info)" class="d-inline-block">
					<button class="ct-icon-btn ct-act ct-act--done" @click="complete_task(task)" :disabled="isCompleteTaskDisabled(task, cases_info, status_info)" style="pointer-events: auto;"><i class="fa-solid fa-check fa-fw"></i></button>
				</span>
				<button v-if="!task.is_current_user_assigned" class="ct-icon-btn ct-act ct-act--assign" @click="take_task(task, cases_info.current_user)" title="Be assigned to the task"><i class="fa-solid fa-hand fa-fw"></i></button>
				<button v-else class="ct-icon-btn ct-act ct-act--assign" @click="remove_assign_task(task, cases_info.current_user)" title="Remove the assignment"><i class="fa-solid fa-handshake-slash fa-fw"></i></button>
				<a class="ct-icon-btn ct-act ct-act--edit" :href="'/case/'+cases_info.case.id+'/edit_task/'+task.id" title="Edit the task"><i class="fa-solid fa-pen-to-square fa-fw"></i></a>
			</template>
			<button class="ct-icon-btn ct-act ct-act--cal" @click="see_in_calendar(task)" title="See in the calendar"><i class="fa-solid fa-calendar-days fa-fw"></i></button>
			<button class="ct-icon-btn ct-act ct-act--focus" @click="toggle_focus()" :title="is_focus ? 'Leave focus mode (Esc)' : 'Focus: open the task full screen'"><i :class="is_focus ? 'fa-solid fa-compress fa-fw' : 'fa-solid fa-expand fa-fw'"></i></button>
		</span>
	</div>

	<div v-else class="ct-head" :class="{ 'is-completed': task.completed }">
		<button v-if="is_focus" type="button" class="btn-close ct-focus-close" @click.stop="toggle_focus(false)" aria-label="Close focus mode" title="Close (Esc)"></button>
		<div v-if="!task.completed && can_reorder && can_drag_reorder" class="task-drag-handle" title="Drag to reorder">
			<i class="fa-solid fa-grip-vertical"></i>
		</div>
		<div class="ct-main" role="button" tabindex="0" :aria-controls="'collapse'+task.id"
			@click="toggleCollapse(task.id)" @keydown.enter.self="toggleCollapse(task.id)">

			<div class="ct-title-row">
				<i class="fa-solid fa-angle-right ct-chevron"></i>
				<span class="cl-id ct-num">#[[ key_loop + 1 ]]</span>
				<span class="ct-title">[[ task.title ]]</span>
				<span v-if="status_info" :class="['cl-status', 'cl-status--' + task_status.style, 'ct-status']">
					<i :class="task_status.icon"></i>[[ task_status.name ]]
				</span>
			</div>

			<div class="ct-meta">
				<span :title="'Changed: ' + task.last_modif"><i class="fa-solid fa-arrows-rotate"></i>[[ formatNow(task.last_modif) ]]</span>
				<span v-if="task.deadline" :class="['cl-deadline', task_due.state]" :title="task_due.title"><i class="fa-solid fa-hourglass-half"></i>[[ endOf(task.deadline) ]]</span>
				<span v-else class="cl-none"><i class="fa-solid fa-hourglass"></i>No deadline</span>
				<span class="cl-counts ct-counts">
					<span title="Files"><i class="fa-solid fa-file-lines"></i>[[ task.files ? task.files.length : 0 ]]</span>
					<span title="Notes"><i class="fa-solid fa-note-sticky"></i>[[ task.notes ? task.notes.length : 0 ]]</span>
					<span title="Linked MISP-Objects"><i class="misp-icon misp-icon-object misp-simple"></i>[[ task.misp_object_links.length ? task.misp_object_links.length : 0 ]]</span>
					<span title="Linked standalone MISP-Attributes"><i class="misp-icon misp-icon-attribute misp-simple"></i>[[ task.misp_attribute_links ? task.misp_attribute_links.length : 0 ]]</span>
					<span title="Urls/Tools"><i class="fa-solid fa-link"></i>[[ task.urls_tools ? task.urls_tools.length : 0 ]]</span>
				</span>
			</div>

			<div class="ct-desc">
				<template v-if="task.description">
					<template v-if="task.description.length > 300">
						<div class="position-relative w-100">
							<button type="button" class="ct-icon-btn float-end ms-2"
								@click.stop.prevent="expandedTasks[task.id] = !expandedTasks[task.id];"
								:title="expandedTasks[task.id] ? 'Show less' : 'See the full description'">
								<i :class="['fa-solid', expandedTasks[task.id] ? 'fa-chevron-up' : 'fa-chevron-down']"></i>
							</button>
							<smart_render :code="expandedTasks[task.id] ? task.description : truncateText(task.description)" language="markdown"></smart_render>
						</div>
					</template>
					<template v-else>
						<smart_render :code="task.description" language="markdown" class="w-100"></smart_render>
					</template>
				</template>
				<span v-else class="cl-none fst-italic">No description</span>
			</div>

			<div v-if="has_tags" class="tg-row">
				<tag_badge v-for="t in task.custom_tags" kind="custom" :label="t.name" :color="t.color" :icon-class="t.icon"></tag_badge>
				<tag_badge v-for="t in task.tags" kind="taxonomy" :label="t.name" :color="t.color" :title="t.description || t.name"></tag_badge>
				<tag_badge v-for="g in task.galaxies" kind="galaxy" :label="g.name" :icon-name="g.icon" :title="g.description || g.name"></tag_badge>
				<tag_badge v-for="c in task.clusters" kind="cluster" :label="c.tag" :icon-name="c.icon" :title="c.description || c.tag" :meta="c.meta || ''"></tag_badge>
			</div>

			<ul v-if="task.subtasks.length && task.nb_open_subtasks > 0" class="ma-subtasks ct-subtasks">
				<li class="ct-subtasks-label">Subtasks</li>
				<li v-for="subtask in (show_all_subtasks ? open_subtasks : open_subtasks.slice(0, SUBTASKS_SHOWN))" :key="subtask.id">
					<i class="fa-regular fa-square"></i><span class="ma-subtask-text">[[ subtask.description ]]</span>
				</li>
				<li v-if="open_subtasks.length > SUBTASKS_SHOWN" class="ct-subtasks-more">
					<button type="button" @click.stop="show_all_subtasks = !show_all_subtasks">
						<template v-if="show_all_subtasks"><i class="fa-solid fa-chevron-up"></i> Show less</template>
						<template v-else><i class="fa-solid fa-chevron-down"></i> View [[ open_subtasks.length - SUBTASKS_SHOWN ]] more subtask<span v-if="open_subtasks.length - SUBTASKS_SHOWN > 1">s</span></template>
					</button>
				</li>
			</ul>

			<div class="ct-foot">
				<div v-if="task.users.length" class="ma-users">
					<user_chip v-for="user in task.users" :key="user.id" :user="user" size="sm"></user_chip>
				</div>
				<span v-else class="cl-none"><i class="fa-solid fa-user-slash me-1"></i>No user assigned</span>

				<div class="ct-actions" @click.stop @keydown.stop>
					<template v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">
						<span v-if="task.completed" title="Revive the task" class="d-inline-block">
							<button class="ct-icon-btn ct-act ct-act--revive" @click="complete_task(task)"><i class="fa-solid fa-backward fa-fw"></i></button>
						</span>
						<span v-else :title="getCompleteTaskTooltip(task, cases_info, status_info)" class="d-inline-block">
							<button class="ct-icon-btn ct-act ct-act--done" @click="complete_task(task)"
								:disabled="isCompleteTaskDisabled(task, cases_info, status_info)" style="pointer-events: auto;">
								<i class="fa-solid fa-check fa-fw"></i>
							</button>
						</span>
						<button v-if="!task.is_current_user_assigned" class="ct-icon-btn ct-act ct-act--assign"
							@click="take_task(task, cases_info.current_user)" title="Be assigned to the task">
							<i class="fa-solid fa-hand fa-fw"></i>
						</button>
						<button v-else class="ct-icon-btn ct-act ct-act--assign"
							@click="remove_assign_task(task, cases_info.current_user)" title="Remove the assignment">
							<i class="fa-solid fa-handshake-slash fa-fw"></i>
						</button>
						<a class="ct-icon-btn ct-act ct-act--edit" :href="'/case/'+cases_info.case.id+'/edit_task/'+task.id" title="Edit the task">
							<i class="fa-solid fa-pen-to-square fa-fw"></i>
						</a>
					</template>
					<button class="ct-icon-btn ct-act ct-act--cal" @click="see_in_calendar(task)" title="See in the calendar">
						<i class="fa-solid fa-calendar-days fa-fw"></i>
					</button>
					<button class="ct-icon-btn ct-act ct-act--focus" @click="toggle_focus()" :title="is_focus ? 'Leave focus mode (Esc)' : 'Focus: open the task full screen'">
						<i :class="is_focus ? 'fa-solid fa-compress fa-fw' : 'fa-solid fa-expand fa-fw'"></i>
					</button>
				</div>
			</div>
		</div>
	</div>

	<!-- Collapse Part -->
	<div class="collapse" :id="'collapse'+task.id">
		<div class="task-panel ct-panel">

			<ul class="nav nav-tabs ct-tabs">
				<li class="nav-item">
					<button class="nav-link active" :id="'tab-task-main-'+task.id" aria-current="page" @click="select_tab_task('main')">
						<i class="fa-solid fa-house fa-sm me-1"></i><span class="section-title">Main</span>
					</button>
				</li>
				<li class="nav-item">
					<button class="nav-link" :id="'tab-task-notes-'+task.id" @click="select_tab_task('notes')">
					<i class="fa-solid fa-note-sticky fa-sm me-1"></i><span class="section-title">Notes<template v-if="task.notes.length"> ([[ task.notes.length ]])</template></span>
					</button>
				</li>
				<li class="nav-item">
					<button class="nav-link" :id="'tab-task-files-'+task.id" @click="select_tab_task('files')">
					<i class="fa-solid fa-file fa-sm me-1"></i><span class="section-title">Files<template v-if="task.files.length"> ([[ task.files.length ]])</template></span>
					</button>
				</li>
				<li class="nav-item">
					<button class="nav-link" :id="'tab-task-external-ref-'+task.id" @click="select_tab_task('external-ref')">
					<i class="fa-solid fa-link fa-sm me-1"></i><span class="section-title">External references<template v-if="task.external_references && task.external_references.length"> ([[ task.external_references.length ]])</template></span>
					</button>
				</li>
				<li class="nav-item">
					<button class="nav-link" :id="'tab-task-misp-objects-'+task.id" @click="select_tab_task('misp-objects')">
					<i class="misp-icon misp-icon-misp misp-simple me-1"></i><span class="section-title">MISP Links<template v-if="(task.misp_object_links && task.misp_object_links.length) || (task.misp_attribute_links && task.misp_attribute_links.length)"> ([[ (task.misp_object_links ? task.misp_object_links.length : 0) + (task.misp_attribute_links ? task.misp_attribute_links.length : 0) ]])</template></span>
					</button>
				</li>
				<li class="nav-item">
					<button class="nav-link" :id="'tab-task-info-'+task.id" @click="select_tab_task('info')">
						<i class="fa-solid fa-circle-info fa-sm me-1"></i><span class="section-title">Info</span>
					</button>
				</li>
			</ul>

			<template v-if="selected_tab == 'main'">
				<tabMain :view="view === 'table' && !is_focus ? 'table' : 'cards'"
					 :cases_info="cases_info" 
					 :users_in_case="users_in_case" 
					 :status_info="status_info" 
					 :task="task"
					 :task_modules="task_modules"
					 :open_closed="open_closed"
					 @task-deleted="$emit('task-deleted', $event)">
				</tabMain>
			</template>

			<template v-else-if="selected_tab == 'notes'">
				<tabNote :cases_info="cases_info" :task="task"
					 @note-files-deleted="$emit('note-files-deleted', $event)">
				</tabNote>
			</template>

			<template v-else-if="selected_tab == 'files'">
				<tabFile :cases_info="cases_info" :task="task"></tabFile>
			</template>

			<template v-else-if="selected_tab == 'external-ref'">
				<tabExternalRef :cases_info="cases_info" :task="task"></tabExternalRef>
			</template>

			<template v-else-if="selected_tab == 'misp-objects'">
				<tabMispObjects :cases_info="cases_info" :task="task"></tabMispObjects>
			</template>

			<template v-else-if="selected_tab == 'info'">
				<tabInfo :task="task"></tabInfo>
			</template>
		</div>
	</div>
	`
}
