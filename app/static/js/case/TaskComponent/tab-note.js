import { postWithCsrf } from '/static/js/csrf.js'
import { postNoteExport } from '/static/js/case/note-export.js'
import { display_toast } from '/static/js/toaster.js'
import { discardNoteImages, keepNoteImageDraftsAlive } from '/static/js/case/note-image-drafts.js'
import { confirmDelete } from '/static/js/confirm.js'
import { touchTaskAndCaseLastModif } from '/static/js/case/helpers.js'
import smart_editor from '/static/js/components/smart-editor.js'
import smart_render from '/static/js/components/smart-render.js'
const { computed, ref, onMounted, onBeforeUnmount } = Vue
export default {
	delimiters: ['[[', ']]'],
	components: {
		smart_editor,
		smart_render
	},
	props: {
		cases_info: Object,
		task: Object
	},
	emits: ['note-files-deleted'],
	setup(props, { emit }) {
		const is_exporting = ref(false)		 	// Boolean to display a spinner when exporting
		const note_editor_render = ref([])		// Notes display in mermaid
		const edit_mode = ref(-1)			// Boolean use when the note is in edit mode
		const note_image_uploading = ref({})
		const note_saving = ref({})
		const draft_image_tokens = new Map()
		const notes_closed_while_saving = new Set()
		let stop_draft_renewal
		const note_image_upload_url = computed(() => `/case/${props.task.case_id}/task/${props.task.id}/note_images`)
		// Resolved markdown source (not pre-rendered HTML) by note id — fed to
		// <smart_render>, which does its own marked + mermaid rendering, including
		// turning the ⟪@var⦂value⟫ markers left by resolveNoteVariables(mark=true)
		// into styled spans itself, after marked.parse(). Never post-process those
		// markers here — see renderMarkdown() in markdown-render.js.
		const resolved_notes_markdown = ref({})

		if (props.task.notes.length) {
			for (let i in props.task.notes) {
				note_editor_render.value[i] = props.task.notes[i].note		// If this task has notes
			}
		} else {
			note_editor_render.value[0] = ""
		}

		// Resolve @variables in a note for rendering
		async function resolveNoteVars(noteId, noteText) {
			if (!noteText || !window.FlowintelNoteVariables || !window.FlowintelNoteVariables.hasVariables(noteText)) {
				resolved_notes_markdown.value[noteId] = noteText || ''
				return
			}
			// Resolve with markers embedded in the markdown source; <smart_render>
			// converts them to styled spans itself, after marked.parse().
			resolved_notes_markdown.value[noteId] = await window.FlowintelNoteVariables.resolveNoteVariables(
				props.task.case_id, noteText, props.task.id, true
			)
		}

		// Passed as :resolve-variables to <smart_editor> for every note's editor —
		// resolves @this.case.title / @this.task.title style references to real values
		// in the live preview. Shared across all notes since they're all in this same
		// task/case context. Returns raw markdown with ⟪@var⦂value⟫ markers still
		// embedded — <smart_editor> renders this through the shared renderMarkdown()
		// pipeline, which resolves the markers into markup only after marked.parse(),
		// so a resolved value can never reach the renderer as live HTML.
		async function resolve_note_preview(text) {
			return await window.FlowintelNoteVariables.resolveNoteVariables(
				props.task.case_id, text, props.task.id, true
			)
		}

		// Resolve all notes on mount
		async function resolveAllNotes() {
			const promises = []
			for (let note of props.task.notes) {
				if (note.note) {
					promises.push(resolveNoteVars(note.id, note.note))
				}
			}
			if (promises.length) {
				await Promise.all(promises)
			}
		}

		// Get resolved markdown source for a note (falls back to raw text), fed to
		// <smart_render> which renders it (marked + mermaid) itself.
		function getResolvedNoteMarkdown(noteId, rawNote) {
			if (resolved_notes_markdown.value[noteId] !== undefined) {
				return resolved_notes_markdown.value[noteId]
			}
			return rawNote || ''
		}


		async function add_notes_task() {
			// Create a new empty note in the task
			const res = await postWithCsrf('/case/' + props.task.case_id + '/create_note/' + props.task.id)

			if (await res.status == 200) {
				touchTaskAndCaseLastModif(props.task, props.cases_info)
				let loc = await res.json()
				props.task.notes.push(loc["note"])
				let key = props.task.notes.length - 1
				note_editor_render.value[key] = ""
			}
		}

		async function delete_note(task, note_id) {
			const ok = await confirmDelete({
				title: 'Delete note?',
				message: 'This permanently deletes the task note.',
				detail: 'Uploaded images used only by this note will also be deleted from Files.',
			})
			if (!ok) return
			// Delete a note of the task
			const res = await postWithCsrf('/case/' + task.case_id + '/delete_note/' + task.id + '?note_id=' + note_id)

			if (res.ok) {
				const result = await res.clone().json()
				if (result.deleted_file_ids?.length) emit('note-files-deleted', result.deleted_file_ids)
				touchTaskAndCaseLastModif(task, props.cases_info)

				delete resolved_notes_markdown.value[note_id]
				const key = task.notes.findIndex(note => note.id === note_id)
				if (key !== -1) {
					note_editor_render.value.splice(key, 1)
					task.notes.splice(key, 1)
				}

				if (!props.task.notes.length) {
					note_editor_render.value = [""]
				}
			}
			display_toast(res)
		}

		async function edit_note(task, note_id, key) {
			// Edit the note of the task
			edit_mode.value = note_id

			const res = await fetch('/case/' + task.case_id + '/get_note/' + task.id + '?note_id=' + note_id)
			let loc = await res.json()
			task.notes[key].note = loc["note"]
			note_editor_render.value[key] = loc["note"]
		}

		async function export_notes(task, type, note_id) {
			// Export notes in different format and download it
			is_exporting.value = true
			let filename = `task_note.${type}`

			try {
				const source = task.notes.find(note => note.id === note_id)?.note
				const markdown = await window.FlowintelNoteVariables.resolveNoteVariables(task.case_id, source, task.id)
				const res = await postNoteExport('/case/' + task.case_id + '/task/' + task.id + '/export_notes?type=' + type + "&note_id=" + note_id, markdown)
				const contentType = (res.headers.get("content-type") || "").toLowerCase()
				if (res.status !== 200 || contentType.includes("application/json")) {
					await display_toast({message: "There is an error during export", toast_class: "danger-subtle"}, true)
					return
				}

				const disposition = res.headers.get("content-disposition")
				if (disposition) {
					const match = disposition.match(/filename\*?=(?:UTF-8''|\")?([^\";]+)\"?/i)
					if (match && match[1]) {
						try {
							filename = decodeURIComponent(match[1])
						} catch (e) {
							filename = match[1]
						}
					}
				}

				const data = await res.blob()
				var a = document.createElement("a")
				a.href = window.URL.createObjectURL(data)
				a.download = filename
				a.click()
			} catch (e) {
				await display_toast({message: "There is an error during export", toast_class: "danger-subtle"}, true)
			} finally {
				is_exporting.value = false
			}
		}

		async function modif_note(task, note_id, key) {
			if (note_image_uploading.value[note_id] || note_saving.value[note_id]) return
			let notes_loc = note_editor_render.value[key] ?? ''
			if (notes_loc.trim().length == 0) {
				notes_loc = notes_loc.trim()
			}
			note_saving.value[note_id] = true
			try {
				const res_msg = await fetch(`/case/${task.case_id}/modif_note/${task.id}?note_id=${note_id}`, {
					headers: { "X-CSRFToken": $("#csrf_token").val(), "Content-Type": "application/json" },
					method: "POST",
					body: JSON.stringify({ notes: notes_loc, draft_image_tokens: draft_image_tokens.get(note_id) })
				})
				if (!res_msg.ok) {
					await display_toast(res_msg)
					return
				}

				const loc = await res_msg.json()
				draft_image_tokens.delete(note_id)
				if (loc.deleted_file_ids?.length) emit('note-files-deleted', loc.deleted_file_ids)
				edit_mode.value = -1
				touchTaskAndCaseLastModif(task, props.cases_info)
				if (note_id === -1) {
					task.notes.push(loc.note)
				} else {
					task.notes[key].note = notes_loc
				}

				// Re-resolve variables after save
				if (window.FlowintelNoteVariables) {
					window.FlowintelNoteVariables.clearVariableCache()
				}
				await resolveNoteVars(loc.note.id, notes_loc)

				if (!notes_loc) {
					note_editor_render.value[key] = "\n\n"
				}
			} finally {
				delete note_saving.value[note_id]
				if (notes_closed_while_saving.delete(note_id)) discard_note_draft(note_id)
			}
		}

		function on_image_uploaded(note_id, file, draft_token) {
			if (draft_token) {
				if (!draft_image_tokens.has(note_id)) draft_image_tokens.set(note_id, [])
				draft_image_tokens.get(note_id).push(draft_token)
			}
			touchTaskAndCaseLastModif(props.task, props.cases_info)
		}

		function on_image_attached(file) {
			if (!props.task.files.some(existing => existing.id === file.id)) props.task.files.push(file)
			touchTaskAndCaseLastModif(props.task, props.cases_info)
		}

		async function discard_note_draft(note_id, keepalive = false) {
			if (note_saving.value[note_id]) {
				notes_closed_while_saving.add(note_id)
				return
			}
			const tokens = draft_image_tokens.get(note_id)
			if (!tokens?.length) return
			draft_image_tokens.delete(note_id)
			try {
				const deleted = await discardNoteImages(note_image_upload_url.value, tokens, { keepalive })
				if (deleted.length) props.task.files = props.task.files.filter(file => !deleted.includes(file.id))
			} catch (error) {
				draft_image_tokens.set(note_id, [...tokens, ...(draft_image_tokens.get(note_id) ?? [])])
				if (!keepalive) await display_toast({ message: error.message, toast_class: 'danger-subtle' })
			}
		}

		function close_note_editor(note_id) {
			const key = props.task.notes.findIndex(note => note.id === note_id)
			if (key >= 0) note_editor_render.value[key] = props.task.notes[key].note ?? ''
			else if (note_id === -1 && !props.task.notes.length) note_editor_render.value[0] = ''
			if (edit_mode.value === note_id) edit_mode.value = -1
			return discard_note_draft(note_id)
		}

		function discard_open_drafts(keepalive = false) {
			for (const note_id of draft_image_tokens.keys()) discard_note_draft(note_id, keepalive)
		}

		function discard_drafts_on_pagehide(event) {
			if (!event.persisted) discard_open_drafts(true)
		}

		onMounted(async () => {
			window.addEventListener('pagehide', discard_drafts_on_pagehide)
			stop_draft_renewal = keepNoteImageDraftsAlive(() => note_image_upload_url.value,
				() => [...draft_image_tokens.values()].flat())
			await resolveAllNotes()
		})
		onBeforeUnmount(() => {
			window.removeEventListener('pagehide', discard_drafts_on_pagehide)
			stop_draft_renewal?.()
			discard_open_drafts()
		})

		return {
			note_editor_render,
			is_exporting,
			edit_mode,
			note_image_uploading,
			note_saving,
			note_image_upload_url,
			on_image_uploaded,
			on_image_attached,
			close_note_editor,
			resolved_notes_markdown,
			resolve_note_preview,

			add_notes_task,
			delete_note,
			edit_note,
			export_notes,
			modif_note,
			getResolvedNoteMarkdown,
		}
	},
	template: `
	<div>
		<div class="task-section">
			<div class="task-section-header">
				<i class="fa-solid fa-note-sticky fa-sm me-1"></i><span class="section-title">Notes</span>
				<div class="ms-auto">
					<template v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">
						<button class="btn btn-outline-primary btn-sm me-1" title="Add notes" @click="add_notes_task()">
							<i class="fa-solid fa-plus fa-fw"></i>
						</button>
					</template>
					<a v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin" 
					   class="btn btn-outline-primary btn-sm" :href="'/analyzer/misp-modules?case_id='+task.case_id+'&task_id='+task.id" 
						title="Analyze notes">
						<i class="fa-solid fa-magnifying-glass fa-fw"></i>
					</a>
				</div>
			</div>
			<div class="task-section-body">
				<!-- Task contains notes -->
				<div v-if="task.notes.length">
					<template v-for="task_note, key in task.notes" :key="task_note.id">
						<!-- Note is not empty -->
						<template v-if="task_note.note">
							<!-- Edit existing note -->
							<template v-if="edit_mode == task_note.id">
								<div style="display: flex; align-items: center; margin-bottom: 10px;">
									<h5 style="margin: 0; margin-right: 10px;">#[[key+1]]</h5>
									<button class="btn btn-primary btn-sm" :disabled="note_image_uploading[task_note.id] || note_saving[task_note.id]" @click="modif_note(task, task_note.id, key)" type="button" :id="'note_'+task.id">
										<div hidden>[[task.title]]</div>
										<small><i class="fa-solid fa-floppy-disk"></i></small> Save
									</button>
									<button class="btn btn-outline-secondary btn-sm ms-2" :disabled="note_image_uploading[task_note.id] || note_saving[task_note.id]" @click="close_note_editor(task_note.id)">Discard</button>
								</div>
								<smart_editor v-model="note_editor_render[key]" mode="markdown" :resolve-variables="resolve_note_preview" class="mb-3"
									:image-upload-url="note_image_upload_url" :image-upload-disabled="note_saving[task_note.id]"
									@image-uploading="note_image_uploading[task_note.id] = $event"
									@image-uploaded="(file, token) => on_image_uploaded(task_note.id, file, token)"
									@image-editor-closed="close_note_editor(task_note.id)"></smart_editor>
							</template>
							<!-- Render an existing note -->
							<template v-else>
								<div style="display: flex; align-items: center; margin-bottom: 10px;">
									<h5 style="margin: 0; margin-right: 10px;">#[[key+1]]</h5>
									<template v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">
										<button class="btn btn-primary btn-sm" @click="edit_note(task, task_note.id, key)" :id="'note_'+task.id">
											<div hidden>[[task.title]]</div>
											<small><i class="fa-solid fa-pen"></i></small> Edit
										</button>
										<div class="btn-group" style="margin-left: 3px;">
											<button class="btn btn-secondary btn-sm dropdown-toggle" data-bs-toggle="dropdown" aria-expanded="false">
												<small><i class="fa-solid fa-download"></i></small> Export
											</button>
											<ul class="dropdown-menu">
												<li>
													<button v-if="!is_exporting" class="btn btn-link" @click="export_notes(task, 'pdf', task_note.id)" title="Export markdown as pdf">PDF</button>
													<button v-else class="btn btn-link" disabled>
														<span class="spinner-border spinner-border-sm" aria-hidden="true"></span>
														<span role="status">Loading...</span>
													</button>
												</li>
												<li>
													<button v-if="!is_exporting" class="btn btn-link" @click="export_notes(task, 'docx', task_note.id)" title="Export markdown as docx">DOCX</button>
													<button v-else class="btn btn-link" disabled>
														<span class="spinner-border spinner-border-sm" aria-hidden="true"></span>
														<span role="status">Loading...</span>
													</button>
												</li>
											</ul>
										</div>
										<button class="btn btn-danger btn-sm" @click="delete_note(task, task_note.id)" style="margin-left: 3px;">
											<small><i class="fa-solid fa-trash"></i></small> Delete
										</button>
									</template>
								</div>
								<smart_render :code="getResolvedNoteMarkdown(task_note.id, task_note.note)" language="markdown" class="mb-3"
									:image-attachment-url="(task.can_edit && cases_info.present_in_case || cases_info.permission.admin) ? note_image_upload_url : ''"
									@image-attached="on_image_attached"></smart_render>
							</template>
						</template>
						<!-- Note is empty -->
						<template v-else>
							<div style="display: flex; align-items: center; margin-bottom: 10px;">
								<h5 style="margin: 0; margin-right: 10px;">#[[key+1]]</h5>
								<template v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">
										<button class="btn btn-primary btn-sm" :disabled="note_image_uploading[task_note.id] || note_saving[task_note.id]" @click="modif_note(task, task_note.id, key)" type="button" :id="'note_'+task.id">
										<div hidden>[[task.title]]</div>
										<small><i class="fa-solid fa-plus fa-fw"></i></small>
										Create
									</button>
										<button class="btn btn-outline-secondary btn-sm ms-2" :disabled="note_image_uploading[task_note.id] || note_saving[task_note.id]" @click="close_note_editor(task_note.id)">Discard</button>
									<button class="btn btn-danger btn-sm" @click="delete_note(task, task_note.id)" style="margin-left: 3px;">
										<small><i class="fa-solid fa-trash fa-fw"></i></small> Delete
									</button>
								</template>
							</div>
							<template v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">
								<smart_editor v-model="note_editor_render[key]" mode="markdown" :resolve-variables="resolve_note_preview" class="mb-3"
									:image-upload-url="note_image_upload_url" :image-upload-disabled="note_saving[task_note.id]"
									@image-uploading="note_image_uploading[task_note.id] = $event"
									@image-uploaded="(file, token) => on_image_uploaded(task_note.id, file, token)"
									@image-editor-closed="close_note_editor(task_note.id)"></smart_editor>
							</template>
						</template>
					</template>
				</div>

				<!-- Task doesn't contains notes -->
				<div v-else>
					<template v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">
						<div>
							<button class="btn btn-primary btn-sm" :disabled="note_image_uploading[-1] || note_saving[-1]" @click="modif_note(task, -1, 0)" type="button" :id="'note_'+task.id">
								<div hidden>[[task.title]]</div>
								<small><i class="fa-solid fa-plus fa-fw"></i></small> Create
							</button>
							<button class="btn btn-outline-secondary btn-sm ms-2" :disabled="note_image_uploading[-1] || note_saving[-1]" @click="close_note_editor(-1)">Discard</button>
						</div>
						<smart_editor v-model="note_editor_render[0]" mode="markdown" :resolve-variables="resolve_note_preview" class="mb-3"
							:image-upload-url="note_image_upload_url" :image-upload-disabled="note_saving[-1]"
							@image-uploading="note_image_uploading[-1] = $event"
							@image-uploaded="(file, token) => on_image_uploaded(-1, file, token)"
							@image-editor-closed="close_note_editor(-1)"></smart_editor>
					</template>
				</div>
			</div>
		</div>
	</div>
    `
}
