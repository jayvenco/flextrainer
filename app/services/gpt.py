"""ChatGPT (OpenAI-compatible chat completions) checks and optional AI-assisted question extraction.

The API key is never logged. Reference links are only *suggestions* from the model and are labelled as such.
"""

from __future__ import annotations

import base64
import json
import logging
import re
from urllib.parse import urlparse

import httpx

from .parser import LETTERS, fingerprint, letters_to_idx

log = logging.getLogger("flextrainer.gpt")
MAX_VISION_IMAGES = 3

VERIFY_SYSTEM = (
    "You check exam questions. Reply ONLY with a JSON object with these keys: "
    '"correct" (array of the correct option letters, e.g. ["B"]; empty array for open questions), '
    '"answer" (short model answer for open questions, empty string for multiple choice), '
    '"agrees" (true if the provided answer key matches your answer, false if it does not, null if no key was given), '
    '"explanation" (at most 3 sentences saying why the answer is correct), '
    '"why_wrong" (object mapping the letter of every other option to one sentence saying why it is wrong; '
    "empty object for open questions), "
    '"signal" (one sentence naming the words or facts in the question that decide the answer), '
    '"reference_url" (a stable public URL such as official documentation or an encyclopedia article that supports '
    "the answer; an empty string if you are not sure one exists; never invent URLs), "
    '"confidence" ("high", "medium" or "low").'
)

EXTRACT_SYSTEM = (
    "You extract exam questions from text. Reply ONLY with JSON: "
    '{"questions":[{"text":"...","options":["...","..."],"correct":["B"],"explanation":"...","answer":"..."}]}. '
    "Include only questions that actually appear in the text. Leave options empty for open questions. "
    "The text may contain picture markers like \u27e6img:K1\u27e7: when a question uses a picture, add its keys "
    '(e.g. ["K1"]) to an "images" array of that question; never invent keys. '
    'Use option letters in "correct" only when the text states the answer; otherwise use an empty array.'
)

GENERATE_SYSTEM = (
    "You turn exam material into multiple choice questions. The text may contain example questions (open, "
    "short-answer, numbered, tables, or already multiple choice) or plain study material. Reply ONLY with JSON: "
    '{"questions":[{"text":"...","options":["...","...","...","..."],"correct":["B"],"explanation":"..."}]}. '
    "Rules: keep questions that are already multiple choice exactly as written (same wording and options). "
    "Turn every other example question into a multiple choice question with 4 plausible options (A-D) and mark "
    "the correct letter(s) in the same language as the text. If the text has no questions, write questions that "
    "test its key facts. Distractors must be plausible but clearly wrong. Never include trivia that is not in the "
    "text or common knowledge for the topic. Do not invent more than 40 questions per request. "
    "The text may contain picture markers like \u27e6img:K1\u27e7: when a question relies on a picture, add its "
    'keys (e.g. ["K1"]) to an "images" array of that question; never invent keys.'
)


class GptError(Exception):
    pass


_NO_TEMPERATURE: set[str] = set()  # models that only accept their default temperature (e.g. GPT-5 family)


def _rejects_temperature(resp: httpx.Response) -> bool:
    if resp.status_code != 400:
        return False
    try:
        error = resp.json()["error"]
        return error.get("param") == "temperature" or "temperature" in str(error.get("message", "")).lower()
    except (KeyError, ValueError, TypeError, AttributeError):
        return False


def _api_message(resp: httpx.Response) -> str:
    """The provider's own explanation, such as an unknown model name (short, and never for key errors)."""
    try:
        return " " + str(resp.json()["error"]["message"])[:200]
    except (KeyError, ValueError, TypeError):
        return ""


def _post(cfg: dict, body: dict, timeout: float) -> httpx.Response:
    return httpx.post(
        cfg["base_url"] + "/chat/completions",
        json=body,
        timeout=timeout,
        headers={"Authorization": "Bearer " + cfg["key"]},
    )


