"""Cookie-only JSON endpoints used by the web UI. FlexTrainer has no public or token API."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import FONT_SIZES, FONTS, THEMES
from ..database import get_db
from ..deps import throttled, ui_user
from ..models import (
    Attempt,
    Exam,
    Image,
    ImportJob,
    Material,
    PracticeSession,
    Question,
    QuickNote,
    Source,
    StudyNote,
    User,
    now,
)
from ..services import backup, exams, extract, gpt, images, imports, library, mslearn, parser, scraper, store, study

log = logging.getLogger("flextrainer.ui")
router = APIRouter(prefix="/ui", include_in_schema=False)


def _exam(db: Session, exam_id: int) -> Exam:
    e = db.get(Exam, exam_id)
    if not e:
        raise HTTPException(404, "Exam not found")
    return e


def _question(db: Session, qid: int) -> Question:
    q = db.get(Question, qid)
    if not q:
        raise HTTPException(404, "Question not found")
    return q


def _session(db: Session, sid: int) -> PracticeSession:
    s = db.get(PracticeSession, sid)
    if not s:
        raise HTTPException(404, "Practice session not found")
    return s


# ---------- appearance ----------


class AppearanceIn(BaseModel):
    theme: str | None = None
    font: str | None = None
    size: int | None = None


@router.post("/appearance")
def appearance(body: AppearanceIn, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    if body.theme is not None:
        if body.theme not in THEMES:
            raise HTTPException(422, "Unknown theme")
        user.theme = body.theme
    if body.font is not None:
        if body.font not in FONTS:
            raise HTTPException(422, "Unknown font")
        user.font = body.font
    if body.size is not None:
        if body.size not in FONT_SIZES:
            raise HTTPException(422, "Unknown text size")
        user.font_size = body.size
    db.commit()
    return {"theme": user.theme, "font": user.font, "size": user.font_size}


# ---------- exams ----------


class ExamIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)


@router.post("/exams")
def create_exam(body: ExamIn, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    e = Exam(title=body.title.strip(), description=body.description.strip())
    db.add(e)
    db.commit()
    return {"id": e.id}


@router.patch("/exams/{exam_id}")
def rename_exam(exam_id: int, body: ExamIn, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    e = _exam(db, exam_id)
    e.title, e.description = body.title.strip(), body.description.strip()
    db.commit()
    return {"ok": True}


@router.delete("/exams/{exam_id}")
def delete_exam(exam_id: int, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    db.delete(_exam(db, exam_id))
    db.commit()
    return {"ok": True}


@router.post("/exams/{exam_id}/reset")
def reset_progress(exam_id: int, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    e = _exam(db, exam_id)
    for s in list(e.sessions):
        db.delete(s)
    db.commit()
    return {"ok": True}


@router.post("/exams/{exam_id}/duplicate")
def duplicate_exam(exam_id: int, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    """Copy an exam with its questions (no progress, ChatGPT checks and sources are not copied)."""
    e = _exam(db, exam_id)
    copy = Exam(title=f"{e.title} (copy)"[:200], description=e.description)
    db.add(copy)
    db.flush()
    copied: dict[int, int] = {}

    def copy_image(iid: int) -> int | None:
        if iid not in copied:
            src = db.get(Image, iid)
            if not src:
                return None
            row = Image(
                exam_id=copy.id, sha1=src.sha1, mime=src.mime, width=src.width, height=src.height, data=src.data
            )
            db.add(row)
            db.flush()
            copied[iid] = row.id
        return copied[iid]

    parsed = [
        {
            "text": q.text,
            "options": q.options,
            "correct": q.correct,
            "qtype": q.qtype,
            "explanation": q.explanation,
            "answer_text": q.answer_text,
            "images": [n for n in (copy_image(i) for i in q.images) if n],
        }
        for q in sorted(e.questions, key=lambda x: x.position)
    ]
    exams.add_questions(db, copy, parsed, None)
    return {"id": copy.id}


# ---------- import ----------


def _queue(db: Session, exam: Exam, kind: str, name: str, load, use_ai: bool, generate: bool) -> int:
    job = imports.create_job(db, exam, kind, name)
    imports.submit(job.id, load, use_ai, generate)
    return job.id


def _jobs_response(db: Session, exam: Exam, ids: list[int]) -> dict:
    db.expire_all()  # the worker writes in its own session
    by_id = {j["id"]: j for j in imports.list_jobs(db, exam.id, limit=200)}
    return {"results": [by_id[i] for i in ids if i in by_id]}


@router.post("/exams/{exam_id}/upload")
def upload(
    exam_id: int,
    files: Annotated[list[UploadFile], File()],
    ai: Annotated[bool, Form()] = False,
    generate: Annotated[bool, Form()] = False,
    user: User = Depends(throttled),
    db: Session = Depends(get_db),
):
    e = _exam(db, exam_id)
    if len(files) > 20:
        raise HTTPException(422, "Upload at most 20 files at once.")
    ids = []
    for f in files:
        name = (f.filename or "file").rsplit("/", 1)[-1]
        data = f.file.read(extract.MAX_BYTES + 1)

        def load(progress, data=data, name=name):
            progress("Reading the file")
            return extract.extract_document(name, data), name, ""

        ids.append(_queue(db, e, "file", name, load, ai, generate))
    return _jobs_response(db, e, ids)


class ScrapeIn(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=10)
    ai: bool = False
    generate: bool = False


@router.post("/exams/{exam_id}/scrape")
def scrape(exam_id: int, body: ScrapeIn, user: User = Depends(throttled), db: Session = Depends(get_db)):
    e = _exam(db, exam_id)
    ids = []
    for url in (u.strip() for u in body.urls):
        if not url:
            continue

        def load(progress, url=url):
            progress("Fetching the page")
            doc, title = scraper.fetch(url)
            return doc, title or url, url

        ids.append(_queue(db, e, "url", url, load, body.ai, body.generate))
    return _jobs_response(db, e, ids)


class PasteIn(BaseModel):
    name: str = Field(default="Pasted text", max_length=300)
    text: str = Field(min_length=3, max_length=500_000)
    ai: bool = False
    generate: bool = False


@router.post("/exams/{exam_id}/paste")
def paste(exam_id: int, body: PasteIn, user: User = Depends(throttled), db: Session = Depends(get_db)):
    e = _exam(db, exam_id)
    name = body.name.strip() or "Pasted text"

    def load(progress):
        return extract.markdown_doc(body.text), name, ""

    return _jobs_response(db, e, [_queue(db, e, "paste", name, load, body.ai, body.generate)])


# ---------- import status ----------


@router.get("/imports")
def import_jobs(exam_id: int | None = None, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    return {"jobs": imports.list_jobs(db, exam_id), "active": imports.active_count(db)}


@router.get("/imports/active")
def imports_active(user: User = Depends(ui_user), db: Session = Depends(get_db)):
    return {"active": imports.active_count(db)}


@router.delete("/imports/finished")
def clear_finished_imports(user: User = Depends(ui_user), db: Session = Depends(get_db)):
    n = db.query(ImportJob).filter(ImportJob.status.not_in(imports.ACTIVE)).delete(synchronize_session=False)
    db.commit()
    return {"deleted": n}


class SourceIn(BaseModel):
    name: str = Field(min_length=1, max_length=300)


def _source(db: Session, source_id: int) -> Source:
    s = db.get(Source, source_id)
    if not s:
        raise HTTPException(404, "Source not found")
    return s


@router.patch("/sources/{source_id}")
def rename_source(source_id: int, body: SourceIn, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    _source(db, source_id).name = body.name.strip()
    db.commit()
    return {"ok": True}


@router.delete("/sources/{source_id}")
def delete_source(
    source_id: int, keep_questions: bool = False, user: User = Depends(ui_user), db: Session = Depends(get_db)
):
    s = _source(db, source_id)
    rows = db.query(Question).filter(Question.source_id == s.id)
    if keep_questions:
        rows.update({Question.source_id: None})
    else:
        rows.delete()
    exam_id = s.exam_id
    db.delete(s)
    db.commit()
    images.prune(db, exam_id)
    return {"ok": True}


# ---------- questions ----------


class QuestionIn(BaseModel):
    text: str = Field(min_length=3, max_length=5000)
    options: list[str] = Field(default_factory=list, max_length=8)
    correct: list[int] = Field(default_factory=list)
    explanation: str = Field(default="", max_length=4000)
    answer_text: str = Field(default="", max_length=4000)


def _validated(body: QuestionIn) -> tuple[list[str], list[int]]:
    options = [o.strip() for o in body.options if o.strip()]
    if options and len(options) < 2:
        raise HTTPException(422, "A multiple-choice question needs at least 2 options.")
    if any(c < 0 or c >= len(options) for c in body.correct):
        raise HTTPException(422, "A correct answer points to a missing option.")
    return options, sorted(set(body.correct))


@router.post("/exams/{exam_id}/questions")
def add_question(exam_id: int, body: QuestionIn, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    e = _exam(db, exam_id)
    options, correct = _validated(body)
    item = {
        "text": body.text.strip(),
        "options": options,
        "correct": correct,
        "qtype": "mc" if options else "open",
        "explanation": body.explanation.strip(),
        "answer_text": body.answer_text.strip(),
    }
    added, _ = exams.add_questions(db, e, [item], None)
    if not added:
        raise HTTPException(409, "An identical question already exists in this exam.")
    return {"ok": True}


class IdsIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=5000)


@router.post("/exams/{exam_id}/questions/delete")
def delete_questions(exam_id: int, body: IdsIn, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    e = _exam(db, exam_id)
    n = 0
    for q in db.query(Question).filter(Question.exam_id == e.id, Question.id.in_(body.ids)).all():
        db.delete(q)
        n += 1
    db.commit()
    images.prune(db, e.id)
    return {"deleted": n}


@router.post("/questions/{qid}/reset")
def reset_question(qid: int, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    """Forget the answers given to one question (it counts as unseen again)."""
    q = _question(db, qid)
    db.query(Attempt).filter(Attempt.question_id == q.id).delete()
    db.commit()
    return {"ok": True}


@router.get("/questions/{qid}")
def get_question(qid: int, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    return exams.question_json(_question(db, qid))


@router.patch("/questions/{qid}")
def edit_question(qid: int, body: QuestionIn, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    q = _question(db, qid)
    options, _ = _validated(body)
    q.qtype = "mc" if options else "open"
    q.text, q.options_json = body.text.strip(), json.dumps(options)
    q.correct_json, q.explanation = json.dumps(sorted(set(body.correct))), body.explanation.strip()
    q.answer_text = body.answer_text.strip()
    q.fingerprint = parser.fingerprint(q.text, options, images.shas(db, q.images))
    q.verify_status, q.verify_note, q.verify_link = "unchecked", "", ""
    q.ai_correct_json, q.ai_answer, q.verified_at = "[]", "", None
    _regrade(db, q)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Another question in this exam is identical.") from None
    return exams.question_json(q)


@router.delete("/questions/{qid}")
def delete_question(qid: int, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    q = _question(db, qid)
    exam_id = q.exam_id
    db.delete(q)
    db.commit()
    images.prune(db, exam_id)
    return {"ok": True}


# ---------- question pictures ----------


@router.get("/images/{image_id}")
def get_image(image_id: int, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    img = db.get(Image, image_id)
    if not img:
        raise HTTPException(404, "Picture not found")
    return Response(
        img.data,
        media_type=img.mime,
        headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"},
    )


def _set_images(db: Session, q: Question, ids: list[int]) -> None:
    q.images_json = json.dumps(ids)
    q.fingerprint = parser.fingerprint(q.text, q.options, images.shas(db, ids))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Another question in this exam is identical.") from None
    images.prune(db, q.exam_id)


@router.post("/questions/{qid}/images")
def add_question_image(
    qid: int, file: Annotated[UploadFile, File()], user: User = Depends(throttled), db: Session = Depends(get_db)
):
    q = _question(db, qid)
    if len(q.images) >= images.MAX_PER_QUESTION:
        raise HTTPException(422, f"A question can have at most {images.MAX_PER_QUESTION} pictures.")
    data = file.file.read(images.MAX_INPUT_BYTES + 1)
    img = images.store_image(db, q.exam_id, data, keep_small=True)
    if not img:
        raise HTTPException(422, "Use a PNG, JPEG, GIF or WebP picture of at most 8 MB.")
    if img.id not in q.images:
        _set_images(db, q, [*q.images, img.id])
    return exams.question_json(q)


@router.delete("/questions/{qid}/images/{image_id}")
def remove_question_image(qid: int, image_id: int, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    q = _question(db, qid)
    _set_images(db, q, [i for i in q.images if i != image_id])
    return exams.question_json(q)


@router.post("/questions/{qid}/verify")
def verify_question(qid: int, user: User = Depends(throttled), db: Session = Depends(get_db)):
    q = _question(db, qid)
    try:
        exams.verify_one(db, q)
    except gpt.GptError as exc:
        raise HTTPException(502, str(exc)) from exc
    return exams.question_json(q)


def _regrade(db: Session, q: Question) -> None:
    """After the answer key changed, grade every earlier answer to this question again."""
    if q.qtype != "mc":
        return
    for a in db.query(Attempt).filter(Attempt.question_id == q.id, Attempt.skipped.is_(False)):
        a.correct = exams.grade(q, json.loads(a.chosen_json or "[]"), None)


@router.post("/questions/{qid}/accept-ai")
def accept_ai(qid: int, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    q = _question(db, qid)
    if q.qtype == "mc" and q.ai_correct:
        q.correct_json = json.dumps(q.ai_correct)
    elif q.qtype == "open" and q.ai_answer:
        q.answer_text = q.ai_answer
    else:
        raise HTTPException(409, "ChatGPT has no answer for this question yet.")
    q.verify_status = "confirmed"
    _regrade(db, q)
    db.commit()
    return exams.question_json(q)


class KeyIn(BaseModel):
    correct: list[int] | None = None  # omit to keep the current answer key and only close the dispute


@router.post("/questions/{qid}/resolve")
def resolve_dispute(qid: int, body: KeyIn, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    """The owner decides: set the correct option(s) by hand, or keep the key. Marks the question as reviewed."""
    q = _question(db, qid)
    if body.correct is not None:
        if q.qtype != "mc":
            raise HTTPException(422, "Only multiple-choice questions have option letters.")
        if not body.correct or any(c < 0 or c >= len(q.options) for c in body.correct):
            raise HTTPException(422, "Pick at least one valid option.")
        q.correct_json = json.dumps(sorted(set(body.correct)))
        _regrade(db, q)
    q.verify_status = "reviewed"
    db.commit()
    return exams.question_json(q)


@router.post("/exams/{exam_id}/verify")
def verify_all(exam_id: int, redo: bool = False, user: User = Depends(throttled)):
    try:
        return exams.start_verify_all(exam_id, only_unchecked=not redo)
    except exams.ExamError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/exams/{exam_id}/verify/status")
def verify_progress(exam_id: int, user: User = Depends(ui_user)):
    return exams.verify_status(exam_id)


# ---------- practice ----------


class SessionIn(BaseModel):
    mode: str = Field(default="smart", pattern="^(smart|unseen|wrong|all|review|exam|bookmarked|disputed)$")
    count: int | None = Field(default=20, ge=1, le=1000)
    shuffle: bool = True
    start_id: int | None = None  # begin at this question and continue in exam order


@router.post("/exams/{exam_id}/sessions")
def start_session(exam_id: int, body: SessionIn, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    try:
        s = exams.create_session(db, _exam(db, exam_id), body.mode, body.count, body.shuffle, start_id=body.start_id)
    except exams.ExamError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"id": s.id}


@router.delete("/sessions/{sid}")
def end_session(sid: int, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    s = _session(db, sid)
    s.finished_at = s.finished_at or now()
    db.commit()
    return {"ok": True}


def _feedback(q: Question, correct: bool | None, chosen: list[int]) -> dict:
    return {
        "correct": correct,
        "chosen": chosen,
        "correct_indexes": q.effective_correct,
        "key_source": "file" if q.correct else ("chatgpt" if q.ai_correct else None),
        "explanation": q.explanation,
        "own_note": q.note,
        "answer": q.reference_answer,
        "ai": {
            "status": q.verify_status,
            "note": q.verify_note,
            "link": q.verify_link,
            "correct": q.ai_correct,
            "answer": q.ai_answer,
            "why": q.explain,
        },
        "disputed": q.verify_status == "disputed",
    }


@router.get("/sessions/{sid}")
def session_state(sid: int, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    s = _session(db, sid)
    prog = exams.session_progress(db, s)
    if prog["remaining"] == 0 and not s.finished_at:
        s.finished_at = now()
        db.commit()
    return {
        "id": s.id,
        "exam_id": s.exam_id,
        "exam_title": s.exam.title,
        "mode": s.mode,
        **prog,
        "finished": prog["remaining"] == 0,
        "gpt": store.openai_config(db)["configured"],
        "timer_seconds": s.timer_seconds,
    }


class TimerIn(BaseModel):
    seconds: int = Field(ge=0, le=7 * 24 * 3600)


@router.post("/sessions/{sid}/timer")
def save_timer(sid: int, body: TimerIn, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    """The page keeps the stopwatch; it saves the elapsed seconds when paused, now and then, and on leaving."""
    s = _session(db, sid)
    s.timer_seconds = body.seconds
    db.commit()
    return {"timer_seconds": s.timer_seconds}


@router.get("/sessions/{sid}/question")
def current_question(sid: int, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    s = _session(db, sid)
    prog = exams.session_progress(db, s)
    if not prog["next_id"]:
        return {"done": True}
    q = _question(db, prog["next_id"])
    return {
        "done": False,
        "index": prog["answered"] + 1,
        "total": prog["total"],
        "question": {
            **exams.question_json(q, full=False),
            "multi": len(q.effective_correct) > 1,
            "has_key": bool(q.effective_correct),
            "checked": q.verify_status != "unchecked",
        },
    }


@router.get("/sessions/{sid}/history/{n}")
def history(sid: int, n: int, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    """Read-only look at the n-th (0-based) question already answered in this session, in session order."""
    s = _session(db, sid)
    latest: dict[int, Attempt] = {}
    for a in db.query(Attempt).filter(Attempt.session_id == s.id).order_by(Attempt.id):
        latest[a.question_id] = a
    live = {i for (i,) in db.query(Question.id).filter(Question.id.in_(s.order or [0]))}
    seen = [i for i in s.order if i in live and i in latest]
    if n < 0 or n >= len(seen):
        raise HTTPException(404, "No such question in the history.")
    q, a = _question(db, seen[n]), latest[seen[n]]
    chosen = json.loads(a.chosen_json or "[]")
    return {
        "index": n + 1,
        "count": len(seen),
        "question": {**exams.question_json(q, full=False), "multi": len(q.effective_correct) > 1},
        "skipped": a.skipped,
        "feedback": _feedback(q, a.correct, chosen),
    }


@router.post("/questions/{qid}/reveal")
def reveal(qid: int, user: User = Depends(throttled), db: Session = Depends(get_db)):
    """Open questions: show the reference answer (asking ChatGPT when there is none yet)."""
    q = _question(db, qid)
    if not q.reference_answer and store.openai_config(db)["configured"]:
        try:
            exams.verify_one(db, q)
        except gpt.GptError as exc:
            log.warning("Reveal check failed: %s", exc)
    return _feedback(q, None, [])


class AnswerIn(BaseModel):
    question_id: int
    chosen: list[int] = Field(default_factory=list, max_length=8)
    self_correct: bool | None = None
    skip: bool = False


@router.post("/sessions/{sid}/answer")
def answer(sid: int, body: AnswerIn, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    s = _session(db, sid)
    q = _question(db, body.question_id)
    prog = exams.session_progress(db, s)
    if prog["next_id"] != q.id:
        raise HTTPException(409, "This question is not the current one in the session.")
    if body.skip:
        db.add(Attempt(session_id=s.id, question_id=q.id, chosen_json="[]", correct=None, skipped=True))
        db.commit()
        return {"skipped": True, **{k: v for k, v in exams.session_progress(db, s).items() if k != "next_id"}}
    if q.qtype == "mc":
        if not body.chosen or any(c < 0 or c >= len(q.options) for c in body.chosen):
            raise HTTPException(422, "Pick at least one valid option.")
        if not q.effective_correct and store.openai_config(db)["configured"]:
            try:
                exams.verify_one(db, q)  # no answer key in the source: ask ChatGPT first
            except gpt.GptError as exc:
                log.warning("Answer check failed: %s", exc)
    elif body.self_correct is None:
        raise HTTPException(422, "Say whether your answer was right.")
    ok = exams.grade(q, body.chosen, body.self_correct)
    db.add(Attempt(session_id=s.id, question_id=q.id, chosen_json=json.dumps(sorted(set(body.chosen))), correct=ok))
    db.commit()
    prog = exams.session_progress(db, s)
    if prog["remaining"] == 0:
        s.finished_at = now()
        db.commit()
    return {
        **_feedback(q, ok, sorted(set(body.chosen))),
        "needs_check": q.verify_status == "unchecked",
        "progress": {k: v for k, v in prog.items() if k != "next_id"},
    }


@router.get("/sessions/{sid}/summary")
def summary(sid: int, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    s = _session(db, sid)
    prog = exams.session_progress(db, s)
    rows = (
        db.query(Attempt, Question)
        .join(Question, Attempt.question_id == Question.id)
        .filter(Attempt.session_id == s.id, Attempt.correct.is_(False))
        .order_by(Attempt.id)
        .all()
    )
    graded = prog["correct"] + prog["wrong"]
    return {
        "exam_id": s.exam_id,
        "exam_title": s.exam.title,
        **{k: v for k, v in prog.items() if k != "next_id"},
        "accuracy": round(100 * prog["correct"] / graded) if graded else None,
        "timer_seconds": s.timer_seconds,
        "mode": s.mode,
        "score": round(100 * prog["correct"] / prog["total"]) if prog["total"] else 0,
        "pass_mark": study.PASS_MARK,
        "wrong_items": [{"id": q.id, "text": q.text} for _, q in rows],
    }


# ---------- bookmarks, own notes, translation, study notes ----------


class MarkIn(BaseModel):
    bookmarked: bool | None = None
    note: str | None = Field(default=None, max_length=2000)


@router.post("/questions/{qid}/mark")
def mark_question(qid: int, body: MarkIn, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    q = _question(db, qid)
    if body.bookmarked is not None:
        q.bookmarked = body.bookmarked
    if body.note is not None:
        q.note = body.note.strip()
    db.commit()
    return {"bookmarked": q.bookmarked, "note": q.note}


class TranslateIn(BaseModel):
    session_id: int | None = None  # with an answer in this session, the explanation is translated too


@router.post("/questions/{qid}/translate")
def translate_question(qid: int, body: TranslateIn, user: User = Depends(throttled), db: Session = Depends(get_db)):
    q = _question(db, qid)
    strings: dict = {"text": q.text, "options": q.options}
    answered = body.session_id is not None and (
        db.query(Attempt.id).filter(Attempt.session_id == body.session_id, Attempt.question_id == q.id).first()
    )
    if answered:
        why = q.explain
        strings.update(
            explanation=q.explanation,
            note=q.verify_note,
            signal=why["signal"],
            wrong_letters=list(why["wrong"]),
            wrong=list(why["wrong"].values()),
        )
    cache = json.loads(q.translation_json or "{}")
    # keyed on the source text, so edits and new checks are translated again
    key = hashlib.sha1(json.dumps(strings, sort_keys=True).encode()).hexdigest()
    if key not in cache:
        cfg = store.openai_config(db)
        if not cfg["configured"]:
            raise HTTPException(409, "Add your ChatGPT API key in Settings to translate questions.")
        try:
            source = {k: v for k, v in strings.items() if v and k != "wrong_letters"}
            result = {**strings, **gpt.translate(cfg, source)}
        except gpt.GptError as exc:
            raise HTTPException(502, str(exc)) from exc
        cache = dict(list(cache.items())[-3:])
        cache[key] = result
        q.translation_json = json.dumps(cache)
        db.commit()
    out = dict(cache[key])
    if "wrong_letters" in out:
        out["wrong"] = dict(zip(out.pop("wrong_letters"), out.get("wrong") or [], strict=False))
    return out


@router.post("/exams/{exam_id}/notes")
def make_notes(exam_id: int, user: User = Depends(throttled), db: Session = Depends(get_db)):
    """Write study notes in the background (followed on the Imports page)."""
    exam = _exam(db, exam_id)
    if not store.openai_config(db)["configured"]:
        raise HTTPException(409, "Add your ChatGPT API key in Settings first.")
    has_material = db.query(Material.id).filter(Material.exam_id == exam.id).first()
    if not has_material and not exam.questions:
        raise HTTPException(409, "Add study material or questions to this exam first.")
    job = imports.create_job(db, exam, "notes", f"Study notes · {exam.title}")
    imports.submit_notes(job.id)
    return {"id": job.id}


class DoneIn(BaseModel):
    done: bool


@router.post("/notes/{note_id}/done")
def note_done(note_id: int, body: DoneIn, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    n = db.get(StudyNote, note_id)
    if not n:
        raise HTTPException(404, "Study note not found")
    n.done = body.done
    db.commit()
    return {"done": n.done}


@router.post("/notes/{note_id}/add-questions")
def note_questions(note_id: int, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    n = db.get(StudyNote, note_id)
    if not n:
        raise HTTPException(404, "Study note not found")
    added, dupes = exams.add_questions(db, _exam(db, n.exam_id), n.body.get("questions") or [], None)
    return {"added": added, "duplicates": dupes}


# ---------- ChatGPT study material and Microsoft Learn ----------


def _need_key(db: Session) -> None:
    if not store.openai_config(db)["configured"]:
        raise HTTPException(409, "Add your ChatGPT API key in Settings first.")


class MakeIn(BaseModel):
    what: str = Field(pattern="^(summary|questions)$")


@router.post("/materials/{material_id}/make")
def make_from_material(material_id: int, body: MakeIn, user: User = Depends(throttled), db: Session = Depends(get_db)):
    m = _material(db, material_id)
    _need_key(db)
    if m.mime.startswith("image/"):
        raise HTTPException(422, "Pictures have no text to work with.")
    if m.exam_id is None:
        raise HTTPException(409, "Upload this under an exam first: results are saved with an exam.")
    label = "Summary" if body.what == "summary" else "Questions"
    job = imports.create_job(db, _exam(db, m.exam_id), body.what, f"{label} · {m.title}")
    submit = imports.submit_summary if body.what == "summary" else imports.submit_questions
    submit(job.id, m.id)
    return {"id": job.id}


class LearnIn(BaseModel):
    url: str = Field(min_length=10, max_length=500)
    chapters: bool = False
    questions: bool = False


@router.post("/exams/{exam_id}/learn")
def add_from_learn(exam_id: int, body: LearnIn, user: User = Depends(throttled), db: Session = Depends(get_db)):
    exam = _exam(db, exam_id)
    try:
        _, slug, url = mslearn.parse_url(body.url)
    except scraper.ScrapeError as exc:
        raise HTTPException(422, str(exc)) from exc
    if body.chapters or body.questions:
        _need_key(db)
    job = imports.create_job(db, exam, "learn", f"Microsoft Learn · {slug.replace('-', ' ')}")
    imports.submit_learn(job.id, url, body.chapters, body.questions)
    return {"id": job.id}


class PassedIn(BaseModel):
    passed: bool


@router.post("/exams/{exam_id}/passed")
def mark_passed(exam_id: int, body: PassedIn, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    _exam(db, exam_id).passed = body.passed
    db.commit()
    return {"passed": body.passed}


# ---------- exam parts and quick notes ----------


class PartsIn(BaseModel):
    parts: str = Field(max_length=3000)


@router.post("/exams/{exam_id}/parts")
def save_parts(exam_id: int, body: PartsIn, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    _exam(db, exam_id).parts = body.parts.strip()
    db.commit()
    return {"ok": True}


class QuickNoteIn(BaseModel):
    text: str = Field(min_length=1, max_length=5000)
    context: str = Field(default="", max_length=300)


def _quick_json(n: QuickNote) -> dict:
    return {"id": n.id, "text": n.text, "context": n.context, "date": n.created_at.strftime("%Y-%m-%d")}


@router.get("/exams/{exam_id}/quicknotes")
def quick_notes(exam_id: int, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    _exam(db, exam_id)
    rows = db.query(QuickNote).filter(QuickNote.exam_id == exam_id).order_by(QuickNote.id.desc())
    return {"notes": [_quick_json(n) for n in rows]}


@router.post("/exams/{exam_id}/quicknotes")
def add_quick_note(exam_id: int, body: QuickNoteIn, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    _exam(db, exam_id)
    if not body.text.strip():
        raise HTTPException(422, "Write something first.")
    n = QuickNote(exam_id=exam_id, text=body.text.strip(), context=body.context.strip())
    db.add(n)
    db.commit()
    return _quick_json(n)


@router.delete("/quicknotes/{note_id}")
def delete_quick_note(note_id: int, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    n = db.get(QuickNote, note_id)
    if not n:
        raise HTTPException(404, "Note not found")
    db.delete(n)
    db.commit()
    return {"ok": True}


# ---------- library: notes and study material ----------


def _material(db: Session, material_id: int) -> Material:
    m = db.get(Material, material_id)
    if not m:
        raise HTTPException(404, "Material not found")
    return m


@router.post("/materials")
def add_materials(
    files: Annotated[list[UploadFile], File()],
    exam_id: Annotated[int | None, Form()] = None,
    user: User = Depends(throttled),
    db: Session = Depends(get_db),
):
    if exam_id is not None:
        _exam(db, exam_id)
    if len(files) > library.MAX_FILES:
        raise HTTPException(422, f"Upload at most {library.MAX_FILES} files at once.")
    results = []
    for f in files:
        name = (f.filename or "file").rsplit("/", 1)[-1][:300]
        data = f.file.read(library.MAX_BYTES + 1)
        try:
            mime = library.check(name, data)
        except library.LibraryError as exc:
            results.append({"name": name, "id": None, "error": str(exc)})
            continue
        title = name.rsplit(".", 1)[0] or name
        m = Material(exam_id=exam_id, title=title, filename=name, mime=mime, size=len(data), data=data)
        db.add(m)
        db.commit()
        results.append({"name": name, "id": m.id, "error": ""})
    return {"results": results}


@router.get("/materials/{material_id}/file")
def material_file(
    material_id: int, download: bool = False, user: User = Depends(ui_user), db: Session = Depends(get_db)
):
    m = _material(db, material_id)
    # only PDF and pictures may render in the browser; anything else is always a download
    download = download or not library.opens_directly(m.mime)
    return Response(
        m.data,
        media_type=m.mime,
        headers={
            "Content-Disposition": library.disposition(m.filename, download),
            "Cache-Control": "private, no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )


class MaterialIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)


@router.patch("/materials/{material_id}")
def rename_material(material_id: int, body: MaterialIn, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    _material(db, material_id).title = body.title.strip()
    db.commit()
    return {"ok": True}


@router.delete("/materials/{material_id}")
def delete_material(material_id: int, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    db.delete(_material(db, material_id))
    db.commit()
    return {"ok": True}


# ---------- settings: ChatGPT ----------


class OpenAIIn(BaseModel):
    key: str | None = Field(default=None, max_length=300)  # None = keep, "" = remove
    model: str = Field(default="", max_length=80)


@router.post("/settings/openai")
def save_openai(body: OpenAIIn, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    if body.model and not re.fullmatch(r"[\w.\-:/]+", body.model):
        raise HTTPException(422, "Model name contains unsupported characters.")
    if body.key is not None:
        store.set_openai_key(db, body.key.strip())
    store.put(db, "openai_model", body.model.strip())
    return {"configured": store.openai_config(db)["configured"]}


@router.post("/settings/openai/test")
def test_openai(body: OpenAIIn | None = None, user: User = Depends(throttled), db: Session = Depends(get_db)):
    """Test the values in the form (without saving them); empty fields use what is saved."""
    cfg = store.openai_config(db)
    saved = True
    if body and body.model and body.model != cfg["model"]:
        if not re.fullmatch(r"[\w.\-:/]+", body.model):
            raise HTTPException(422, "Model name contains unsupported characters.")
        cfg, saved = {**cfg, "model": body.model}, False
    if body and body.key:
        cfg, saved = {**cfg, "key": body.key.strip()}, False
    try:
        return {"ok": True, "model": gpt.test_connection(cfg), "saved": saved}
    except gpt.GptError as exc:
        raise HTTPException(502, str(exc)) from exc


# ---------- settings: backups ----------


class BackupCfgIn(BaseModel):
    enabled: bool
    keep: int = Field(ge=1, le=60)


@router.post("/settings/backup")
def save_backup_cfg(body: BackupCfgIn, user: User = Depends(ui_user), db: Session = Depends(get_db)):
    store.put(db, "backup_enabled", "1" if body.enabled else "0")
    store.put(db, "backup_keep", str(body.keep))
    backup.prune(body.keep)
    return store.backup_config(db)


@router.get("/backups")
def backups(user: User = Depends(ui_user)):
    return backup.list_backups()


@router.post("/backups")
def make_backup(user: User = Depends(ui_user), db: Session = Depends(get_db)):
    path = backup.create_backup("manual")
    backup.prune(store.backup_config(db)["keep"])
    return {"name": path.name}


@router.get("/backups/export")
def export_backup(user: User = Depends(ui_user)):
    path = backup.create_backup("export")
    return FileResponse(path, media_type="application/zip", filename=path.name)


@router.get("/backups/{name}")
def download_backup(name: str, user: User = Depends(ui_user)):
    try:
        path = backup.safe_path(name)
    except backup.BackupError as exc:
        raise HTTPException(404, str(exc)) from exc
    return FileResponse(path, media_type="application/zip", filename=path.name)


@router.delete("/backups/{name}")
def delete_backup(name: str, user: User = Depends(ui_user)):
    try:
        backup.safe_path(name).unlink()
    except backup.BackupError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True}


@router.post("/backups/import")
def import_backup(file: Annotated[UploadFile, File()], user: User = Depends(ui_user)):
    if (file.size or 0) > 2 * 1024 * 1024 * 1024:
        raise HTTPException(413, "Backup is larger than 2 GB.")
    try:
        backup.restore(file.file)
    except backup.BackupError as exc:
        raise HTTPException(422, str(exc)) from exc
    log.warning("Database restored from an uploaded backup")
    return Response(json.dumps({"ok": True}), media_type="application/json")
