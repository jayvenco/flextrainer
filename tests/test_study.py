import datetime as dt
import types

from app.services import gpt, study

MD = "".join(f"{n}. Question number {n}?\nA. yes {n}\nB. no {n}\nAnswer: A\n\n" for n in range(1, 11))


def _exam(c, title="Study"):
    exam = c.post("/ui/exams", json={"title": title}).json()["id"]
    c.post(f"/ui/exams/{exam}/paste", json={"text": MD})
    return exam


def _start(c, exam, **body):
    return c.post(f"/ui/exams/{exam}/sessions", json={"mode": "all", "count": None, "shuffle": False, **body})


def _play(c, sid, wrong=0, skip=0):
    n = 0
    while True:
        q = c.get(f"/ui/sessions/{sid}/question").json()
        if q["done"]:
            return
        body = {"question_id": q["question"]["id"], "chosen": [1 if n < wrong else 0]}
        if wrong <= n < wrong + skip:
            body = {"question_id": q["question"]["id"], "skip": True}
        assert c.post(f"/ui/sessions/{sid}/answer", json=body).status_code == 200
        n += 1


def test_review_round_prefers_new_and_wrong():
    qs = [types.SimpleNamespace(id=i) for i in range(1, 21)]
    old = dt.datetime(2000, 1, 1)
    hist = {i: {"streak": 0, "last": False, "when": old} for i in range(1, 6)}
    hist.update({i: {"streak": 5, "last": True, "when": study.now()} for i in range(6, 11)})
    picked = study.review_round(qs, hist)
    assert len(picked) == len(set(picked)) == 6
    assert len([i for i in picked if i <= 5]) == 3 and len([i for i in picked if i > 10]) == 3
    # nothing new or wrong left: fill with what is known, never come up short
    known = {i: {"streak": 1, "last": True, "when": study.now()} for i in range(1, 21)}
    assert len(set(study.review_round(qs, known))) == 6


def test_simulation_score_mastery_and_filters(auth):
    c = auth
    exam = _exam(c)
    sid = _start(c, exam, mode="exam").json()["id"]
    _play(c, sid, wrong=2, skip=2)
    s = c.get(f"/ui/sessions/{sid}/summary").json()
    assert (s["mode"], s["score"], s["pass_mark"]) == ("exam", 60, 70)
    page = c.get(f"/exams/{exam}").text
    assert "60% failed" in page and "<dt>best simulation</dt><dd>60%</dd>" in c.get("/").text
    # an abandoned simulation does not count
    _start(c, exam, mode="exam")
    _start(c, exam)
    assert c.get(f"/exams/{exam}").text.count("% failed") == 1

    for _ in range(3):
        _play(c, _start(c, exam).json()["id"])
    assert 'aria-label="10 of 10 questions mastered"' in c.get("/").text
    assert c.post(f"/ui/exams/{exam}/passed", json={"passed": True}).json() == {"passed": True}
    assert "Passed! 🎓" in c.get("/").text

    assert _start(c, exam, mode="bookmarked").status_code == 409
    q = c.get(f"/ui/sessions/{_start(c, exam).json()['id']}/question").json()["question"]
    mark = c.post(f"/ui/questions/{q['id']}/mark", json={"bookmarked": True, "note": "remember <b>this</b>"})
    assert mark.json()["bookmarked"] is True
    sheet = c.get(f"/exams/{exam}/cheatsheet").text
    assert "remember &lt;b&gt;this" in sheet and "Question number 1?" in sheet
    only = _start(c, exam, mode="bookmarked").json()["id"]
    assert c.get(f"/ui/sessions/{only}").json()["total"] == 1

    jump = _start(c, exam, start_id=q["id"] + 7).json()["id"]
    assert c.get(f"/ui/sessions/{jump}").json()["total"] == 3
    review = _start(c, exam, mode="review").json()["id"]
    assert c.get(f"/ui/sessions/{review}").json()["total"] == 6


