import assert from 'node:assert/strict';
import { webcrypto } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const source = (await readFile(new URL('../../app/static/js/chatbot.js', import.meta.url), 'utf8'))
    .replace(/^import .*toaster\.js';$/m, 'const create_message = () => {}; const message_list = {value: []};');

function deferred() {
    let resolve;
    const promise = new Promise(settle => { resolve = settle; });
    return { promise, resolve };
}

function runChat(fetch, caseId) {
    let view;
    runInNewContext(source, {
        fetch, TextDecoder, URLSearchParams,
        window: { crypto: webcrypto },
        document: { getElementById(id) { return id === 'chatbot-panel' ? { dataset: { caseId } } : null; } },
        Vue: {
            createApp: ({ setup }) => ({ mount() { view = setup(); } }),
            ref: value => ({ value }),
            onMounted: () => {},
            nextTick: async action => action?.(),
            computed: get => ({ get value() { return get(); } }),
        },
    });
    return view;
}

function events(...records) {
    return new Response(records.map(record => JSON.stringify(record) + '\n').join(''), {
        headers: { 'Content-Type': 'application/x-ndjson' },
    });
}

const makeReply = (id, from, content) => ({ id, reply_to_id: from, role: 'assistant', content });
const messageInSecondChat = { id: 21, role: 'user', content: 'Message in chat 2' };

for (const existing of [true, false]) {
    test(`switching chats while ${existing ? 'waiting for a reply' : 'starting a new chat'} preserves the destination`, async () => {
        const fetchReply = deferred();
        const target = existing ? 1 : 3;
        let payload;
        const view = runChat((url, options) => {
            if (url === '/chatbot/ask') {
                payload = JSON.parse(options.body);
                return fetchReply.promise;
            }
            if (url === '/chatbot/conversation/2') return Response.json({ messages: [messageInSecondChat] });
            if (url === '/chatbot/conversations') return Response.json([]);
            throw new Error(`Unexpected request ${url}`);
        });
        if (existing) view.currentConvId.value = target;
        view.newMessage.value = 'Question in the first chat';
        const pending = view.sendMessage();
        await view.openConversation(2);
        const saved = { id: 10, role: 'user', content: payload.message, client_message_id: payload.client_message_id };
        fetchReply.resolve(events(
            { event: 'started', conversation_id: target, message: saved },
            { event: 'done', assistant: makeReply(11, saved.id, 'Answer for the first chat') },
        ));
        await pending;
        assert.equal(payload.conversation_id, existing ? 1 : null);
        assert.equal(view.currentConvId.value, 2);
        assert.deepEqual(Array.from(view.messages.value, message => message.content), ['Message in chat 2']);
    });
}

test('ignores a conversation response that arrives after a newer navigation', async () => {
    const older = deferred();
    const view = runChat(url => url.endsWith('/1') ? older.promise : Response.json({ messages: [messageInSecondChat] }));
    const first = view.openConversation(1);
    await view.openConversation(2);
    older.resolve(Response.json({ messages: [] }));
    await first;
    assert.equal(view.currentConvId.value, 2);
    assert.equal(view.messages.value[0].id, messageInSecondChat.id);
});

test('retry retains the question ID, conversation and case while creating a new stop ID', async () => {
    const payloads = [];
    const view = runChat((url, options) => {
        if (url === '/chatbot/conversations') return Response.json([]);
        const payload = JSON.parse(options.body);
        payloads.push(payload);
        const saved = { id: 1, role: 'user', content: payload.message, client_message_id: payload.client_message_id };
        return events(
            { event: 'started', conversation_id: 3, case_id: 96, message: saved },
            payloads.length === 1 ? { event: 'error', error: 'Ollama disconnected' }
                : { event: 'done', assistant: makeReply(2, 1, 'Summary') },
        );
    }, '96');
    view.newMessage.value = 'Summarize this case';
    await view.sendMessage();
    assert.equal(view.attemptErrors.value[payloads[0].client_message_id], 'Ollama disconnected');
    await view.submit(view.messages.value[0]);
    assert.equal(payloads[0].client_message_id, payloads[1].client_message_id);
    assert.notEqual(payloads[0].request_id, payloads[1].request_id);
    assert.equal(payloads[1].conversation_id, 3);
    assert.equal(payloads[1].case_id, 96);
    assert.deepEqual(Array.from(view.messages.value, message => message.content), ['Summarize this case', 'Summary']);
});

test('model discovery failure shows the configured default and stops loading', async () => {
    const view = runChat(() => Response.json({ default_model: 'qwen3.6:latest', models: [], error: 'Ollama is unavailable' }, { status: 502 }));
    await view.loadModels();
    assert.equal(view.selectedModelLabel.value, 'qwen3.6:latest');
    assert.equal(view.modelError.value, 'Ollama is unavailable');
    assert.equal(view.loadingModels.value, false);
});
