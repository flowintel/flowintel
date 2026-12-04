import { postWithCsrf } from '/static/js/csrf.js'
import { display_toast } from '/static/js/toaster.js'
import { isStatusDropdownDisabled, getStatusDropdownTooltip, getAvailableStatuses, canEditRestrictedTask, getStatusHint, touchCaseLastModif, touchTaskAndCaseLastModif } from '/static/js/case/helpers.js'
import { confirmDelete } from '/static/js/confirm.js'
const { ref, computed } = Vue
import subtask from './subtask.js'
import TaskUrlTool from './TaskUrlTool.js'
import user_chip from '/static/js/components/user-chip.js'
import user_picker from '/static/js/components/user-picker.js'
export default {
	delimiters: ['[[', ']]'],
	emits: ['task-deleted'],
	components: {
		subtask,
		TaskUrlTool,
		user_chip,
		user_picker
	},
	props: {
		cases_info: Object,
		status_info: Object,
		users_in_case: Object,
		task: Object,
		task_modules: Object,
		open_closed: Object
	},
	setup(props, { emit }) {
		const is_module_loading = ref(false)

		const availableStatuses = computed(() => {
			return getAvailableStatuses(props.task, props.cases_info, props.status_info)
		})

		const statusDropdownDisabled = computed(() => {
			return isStatusDropdownDisabled(props.task, props.cases_info, props.status_info)
		})

		const statusDropdownTooltip = computed(() => {
			return getStatusDropdownTooltip(props.task, props.cases_info, props.status_info)
		})

		const statusHint = computed(() => {
			if (!props.cases_info?.case?.privileged_case) return ''
			return getStatusHint(props.task, props.status_info)
		})

		// Users picked in the Assign section, not assigned yet
		const users_to_assign = ref([])

		async function assign_user_task() {
			// Assign users present in the case to the task
			let users_select = users_to_assign.value.map(String)
			if (users_select.length) {
				const res_msg = await fetch(
					'/case/' + props.task.case_id + '/assign_users/' + props.task.id, {
					headers: { "X-CSRFToken": $("#csrf_token").val(), "Content-Type": "application/json" },
					method: "POST",
					body: JSON.stringify({ "users_id": users_select })
				}
				)
				if (await res_msg.status == 200) {
					// Check if current user is assign
					if (users_select.includes(props.cases_info.current_user.id.toString())) {
						props.task.is_current_user_assigned = true
					}
					const res = await fetch('/case/' + props.task.case_id + '/get_assigned_users/' + props.task.id)
					if (await res.status == 404) {
						display_toast(res)
					} else {
						let loc = await res.json()
						props.task.users = loc
						touchTaskAndCaseLastModif(props.task, props.cases_info)
					}
				}
				await display_toast(res_msg)
				if (res_msg.status == 200) users_to_assign.value = []
			}
		}

		async function change_status(status, task) {
			// Change the status of the task
			const res = await fetch(
				'/case/' + task.case_id + '/change_task_status/' + task.id, {
				headers: { "X-CSRFToken": $("#csrf_token").val(), "Content-Type": "application/json" },
				method: "POST",
				body: JSON.stringify({ "status": status })
			}
			)
			if (await res.status == 200) {
				const wasCompleted = task.completed
				const statusObj = props.status_info.status.find(s => s.id === status)
				const isFinished = statusObj && statusObj.name == 'Finished'
				
				touchTaskAndCaseLastModif(task, props.cases_info)
				task.status_id = status
				task.completed = isFinished

				// Re-evaluate can_edit based on the new status
				task.can_edit = canEditRestrictedTask(task, props.cases_info, props.status_info)

				// Update open/closed counts only if completion state actually changed
				if (wasCompleted && !isFinished) {
					props.open_closed["closed"] -= 1
					props.open_closed["open"] += 1
					// If the parent case is marked completed in the UI, revive it
					if (props.cases_info && props.cases_info.case && props.cases_info.case.completed) {
						props.cases_info.case.completed = false
						const created = props.status_info.status.find(s => s.name === 'Created')
						if (created) props.cases_info.case.status_id = created.id
						props.cases_info.case.finish_date = null
					}
					let index = props.cases_info.tasks.indexOf(task)
					if (index > -1) props.cases_info.tasks.splice(index, 1)
				} else if (!wasCompleted && isFinished) {
					props.open_closed["open"] -= 1
					props.open_closed["closed"] += 1
					let index = props.cases_info.tasks.indexOf(task)
					if (index > -1) props.cases_info.tasks.splice(index, 1)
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

		async function notify_user(user_id) {
			// Send a notification to the user
			const res = await fetch(
				'/case/' + props.task.case_id + '/task/' + props.task.id + '/notify_user', {
				headers: { "X-CSRFToken": $("#csrf_token").val(), "Content-Type": "application/json" },
				method: "POST",
				body: JSON.stringify({ "task_id": props.task.id, "user_id": user_id })
			}
			)
			await display_toast(res)
		}

		async function remove_assigned_user(user_id) {
			const ok = await confirmDelete({
				title: 'Remove user from task?',
				message: 'Are you sure you want to remove this user from the task?',
				confirmText: 'Remove'
			})
			if (!ok) return
			// Remove a user from assignment to the task
			const res = await fetch(
				'/case/' + props.task.case_id + '/remove_assigned_user/' + props.task.id, {
				headers: { "X-CSRFToken": $("#csrf_token").val(), "Content-Type": "application/json" },
				method: "POST",
				body: JSON.stringify({ "user_id": user_id })
			}
			)

			if (await res.status == 200) {
				touchTaskAndCaseLastModif(props.task, props.cases_info)

				let index = -1
				for (let i = 0; i < props.task.users.length; i++) {
					if (props.task.users[i].id == user_id) {
						// Check if the user is the current one
						if (user_id == props.cases_info.current_user.id.toString()) {
							props.task.is_current_user_assigned = true
						}
						props.task.is_current_user_assigned = false
						index = i
					}
				}

				if (index > -1)
					props.task.users.splice(index, 1)
			}
			await display_toast(res)
		}

		async function submit_module_task(user_id) {
			is_module_loading.value = true
			$("#modules_errors").hide()
			const loc_val = $("#modules_select_" + props.task.id + "_" + user_id).val()
			if (!loc_val || loc_val == "None") {
				$("#modules_errors").text("Select an item")
				$("#modules_errors").show()
			} else {
				if (loc_val == "flowintel") {
					notify_user(user_id)
				} else {
					const res = await postWithCsrf("/case/" + props.task.case_id + "/task/" + props.task.id + "/call_module_task_no_instance?module=" + loc_val + "&user_id=" + user_id);
					display_toast(res, true)
				}
				is_module_loading.value = false
			}
		}

		async function delete_task(task) {
			const res = await fetch('/case/' + task.case_id + '/delete_task/' + task.id, {
				method: 'POST',
				headers: {'X-CSRFToken': $('#csrf_token').val()}
			})

			if (await res.status == 200) {
				const result = await res.clone().json()
				touchCaseLastModif(props.cases_info)
				if (task.completed) {
					props.open_closed["closed"] -= 1
				} else {
					props.open_closed["open"] -= 1
				}

				let index = props.cases_info.tasks.indexOf(task)
				if (index > -1)
					props.cases_info.tasks.splice(index, 1)

				$("#modal-delete-task-" + task.id).modal("hide")
				emit('task-deleted', result.deleted_file_ids)
			}
			await display_toast(res)
		}

		return {
			is_module_loading,
			availableStatuses,
			statusDropdownDisabled,
			statusDropdownTooltip,
			statusHint,

			assign_user_task,
			users_to_assign,
			change_status,
			notify_user,
			present_user_in_task,
			remove_assigned_user,
			submit_module_task,
			delete_task
		}
	},
	template: `
	<div v-if="status_info && cases_info.case && cases_info.case.privileged_case && (task.status_id == status_info.config.TASK_REQUESTED || task.status_id == status_info.config.TASK_REJECTED || task.status_id == status_info.config.TASK_REQUEST_REVIEW) && !task.can_edit" class="alert alert-info" role="alert" style="margin-bottom: 15px;">
		<i class="fa-solid fa-info-circle me-2"></i>
		A task in Requested, Rejected or Request Review status in a privileged case can only be modified by Admin, Case Admin or Queue Admin
	</div>
	<div class="row">
		<div class="col" v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">
			<div class="task-section">
				<div class="task-section-header">
					<i class="fa-solid fa-user fa-sm me-1"></i><span class="section-title" style="font-size: 0.85em;">Assign</span>
				</div>
				<div class="task-section-body">
					<div v-if="users_in_case">
						<div class="d-flex flex-wrap align-items-start gap-2">
							<user_picker v-model="users_to_assign" :users="users_in_case.users_list" :exclude="task.users.map(u => u.id)"
										 placeholder="Pick the users to assign…"></user_picker>
							<button class="btn btn-primary" @click="assign_user_task()" :disabled="!users_to_assign.length">
								<i class="fa-solid fa-user-plus me-1"></i>Assign
							</button>
						</div>
					</div>
					<hr>
					<div v-if="task.users.length">
						<div v-for="user in task.users" class="d-flex align-items-center gap-1 mb-1">
							<user_chip :user="user" class="me-1"></user_chip>
							<button v-if="(cases_info.current_user.id != user.id) && (task.can_edit && cases_info.present_in_case || cases_info.permission.admin)" class="btn btn-primary btn-sm" data-bs-toggle="modal" :data-bs-target="'#notify_modal_'+task.id+'_'+user.id" title="Use a module to notify user"><i class="fa-solid fa-bell"></i></button>
							<button v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin" class="btn btn-danger btn-sm" @click="remove_assigned_user(user.id)"><i class="fa-solid fa-trash"></i></button>

							<div class="modal fade" :id="'notify_modal_'+task.id+'_'+user.id" tabindex="-1" aria-labelledby="notify_modalLabel" aria-hidden="true">
								<div class="modal-dialog modal-lg">
									<div class="modal-content">
										<div class="modal-header">
											<h1 class="modal-title fs-5" id="notify_modalLabel">Notify user</h1>
											<button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
										</div>
										<div class="modal-body">
											<div class="d-flex w-100 justify-content-center">
												<label :for="'modules_select_'+task.id+'_'+user.id">Modules:</label>
											</div>
											<div class="d-flex w-100 justify-content-center">
												<select data-placeholder="Modules" class="select2-select form-control" style="min-width: 100px; max-width: 300px;" :name="'modules_select_'+task.id+'_'+user.id" :id="'modules_select_'+task.id+'_'+user.id" >
													<option value="None">--</option>
													<option value="flowintel">flowintel</option>
													<template v-for="module, key in task_modules">
														<option v-if="module.type == 'notify_user' && module.config.case_task == 'task'" :value="[[key]]">[[key]]</option>
													</template>
												</select>
												<div id="modules_errors" class="invalid-feedback"></div>
											</div>
										</div>
										<div class="modal-footer">
											<button v-if="is_module_loading" class="btn btn-primary" type="button" disabled>
												<span class="spinner-border spinner-border-sm" aria-hidden="true"></span>
												<span role="status">Loading...</span>
											</button>
											<button v-else type="button" @click="submit_module_task(user.id)" class="btn btn-primary">Submit</button>
										</div>
									</div>
								</div>
							</div>
						</div>
					</div>
				</div>
			</div>
		</div>

		<TaskUrlTool :task="task" :cases_info="cases_info" :is_template="false"></TaskUrlTool>

		<div class="col" v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">
			<div class="task-section">
				<div class="task-section-header">
					<i class="fa-solid fa-temperature-three-quarters fa-sm me-1"></i><span class="section-title">Status</span>
				</div>
				<div class="task-section-body">
					<div>
						<div class="dropdown" :id="'dropdown_status_'+task.id">
							<template v-if="status_info">
								<button class="btn btn-secondary dropdown-toggle" 
										:id="'button_'+task.id" 
										type="button" 
										data-bs-toggle="dropdown" 
										aria-expanded="false"
										:disabled="statusDropdownDisabled"
										:title="statusDropdownTooltip">
									[[ status_info.status.find(s => s.id === task.status_id)?.name ]]
								</button>
								<ul class="dropdown-menu" :id="'dropdown_ul_status_'+task.id">
									<li v-for="(status, idx) in availableStatuses" :key="status.id">
										<hr v-if="idx > 0 && status.order > 7 && availableStatuses[idx-1].order <= 7" class="dropdown-divider">
										<button class="dropdown-item" @click="change_status(status.id, task)" :disabled="status.disabled" :class="{ 'text-muted': status.disabled }">[[ status.name ]]</button>
									</li>
								</ul>
							</template>
						</div>
						<div v-if="statusHint" class="alert alert-info py-2 px-3 mt-2 mb-0">
							<small>
								<i class="fa-solid fa-lightbulb me-2"></i>[[statusHint]]
							</small>
						</div>
					</div>
				</div>
			</div>
		</div>
        
    </div>
    <hr>

    <subtask :task="task" :cases_info="cases_info"></subtask>

    <div class="row mt-3" v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">
        <div class="col">
            <button class="btn btn-danger btn-sm" title="Delete the task" data-bs-toggle="modal" :data-bs-target="'#modal-delete-task-'+task.id">
                <i class="fa-solid fa-trash fa-fw"></i> Delete the task
            </button>
        </div>
    </div>

    <div class="modal fade" :id="'modal-delete-task-'+task.id" tabindex="-1" aria-labelledby="delete_task_modal" aria-hidden="true">
        <div class="modal-dialog modal-sm">
            <div class="modal-content">
                <div class="modal-header">
                    <h1 class="modal-title fs-5" id="delete_task_modal">Delete '[[task.title]]' ?</h1>
                    <button class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
                </div>
                <div class="modal-footer">
                    <button type="button" class="btn btn-secondary" data-bs-dismiss="modal">Close</button>
                    <button class="btn btn-danger btn-sm" @click="delete_task(task)"><i class="fa-solid fa-trash"></i> Confirm</button>
                </div>
            </div>
        </div>
    </div>
    `
}
