import { postWithCsrf } from '/static/js/csrf.js'
import {display_toast} from '../toaster.js'
import {canModifyPrivilegedCase, canForkPrivilegedCase} from './helpers.js'
const { ref, computed } = Vue
export default {
    delimiters: ['[[', ']]'],
	props: {
		cases_info: Object,
		status_info: Object
	},
	setup(props) {
        const selected_merge = ref({})
        const selected_merge_input = ref("")
    const can_manage_templates = window.can_manage_templates || false

        const canModifyCase = computed(() => {
            return canModifyPrivilegedCase(props.cases_info)
        })

        const canForkCase = computed(() => {
            return canForkPrivilegedCase(props.cases_info)
        })

        async function delete_case(case_id){
            const res = await fetch('/case/' + case_id.toString() + '/delete', {
                method: 'POST',
                headers: {'X-CSRFToken': $('#csrf_token').val()}
            })
            if (await res.status == 200)
                return window.location.href="/case"
            display_toast(res)
        }

        async function complete_case(case_loc){
            const res = await postWithCsrf('/case/' + case_loc.id + '/complete_case')
            if (await res.status == 200){
                if(props.status_info.status.find(s => s.id === case_loc.status_id)?.name == 'Finished'){
                    for(let i in props.status_info.status){
                        if(props.status_info.status[i].name == 'Created')
                        case_loc.status_id = props.status_info.status[i].id
                    }
                    if(case_loc.status_id == status)
                        case_loc.status_id = 1

                        await fetch('/case/' + case_loc.id + '/change_status',{
                            headers: { "X-CSRFToken": $("#csrf_token").val(), "Content-Type": "application/json" },
                            method: "POST",
                            body: JSON.stringify({"status": case_loc.status_id})
                        })
                }else{
                    for(let i in props.status_info.status){
                        if(props.status_info.status[i].name == 'Finished'){
                            case_loc.status_id = props.status_info.status[i].id
                            await fetch('/case/' + case_loc.id + '/change_status',{
                                headers: { "X-CSRFToken": $("#csrf_token").val(), "Content-Type": "application/json" },
                                method: "POST",
                                body: JSON.stringify({"status": case_loc.status_id})
                            })
                            break
                        }
                    }
                }
                return window.location.href="/case"
            }
            display_toast(res)
        }

        async function fork_case(case_id){
            if(await fetch_case_title($("#case_title_fork").val())){
                $("#collapseForkBody").append(
                    $("<span>").text("Already exist").css("color", 'red')
                )
            }else{
                const res = await fetch("/case/" + case_id + "/fork",{
                    headers: { "X-CSRFToken": $("#csrf_token").val(), "Content-Type": "application/json" },
                    method: "POST",
                    body: JSON.stringify({"case_title_fork": $("#case_title_fork").val()})
                })
                if (await res.status != 201){
                    let res_json = await res.json()
                    display_toast(res_json)
                    return
                }else{
                    let loc = await res.json()
                    window.location.href="/case/" + loc["new_case_id"]
                }
            }
        }

        function isCurrentCase(candidate){
            if(!candidate) return false
            const curId = props.cases_info && props.cases_info.case ? props.cases_info.case.id : null
            const curUuid = props.cases_info && props.cases_info.case ? props.cases_info.case.uuid : null
            const curTitle = props.cases_info && props.cases_info.case ? props.cases_info.case.title : null
            if(typeof candidate === 'object'){
                if(curId != null && candidate.id != null && String(candidate.id) === String(curId)) return true
                if(curUuid && candidate.uuid && candidate.uuid === curUuid) return true
                if(curTitle && candidate.title && candidate.title === curTitle) return true
                return false
            }
            const s = String(candidate).trim()
            if(curId != null && s === String(curId)) return true
            if(curUuid && s === curUuid) return true
            return false
        }

        async function merge_case() {
            let ocid = selected_merge_input.value && selected_merge_input.value.trim() ? selected_merge_input.value.trim() : (selected_merge.value.id || "")
            if(!ocid){
                display_toast({message: "No target case selected", toast_class: "warning-subtle"})
                return
            }
            if(isCurrentCase(ocid) || isCurrentCase(selected_merge.value)){
                display_toast({message: "Cannot merge a case into itself", toast_class: "warning-subtle"})
                return
            }
            const res = await fetch('/case/' + props.cases_info.case.id + '/merge/' + ocid, {
                method: 'POST',
                headers: {'X-CSRFToken': $('#csrf_token').val()}
            })
            if(await res.status == 200)
                return window.location.href = "/case/" + ocid
            display_toast(res)
        }

        function merge_case_modal() {
            var myModal = new bootstrap.Modal(document.getElementById("merge_case_modal"), {});
            myModal.show();
            $('.merge-case-ajax').select2({
                ajax: {
                    url: '/case/search',
                    data: function (params) {
                        var query = {
                            text: params.term
                        }
                        // Query parameters will be ?text=[term]
                        return query;
                    },
                    processResults: function (data) {
                        let case_for_merge = []
                        for(let i in data.cases){
                            const c = data.cases[i]
                            if(isCurrentCase(c)) continue
                            case_for_merge.push({id: c.id, text: c.title, title: c.title, uuid: c.uuid, description: c.description})
                        }
                        
                        return {
                            results: case_for_merge
                        };
                    }
                },
                minimumInputLength: 1,
                width: "50%",
                dropdownParent: $('#merge_case_modal')
            });

            // when user types an id/uuid in the input, try to fetch the case preview
            $('#merge_case_input').on('input', async function () {
                const val = $(this).val().trim()
                selected_merge_input.value = val
                if(!val){
                    selected_merge.value = {}
                    return
                }
                if(isCurrentCase(val)){
                    selected_merge.value = {}
                    selected_merge_input.value = ''
                    display_toast({message: "Cannot merge a case into itself", toast_class: "warning-subtle"})
                    return
                }
                try{
                    const res = await fetch('/case/get_case/' + encodeURIComponent(val))
                    if(await res.status == 200){
                        const data = await res.json()
                        if(data && isCurrentCase(data)){
                            selected_merge.value = {}
                            selected_merge_input.value = ''
                            display_toast({message: "Cannot merge a case into itself", toast_class: "warning-subtle"})
                            return
                        }
                        selected_merge.value = data || {}
                    }else{
                        selected_merge.value = {}
                    }
                }catch(e){
                    selected_merge.value = {}
                }
            })

            $('.merge-case-ajax').on('change.select2', function (e) {
                const sel = $(this).select2('data')[0]
                if(sel && isCurrentCase(sel)){
                    selected_merge.value = {}
                    selected_merge_input.value = ''
                    $('#merge_case_input').val('')
                    $(this).val(null).trigger('change')
                    display_toast({message: "Cannot merge a case into itself", toast_class: "warning-subtle"})
                    return
                }
                selected_merge.value = sel
                selected_merge_input.value = ''
                $('#merge_case_input').val('')
            })

            $('.merge-case-ajax').on('select2:open', function () {
                // Timeout is needed to ensure the input is rendered
                setTimeout(() => {
                    document.querySelector('.select2-container--open .select2-search__field').focus();
                }, 0);
            });
        }

        async function fetch_case_title(case_title_fork){
            const res = await fetch("/case/check_case_title_exist?title="+case_title_fork)
            let loc = await res.json()
            if(loc["title_already_exist"]){
                return true
            }
            return false
        }

        async function create_template(case_id){
            if (!can_manage_templates) {
                return
            }
            if(await fetch_case_template_title($("#case_title_template").val())){
                $("#collapseTemplateBody").append(
                    $("<span>").text("Already exist").css("color", 'red')
                )
            }else{
                const res = await fetch("/case/" + case_id + "/create_template",{
                    headers: { "X-CSRFToken": $("#csrf_token").val(), "Content-Type": "application/json" },
                    method: "POST",
                    body: JSON.stringify({"case_title_template": $("#case_title_template").val()})
                })
                let loc = await res.json()
                window.location.href="/templating/case/" + loc["template_id"]
            }
        }
        async function fetch_case_template_title(case_title_template){
            const res = await fetch("/case/check_case_template_title_exist?title="+case_title_template)
            let loc = await res.json()
            if(loc["title_already_exist"]){
                return true
            }
            return false
        }

		return {
            selected_merge,
            canModifyCase,
        canForkCase,
            can_manage_templates,
            delete_case,
			complete_case,
            fork_case,
            create_template,
            merge_case_modal,
            merge_case
		}
    },
	template: `
        <div v-if="cases_info && (!cases_info.permission.read_only && cases_info.present_in_case || cases_info.permission.admin)">
            <span v-if="cases_info.case.completed" 
                  :title="!canModifyCase ? 'You cannot revive a privileged case' : 'Revive the case'"
                  style="margin-right:10px;">
                <button class="btn btn-secondary" title="Revive the case" aria-label="Revive the case"
                        @click="complete_case(cases_info.case)" 
                        :disabled="!canModifyCase"
                        style="pointer-events: auto;">
                    <i class="fa-solid fa-backward"></i>
                </button>
            </span>
            <span v-else 
                  :title="!canModifyCase ? 'You cannot complete a privileged case' : 'Complete the case'"
                  style="margin-right:10px;">
                <button class="btn btn-success" title="Complete the case" aria-label="Complete the case"
                        @click="complete_case(cases_info.case)" 
                        :disabled="!canModifyCase"
                        style="pointer-events: auto;">
                    <i class="fa-solid fa-check"></i>
                </button>
            </span>

            <a class="btn btn-primary" :href="'/case/edit/'+cases_info.case.id" type="button" title="Edit the case" aria-label="Edit the case">
                <i class="fa-solid fa-pen-to-square"></i>
            </a>
        </div>
        <slot name="after-edit"></slot>
        <div class="dropdown">
            <button class="btn btn-outline-primary dropdown-toggle" type="button" data-bs-toggle="dropdown" aria-expanded="false" title="More actions: download, report, fork, merge, recurring, template, delete">
                Actions
            </button>
            <ul class="dropdown-menu">
                <template v-if="cases_info">
                    <li>
                        <a class="dropdown-item" :href="'/case/'+cases_info.case.id+'/download'" type="button" title="Download the case in json">
                            <span class="btn btn-primary btn-sm"><i class="fa-solid fa-download"></i></span> Download
                        </a>
                    </li>
                    <li v-if="!cases_info.permission.read_only">
                        <a class="dropdown-item" :href="'/case/'+cases_info.case.id+'/report'" type="button" title="Create a case report">
                            <span class="btn btn-secondary btn-sm"><i class="fa-solid fa-file-lines"></i></span> Create case report
                        </a>
                    </li>
                    <li v-if="!cases_info.permission.read_only">
                        <button type="button" 
                                class="dropdown-item" 
                                title="Fork this case" 
                                data-bs-toggle="modal" 
                                data-bs-target="#fork_case_modal"
                                :disabled="!canForkCase">
                            <span class="btn btn-secondary btn-sm"><i class="fa-solid fa-code-fork"></i></span> Fork
                        </button>
                    </li>
                    <template v-if="!cases_info.permission.read_only && cases_info.present_in_case || cases_info.permission.admin">
                        <li>
                            <button type="button" 
                                    class="dropdown-item" 
                                    title="Merge this case into an other one" 
                                    @click="merge_case_modal()"
                                    :disabled="!canModifyCase">
                                <span class="btn btn-secondary btn-sm"><i class="fa-solid fa-code-merge"></i></span> Merge
                            </button>
                        </li>
                        <li>
                            <a class="dropdown-item" 
                               :href="'/case/'+cases_info.case.id+'/recurring'" 
                               type="button" 
                               title="Recurring Case"
                               :class="{'disabled': !canModifyCase}"
                               :aria-disabled="!canModifyCase"
                               @click="!canModifyCase ? $event.preventDefault() : null">
                                <span class="btn btn-secondary btn-sm"><i class="fa-solid fa-clock"></i></span> Recurring
                            </a>
                        </li>
                        <li>
                            <button type="button" 
                                    class="dropdown-item" 
                                    title="Create a template from the case" 
                                    data-bs-toggle="modal" 
                                    data-bs-target="#template_case_modal"
                                    :disabled="!canModifyCase"
                                    v-if="can_manage_templates">
                                <span class="btn btn-secondary btn-sm"><i class="fa-solid fa-book-bookmark"></i></span> Template
                            </button>
                        </li>
                        <li>
                            <button type="button" 
                                    class="dropdown-item fi-menu-danger" 
                                    title="Delete the case" 
                                    data-bs-toggle="modal" 
                                    data-bs-target="#delete_case_modal"
                                    :disabled="!canModifyCase">
                                <span class="fi-menu-icon"><i class="fa-solid fa-trash"></i></span> Delete the case
                            </button>
                        </li>
                    </template>
                </template>
            </ul>
        </div>
        
        <!-- Modal delete case -->
        <div class="modal fade fi-modal" id="delete_case_modal" tabindex="-1" aria-labelledby="delete_case_modal" aria-hidden="true">
            <div class="modal-dialog modal-sm">
                <div class="modal-content" v-if="cases_info">
                    <div class="modal-header">
                        <span class="fi-modal-icon fi-modal-icon--danger"><i class="fa-solid fa-trash"></i></span>
                        <div class="fi-modal-heading">
                            <h1 class="modal-title" id="delete_case_modal">Delete '[[cases_info.case.title]]' ?</h1>
                            <div class="fi-modal-sub">The case, its tasks, notes and files will be deleted</div>
                        </div>
                        <button class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
                    </div>
                    <div class="modal-footer">
                        <button type="button" class="btn btn-outline-secondary" data-bs-dismiss="modal">Cancel</button>
                        <button class="btn btn-danger" @click="delete_case(cases_info.case.id)"><i class="fa-solid fa-trash"></i> Confirm</button>
                    </div>
                </div>
            </div>
        </div>

        <!-- Modal fork case -->
        <div class="modal fade fi-modal" id="fork_case_modal" tabindex="-1" aria-labelledby="fork_case_modal" aria-hidden="true">
            <div class="modal-dialog modal-sm">
                <div class="modal-content" v-if="cases_info">
                    <div class="modal-header">
                        <span class="fi-modal-icon"><i class="fa-solid fa-code-fork"></i></span>
                        <div class="fi-modal-heading">
                            <h1 class="modal-title" id="fork_case_modal">Fork '[[cases_info.case.title]]'</h1>
                            <div class="fi-modal-sub">Copy this case into a new one</div>
                        </div>
                        <button class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
                    </div>
                    <div class="modal-body">
                        <input id="case_title_fork" placeholder="Case title"/>
                        <div id="collapseForkBody"></div>
                    </div>
                    <div class="modal-footer">
                        <button type="button" class="btn btn-outline-secondary" data-bs-dismiss="modal">Cancel</button>
                        <button class="btn btn-primary" @click="fork_case(cases_info.case.id)"><i class="fa-solid fa-check"></i> Confirm</button>
                    </div>
                </div>
            </div>
        </div>

        <!-- Modal merge case -->
        <div class="modal fade fi-modal" id="merge_case_modal" tabindex="-1" aria-labelledby="merge_case_modal" aria-hidden="true">
            <div class="modal-dialog modal-md">
                <div class="modal-content" v-if="cases_info">
                    <div class="modal-header">
                        <span class="fi-modal-icon"><i class="fa-solid fa-code-merge"></i></span>
                        <div class="fi-modal-heading">
                            <h1 class="modal-title">Merge '[[cases_info.case.title]]'</h1>
                            <div class="fi-modal-sub">Move this case into another case</div>
                        </div>
                        <button class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
                    </div>
                    <div class="modal-body">
                        <div class="alert alert-danger" role="alert">
                            <i class="fa-solid fa-triangle-exclamation"></i> This will delete this (the current) case !
                        </div>
                        <input id="merge_case_input" placeholder="Enter case id or uuid (optional)" class="form-control mb-2" />
                        <select class="merge-case-ajax" name="merge_into" data-placeholder="Or search case by title"></select>
                        <div class="case-core-style mt-3" v-if="Object.keys(selected_merge).length">
                            <b>Case Title:</b><br>
                            <p style="white-space: pre-wrap; word-wrap: break-word; margin-top: 5px">[[selected_merge.title || selected_merge.text]]</p>
                            <b>Case Description:</b><br>
                            <p style="white-space: pre-wrap; word-wrap: break-word; margin-top: 5px">[[selected_merge.description]]</p>
                        </div>
                    </div>
                    <div class="modal-footer">
                        <button type="button" class="btn btn-outline-secondary" data-bs-dismiss="modal">Cancel</button>
                        <button class="btn btn-primary" @click="merge_case()"><i class="fa-solid fa-check"></i> Confirm</button>
                    </div>
                </div>
            </div>
        </div>

        <!-- Modal template case -->
        <div class="modal fade fi-modal" id="template_case_modal" tabindex="-1" aria-labelledby="template_case_modal" aria-hidden="true" v-if="can_manage_templates">
            <div class="modal-dialog modal-md">
                <div class="modal-content" v-if="cases_info">
                    <div class="modal-header">
                        <span class="fi-modal-icon"><i class="fa-solid fa-layer-group"></i></span>
                        <div class="fi-modal-heading">
                            <h1 class="modal-title" id="template_case_modal">Create a case template for '[[cases_info.case.title]]'</h1>
                            <div class="fi-modal-sub">Reuse this case as a template for new cases</div>
                        </div>
                        <button class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
                    </div>
                    <div class="modal-body">
                        <input id="case_title_template" placeholder="Case template title"/>
                        <div id="collapseTemplateBody"></div>
                    </div>
                    <div class="modal-footer">
                        <button type="button" class="btn btn-outline-secondary" data-bs-dismiss="modal">Cancel</button>
                        <button class="btn btn-primary" @click="create_template(cases_info.case.id)"><i class="fa-solid fa-check"></i> Confirm</button>
                    </div>
                </div>
            </div>
        </div>
    `
}
