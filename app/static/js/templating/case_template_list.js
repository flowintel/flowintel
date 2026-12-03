/**
 * case_template_list.js — the list of case templates (/templating/cases), as a table or as cards,
 * in the same look as the case index (case_list.js, .cl-* classes from case_list.css).
 *
 *   <case_template_list :templates="list" :loading="loading" view="table"
 *                       :can-manage="true" @delete="(template) => ..."></case_template_list>
 *
 * The component only renders: search, sort, tag filter and pagination are done by the server
 * (/templating/get_page_case_templates). `delete` is emitted with the template; the page asks
 * for confirmation and deletes it.
 */
import tag_badge from '/static/js/components/tag-badge.js'
import tag_fit from '/static/js/components/tag-fit.js'
import smart_render from '/static/js/components/smart-render.js'
import loading_overlay from '/static/js/components/loading_overlay.js'

// Same clamp as case_list.js: the description is cut after 3 lines, faded only when it overflows.
const desc_clamp = {
    mounted(el) {
        const check = () => el.classList.toggle('is-clamped', el.scrollHeight > el.clientHeight + 1)
        el._clampRO = new ResizeObserver(check)
        el._clampRO.observe(el)
        el._clampMO = new MutationObserver(check)
        el._clampMO.observe(el, { childList: true, subtree: true, characterData: true })
        requestAnimationFrame(check)
    },
    unmounted(el) { el._clampRO?.disconnect(); el._clampMO?.disconnect() },
}

