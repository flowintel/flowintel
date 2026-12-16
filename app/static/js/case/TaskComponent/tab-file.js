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
	emits: ['misp_change'],
	setup(props, { emit }) {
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
		function on_misp(result) {
			const links = props.task.misp_object_links || []
			const newLink = result.task_link && !links.some(link => link.id === result.task_link.id)
			if (newLink) props.task.misp_object_links = [...links, result.task_link]
			if (result.changed) {
				touchTaskAndCaseLastModif(newLink ? props.task : null, props.cases_info)
				emit('misp_change')
			}
		}
		return { can_edit, on_changed, on_note, on_misp }
	},
	template: `
	<file_manager :case-id="task.case_id" :task-id="task.id" :can-edit="can_edit"
				  @changed="on_changed" @note_change="on_note" @misp_change="on_misp"></file_manager>
	`
}
