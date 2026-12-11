import asyncio
import datetime
import json
import re
import time
from dataclasses import dataclass

import requests as http_requests
from redis.exceptions import RedisError
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError

from flask import Blueprint, Response, abort, current_app, jsonify, render_template, request, stream_with_context
from flask_login import login_required, current_user

from app.extensions import db
from app.db_class.db import ChatConversation, ChatMessage

from ..utils.logger import flowintel_log

from .chatbot_core import (
    GENERATION_TIMEOUT_SECONDS, ChatbotError, GenerationStopped, GenerationTimedOut, cancel_current_generation,
    get_chatbot_response, ollama_connection, ollama_model, stream_chatbot_response,
)
from .chatbot_context import MAX_HISTORY_MESSAGES


chatbot_blueprint = Blueprint(
    'chatbot',
    __name__,
    template_folder='templates',
    static_folder='static'
)

_REQUEST_ID = re.compile(r"[0-9a-f]{32}")
_STREAM_TYPE = "application/x-ndjson"


@dataclass(frozen=True)
class ChatTurn:
    conversation_id: int
    case_id: int | None
    user_id: int
    user_email: str
    message: dict
    history: list
    model: str | None
    request_id: str | None
    deadline: int | None
    reply: dict | None = None


@chatbot_blueprint.before_request
def _chatbot_enabled_guard():
    """Block all chatbot routes when ENABLE_CHATBOT is not set."""
    if not current_app.config.get("ENABLE_CHATBOT", False):
        abort(404)

@chatbot_blueprint.route("/", methods=['GET'])
@login_required
def index():
    flowintel_log("audit", 200, "Chatbot page accessed", User=current_user.email)
    case_id = request.args.get('case_id', type=int)
    if case_id is not None and not 1 <= case_id <= 2_147_483_647:
        case_id = None
    return render_template("chatbot/chatbot.html", case_id=case_id)


@chatbot_blueprint.route("/models", methods=['GET'])
@login_required
def list_models():
    """Return available Ollama models from the configured Ollama instance."""
    base_url, headers = ollama_connection()
    try:
        resp = http_requests.get(f'{base_url}/api/tags', headers=headers, timeout=5)
        resp.raise_for_status()
        models = [m['name'] for m in resp.json()['models']]
    except (http_requests.RequestException, ValueError, KeyError, TypeError):
        current_app.logger.warning("Could not load Ollama models", exc_info=True)
        return jsonify({"models": [], "default_model": ollama_model(),
                        "error": "Could not load models from Ollama. Check the connection and try again."}), 502
    return jsonify({"models": models, "default_model": ollama_model()})


@chatbot_blueprint.route("/model", methods=['GET'])
@login_required
def model_details():
    model = ollama_model(request.args.get('name'))
    if len(model) > 100:
        return jsonify({"error": "Invalid model name"}), 400
    base_url, headers = ollama_connection()
    try:
        resp = http_requests.post(f'{base_url}/api/show', headers=headers, json={"model": model}, timeout=5)
        if resp.status_code == 404:
            return jsonify({"error": "This model is unavailable in Ollama."}), 404
        resp.raise_for_status()
        capabilities = resp.json().get('capabilities')
    except (http_requests.RequestException, ValueError, AttributeError):
        return jsonify({"error": "Could not check the selected Ollama model."}), 502
    return jsonify({"supports_tools": "tools" in capabilities if isinstance(capabilities, list) else None})


@chatbot_blueprint.route("/conversations", methods=['GET'])
@login_required
def list_conversations():
    counts = (db.session.query(ChatMessage.conversation_id, func.count(ChatMessage.id).label('total'))
              .join(ChatConversation)
              .filter(ChatConversation.user_id == current_user.id)
              .group_by(ChatMessage.conversation_id).subquery())
    convs = (db.session.query(ChatConversation, counts.c.total)
             .outerjoin(counts, counts.c.conversation_id == ChatConversation.id)
             .filter(ChatConversation.user_id == current_user.id)
             .order_by(ChatConversation.updated_at.desc())
             .all())
    return jsonify([c.to_json(message_count=total or 0) for c, total in convs])


@chatbot_blueprint.route("/conversation/new", methods=['POST'])
@login_required
def new_conversation():
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "New Conversation")[:200]
    conv = ChatConversation(
        user_id=current_user.id,
        title=title,
        created_at=datetime.datetime.now(tz=datetime.timezone.utc),
        updated_at=datetime.datetime.now(tz=datetime.timezone.utc),
    )
    db.session.add(conv)
    db.session.commit()
    return jsonify(conv.to_json()), 201


@chatbot_blueprint.route("/conversation/<int:conv_id>", methods=['GET'])
@login_required
def get_conversation(conv_id):
    conv = ChatConversation.query.filter_by(id=conv_id, user_id=current_user.id).first()
    if not conv:
        return jsonify({"error": "Conversation not found"}), 404
    data = conv.to_json()
    data["messages"] = [m.to_json() for m in conv.messages]
    return jsonify(data)


