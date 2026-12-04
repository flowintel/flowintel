import { postWithCsrf } from '/static/js/csrf.js'
import { display_toast, create_message } from '/static/js/toaster.js'
import { confirmDelete } from '/static/js/confirm.js'
import { touchTaskAndCaseLastModif } from '/static/js/case/helpers.js'
import { isNoteRasterFile } from '/static/js/case/note-image-actions.js'
const { onMounted } = Vue

export default {
	delimiters: ['[[', ']]'],
	props: {
		cases_info: Object,
		task: Object
	},
	setup(props) {
		async function refresh_files(task) {
			const response = await fetch('/case/' + task.case_id + '/get_files/' + task.id)
			if (response.ok) task.files = (await response.json()).files
			else await display_toast(response)
		}

		onMounted(() => {
			if (!props.cases_info.permission.read_only) return refresh_files(props.task)
		})

		async function add_file(task) {
			// Add file to the task
			let files = document.getElementById('formFileMultiple' + task.id).files

			// Create a form with all files upload
			let formData = new FormData();
			for (let i = 0; i < files.length; i++) {
				formData.append("files" + i, files[i]);
			}

			const res = await fetch(
				'/case/' + task.case_id + '/add_files/' + task.id, {
				headers: { "X-CSRFToken": $("#csrf_token").val() },
				method: "POST",
				files: files,
				body: formData
			}
			)
			if (await res.status == 200) {
				document.getElementById('formFileMultiple' + task.id).value = ''
				
				touchTaskAndCaseLastModif(task, props.cases_info)
				await refresh_files(task)
			}

			await display_toast(res)
		}

		async function delete_file(file, task) {
			// Delete a file in the task
			const ok = await confirmDelete({
				title: 'Delete file?',
				message: 'Are you sure you want to delete this file? This cannot be undone.',
				detail: file.name
			})
			if (!ok) return
			const res = await postWithCsrf('/case/task/' + task.id + '/delete_file/' + file.id)
			if (await res.status == 200) {
				touchTaskAndCaseLastModif(task, props.cases_info)

				// Remove the file from list
				let index = task.files.indexOf(file)
				if (index > -1)
					task.files.splice(index, 1)
			}
			await display_toast(res)
		}

		async function convert_to_note(file, task) {
			if (!confirm('Convert "' + file.name + '" to a task note?')) {
				return
			}
			const res = await fetch('/case/task/' + task.id + '/convert_file_to_note/' + file.id, {
				headers: { "X-CSRFToken": $("#csrf_token").val() },
				method: "POST"
			})
			const loc = await res.json()
			if (res.status == 200) {
				touchTaskAndCaseLastModif(task, props.cases_info)
				if (loc.note) {
					task.notes.push(loc.note)
					task.nb_notes += 1
				}
			}
			await create_message(loc.message, loc.toast_class)
		}

		async function import_image(file, task) {
			file.importing = true
			try {
				const response = await postWithCsrf(`/case/${task.case_id}/task/${task.id}/note_images/from_file/${file.id}`)
				if (response.ok) {
					const result = await response.clone().json()
					touchTaskAndCaseLastModif(task, props.cases_info)
					task.notes.push(result.note)
					file.in_note = true
					task.nb_notes += 1
				}
				await display_toast(response)
			} finally {
				file.importing = false
			}
		}

		return {
			add_file,
			delete_file,
			convert_to_note,
			import_image,
			isNoteRasterFile
		}
	},
	template: `
	<div class="task-section">
		<div class="task-section-header">
			<i class="fa-solid fa-file fa-sm me-1"></i><span class="section-title">Files</span>
		</div>
		<div class="task-section-body">
			<div style="display: flex;" v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">
				<input class="form-control" type="file" :id="'formFileMultiple'+task.id" multiple/>
				<button class="btn btn-primary btn-sm" @click="add_file(task)" style="margin-left: 2px;">Submit</button>
			</div>
			<br/>
			<template v-if="task.files.length">
				<div class="table-responsive">
					<table class="table table-sm table-hover">
						<thead>
							<tr>
								<th>Filename</th>
								<th>Upload date</th>
								<th>Size</th>
								<th>Type</th>
								<th v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">Actions</th>
							</tr>
						</thead>
						<tbody>
							<tr v-for="file in task.files" :key="file.id">
								<td>
									<a :href="'/case/task/'+task.id+'/download_file/'+file.id">
										<i class="fa-solid fa-download me-1"></i>[[ file.name ]]
									</a>
								</td>
								<td>[[ file.upload_date ]]</td>
								<td><template v-if="file.file_size !== 'Unknown'">[[ (file.file_size / 1024).toFixed(2) ]] KB</template><template v-else>Unknown</template></td>
								<td>[[ file.file_type ]]</td>
								<td v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">
									<button v-if="isNoteRasterFile(file) && file.in_note === false" type="button" class="btn btn-primary btn-sm me-1"
											:disabled="file.importing" @click="import_image(file, task)">Import image into note</button>
									<button v-else-if="!isNoteRasterFile(file) && (file.name.toLowerCase().endsWith('.txt') || file.name.toLowerCase().endsWith('.csv') || file.name.toLowerCase().endsWith('.json'))"
											class="btn btn-primary btn-sm me-1" 
											@click="convert_to_note(file, task)" 
											title="Attempt to convert TXT, CSV or JSON to a task note">
										<i class="fa-solid fa-file-export"></i>
									</button>
									<span v-else class="btn btn-sm me-1" style="visibility: hidden;">
										<i class="fa-solid fa-file-export"></i>
									</span>
									<button class="btn btn-danger btn-sm" @click="delete_file(file, task)" title="Delete file">
										<i class="fa-solid fa-trash"></i>
									</button>
								</td>
							</tr>
						</tbody>
					</table>
				</div>
			</template>
		</div>
	</div>
    `
}
