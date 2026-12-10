from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from .. import logging_setup
from ..config import settings
from ..database import get_db
from ..deps import client_ip, page_user, session_user
from ..models import Exam, Material, PracticeSession, QuickNote, StudyNote, User
from ..security import hash_password, login_limiter, make_session, verify_password
from ..services import backup, exams, imports, library, store, study, updates
from ..templating import render

router = APIRouter(include_in_schema=False)
B = settings.base_path


def _secure(request: Request) -> bool:
    return settings.cookie_secure or request.headers.get("x-forwarded-proto", request.url.scheme) == "https"


def _login_redirect(request: Request, user: User, to: str) -> RedirectResponse:
    resp = RedirectResponse(B + to, status_code=303)
    resp.set_cookie(
        settings.session_cookie_name,
        make_session(user.id),
        httponly=True,
        samesite="lax",
        secure=_secure(request),
        max_age=settings.session_max_age_seconds,
        path=B or "/",
    )
    return resp


# ---------- auth ----------


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, db: Session = Depends(get_db)):
    if session_user(request, db):
        return RedirectResponse(B + "/", status_code=303)
    return render(request, "login.html", {"error": None, "user": None})


@router.post("/login", response_class=HTMLResponse)
def login(request: Request, username: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    key = client_ip(request)
    if login_limiter.blocked(key):
        return render(
            request, "login.html", {"error": "Too many attempts. Try again in a few minutes.", "user": None}, status=429
        )
    user = db.query(User).filter(User.username == username.strip()).first()
    if not user or not verify_password(password, user.password_hash):
        login_limiter.hit(key)
        return render(request, "login.html", {"error": "Wrong username or password.", "user": None}, status=401)
    login_limiter.reset(key)
    return _login_redirect(request, user, "/account/password" if user.must_change_password else "/")


@router.post("/logout")
def logout():
    resp = RedirectResponse(B + "/login", status_code=303)
    resp.delete_cookie(settings.session_cookie_name, path=B or "/")
    return resp


@router.get("/account/password", response_class=HTMLResponse)
def password_page(request: Request, db: Session = Depends(get_db)):
    user = session_user(request, db)
    if not user:
        return RedirectResponse(B + "/login", status_code=303)
    return render(request, "password.html", {"user": user, "error": None, "forced": user.must_change_password})


@router.post("/account/password", response_class=HTMLResponse)
def password_change(
    request: Request,
    current: str = Form(...),
    new: str = Form(...),
    confirm: str = Form(...),
    db: Session = Depends(get_db),
):
    user = session_user(request, db)
    if not user:
        return RedirectResponse(B + "/login", status_code=303)
    error = None
    if not verify_password(current, user.password_hash):
        error = "Current password is wrong."
    elif len(new) < 8:
        error = "The new password must be at least 8 characters."
    elif new != confirm:
        error = "The two new passwords do not match."
    elif new == "admin":
        error = "Choose a password other than the default."
    if error:
        return render(
            request, "password.html", {"user": user, "error": error, "forced": user.must_change_password}, status=400
        )
    user.password_hash = hash_password(new)
    user.must_change_password = False
    db.commit()
    return _login_redirect(request, user, "/")


# ---------- app pages ----------


@router.get("/", response_class=HTMLResponse)
def home(request: Request, user: User = Depends(page_user), db: Session = Depends(get_db)):
    cards = [exams.exam_stats(db, e) for e in db.query(Exam).order_by(Exam.created_at.desc())]
    return render(
        request,
        "home.html",
        {"user": user, "active": "home", "cards": cards, "gpt": store.openai_config(db)["configured"]},
    )


@router.get("/exams/{exam_id}", response_class=HTMLResponse)
def exam_page(exam_id: int, request: Request, user: User = Depends(page_user), db: Session = Depends(get_db)):
    exam = db.get(Exam, exam_id)
    if not exam:
        raise HTTPException(404, "Exam not found")
    return render(
        request,
        "exam.html",
        {
            "user": user,
            "active": "home",
            "exam": exam,
            "stats": exams.exam_stats(db, exam),
            "questions": [exams.question_json(q) for q in exam.questions],
            "sources": exam.sources,
            "materials": _materials(db, exam.id),
            **_study_context(db, exam),
            "gpt": store.openai_config(db)["configured"],
            "job": exams.verify_status(exam.id),
        },
    )


def _study_context(db: Session, exam: Exam) -> dict:
    hist = study.history(db, exam.id)
    grid = [
        {
            "id": q.id,
            "bookmarked": q.bookmarked,
            "state": {True: "ok", False: "bad"}.get((hist.get(q.id) or {}).get("last"), "new"),
        }
        for q in exam.questions
    ]
    return {
        "grid": grid,
        "due": {k: len(v) for k, v in study.buckets(list(exam.questions), hist).items()},
        "review_size": study.REVIEW_SIZE,
        "pass_mark": study.PASS_MARK,
        "mastered_streak": study.MASTERED_STREAK,
        "groups": _chapters(db, exam),
        "counts": {
            "all": len(exam.questions),
            "unseen": sum(1 for q in exam.questions if q.id not in hist),
            "wrong": sum(1 for q in exam.questions if (hist.get(q.id) or {}).get("last") is False),
            "disputed": sum(1 for q in exam.questions if q.verify_status == "disputed"),
            "bookmarked": sum(1 for q in exam.questions if q.bookmarked),
        },
    }


def _exam_or_404(db: Session, exam_id: int) -> Exam:
    exam = db.get(Exam, exam_id)
    if not exam:
        raise HTTPException(404, "Exam not found")
    return exam


@router.get("/exams/{exam_id}/cheatsheet", response_class=HTMLResponse)
def cheatsheet_page(exam_id: int, request: Request, user: User = Depends(page_user), db: Session = Depends(get_db)):
    exam = _exam_or_404(db, exam_id)
    marked = [q for q in exam.questions if q.bookmarked]
    quick = db.query(QuickNote).filter(QuickNote.exam_id == exam.id).order_by(QuickNote.id).all()
    ctx = {"user": user, "active": "home", "exam": exam, "questions": marked, "quick": quick}
    return render(request, "cheatsheet.html", ctx)


@router.get("/exams/{exam_id}/notes")
def notes_page(exam_id: int, user: User = Depends(page_user), db: Session = Depends(get_db)):
    _exam_or_404(db, exam_id)
    return RedirectResponse(f"{settings.base_path}/exams/{exam_id}/read", status_code=303)


def _chapters(db: Session, exam: Exam) -> list[dict]:
    """Study chapters grouped by exam part, in the order of the owner's list of parts."""
    wanted = imports.exam_parts(exam)
    groups: dict[str, list[StudyNote]] = {name: [] for name in wanted}
    for n in db.query(StudyNote).filter(StudyNote.exam_id == exam.id).order_by(StudyNote.position):
        groups.setdefault(n.body.get("part") or "General", []).append(n)
    return [{"part": name, "notes": notes} for name, notes in groups.items() if notes]


@router.get("/exams/{exam_id}/read", response_class=HTMLResponse)
def read_page(exam_id: int, request: Request, user: User = Depends(page_user), db: Session = Depends(get_db)):
    exam = _exam_or_404(db, exam_id)
    ctx = {"user": user, "active": "home", "exam": exam, "groups": _chapters(db, exam)}
    return render(request, "reader.html", ctx)


@router.get("/practice/{session_id}", response_class=HTMLResponse)
def practice_page(session_id: int, request: Request, user: User = Depends(page_user), db: Session = Depends(get_db)):
    s = db.get(PracticeSession, session_id)
    if not s:
        raise HTTPException(404, "Practice session not found")
    return render(
        request,
        "practice.html",
        {
            "user": user,
            "active": "home",
            "session": s,
            "exam": s.exam,
            "gpt": store.openai_config(db)["configured"],
        },
    )


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, user: User = Depends(page_user), db: Session = Depends(get_db)):
    cfg = store.openai_config(db)
    stored = bool(store.get(db, "openai_key"))
    return render(
        request,
        "settings.html",
        {
            "user": user,
            "active": "settings",
            "backups": backup.list_backups(),
            "bcfg": store.backup_config(db),
            "gpt": {
                "configured": cfg["configured"],
                "model": cfg["model"],
                "from_env": cfg["configured"] and not stored,
                "base_url": cfg["base_url"],
            },
        },
    )


