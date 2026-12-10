"""Imports run in the background, one at a time, so the owner can follow them (and close the page)."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..database import SessionLocal
from ..models import Exam, ImportJob, Material, Source, StudyNote, now
from . import exams, extract, gpt, images, mslearn, parser, scraper, store

log = logging.getLogger("flextrainer.imports")

ACTIVE = ("queued", "running")
KEEP_JOBS = 100
MAX_REMOTE_IMAGES = 40
Progress = Callable[..., None]

# One worker: imports are processed in order, which keeps memory use and API calls low.
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="import")
RUN_INLINE = False  # tests run jobs immediately


def create_job(db: Session, exam: Exam, kind: str, name: str) -> ImportJob:
    job = ImportJob(exam_id=exam.id, kind=kind, name=name[:300], status="queued", stage="Waiting")
    db.add(job)
    db.commit()
    old = db.query(ImportJob.id).filter(ImportJob.status.not_in(ACTIVE)).order_by(ImportJob.id.desc())
    stale = [i for (i,) in old.offset(KEEP_JOBS)]
    if stale:
        db.query(ImportJob).filter(ImportJob.id.in_(stale)).delete()
        db.commit()
    return job


def submit(job_id: int, load: Callable[[Progress], tuple[extract.Doc, str, str]], use_ai: bool, generate: bool) -> None:
    """load() returns (document, source name, source URL); it runs inside the worker."""
    if RUN_INLINE:
        _run(job_id, load, use_ai, generate)
    else:
        _executor.submit(_run, job_id, load, use_ai, generate)


def _submit_task(job_id: int, work: Callable[[Session, Exam, Progress], tuple[int, str]]) -> None:
    """Run a ChatGPT or download task as a job. work() returns (number of results, message when there are none)."""
    if RUN_INLINE:
        _run_task(job_id, work)
    else:
        _executor.submit(_run_task, job_id, work)


def _run_task(job_id: int, work) -> None:
    def progress(stage: str, step: int = 0, steps: int = 0) -> None:
        _update(job_id, stage=stage, step=step, steps=steps)

    _update(job_id, status="running", started_at=now(), stage="Starting")
    try:
        with SessionLocal() as db:
            job = db.get(ImportJob, job_id)
            exam = db.get(Exam, job.exam_id) if job else None
            if not exam:
                return
            count, message = work(db, exam, progress)
        _update(
            job_id,
            status="done" if count else "failed",
            stage="Finished" if count else "Nothing created",
            step=0,
            steps=0,
            found=count,
            added=count,
            message="" if count else message,
            finished_at=now(),
        )
    except (gpt.GptError, extract.ExtractError, scraper.ScrapeError, exams.ExamError) as exc:
        _update(job_id, status="failed", stage="Failed", message=str(exc), finished_at=now())
    except Exception:  # noqa: BLE001
        log.exception("Job %s failed", job_id)
        _update(job_id, status="failed", stage="Failed", message="Unexpected error, see the logs.", finished_at=now())


def _chunk_progress(progress: Progress, stage: str):
    return lambda n, total: progress(stage, n, total)


def _material_text(material: Material) -> str:
    return extract.extract_text(material.filename, material.data)


def _notes_source(db: Session, exam: Exam, progress: Progress) -> str:
    """The exam's study material; without material, the questions and their explanations."""
    texts = []
    for m in db.query(Material).filter(Material.exam_id == exam.id).order_by(Material.id):
        if m.mime.startswith("image/") or m.title.startswith("Summary: "):
            continue
        progress(f"Reading {m.title}"[:80])
        try:
            texts.append(_material_text(m))
        except extract.ExtractError as exc:
            log.warning("Material %s could not be read: %s", m.id, exc)
    if any(t.strip() for t in texts):
        return "\n\n".join(texts)
    return "\n\n".join(
        "\n".join([q.text, *(f"- {o}" for o in q.options), q.explanation or q.verify_note]) for q in exam.questions
    )


