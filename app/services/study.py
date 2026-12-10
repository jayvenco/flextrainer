"""Learning logic: repetition levels, review rounds and exam simulations.

Everything is derived from the stored attempts, so "reset progress" resets it too.
"""

from __future__ import annotations

import datetime as dt
import random

from sqlalchemy.orm import Session

from ..models import Attempt, PracticeSession, Question, now

PASS_MARK = 70  # percent needed to pass a simulation
MASTERED_STREAK = 3  # correct answers in a row
REVIEW_SIZE = 6
# days before a question with n correct answers in a row is due again
INTERVALS = {1: 1, 2: 3, 3: 7, 4: 21}


def history(db: Session, exam_id: int) -> dict[int, dict]:
    """Per question that was answered or skipped: current streak, last result and when."""
    rows = (
        db.query(Attempt.question_id, Attempt.correct, Attempt.created_at)
        .join(PracticeSession, Attempt.session_id == PracticeSession.id)
        .filter(PracticeSession.exam_id == exam_id)
        .order_by(Attempt.id)
    )
    out: dict[int, dict] = {}
    for qid, correct, when in rows:
        h = out.setdefault(qid, {"streak": 0, "last": None, "when": when})
        if correct is None:  # skipped: seen, but says nothing about knowing it
            continue
        h["streak"] = h["streak"] + 1 if correct else 0
        h["last"], h["when"] = bool(correct), when
    return out


def is_due(h: dict, at: dt.datetime | None = None) -> bool:
    if not h["streak"]:
        return False
    return h["when"] + dt.timedelta(days=INTERVALS[min(h["streak"], 4)]) <= (at or now())


def buckets(questions: list[Question], hist: dict[int, dict]) -> dict[str, list[int]]:
    new, wrong, due, rest = [], [], [], []
    for q in questions:
        h = hist.get(q.id)
        if not h or h["last"] is None:
            new.append(q.id)
        elif h["last"] is False:
            wrong.append(q.id)
        elif is_due(h):
            due.append(q.id)
        else:
            rest.append(q.id)
    return {"new": new, "wrong": wrong, "due": due, "rest": rest}


def review_round(questions: list[Question], hist: dict[int, dict], size: int = REVIEW_SIZE) -> list[int]:
    """Half new, half what needs repeating (wrong first, then due); whatever is short is filled from the rest."""
    b = buckets(questions, hist)
    random.shuffle(b["new"])
    random.shuffle(b["wrong"])
    b["due"].sort(key=lambda i: hist[i]["when"])
    b["rest"].sort(key=lambda i: (hist[i]["streak"], hist[i]["when"]))
    repeat = b["wrong"] + b["due"]
    picked = repeat[: max(size // 2, size - len(b["new"]))]
    picked += b["new"][: size - len(picked)]
    for pool in (repeat, b["rest"]):
        picked += [i for i in pool if i not in picked][: size - len(picked)]
    random.shuffle(picked)
    return picked


def simulations(db: Session, exam_id: int, limit: int = 20) -> list[dict]:
    """Completed exam simulations, newest first. Skipped questions count as wrong."""
    sessions = (
        db.query(PracticeSession)
        .filter(PracticeSession.exam_id == exam_id, PracticeSession.mode == "exam")
        .order_by(PracticeSession.id.desc())
        .all()
    )
    live = {i for (i,) in db.query(Question.id).filter(Question.exam_id == exam_id)}
    out = []
    for s in sessions:
        result = {a.question_id: a.correct for a in s.attempts}
        order = [i for i in s.order if i in live]
        if not order or any(i not in result for i in order):
            continue  # abandoned or still running
        score = round(100 * sum(1 for i in order if result[i]) / len(order))
        out.append(
            {
                "id": s.id,
                "date": s.created_at.strftime("%Y-%m-%d"),
                "questions": len(order),
                "score": score,
                "passed": score >= PASS_MARK,
                "seconds": s.timer_seconds,
            }
        )
    return out[:limit]
