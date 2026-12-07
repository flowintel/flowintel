// Files of a task: the shared file manager (folders, moves, upload with progress, zip).
import file_manager from '/static/js/components/file_manager.js'
import { touchTaskAndCaseLastModif } from '/static/js/case/helpers.js'

export default {
	delimiters: ['[[', ']]'],
	components: { file_manager },
	props: {
		cases_info: Object,
		task: Object
	},
	setup(props) {
		const can_edit = Vue.computed(() => !!(props.task.can_edit && props.cases_info.present_in_case || props.cases_info.permission.admin))
		let first = true
		function on_changed(files) {
			// keep the counters of the card / table up to date
			props.task.files = files
			if (!first) touchTaskAndCaseLastModif(props.task, props.cases_info)
			first = false
		}
		function on_note(loc) {
			if (loc && loc.note) {
				props.task.notes.push(loc.note)
				props.task.nb_notes = (props.task.nb_notes || 0) + 1
			}
		}
		return { can_edit, on_changed, on_note }
	},
	template: `
	<file_manager :case-id="task.case_id" :task-id="task.id" :can-edit="can_edit"
				  @changed="on_changed" @note_change="on_note"></file_manager>
	`
}