def exam_parts(exam: Exam) -> list[str]:
    return [line.strip(" -•\t") for line in (exam.parts or "").split("\n") if line.strip(" -•\t")][:20]


def _add_chapters(db: Session, exam: Exam, text: str, source: str | None, progress: Progress) -> int:
    """Write study chapters. With a source only the chapters from that source are replaced, else all of them."""
    notes = gpt.write_notes(
        store.openai_config(db),
        text,
        parts=exam_parts(exam),
        on_chunk=_chunk_progress(progress, "ChatGPT is writing study chapters"),
    )
    if not notes:  # only replace the old chapters when there is something new
        return 0
    for old in db.query(StudyNote).filter(StudyNote.exam_id == exam.id):
        if source is None or old.body.get("source") == source:
            db.delete(old)
    db.flush()
    start = db.query(func.coalesce(func.max(StudyNote.position), 0)).filter(StudyNote.exam_id == exam.id).scalar()
    for pos, note in enumerate(notes, start + 1):
        note["source"] = source or ""
        db.add(StudyNote(exam_id=exam.id, position=pos, title=note["title"], body_json=json.dumps(note)))
    db.commit()
    return len(notes)


def _write_notes(db: Session, exam: Exam, progress: Progress) -> tuple[int, str]:
    count = _add_chapters(db, exam, _notes_source(db, exam, progress), None, progress)
    return count, "ChatGPT returned no study notes."


def _summarise(db: Session, exam: Exam, material_id: int, progress: Progress) -> tuple[int, str]:
    m = db.get(Material, material_id)
    if not m:
        return 0, "The material was deleted."
    text = gpt.summarise(
        store.openai_config(db),
        _material_text(m),
        on_chunk=_chunk_progress(progress, "ChatGPT is writing the summary"),
    )
    if not text:
        return 0, "ChatGPT returned no summary."
    title = f"Summary: {m.title}"[:300]
    db.query(Material).filter(Material.exam_id == exam.id, Material.title == title).delete()
    data = text.encode()
    db.add(
        Material(
            exam_id=exam.id,
            title=title,
            filename=f"{title[:200]}.md".replace("/", "-"),
            mime="text/markdown",
            size=len(data),
            data=data,
        )
    )
    db.commit()
    return 1, ""


def _make_questions(db: Session, exam: Exam, material_id: int, progress: Progress) -> tuple[int, str]:
    m = db.get(Material, material_id)
    if not m:
        return 0, "The material was deleted."
    parsed = gpt.generate_questions(
        store.openai_config(db),
        _material_text(m),
        on_chunk=_chunk_progress(progress, "ChatGPT is writing practice questions"),
    )
    for item in parsed:
        item["images"] = []
    if not parsed:
        return 0, "ChatGPT returned no questions."
    source = Source(exam_id=exam.id, kind="file", name=m.title[:300])
    db.add(source)
    db.commit()
    added, _ = exams.add_questions(db, exam, parsed, source)
    if not added:
        db.delete(source)
        db.commit()
    return added, "All generated questions were already in the exam."


def submit_notes(job_id: int) -> None:
    _submit_task(job_id, _write_notes)


def submit_summary(job_id: int, material_id: int) -> None:
    _submit_task(job_id, lambda db, exam, progress: _summarise(db, exam, material_id, progress))


def submit_questions(job_id: int, material_id: int) -> None:
    _submit_task(job_id, lambda db, exam, progress: _make_questions(db, exam, material_id, progress))


def submit_learn(job_id: int, url: str, chapters: bool, questions: bool) -> None:
    """Save Microsoft Learn modules as library material, optionally followed by study chapters and questions."""

    def work(db: Session, exam: Exam, progress: Progress) -> tuple[int, str]:
        made = []
        for slug, title, text in mslearn.fetch(url, progress):
            data = text.encode()
            db.query(Material).filter(Material.exam_id == exam.id, Material.filename == f"{slug}.md").delete()
            m = Material(
                exam_id=exam.id, title=title, filename=f"{slug}.md", mime="text/markdown", size=len(data), data=data
            )
            db.add(m)
            db.commit()
            made.append((m.id, slug, text))
        for material_id, slug, text in made:
            if chapters:
                _add_chapters(db, exam, text, slug, progress)
            if questions:
                _make_questions(db, exam, material_id, progress)
        return len(made), "Nothing was downloaded."

    _submit_task(job_id, work)


