import list_pager, { use_pager } from '/static/js/components/list_pager.js'
import { use_fold, fold_click } from '/static/js/components/fold.js'
import empty_state from '/static/js/components/empty_state.js'
import { display_toast, create_message } from '/static/js/toaster.js'
import { touchTaskAndCaseLastModif } from '/static/js/case/helpers.js'
import { mispObjectIconClass, mispAttributeIconClass } from '/static/js/utils.js'
const { ref, onMounted, computed, onBeforeUnmount } = Vue

export default {
    delimiters: ['[[', ']]'],
	components: { empty_state, list_pager },
    props: {
        task: Object,
        cases_info: Object
    },
    setup(props) {
        const case_misp_objects = ref([])
        const case_misp_attributes = ref([])
        const is_loading = ref(false)
        const can_manage_case_misp_objects = computed(() => {
            const permission = props.cases_info ? props.cases_info.permission : null
            if (!permission) return false
            return Boolean(permission.admin || permission.misp_editor)
        })
        const can_manage_links = computed(() => {
            return (props.task.can_edit && props.cases_info.present_in_case) || props.cases_info.permission.admin
        })

        async function fetch_case_misp_objects() {
            const res = await fetch('/case/' + props.task.case_id + '/get_case_misp_object')
            if (res.status === 200) {
                const loc = await res.json()
                case_misp_objects.value = loc['misp-object'] || []
            }
        }

        async function fetch_case_misp_attributes() {
            const res = await fetch('/case/' + props.task.case_id + '/get_case_misp_attributes')
            if (res.status === 200) {
                const loc = await res.json()
                case_misp_attributes.value = loc.attributes || []
            }
        }

        function is_linked(misp_object_id) {
            return props.task.misp_object_links &&
                props.task.misp_object_links.some(l => l.misp_object_id === misp_object_id)
        }

        function is_attribute_linked(misp_attribute_id) {
            return props.task.misp_attribute_links &&
                props.task.misp_attribute_links.some(l => l.misp_attribute_id === misp_attribute_id)
        }

        async function link_misp_object(obj) {
            const res = await fetch('/case/' + props.task.case_id + '/task/' + props.task.id + '/link_misp_object', {
                method: 'POST',
                headers: {
                    'X-CSRFToken': $('#csrf_token').val(),
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({ misp_object_id: obj.object_id })
            })
            if (res.status === 200) {
                const loc = await res.json()
                if (!props.task.misp_object_links) props.task.misp_object_links = []
                props.task.misp_object_links.push(loc.link)
                touchTaskAndCaseLastModif(props.task, props.cases_info)
                create_message('MISP object linked', 'success-subtle', false, 'fas fa-link')
                window.dispatchEvent(new CustomEvent('task-misp-link-changed', { detail: { task_id: props.task.id, misp_object_id: obj.object_id } }))
                try {
                    const modalEl = document.getElementById('misp-link-modal-' + props.task.id)
                    if (modalEl) {
                        const modalInst = window.bootstrap && window.bootstrap.Modal ? (window.bootstrap.Modal.getInstance(modalEl) || new window.bootstrap.Modal(modalEl)) : null
                        if (modalInst) modalInst.hide()
                    }
                } catch (e) {
                    // ignore modal hide errors
                }
            } else {
                await display_toast(res)
            }
        }

        async function link_misp_attribute(attr) {
            const res = await fetch('/case/' + props.task.case_id + '/task/' + props.task.id + '/link_misp_attribute', {
                method: 'POST',
                headers: {
                    'X-CSRFToken': $('#csrf_token').val(),
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({ misp_attribute_id: attr.id })
            })
            if (res.status === 200) {
                const loc = await res.json()
                if (!props.task.misp_attribute_links) props.task.misp_attribute_links = []
                props.task.misp_attribute_links.push(loc.link)
                touchTaskAndCaseLastModif(props.task, props.cases_info)
                create_message('Standalone MISP attribute linked', 'success-subtle', false, 'fas fa-link')
                window.dispatchEvent(new CustomEvent('task-misp-link-changed', { detail: { task_id: props.task.id, misp_attribute_id: attr.id } }))
                try {
                    const modalEl = document.getElementById('misp-attribute-link-modal-' + props.task.id)
                    if (modalEl) {
                        const modalInst = window.bootstrap && window.bootstrap.Modal ? (window.bootstrap.Modal.getInstance(modalEl) || new window.bootstrap.Modal(modalEl)) : null
                        if (modalInst) modalInst.hide()
                    }
                } catch (e) {
                    // ignore modal hide errors
                }
            } else {
                await display_toast(res)
            }
        }

        async function unlink_misp_object(obj) {
            const res = await fetch('/case/' + props.task.case_id + '/task/' + props.task.id + '/unlink_misp_object/' + obj.id)
            if (res.status === 200) {
                const idx = props.task.misp_object_links.findIndex(l => l.misp_object_id === obj.id)
                if (idx > -1) props.task.misp_object_links.splice(idx, 1)
                touchTaskAndCaseLastModif(props.task, props.cases_info)
                create_message('MISP object unlinked', 'success-subtle', false, 'fas fa-unlink')
                window.dispatchEvent(new CustomEvent('task-misp-link-changed', { detail: { task_id: props.task.id, misp_object_id: obj.id } }))
            } else {
                await display_toast(res)
            }
        }

        async function unlink_misp_attribute(attr) {
            const res = await fetch('/case/' + props.task.case_id + '/task/' + props.task.id + '/unlink_misp_attribute/' + attr.id)
            if (res.status === 200) {
                const idx = props.task.misp_attribute_links.findIndex(l => l.misp_attribute_id === attr.id)
                if (idx > -1) props.task.misp_attribute_links.splice(idx, 1)
                touchTaskAndCaseLastModif(props.task, props.cases_info)
                create_message('Standalone MISP attribute unlinked', 'success-subtle', false, 'fas fa-unlink')
                window.dispatchEvent(new CustomEvent('task-misp-link-changed', { detail: { task_id: props.task.id, misp_attribute_id: attr.id } }))
            } else {
                await display_toast(res)
            }
        }

        function get_attribute_label(attr) {
            const attrType = attr.misp_attribute_type || attr.type || 'unknown'
            const attrValue = attr.misp_attribute_value || attr.value || ''
            return attrType + ': ' + attrValue
        }

        function objectIconClass(objectName, extraClasses = '') {
            return mispObjectIconClass(objectName, extraClasses)
        }

        function attributeIconClass(attributeType, extraClasses = '') {
            return mispAttributeIconClass(attributeType, extraClasses)
        }

        function get_attribute_type(attr) {
            return attr.misp_attribute_type || attr.type || 'unknown'
        }

        function get_attribute_value(attr) {
            return attr.misp_attribute_value || attr.value || ''
        }

        function get_attribute_relation(attr) {
            return attr.misp_attribute_object_relation || attr.object_relation || ''
        }

        function show_object(obj) {
            const objectId = obj.object_id || obj.misp_object_id || obj.id
            if (!objectId) return
            window.dispatchEvent(new CustomEvent('navigate-to-misp-object', { detail: { object_id: objectId } }))
        }

        function format_object_label(obj) {
            if (!obj) return ''
            const objectName = obj.misp_object_name || obj.object_name || ''
            return objectName
        }

        function format_attribute_preview(obj) {
            const preview = obj && obj.attributes_preview ? obj.attributes_preview : []
            if (!preview.length) return ''
            return preview.join(' · ')
        }

        function format_case_object_label(obj) {
            if (!obj) return ''
            return format_object_label({
                misp_object_name: obj.object_name,
                misp_object_template_uuid: obj.object_uuid,
            })
        }

        function format_case_object_preview(obj) {
            const attributes = obj && obj.attributes ? obj.attributes : []
            if (!attributes.length) return ''
            return attributes.slice(0, 3).map(attr => attr.object_relation + ':' + attr.value).join(' · ')
        }

        onMounted(() => {
            fetch_case_misp_objects()
            fetch_case_misp_attributes()
            // Listen for newly created / deleted standalone attributes and update this task's links if needed
            window.addEventListener('misp-attribute-created', on_misp_attribute_created)
            window.addEventListener('misp-attribute-deleted', on_misp_attribute_deleted)
        })

        onBeforeUnmount(() => {
            try { window.removeEventListener('misp-attribute-created', on_misp_attribute_created) } catch(e) {}
            try { window.removeEventListener('misp-attribute-deleted', on_misp_attribute_deleted) } catch(e) {}
        })

        function on_misp_attribute_created(e) {
            try {
                const attr = e && e.detail && e.detail.attribute
                const task_ids = e && e.detail && e.detail.task_ids ? e.detail.task_ids : []
                if (!attr || !task_ids || !Array.isArray(task_ids)) return
                // If this task is among the linked task ids, add a link entry
                const tid = props.task.id
                if (task_ids.map(x => parseInt(x)).includes(parseInt(tid))) {
                    if (!props.task.misp_attribute_links) props.task.misp_attribute_links = []
                    // Add a minimal link object similar to Task_Misp_Attribute.to_json()
                    props.task.misp_attribute_links.push({
                        "misp_attribute_id": attr.id,
                        "misp_attribute_value": attr.value,
                        "misp_attribute_type": attr.type,
                        "misp_attribute_object_relation": attr.object_relation || null
                    })
                }
            } catch (e) {}
        }

        function on_misp_attribute_deleted(e) {
            try {
                const aid = e && e.detail && e.detail.attribute_id
                const task_ids = e && e.detail && e.detail.task_ids ? e.detail.task_ids : []
                if (!aid) return
                const tid = props.task.id
                if (!task_ids || !Array.isArray(task_ids)) return
                if (task_ids.map(x => parseInt(x)).includes(parseInt(tid))) {
                    if (!props.task.misp_attribute_links) return
                    const idx = props.task.misp_attribute_links.findIndex(l => parseInt(l.misp_attribute_id) === parseInt(aid))
                    if (idx > -1) props.task.misp_attribute_links.splice(idx, 1)
                }
            } catch (e) {}
        }

        const obj_query = Vue.ref('')
        const attr_query = Vue.ref('')
        const filtered_objects = Vue.computed(() => {
            const q = obj_query.value.trim().toLowerCase()
            if (!q) return case_misp_objects.value
            return case_misp_objects.value.filter(o => ((o.object_name || '') + ' ' + format_case_object_preview(o) + ' ' + (o.object_uuid || '')).toLowerCase().includes(q))
        })
        const filtered_attributes = Vue.computed(() => {
            const q = attr_query.value.trim().toLowerCase()
            if (!q) return case_misp_attributes.value
            return case_misp_attributes.value.filter(a => (get_attribute_type(a) + ' ' + get_attribute_value(a) + ' ' + (get_attribute_relation(a) || '')).toLowerCase().includes(q))
        })
        async function copy_value(v) {
            try { await navigator.clipboard.writeText(v); create_message('Value copied', 'success-subtle', false, 'fas fa-copy') } catch (e) {}
        }

        const objects_pager = use_pager(() => props.task.misp_object_links, 10)
        const attributes_pager = use_pager(() => props.task.misp_attribute_links, 10)
        const mispobj_fold = use_fold('task.misp_objects')
        const mispattr_fold = use_fold('task.misp_attributes')
        return {
            mispobj_fold, mispattr_fold, fold_click,
            objects_pager, attributes_pager,
            obj_query, attr_query, filtered_objects, filtered_attributes, copy_value,
            case_misp_objects,
            case_misp_attributes,
            is_loading,
            can_manage_case_misp_objects,
            can_manage_links,
            is_linked,
            is_attribute_linked,
            link_misp_object,
            link_misp_attribute,
            unlink_misp_object,
            show_object,
            format_object_label,
            format_attribute_preview,
            format_case_object_label,
            format_case_object_preview,
            unlink_misp_attribute,
            get_attribute_label,
            get_attribute_type,
            get_attribute_value,
            get_attribute_relation,
            objectIconClass,
            attributeIconClass,
            show_object
        }
    },
    template: `
    <div class="col ct-misp">
        <div v-if="!can_manage_case_misp_objects" class="ct-misp-note">
            <i class="fa-solid fa-circle-info me-2"></i>You can view and link existing MISP objects here, but creating or editing case objects requires MISP Editor permissions.
        </div>

        <!-- ===== Objects ===== -->
        <div :class="['ct-tab', { 'is-folded': mispobj_fold }]">
            <div class="ct-tab-bar ct-intro fi-fold-head" @click="fold_click($event, 'task.misp_objects')">
                <span class="ct-intro-icon"><i class="misp-icon misp-icon-object misp-simple"></i></span><span class="ct-intro-text"><strong>MISP objects</strong> of the case linked to this task</span><span class="ct-intro-count">[[ (task.misp_object_links || []).length ]] linked</span>
                <button v-if="can_manage_links" class="btn btn-sm btn-primary ms-auto" type="button" data-bs-toggle="modal" :data-bs-target="'#misp-link-modal-'+task.id" :aria-controls="'misp-link-modal-'+task.id" title="Link MISP objects of the case">
                    <i class="fa-solid fa-link me-1"></i> Link objects
                </button>
                <button type="button" class="fi-fold-btn" @click="mispobj_fold = !mispobj_fold" :aria-expanded="!mispobj_fold" :title="mispobj_fold ? 'Show' : 'Fold'"><i class="fa-solid fa-chevron-down"></i></button>
            </div>
            <div class="ct-tab-body" v-show="!mispobj_fold">
                <template v-if="task.misp_object_links && task.misp_object_links.length">
                <div class="cl-card">
                    <table class="table cl-table ct-misp-table">
                        <thead><tr><th>Object</th><th>Attributes</th><th class="cl-col-actions">Actions</th></tr></thead>
                        <tbody>
                            <template v-for="(link, li) in task.misp_object_links" :key="link.misp_object_id">
                            <tr v-if="objects_pager.has(li)" class="cl-row">
                                <td class="ct-nowrap">
                                    <div class="ct-misp-name">
                                        <span class="ct-misp-ico"><i :class="objectIconClass(link.object_name || link.misp_object_name, '')"></i></span>
                                        <span>
                                            <a href="javascript:void(0)" @click="show_object(link)" class="ct-misp-title">[[ format_object_label(link) ]]</a>
                                            <small class="ct-misp-uuid" :title="link.misp_object_template_uuid">[[ (link.misp_object_template_uuid || '').slice(0, 8) ]]</small>
                                        </span>
                                    </div>
                                </td>
                                <td>
                                    <div class="ct-misp-chips" v-if="link.attributes_preview && link.attributes_preview.length">
                                        <span v-for="p in link.attributes_preview" class="ct-misp-chip" :title="p">[[ p ]]</span>
                                    </div>
                                    <span v-else class="cl-none fst-italic">No attribute</span>
                                </td>
                                <td class="cl-col-actions">
                                    <div class="cl-actions">
                                        <button class="ct-icon-btn" @click="show_object(link)" title="Open the object"><i class="fa-solid fa-eye"></i></button>
                                        <button v-if="can_manage_links" @click="unlink_misp_object({id: link.misp_object_id})" class="ct-icon-btn ct-icon-btn--danger" title="Unlink this MISP object">
                                            <i class="fa-solid fa-link-slash"></i>
                                        </button>
                                    </div>
                                </td>
                            </tr>
                            </template>
                        </tbody>
                    </table>
                </div>
                <list_pager :pager="objects_pager" noun="object"></list_pager>
                </template>
                <empty_state v-else compact icon="fa-solid fa-cube" title="No MISP objects linked" hint="Use Link objects to attach an object of the case"></empty_state>
            </div>
        </div>

        <!-- ===== Standalone attributes ===== -->
        <div :class="['ct-tab mt-4', { 'is-folded': mispattr_fold }]">
            <div class="ct-tab-bar ct-intro fi-fold-head" @click="fold_click($event, 'task.misp_attributes')">
                <span class="ct-intro-icon"><i class="misp-icon misp-icon-attribute misp-simple"></i></span><span class="ct-intro-text"><strong>Standalone attributes</strong> of the case linked to this task</span><span class="ct-intro-count">[[ (task.misp_attribute_links || []).length ]] linked</span>
                <button v-if="can_manage_links" class="btn btn-sm btn-primary ms-auto" type="button" data-bs-toggle="modal" :data-bs-target="'#misp-attribute-link-modal-'+task.id" :aria-controls="'misp-attribute-link-modal-'+task.id" title="Link standalone MISP attributes of the case">
                    <i class="fa-solid fa-link me-1"></i> Link attributes
                </button>
                <button type="button" class="fi-fold-btn" @click="mispattr_fold = !mispattr_fold" :aria-expanded="!mispattr_fold" :title="mispattr_fold ? 'Show' : 'Fold'"><i class="fa-solid fa-chevron-down"></i></button>
            </div>
            <div class="ct-tab-body" v-show="!mispattr_fold">
                <template v-if="task.misp_attribute_links && task.misp_attribute_links.length">
                <div class="cl-card">
                    <table class="table cl-table ct-misp-table">
                        <thead><tr><th class="ct-nowrap">Type</th><th>Value</th><th class="cl-col-actions">Actions</th></tr></thead>
                        <tbody>
                            <template v-for="(link, li) in task.misp_attribute_links" :key="link.misp_attribute_id">
                            <tr v-if="attributes_pager.has(li)" class="cl-row">
                                <td class="ct-nowrap">
                                    <span class="ct-misp-type"><i :class="attributeIconClass(get_attribute_type(link), '')"></i>[[ get_attribute_type(link) ]]</span>
                                </td>
                                <td>
                                    <code class="ct-misp-value">[[ get_attribute_value(link) ]]</code>
                                    <small v-if="get_attribute_relation(link)" class="text-body-secondary ms-2">[[ get_attribute_relation(link) ]]</small>
                                </td>
                                <td class="cl-col-actions">
                                    <div class="cl-actions">
                                        <button class="ct-icon-btn" @click="copy_value(get_attribute_value(link))" title="Copy the value"><i class="fa-regular fa-copy"></i></button>
                                        <button v-if="can_manage_links" @click="unlink_misp_attribute({id: link.misp_attribute_id})" class="ct-icon-btn ct-icon-btn--danger" title="Unlink this standalone MISP attribute">
                                            <i class="fa-solid fa-link-slash"></i>
                                        </button>
                                    </div>
                                </td>
                            </tr>
                            </template>
                        </tbody>
                    </table>
                </div>
                <list_pager :pager="attributes_pager" noun="attribute"></list_pager>
                </template>
                <empty_state v-else compact icon="fa-solid fa-tag" title="No standalone MISP attributes linked" hint="Use Link attributes to attach an attribute of the case"></empty_state>
            </div>
        </div>

        <template v-if="can_manage_links">
            <!-- MISP object selection modal -->
            <div class="modal fade fi-modal" :id="'misp-link-modal-'+task.id" tabindex="-1" :aria-labelledby="'misp-link-modal-label-'+task.id" aria-hidden="true">
                <div class="modal-dialog modal-lg modal-dialog-scrollable">
                    <div class="modal-content">
                        <div class="modal-header">
                            <span class="fi-modal-icon"><i class="misp-icon misp-icon-object misp-simple"></i></span>
                            <div class="fi-modal-heading">
                                <h5 class="modal-title" :id="'misp-link-modal-label-'+task.id">Link MISP objects</h5>
                                <div class="fi-modal-sub">Objects of this case: link the ones this task works on</div>
                            </div>
                            <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
                        </div>
                        <div class="modal-body">
                            <div v-if="case_misp_objects.length" class="ct-search mb-3" style="max-width:none">
                                <i class="fa-solid fa-magnifying-glass ct-search-icon"></i>
                                <input v-model="obj_query" type="search" class="form-control form-control-sm" placeholder="Search an object…">
                            </div>
                            <div v-if="case_misp_objects.length" class="ct-pick-list">
                                <div v-for="obj in filtered_objects" :key="obj.object_id" :class="['ct-pick', { 'is-linked': is_linked(obj.object_id) }]">
                                    <span class="ct-misp-ico"><i :class="objectIconClass(obj.object_name, '')"></i></span>
                                    <span class="ct-pick-text">
                                        <a href="javascript:void(0)" @click="show_object(obj)" class="ct-misp-title">[[ obj.object_name ]]</a>
                                        <small class="d-block text-body-secondary text-truncate">[[ format_case_object_preview(obj) || obj.object_uuid ]]</small>
                                    </span>
                                    <span v-if="is_linked(obj.object_id)" class="ct-pick-linked"><i class="fa-solid fa-check me-1"></i>Linked</span>
                                    <button v-else @click="link_misp_object(obj)" class="btn btn-primary btn-sm" title="Link this MISP object to the task">
                                        <i class="fa-solid fa-link me-1"></i> Link
                                    </button>
                                </div>
                                <div v-if="!filtered_objects.length" class="cl-none text-center py-3">No object matches "[[ obj_query ]]"</div>
                            </div>
                            <empty_state v-else compact icon="fa-solid fa-cube" title="No MISP objects in this case yet" hint="Create them in the MISP objects tab of the case"></empty_state>
                        </div>
                        <div class="modal-footer">
                            <button type="button" class="btn btn-primary" data-bs-dismiss="modal">Done</button>
                        </div>
                    </div>
                </div>
            </div>

            <!-- Standalone MISP attribute selection modal -->
            <div class="modal fade fi-modal" :id="'misp-attribute-link-modal-'+task.id" tabindex="-1" :aria-labelledby="'misp-attribute-link-modal-label-'+task.id" aria-hidden="true">
                <div class="modal-dialog modal-lg modal-dialog-scrollable">
                    <div class="modal-content">
                        <div class="modal-header">
                            <span class="fi-modal-icon"><i class="misp-icon misp-icon-attribute misp-simple"></i></span>
                            <div class="fi-modal-heading">
                                <h5 class="modal-title" :id="'misp-attribute-link-modal-label-'+task.id">Link standalone attributes</h5>
                                <div class="fi-modal-sub">Attributes of this case that are not inside an object</div>
                            </div>
                            <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
                        </div>
                        <div class="modal-body">
                            <div v-if="case_misp_attributes.length" class="ct-search mb-3" style="max-width:none">
                                <i class="fa-solid fa-magnifying-glass ct-search-icon"></i>
                                <input v-model="attr_query" type="search" class="form-control form-control-sm" placeholder="Search a type or a value…">
                            </div>
                            <div v-if="case_misp_attributes.length" class="ct-pick-list">
                                <div v-for="attr in filtered_attributes" :key="attr.id" :class="['ct-pick', { 'is-linked': is_attribute_linked(attr.id) }]">
                                    <span class="ct-misp-type"><i :class="attributeIconClass(get_attribute_type(attr), '')"></i>[[ get_attribute_type(attr) ]]</span>
                                    <span class="ct-pick-text">
                                        <code class="ct-misp-value">[[ get_attribute_value(attr) ]]</code>
                                        <small v-if="get_attribute_relation(attr)" class="text-body-secondary ms-2">[[ get_attribute_relation(attr) ]]</small>
                                    </span>
                                    <span v-if="is_attribute_linked(attr.id)" class="ct-pick-linked"><i class="fa-solid fa-check me-1"></i>Linked</span>
                                    <button v-else @click="link_misp_attribute(attr)" class="btn btn-primary btn-sm" title="Link this standalone MISP attribute to the task">
                                        <i class="fa-solid fa-link me-1"></i> Link
                                    </button>
                                </div>
                                <div v-if="!filtered_attributes.length" class="cl-none text-center py-3">No attribute matches "[[ attr_query ]]"</div>
                            </div>
                            <empty_state v-else compact icon="fa-solid fa-tag" title="No standalone MISP attributes in this case yet" hint="Create them in the MISP attributes tab of the case"></empty_state>
                        </div>
                        <div class="modal-footer">
                            <button type="button" class="btn btn-primary" data-bs-dismiss="modal">Done</button>
                        </div>
                    </div>
                </div>
            </div>
        </template>
    </div>
    `
}
