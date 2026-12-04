import { postWithCsrf } from '/static/js/csrf.js'
import { display_toast } from '/static/js/toaster.js'
import { confirmDelete } from '/static/js/confirm.js'
import { touchCaseLastModif } from '/static/js/case/helpers.js'
import { isNoteRasterFile } from '/static/js/case/note-image-actions.js'

export default {
	delimiters: ['[[', ']]'],
	props: {
		case_id: Number,
		case_files_list: Array,
		cases_info: Object
	},
	emits: ['files_change', 'note_change'],
	setup(props, { emit }) {
		async function add_file() {
			// Add file to the case
			let files = document.getElementById('formFileMultipleCase').files

			// Create a form with all files upload
			let formData = new FormData();
			for (let i = 0; i < files.length; i++) {
				formData.append("files" + i, files[i]);
			}

			const res = await fetch(
				'/case/' + props.case_id + '/add_files', {
				headers: { "X-CSRFToken": $("#csrf_token").val() },
				method: "POST",
				files: files,
				body: formData
			}
			)
			if (await res.status == 200) {
				document.getElementById('formFileMultipleCase').value = ''
				touchCaseLastModif(props.cases_info)
				emit('files_change')
			}

			await display_toast(res)
		}

		async function delete_file(file) {
			// Delete a file in the case
			const ok = await confirmDelete({
				title: 'Delete file?',
				message: 'Are you sure you want to delete this file? This cannot be undone.',
				detail: file.name
			})
			if (!ok) return
			const res = await postWithCsrf('/case/' + props.case_id + '/delete_case_file/' + file.id)
			if (await res.status == 200) {
				touchCaseLastModif(props.cases_info)
				emit('files_change')
			}
			await display_toast(res)
		}

		async function convert_to_note(file) {
			if (!confirm('Convert "' + file.name + '" to a case note?')) {
				return
			}
			const res = await fetch('/case/' + props.case_id + '/convert_case_file_to_note/' + file.id, {
				headers: { "X-CSRFToken": $("#csrf_token").val() },
				method: "POST"
			})
			if (res.status == 200) {
				let loc = await res.clone().json()
				touchCaseLastModif(props.cases_info)
				if (loc.notes !== undefined) {
					emit('note_change', loc.notes)
				}
			}
			await display_toast(res)
		}

		async function import_image(file) {
			file.importing = true
			try {
				const response = await postWithCsrf(`/case/${props.case_id}/note_images/from_file/${file.id}`)
				if (response.ok) {
					const result = await response.clone().json()
					file.in_note = true
					touchCaseLastModif(props.cases_info)
					emit('files_change')
					emit('note_change', result.notes)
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
	<fieldset class="analyzer-select-case">
        <legend class="analyzer-select-case"><i class="fa-solid fa-file fa-sm me-1"></i><span class="section-title">Files</span></legend>
        <div style="display: flex;" v-if="!cases_info.permission.read_only && cases_info.present_in_case || cases_info.permission.admin">
            <input class="form-control" type="file" id="formFileMultipleCase" multiple/>
            <button class="btn btn-primary btn-sm" @click="add_file()" style="margin-left: 2px;">Submit</button>
        </div>
        <br/>
        <template v-if="case_files_list.length">
            <div class="table-responsive">
                <table class="table table-sm table-hover">
                    <thead>
                        <tr>
                            <th>Filename</th>
                            <th>Upload date</th>
                            <th>Size</th>
                            <th>Type</th>
                            <th v-if="!cases_info.permission.read_only && cases_info.present_in_case || cases_info.permission.admin">Actions</th>
                        </tr>
                    </thead>
                    <tbody>
                        <tr v-for="file in case_files_list" :key="file.id">
                            <td>
                                <a :href="'/case/'+case_id+'/download_case_file/'+file.id">
                                    <i class="fa-solid fa-download me-1"></i>[[ file.name ]]
                                </a>
                            </td>
                            <td>[[ file.upload_date ]]</td>
                            <td><template v-if="file.file_size !== 'Unknown'">[[ (file.file_size / 1024).toFixed(2) ]] KB</template><template v-else>Unknown</template></td>
                            <td>[[ file.file_type ]]</td>
                            <td v-if="!cases_info.permission.read_only && cases_info.present_in_case || cases_info.permission.admin">
                                <button v-if="isNoteRasterFile(file) && file.in_note === false" type="button" class="btn btn-primary btn-sm me-1"
                                        :disabled="file.importing" @click="import_image(file)">Import image into note</button>
                                <button v-else-if="!isNoteRasterFile(file) && (file.name.toLowerCase().endsWith('.txt') || file.name.toLowerCase().endsWith('.csv') || file.name.toLowerCase().endsWith('.json'))"
                                        class="btn btn-primary btn-sm me-1"
                                        @click="convert_to_note(file)"
                                        title="Attempt to convert TXT, CSV or JSON to a case note">
                                    <i class="fa-solid fa-file-export"></i>
                                </button>
                                <span v-else class="btn btn-sm me-1" style="visibility: hidden;">
                                    <i class="fa-solid fa-file-export"></i>
                                </span>
                                <button class="btn btn-danger btn-sm" @click="delete_file(file)" title="Delete file">
                                    <i class="fa-solid fa-trash"></i>
                                </button>
                            </td>
                        </tr>
                    </tbody>
                </table>
            </div>
        </template>
        <p v-else class="text-muted"><i>No files attached to this case.</i></p>
    </fieldset>
    `
}