def job_json(job: ImportJob, exam_title: str = "") -> dict:
    end = job.finished_at or now()
    return {
        "id": job.id,
        "exam_id": job.exam_id,
        "exam_title": exam_title,
        "kind": job.kind,
        "name": job.name,
        "status": job.status,
        "stage": job.stage,
        "step": job.step,
        "steps": job.steps,
        "found": job.found,
        "added": job.added,
        "duplicates": job.duplicates,
        "images": job.images,
        "error": job.message,
        "seconds": int((end - job.started_at).total_seconds()) if job.started_at else 0,
        "created_at": job.created_at.isoformat(),
    }


def list_jobs(db: Session, exam_id: int | None = None, limit: int = 50) -> list[dict]:
    q = db.query(ImportJob, Exam.title).join(Exam, Exam.id == ImportJob.exam_id)
    if exam_id is not None:
        q = q.filter(ImportJob.exam_id == exam_id)
    return [job_json(j, title) for j, title in q.order_by(ImportJob.id.desc()).limit(limit)]


def active_count(db: Session) -> int:
    return db.query(ImportJob).filter(ImportJob.status.in_(ACTIVE)).count()


def fail_interrupted() -> None:
    """Called at startup: jobs that were queued or running when the app stopped will never finish."""
    with SessionLocal() as db:
        n = (
            db.query(ImportJob)
            .filter(ImportJob.status.in_(ACTIVE))
            .update(
                {
                    ImportJob.status: "failed",
                    ImportJob.stage: "Interrupted",
                    ImportJob.message: "Interrupted by a restart. Import it again.",
                    ImportJob.finished_at: now(),
                },
                synchronize_session=False,
            )
        )
        db.commit()
    if n:
        log.warning("%d import(s) were interrupted by a restart", n)


def _update(job_id: int, **values) -> None:
    with SessionLocal() as db:
        job = db.get(ImportJob, job_id)
        if job:
            for key, value in values.items():
                setattr(job, key, value)
            db.commit()


def _run(job_id: int, load, use_ai: bool, generate: bool) -> None:
    def progress(stage: str, step: int = 0, steps: int = 0) -> None:
        _update(job_id, stage=stage, step=step, steps=steps)

    _update(job_id, status="running", started_at=now(), stage="Starting")
    try:
        with SessionLocal() as db:
            job = db.get(ImportJob, job_id)
            exam = db.get(Exam, job.exam_id) if job else None
            if not exam:
                return  # the exam was deleted while the job was waiting
            doc, name, url = load(progress)
            kind = "url" if job.kind == "url" else "file"
            result = ingest(db, exam, doc, name, kind, url, use_ai, generate, progress)
        status = "done" if result["found"] else "failed"
        _update(
            job_id,
            status=status,
            stage="Finished" if status == "done" else "Nothing imported",
            step=0,
            steps=0,
            name=name[:300],
            found=result["found"],
            added=result["added"],
            duplicates=result["duplicates"],
            images=result["images"],
            message=result["error"],
            finished_at=now(),
        )
    except (extract.ExtractError, scraper.ScrapeError, exams.ExamError) as exc:
        _update(job_id, status="failed", stage="Failed", message=str(exc), finished_at=now())
    except Exception:  # noqa: BLE001 - a job must never stay "running"
        log.exception("Import job %s crashed", job_id)
        _update(
            job_id,
            status="failed",
            stage="Failed",
            message="Unexpected error, see the Logs page.",
            finished_at=now(),
        )