def _chat(cfg: dict, system: str, user: str | list, timeout: float = 90) -> dict:
    if not cfg.get("key"):
        raise GptError("No ChatGPT API key is configured (Settings -> ChatGPT).")
    body = {
        "model": cfg["model"],
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {"type": "json_object"},
    }
    if cfg["model"] not in _NO_TEMPERATURE:
        body["temperature"] = 0  # as repeatable as the model allows
    try:
        resp = _post(cfg, body, timeout)
        if "temperature" in body and _rejects_temperature(resp):
            _NO_TEMPERATURE.add(cfg["model"])
            del body["temperature"]
            resp = _post(cfg, body, timeout)
    except httpx.HTTPError as exc:
        raise GptError(f"Could not reach the ChatGPT API ({exc.__class__.__name__}).") from exc
    if resp.status_code == 401:
        raise GptError("The ChatGPT API rejected the API key.")
    if resp.status_code == 429:
        raise GptError("ChatGPT rate limit or quota reached. Try again later.")
    if resp.status_code >= 400:
        raise GptError(f"ChatGPT API error (HTTP {resp.status_code}).{_api_message(resp)}")
    try:
        content = resp.json()["choices"][0]["message"]["content"]
        return json.loads(content)
    except (KeyError, IndexError, ValueError, TypeError) as exc:
        raise GptError("ChatGPT returned an unreadable answer.") from exc


def test_connection(cfg: dict) -> str:
    data = _chat(cfg, 'Reply with the JSON object {"ok": true}.', "ping", timeout=30)
    if not data.get("ok"):
        raise GptError("Unexpected answer from the API.")
    return cfg["model"]


def _safe_link(url: object) -> str:
    if not isinstance(url, str):
        return ""
    url = url.strip()
    p = urlparse(url)
    return url[:2000] if p.scheme in {"http", "https"} and p.netloc and " " not in url else ""


def verify_question(cfg: dict, q: dict) -> dict:
    """q: {text, options, correct (idx list), answer_text, qtype}. Returns a normalised result."""
    lines = ["Question: " + q["text"]]
    if q["qtype"] == "mc":
        lines += [f"{LETTERS[i]}. {o}" for i, o in enumerate(q["options"])]
        key = ", ".join(LETTERS[i] for i in q["correct"])
        lines.append("Provided answer key: " + (key or "none"))
    else:
        lines.append("This is an open question.")
        lines.append("Provided reference answer: " + (q["answer_text"] or "none"))
    text = "\n".join(lines)
    pics = q.get("images") or []
    if pics:
        parts: list[dict] = [{"type": "text", "text": text + "\nThe question comes with the attached picture(s)."}]
        for mime, blob in pics[:MAX_VISION_IMAGES]:
            url = f"data:{mime};base64,{base64.b64encode(blob).decode()}"
            parts.append({"type": "image_url", "image_url": {"url": url}})
        try:
            data = _chat(cfg, VERIFY_SYSTEM, parts)
        except GptError as exc:
            if "HTTP 400" not in str(exc):
                raise
            log.info("The model does not accept pictures; checking the question without them")
            data = _chat(cfg, VERIFY_SYSTEM, text + "\n(The question has a picture that could not be sent.)")
    else:
        data = _chat(cfg, VERIFY_SYSTEM, text)
    correct_raw = data.get("correct") or []
    if isinstance(correct_raw, str):
        correct_raw = [correct_raw]
    ai_idx = letters_to_idx(" ".join(str(c) for c in correct_raw), len(q["options"])) if q["qtype"] == "mc" else []
    answer = str(data.get("answer") or "").strip()
    explanation = re.sub(r"\s+", " ", str(data.get("explanation") or "")).strip()[:1200]
    link = _safe_link(data.get("reference_url"))
    if q["qtype"] == "mc":
        if not ai_idx:
            return {
                "status": "error",
                "note": "ChatGPT did not return an answer.",
                "link": "",
                "ai_correct": [],
                "ai_answer": "",
            }
        if q["correct"]:
            status = "confirmed" if sorted(q["correct"]) == ai_idx else "disputed"
        else:
            status = "answered"
    else:
        agrees = data.get("agrees")
        status = "answered" if not q["answer_text"] else ("confirmed" if agrees is True else "disputed")
        if not answer:
            return {
                "status": "error",
                "note": "ChatGPT did not return an answer.",
                "link": "",
                "ai_correct": [],
                "ai_answer": "",
            }
    wrong = {}
    if q["qtype"] == "mc" and isinstance(data.get("why_wrong"), dict):
        for letter, why in data["why_wrong"].items():
            idx = letters_to_idx(str(letter), len(q["options"]))
            if len(idx) == 1 and idx[0] not in ai_idx and str(why).strip():
                wrong[LETTERS[idx[0]]] = _clean(why, 400)
    return {
        "status": status,
        "note": explanation,
        "link": link,
        "ai_correct": ai_idx,
        "ai_answer": answer,
        "explain": {"wrong": wrong, "signal": _clean(data.get("signal") or "", 400)},
    }