def _materials(db: Session, exam_id: int | None = None) -> list[dict]:
    q = db.query(Material, Exam.title).outerjoin(Exam, Exam.id == Material.exam_id)
    if exam_id is not None:
        q = q.filter(Material.exam_id == exam_id)
    return [
        {
            "id": m.id,
            "title": m.title,
            "mime": m.mime,
            "direct": library.opens_directly(m.mime),
            "size": library.human_size(m.size),
            "added": m.added_at.strftime("%Y-%m-%d"),
            "exam_title": title,
            "can_make": m.exam_id is not None and not m.mime.startswith("image/"),
        }
        for m, title in q.order_by(Material.id.desc())
    ]


@router.get("/library", response_class=HTMLResponse)
def library_page(request: Request, user: User = Depends(page_user), db: Session = Depends(get_db)):
    all_exams = db.query(Exam).order_by(Exam.title).all()
    return render(
        request,
        "library.html",
        {"user": user, "active": "library", "materials": _materials(db), "all_exams": all_exams},
    )


@router.get("/library/{material_id}", response_class=HTMLResponse)
def material_page(material_id: int, request: Request, user: User = Depends(page_user), db: Session = Depends(get_db)):
    m = db.get(Material, material_id)
    if not m:
        raise HTTPException(404, "Material not found")
    if library.opens_directly(m.mime):
        return RedirectResponse(f"{settings.base_path}/ui/materials/{m.id}/file", status_code=303)
    preview = library.text_preview(m.filename, m.data)
    html = library.markdown_html(preview) if m.mime == "text/markdown" else None
    ctx = {"user": user, "active": "library", "material": m, "preview": preview, "html": html}
    return render(request, "material.html", ctx)


