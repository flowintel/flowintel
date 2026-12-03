import { display_toast } from '../toaster.js'
import smart_render from '/static/js/components/smart-render.js'
import long_text from '/static/js/components/long_text.js'

export default {
	delimiters: ['[[', ']]'],
	components: {
		smart_render,
		long_text
	},
	props: {
		note_template: Object,
		key_loop: Number,
		notes_list: Array,
		can_edit: {
			type: Boolean,
			default: true
		}
	},
	setup(props) {
		const dayjs = window.dayjs

		async function delete_note_template(note_template, notes_array) {
			const res = await fetch("/tools/delete_note_template/" + note_template.id, {
				method: 'POST',
				headers: {'X-CSRFToken': $('#csrf_token').val()}
			})
			if (await res.status == 200) {
				let index = notes_array.indexOf(note_template)
				if (index > -1)
					notes_array.splice(index, 1)

				var myModalEl = document.getElementById('delete_note_template_modal_' + note_template.id);
				var modal = bootstrap.Modal.getInstance(myModalEl)
				modal.hide();
			}
			display_toast(res)
		}

		function toggleCollapse(id) {
			const collapseEl = document.getElementById('collapse' + id);
			const collapse = bootstrap.Collapse.getOrCreateInstance(collapseEl);
			collapse.toggle();
		}

		return {
			dayjs,
			delete_note_template,
			toggleCollapse
		}
	},
	template: `
	<div class="ct-item ctt-item">
	<div class="ct-head">
		<div class="ct-main" role="button" tabindex="0" :aria-controls="'collapse'+note_template.id"
			@click="toggleCollapse(note_template.id)" @keydown.enter.self="toggleCollapse(note_template.id)">
			<div class="ct-title-row">
				<i class="fa-solid fa-angle-right ct-chevron"></i>
				<span class="cl-id ct-num">#[[ note_template.id ]]</span>
				<a class="ct-title text-reset text-decoration-none" :href="'/tools/note_template_view/'+note_template.id" @click.stop title="Open the note template">[[ note_template.title ]]</a>
				<span v-if="note_template.version" class="ctl-version" title="Version">v[[ note_template.version ]]</span>
			</div>
			<div class="ct-meta">
				<span v-if="note_template.last_modif" :title="'Modified: ' + note_template.last_modif"><i class="fa-solid fa-arrows-rotate"></i>[[ dayjs.utc(note_template.last_modif).fromNow() ]]</span>
				<span v-if="note_template.uuid" :title="'UUID: ' + note_template.uuid"><i class="fa-solid fa-fingerprint"></i><code class="ctl-uuid">[[ note_template.uuid ]]</code></span>
			</div>
			<div class="ct-desc">
				<span v-if="note_template.description" class="ntl-desc">[[ note_template.description ]]</span>
				<span v-else class="cl-none fst-italic">No description</span>
			</div>
			<div class="ct-foot">
				<span class="cl-none small"><i class="fa-solid fa-eye me-1"></i>Click to preview the content</span>
				<div class="ct-actions" @click.stop @keydown.stop>
					<a class="ct-icon-btn" :href="'/tools/note_template_view/'+note_template.id" title="Open the note template">
						<i class="fa-solid fa-arrow-up-right-from-square fa-fw"></i>
					</a>
					<template v-if="can_edit">
						<a class="ct-icon-btn ct-act ct-act--edit" :href="'/tools/edit_note_template_view/'+note_template.id" title="Edit the note template">
							<i class="fa-solid fa-pen-to-square fa-fw"></i>
						</a>
						<button type="button" class="ct-icon-btn ct-icon-btn--danger" title="Delete the note template" data-bs-toggle="modal"
							:data-bs-target="'#delete_note_template_modal_'+note_template.id">
							<i class="fa-solid fa-trash fa-fw"></i>
						</button>
					</template>
				</div>
			</div>
		</div>
	</div>

	<!-- Modal delete note template -->
	<div v-if="can_edit" class="modal fade fi-modal" :id="'delete_note_template_modal_'+note_template.id" tabindex="-1" aria-hidden="true">
		<div class="modal-dialog">
			<div class="modal-content">
				<div class="modal-header">
					<span class="fi-modal-icon fi-modal-icon--danger"><i class="fa-solid fa-trash"></i></span>
					<div class="fi-modal-heading">
						<h1 class="modal-title">Delete '[[note_template.title]]'?</h1>
						<div class="fi-modal-sub">The note template is removed. Notes already written from it stay.</div>
					</div>
					<button class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
				</div>
				<div class="modal-footer">
					<button type="button" class="btn btn-outline-secondary" data-bs-dismiss="modal">Cancel</button>
					<button class="btn btn-danger" @click="delete_note_template(note_template, notes_list)">
						<i class="fa-solid fa-trash me-1"></i> Delete
					</button>
				</div>
			</div>
		</div>
	</div>

	<!-- Collapse Part: content preview (editing happens on the edit page) -->
	<div class="collapse" :id="'collapse'+note_template.id">
		<div class="task-panel ct-panel">
			<span class="ct-tab-sub mt-3 d-block"><i class="fa-solid fa-file-lines"></i>Content</span>
			<div class="ct-note mt-2">
				<div class="ct-note-body">
					<long_text v-if="note_template.content" :max="420"><smart_render :code="note_template.content" language="markdown" max-height="none"></smart_render></long_text>
					<span v-else class="cl-none fst-italic">No content</span>
				</div>
			</div>
		</div>
	</div>
	</div>
	`
}