@chatbot_blueprint.route("/conversation/<int:conv_id>", methods=['DELETE'])
@login_required
def delete_conversation(conv_id):
    conv = ChatConversation.query.filter_by(id=conv_id, user_id=current_user.id).first()
    if not conv:
        return jsonify({"error": "Conversation not found"}), 404
    db.session.delete(conv)
    db.session.commit()
    return jsonify({"message": "Deleted"}), 200


@chatbot_blueprint.route("/conversation/<int:conv_id>/title", methods=['PATCH'])
@login_required
def rename_conversation(conv_id):
    conv = ChatConversation.query.filter_by(id=conv_id, user_id=current_user.id).first()
    if not conv:
        return jsonify({"error": "Conversation not found"}), 404
    data = request.get_json()
    title = (data or {}).get("title", "").strip()
    if not title:
        return jsonify({"error": "Title cannot be empty"}), 400
    conv.title = title[:200]
    conv.updated_at = datetime.datetime.now(tz=datetime.timezone.utc)
    db.session.commit()
    return jsonify(conv.to_json())


def _prepare_turn(data):
    if not isinstance(data, dict) or not isinstance(data.get("message"), str):
        raise ChatbotError("invalid_message", "Message is required", 400)
    message = data["message"].strip()
    if not message or len(message) > 4000:
        raise ChatbotError("invalid_message", "Enter a message between 1 and 4000 characters.", 400)
    request_id = data.get("request_id")
    client_message_id = data.get("client_message_id")
    for token in (request_id, client_message_id):
        if token is not None and (not isinstance(token, str) or not _REQUEST_ID.fullmatch(token)):
            raise ChatbotError("invalid_request_id", "Invalid chatbot request ID", 400)
    conv_id = data.get("conversation_id")
    case_id = data.get("case_id")
    for item in (conv_id, case_id):
        if item is not None and (type(item) is not int or not 1 <= item <= 2_147_483_647):
            raise ChatbotError("invalid_context", "Invalid conversation or case ID", 400)
    model = data.get("model") or None
    if model is not None and (not isinstance(model, str) or len(model) > 100):
        raise ChatbotError("invalid_model", "Invalid Ollama model name", 400)

    user_id, user_email = current_user.id, current_user.email
    saved = None
    if client_message_id:
        saved = (ChatMessage.query.join(ChatConversation)
                 .filter(ChatMessage.client_message_id == client_message_id, ChatConversation.user_id == user_id)
                 .first())
    if saved is not None:
        if saved.content != message or (conv_id is not None and conv_id != saved.conversation_id):
            raise ChatbotError("message_conflict", "This message ID belongs to another request.", 409)
        conv_id = saved.conversation_id

    now = datetime.datetime.now(datetime.timezone.utc)
    if conv_id is None:
        conv = ChatConversation(user_id=user_id, case_id=case_id, title=message[:80], created_at=now, updated_at=now)
        db.session.add(conv)
        db.session.flush()
    else:
        conv = ChatConversation.query.filter_by(id=conv_id, user_id=user_id).first()
        if not conv:
            raise ChatbotError("conversation_not_found", "Conversation not found", 404)
        if case_id is not None and case_id != conv.case_id:
            raise ChatbotError("case_conflict", "Start a new chat to change the case.", 409)

    # A lease serializes turns across tabs and workers. A crashed worker's lease expires.
    started = int(time.time())
    deadline = started + GENERATION_TIMEOUT_SECONDS + 30
    reply = ChatMessage.query.filter_by(conversation_id=conv.id, reply_to_id=saved.id).first() if saved else None
    if reply is None:
        claimed = (ChatConversation.query.filter_by(id=conv.id)
                   .filter(or_(ChatConversation.generation_deadline.is_(None), ChatConversation.generation_deadline <= started))
                   .update({ChatConversation.generation_deadline: deadline}, synchronize_session=False))
        if not claimed:
            raise ChatbotError("conversation_busy", "This conversation already has a reply in progress.", 409)
        if saved is None:
            saved = ChatMessage(conversation_id=conv.id, role="user", content=message, created_at=now,
                                client_message_id=client_message_id)
            db.session.add(saved)
            conv.updated_at = now
            db.session.flush()
        else:
            # A different worker could have finished between the first read and claiming the lease.
            reply = ChatMessage.query.filter_by(conversation_id=conv.id, reply_to_id=saved.id).first()
            if reply is not None:
                ChatConversation.query.filter_by(id=conv.id, generation_deadline=deadline).update(
                    {ChatConversation.generation_deadline: None}, synchronize_session=False,
                )
            elif (ChatMessage.query.filter_by(conversation_id=conv.id, role="user")
                  .filter(ChatMessage.id > saved.id).first() is not None):
                raise ChatbotError("message_superseded", "Retry the most recent unanswered message in this chat.", 409)

    history = []
    if reply is None:
        prior = (ChatMessage.query.filter_by(conversation_id=conv.id).filter(ChatMessage.id < saved.id)
                 .order_by(ChatMessage.id.desc()).limit(MAX_HISTORY_MESSAGES).all())
        history = [{"role": item.role, "content": item.content} for item in reversed(prior)]
    turn = ChatTurn(conv.id, conv.case_id, user_id, user_email, saved.to_json(), history, model,
                    request_id, deadline if reply is None else None, reply.to_json() if reply else None)
    db.session.commit()
    db.session.remove()
    return turn