def test_chatgpt_extras(auth, monkeypatch):
    c = auth
    exam = _exam(c, "Extras")
    assert c.post(f"/ui/exams/{exam}/notes").status_code == 409  # no API key yet
    calls = []

    def fake(cfg, system, user, timeout=90):
        calls.append(system)
        if system == gpt.NOTES_SYSTEM:
            note = {
                "title": "Basics <script>",
                "rule": "Read the question",
                "theory": ["Theory text"],
                "table": {"headers": ["a", "b"], "rows": [["1", "2"]]},
                "pitfalls": "not a list",
                "questions": [{"text": "Note question?", "options": ["x", "y"], "correct": ["B"]}],
            }
            return {"notes": [note, "junk"]}
        if system == gpt.TRANSLATE_SYSTEM:
            import json

            return {
                k: [f"NL {x}" for x in v] if isinstance(v, list) else f"NL {v}" for k, v in json.loads(user).items()
            }
        return {"correct": ["A"], "explanation": "Because.", "why_wrong": {"B": "Not it.", "A": "no"}, "signal": "yes"}

    monkeypatch.setattr(gpt, "_chat", fake)
    c.post("/ui/settings/openai", json={"key": "sk-test-1234567890", "model": "gpt-4o-mini"})

    sid = _start(c, exam).json()["id"]
    q = c.get(f"/ui/sessions/{sid}/question").json()["question"]
    why = c.post(f"/ui/questions/{q['id']}/verify").json()["why"]
    assert why == {"wrong": {"B": "Not it."}, "signal": "yes"}

    before = c.post(f"/ui/questions/{q['id']}/translate", json={"session_id": sid}).json()
    assert before["text"].startswith("NL ") and "note" not in before and "wrong" not in before  # not answered yet
    c.post(f"/ui/sessions/{sid}/answer", json={"question_id": q["id"], "chosen": [0]})
    after = c.post(f"/ui/questions/{q['id']}/translate", json={"session_id": sid}).json()
    assert after["note"] == "NL Because." and after["wrong"] == {"B": "NL Not it."}
    n = len(calls)
    c.post(f"/ui/questions/{q['id']}/translate", json={"session_id": sid})
    assert len(calls) == n  # cached

    assert c.post(f"/ui/exams/{exam}/notes").status_code == 200
    page = c.get(f"/exams/{exam}/notes").text
    assert "Basics &lt;script&gt;" in page and "Theory text" in page and "Note question?" in page
    import re

    note_id = re.search(r'data-done="(\d+)"', page).group(1)
    assert c.post(f"/ui/notes/{note_id}/done", json={"done": True}).json()["done"] is True
    assert c.post(f"/ui/notes/{note_id}/add-questions").json() == {"added": 1, "duplicates": 0}
    assert any(j["kind"] == "notes" and j["status"] == "done" for j in c.get("/ui/imports").json()["jobs"])


def test_model_without_temperature_support(monkeypatch):
    import httpx

    sent = []

    def fake_post(url, json, timeout, headers):
        sent.append(dict(json))
        if "temperature" in json:
            error = {"error": {"param": "temperature", "message": "Unsupported value"}}
            return httpx.Response(400, json=error)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr(gpt, "_NO_TEMPERATURE", set())
    cfg = {"key": "sk-test", "model": "gpt-5.5", "base_url": "http://api.test/v1"}
    assert gpt.test_connection(cfg) == "gpt-5.5"
    assert gpt.test_connection(cfg) == "gpt-5.5"
    assert ["temperature" in b for b in sent] == [True, False, False]  # remembered after the first refusal


