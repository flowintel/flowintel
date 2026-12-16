// Files of a case: the shared file manager (folders, moves, upload with progress, zip), the same as in a task.
// The case view also shows, read only, the files of every task (Tasks folder).
import file_manager from '/static/js/components/file_manager.js'
import { touchCaseLastModif } from './helpers.js'

export default {
	delimiters: ['[[', ']]'],
	components: { file_manager },
	props: {
		case_id: Number,
		cases_info: Object,
	},
	emits: ['files_change', 'note_change', 'misp_change'],
	setup(props, { emit }) {
		const can_edit = Vue.computed(() => !!(props.cases_info && (!props.cases_info.permission.read_only && props.cases_info.present_in_case || props.cases_info.permission.admin)))
		let first = true
		function on_changed() {
			if (!first) { touchCaseLastModif(props.cases_info); emit('files_change') }
			first = false
		}
		function on_note(loc) { if (loc && loc.notes !== undefined) emit('note_change', loc.notes) }
		function on_misp(result) {
			if (result.changed) {
				touchCaseLastModif(props.cases_info)
				emit('misp_change')
			}
		}
		return { can_edit, on_changed, on_note, on_misp }
	},
	template: `
	<file_manager :case-id="case_id" :can-edit="can_edit" @changed="on_changed" @note_change="on_note" @misp_change="on_misp"></file_manager>
	`
}
