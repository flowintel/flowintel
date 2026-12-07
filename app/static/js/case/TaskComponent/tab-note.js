import long_text from '/static/js/components/long_text.js'
import list_pager, { use_pager } from '/static/js/components/list_pager.js'
import { use_fold, fold_click } from '/static/js/components/fold.js'
import empty_state from '/static/js/components/empty_state.js'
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
		long_text,
		list_pager,
		empty_state,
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
		const drafting = ref(false)			// first note of the task being written (no note yet)
		const folded = Vue.reactive({})		// note id -> folded (header only)
		function toggle_note(id) { folded[id] = !folded[id] }
		function note_head_click(e, id) {
			if (e.target.closest('button, a, input, .dropdown-menu')) return
			toggle_note(id)
		}
		function note_preview(text) {
			const line = (text || '').split('\n').map(l => l.replace(/^#+\s*|[*_`>]/g, '').trim()).find(Boolean) || ''
			return line.length > 90 ? line.slice(0, 90) + '…' : line
		}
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
				notes_pager.show_last()
				// open the new note in the editor and bring it into view
				await Vue.nextTick()
				document.getElementById('task-note-' + props.task.id + '-' + loc["note"].id)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
			}
		}

		function start_first_note() {
			note_editor_render.value[0] = ''
			drafting.value = true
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
					drafting.value = false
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
			else if (note_id === -1) {
				drafting.value = false
				note_editor_render.value[0] = props.task.notes[0]?.note ?? ''
			}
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

		const notes_pager = use_pager(() => props.task.notes, 5, [3, 5, 10, 25])
		const notes_fold_ref = use_fold('task.notes')
		return {
		    notes_fold: notes_fold_ref, fold_click,
		    notes_pager,
			note_editor_render,
			is_exporting,
			edit_mode,
			drafting,
			folded,
			toggle_note,
			note_head_click,
			note_preview,
			start_first_note,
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
		<div :class="['ct-tab', { 'is-folded': notes_fold }]">
			<div class="ct-tab-bar ct-actbar fi-fold-head" @click="fold_click($event, 'task.notes')">
				<div class="d-inline-flex gap-1" v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">
					<button v-if="task.notes.length" class="btn btn-primary btn-sm" title="Add a new note" @click="add_notes_task()">
						<i class="fa-solid fa-plus me-1"></i> New note
					</button>
					<a class="btn btn-outline-primary btn-sm" :href="'/analyzer/misp-modules?case_id='+task.case_id+'&task_id='+task.id" title="Analyze the notes with MISP modules">
						<i class="fa-solid fa-magnifying-glass me-1"></i> Analyze
					</a>
				</div>
			    <button type="button" class="fi-fold-btn" @click="notes_fold = !notes_fold" :aria-expanded="!notes_fold" :title="notes_fold ? 'Show' : 'Fold'"><i class="fa-solid fa-chevron-down"></i></button>
			</div>
			<div class="ct-tab-body" v-show="!notes_fold">
				<!-- Task contains notes -->
				<div v-if="task.notes.length" class="ct-notes">
					<template v-for="(task_note, key) in task.notes" :key="task_note.id">
					<div v-if="notes_pager.has(key)" :id="'task-note-'+task.id+'-'+task_note.id"
						 :class="['ct-note', { 'is-editing': edit_mode == task_note.id || !task_note.note }]">

						<!-- Note is not empty -->
						<template v-if="task_note.note">
							<!-- Edit existing note -->
							<template v-if="edit_mode == task_note.id">
								<div class="ct-note-head">
									<span class="cl-id">#[[key+1]]</span>
									<span class="ct-note-state"><i class="fa-solid fa-pen me-1"></i>Editing</span>
									<div class="ct-note-actions">
										<button class="btn btn-outline-secondary btn-sm" :disabled="note_image_uploading[task_note.id] || note_saving[task_note.id]" @click="close_note_editor(task_note.id)" type="button">Cancel</button>
										<button class="btn btn-primary btn-sm" :disabled="note_image_uploading[task_note.id] || note_saving[task_note.id]" @click="modif_note(task, task_note.id, key)" type="button" :id="'note_'+task.id">
											<div hidden>[[task.title]]</div>
											<i class="fa-solid fa-floppy-disk me-1"></i> Save
										</button>
									</div>
								</div>
								<div class="ct-note-body">
									<smart_editor v-model="note_editor_render[key]" mode="markdown" :resolve-variables="resolve_note_preview"
										:image-upload-url="note_image_upload_url" :image-upload-disabled="note_saving[task_note.id]"
										@image-uploading="note_image_uploading[task_note.id] = $event"
										@image-uploaded="(file, token) => on_image_uploaded(task_note.id, file, token)"
										@image-editor-closed="close_note_editor(task_note.id)"></smart_editor>
								</div>
							</template>
							<!-- Render an existing note -->
							<template v-else>
								<div :class="['ct-note-head', 'ct-note-head--fold', { 'is-folded': folded[task_note.id] }]" @click="note_head_click($event, task_note.id)">
									<span class="cl-id">#[[key+1]]</span>
									<div class="ct-note-actions ct-note-actions--left" v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">
										<button class="ct-icon-btn ct-act ct-act--edit" @click="edit_note(task, task_note.id, key)" :id="'note_'+task.id" title="Edit the note">
											<div hidden>[[task.title]]</div>
											<i class="fa-solid fa-pen"></i>
										</button>
										<div class="dropdown">
											<button class="ct-icon-btn ct-act ct-act--cal" data-bs-toggle="dropdown" aria-expanded="false" title="Export the note (PDF / DOCX)">
												<i v-if="!is_exporting" class="fa-solid fa-download"></i>
												<span v-else class="spinner-border spinner-border-sm" aria-hidden="true"></span>
											</button>
											<ul class="dropdown-menu ct-note-export">
												<li><button class="dropdown-item" :disabled="is_exporting" @click="export_notes(task, 'pdf', task_note.id)" title="Export markdown as pdf"><i class="fa-solid fa-file-pdf fa-fw me-2"></i>PDF</button></li>
												<li><button class="dropdown-item" :disabled="is_exporting" @click="export_notes(task, 'docx', task_note.id)" title="Export markdown as docx"><i class="fa-solid fa-file-word fa-fw me-2"></i>DOCX</button></li>
											</ul>
										</div>
										<button class="ct-icon-btn ct-note-del" @click="delete_note(task, task_note.id)" title="Delete the note">
											<i class="fa-solid fa-trash"></i>
										</button>
									</div>
									<span v-if="folded[task_note.id]" class="ct-note-preview" :title="note_preview(task_note.note)">[[ note_preview(task_note.note) ]]</span>
									<button type="button" class="fi-fold-btn ct-note-fold" @click.stop="toggle_note(task_note.id)" :aria-expanded="String(!folded[task_note.id])"
											:title="folded[task_note.id] ? 'Show the note' : 'Fold the note'"><i class="fa-solid fa-chevron-down"></i></button>
								</div>
								<div class="ct-note-body" v-show="!folded[task_note.id]">
									<long_text :max="420">
										<smart_render :code="getResolvedNoteMarkdown(task_note.id, task_note.note)" language="markdown" max-height="none"
											:image-attachment-url="(task.can_edit && cases_info.present_in_case || cases_info.permission.admin) ? note_image_upload_url : ''"
											@image-attached="on_image_attached"></smart_render>
									</long_text>
								</div>
							</template>
						</template>

						<!-- Note is empty (just added): write it -->
						<template v-else>
							<div class="ct-note-head">
								<span class="cl-id">#[[key+1]]</span>
								<span class="ct-note-state"><i class="fa-solid fa-file-circle-plus me-1"></i>New note</span>
								<div class="ct-note-actions" v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">
									<button class="btn btn-outline-secondary btn-sm" type="button"
											:disabled="note_image_uploading[task_note.id] || note_saving[task_note.id]"
											@click="close_note_editor(task_note.id)">Cancel</button>
									<button class="btn btn-outline-danger btn-sm" type="button"
											:disabled="note_image_uploading[task_note.id] || note_saving[task_note.id]"
											@click="delete_note(task, task_note.id)">
										<i class="fa-solid fa-trash me-1"></i> Delete
									</button>
									<button class="btn btn-primary btn-sm" :disabled="note_image_uploading[task_note.id] || note_saving[task_note.id]" @click="modif_note(task, task_note.id, key)" type="button" :id="'note_'+task.id">
										<div hidden>[[task.title]]</div>
										<i class="fa-solid fa-floppy-disk me-1"></i> Save
									</button>
								</div>
							</div>
							<div class="ct-note-body">
								<smart_editor v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin" v-model="note_editor_render[key]" mode="markdown" :resolve-variables="resolve_note_preview"
									:image-upload-url="note_image_upload_url" :image-upload-disabled="note_saving[task_note.id]"
									@image-uploading="note_image_uploading[task_note.id] = $event"
									@image-uploaded="(file, token) => on_image_uploaded(task_note.id, file, token)"
									@image-editor-closed="close_note_editor(task_note.id)"></smart_editor>
								<span v-else class="cl-none fst-italic">Empty note</span>
							</div>
						</template>
					</div>
					</template>
					<list_pager :pager="notes_pager" noun="note"></list_pager>
				</div>

				<!-- Task doesn't contain notes -->
				<template v-else>
					<div v-if="drafting" class="ct-note is-editing">
						<div class="ct-note-head">
							<span class="cl-id">#1</span>
							<span class="ct-note-state"><i class="fa-solid fa-file-circle-plus me-1"></i>New note</span>
							<div class="ct-note-actions">
								<button class="btn btn-outline-secondary btn-sm" :disabled="note_image_uploading[-1] || note_saving[-1]" @click="close_note_editor(-1)" type="button">Cancel</button>
								<button class="btn btn-primary btn-sm" :disabled="note_image_uploading[-1] || note_saving[-1]" @click="modif_note(task, -1, 0)" type="button" :id="'note_'+task.id">
									<div hidden>[[task.title]]</div>
									<i class="fa-solid fa-floppy-disk me-1"></i> Save
								</button>
							</div>
						</div>
						<div class="ct-note-body">
							<smart_editor v-model="note_editor_render[0]" mode="markdown" :resolve-variables="resolve_note_preview"
								:image-upload-url="note_image_upload_url" :image-upload-disabled="note_saving[-1]"
								@image-uploading="note_image_uploading[-1] = $event"
								@image-uploaded="(file, token) => on_image_uploaded(-1, file, token)"
								@image-editor-closed="close_note_editor(-1)"></smart_editor>
						</div>
					</div>
					<empty_state v-else icon="fa-solid fa-note-sticky" title="No notes yet" hint="Write what you found, in markdown">
						<button v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin" class="btn btn-primary btn-sm" @click="start_first_note()">
							<i class="fa-solid fa-pen me-1"></i> Write the first note
						</button>
					</empty_state>
				</template>
			</div>
		</div>
	</div>
    `
}
