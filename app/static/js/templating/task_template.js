import { postWithCsrf } from '/static/js/csrf.js'
import { display_toast, create_message } from '../toaster.js'
import TaskUrlTool from '../case/TaskComponent/TaskUrlTool.js'
import { truncateText, getTextColor, mapIcon } from '/static/js/utils.js'
import tag_badge from '/static/js/components/tag-badge.js'
import { closeConfirmationModal, confirmDelete } from '/static/js/confirm.js'
import smart_editor from '/static/js/components/smart-editor.js'
import smart_render from '/static/js/components/smart-render.js'
import empty_state from '/static/js/components/empty_state.js'
const { ref } = Vue
export default {
	delimiters: ['[[', ']]'],
	components: {
		tag_badge,
		TaskUrlTool,
		smart_editor,
		smart_render,
		empty_state
	},
	props: {
		templates_list: Object,
		template: Object,
		key_loop: Number,
		task_in_case: Boolean,
		case_id: Number
	},
	emits: ['deleted'],
	setup(props, { emit }) {
		const can_manage_templates = window.can_manage_templates || false
		
		// Needed for TaskUrlTool component
		const cases_info = {
			"permission": { 
				"read_only": !can_manage_templates, 
				"admin": window.is_admin || false 
			},
			"present_in_case": true
		}

		const expandedTasks = ref({});
		const task_template_usage = ref({});
		const task_template_usage_loading = ref({});
		const edit_mode = ref(-1)
		const selected_tab = ref('main')
		const nb_open_subtasks = () => props.template.subtasks.filter(s => !s.completed).length
		const has_tags = () => !!((props.template.custom_tags || []).length || (props.template.tags || []).length ||
			(props.template.galaxies || []).length || (props.template.clusters || []).length)
		const note_editor_render = ref([])
		const dayjs = window.dayjs

		// Initialize reactive refs and note data
		if (props.template.notes && props.template.notes.length) {
			for (let i in props.template.notes) {
				note_editor_render.value[i] = props.template.notes[i].note		// If this template has notes
			}
		} else {
			note_editor_render.value[0] = ""
		}


		async function add_notes_task() {
			// Create a new empty note in the task
			const res = await postWithCsrf('/templating/task/' + props.template.id + '/create_note')

			if (await res.status == 200) {
				let loc = await res.json()
				props.template.notes.push(loc["note"])
				let key = props.template.notes.length - 1
				note_editor_render.value[key] = ""
			}
		}

		async function delete_note(template, note_id, key) {
			const ok = await confirmDelete({
				title: 'Delete note?',
				message: 'Are you sure you want to delete this note? This cannot be undone.'
			})
			if (!ok) return
			// Delete a note of the task
			const res = await postWithCsrf('/templating/task/' + template.id + '/delete_note?note_id=' + note_id)

			if (await res.status == 200) {
				props.template.notes.splice(key, 1);
			}
			display_toast(res)
		}

		async function delete_task(template) {
			const res = await fetch("/templating/delete_task/" + template.id, {
				method: 'POST',
				headers: {'X-CSRFToken': $('#csrf_token').val()}
			})
			if (res.ok) {
				await closeConfirmationModal(document.getElementById('delete_task_template_modal_' + template.id))
				if (props.task_in_case) {
					const index = props.templates_list.indexOf(template)
					if (index !== -1) props.templates_list.splice(index, 1)
				} else {
					emit('deleted')
				}
			}
			display_toast(res)
		}

		async function load_task_template_usage(template) {
			if (task_template_usage.value[template.id]) return

			task_template_usage_loading.value[template.id] = true
			try {
				const res = await fetch('/templating/task/' + template.id + '/case_templates')
				if (res.status == 200) {
					const loc = await res.json()
					task_template_usage.value[template.id] = loc.case_templates || []
				} else {
					task_template_usage.value[template.id] = []
					display_toast(res)
				}
			} finally {
				task_template_usage_loading.value[template.id] = false
			}
		}

		function get_task_template_usage(template) {
			return task_template_usage.value[template.id] || []
		}

		function is_task_template_usage_loading(template) {
			return !!task_template_usage_loading.value[template.id]
		}

		function is_task_template_used(template) {
			return get_task_template_usage(template).length > 0
		}

		async function remove_task(template, template_array) {
			const res = await postWithCsrf("/templating/case/" + props.case_id + "/remove_task/" + template.id)
			if (await res.status == 200) {
				let index = template_array.indexOf(template)
				if (index > -1)
					template_array.splice(index, 1)
			}
			display_toast(res)
		}


		async function edit_note(template, note_id, key) {
			edit_mode.value = note_id

			const res = await fetch('/templating/task/' + template.id + '/get_note?note_id=' + note_id)
			let loc = await res.json()
			template.notes[key].note = loc["notes"]
			note_editor_render.value[key] = loc["notes"]
		}

		async function modif_note(template, note_id, key) {
			let notes_loc = note_editor_render.value[key] ?? ''
			if (notes_loc.trim().length == 0) {
				notes_loc = notes_loc.trim()
			}
			const res_msg = await fetch(
				'/templating/task/' + template.id + '/modif_note?note_id=' + note_id, {
				headers: { "X-CSRFToken": $("#csrf_token").val(), "Content-Type": "application/json" },
				method: "POST",
				body: JSON.stringify({ "notes": notes_loc })
			}
			)

			if (await res_msg.status == 200) {
				let loc = await res_msg.json()
				edit_mode.value = -1
				template.last_modif = Date.now()
				if (note_id == -1) {
					note_id = loc["note"]["id"]
					template.notes.push(loc["note"])
				} else {
					template.notes[key].note = notes_loc
				}

				if (!notes_loc) {
					note_editor_render.value[key] = "\n\n"
				}
			} else {
				display_toast(res_msg)
			}
		}


		function formatNow(dt) {
			return dayjs.utc(dt).from(dayjs.utc())
		}

		function endOf(dt) {
			return dayjs.utc(dt).endOf().from(dayjs.utc())
		}

		async function create_subtask(task) {
			$("#create-subtask-error-" + task.id).text("")
			let description = $("#create-subtask-" + task.id).val()
			if (!description) {
				$("#create-subtask-error-" + task.id).text("Cannot be empty...").css("color", "brown")
				return
			}

			const res = await fetch("/templating/task/" + task.id + "/create_subtask", {
				method: "POST",
				headers: {
					"X-CSRFToken": $("#csrf_token").val(), "Content-Type": "application/json"
				},
				body: JSON.stringify({
					"description": description
				})
			});
			if (await res.status == 200) {
				let loc = await res.json()
				task.subtasks.push({ "id": loc["id"], "description": description, "task_id": task.id, "completed": false })
				$("#create-subtask-" + task.id).val("")
				$("#create_subtask_" + task.id).modal("hide")
				create_message("Subtask created", "success-subtle")
			} else {
				await display_toast(res)
			}
		}

		async function edit_subtask(task, subtask_id) {
			$("#edit-subtask-error-" + subtask_id).text("")
			let description = $("#edit-subtask-" + subtask_id).val()
			if (!description) {
				$("#edit-subtask-error-" + subtask_id).text("Cannot be empty...").css("color", "brown")
			}
			const res = await fetch("/templating/task/" + task.id + "/edit_subtask/" + subtask_id, {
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
			const res = await postWithCsrf('/templating/task/' + task.id + "/delete_subtask/" + subtask_id)

			if (await res.status == 200) {
				let loc_i
				for (let i in task.subtasks) {
					if (task.subtasks[i].id == subtask_id) {
						loc_i = i
						break
					}
				}
				task.subtasks.splice(loc_i, 1)
			}
			await display_toast(res)
		}

		function toggleCollapse(id) {
			const collapseEl = document.getElementById('collapse' + id);
			const collapse = bootstrap.Collapse.getOrCreateInstance(collapseEl);
			collapse.toggle();
		}

		return {
			selected_tab,
			nb_open_subtasks,
			has_tags,
			can_manage_templates,
			note_editor_render,
			dayjs,
			getTextColor,
			mapIcon,
			truncateText,
			expandedTasks,
			task_template_usage,
			load_task_template_usage,
			get_task_template_usage,
			is_task_template_usage_loading,
			is_task_template_used,

			edit_mode,
			cases_info,
			delete_note,
			delete_task,
			edit_note,
			modif_note,
			formatNow,
			endOf,
			remove_task,
			add_notes_task,

			create_subtask,
			edit_subtask,
			delete_subtask,
			toggleCollapse
		}
	},
	template: `
	<div class="ct-item ctt-item">
	<div class="ct-head">
		<div v-if="can_manage_templates && task_in_case" class="task-drag-handle" title="Drag to reorder">
			<i class="fa-solid fa-grip-vertical"></i>
		</div>
		<div class="ct-main" role="button" tabindex="0" :aria-controls="'collapse'+template.id"
			@click="toggleCollapse(template.id)" @keydown.enter.self="toggleCollapse(template.id)">

			<div class="ct-title-row">
				<i class="fa-solid fa-angle-right ct-chevron"></i>
				<span class="cl-id ct-num">#[[ key_loop + 1 ]]</span>
				<span class="ct-title">[[ template.title ]]</span>
				<span v-if="template.version" class="ctl-version" title="Version">v[[ template.version ]]</span>
			</div>

			<div class="ct-meta">
				<span v-if="template.last_modif" :title="'Modified: ' + template.last_modif"><i class="fa-solid fa-arrows-rotate"></i>[[ dayjs.utc(template.last_modif).fromNow() ]]</span>
				<span v-if="template.creation_date" :title="'Created: ' + template.creation_date"><i class="fa-solid fa-calendar-plus"></i>[[ dayjs.utc(template.creation_date).fromNow() ]]</span>
				<span v-if="template.time_required" title="Time required"><i class="fa-solid fa-clock"></i>[[ template.time_required ]]</span>
				<span v-if="template.uuid" :title="'UUID: ' + template.uuid"><i class="misp-icon misp-icon-attribute misp-simple"></i><code class="ctl-uuid">[[ template.uuid ]]</code></span>
				<span class="cl-counts ct-counts">
					<span title="Notes"><i class="fa-solid fa-note-sticky"></i>[[ template.notes.length ]]</span>
					<span title="Urls/Tools"><i class="fa-solid fa-link"></i>[[ template.urls_tools.length ]]</span>
					<span title="Subtasks"><i class="fa-regular fa-square-check"></i>[[ template.subtasks.length ]]</span>
				</span>
			</div>

			<div class="ct-desc">
				<template v-if="template.description">
					<template v-if="template.description.length > 300">
						<div class="position-relative w-100">
							<button type="button" class="ct-icon-btn float-end ms-2"
								@click.stop.prevent="expandedTasks[template.id] = !expandedTasks[template.id];"
								:title="expandedTasks[template.id] ? 'Show less' : 'See the full description'">
								<i :class="['fa-solid', expandedTasks[template.id] ? 'fa-chevron-up' : 'fa-chevron-down']"></i>
							</button>
							<smart_render :code="expandedTasks[template.id] ? template.description : truncateText(template.description)" language="markdown" :simple="true"></smart_render>
						</div>
					</template>
					<template v-else>
						<smart_render :code="template.description" language="markdown" :simple="true" class="w-100"></smart_render>
					</template>
				</template>
				<span v-else class="cl-none fst-italic">No description</span>
			</div>

			<div v-if="template.url" class="ct-url" :title="template.url"><i class="fa-solid fa-globe"></i>[[ template.url ]]</div>

			<div v-if="template.instances && template.instances.length" class="ctt-instances">
				<span v-for="instance in template.instances" class="ctt-instance" :title="instance.description">
					<img :src="'/static/icons/'+instance.icon" alt="">[[ instance.url ]]
				</span>
			</div>

			<div v-if="has_tags()" class="tg-row">
				<tag_badge v-for="t in template.custom_tags" kind="custom" :label="t.name" :color="t.color" :icon-class="t.icon"></tag_badge>
				<tag_badge v-for="t in template.tags" kind="taxonomy" :label="t.name" :color="t.color" :title="t.description || t.name"></tag_badge>
				<tag_badge v-for="g in template.galaxies" kind="galaxy" :label="g.name" :icon-name="g.icon" :title="g.description || g.name"></tag_badge>
				<tag_badge v-for="c in template.clusters" kind="cluster" :label="c.tag" :icon-name="c.icon" :title="c.description || c.tag" :meta="c.meta || ''"></tag_badge>
			</div>

			<ul v-if="nb_open_subtasks() > 0" class="ma-subtasks ct-subtasks">
				<li class="ct-subtasks-label">Subtasks</li>
				<template v-for="subtask in template.subtasks" :key="subtask.id">
					<li v-if="!subtask.completed"><i class="fa-regular fa-square"></i><span class="ma-subtask-text">[[ subtask.description ]]</span></li>
				</template>
			</ul>

			<div class="ct-foot">
				<span></span>
				<div v-if="can_manage_templates" class="ct-actions" @click.stop @keydown.stop>
					<a class="ct-icon-btn ct-act ct-act--edit" :href="case_id ? '/templating/edit_task/' + template.id + '?case_id=' + case_id : '/templating/edit_task/' + template.id" title="Edit the task template">
						<i class="fa-solid fa-pen-to-square fa-fw"></i>
					</a>
					<button v-if="task_in_case" type="button" class="ct-icon-btn" @click="remove_task(template, templates_list)" title="Remove the task from the case template">
						<i class="fa-solid fa-link-slash fa-fw"></i>
					</button>
					<button type="button" class="ct-icon-btn ct-icon-btn--danger" title="Delete the task template" data-bs-toggle="modal"
						:data-bs-target="'#delete_task_template_modal_'+template.id" @click="load_task_template_usage(template)">
						<i class="fa-solid fa-trash fa-fw"></i>
					</button>
				</div>
			</div>
		</div>
	</div>

	<!-- Modal delete task template -->
	<div class="modal fade fi-modal" :id="'delete_task_template_modal_'+template.id" tabindex="-1" aria-hidden="true">
		<div class="modal-dialog">
			<div class="modal-content">
				<div class="modal-header">
					<span class="fi-modal-icon fi-modal-icon--danger"><i class="fa-solid fa-trash"></i></span>
					<div class="fi-modal-heading">
						<h1 class="modal-title">Delete '[[template.title]]'?</h1>
						<div class="fi-modal-sub">The task template is removed for good, also from the case templates that use it.</div>
					</div>
					<button class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
				</div>
				<div class="modal-body">
					<div v-if="is_task_template_usage_loading(template)" class="text-center">
						<div class="spinner-border spinner-border-sm text-primary" role="status">
							<span class="visually-hidden">Loading...</span>
						</div>
					</div>
					<div v-else-if="is_task_template_used(template)">
						<label class="fi-label">Used in these case templates</label>
						<div class="ct-sub-list">
							<div v-for="case_template in get_task_template_usage(template)" class="ct-row">
								<i class="fa-solid fa-folder-open me-2" style="color: var(--fi-accent, #1f3763)"></i>
								<a :href="'/templating/case/' + case_template.id" target="_blank" class="text-decoration-none">[[case_template.title]]</a>
								<i class="fa-solid fa-arrow-up-right-from-square fa-xs ms-2 text-body-secondary"></i>
							</div>
						</div>
					</div>
					<div v-else class="text-body-secondary">This task template is not used in any case template.</div>
				</div>
				<div class="modal-footer">
					<button type="button" class="btn btn-outline-secondary" data-bs-dismiss="modal">Cancel</button>
					<button class="btn btn-danger" :disabled="is_task_template_usage_loading(template)" @click="delete_task(template)"><i class="fa-solid fa-trash me-1"></i> Delete</button>
				</div>
			</div>
		</div>
	</div>

	<!-- Modal create subtask -->
	<div class="modal fade fi-modal" :id="'create_subtask_'+template.id" tabindex="-1" aria-hidden="true">
		<div class="modal-dialog modal-lg">
			<div class="modal-content">
				<div class="modal-header">
					<span class="fi-modal-icon"><i class="fa-solid fa-list-check"></i></span>
					<div class="fi-modal-heading">
						<h1 class="modal-title">Add a subtask</h1>
						<div class="fi-modal-sub">A smaller step of this task template</div>
					</div>
					<button class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
				</div>
				<div class="modal-body">
					<label class="fi-label" :for="'create-subtask-'+template.id">Subtask</label>
					<textarea class="form-control" rows="3" :id="'create-subtask-'+template.id" placeholder="e.g. Collect the logs of the proxy"></textarea>
					<div class="small mt-1" :id="'create-subtask-error-'+template.id"></div>
				</div>
				<div class="modal-footer">
					<button type="button" class="btn btn-outline-secondary" data-bs-dismiss="modal">Cancel</button>
					<button @click="create_subtask(template)" class="btn btn-primary"><i class="fa-solid fa-plus me-1"></i> Add</button>
				</div>
			</div>
		</div>
	</div>

	<!-- Collapse Part -->
	<div class="collapse" :id="'collapse'+template.id">
		<div class="task-panel ct-panel">
			<ul class="nav nav-tabs ct-tabs">
				<li class="nav-item">
					<button :class="['nav-link', { active: selected_tab == 'main' }]" @click="selected_tab = 'main'">
						<i class="fa-solid fa-house fa-sm me-1"></i><span class="section-title">Main</span>
					</button>
				</li>
				<li class="nav-item">
					<button :class="['nav-link', { active: selected_tab == 'notes' }]" @click="selected_tab = 'notes'">
						<i class="fa-solid fa-note-sticky fa-sm me-1"></i><span class="section-title">Notes<template v-if="template.notes.length"> ([[ template.notes.length ]])</template></span>
					</button>
				</li>
			</ul>

			<div v-show="selected_tab == 'main'" class="ctt-panel-grid">
				<div v-if="template.time_required" class="task-section">
					<div class="task-section-header">
						<i class="fa-solid fa-clock fa-sm me-1"></i><span class="section-title">Time required</span>
						<span class="ct-section-badge">[[ template.time_required ]]</span>
					</div>
				</div>

				<TaskUrlTool :task="template" :cases_info="cases_info" :is_template="true"></TaskUrlTool>

				<div class="task-section">
					<div class="task-section-header">
						<i class="fa-solid fa-list fa-sm me-1"></i><span class="section-title">Subtasks</span>
						<span class="ct-section-badge">[[ template.subtasks.length ]]</span>
						<div v-if="can_manage_templates" class="fi-head-actions">
							<button class="btn btn-primary btn-sm" title="Add a new subtask" data-bs-toggle="modal" :data-bs-target="'#create_subtask_'+template.id">
								<i class="fa-solid fa-plus"></i>
							</button>
						</div>
					</div>
					<div class="task-section-body">
						<div v-if="template.subtasks.length" class="ct-sub-list">
							<template v-for="(subtask, i) in template.subtasks" :key="subtask.id">
								<div class="ct-row ctt-sub-row">
									<span class="ct-sub-num">[[ i + 1 ]]</span>
									<span class="ct-row-text">[[ subtask.description ]]</span>
									<span v-if="can_manage_templates" class="ct-row-actions">
										<button class="ct-icon-btn" title="Edit the subtask" data-bs-toggle="modal" :data-bs-target="'#edit_subtask_'+subtask.id">
											<i class="fa-solid fa-pen-to-square"></i>
										</button>
										<button class="ct-icon-btn ct-icon-btn--danger" @click="delete_subtask(template, subtask.id)" title="Delete the subtask">
											<i class="fa-solid fa-trash"></i>
										</button>
									</span>
								</div>
								<!-- Modal edit subtask -->
								<div class="modal fade fi-modal" :id="'edit_subtask_'+subtask.id" tabindex="-1" aria-hidden="true">
									<div class="modal-dialog modal-lg">
										<div class="modal-content">
											<div class="modal-header">
												<span class="fi-modal-icon"><i class="fa-solid fa-pen-to-square"></i></span>
												<div class="fi-modal-heading">
													<h1 class="modal-title">Edit the subtask</h1>
													<div class="fi-modal-sub">Change the text of this step</div>
												</div>
												<button class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
											</div>
											<div class="modal-body">
												<label class="fi-label" :for="'edit-subtask-'+subtask.id">Subtask</label>
												<textarea class="form-control" rows="3" :value="subtask.description" :id="'edit-subtask-'+subtask.id"></textarea>
												<div class="small mt-1" :id="'edit-subtask-error-'+subtask.id"></div>
											</div>
											<div class="modal-footer">
												<button type="button" class="btn btn-outline-secondary" data-bs-dismiss="modal">Cancel</button>
												<button @click="edit_subtask(template, subtask.id)" class="btn btn-primary"><i class="fa-solid fa-floppy-disk me-1"></i> Save</button>
											</div>
										</div>
									</div>
								</div>
							</template>
						</div>
						<span v-else class="cl-none fst-italic">No subtask</span>
					</div>
				</div>
			</div>

			<div v-show="selected_tab == 'notes'">
				<div v-if="can_manage_templates && template.notes.length" class="ct-tab-bar ct-actbar">
					<button class="btn btn-primary btn-sm" title="Add a new note" @click="add_notes_task()">
						<i class="fa-solid fa-plus me-1"></i> New note
					</button>
				</div>

				<div v-if="template.notes.length" class="ct-notes">
					<template v-for="template_note, key in template.notes" :key="template_note.id">
						<div :class="['ct-note', 'ctt-note', { 'is-editing': edit_mode == template_note.id || !template_note.note }]">
							<!-- Existing note -->
							<template v-if="template_note.note">
								<template v-if="edit_mode == template_note.id">
									<div class="ct-note-head">
										<span class="cl-id">#[[key+1]]</span>
										<span class="ct-note-state"><i class="fa-solid fa-pen me-1"></i>Editing</span>
										<div class="ct-note-actions">
											<button class="btn btn-primary btn-sm" @click="modif_note(template, template_note.id, key)" type="button" :id="'note_'+template.id">
												<div hidden>[[template.title]]</div>
												<i class="fa-solid fa-floppy-disk me-1"></i> Save
											</button>
										</div>
									</div>
									<div class="ct-note-body">
										<smart_editor v-model="note_editor_render[key]" mode="markdown"></smart_editor>
									</div>
								</template>
								<template v-else>
									<div class="ct-note-head">
										<span class="cl-id">#[[key+1]]</span>
										<div v-if="can_manage_templates" class="ct-note-actions ct-note-actions--left">
											<button class="ct-icon-btn ct-act ct-act--edit" @click="edit_note(template, template_note.id, key)" :id="'note_'+template.id" title="Edit the note">
												<div hidden>[[template.title]]</div>
												<i class="fa-solid fa-pen"></i>
											</button>
											<button class="ct-icon-btn ct-note-del" @click="delete_note(template, template_note.id, key)" title="Delete the note">
												<i class="fa-solid fa-trash"></i>
											</button>
										</div>
									</div>
									<div class="ct-note-body">
										<smart_render :code="template_note.note" language="markdown"></smart_render>
									</div>
								</template>
							</template>
							<!-- Empty note (just added): write it -->
							<template v-else-if="can_manage_templates">
								<div class="ct-note-head">
									<span class="cl-id">#[[key+1]]</span>
									<span class="ct-note-state"><i class="fa-solid fa-pen me-1"></i>New note</span>
									<div class="ct-note-actions">
										<button class="btn btn-outline-secondary btn-sm" @click="delete_note(template, template_note.id, key)" title="Delete the note">
											<i class="fa-solid fa-trash me-1"></i> Delete
										</button>
										<button class="btn btn-primary btn-sm" @click="modif_note(template, template_note.id, key)" type="button" :id="'note_'+template.id">
											<div hidden>[[template.title]]</div>
											<i class="fa-solid fa-floppy-disk me-1"></i> Create
										</button>
									</div>
								</div>
								<div class="ct-note-body">
									<smart_editor v-model="note_editor_render[key]" mode="markdown"></smart_editor>
								</div>
							</template>
						</div>
					</template>
				</div>

				<!-- No note yet -->
				<template v-else>
					<div v-if="can_manage_templates" class="ct-note is-editing">
						<div class="ct-note-head">
							<span class="cl-id">#1</span>
							<span class="ct-note-state"><i class="fa-solid fa-pen me-1"></i>New note</span>
							<div class="ct-note-actions">
								<button class="btn btn-primary btn-sm" @click="modif_note(template, -1, 0)" type="button" :id="'note_'+template.id">
									<div hidden>[[template.title]]</div>
									<i class="fa-solid fa-floppy-disk me-1"></i> Create
								</button>
							</div>
						</div>
						<div class="ct-note-body">
							<smart_editor v-model="note_editor_render[0]" mode="markdown"></smart_editor>
						</div>
					</div>
					<empty_state v-else icon="fa-solid fa-note-sticky" title="No note yet" hint="This task template has no note."></empty_state>
				</template>
			</div>
		</div>
	</div>
	</div>
	`
}
