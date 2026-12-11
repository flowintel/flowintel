"""Bound the context sent to Ollama and describe retrieved Flowintel records."""

import json
from urllib.parse import urlsplit


MAX_HISTORY_MESSAGES = 16
MAX_HISTORY_CHARS = 12_000
MAX_CASE_CHARS = 12_000
MAX_TOOL_CHARS = 6_000
MAX_TOOL_CONTEXT_CHARS = 24_000
MAX_SOURCES = 12


def recent_messages(history):
    remaining = MAX_HISTORY_CHARS
    messages = []
    for item in reversed((history or [])[-MAX_HISTORY_MESSAGES:]):
        if remaining <= 0:
            break
        content = bounded_text(item['content'], remaining)
        messages.append({'role': item['role'], 'content': content})
        remaining -= len(content)
    return list(reversed(messages))


def bounded_text(text, limit):
    marker = '\n[Content truncated]'
    if len(text) <= limit:
        return text
    if limit <= len(marker):
        return marker.strip()[:limit]
    return text[:limit - len(marker)] + marker


def record_sources(sources, method, path, text):
    if sources is None or method != 'GET' or len(sources) >= MAX_SOURCES:
        return
    try:
        data = json.loads(text)
    except ValueError:
        return
    parts = urlsplit(path).path.strip('/').split('/')
    records = data if isinstance(data, list) else [data]
    if len(parts) == 2 and parts[0] == 'case' and isinstance(data, dict):
        cases = data.get('cases')
        if isinstance(cases, list):
            records = cases
    case_tasks = len(parts) == 3 and parts[0] == 'case' and parts[2] in {'tasks', 'tasks_finished'}
    for record in records[:MAX_SOURCES]:
        if not isinstance(record, dict):
            continue
        record_id = record.get('id')
        case_id = record.get('case_id')
        title = record.get('title')
        if len(parts) == 2 and parts[0] == 'case' and type(record_id) is int and isinstance(title, str):
            sources.setdefault(f'/case/{record_id}', f'Case #{record_id} · {title[:120]}')
        elif ((case_tasks or (len(parts) == 2 and parts[0] == 'task'))
              and type(record_id) is int and type(case_id) is int and isinstance(title, str)):
            sources.setdefault(f'/case/{case_id}?task={record_id}', f'Task #{record_id} · {title[:120]}')
        elif (len(parts) == 3 and parts[0] == 'case' and parts[1].isdigit()
              and parts[2] == 'all_notes' and isinstance(record.get('notes'), list) and record['notes']):
            sources.setdefault(f'/case/{parts[1]}?tasks=tasks-notes', f'Task notes for case #{parts[1]}')
        elif (len(parts) == 3 and parts[0] == 'case' and parts[1].isdigit()
              and parts[2] == 'get_note' and isinstance(record.get('note'), str)):
            sources.setdefault(f'/case/{parts[1]}?tab=notes', f'Notes for case #{parts[1]}')
        elif (len(parts) == 3 and parts[0] == 'task' and parts[2] in {'get_note', 'get_all_notes'}
              and type(case_id) is int and type(record.get('task_id')) is int
              and (record.get('notes') or isinstance(record.get('note'), str))):
            task_id = record['task_id']
            sources.setdefault(f'/case/{case_id}?task={task_id}&task_tab_{task_id}=notes', f'Notes for task #{task_id}')
        if len(sources) >= MAX_SOURCES:
            break
