"""Answers, messages, notices and conversations (docs/phase7_plan.md §3.4, step X2): the presses of Home and a
project's page. Each endpoint checks who may and what is there, then runs one action through writes.perform; the
runner is woken where a message is on its way. A yes to a changed decision needs a fresh sign-in (design §9.5)."""
from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import TypeVar

from pydantic import Field

import files
import roles
import store
from dashboard import login, read_views, stepup, writes
from dashboard.api_types import Model, Params
from dashboard.errors import ApiError
from dashboard.pages.home import notice_rows
from dashboard.routes import Call, Endpoint, Reply

T = TypeVar("T")
GONE = "This is no longer there. Nothing was sent."
NOT_SENDABLE = "This couldn't be sent. Nothing was sent."
NEWER = "A newer reply came, so that suggested answer wasn't sent. Read it first."
FAILED = "A message here didn't arrive. Press Try again on it first."
TAKEN_DOWN = "This notice was taken down. Write in the project's message box instead."


class QuestionPath(Params):
    question: int = Field(ge=1, le=2**63 - 1)


class ProjectPath(Params):
    project: int = Field(ge=1, le=2**63 - 1)


class MessagePath(Params):
    message: int = Field(ge=1, le=2**63 - 1)


class NoticePath(Params):
    notice: int = Field(ge=1, le=2**63 - 1)


class AnswerRequest(Model):
    """The typed text, or the index of the option that was clicked; one of the two."""
    text: str | None = Field(max_length=writes.LENGTHS["text"])
    option: int | None = Field(ge=0, le=1000)


class DecideRequest(Model):
    accept: bool
    version: int                    # of the entry the reader saw


class MessageRequest(Model):
    text: str = Field(min_length=1, max_length=writes.LENGTHS["text"])
    files: list[int] = Field(default=[], max_length=files.PER_MESSAGE)      # ids of the sender's uploads


class ReplyRequest(Model):
    text: str = Field(min_length=1, max_length=writes.LENGTHS["text"])
    option: bool = False            # a click on a suggested answer, not typed words (D-440)
    seen: int | None = Field(default=None, ge=0, le=2**31)      # with `option`: the replies the card showed
    files: list[int] = Field(default=[], max_length=files.PER_MESSAGE)      # ids of the sender's uploads


class DismissRequest(Model):
    seen_at: str = Field(max_length=64)      # the newest message the card showed


class NoBody(Model):
    pass


class TalkResponse(Model):
    id: int


async def _db(call: Call, run: Callable[[sqlite3.Connection], T]) -> T:
    return await login._db(call.ctx.db_path, run)


async def _question_project(call: Call) -> int | None:
    number = call.typed_params(QuestionPath).question
    return await _db(call, lambda conn: read_views.question_project(conn, number))


async def _message_project(call: Call) -> int | None:
    number = call.typed_params(MessagePath).message
    return await _db(call, lambda conn: read_views.message_project(conn, number))


async def _notice_project(call: Call) -> int | None:
    number = call.typed_params(NoticePath).notice
    return await _db(call, lambda conn: read_views.notice_project(conn, number))


async def _thread(call: Call, role: roles.Role = "editor") -> list[store.Row]:
    """The messages of the conversation the request names; the caller has `role` on every project in it."""
    number = call.typed_params(MessagePath).message

    def read(conn: sqlite3.Connection) -> tuple[list[store.Row], list[int | None]]:
        m = store.inbox_row(conn, number)
        rows = store.inbox_thread_rows(conn, m["parent_id"] if m["parent_id"] is not None else m["id"])
        return rows, [p for r in rows for p in read_views.message_projects(conn, r["id"])]

    rows, projects = await _db(call, read)
    for project in projects:
        await call.require_project(project, role)
    return rows


def _with(ids: list[int]) -> dict[str, list[int]]:
    """The `files` param of a message, only where it has any."""
    return {"files": ids} if ids else {}


async def answer(call: Call) -> Reply:
    body, number = call.json_body(AnswerRequest), call.typed_params(QuestionPath).question
    given = {k: v for k, v in (("answer", body.text), ("option", body.option)) if v is not None}
    await writes.perform(call, "question.answer", {"task_id": number, **given}, wake=True, says={
        404: GONE, 409: "This question was already answered or closed. Nothing was sent.",
        422: "This couldn't be sent: the answers to pick from have changed. Nothing was sent."}, message=True)
    return Reply(TalkResponse(id=number))


async def decide(call: Call) -> Reply:
    body, number = call.json_body(DecideRequest), call.typed_params(QuestionPath).question
    if body.accept:                 # design §9.5: only the yes changes what holds
        if call.session is None:
            raise RuntimeError("a session endpoint without a session")
        await stepup.require_fresh(call.ctx.passkeys, call.ctx.db_path, call.session)
    await writes.perform(call, "question.decide", {"task_id": number, "choice": "approve" if body.accept else "reject",
                                                   "decision_version": body.version}, wake=True, says={
        404: GONE, 409: "This change was already decided, or it changed since you saw it. Nothing was done.",
        422: "This can't be decided here. Nothing was done."})
    return Reply(TalkResponse(id=number))