def _clean(value: object, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


NOTES_SYSTEM = (
    "You write study notes for an exam from the material you get. Reply ONLY with JSON: "
    '{"notes":[{"part":"...","title":"...","rule":"one sentence decision rule","theory":["paragraph","paragraph"],'
    '"table":{"headers":["..."],"rows":[["..."]]},"mnemonic":"...","pitfalls":["..."],'
    '"questions":[{"text":"...","options":["...","...","...","..."],"correct":["B"],"explanation":"..."}]}]}. '
    "Write 1 to 6 notes, one per topic, in the language of the material. Use only facts that are in the material or "
    "are common knowledge for the topic; never invent. Use plain text without Markdown. Leave table empty when "
    "nothing is worth comparing. Give 2 or 3 questions per note. "
    '"part" is the part of the exam the note belongs to: when a list of exam parts is given, copy one of those '
    "names exactly; otherwise group the notes into a few parts with short names and reuse the same name."
)

SUMMARY_SYSTEM = (
    "You summarise study material for someone preparing an exam. Reply ONLY with JSON: "
    '{"summary":"..."}. Write the summary in Markdown using only headings (##, ###), bullet lists starting with '
    '"- ", short paragraphs and **bold** for key terms. Cover every topic, keep facts exact, name the differences '
    "that exam questions like to test, and never add facts that are not in the material. Write in the language of "
    "the material."
)


def summarise(cfg: dict, text: str, max_chunks: int = 8, on_chunk=None) -> str:
    parts = []
    chunks = _chunks(text, 12000)[:max_chunks]
    for n, chunk in enumerate(chunks, 1):
        if on_chunk:
            on_chunk(n, len(chunks))
        summary = _chat(cfg, SUMMARY_SYSTEM, chunk, timeout=180).get("summary")
        if isinstance(summary, str) and summary.strip():
            parts.append(summary.strip())
    return "\n\n".join(parts)


TRANSLATE_SYSTEM = (
    "Translate the string values of the JSON object you get into Dutch. Keep product names, technical terms that "
    "exams use in English, code and numbers unchanged. Reply ONLY with a JSON object with exactly the same keys "
    "and the same array lengths."
)


def write_notes(cfg: dict, text: str, parts: list[str] | None = None, max_chunks: int = 8, on_chunk=None) -> list[dict]:
    """Study notes from material. Every field is normalised to plain strings."""
    notes: list[dict] = []
    chunks = _chunks(text, 12000)[:max_chunks]
    for n, chunk in enumerate(chunks, 1):
        if on_chunk:
            on_chunk(n, len(chunks))
        known = list(parts or []) or list(dict.fromkeys(n["part"] for n in notes if n["part"]))
        prompt = ("Exam parts:\n" + "\n".join(f"- {p}" for p in known) + "\n\nMaterial:\n" + chunk) if known else chunk
        data = _chat(cfg, NOTES_SYSTEM, prompt, timeout=180)
        for item in data.get("notes") or []:
            if not isinstance(item, dict) or not _clean(item.get("title"), 300):
                continue
            table = item.get("table") if isinstance(item.get("table"), dict) else {}
            headers = [_clean(c, 200) for c in _list(table.get("headers"))][:6]
            rows = [[_clean(c, 300) for c in _list(r)][: len(headers)] for r in _list(table.get("rows"))][:20]
            notes.append(
                {
                    "part": _clean(item.get("part"), 200),
                    "title": _clean(item["title"], 300),
                    "rule": _clean(item.get("rule"), 600),
                    "theory": [_clean(p, 3000) for p in _list(item.get("theory")) if _clean(p, 3000)][:12],
                    "table": {"headers": headers, "rows": [r for r in rows if r]},
                    "mnemonic": _clean(item.get("mnemonic"), 600),
                    "pitfalls": [_clean(p, 600) for p in _list(item.get("pitfalls")) if _clean(p, 600)][:8],
                    "questions": _normalise({"questions": _list(item.get("questions"))}, force_mc=True)[:5],
                }
            )
    unique = {(n["part"], n["title"].lower()): n for n in reversed(notes)}  # keeps the first of each
    return [n for n in notes if unique[(n["part"], n["title"].lower())] is n]


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def translate(cfg: dict, strings: dict) -> dict:
    """Translate {key: str | list[str]} to Dutch, keeping the shape; anything odd falls back to the original."""
    data = _chat(cfg, TRANSLATE_SYSTEM, json.dumps(strings, ensure_ascii=False), timeout=60)
    out = {}
    for key, original in strings.items():
        value = data.get(key)
        if isinstance(original, list):
            ok = isinstance(value, list) and len(value) == len(original)
            out[key] = [str(v) for v in value] if ok else original
        else:
            out[key] = value if isinstance(value, str) and value.strip() else original
    return out


def _chunks(text: str, size: int = 9000) -> list[str]:
    chunks, buf = [], ""
    for para in text.split("\n"):
        if len(buf) + len(para) > size:
            chunks.append(buf)
            buf = ""
        buf += para + "\n"
    if buf.strip():
        chunks.append(buf)
    return chunks


def _normalise(data: dict, force_mc: bool = False) -> list[dict]:
    out: list[dict] = []
    for item in data.get("questions") or []:
        try:
            qtext = re.sub(r"\s+", " ", str(item.get("text", ""))).strip()
            options = [re.sub(r"\s+", " ", str(o)).strip() for o in (item.get("options") or []) if str(o).strip()]
            # drop leading "A. " style labels the model may have added
            options = [re.sub(r"^\(?[A-Ha-h][\).:]\s+", "", o) for o in options]
            pics = [str(k) for k in (item.get("images") or []) if re.fullmatch(r"[A-Za-z0-9_]+", str(k))]
            if len(qtext) < 3:
                continue
            if len(options) >= 2:
                correct = letters_to_idx(" ".join(str(c) for c in (item.get("correct") or [])), len(options))
                out.append(
                    {
                        "text": qtext,
                        "options": options,
                        "correct": correct,
                        "qtype": "mc",
                        "explanation": str(item.get("explanation") or "").strip(),
                        "answer_text": "",
                        "images": pics,
                    }
                )
            elif not force_mc:
                out.append(
                    {
                        "text": qtext,
                        "options": [],
                        "correct": [],
                        "qtype": "open",
                        "explanation": str(item.get("explanation") or "").strip(),
                        "answer_text": str(item.get("answer") or "").strip(),
                        "images": pics,
                    }
                )
        except (AttributeError, TypeError):
            continue
    return out


def extract_questions(cfg: dict, text: str, max_chunks: int = 8, on_chunk=None) -> list[dict]:
    """AI-assisted extraction for material the heuristic parser cannot read."""
    out: list[dict] = []
    chunks = _chunks(text)[:max_chunks]
    for n, chunk in enumerate(chunks, 1):
        if on_chunk:
            on_chunk(n, len(chunks))
        out += _normalise(_chat(cfg, EXTRACT_SYSTEM, chunk, timeout=120))
    return out


def generate_questions(cfg: dict, text: str, max_chunks: int = 8, on_chunk=None) -> list[dict]:
    """Create multiple choice questions from example questions or study material."""
    out: list[dict] = []
    chunks = _chunks(text)[:max_chunks]
    for n, chunk in enumerate(chunks, 1):
        if on_chunk:
            on_chunk(n, len(chunks))
        out += _normalise(_chat(cfg, GENERATE_SYSTEM, chunk, timeout=150), force_mc=True)
    return out


__all__ = ["GptError", "verify_question", "extract_questions", "generate_questions", "test_connection", "fingerprint"]