@router.get("/imports", response_class=HTMLResponse)
def imports_page(request: Request, user: User = Depends(page_user)):
    return render(request, "imports.html", {"user": user, "active": "imports"})


@router.get("/logs", response_class=HTMLResponse)
def logs_page(request: Request, level: str = "", user: User = Depends(page_user)):
    lines = logging_setup.tail(600)
    if level.upper() in {"WARNING", "ERROR"}:
        wanted = {"ERROR"} if level.upper() == "ERROR" else {"WARNING", "ERROR"}
        lines = [ln for ln in lines if any(f"level={lv} " in ln for lv in wanted)]
    return render(request, "logs.html", {"user": user, "active": "logs", "lines": lines[-400:], "level": level.upper()})


@router.get("/about", response_class=HTMLResponse)
def about_page(request: Request, user: User = Depends(page_user)):
    from ..config import BASE_DIR

    try:
        changelog = (BASE_DIR / "CHANGELOG.md").read_text(encoding="utf-8")
    except OSError:
        changelog = ""
    return render(
        request, "about.html", {"user": user, "active": "about", "changelog": changelog, "upd": updates.update_info()}
    )


# ---------- PWA ----------


@router.get("/manifest.webmanifest")
def manifest():
    data = {
        "name": settings.app_name,
        "short_name": settings.app_name,
        "start_url": B + "/",
        "scope": B + "/",
        "display": "standalone",
        "background_color": "#0f1420",
        "theme_color": "#2563eb",
        "description": "Practice exams from your own question material.",
        "icons": [
            {"src": B + "/static/images/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": B + "/static/images/icon-512.png", "sizes": "512x512", "type": "image/png"},
        ],
    }
    return Response(json.dumps(data), media_type="application/manifest+json")


@router.get("/sw.js")
def service_worker():
    js = (
        "const C='ft-static-" + settings.version + "';\n"
        "self.addEventListener('install',e=>{self.skipWaiting();});\n"
        "self.addEventListener('activate',e=>{e.waitUntil(caches.keys().then(k=>Promise.all(k.filter(x=>x!==C)"
        ".map(x=>caches.delete(x)))).then(()=>self.clients.claim()));});\n"
        "self.addEventListener('fetch',e=>{const u=new URL(e.request.url);\n"
        " if(e.request.method!=='GET'||u.origin!==location.origin||!u.pathname.startsWith('"
        + B
        + "/static/'))return;\n"
        " e.respondWith(caches.open(C).then(c=>c.match(e.request).then(h=>h||fetch(e.request).then(r=>"
        "{if(r.ok)c.put(e.request,r.clone());return r;}))));});\n"
    )
    return Response(
        js, media_type="text/javascript", headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": B + "/"}
    )
