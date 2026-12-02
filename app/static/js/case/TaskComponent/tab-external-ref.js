import list_pager, { use_pager } from '/static/js/components/list_pager.js'
import { use_fold, fold_click } from '/static/js/components/fold.js'
import empty_state from '/static/js/components/empty_state.js'
import { display_toast, create_message } from '/static/js/toaster.js'
import { confirmDelete } from '/static/js/confirm.js'
import { touchTaskAndCaseLastModif } from '/static/js/case/helpers.js'

export default {
    delimiters: ['[[', ']]'],
	components: { empty_state, list_pager },
    props: {
        task: Object,
        cases_info: Object
    },
    setup(props) {
        const new_url = Vue.ref('')
        const edit_urls = Vue.reactive({})

        // Same rule as the server (TaskCore.check_external_url): http(s), a host, no spaces.
        // "example.com/x" gets "https://" in front.
        function normalize_url(raw) {
            let url = (raw || '').trim()
            if (!url) return { url, error: 'The URL cannot be empty' }
            if (/\s/.test(url)) return { url, error: 'A URL cannot contain spaces' }
            if (!/^[a-z][a-z0-9+.-]*:/i.test(url)) url = 'https://' + url
            let parsed
            try { parsed = new URL(url) } catch (e) { return { url, error: 'This is not a valid URL' } }
            if (!['http:', 'https:'].includes(parsed.protocol)) return { url, error: 'Only http:// and https:// URLs are allowed' }
            const host = parsed.hostname
            if (!host || !(host.includes('.') || host === 'localhost' || host.startsWith('['))) return { url, error: 'The URL is missing a valid host' }
            return { url, error: null }
        }
        function url_state(raw) {
            if (!raw || !raw.trim()) return ''
            return normalize_url(raw).error ? 'is-invalid' : 'is-valid'
        }
        function host_of(url) { try { return new URL(url).hostname.replace(/^www\./, '') } catch (e) { return url } }
        function path_of(url) { try { const u = new URL(url); return (u.pathname + u.search + u.hash).replace(/^\/$/, '') } catch (e) { return '' } }
        function is_https(url) { return /^https:/i.test(url || '') }
        async function copy_url(url) {
            try { await navigator.clipboard.writeText(url); create_message('URL copied', 'success-subtle', false, 'fas fa-copy') } catch (e) {}
        }
        function open_edit(ref) { edit_urls[ref.id] = ref.url }
        async function create_external_reference(task) {
            const { url, error } = normalize_url(new_url.value)
            $("#textarea-external-ref-error-" + task.id).text(error || "")
            if (error) return

            const res = await fetch("/case/" + task.case_id + "/task/" + task.id + "/create_external_reference", {
                method: "POST",
                headers: {
                    "X-CSRFToken": $("#csrf_token").val(), "Content-Type": "application/json"
                },
                body: JSON.stringify({
                    "url": url
                })
            });
            if (res.status == 200) {
                let loc = await res.json()

                task.external_references.push({ "id": loc["id"], "url": url, "task_id": task.id })
                touchTaskAndCaseLastModif(task, props.cases_info)
                create_message("External reference created", "success-subtle", false, "fas fa-plus")
                new_url.value = ""
                $("#create_external_ref_" + task.id).modal("hide")
            } else {
                await display_toast(res)
            }
        }

        async function edit_external_reference(task, external_ref_id) {
            const { url, error } = normalize_url(edit_urls[external_ref_id])
            $("#edit-external-ref-error-" + external_ref_id).text(error || "")
            if (error) return

            const res = await fetch("/case/" + task.case_id + "/task/" + task.id + "/edit_external_reference/" + external_ref_id, {
                method: "POST",
                headers: {
                    "X-CSRFToken": $("#csrf_token").val(), "Content-Type": "application/json"
                },
                body: JSON.stringify({
                    "url": url
                })
            });
            if (res.status == 200) {
                for (let i in task.external_references) {
                    if (task.external_references[i].id == external_ref_id) {
                        task.external_references[i].url = url
                        break
                    }
                }
                touchTaskAndCaseLastModif(task, props.cases_info)
                $("#edit_external_ref_" + external_ref_id).modal("hide")
            }
            await display_toast(res)
        }

        async function delete_external_reference(task, external_ref_id) {
            const ok = await confirmDelete({
                title: 'Delete external reference?',
                message: 'Are you sure you want to delete this external reference? This cannot be undone.'
            })
            if (!ok) return
            const res = await fetch('/case/' + task.case_id + '/task/' + task.id + "/delete_external_reference/" + external_ref_id)

            if (res.status == 200) {
                const index = task.external_references.findIndex(ref => ref.id == external_ref_id)
                if (index > -1) {
                    task.external_references.splice(index, 1)
                }
                touchTaskAndCaseLastModif(task, props.cases_info)
            }
            await display_toast(res)
        }

        async function convert_to_note(task, external_ref_id) {
            if (!confirm('Convert this external reference to a task note?')) {
                return
            }
            const res = await fetch('/case/' + task.case_id + '/task/' + task.id + '/convert_external_reference_to_note/' + external_ref_id, {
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
            await create_message(loc.message, loc.toast_class, false, loc.icon)
        }

        const refs_pager = use_pager(() => props.task.external_references, 10)
        const refs_fold_ref = use_fold('task.refs')
        return {
            refs_fold: refs_fold_ref, fold_click,
            refs_pager,
            new_url, edit_urls, normalize_url, url_state, host_of, path_of, is_https, copy_url, open_edit,
            create_external_reference,
            edit_external_reference,
            delete_external_reference,
            convert_to_note
        }
    },
    template: `
    <div class="col">
        <div :class="['ct-tab', { 'is-folded': refs_fold }]">
            <div class="ct-tab-bar ct-intro fi-fold-head" @click="fold_click($event, 'task.refs')">
                <span class="ct-intro-icon"><i class="fa-solid fa-globe"></i></span><span class="ct-intro-text">Reports, articles and tickets this task relies on</span><span class="ct-intro-count">[[ (task.external_references || []).length ]] link<span v-if="(task.external_references || []).length !== 1">s</span></span>
                <div class="ms-auto">
                    <button v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin" class="btn btn-primary btn-sm" title="Add new external reference" data-bs-toggle="modal" :data-bs-target="'#create_external_ref_'+task.id">
                        <i class="fa-solid fa-plus me-1"></i> Add
                    </button>
                </div>
                <button type="button" class="fi-fold-btn" @click="refs_fold = !refs_fold" :aria-expanded="!refs_fold" :title="refs_fold ? 'Show' : 'Fold'"><i class="fa-solid fa-chevron-down"></i></button>
            </div>
            <div class="ct-tab-body" v-show="!refs_fold">
                <empty_state v-if="!task.external_references || !task.external_references.length" icon="fa-solid fa-link" title="No external references yet" hint="Link reports, articles or tickets related to this task"></empty_state>
                <template v-else>
                <div class="cl-card">
                    <table class="table cl-table ct-ref-table">
                        <thead>
                            <tr>
                                <th class="cl-col-id">#</th>
                                <th>Link</th>
                                <th class="ct-ref-col-host">Protocol</th>
                                <th class="cl-col-actions">Actions</th>
                            </tr>
                        </thead>
                        <tbody>
                            <template v-for="(external_ref, idx) in task.external_references" :key="external_ref.id">
                            <tr v-if="refs_pager.has(idx)" class="cl-row">
                                <td><span class="cl-id">[[ idx + 1 ]]</span></td>
                                <td class="ct-ref-link">
                                    <a :href="external_ref.url" target="_blank" rel="noopener noreferrer" :title="external_ref.url">
                                        <span class="ct-ref-host">[[ host_of(external_ref.url) ]]</span><span class="ct-ref-path">[[ path_of(external_ref.url) ]]</span>
                                    </a>
                                </td>
                                <td class="ct-ref-col-host">
                                    <span :class="['ct-ref-proto', is_https(external_ref.url) ? 'is-secure' : 'is-plain']" :title="is_https(external_ref.url) ? 'HTTPS' : 'Not encrypted (http)'">
                                        <i :class="is_https(external_ref.url) ? 'fa-solid fa-lock' : 'fa-solid fa-lock-open'"></i>[[ is_https(external_ref.url) ? 'https' : 'http' ]]
                                    </span>
                                </td>
                                <td class="cl-col-actions">
                                    <div class="cl-actions">
                                        <a class="ct-icon-btn" :href="external_ref.url" target="_blank" rel="noopener noreferrer" title="Open in a new tab"><i class="fa-solid fa-arrow-up-right-from-square"></i></a>
                                        <button class="ct-icon-btn" @click="copy_url(external_ref.url)" title="Copy the URL"><i class="fa-regular fa-copy"></i></button>
                                        <template v-if="task.can_edit && cases_info.present_in_case || cases_info.permission.admin">
                                            <button class="ct-icon-btn" title="Edit external reference" data-bs-toggle="modal" :data-bs-target="'#edit_external_ref_'+external_ref.id" @click="open_edit(external_ref)"><i class="fa-solid fa-pen-to-square"></i></button>
                                            <button class="ct-icon-btn ct-icon-btn--success" title="Visit external reference and convert HTML to Markdown" @click="convert_to_note(task, external_ref.id)"><i class="fa-solid fa-file-import"></i></button>
                                            <button class="ct-icon-btn ct-icon-btn--danger" title="Delete external reference" @click="delete_external_reference(task, external_ref.id)"><i class="fa-solid fa-trash"></i></button>
                                        </template>
                                    </div>
                                </td>
                            </tr>
                            </template>
                        </tbody>
                    </table>
                </div>
                <list_pager :pager="refs_pager" noun="reference"></list_pager>
                </template>

                <!-- Modals edit external reference -->
                <div v-for="external_ref in task.external_references" :key="'m'+external_ref.id" class="modal fade fi-modal" :id="'edit_external_ref_'+external_ref.id" tabindex="-1" aria-labelledby="edit_external_ref_modal" aria-hidden="true">
                    <div class="modal-dialog modal-lg">
                        <div class="modal-content">
                            <div class="modal-header">
                                <span class="fi-modal-icon"><i class="fa-solid fa-link"></i></span>
                                <div class="fi-modal-heading">
                                    <h1 class="modal-title" id="edit_external_ref_modal">Edit external reference</h1>
                                    <div class="fi-modal-sub">Change the address of this reference</div>
                                </div>
                                <button class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
                            </div>
                            <div class="modal-body">
                                <label class="fi-label" :for="'edit-external-ref-'+external_ref.id">URL</label>
                                <input type="url" class="form-control" :class="url_state(edit_urls[external_ref.id])" v-model="edit_urls[external_ref.id]"
                                       :id="'edit-external-ref-'+external_ref.id" placeholder="https://…" @keyup.enter="edit_external_reference(task, external_ref.id)"/>
                                <div class="invalid-feedback">[[ normalize_url(edit_urls[external_ref.id]).error ]]</div>
                                <div class="text-danger small mt-1" :id="'edit-external-ref-error-'+external_ref.id"></div>
                            </div>
                            <div class="modal-footer">
                                <button type="button" class="btn btn-outline-secondary" data-bs-dismiss="modal">Cancel</button>
                                <button @click="edit_external_reference(task, external_ref.id)" class="btn btn-primary" :disabled="!!normalize_url(edit_urls[external_ref.id]).error"><i class="fa-solid fa-floppy-disk me-1"></i> Save</button>
                            </div>
                        </div>
                    </div>
                </div>
            </div>
        </div>

        <!-- Modal create external reference -->
        <div class="modal fade fi-modal" :id="'create_external_ref_'+task.id" tabindex="-1" aria-labelledby="create_external_ref_modal" aria-hidden="true">
            <div class="modal-dialog modal-lg">
                <div class="modal-content">
                    <div class="modal-header">
                        <span class="fi-modal-icon"><i class="fa-solid fa-link"></i></span>
                        <div class="fi-modal-heading">
                            <h1 class="modal-title" id="create_external_ref_modal">Add an external reference</h1>
                            <div class="fi-modal-sub">A report, an article or a ticket this task relies on</div>
                        </div>
                        <button class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
                    </div>
                    <div class="modal-body">
                        <label class="fi-label" :for="'textarea-external-ref-'+task.id">URL</label>
                        <input type="url" class="form-control" :class="url_state(new_url)" v-model="new_url" :id="'textarea-external-ref-'+task.id"
                               placeholder="https://example.com/report" @keyup.enter="create_external_reference(task)"/>
                        <div class="invalid-feedback">[[ normalize_url(new_url).error ]]</div>
                        <div v-if="new_url && !normalize_url(new_url).error && normalize_url(new_url).url !== new_url.trim()" class="form-text">Will be saved as <code>[[ normalize_url(new_url).url ]]</code></div>
                        <div class="text-danger small mt-1" :id="'textarea-external-ref-error-'+task.id"></div>
                    </div>
                    <div class="modal-footer">
                        <button type="button" class="btn btn-outline-secondary" data-bs-dismiss="modal">Cancel</button>
                        <button @click="create_external_reference(task)" class="btn btn-primary" :disabled="!!normalize_url(new_url).error"><i class="fa-solid fa-plus me-1"></i> Add</button>
                    </div>
                </div>
            </div>
        </div>
    </div>
	`
}
