const { createApp, ref, onMounted, nextTick, computed } = Vue;
import { create_message, message_list } from '/static/js/toaster.js';

const markdownParser = window.markdownit?.({ html: false, breaks: true });
const linkedCase = Number(document.getElementById('chatbot-panel')?.dataset.caseId) || null;

function replyMarkdown(source) {
    return { html: markdownParser?.render(source ?? '') ?? null, raw: false };
}

function copyWithSelection(text) {
    const previousFocus = document.activeElement;
    const field = document.createElement('textarea');
    field.value = text;
    field.readOnly = true;
    field.className = 'position-fixed opacity-0';
    document.body.appendChild(field);
    try {
        field.select();
        if (!document.execCommand('copy')) throw new Error('Copy failed');
    } finally {
        field.remove();
        previousFocus?.focus({ preventScroll: true });
    }
}

async function copyMarkdown(text) {
    try {
        if (navigator.clipboard?.writeText) {
            await navigator.clipboard.writeText(text).catch(() => copyWithSelection(text));
        } else {
            copyWithSelection(text);
        }
    } catch {
        await create_message('Could not copy Markdown', 'warning-subtle');
        return;
    }
    await create_message('Markdown copied', 'success-subtle');
}

async function readEvents(response, onEvent) {
    if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(body.error || 'The server could not start this reply. Try again.');
    }
    if (!response.headers.get('content-type')?.includes('application/x-ndjson') || !response.body) {
        throw new Error('The server did not start a reply. Reload the page and try again.');
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let finished = false;
    let closed = false;
    try {
        while (true) {
            const { value, done } = await reader.read();
            closed = done;
            buffer += decoder.decode(value, { stream: !done });
            const lines = buffer.split('\n');
            buffer = lines.pop();
            for (const line of lines) {
                if (!finished && line) finished = !!onEvent(JSON.parse(line));
            }
            if (done) break;
        }
        if (finished || (buffer.trim() && onEvent(JSON.parse(buffer)))) return;
        throw new Error('The reply was interrupted. Try again.');
    } finally {
        if (!closed) await reader.cancel().catch(() => {});
        reader.releaseLock();
    }
}

function requestId() {
    return Array.from(window.crypto.getRandomValues(new Uint8Array(16)),
        byte => byte.toString(16).padStart(2, '0')).join('');
}

function displayMessage(message) {
    return message.role === 'assistant' ? { ...message, markdown: replyMarkdown(message.content) } : message;
}

