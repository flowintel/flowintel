import list_pager, { use_pager } from '/static/js/components/list_pager.js'
import { use_fold, fold_click } from '/static/js/components/fold.js'
import empty_state from '/static/js/components/empty_state.js'
import { postWithCsrf } from '/static/js/csrf.js'
import { display_toast, create_message } from '/static/js/toaster.js'
import { confirmDelete } from '/static/js/confirm.js'
import { touchTaskAndCaseLastModif } from '/static/js/case/helpers.js'
import { isNoteRasterFile } from '/static/js/case/note-image-actions.js'
const { onMounted } = Vue

export default {
	delimiters: ['[[', ']]'],
	components: { empty_state, list_pager },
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

		const drag_over = Vue.ref(false)
		const chosen = Vue.ref([])		// names of the files picked, before upload
		function on_pick(e) { chosen.value = Array.from(e.target.files || []).map(f => f.name) }
		function on_drop(e) {
			drag_over.value = false
			const input = document.getElementById('formFileMultiple' + props.task.id)
			if (!input || !e.dataTransfer?.files?.length) return
			input.files = e.dataTransfer.files
			on_pick({ target: input })
		}
		async function upload(task) {
			await add_file(task)
			const input = document.getElementById('formFileMultiple' + task.id)
			if (!input || !input.value) chosen.value = []
		}
		function human_size(bytes) {
			if (bytes === 'Unknown' || bytes == null || isNaN(bytes)) return 'Unknown'
			const u = ['B', 'KB', 'MB', 'GB']; let n = Number(bytes), i = 0
			while (n >= 1024 && i < u.length - 1) { n /= 1024; i++ }
			return (i ? n.toFixed(n < 10 ? 1 : 0) : n) + ' ' + u[i]
		}
		function since(d) { return d ? dayjs.utc(d).fromNow() : '' }
		const KINDS = [
			[/pdf/, 'fa-solid fa-file-pdf', 'pdf', 'PDF'],
			[/^image\//, 'fa-solid fa-file-image', 'img', 'Image'],
			[/word|officedocument\.wordprocessing|opendocument\.text/, 'fa-solid fa-file-word', 'doc', 'Document'],
			[/excel|spreadsheet|csv/, 'fa-solid fa-file-csv', 'sheet', 'Sheet'],
			[/zip|compressed|x-7z|x-rar|x-tar|gzip/, 'fa-solid fa-file-zipper', 'zip', 'Archive'],
			[/json|xml|javascript|x-python|x-sh/, 'fa-solid fa-file-code', 'code', 'Code'],
			[/^text\//, 'fa-solid fa-file-lines', 'txt', 'Text'],
			[/^audio\//, 'fa-solid fa-file-audio', 'media', 'Audio'],
			[/^video\//, 'fa-solid fa-file-video', 'media', 'Video'],
		]
		function file_kind(file) {
			const t = (file.file_type || '').toLowerCase()
			for (const [re, icon, cls, label] of KINDS) if (re.test(t)) return { icon, cls, label }
			const ext = (file.name.split('.').pop() || '').toUpperCase()
			return { icon: 'fa-solid fa-file', cls: 'other', label: ext && ext.length <= 5 ? ext : 'File' }
		}

		const files_pager = use_pager(() => props.task.files, 10)
		const files_fold_ref = use_fold('task.files')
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
		    files_fold: files_fold_ref, fold_click,
		    files_pager,
			drag_over, chosen, on_pick, on_drop, upload, human_size, since, file_kind,
			add_file,
			delete_file,
			convert_to_note,
			import_image,
			isNoteRasterFile
		}
	},
	template: `
	<div :class="['ct-tab', { 'is-folded': files_fold }]">
		<div class="ct-tab-bar ct-actbar fi-fold-head" @click="fold_click($event, 'task.files')">
		    <button type="button" class="fi-fold-btn" @click="files_fold = !files_fold" :aria-expanded="!files_fold" :title="files_fold ? 'Show' : 'Fold'"><i class="fa-solid fa-chevron-down"></i></button>
		</div>
		<div class="ct-tab-body">
			<!-- Upload: pick or drop files, then send -->
			<div v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin" class="ct-upload" :class="{ 'is-over': drag_over }"
				 @dragover.prevent="drag_over = true" @dragleave.prevent="drag_over = false" @drop.prevent="on_drop($event)">
				<i class="fa-solid fa-cloud-arrow-up ct-upload-icon"></i>
				<div class="ct-upload-text">
					<label :for="'formFileMultiple'+task.id" class="ct-upload-pick">Choose files</label> or drop them here
					<div class="ct-upload-chosen" v-if="chosen.length">[[ chosen.length ]] file<span v-if="chosen.length > 1">s</span>: [[ chosen.join(', ') ]]</div>
				</div>
				<input class="visually-hidden" type="file" :id="'formFileMultiple'+task.id" multiple @change="on_pick($event)"/>
				<button class="btn btn-primary btn-sm ms-auto" @click="upload(task)" :disabled="!chosen.length">
					<i class="fa-solid fa-upload me-1"></i> Upload
				</button>
			</div>

			<div v-show="!files_fold">
			<template v-if="task.files.length">
			<div class="cl-card">
				<table class="table cl-table ct-file-table">
					<thead>
						<tr>
							<th>File</th>
							<th class="ct-nowrap">Type</th>
							<th class="ct-nowrap text-end">Size</th>
							<th class="ct-nowrap">Uploaded</th>
							<th class="cl-col-actions">Actions</th>
						</tr>
					</thead>
					<tbody>
						<template v-for="(file, fi) in task.files" :key="file.id">
						<tr v-if="files_pager.has(fi)" class="cl-row">
							<td><div class="ct-file-name">
								<span :class="['ct-file-icon', 'is-' + file_kind(file).cls]"><i :class="file_kind(file).icon"></i></span>
								<a :href="'/case/task/'+task.id+'/download_file/'+file.id" :title="'Download ' + file.name">[[ file.name ]]</a>
							</div></td>
							<td class="ct-nowrap"><span class="ct-file-type" :title="file.file_type">[[ file_kind(file).label ]]</span></td>
							<td class="ct-nowrap text-end ct-num-cell">[[ human_size(file.file_size) ]]</td>
							<td class="ct-nowrap text-body-secondary" :title="file.upload_date">[[ since(file.upload_date) ]]</td>
							<td class="cl-col-actions">
								<div class="cl-actions">
									<a class="ct-icon-btn" :href="'/case/task/'+task.id+'/download_file/'+file.id" title="Download"><i class="fa-solid fa-download"></i></a>
									<template v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">
										<button v-if="isNoteRasterFile(file) && file.in_note === false"
												type="button" class="ct-icon-btn ct-icon-btn--success"
												:disabled="file.importing" @click="import_image(file, task)" title="Import image into note">
											<i class="fa-solid fa-file-image"></i>
										</button>
										<button v-else-if="!isNoteRasterFile(file) && (file.name.toLowerCase().endsWith('.txt') || file.name.toLowerCase().endsWith('.csv') || file.name.toLowerCase().endsWith('.json'))"
												class="ct-icon-btn ct-icon-btn--success" @click="convert_to_note(file, task)"
												title="Attempt to convert TXT, CSV or JSON to a task note">
											<i class="fa-solid fa-file-export"></i>
										</button>
										<button class="ct-icon-btn ct-icon-btn--danger" @click="delete_file(file, task)" title="Delete file">
											<i class="fa-solid fa-trash"></i>
										</button>
									</template>
								</div>
							</td>
						</tr>
						</template>
					</tbody>
				</table>
			</div>
			<list_pager :pager="files_pager" noun="file"></list_pager>
			</template>
			<empty_state v-else icon="fa-solid fa-file" title="No files yet" hint="Choose or drop files above to attach them to this task"></empty_state>
			</div>
		</div>
	</div>
    `
}