def test_learn_import_summary_and_questions(auth, monkeypatch):
    import re

    from app.services import library, mslearn, scraper

    c = auth
    base = "https://learn.microsoft.com/en-us/training"
    pages = {
        f"{base}/paths/demo-path/": '<a href="../../modules/demo-module/">m</a><a href="../../modules/demo-module/">m</a>',
        f"{base}/modules/demo-module/": "<title>Demo module - Training | Microsoft Learn</title>"
        '<ul id="unit-list"><a href="1-intro">i</a><a href="2-knowledge-check">k</a></ul>',
        f"{base}/modules/demo-module/1-intro": "---\ntitle: x\n---\n# Intro\n\nCompleted\n\n- 3 minutes\n\n"
        "![pic](a.png)\n:::zone x\nA **token** is a [unit](u) of text. <script>alert(1)</script>\n",
    }
    fetched = []

    def fake_get(url, accept, max_bytes):
        fetched.append(url)
        return pages[url].encode(), "text/html", url, "utf-8"

    def fake_chat(cfg, system, user, timeout=90):
        if system == gpt.NOTES_SYSTEM:
            assert user.startswith("Exam parts:\n- Concepts (40%)\n- Building (60%)")
            return {
                "notes": [{"part": "Building (60%)", "title": "Agents"}, {"part": "Concepts (40%)", "title": "Tokens"}]
            }
        if system == gpt.SUMMARY_SYSTEM:
            assert "A **token** is a unit of text." in user and "Completed" not in user
            return {"summary": "## Tokens\n- **Token**: a unit <b>of</b> text"}
        return {"questions": [{"text": "What is a token?", "options": ["a unit", "a model"], "correct": ["A"]}]}

    monkeypatch.setattr(scraper, "_get", fake_get)
    monkeypatch.setattr(gpt, "_chat", fake_chat)
    c.post("/ui/settings/openai", json={"key": "sk-test-1234567890", "model": "gpt-5.5"})
    exam = c.post("/ui/exams", json={"title": "Learn"}).json()["id"]

    for bad in ("https://evil.example/training/modules/x/", "http://learn.microsoft.com/training/modules/x/"):
        assert c.post(f"/ui/exams/{exam}/learn", json={"url": bad}).status_code == 422
    parts = {"parts": "- Concepts (40%)\nBuilding (60%)"}
    assert c.post(f"/ui/exams/{exam}/parts", json=parts).status_code == 200
    body = {"url": f"{base}/paths/demo-path/?WT.mc_id=1", "chapters": True, "questions": True}
    assert c.post(f"/ui/exams/{exam}/learn", json=body).status_code == 200
    assert not any("knowledge-check" in u for u in fetched)

    reader = c.get(f"/exams/{exam}/read").text
    assert reader.index("Concepts (40%)") < reader.index("Building (60%)") and 'id="quicknotes"' in reader
    page = c.get(f"/exams/{exam}").text
    assert "Demo module" in page and "Open the reader" in page and "What is a token?" in page
    # importing the same module again replaces its chapters instead of doubling them
    c.post(f"/ui/exams/{exam}/learn", json={**body, "questions": False})
    assert c.get(f"/exams/{exam}/read").text.count('class="card note chapter"') == 2

    note = c.post(f"/ui/exams/{exam}/quicknotes", json={"text": " exam <tip> ", "context": "Agents"}).json()
    assert note["text"] == "exam <tip>" and c.get(f"/ui/exams/{exam}/quicknotes").json()["notes"][0]["id"] == note["id"]
    assert "exam &lt;tip&gt;" in c.get(f"/exams/{exam}/cheatsheet").text
    assert c.post(f"/ui/exams/{exam}/quicknotes", json={"text": "   "}).status_code == 422
    assert c.delete(f"/ui/quicknotes/{note['id']}").status_code == 200
    module = re.search(r'data-make="summary" data-mat="(\d+)"', page).group(1)
    assert c.post(f"/ui/materials/{module}/make", json={"what": "summary"}).status_code == 200
    page = c.get(f"/exams/{exam}").text
    summary_id = re.search(r'href="/library/(\d+)"[^>]*>Summary: Demo module', page).group(1)
    view = c.get(f"/library/{summary_id}").text
    assert "<strong>Token</strong>" in view and "<h3>Tokens</h3>" in view and "&lt;b&gt;of&lt;/b&gt;" in view
    assert library.markdown_html("<script>") == "<p>&lt;script&gt;</p>"
    assert mslearn.parse_url("https://learn.microsoft.com/nl-nl/training/modules/abc/1-x")[2].endswith(
        "/nl-nl/training/modules/abc/"
    )

    module_id = re.search(r'data-make="summary" data-mat="(\d+)"', page).group(1)
    assert c.post(f"/ui/materials/{module_id}/make", json={"what": "questions"}).status_code == 200
    jobs = c.get(f"/ui/imports?exam_id={exam}").json()["jobs"]
    assert jobs[0]["kind"] == "questions" and "already" in jobs[0]["error"]


def test_connection_test_uses_form_values(auth, monkeypatch):
    import httpx

    c = auth
    c.post("/ui/settings/openai", json={"key": "sk-test-1234567890", "model": "gpt-5.5"})

    def fake_post(url, json, timeout, headers):
        if json["model"] == "nope":
            return httpx.Response(404, json={"error": {"message": "The model `nope` does not exist."}})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

    monkeypatch.setattr(httpx, "post", fake_post)
    r = c.post("/ui/settings/openai/test", json={"key": None, "model": "gpt-6-luna"}).json()
    assert r == {"ok": True, "model": "gpt-6-luna", "saved": False}
    assert c.post("/ui/settings/openai/test").json()["model"] == "gpt-5.5"
    failed = c.post("/ui/settings/openai/test", json={"model": "nope"})
    assert failed.status_code == 502 and "does not exist" in failed.json()["detail"]


def test_chapters_from_several_chunks_are_not_doubled(monkeypatch):
    note = {"notes": [{"part": "A", "title": "Same topic"}]}
    monkeypatch.setattr(gpt, "_chat", lambda *a, **k: note)
    assert len(gpt.write_notes({}, "x\n" * 20000)) == 1