createApp({
    delimiters: ['[[', ']]'],
    setup() {
        const conversations = ref([]);
        const messages = ref([]);
        const currentConvId = ref(null);
        const caseId = ref(linkedCase);
        const models = ref([]);
        const defaultModel = ref('');
        const selectedModel = ref('');
        const loadingModels = ref(true);
        const modelError = ref('');
        const modelInfo = ref(Object.create(null));
        const newMessage = ref('');
        const opening = ref(false);
        const pending = ref(null);
        const attemptErrors = ref({});
        const navigationError = ref('');
        const editingTitleId = ref(null);
        const editingTitleValue = ref('');
        const csrfToken = document.getElementById('csrf_token')?.value || '';
        const chatMessages = ref(null);
        const chatInput = ref(null);
        const navigationVersion = ref(0);
        let openingRequest = null;
        let listVersion = 0;
        let capabilityVersion = 0;

        const effectiveModel = computed(() => selectedModel.value || defaultModel.value);
        const selectedModelLabel = computed(() => effectiveModel.value || 'Default model');
        const selectedModelInfo = computed(() => modelInfo.value[effectiveModel.value] || {});
        const sending = computed(() => pending.value !== null);
        const visibleTurn = computed(() => {
            const turn = pending.value;
            if (!turn || opening.value) return null;
            if (turn.conversationId !== null) return turn.conversationId === currentConvId.value ? turn : null;
            return turn.navigationVersion === navigationVersion.value ? turn : null;
        });
        const retryable = computed(() => {
            const message = messages.value.findLast(item => item.role === 'user');
            if (!message?.client_message_id || messages.value.some(item => item.reply_to_id === message.id && message.id)) return null;
            return message.client_message_id;
        });

        function adjustTextarea() {
            const el = chatInput.value;
            if (!el) return;
            el.style.height = 'auto';
            el.style.height = Math.min(el.scrollHeight, 200) + 'px';
        }

        function handleKeydown(event) {
            if (event.key === 'Enter' && event.ctrlKey) {
                event.preventDefault();
                sendMessage();
            }
        }

        function scrollToBottom() {
            if (chatMessages.value) chatMessages.value.scrollTop = chatMessages.value.scrollHeight;
        }

        async function loadConversationList() {
            const version = ++listVersion;
            try {
                const response = await fetch('/chatbot/conversations');
                if (!response.ok) throw new Error();
                const list = await response.json();
                if (version === listVersion) conversations.value = list;
            } catch {
                if (version === listVersion) navigationError.value = 'Could not load conversation history.';
            }
        }

        function upsertMessage(message) {
            const index = messages.value.findIndex(item =>
                (message.id && item.id === message.id) ||
                (message.client_message_id && item.client_message_id === message.client_message_id));
            const displayed = displayMessage(message);
            if (index >= 0) messages.value[index] = displayed;
            else messages.value.push(displayed);
            nextTick(scrollToBottom);
        }

        async function openConversation(id) {
            const version = ++navigationVersion.value;
            const selection = { id, answer: null };
            openingRequest = selection;
            opening.value = true;
            navigationError.value = '';
            try {
                const response = await fetch(`/chatbot/conversation/${id}`);
                if (!response.ok) throw new Error();
                const data = await response.json();
                if (version !== navigationVersion.value) return;
                currentConvId.value = id;
                caseId.value = data.case_id;
                messages.value = (data.messages || []).map(displayMessage);
                const turn = pending.value;
                if (turn?.conversationId === id && turn.message) upsertMessage(turn.message);
                if (selection.answer) upsertMessage(selection.answer);
                await nextTick();
                scrollToBottom();
            } catch {
                if (version === navigationVersion.value) navigationError.value = 'Could not open this conversation.';
            } finally {
                if (version === navigationVersion.value) {
                    openingRequest = null;
                    opening.value = false;
                    chatInput.value?.focus();
                }
            }
        }

        function newConversation(context = null) {
            ++navigationVersion.value;
            openingRequest = null;
            opening.value = false;
            navigationError.value = '';
            currentConvId.value = null;
            caseId.value = context;
            messages.value = [];
            nextTick(() => chatInput.value?.focus());
        }

        async function deleteConversation(id) {
            if (!confirm('Delete this conversation?')) return;
            try {
                const response = await fetch(`/chatbot/conversation/${id}`, {
                    method: 'DELETE', headers: { 'X-CSRFToken': csrfToken },
                });
                if (!response.ok) throw new Error();
                if (currentConvId.value === id) newConversation();
                await loadConversationList();
            } catch {
                navigationError.value = 'Could not delete the conversation.';
            }
        }

        function startTitleEdit(id, current) {
            editingTitleId.value = id;
            editingTitleValue.value = current || '';
            nextTick(() => document.querySelector('#conv-list input')?.focus());
        }

        function cancelTitleEdit() {
            editingTitleId.value = null;
            editingTitleValue.value = '';
        }

        async function saveTitle(id) {
            const title = editingTitleValue.value.trim();
            cancelTitleEdit();
            if (!title) return;
            try {
                const response = await fetch(`/chatbot/conversation/${id}/title`, {
                    method: 'PATCH', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
                    body: JSON.stringify({ title }),
                });
                if (!response.ok) throw new Error();
                await loadConversationList();
            } catch {
                navigationError.value = 'Could not rename the conversation.';
            }
        }

        async function loadModelInfo() {
            const name = effectiveModel.value;
            const version = ++capabilityVersion;
            if (!name) return;
            let info;
            try {
                const response = await fetch(`/chatbot/model?${new URLSearchParams({ name })}`);
                info = await response.json();
            } catch {
                info = { error: 'Could not check the selected Ollama model.' };
            }
            if (version === capabilityVersion) modelInfo.value[name] = info;
        }

        async function loadModels() {
            loadingModels.value = true;
            modelError.value = '';
            try {
                const response = await fetch('/chatbot/models');
                const data = await response.json();
                defaultModel.value = data.default_model || '';
                models.value = data.models || [];
                if (!response.ok) modelError.value = data.error || 'Could not load Ollama models.';
                else await loadModelInfo();
            } catch {
                modelError.value = 'Could not load Ollama models.';
            } finally {
                loadingModels.value = false;
            }
        }

        function selectModel(name) {
            selectedModel.value = name;
            loadModelInfo();
        }

        async function sendMessage() {
            const content = newMessage.value.trim();
            if (!content || sending.value || opening.value) return;
            const message = { role: 'user', content, client_message_id: requestId(), created_at: new Date().toLocaleString() };
            newMessage.value = '';
            adjustTextarea();
            await submit(message);
        }

        async function submit(message) {
            if (sending.value || opening.value) return;
            pending.value = {
                attemptId: requestId(), conversationId: currentConvId.value, navigationVersion: navigationVersion.value,
                message, progress: 'Starting reply', draft: '', stopping: false,
            };
            const turn = pending.value;
            const messageId = message.client_message_id;
            delete attemptErrors.value[messageId];
            upsertMessage(message);
            const body = {
                message: message.content, client_message_id: messageId, request_id: turn.attemptId,
                conversation_id: turn.conversationId, case_id: caseId.value, model: selectedModel.value || null,
            };
            try {
                const response = await fetch('/chatbot/ask', {
                    method: 'POST', headers: {
                        'Accept': 'application/x-ndjson', 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken,
                    },
                    body: JSON.stringify(body),
                });
                await readEvents(response, event => {
                    switch (event.event) {
                        case 'started': {
                            const wasVisible = visibleTurn.value === turn;
                            turn.conversationId = event.conversation_id;
                            turn.message = event.message;
                            if (wasVisible) {
                                currentConvId.value = event.conversation_id;
                                caseId.value = event.case_id;
                                upsertMessage(event.message);
                            } else if (currentConvId.value === event.conversation_id) {
                                upsertMessage(event.message);
                            }
                            loadConversationList();
                            break;
                        }
                        case 'progress':
                            turn.progress = event.text;
                            break;
                        case 'delta':
                            turn.draft += event.text;
                            if (visibleTurn.value === turn) nextTick(scrollToBottom);
                            break;
                        case 'reset':
                            turn.draft = '';
                            break;
                        case 'done':
                            if (openingRequest?.id === turn.conversationId) openingRequest.answer = event.assistant;
                            if (currentConvId.value === turn.conversationId) upsertMessage(event.assistant);
                            return true;
                        case 'error':
                            throw new Error(event.error);
                    }
                    return false;
                });
            } catch (error) {
                attemptErrors.value[messageId] = error.message || 'The reply failed. Try again.';
            } finally {
                const wasVisible = visibleTurn.value === turn;
                pending.value = null;
                loadConversationList();
                if (wasVisible) nextTick(() => chatInput.value?.focus());
            }
        }

        async function stopGeneration() {
            const turn = pending.value;
            if (!turn || turn.stopping) return;
            turn.stopping = true;
            try {
                const response = await fetch('/chatbot/stop', {
                    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
                    body: JSON.stringify({ request_id: turn.attemptId }),
                });
                if (response.ok) return;
            } catch {
                // The active request can still finish if the stop request fails.
            }
            turn.stopping = false;
            if (pending.value === turn) message_list.value.push({message: 'Could not stop the reply. Try again.', type: 'warning'});
        }

        function startCaseSummary() {
            newMessage.value = 'Summarize this case';
            sendMessage();
        }

        onMounted(() => {
            loadConversationList();
            loadModels();
        });

        return {
            message_list, conversations, messages, currentConvId, caseId, openConversation, newConversation,
            deleteConversation, startTitleEdit, saveTitle, cancelTitleEdit, editingTitleId, editingTitleValue,
            navigationError, opening, models, defaultModel, selectedModel, selectedModelLabel, selectedModelInfo,
            loadingModels, modelError, loadModels, selectModel, chatMessages, chatInput, newMessage, adjustTextarea,
            handleKeydown, sendMessage, submit, stopGeneration, startCaseSummary, sending, visibleTurn, attemptErrors,
            retryable, copyMarkdown,
        };
    },
}).mount('#main-container');
