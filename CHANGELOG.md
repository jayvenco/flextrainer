# Changelog

All notable changes to FlexTrainer. Format: [Keep a Changelog](https://keepachangelog.com), versions follow SemVer.

## [Unreleased]
### Added
- **Reader**: study chapters (also made from a Microsoft Learn address) read on the site, grouped by the parts of the exam, with an index, search, a *done* mark and previous/next.
- **Floating notes** per exam on the exam, reader and practice pages; they also appear on the cheat sheet.
- **Microsoft Learn**: paste a self-paced module or learning path address; the text is saved as study material, optionally with a summary and practice questions.
- **Summarise** and **Make questions** on every text file in the study material (ChatGPT, runs in the background).
- **Mark as passed** on an exam.
- **Exam simulation**: 20, 45, 60 or all questions at random against the clock, pass mark 70% (skipped counts as wrong), score history per exam and the best score on the card.
- **Review round**: six questions mixed from new, wrong and due ones. Correct answers come back after 1, 3, 7 and 21 days.
- **Richer ChatGPT explanations**: why each other option is wrong and which words in the question decide the answer. Questions checked before need a re-check to get this.
- **Bookmarks and cheat sheet** with your own note per question, printable. New practice modes *Bookmarked only* and *Disputed only*, and a number grid to jump to a question.
- **Study notes** written by ChatGPT from an exam's library material (or its questions): decision rule, theory, comparison table, memory aid, common mistakes and self-check questions you can add to the exam.
- **Dutch / original** switch while practising (translated by ChatGPT, cached).
- **Library**: upload your own notes and study material (PDF, Word, Markdown, text, pictures; 50 MB each), general or per exam. PDF files and pictures open directly in the browser, other types show as readable text; download, rename and delete. Material is part of backups and survives deleting its exam. Backups up to 2 GB can be restored (was 300 MB).
- **Timer** in practice sessions: a stopwatch you start and pause with the button or `T`. The time is saved with the session, so it continues when you resume, and the summary shows the total and the average per question. It stops by itself when the session is complete.

### Changed
- A more **compact** layout: less space between text, cards and controls on every page.
- **Test connection** shows a clear result that stays on screen, tests the values in the form before saving and includes the reason when it fails.
- **New layout**: the overview shows your exams as goals with their figures; an exam opens with the sections Read, Question bank, Review, Exam, Progress and Manage.
- Models that only accept their default temperature (such as `gpt-5.5`) now work: the setting is left out when the model rejects it.
- *Mastered* now means answered correctly **three times in a row** (before: correct the last time), so the percentage starts lower after this update.
- Imports (upload, scrape, paste) now run in the background, one at a time. You can leave the page.

### Added
- **Import status**: a new Imports page, a status list on the exam page and a counter in the menu show what is waiting or running, the current step (including ChatGPT part n of m and pictures), the elapsed time and the result or error. Imports interrupted by a restart are marked as failed.
- When ChatGPT disagrees with the answer key you can settle it right away, in the practice feedback and the review view: **use ChatGPT's answer**, **keep my key** or **set the correct option(s) yourself**. Earlier answers to that question are graded again, so results and the session summary follow the new key. The exam page has "Keep my answer key" too; resolved questions show as "reviewed by you".
- Pictures that belong to a question are imported and shown with it (practice, review and exam page): PDF (placed where the picture is drawn), Word, Markdown (`data:` URIs and http(s) URLs) and scraped pages. Add or remove pictures per question in the editor. ChatGPT sees the pictures when it checks a question (up to 3, skipped if the model refuses images). Logos repeated on many questions are ignored; big pictures are scaled to 1600 px; SVG is not accepted. Pictures live in the database, so backups include them.
- New dependency: Pillow (picture validation and scaling).

### Fixed
- Practice: a stray "null" was shown under questions without a picture.
- Unraid Docker tab could not detect or apply updates: the image was published with OCI manifests, which GHCR does not serve to Unraid's Docker-only update check (HTTP 404). It is now published with Docker manifest types and the workflow verifies this after every push.
- A corrupt Word file now gives a clear error instead of a server error.
- Import: questions glued together are now split: unnumbered consecutive questions, and PDF/Word text where options, answers and the next question ended up on one line.

### Added
- Practice: **Previous question** (button, `P` or `←`) shows already answered questions read-only, with your answer and the result; progress is not changed.
- Settings: Appearance section with theme, font and **text size** (85-175%), saved per account. Existing databases are upgraded automatically.
- Manage existing exams: add questions by hand, paste text as a source, rename sources, remove a source but keep its questions, reset progress per question, select and delete several questions, duplicate an exam; Duplicate/Reset/Delete on the overview cards.
- Generate multiple choice from example questions or study material with ChatGPT (checkbox on upload and scrape; automatic when no multiple choice is found).

### Changed
- Default host port is now 8822 (Unraid template, install script, compose file).

## [0.1.0] - 2026-11-19
### Added
- Exams overview as the main menu, with progress, accuracy, review and "resume" per exam.
- Import questions from PDF, Word (.docx), Markdown and text files, and scrape web pages.
- Heuristic question parser (lettered options, answer lines, answer keys, checkboxes) plus optional ChatGPT-assisted import.
- Practice sessions with instant correct/wrong feedback; sessions are saved and can be resumed.
- ChatGPT check of every question: answer comparison, short explanation and a suggested reference link.
- Login (default `admin`/`admin` with forced change), 5 themes, 5 bundled fonts, PWA, keyboard shortcuts.
- Weekly backups (SQLite online backup), export, import/restore with safety copy.
- Health/readiness endpoints, structured logs with a log viewer, About page with update notice.
- Unraid template, install script, GHCR publishing workflow.