export default {
    name: 'case_template_list',
    delimiters: ['[[', ']]'],
    components: { tag_badge, smart_render, loading_overlay },
    directives: { 'tag-fit': tag_fit, 'desc-clamp': desc_clamp },
    props: {
        templates: { type: Array, default: () => [] },
        loading: { type: Boolean, default: false },
        view: { type: String, default: 'table' },
        canManage: { type: Boolean, default: false },
    },
    emits: ['delete'],
    setup(props) {
        const dayjs = window.dayjs

        function since(d) { return d ? dayjs.utc(d).fromNow() : '' }
        function full(d) { return d ? dayjs.utc(d).local().format('YYYY-MM-DD HH:mm') : '' }
        function has_desc(t) { return !!(t.description && t.description.trim()) }
        function tags(t) {
            return [
                ...(t.custom_tags || []).map(d => ({ kind: 'custom', d })),
                ...(t.tags || []).map(d => ({ kind: 'taxonomy', d })),
                ...(t.clusters || []).map(d => ({ kind: 'cluster', d })),
            ]
        }
        function can_act(t) {
            return props.canManage && !(t.current_user_permission && t.current_user_permission.read_only)
        }
        // A click anywhere on a row / card opens the template, except on a link, a button or a tag.
        function open_row(t, e) {
            if (e.target.closest('a, button, .tag-badge, .tg-pop, input, select')) return
            if (window.getSelection && String(window.getSelection())) return
            window.location.href = '/templating/case/' + t.id
        }

        return { since, full, has_desc, tags, can_act, open_row }
    },
    template: /* html */ `
    <loading_overlay :loading="loading" :empty="!templates.length" label="Loading case templates…">
    <template #skeleton>
    <div v-if="view === 'table'" class="cl-card lo-page">
      <table class="table cl-table">
        <thead><tr><th v-for="n in 6" :key="n"><span class="lo-sk" style="width: 60%"></span></th></tr></thead>
        <tbody>
          <tr v-for="n in 16" :key="n">
            <td><span class="lo-sk" style="width: 28px"></span></td>
            <td><span class="lo-sk" :style="{ width: (55 + (n * 7) % 35) + '%' }"></span><span class="lo-sk lo-sk-sm" style="width: 30%"></span></td>
            <td><span class="lo-sk" style="width: 80%"></span></td>
            <td><span class="lo-sk" style="width: 40px"></span></td>
            <td><span class="lo-sk" style="width: 70px"></span></td>
            <td><span class="lo-sk" style="width: 60px"></span></td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-else class="cl-grid lo-skeleton lo-page">
      <article v-for="n in 10" :key="n" class="cl-tile">
        <header class="cl-tile-head"><span class="lo-sk" style="width: 34px"></span><span class="lo-sk" :style="{ width: (35 + (n * 11) % 30) + '%' }"></span></header>
        <div class="cl-tile-meta"><span class="lo-sk" style="width: 90px"></span><span class="lo-sk" style="width: 110px"></span></div>
        <div><span class="lo-sk lo-sk-sm" style="width: 90%"></span><span class="lo-sk lo-sk-sm" style="width: 65%"></span></div>
      </article>
    </div>
    </template>

    <!-- ───── table ───── -->
    <div v-if="view === 'table'" class="cl-card">
      <div class="table-responsive">
        <table class="table cl-table">
          <thead>
            <tr>
              <th class="cl-col-id">ID</th>
              <th class="cl-col-title">Title</th>
              <th class="cl-col-tags">Tags</th>
              <th class="cl-col-version cl-hide-md">Version</th>
              <th class="cl-col-last_modif">Modified</th>
              <th class="cl-col-actions"><span class="visually-hidden">Actions</span></th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="t in templates" :key="t.id" class="cl-row" @click="open_row(t, $event)">
              <td class="cl-col-id"><span class="cl-id" :title="'Template ID ' + t.id">#[[ t.id ]]</span></td>
              <td class="cl-col-title">
                <a :href="'/templating/case/' + t.id" class="cl-title" :title="'Open the template: ' + t.title">[[ t.title ]]</a>
                <div class="cl-sub">
                  <span v-if="t.uuid" :title="'UUID: ' + t.uuid"><i class="misp-icon misp-icon-attribute misp-simple"></i><code class="ctl-uuid">[[ t.uuid ]]</code></span>
                  <span v-if="t.time_required" title="Time required"><i class="fa-solid fa-clock"></i>[[ t.time_required ]]</span>
                  <span v-if="(t.connector_instances || []).length" title="Connectors linked to the template"><i class="fa-solid fa-plug"></i>[[ t.connector_instances.length ]]</span>
                </div>
                <div v-if="has_desc(t)" v-desc-clamp class="cl-desc cl-desc--row" title="Description — click to open the template and read it all">
                  <smart_render :code="t.description" language="markdown" bare></smart_render>
                </div>
              </td>
              <td class="cl-col-tags">
                <div v-if="tags(t).length" v-tag-fit class="cl-tags" title="Tags, taxonomies and galaxies — hover a tag for details">
                  <template v-for="g in tags(t)">
                    <tag_badge v-if="g.kind === 'custom'" kind="custom" :label="g.d.name" :color="g.d.color" :icon-class="g.d.icon"></tag_badge>
                    <tag_badge v-else-if="g.kind === 'taxonomy'" kind="taxonomy" :label="g.d.name" :color="g.d.color" :title="g.d.description || g.d.name"></tag_badge>
                    <tag_badge v-else kind="cluster" :label="g.d.tag" :icon-name="g.d.icon" :title="g.d.description || g.d.tag" :meta="g.d.meta || ''"></tag_badge>
                  </template>
                </div>
                <span v-else class="cl-none" title="No tag, taxonomy or galaxy on this template">—</span>
              </td>
              <td class="cl-col-version cl-hide-md"><span class="ctl-version" title="Version">v[[ t.version ]]</span></td>
              <td class="cl-col-last_modif"><span :title="'Last modified: ' + full(t.last_modif)">[[ since(t.last_modif) ]]</span></td>
              <td class="cl-col-actions">
                <div v-if="can_act(t)" class="cl-actions">
                  <a class="ct-icon-btn" :href="'/templating/edit_case/' + t.id" title="Edit the case template"><i class="fa-solid fa-pen-to-square"></i></a>
                  <button type="button" class="ct-icon-btn ct-icon-btn--danger" title="Delete the case template" @click="$emit('delete', t)"><i class="fa-solid fa-trash"></i></button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- ───── cards ───── -->
    <div v-else class="cl-grid">
      <article v-for="t in templates" :key="t.id" class="cl-tile" @click="open_row(t, $event)">
        <header class="cl-tile-head">
          <span class="cl-id" :title="'Template ID ' + t.id">#[[ t.id ]]</span>
          <a :href="'/templating/case/' + t.id" class="cl-title cl-tile-title" :title="'Open the template: ' + t.title">[[ t.title ]]</a>
          <span class="ctl-version" title="Version">v[[ t.version ]]</span>
        </header>

        <div class="cl-tile-meta">
          <span :title="'Last modified: ' + full(t.last_modif)"><i class="fa-solid fa-clock-rotate-left"></i>[[ since(t.last_modif) ]]</span>
          <span v-if="t.time_required" title="Time required"><i class="fa-solid fa-clock"></i>[[ t.time_required ]]</span>
          <span v-if="t.uuid" :title="'UUID: ' + t.uuid"><i class="misp-icon misp-icon-attribute misp-simple"></i><code class="ctl-uuid">[[ t.uuid ]]</code></span>
        </div>

        <div v-if="tags(t).length" v-tag-fit class="cl-tags" title="Tags, taxonomies and galaxies — hover a tag for details">
          <template v-for="g in tags(t)">
            <tag_badge v-if="g.kind === 'custom'" kind="custom" :label="g.d.name" :color="g.d.color" :icon-class="g.d.icon"></tag_badge>
            <tag_badge v-else-if="g.kind === 'taxonomy'" kind="taxonomy" :label="g.d.name" :color="g.d.color" :title="g.d.description || g.d.name"></tag_badge>
            <tag_badge v-else kind="cluster" :label="g.d.tag" :icon-name="g.d.icon" :title="g.d.description || g.d.tag" :meta="g.d.meta || ''"></tag_badge>
          </template>
        </div>

        <div v-if="has_desc(t)" v-desc-clamp class="cl-desc" title="Description — click to open the template and read it all">
          <smart_render :code="t.description" language="markdown" bare></smart_render>
        </div>
        <div v-else class="cl-none fst-italic small">No description</div>

        <footer class="cl-tile-foot">
          <div class="cl-counts">
            <span title="Connectors linked to the template"><i class="fa-solid fa-plug"></i>[[ (t.connector_instances || []).length ]]</span>
          </div>
          <div v-if="can_act(t)" class="cl-actions">
            <a class="ct-icon-btn" :href="'/templating/edit_case/' + t.id" title="Edit the case template"><i class="fa-solid fa-pen-to-square"></i></a>
            <button type="button" class="ct-icon-btn ct-icon-btn--danger" title="Delete the case template" @click="$emit('delete', t)"><i class="fa-solid fa-trash"></i></button>
          </div>
        </footer>
      </article>
    </div>
    </loading_overlay>
    `,
}
