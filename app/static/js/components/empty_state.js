/**
 * empty_state.js — "nothing here yet" block: faint Flowintel logo, a title, a hint and an optional action (slot).
 * <empty_state title="No files yet" hint="Upload one with the button above"><button>…</button></empty_state>
 */
import LOGO, { VIEWBOX } from './flow_logo_markup.js'

let counter = 0

export default {
    name: 'empty_state',
    props: {
        title: { type: String, default: 'Nothing here yet' },
        hint: { type: String, default: '' },
        icon: { type: String, default: '' },     // small icon shown before the title
        compact: { type: Boolean, default: false },
    },
    data() { return { uid: 'es' + (++counter) + '-' } },
    computed: { inner() { return LOGO.replaceAll('__U__', this.uid) } },
    template: `
    <div class="fi-empty" :class="{ 'fi-empty--compact': compact }">
        <svg class="fi-empty-logo" viewBox="${VIEWBOX}" aria-hidden="true" v-html="inner"></svg>
        <div class="fi-empty-title"><i v-if="icon" :class="icon" class="me-2"></i>{{ title }}</div>
        <div v-if="hint" class="fi-empty-hint">{{ hint }}</div>
        <div v-if="$slots.default" class="fi-empty-action"><slot></slot></div>
    </div>`
}