def _resolve_images(db: Session, exam: Exam, items: list[dict], sources: dict, progress: Progress) -> int:
    """Turn the picture keys of parsed questions into stored picture ids. Returns the number of pictures kept."""
    used = sorted({k for it in items for k in it.get("images", [])})
    if not used:
        return 0
    prepared: dict[str, tuple[bytes, str, int, int]] = {}
    fetched = 0
    for n, key in enumerate(used, 1):
        progress("Processing pictures", n, len(used))
        src = sources.get(key)
        if isinstance(src, str):  # remote picture: fetch it (public hosts only)
            if fetched >= MAX_REMOTE_IMAGES:
                continue
            fetched += 1
            src = scraper.fetch_image(src)
        norm = images.normalise(src) if src else None
        if norm:
            prepared[key] = norm
    # a picture that sits on many questions is a logo or page decoration, not part of a question
    users: dict[str, int] = {}
    for it in items:
        for sha in {hashlib.sha1(prepared[k][0]).hexdigest() for k in it.get("images", []) if k in prepared}:
            users[sha] = users.get(sha, 0) + 1
    decor = {sha for sha, n in users.items() if n >= 4 and len(items) >= 6 and n > len(items) // 2}
    ids: dict[str, int] = {}
    for it in items:
        out: list[int] = []
        for k in it.get("images", []):
            if k not in prepared or hashlib.sha1(prepared[k][0]).hexdigest() in decor:
                continue
            if k not in ids:
                ids[k] = images.save(db, exam.id, prepared[k]).id
            if ids[k] not in out:
                out.append(ids[k])
        it["images"] = out[: images.MAX_PER_QUESTION]
    return len(set(ids.values()))


def ingest(
    db: Session,
    exam: Exam,
    doc: extract.Doc,
    name: str,
    kind: str,
    url: str,
    use_ai: bool,
    generate: bool,
    progress: Progress,
) -> dict:
    text = doc.text
    progress("Finding questions")
    parsed = parser.parse_questions(text)
    note = ""
    cfg = store.openai_config(db)
    has_mc = any(p["qtype"] == "mc" and len(p["options"]) >= 2 for p in parsed)
    if cfg["configured"] and (generate or use_ai or not has_mc):

        def on_chunk(n: int, total: int) -> None:
            progress("ChatGPT is reading the material", n, total)

        try:
            if generate or not has_mc:
                # Build multiple choice from examples/material; keep questions the parser already read as MC.
                ai = gpt.generate_questions(cfg, text, on_chunk=on_chunk)
                if ai:
                    parsed = [p for p in parsed if p["qtype"] == "mc" and len(p["options"]) >= 2]
                    if not generate and not has_mc:
                        note = "No multiple choice found; ChatGPT generated it from the examples."
            else:
                ai = gpt.extract_questions(cfg, text, on_chunk=on_chunk)
            seen = {parser.fingerprint(p["text"], p["options"]) for p in parsed}
            parsed += [a for a in ai if parser.fingerprint(a["text"], a["options"]) not in seen]
        except gpt.GptError as exc:
            note = f"AI-assisted import failed: {exc}"
    elif not has_mc and not parsed:
        note = "No questions recognised. Add a ChatGPT key in Settings to enable AI-assisted import."
    if not parsed:
        return {"found": 0, "added": 0, "duplicates": 0, "images": 0, "error": note or "No questions found."}
    n_images = _resolve_images(db, exam, parsed, doc.images, progress)
    db.commit()  # release the write lock: progress() writes through its own session
    progress("Saving questions")
    src = Source(exam_id=exam.id, kind=kind, name=name[:300], url=url[:2000])
    db.add(src)
    db.flush()
    added, dupes = exams.add_questions(db, exam, parsed, src)
    if added == 0:
        db.delete(src)
    db.commit()
    images.prune(db, exam.id)
    log.info("Imported %s: %d found, %d added, %d duplicates, %d pictures", name, len(parsed), added, dupes, n_images)
    return {"found": len(parsed), "added": added, "duplicates": dupes, "images": n_images, "error": note}
