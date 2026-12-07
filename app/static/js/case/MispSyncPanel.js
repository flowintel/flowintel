import { display_toast, create_message } from '../toaster.js'
import { postWithCsrf } from '/static/js/csrf.js'
import { mispObjectIconClass, mispAttributeIconClass } from '/static/js/utils.js'
const { ref, computed, watch, reactive } = Vue

export const REPORT_TEMPLATE_UUID = '70a68471-df22-4e3f-aa1a-5a3be19f82df'
const DISTRIBUTION_LABELS = [
    'Your organisation only', 'This community only', 'Connected communities', 'All communities', 'Sharing group'
]

export default {
    delimiters: ['[[', ']]'],
    props: {
        case_id: Number,
        instance: Object,      // connector instance (from case_task_connectors_list)
        direction: String,     // 'send' or 'receive'
        modules: Object,
        case_misp_objects_list: { type: Array, default: null },
        cases_info: { type: Object, default: null },
        can_use_connector: { type: Boolean, default: true },
    },
    emits: ['sync_done', 'close'],
    setup(props, { emit }) {
        const send_blocked = computed(() => props.direction === 'send' && !!props.instance?.details?.read_only)
        const local_objects = ref([])
        const local_standalone_attrs = ref([])
        const local_search = ref('')
        const local_type_filter = ref('')
        const selected_local_ids = ref([])
        const selected_local_sa_ids = ref([])
        const is_loading_local = ref(false)

        const show_unsynced_only = ref(false)

        const remote_objects = ref([])
        const remote_standalone_attrs = ref([])
        const remote_search = ref('')
        const remote_type_filter = ref('')
        const selected_remote_uuids = ref([])
        const selected_remote_sa_uuids = ref([])
        const is_loading_remote = ref(false)

        const module_name = ref('')
        const module_desc = ref('')
        const is_submitting = ref(false)
        const is_importing_report = ref(false)
        const create_extended_event = ref(false)
        const event_info = ref('Flowintel export')
        const distribution = ref(0)
        const sharing_group_id = ref(null)
        const sharing_groups = ref([])
        const sharing_groups_status = ref('')
        const linked_event = ref(null)
        const linked_event_status = ref('')
        const is_new_event = computed(() => !props.instance?.identifier || create_extended_event.value)
        const preview_url = computed(() => props.instance
            ? `/case/${props.case_id}/connectors/${props.instance.case_task_instance_id}/misp_objects_preview`
            : '')

        // Panels: 'objects' | 'case_tasks'
        const active_panel = ref('objects')
        const expanded_sync_lists = reactive({})
        const MAX_SYNC_BADGES = 2

        // Case & Task selection state
        const case_fields = reactive({ title: false, description: false, notes: false, tags: false, clusters: false, files: false })
        const selected_tasks_map = ref({})
        const tasks = computed(() => (props.cases_info && props.cases_info.tasks) ? props.cases_info.tasks : [])
        const selected_case_fields = computed(() => Object.keys(case_fields).filter(field => case_fields[field]))
        const selected_tasks = computed(() => tasks.value.flatMap(task => {
            const selection = selected_tasks_map.value[task.uuid]
            return selection?.include ? [{
                uuid: task.uuid, include_notes: selection.include_notes, include_resources: selection.include_resources
            }] : []
        }))
        const send_ready = computed(() => {
            if (is_new_event.value && (!event_info.value.trim() || (distribution.value === 4 && !sharing_group_id.value))) return false
            if (!is_new_event.value && !linked_event.value) return false
            return active_panel.value === 'case_tasks'
                ? !!(selected_case_fields.value.length || selected_tasks.value.length)
                : !!(selected_local_ids.value.length || selected_local_sa_ids.value.length)
        })
        const filtered_local = computed(() => {
            let objs = local_objects.value
            const q = local_search.value.trim().toLowerCase()
            const t = local_type_filter.value
            if (q) {
                objs = objs.filter(o =>
                    o.object_name.toLowerCase().includes(q) ||
                    o.attributes.some(a => String(a.value).toLowerCase().includes(q))
                )
            }
            if (t) objs = objs.filter(o => o.object_name === t)
            if (show_unsynced_only.value && props.direction === 'send') {
                objs = objs.filter(o =>
                    !o.synced_instances || !o.synced_instances.some(si =>
                        si.instance_id === props.instance?.details?.id
                    )
                )
            }
            return objs
        })

        const local_type_options = computed(() =>
            [...new Set(local_objects.value.map(o => o.object_name))].sort()
        )

        const filtered_remote = computed(() => {
            let objs = remote_objects.value
            const q = remote_search.value.trim().toLowerCase()
            const t = remote_type_filter.value
            if (q) {
                objs = objs.filter(o =>
                    o.name.toLowerCase().includes(q) ||
                    o.attributes_preview.some(a => String(a.value).toLowerCase().includes(q))
                )
            }
            if (t) objs = objs.filter(o => o.name === t)
            if (show_unsynced_only.value && props.direction === 'receive') {
                objs = objs.filter(o => !is_synced_locally(o.uuid))
            }
            return objs
        })

        const remote_type_options = computed(() =>
            [...new Set(remote_objects.value.map(o => o.name))].sort()
        )

        function is_synced_locally(uuid) {
            return local_objects.value.some(lo =>
                lo.synced_instances && lo.synced_instances.some(si => si.object_uuid === uuid)
            )
        }

        const selected_report_count = computed(() => {
            if (props.direction !== 'send') return 0
            // Count selected local objects that use the MISP 'report' template.
            // Tied to the checkbox selection so that deselecting a report object
            // immediately hides the banner.
            return local_objects.value.filter(o =>
                o.object_uuid === REPORT_TEMPLATE_UUID &&
                selected_local_ids.value.includes(o.object_id)
            ).length
        })

        function is_receive_module(mod) {
            return mod.type === 'receive_from' && mod.config?.connector === 'misp'
        }

        function syncListKey(prefix, id) {
            return `${prefix}-${id}`
        }

        function visibleSyncInstances(instances, key) {
            if (!instances || instances.length <= MAX_SYNC_BADGES || expanded_sync_lists[key]) {
                return instances || []
            }
            return instances.slice(0, MAX_SYNC_BADGES)
        }

        function hiddenSyncCount(instances, key) {
            if (!instances || expanded_sync_lists[key]) return 0
            return Math.max(0, instances.length - MAX_SYNC_BADGES)
        }

        function toggleSyncList(key) {
            expanded_sync_lists[key] = !expanded_sync_lists[key]
        }

        function objectIconClass(objectName, extraClasses = '') {
            return mispObjectIconClass(objectName, extraClasses)
        }

        function attributeIconClass(attributeType, extraClasses = '') {
            return mispAttributeIconClass(attributeType, extraClasses)
        }

        async function load_local_objects() {
            if (props.case_misp_objects_list !== null) {
                local_objects.value = props.case_misp_objects_list
                if (props.direction === 'send') {
                    selected_local_ids.value = local_objects.value.map(o => o.object_id)
                }
                // Also load standalone attrs
                await load_local_standalone_attrs()
                return
            }
            is_loading_local.value = true
            local_objects.value = []
            try {
                const res = await fetch('/case/' + props.case_id + '/get_case_misp_object')
                if (res.status === 200) {
                    const loc = await res.json()
                    local_objects.value = loc['misp-object'] || []
                    if (props.direction === 'send') {
                        selected_local_ids.value = local_objects.value.map(o => o.object_id)
                    }
                } else {
                    display_toast(res)
                }
            } finally {
                is_loading_local.value = false
            }
            await load_local_standalone_attrs()
        }

        async function load_local_standalone_attrs() {
            try {
                const res = await fetch('/case/' + props.case_id + '/get_case_misp_attributes')
                if (res.status === 200) {
                    const loc = await res.json()
                    local_standalone_attrs.value = loc['attributes'] || []
                    if (props.direction === 'send') {
                        selected_local_sa_ids.value = local_standalone_attrs.value.map(a => a.id)
                    }
                }
            } catch (e) { /* ignore */ }
        }

        async function load_remote_objects() {
            if (!props.instance || !props.can_use_connector) return
            is_loading_remote.value = true
            remote_objects.value = []
            remote_standalone_attrs.value = []
            try {
                const res = await fetch(preview_url.value)
                if (res.status === 200) {
                    const loc = await res.json()
                    remote_objects.value = loc['objects'] || []
                    remote_standalone_attrs.value = loc['standalone_attributes'] || []
                    if (props.direction === 'receive') {
                        selected_remote_uuids.value = remote_objects.value.map(o => o.uuid)
                        selected_remote_sa_uuids.value = remote_standalone_attrs.value.map(a => a.uuid)
                    }
                } else {
                    display_toast(res)
                }
            } finally {
                is_loading_remote.value = false
            }
        }

        function toggle_local_all() {
            if (selected_local_ids.value.length === filtered_local.value.length) {
                selected_local_ids.value = []
            } else {
                selected_local_ids.value = filtered_local.value.map(o => o.object_id)
            }
        }

        function toggle_local_sa_all() {
            if (selected_local_sa_ids.value.length === local_standalone_attrs.value.length) {
                selected_local_sa_ids.value = []
            } else {
                selected_local_sa_ids.value = local_standalone_attrs.value.map(a => a.id)
            }
        }

        function toggle_remote_all() {
            if (selected_remote_uuids.value.length === filtered_remote.value.length) {
                selected_remote_uuids.value = []
            } else {
                selected_remote_uuids.value = filtered_remote.value.map(o => o.uuid)
            }
        }

        function toggle_remote_sa_all() {
            if (selected_remote_sa_uuids.value.length === remote_standalone_attrs.value.length) {
                selected_remote_sa_uuids.value = []
            } else {
                selected_remote_sa_uuids.value = remote_standalone_attrs.value.map(a => a.uuid)
            }
        }

        function on_module_change() {
            if (props.modules && module_name.value && props.modules[module_name.value]) {
                module_desc.value = props.modules[module_name.value]?.config?.description || ''
            } else {
                module_desc.value = ''
            }
        }

        const current_event_url = computed(() => {
            const baseUrl = props.instance?.details?.url
            const identifier = props.instance?.identifier
            if (!baseUrl || !identifier) return ''
            return (baseUrl.endsWith('/') ? baseUrl : baseUrl + '/') + 'events/view/' + identifier
        })

        watch([preview_url, () => props.instance?.identifier, () => props.can_use_connector, () => props.direction],
            async ([url, identifier, canUse, direction], _previous, onCleanup) => {
                linked_event.value = null
                linked_event_status.value = ''
                if (!url || !identifier || !canUse || direction !== 'send') return
                const controller = new AbortController()
                onCleanup(() => controller.abort())
                linked_event_status.value = 'Loading linked event…'
                try {
                    const response = await fetch(url + '?metadata=1', { signal: controller.signal })
                    if (response.ok) linked_event.value = (await response.json()).event
                } catch (error) {
                    if (error.name === 'AbortError') return
                } finally {
                    if (!controller.signal.aborted) {
                        linked_event_status.value = linked_event.value ? '' : 'Could not load the linked MISP event.'
                    }
                }
            }, { immediate: true })

        watch([preview_url, distribution, is_new_event, () => props.can_use_connector, () => props.direction],
            async ([url, scope, newEvent, canUse, direction], _previous, onCleanup) => {
                sharing_group_id.value = null
                sharing_groups.value = []
                sharing_groups_status.value = ''
                if (!url || scope !== 4 || !newEvent || !canUse || direction !== 'send') return
                const controller = new AbortController()
                onCleanup(() => controller.abort())
                sharing_groups_status.value = 'Loading sharing groups…'
                try {
                    const response = await fetch(url + '?sharing_groups=1', { signal: controller.signal })
                    if (!response.ok) throw new Error('Sharing group lookup failed')
                    sharing_groups.value = (await response.json()).sharing_groups
                    sharing_groups_status.value = sharing_groups.value.length ? '' : 'No sharing groups available.'
                } catch (error) {
                    if (error.name !== 'AbortError') sharing_groups_status.value = 'Could not load sharing groups.'
                }
            })

        async function on_show() {
            module_name.value = ''
            module_desc.value = ''
            local_search.value = ''
            remote_search.value = ''
            local_type_filter.value = ''
            remote_type_filter.value = ''
            selected_local_ids.value = []
            selected_local_sa_ids.value = []
            selected_remote_uuids.value = []
            selected_remote_sa_uuids.value = []
            remote_objects.value = []
            remote_standalone_attrs.value = []
            show_unsynced_only.value = false
            create_extended_event.value = false
            event_info.value = 'Flowintel export'
            distribution.value = 0
            for (const field of Object.keys(case_fields)) case_fields[field] = false
            Object.keys(expanded_sync_lists).forEach(key => { delete expanded_sync_lists[key] })
            if (props.direction !== 'send') {
                active_panel.value = 'objects'
            }
            module_name.value = props.direction === 'receive' ? 'receive_misp_object' : ''
            selected_tasks_map.value = {}
            for (const t of tasks.value) {
                selected_tasks_map.value[t.uuid] = { include: false, include_notes: false, include_resources: true }
            }
            await load_local_objects()
        }

        async function submit() {
            if (send_blocked.value) {
                create_message("This connector instance is read only. Sending is disabled.", "warning-subtle")
                return
            }
            if (!props.can_use_connector) {
                create_message("This connector is view only for you in this case", "warning-subtle")
                return
            }
            const sending = props.direction === 'send'
            if ((sending && !send_ready.value) || (!sending && !module_name.value) || is_submitting.value) return
            const url = '/case/' + props.case_id + '/call_module_case'
            const body = {
                module: module_name.value,
                case_task_instance_id: props.instance.case_task_instance_id
            }
            if (sending) {
                body.create_extended_event = create_extended_event.value
                if (is_new_event.value) {
                    body.event_info = event_info.value.trim()
                    body.distribution = distribution.value
                    if (distribution.value === 4) body.sharing_group_id = sharing_group_id.value
                } else {
                    body.update_existing_only = true
                }
                if (active_panel.value === 'case_tasks') {
                    body.module = 'misp_event_partial'
                    body.selected_case_fields = selected_case_fields.value
                    body.selected_tasks = selected_tasks.value
                } else {
                    body.module = 'misp_object_event'
                    body.selected_objects = selected_local_ids.value
                    body.selected_standalone_attrs = selected_local_sa_ids.value
                }
            } else if (module_name.value === 'receive_misp_object') {
                body.selected_objects = selected_remote_uuids.value
                body.selected_standalone_attrs = selected_remote_sa_uuids.value
            }
            is_submitting.value = true
            try {
                const res = await postWithCsrf(url, body)
                if (res.ok) {
                    emit('sync_done', { direction: props.direction, instance: props.instance })
                    emit('close')
                }
                display_toast(res)
            } catch {
                create_message("Could not complete the MISP sync.", "danger-subtle")
            } finally {
                is_submitting.value = false
            }
        }

        async function import_event_report() {
            if (!props.can_use_connector) {
                create_message("This connector is view only for you in this case", "warning-subtle")
                return
            }
            is_importing_report.value = true
            const res = await fetch('/case/' + props.case_id + '/connectors/' + props.instance.case_task_instance_id + '/import_event_report', {
                method: 'POST',
                headers: { 'X-CSRFToken': $('#csrf_token').val(), 'Content-Type': 'application/json' },
                body: JSON.stringify({})
            })
            is_importing_report.value = false
            display_toast(res, true)
        }

        // Ensure selected_tasks_map has entries for existing tasks (watch for case info changes)
        watch(tasks, (nt) => {
            if (!selected_tasks_map.value) selected_tasks_map.value = {}
            for (const t of nt || []) {
                if (!selected_tasks_map.value[t.uuid]) selected_tasks_map.value[t.uuid] = { include: false, include_notes: false, include_resources: true }
            }
        }, { immediate: true })

        return {
            send_blocked,
            local_objects, local_standalone_attrs, local_search, local_type_filter, selected_local_ids, selected_local_sa_ids, is_loading_local,
            remote_objects, remote_standalone_attrs, remote_search, remote_type_filter, selected_remote_uuids, selected_remote_sa_uuids, is_loading_remote,
            module_name, module_desc, is_submitting, is_importing_report,
            create_extended_event, current_event_url,
            event_info, distribution, distribution_labels: DISTRIBUTION_LABELS, sharing_group_id, sharing_groups,
            sharing_groups_status, linked_event, linked_event_status, is_new_event, send_ready,
            selected_case_fields, selected_tasks,
            filtered_local, filtered_remote, local_type_options, remote_type_options,
            show_unsynced_only,
            load_remote_objects, toggle_local_all, toggle_local_sa_all, toggle_remote_all, toggle_remote_sa_all,
            submit, import_event_report, on_show, on_module_change, is_synced_locally,
            is_receive_module,
            // new panel state
            active_panel, case_fields, selected_tasks_map, tasks, selected_report_count,
            syncListKey, visibleSyncInstances, hiddenSyncCount, toggleSyncList,
            objectIconClass, attributeIconClass
        }
    },
    template: `
    <div>
        <!-- Panel switch -->
        <div class="mb-2">
            <div class="btn-group" role="group">
                <button type="button" class="btn btn-sm" :class="active_panel==='objects' ? 'btn-primary' : 'btn-outline-secondary'" @click="active_panel='objects'">Objects & Attributes</button>
                <button v-if="direction === 'send'" type="button" class="btn btn-sm" :class="active_panel==='case_tasks' ? 'btn-primary' : 'btn-outline-secondary'" @click="active_panel='case_tasks'">Case & Task</button>
            </div>
        </div>

        <div v-if="direction === 'send' && can_use_connector" class="border rounded p-3 mb-3">
            <div class="fw-semibold">Send to [[ instance.details.name ]]</div>
            <div v-if="instance.identifier" class="form-check mt-2">
                <input id="misp-extend-event" class="form-check-input" type="checkbox" v-model="create_extended_event">
                <label for="misp-extend-event" class="form-check-label">Create an extended event from the linked event</label>
            </div>
            <div v-if="is_new_event" class="row g-2 mt-1">
                <div class="col-md-6">
                    <label class="form-label" for="misp-export-info">MISP event Info</label>
                    <input id="misp-export-info" v-model="event_info" class="form-control form-control-sm" type="text" maxlength="255" required>
                </div>
                <div class="col-md-6">
                    <label class="form-label" for="misp-export-distribution">Distribution</label>
                    <select id="misp-export-distribution" v-model="distribution" class="form-select form-select-sm">
                        <option v-for="(label, value) in distribution_labels" :key="value" :value="value">[[ label ]]</option>
                    </select>
                </div>
                <div v-if="distribution === 4" class="col-md-6">
                    <label class="form-label" for="misp-export-sharing-group">Sharing group</label>
                    <select id="misp-export-sharing-group" v-model="sharing_group_id" class="form-select form-select-sm"
                            :disabled="!sharing_groups.length">
                        <option :value="null" disabled>Choose a sharing group</option>
                        <option v-for="group in sharing_groups" :key="group.id" :value="group.id">[[ group.name ]]</option>
                    </select>
                    <div v-if="sharing_groups_status" class="form-text" role="status">[[ sharing_groups_status ]]</div>
                </div>
            </div>
            <div v-else-if="linked_event" class="small mt-2">
                <div>Event Info: <a :href="current_event_url" target="_blank" rel="noopener">[[ linked_event.info ]]</a></div>
                <div>Distribution: [[ distribution_labels[linked_event.distribution] || 'Unknown' ]]
                    <template v-if="Number(linked_event.distribution) === 4 && linked_event.sharing_group_id"> (#[[ linked_event.sharing_group_id ]])</template>
                </div>
            </div>
            <div v-else class="small text-muted mt-2" role="status">[[ linked_event_status ]]</div>
        </div>

        <template v-if="active_panel === 'objects'">
            <div v-if="direction === 'receive'" class="row mb-3">
                <div class="col-md-5">
                    <label class="form-label fw-semibold mb-1">Module</label>
                    <select class="form-select form-select-sm" v-model="module_name" @change="on_module_change">
                        <option value="">-- select module --</option>
                        <template v-for="(mod, key) in modules">
                            <option v-if="is_receive_module(mod)" :value="key">[[ key ]]</option>
                        </template>
                    </select>
                </div>
                <div class="col-md-7 text-muted small" v-if="module_desc" style="padding-top:1.75rem;">
                    [[ module_desc ]]
                </div>
            </div>

            <!-- Two-column object panels -->
            <div v-if="direction === 'send' && selected_report_count > 0"
                    class="alert alert-info py-2 px-3 mb-3 d-flex align-items-center">
                <i class="fa-solid fa-circle-info me-2"></i>
                <span>
                    [[ selected_report_count ]] selected object[[ selected_report_count === 1 ? '' : 's' ]]
                    use[[ selected_report_count === 1 ? 's' : '' ]] the MISP <strong>report</strong> template and
                    will also be created as a MISP Event Report on the event.
                </span>
            </div>

            <div class="row g-3">
                <!-- LEFT: Local objects -->
                <div class="col-md-6">
                    <div class="card h-100">
                        <div class="card-header d-flex justify-content-between align-items-center py-2">
                            <span class="fw-semibold">
                                Local objects
                                <span class="badge bg-secondary ms-1">[[ filtered_local.length ]]</span>
                                <span v-if="direction === 'send'" class="badge bg-primary ms-1">[[ selected_local_ids.length ]] selected</span>
                            </span>
                            <div class="d-flex align-items-center gap-2">
                                <button v-if="direction === 'send'" type="button"
                                        :class="['btn btn-sm py-0', show_unsynced_only ? 'btn-warning' : 'btn-outline-secondary']"
                                        @click="show_unsynced_only = !show_unsynced_only"
                                        title="Toggle: show only objects not yet synced to this instance">
                                    <i class="fa-solid fa-filter me-1"></i>Unsynced only
                                </button>
                                <button v-if="direction === 'send'" type="button" class="btn btn-link btn-sm py-0" @click="toggle_local_all()">
                                    [[ selected_local_ids.length === filtered_local.length && filtered_local.length > 0 ? 'Deselect all' : 'Select all' ]]
                                </button>
                            </div>
                        </div>
                        <div class="card-body p-2">
                            <div v-if="!can_use_connector" class="alert alert-info py-2 px-3 mb-2">
                                This connector is visible here for sync tracking, but only your own usable connectors can send or receive data.
                            </div>
                            <div class="d-flex gap-1 mb-2">
                                <input v-model="local_search" class="form-control form-control-sm" placeholder="Search by name or value…" type="text">
                                <select v-model="local_type_filter" class="form-select form-select-sm" style="max-width:130px;">
                                    <option value="">All types</option>
                                    <option v-for="t in local_type_options" :key="t" :value="t">[[ t ]]</option>
                                </select>
                            </div>
                            <div v-if="is_loading_local" class="text-center py-3">
                                <span class="spinner-border spinner-border-sm me-2"></span>Loading…
                            </div>
                            <div v-else style="max-height:380px; overflow-y:auto;">
                                <div v-if="!filtered_local.length" class="text-muted small p-2">No local objects.</div>
                                <div v-for="obj in filtered_local" :key="obj.object_id"
                                     class="border-bottom py-1 px-1"
                                     :class="{ 'bg-body-secondary': direction === 'receive' }">
                                    <div class="form-check mb-0">
                                        <input class="form-check-input" type="checkbox" :value="obj.object_id"
                                               v-model="selected_local_ids" :id="'lobj-'+instance.case_task_instance_id+'-'+obj.object_id"
                                               :disabled="direction === 'receive'">
                                        <label class="form-check-label" :for="'lobj-'+instance.case_task_instance_id+'-'+obj.object_id">
                                            <span class="fw-semibold"><i :class="objectIconClass(obj.object_name, 'me-1 text-secondary')"></i>[[ obj.object_name ]]</span>
                                            <span class="text-muted ms-1" style="font-size:0.8em;">([[ obj.attributes.length ]] attrs)</span>
                                            <template v-if="obj.synced_instances && obj.synced_instances.length">
                                                <span v-for="si in visibleSyncInstances(obj.synced_instances, syncListKey('local-object', obj.object_id))" :key="si.instance_id"
                                                      class="badge bg-info text-dark ms-1"
                                                      style="font-size:0.65em;"
                                                      :title="'Synced with '+si.instance_name+' — UUID: '+si.object_uuid">
                                                    <i class="fa-solid fa-cloud me-1"></i>[[ si.instance_name ]]
                                                </span>
                                                <button v-if="hiddenSyncCount(obj.synced_instances, syncListKey('local-object', obj.object_id))"
                                                        type="button"
                                                        class="btn btn-link btn-sm py-0 px-1 align-baseline"
                                                        @click.prevent="toggleSyncList(syncListKey('local-object', obj.object_id))">
                                                    +[[ hiddenSyncCount(obj.synced_instances, syncListKey('local-object', obj.object_id)) ]] more
                                                </button>
                                                <button v-else-if="obj.synced_instances.length > 2"
                                                        type="button"
                                                        class="btn btn-link btn-sm py-0 px-1 align-baseline"
                                                        @click.prevent="toggleSyncList(syncListKey('local-object', obj.object_id))">
                                                    show less
                                                </button>
                                            </template>
                                        </label>
                                    </div>
                                    <div v-if="obj.attributes.length" class="text-muted ms-4" style="font-size:0.75em;">
                                        <template v-for="(a,i) in obj.attributes.slice(0,3)">
                                            <span v-if="i>0"> · </span>[[ a.object_relation ]]: [[ a.value.length > 40 ? a.value.substring(0,40)+'…' : a.value ]]
                                        </template>
                                        <span v-if="obj.attributes.length > 3" class="ms-1">+[[ obj.attributes.length - 3 ]] more</span>
                                    </div>
                                </div>
                            </div>
                            <!-- Standalone attributes in local panel -->
                            <div v-if="local_standalone_attrs.length" class="mt-2 pt-2 border-top">
                                <div class="d-flex align-items-center justify-content-between mb-1">
                                    <span class="text-muted small fw-semibold"><i class="misp-icon misp-icon-attribute misp-simple me-1"></i>Standalone attributes ([[ local_standalone_attrs.length ]])</span>
                                    <button v-if="direction === 'send'" type="button" class="btn btn-link btn-sm py-0" @click="toggle_local_sa_all()">
                                        [[ selected_local_sa_ids.length === local_standalone_attrs.length ? 'Deselect all' : 'Select all' ]]
                                    </button>
                                </div>
                                <div v-for="sa in local_standalone_attrs" :key="'lsa-'+sa.id" class="border-bottom py-1 px-1">
                                    <div class="form-check mb-0">
                                        <input class="form-check-input" type="checkbox" :value="sa.id"
                                               v-model="selected_local_sa_ids" :id="'lsa-'+instance.case_task_instance_id+'-'+sa.id"
                                               :disabled="direction === 'receive'">
                                        <label class="form-check-label" :for="'lsa-'+instance.case_task_instance_id+'-'+sa.id" style="font-size:0.8em;">
                                            <span class="badge bg-secondary me-1"><i :class="attributeIconClass(sa.type, 'me-1')"></i>[[ sa.type ]]</span>
                                            <span>[[ sa.value.length > 50 ? sa.value.substring(0,50)+'…' : sa.value ]]</span>
                                            <template v-if="sa.synced_instances && sa.synced_instances.length">
                                                <span v-for="s in visibleSyncInstances(sa.synced_instances, syncListKey('local-attr', sa.id))" :key="'lsa-sync-'+sa.id+'-'+s.instance_id"
                                                      class="badge bg-info text-dark ms-1"
                                                      style="font-size:0.65em;"
                                                      :title="'Synced with ' + (s.instance_name || ('#' + s.instance_id)) + ' — UUID: ' + s.uuid">
                                                    <i class="fa-solid fa-cloud me-1"></i>[[ s.instance_name || ('#' + s.instance_id) ]]
                                                </span>
                                                <button v-if="hiddenSyncCount(sa.synced_instances, syncListKey('local-attr', sa.id))"
                                                        type="button"
                                                        class="btn btn-link btn-sm py-0 px-1 align-baseline"
                                                        @click.prevent="toggleSyncList(syncListKey('local-attr', sa.id))">
                                                    +[[ hiddenSyncCount(sa.synced_instances, syncListKey('local-attr', sa.id)) ]] more
                                                </button>
                                                <button v-else-if="sa.synced_instances.length > 2"
                                                        type="button"
                                                        class="btn btn-link btn-sm py-0 px-1 align-baseline"
                                                        @click.prevent="toggleSyncList(syncListKey('local-attr', sa.id))">
                                                    show less
                                                </button>
                                            </template>
                                        </label>
                                    </div>
                                </div>
                            </div>
                        </div>
                    </div>
                </div>
                <div class="col-md-6">
                    <div class="card h-100">
                        <div class="card-header d-flex justify-content-between align-items-center py-2">
                            <span class="fw-semibold">
                                Remote (MISP)
                                <span class="badge bg-secondary ms-1">[[ filtered_remote.length ]]</span>
                                <span v-if="direction === 'receive'" class="badge bg-primary ms-1">[[ selected_remote_uuids.length ]] selected</span>
                            </span>
                            <div class="d-flex gap-2 align-items-center">
                                <button v-if="direction === 'receive' && remote_objects.length" type="button"
                                        :class="['btn btn-sm py-0', show_unsynced_only ? 'btn-warning' : 'btn-outline-secondary']"
                                        @click="show_unsynced_only = !show_unsynced_only"
                                        title="Toggle: show only objects not yet synced locally">
                                    <i class="fa-solid fa-filter me-1"></i>Unsynced only
                                </button>
                                <button v-if="direction === 'receive' && remote_objects.length" type="button" class="btn btn-link btn-sm py-0" @click="toggle_remote_all()">
                                    [[ selected_remote_uuids.length === filtered_remote.length && filtered_remote.length > 0 ? 'Deselect all' : 'Select all' ]]
                                </button>
                                <button type="button" class="btn btn-sm btn-outline-secondary py-0" @click="load_remote_objects()" :disabled="is_loading_remote || !can_use_connector">
                                    <span v-if="is_loading_remote" class="spinner-border spinner-border-sm me-1" style="width:0.75rem;height:0.75rem;"></span>
                                    <i v-else class="fa-solid fa-rotate me-1"></i>
                                    [[ remote_objects.length ? 'Reload' : 'Load from MISP' ]]
                                </button>
                            </div>
                        </div>
                        <div class="card-body p-2">
                            <div class="d-flex gap-1 mb-2">
                                <input v-model="remote_search" class="form-control form-control-sm" placeholder="Search by name or value…" type="text">
                                <select v-model="remote_type_filter" class="form-select form-select-sm" style="max-width:130px;">
                                    <option value="">All types</option>
                                    <option v-for="t in remote_type_options" :key="t" :value="t">[[ t ]]</option>
                                </select>
                            </div>
                            <div v-if="is_loading_remote" class="text-center py-3">
                                <span class="spinner-border spinner-border-sm me-2"></span>Loading from MISP…
                            </div>
                            <div v-else style="max-height:380px; overflow-y:auto;">
                                <div v-if="!remote_objects.length" class="text-muted small p-2">
                                    Click "Load from MISP" to fetch remote objects.
                                </div>
                                <div v-else-if="!filtered_remote.length" class="text-muted small p-2">No objects match the filter.</div>
                                <div v-for="obj in filtered_remote" :key="obj.uuid"
                                        class="border-bottom py-1 px-1"
                                        :class="{ 'bg-body-secondary': direction === 'send' }">
                                    <div class="form-check mb-0">
                                        <input class="form-check-input" type="checkbox" :value="obj.uuid"
                                                v-model="selected_remote_uuids" :id="'robj-'+instance.case_task_instance_id+'-'+obj.uuid"
                                                :disabled="direction === 'send'">
                                        <label class="form-check-label" :for="'robj-'+instance.case_task_instance_id+'-'+obj.uuid">
                                            <span class="fw-semibold"><i :class="objectIconClass(obj.name, 'me-1 text-secondary')"></i>[[ obj.name ]]</span>
                                            <span class="text-muted ms-1" style="font-size:0.8em;">([[ obj.attribute_count ]] attrs)</span>
                                            <span v-if="is_synced_locally(obj.uuid)" class="badge bg-success text-white ms-1" style="font-size:0.65em;" title="Already synced locally">
                                                <i class="fa-solid fa-check me-1"></i>Synced
                                            </span>
                                        </label>
                                    </div>
                                    <div v-if="obj.attributes_preview.length" class="text-muted ms-4" style="font-size:0.75em;">
                                        <template v-for="(a,i) in obj.attributes_preview">
                                            <span v-if="i>0"> · </span>[[ a.relation ]]: [[ a.value ]]
                                        </template>
                                    </div>
                                </div>
                                <!-- Standalone attributes in remote panel -->
                                <div v-if="remote_standalone_attrs.length" class="mt-2 pt-2 border-top">
                                    <div class="d-flex align-items-center justify-content-between mb-1">
                                        <span class="text-muted small fw-semibold"><i class="misp-icon misp-icon-attribute misp-simple me-1"></i>Standalone attributes ([[ remote_standalone_attrs.length ]])</span>
                                        <button v-if="direction === 'receive'" type="button" class="btn btn-link btn-sm py-0" @click="toggle_remote_sa_all()">
                                            [[ selected_remote_sa_uuids.length === remote_standalone_attrs.length ? 'Deselect all' : 'Select all' ]]
                                        </button>
                                    </div>
                                    <div v-for="sa in remote_standalone_attrs" :key="'rsa-'+sa.uuid" class="border-bottom py-1 px-1">
                                        <div class="form-check mb-0">
                                            <input class="form-check-input" type="checkbox" :value="sa.uuid"
                                                    v-model="selected_remote_sa_uuids" :id="'rsa-'+instance.case_task_instance_id+'-'+sa.uuid"
                                                    :disabled="direction === 'send'">
                                            <label class="form-check-label" :for="'rsa-'+instance.case_task_instance_id+'-'+sa.uuid" style="font-size:0.8em;">
                                                <span class="badge bg-secondary me-1"><i :class="attributeIconClass(sa.type, 'me-1')"></i>[[ sa.type ]]</span>
                                                <span>[[ sa.value.length > 50 ? sa.value.substring(0,50)+'…' : sa.value ]]</span>
                                            </label>
                                        </div>
                                    </div>
                                </div>
                            </div>
                        </div>
                    </div>
                </div>

                <!-- Event report import (receive + MISP only) -->
                <template v-if="direction === 'receive' && instance && instance.is_misp_connector">
                    <hr class="my-3">
                    <div class="d-flex align-items-center gap-3 flex-wrap">
                        <span class="fw-semibold"><i class="fa-solid fa-file-lines me-1"></i>Event report</span>
                        <button type="button" class="btn btn-sm btn-outline-info" :disabled="is_importing_report || !can_use_connector" @click="import_event_report()">
                            <span v-if="is_importing_report" class="spinner-border spinner-border-sm me-1" style="width:0.75rem;height:0.75rem;"></span>
                            <i v-else class="fa-solid fa-file-import me-1"></i>
                            Import event report as case note
                        </button>
                        <span class="text-muted small">Appends the MISP event's report(s) to the case note.</span>
                    </div>
                </template>
                <div class="d-flex align-items-center justify-content-end gap-2 mt-3 pt-2 border-top">
                    <div class="text-muted small me-auto">
                        <template v-if="direction === 'send'">
                            <i class="fa-solid fa-arrow-up me-1"></i>[[ selected_local_ids.length ]] object(s) + [[ selected_local_sa_ids.length ]] attribute(s) selected
                        </template>
                        <template v-else>
                            <i class="fa-solid fa-arrow-down me-1"></i>[[ selected_remote_uuids.length ]] remote object(s) + [[ selected_remote_sa_uuids.length ]] attribute(s) selected
                        </template>
                    </div>
                    <button type="button" class="btn btn-secondary" @click="$emit('close')">Cancel</button>
                    <button type="button" class="btn btn-primary" :disabled="is_submitting || !can_use_connector || send_blocked || (direction === 'send' && !send_ready)" @click="submit()">
                        <span v-if="is_submitting" class="spinner-border spinner-border-sm me-1" style="width:0.75rem;height:0.75rem;"></span>
                        [[ direction === 'send' ? 'Send to MISP' : 'Receive from MISP' ]]
                    </button>
                </div>
            </div>
        </template>

        <template v-else-if="direction === 'send'">
            <!-- Case & Task selection -->
            <div class="row g-3">
                <div class="col-md-6">
                    <div class="card h-100">
                        <div class="card-header py-2"><span class="fw-semibold">Case fields</span></div>
                        <div class="card-body">
                            <div class="form-check" v-for="(val,key) in case_fields" :key="key">
                                <input class="form-check-input" type="checkbox" :id="'case-field-'+key" v-model="case_fields[key]">
                                <label class="form-check-label" :for="'case-field-'+key">[[ key ]]</label>
                            </div>
                        </div>
                    </div>
                </div>
                <div class="col-md-6">
                    <div class="card h-100">
                        <div class="card-header py-2"><span class="fw-semibold">Tasks</span></div>
                        <div class="card-body" style="max-height:380px; overflow-y:auto;">
                            <div v-if="!tasks.length" class="text-muted small p-2">No tasks in this case.</div>
                            <div v-for="t in tasks" :key="t.uuid" class="border-bottom py-1 px-1">
                                <div class="form-check mb-1">
                                    <input class="form-check-input" type="checkbox" :id="'task-select-'+t.uuid" v-model="selected_tasks_map[t.uuid].include">
                                    <label class="form-check-label" :for="'task-select-'+t.uuid">
                                        <span class="fw-semibold">[[ t.title || t.uuid ]]</span>
                                    </label>
                                </div>
                                <div class="ms-3 small text-muted d-flex gap-3">
                                    <div class="form-check">
                                        <input class="form-check-input" type="checkbox" :id="'task-notes-'+t.uuid" v-model="selected_tasks_map[t.uuid].include_notes">
                                        <label class="form-check-label" :for="'task-notes-'+t.uuid">Include notes</label>
                                    </div>
                                    <div class="form-check">
                                        <input class="form-check-input" type="checkbox" :id="'task-res-'+t.uuid" v-model="selected_tasks_map[t.uuid].include_resources">
                                        <label class="form-check-label" :for="'task-res-'+t.uuid">Include resources</label>
                                    </div>
                                </div>
                            </div>
                        </div>
                    </div>
                </div>
            </div>

            <div class="d-flex align-items-center justify-content-end gap-2 mt-3 pt-2 border-top">
                <div class="text-muted small me-auto">
                    [[ selected_case_fields.length ]] case field(s) and [[ selected_tasks.length ]] task(s) selected
                    <div v-if="case_fields.notes || selected_tasks.some(task => task.include_notes)">Note variables are sent as written.</div>
                </div>
                <button type="button" class="btn btn-secondary" @click="$emit('close')">Cancel</button>
                <button type="button" class="btn btn-primary" :disabled="is_submitting || !send_ready || !can_use_connector || send_blocked" @click="submit()">
                    <span v-if="is_submitting" class="spinner-border spinner-border-sm me-1" style="width:0.75rem;height:0.75rem;"></span>
                    Send to MISP
                </button>
            </div>
        </template>
    </div>
    `
}