def _reply_data(turn, reply, title=None):
    return {"response": reply["content"], "model_name": reply["model_name"],
            "conversation_id": turn.conversation_id, "conversation_title": title, "assistant": reply}


def _save_reply(turn, answer, model_name, sources):
    conv = ChatConversation.query.filter_by(id=turn.conversation_id, user_id=turn.user_id,
                                            generation_deadline=turn.deadline).first()
    if not conv:
        raise ChatbotError("conversation_expired", "This conversation is no longer available.", 409)
    now = datetime.datetime.now(datetime.timezone.utc)
    reply = ChatMessage(conversation_id=conv.id, role="assistant", content=answer, model_name=model_name,
                        created_at=now, reply_to_id=turn.message["id"],
                        sources=[{"url": url, "label": label} for url, label in sources.items()])
    db.session.add(reply)
    if conv.title == "New Conversation":
        conv.title = turn.message["content"][:80]
    conv.updated_at = now
    conv.generation_deadline = None
    db.session.flush()
    data = _reply_data(turn, reply.to_json(), conv.title)
    db.session.commit()
    flowintel_log("audit", 200, "Chatbot query", User=turn.user_email)
    return data


def _release_turn(turn):
    if turn.deadline is None:
        return
    db.session.rollback()
    ChatConversation.query.filter_by(id=turn.conversation_id, generation_deadline=turn.deadline).update(
        {ChatConversation.generation_deadline: None}, synchronize_session=False,
    )
    db.session.commit()


def _error_data(error):
    if isinstance(error, GenerationTimedOut):
        error = ChatbotError("timed_out", "Chatbot generation timed out. Please try again.", 504)
    elif isinstance(error, GenerationStopped):
        error = ChatbotError("stopped", "Generation stopped", 409)
    elif not isinstance(error, ChatbotError):
        current_app.logger.error("Chatbot request failed", exc_info=error)
        error = ChatbotError("generation_failed", "The chatbot could not finish this request. Try again.", 500)
    return {"error": str(error), "code": error.code}, error.status


def _stream_turn(turn):
    def line(event, **details):
        return json.dumps({"event": event, **details}, ensure_ascii=False) + "\n"

    try:
        yield line("started", conversation_id=turn.conversation_id, case_id=turn.case_id, message=turn.message)
        if turn.reply is not None:
            yield line("done", **_reply_data(turn, turn.reply))
            return
        events = stream_chatbot_response(turn.message["content"], turn.history, turn.model, turn.user_id,
                                         turn.request_id, turn.case_id)
        with asyncio.Runner() as runner:
            try:
                while True:
                    event, details = runner.run(anext(events))
                    if event == "answer":
                        yield line("done", **_save_reply(turn, **details))
                        return
                    yield line(event, **details)
            finally:
                runner.run(events.aclose())
    except Exception as error:
        details, _ = _error_data(error)
        yield line("error", **details)
    finally:
        _release_turn(turn)


@chatbot_blueprint.route("/ask", methods=['POST'])
@login_required
def ask():
    try:
        turn = _prepare_turn(request.get_json(silent=True))
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "This message is already being submitted. Retry in a moment.", "code": "message_conflict"}), 409
    except ChatbotError as error:
        db.session.rollback()
        details, status = _error_data(error)
        return jsonify(details), status

    if request.accept_mimetypes.best_match(["application/json", _STREAM_TYPE]) == _STREAM_TYPE:
        return Response(stream_with_context(_stream_turn(turn)), mimetype=_STREAM_TYPE,
                        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
    try:
        if turn.reply is not None:
            return jsonify(_reply_data(turn, turn.reply))
        sources = {}
        answer, model_name = get_chatbot_response(turn.message["content"], history=turn.history, model=turn.model,
                                                  user_id=turn.user_id, request_id=turn.request_id,
                                                  case_id=turn.case_id, sources=sources)
        return jsonify(_save_reply(turn, answer, model_name, sources))
    except Exception as error:
        details, status = _error_data(error)
        return jsonify(details), status
    finally:
        _release_turn(turn)



@chatbot_blueprint.route("/stop", methods=['POST'])
@login_required
def stop_generation():
    """Request cancellation of a specific generation for the authenticated user."""
    data = request.get_json(silent=True)
    request_id = data.get("request_id") if isinstance(data, dict) else None
    if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
        return jsonify({"error": "Invalid generation request ID"}), 400

    try:
        cancel_current_generation(current_user.id, request_id)
    except RedisError:
        current_app.logger.warning("Could not send a chatbot stop request", exc_info=True)
        return jsonify({"error": "Could not stop generation. Please try again."}), 503
    return jsonify({"stop_requested": True}), 202