async def post_message(call: Call) -> Reply:
    body, number = call.json_body(MessageRequest), call.typed_params(ProjectPath).project
    reader = await call.visible_projects()
    await _db(call, lambda conn: read_views.project_ref(conn, reader, number))       # 404
    sent = await writes.perform(call, "inbox.post", {"text": body.text, "project": number, **_with(body.files)},
                                wake=True, says={422: NOT_SENDABLE}, message=True)
    return Reply(TalkResponse(id=sent["id"]))


async def reply(call: Call) -> Reply:
    body = call.json_body(ReplyRequest)
    await _thread(call)
    number = call.typed_params(MessagePath).message
    sent = await writes.perform(call, "inbox.post", {"text": body.text, "parent": number, "option": body.option,
                                                     "seen": body.seen, **_with(body.files)}, wake=True,
                                says={409: NEWER if body.option else FAILED, 422: NOT_SENDABLE}, message=True)
    return Reply(TalkResponse(id=sent["id"]))


async def reply_notice(call: Call) -> Reply:
    body, number = call.json_body(ReplyRequest), call.typed_params(NoticePath).notice
    reader, user = await call.visible_projects(), writes.person(call)

    def read(conn: sqlite3.Connection) -> int | None:
        notice = store.get_notice(conn, number)
        if notice is not None and notice["dismissed_at"] is not None:
            raise ApiError(409, "conflict", TAKEN_DOWN)
        if not any(n["id"] == number for n in notice_rows(conn, reader, user, dismissed=False)):
            raise read_views.not_found()
        root = store.inbox_notice_root(conn, number)
        return None if root is None else int(root["id"])

    root = await _db(call, read)
    params: dict[str, object] = {"text": body.text, "option": body.option, "seen": body.seen, **_with(body.files)}
    if body.option:                 # a suggested answer is a follow-up in the notice's conversation
        if root is None:
            raise ApiError(409, "conflict", NEWER)
        params["parent"] = root
    else:
        params["notice"] = number
    sent = await writes.perform(call, "inbox.post", params, wake=True,
                                says={409: NEWER if body.option else FAILED, 422: NOT_SENDABLE}, message=True)
    return Reply(TalkResponse(id=sent["id"]))


async def dismiss(call: Call) -> Reply:
    body = call.json_body(DismissRequest)
    root = int((await _thread(call, "viewer"))[0]["id"])
    await writes.perform(call, "inbox.put_away", {"message_id": root, "seen_at": body.seen_at}, says={
        409: "This conversation has no reply yet, or its notice is still up, so it stays.",
        422: "This couldn't be put away. Nothing was changed."})
    return Reply(TalkResponse(id=root))


async def retry(call: Call) -> Reply:
    call.json_body(NoBody)
    rows = await _thread(call)
    failed = next((int(m["id"]) for m in rows if m["status"] == "error"), None)
    if failed is not None:          # none: it is on its way again already
        await writes.perform(call, "inbox.retry", {"message_id": failed}, wake=True,
                             says={409: "It is on its way already."})
    return Reply(TalkResponse(id=int(rows[0]["id"])))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("question_answer", "POST", "/api/v1/questions/{question}/answer", "session", AnswerRequest,
             TalkResponse, answer, "Answer a question with typed words or a clicked option (D-300).",
             params=QuestionPath, role="editor", project=_question_project, idempotent=True),
    Endpoint("question_decide", "POST", "/api/v1/questions/{question}/decide", "session", DecideRequest,
             TalkResponse, decide, "Yes or no to a changed decision (D-322); the yes needs a fresh sign-in.",
             params=QuestionPath, role="editor", project=_question_project, idempotent=True),
    Endpoint("project_message", "POST", "/api/v1/projects/{project}/messages", "session", MessageRequest,
             TalkResponse, post_message, "Write to a project's task-manager (D-444).",
             params=ProjectPath, role="editor", project="project", idempotent=True),
    Endpoint("message_reply", "POST", "/api/v1/messages/{message}/replies", "session", ReplyRequest,
             TalkResponse, reply, "Write on in a conversation, or press a suggested answer (D-440).",
             params=MessagePath, role="editor", project=_message_project, idempotent=True),
    Endpoint("notice_reply", "POST", "/api/v1/notices/{notice}/replies", "session", ReplyRequest,
             TalkResponse, reply_notice, "Reply to a notice (D-409).",
             params=NoticePath, role="editor", project=_notice_project, idempotent=True),
    Endpoint("message_dismiss", "POST", "/api/v1/messages/{message}/dismiss", "session", DismissRequest,
             TalkResponse, dismiss, "Put a conversation away for yourself (D-731).",
             params=MessagePath, role="viewer", project=_message_project, idempotent=True),
    Endpoint("message_retry", "POST", "/api/v1/messages/{message}/retry", "session", NoBody,
             TalkResponse, retry, "Send a failed message of a conversation again.",
             params=MessagePath, role="editor", project=_message_project, idempotent=True),
)
