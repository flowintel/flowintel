// Info tab of a task: same meta grid as the case header (case-meta-grid / case-meta-item)
export default {
	delimiters: ['[[', ']]'],
	props: {
		task: Object
	},
	setup() {
		function since(d) { return d ? dayjs.utc(d).fromNow() : '' }
		function copy_uuid(uuid) { navigator.clipboard?.writeText(uuid) }
		return { since, copy_uuid }
	},
	template: `
	<div class="case-meta-grid ct-info-grid">
		<div class="case-meta-item" :title="'Created: ' + task.creation_date">
			<i class="fa-solid fa-calendar-plus fa-fw"></i>
			<span class="meta-label">Created</span>
			<span class="meta-value">[[ task.creation_date ]] <small class="text-body-secondary">([[ since(task.creation_date) ]])</small></span>
		</div>
		<div class="case-meta-item" v-if="task.last_modif" :title="'Modified: ' + task.last_modif">
			<i class="fa-solid fa-clock-rotate-left fa-fw"></i>
			<span class="meta-label">Modified</span>
			<span class="meta-value">[[ since(task.last_modif) ]]</span>
		</div>
		<div :class="['case-meta-item', { 'case-meta-deadline': task.deadline }]" :title="task.deadline ? 'Deadline: ' + task.deadline : 'No deadline'">
			<i class="fa-solid fa-calendar-check fa-fw"></i>
			<span class="meta-label">Deadline</span>
			<span class="meta-value">
				<template v-if="task.deadline">[[ task.deadline ]] <small>([[ since(task.deadline) ]])</small></template>
				<span v-else class="text-body-secondary fst-italic">None</span>
			</span>
		</div>
		<div class="case-meta-item">
			<i class="fa-solid fa-clock fa-fw"></i>
			<span class="meta-label">Time required</span>
			<span class="meta-value">
				<template v-if="task.time_required">[[ task.time_required ]]</template>
				<span v-else class="text-body-secondary fst-italic">Not set</span>
			</span>
		</div>
		<div class="case-meta-item case-meta-uuid">
			<i class="fa-solid fa-fingerprint fa-fw"></i>
			<span class="meta-label">UUID</span>
			<code class="meta-value">[[ task.uuid ]]</code>
			<button type="button" class="ct-icon-btn ct-icon-btn--xs" @click="copy_uuid(task.uuid)" title="Copy the UUID"><i class="fa-regular fa-copy"></i></button>
		</div>
	</div>
    `
}
