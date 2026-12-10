# API

FlexTrainer has **no public API** and no API tokens by design. The endpoints below are internal, same-origin JSON
endpoints used by the web UI. They require the signed-in browser session cookie and are not a stable interface.

Operational endpoints (no authentication):

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | Liveness: `{"status":"ok","version":"…"}` |
| GET | `/ready` | Readiness: database reachable (503 otherwise) |

Internal UI endpoints (prefix `/ui`, cookie session):

| Area | Endpoints |
| --- | --- |
| Appearance | `POST /ui/appearance` (`theme`, `font`, `size` = 85, 100, 115, 130, 150 or 175) |
| Exams | `POST /ui/exams`, `PATCH|DELETE /ui/exams/{id}`, `POST /ui/exams/{id}/reset` |
| Manage | `POST /ui/exams/{id}/duplicate`, `POST /ui/exams/{id}/questions` (add), `POST /ui/exams/{id}/questions/delete` (`{ids}`), `POST /ui/questions/{id}/reset`, `PATCH /ui/sources/{id}`, `DELETE /ui/sources/{id}?keep_questions=true`, `POST /ui/exams/{id}/paste` |
| Import status | `GET /ui/imports[?exam_id=]`, `GET /ui/imports/active`, `DELETE /ui/imports/finished`. Upload, scrape and paste return immediately with one job per item (`status` queued, running, done or failed) |
| Import | `POST /ui/exams/{id}/upload`, `POST /ui/exams/{id}/scrape`, `DELETE /ui/sources/{id}` | Optional fields: `ai`, `generate` (ChatGPT generates multiple choice from the material).
| Pictures | `GET /ui/images/{id}`, `POST /ui/questions/{id}/images` (file), `DELETE /ui/questions/{id}/images/{image_id}` |
| Microsoft Learn | `POST /ui/exams/{id}/learn` (`{"url", "chapters", "questions"}`; background job, only `learn.microsoft.com/.../training/` modules and paths) |
| From material | `POST /ui/materials/{id}/make` (`{"what": "summary"\|"questions"}`) |
| Exam parts | `POST /ui/exams/{id}/parts` (`{"parts": "one per line"}`) |
| Quick notes | `GET`/`POST /ui/exams/{id}/quicknotes` (`{"text", "context"}`), `DELETE /ui/quicknotes/{id}` |
| Passed | `POST /ui/exams/{id}/passed` (`{"passed": bool}`) |
| Study sessions | `POST /ui/exams/{id}/sessions` also takes `mode` `review`, `exam`, `bookmarked`, `disputed` and `start_id` |
| Bookmark / note | `POST /ui/questions/{id}/mark` (`{"bookmarked": bool, "note": str}`, both optional) |
| Translation | `POST /ui/questions/{id}/translate` (`{"session_id": n}`; explanations are included only once answered) |
| Study notes | `POST /ui/exams/{id}/notes` (background job), `POST /ui/notes/{id}/done`, `POST /ui/notes/{id}/add-questions` |
| Library | `POST /ui/materials` (multipart `files`, optional `exam_id`), `GET /ui/materials/{id}/file` (`?download=true`), `PATCH /ui/materials/{id}` (`{"title": ...}`), `DELETE /ui/materials/{id}`. Only PDF and pictures are served inline |
| Timer | `POST /ui/sessions/{id}/timer` (`{"seconds": n}`; the page saves the stopwatch when paused, every 15 s and when leaving). `timer_seconds` is part of the session state and summary |
| Practice history | `GET /ui/sessions/{id}/history/{n}` (read-only look at the n-th answered question) |
| Disputes | `POST /ui/questions/{id}/accept-ai`, `POST /ui/questions/{id}/resolve` (`{"correct": [idx]}` sets the key, `{}` keeps it; marks the question reviewed; earlier answers are re-graded) |
| Questions | `GET|PATCH|DELETE /ui/questions/{id}`, `POST …/verify`, `POST …/accept-ai`, `POST …/reveal` |
| ChatGPT bulk check | `POST /ui/exams/{id}/verify[?redo=true]`, `GET /ui/exams/{id}/verify/status` |
| Practice | `POST /ui/exams/{id}/sessions`, `GET /ui/sessions/{id}[/question|/summary]`, `POST /ui/sessions/{id}/answer`, `DELETE /ui/sessions/{id}` |
| Settings | `POST /ui/settings/openai[/test]`, `POST /ui/settings/backup` |
| Backups | `GET|POST /ui/backups`, `GET /ui/backups/export`, `GET|DELETE /ui/backups/{name}`, `POST /ui/backups/import` |

Errors are JSON `{"detail": "…"}`. Heavy endpoints (upload, scrape, ChatGPT calls) are rate limited to 40 requests per
minute per client.
