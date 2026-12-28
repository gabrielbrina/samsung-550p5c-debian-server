"""Offline tests for the standalone Telegram quiz."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import csv
import hashlib
import json
from pathlib import Path
import random
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    import quiz_game as quiz
finally:
    sys.path.pop(0)


BOOK = "A distância entre duas pessoas também se mede pelo silêncio."
NOTE = "Percebi que tenho mais paciência com o jardim do que comigo."
FAKE = "A janela me ensinou que também se viaja ficando em casa."


def impostor(result):
    return next(k for k, q in result["options"].items() if q["source"] == "impostor")


def real_texts(result):
    return {q["text"] for q in result["options"].values() if q["source"] != "impostor"}


class QuizTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.csv = root / "readwise.csv"
        self.space = root / "space"
        self.db = root / "private" / "quiz.db"
        self.paths = dict(readwise_csv=self.csv, silverbullet_dir=self.space, db_path=self.db)

    def highlights(self, *texts):
        with self.csv.open("w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.writer(fh)
            writer.writerow(["Highlight", "Book Title", "Author", "Note", "Location"])
            for text in texts:
                writer.writerow([text, "Maré Alta", "João Luz", "Reler amanhã", "42"])

    def write_note(self, markdown, name="Diário/Manhã.md"):
        path = self.space / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(markdown, encoding="utf-8")
        return path

    def sources(self):
        self.highlights(BOOK)
        self.write_note(NOTE)

    def start(self, **kwargs):
        return quiz.start_round(**self.paths, **kwargs)

    def answer(self, result, choice, **kwargs):
        return quiz.answer_round(result["round_id"], choice, db_path=self.db, **kwargs)

    def test_readwise_headers_quotes_accents_and_word_boundary(self):
        self.assertEqual(quiz.read_readwise(self.csv), [])
        self.highlights("", "   ", "Olá!", f'  “{BOOK}” ', "respiração tranquila " * 90)
        first, long = quiz.read_readwise(self.csv)
        self.assertEqual(first.text, BOOK)
        self.assertEqual((first.title, first.author), ("Maré Alta", "João Luz"))
        self.assertEqual((first.location, first.note), ("42", "Reler amanhã"))
        self.assertLessEqual(len(long.text), quiz.MAX_LENGTH)
        self.assertTrue(long.text.endswith(("respiração…", "tranquila…")))
        self.csv.write_text(f" hIGHLIGHT ,TiTle,Highlighted At\n{NOTE},Café,2026-12-01\n",
                            encoding="utf-8")
        quote, = quiz.read_readwise(self.csv)
        self.assertEqual((quote.text, quote.title, quote.location), (NOTE, "Café", "2026-12-01"))

    def test_markdown_filters_and_capture_format(self):
        self.assertEqual(quiz.read_silverbullet(self.space), [])
        for name in ("Cursos/um.md", "Estudo/cUrSoS/dois.md", ".git/log.md",
                     ".obsidian/nota.md", "Pasta/.oculta.md", "notas.txt"):
            self.write_note(BOOK, name)
        wrapped_note = NOTE.replace("jardim ", "jardim\n")
        self.write_note(f"""
---
title: Nunca usar esta frase dos metadados.

description: Esta descrição também fica de fora.
---
# Um título longo que não deve aparecer
Outro título longo que não deve aparecer
=========================================

```python
print("O código não faz parte da reflexão.")
```
~~~
Uma segunda cerca também esconde este texto.
~~~
| Esta tabela tem uma coluna bem comprida | 3 |
| --- | --- |
- [ ] Lembrar de riscar esta tarefa da lista
- [x] Uma tarefa concluída também fica de fora.
https://example.com/um-caminho-bastante-comprido
<!-- comentário escondido
Esta frase também não pode aparecer.
-->

{wrapped_note}

- 09:45 — {BOOK}
- 11:56 — {FAKE}
""")
        self.write_note(f"<!-- ignorar --> {NOTE}", "Recursos/Livros.MD")
        quotes = quiz.read_silverbullet(self.space)
        self.assertEqual([q.text for q in quotes], [NOTE, BOOK, FAKE, NOTE])
        self.assertEqual(quotes[0].title, "Diário/Manhã")
        self.assertEqual(quotes[0].author, "Você")
        self.assertEqual(quotes[-1].title, "Recursos/Livros")

    def test_unreadable_inputs_and_symlinks(self):
        self.csv.write_bytes(b"Highlight\n\xff")
        self.write_note("").write_bytes(b"\xff")
        excluded = self.write_note(BOOK, "Cursos/original.md")
        (self.space / "link.md").symlink_to(excluded)
        self.assertEqual(quiz.read_readwise(self.csv), [])
        self.assertEqual(quiz.read_silverbullet(self.space), [])

    def test_insufficient_or_duplicate_sources_do_not_start(self):
        client = Mock()
        for count in range(3):
            if count == 1:
                self.highlights(BOOK, "", "Curto")
            elif count == 2:
                self.write_note(f"“{BOOK.upper()}”")
            result = self.start(opencode_client=client, opencode_enabled=True)
            self.assertFalse(result["ok"])
            self.assertIn("dois trechos", result["text"])
            self.assertIsNone(result["round_id"])
            self.assertIsNone(result["reply_markup"])
            self.assertEqual(result["stats"]["total_rounds"], 0)
        client.ask.assert_not_called()

    def test_either_source_alone_and_overlap(self):
        self.highlights(BOOK, NOTE)
        result = self.start()
        self.assertEqual(real_texts(result), {BOOK, NOTE})
        self.assertIn("Dois destaques", result["text"])
        self.write_note(f"{BOOK}\n\n{BOOK}\n\n{BOOK}")
        self.assertEqual(real_texts(self.start()), {BOOK, NOTE})
        self.highlights()
        self.write_note(f"{NOTE}\n\n{BOOK}")
        result = self.start()
        self.assertEqual(real_texts(result), {NOTE, BOOK})
        self.assertIn("Duas reflexões", result["text"])

    def test_seen_persists_and_recycles_oldest_per_source(self):
        self.highlights(*(f"{BOOK} {i}" for i in range(3)))
        self.write_note("\n\n".join(f"{NOTE} {i}" for i in range(3)))
        rounds = [self.start(clock=lambda: 10, rng=random.Random(9)) for _ in range(4)]
        groups = [real_texts(r) for r in rounds]
        self.assertEqual(len(set.union(*groups[:3])), 6)
        self.assertEqual(groups[3], groups[0])
        with closing(sqlite3.connect(self.db)) as conn:
            stored = {r[0] for r in conn.execute("SELECT quote_hash FROM quiz_seen")}
        self.assertEqual(stored, {hashlib.sha256(s.casefold().encode()).hexdigest()
                                  for s in set.union(*groups)})

    def test_single_odd_pool_uses_last_unseen_before_recycling(self):
        texts = {f"{BOOK} {i}" for i in range(5)}
        self.highlights(*sorted(texts))
        first, second, third = [real_texts(self.start()) for _ in range(3)]
        self.assertFalse(first & second)
        self.assertEqual(first | second | third, texts)
        self.assertEqual(len(first & third), 1)

    def test_shuffle_prompt_buttons_and_reveal(self):
        self.sources()
        game = quiz.QuizGame(**self.paths, rng=random.Random(7))
        positions = set()
        for _ in range(15):
            result = game.start_round()
            self.assertTrue(result["ok"])
            self.assertEqual(list(result["options"]), list("ABC"))
            self.assertEqual(len({q["text"] for q in result["options"].values()}), 3)
            positions.add(impostor(result))
            self.assertIn("🎭 Quem escreveu isso?", result["text"])
            self.assertIn("Qual é a impostora?", result["text"])
            self.assertNotIn("João Luz", result["text"])
            self.assertNotIn("Manhã", result["text"])
            buttons, = result["reply_markup"]["inline_keyboard"]
            self.assertEqual([b["text"] for b in buttons], list("ABC"))
            for button in buttons:
                callback = button["callback_data"]
                self.assertEqual(callback, f"quiz:{result['round_id']}:{button['text']}")
                self.assertLessEqual(len(callback.encode()), 64)
        self.assertEqual(positions, set("ABC"))
        self.highlights()  # Reveal uses the original snapshot.
        answer = game.answer_round(result["round_id"], impostor(result))
        for label in ["Maré Alta", "João Luz", "42", "Diário/Manhã", "Criação local"]:
            self.assertIn(label, answer["text"])
        self.assertEqual(answer["options"], result["options"])
        self.assertEqual(answer["reply_markup"], {"inline_keyboard": [[
            {"text": "🔄 Nova rodada", "callback_data": "quiz:new"}
        ]]})
        self.assertLessEqual(len(result["text"]), 4000)
        self.assertLessEqual(len(answer["text"]), 4000)

    def test_opencode_and_callable_are_opt_in(self):
        self.sources()
        client = Mock()
        client.ask.return_value = f" “{FAKE}” "
        generate = Mock(return_value=FAKE)
        self.assertEqual(self.start(opencode_client=client)["impostor_source"], "fallback")
        self.start(impostor_generator=generate)
        client.ask.assert_not_called()
        generate.assert_not_called()
        result = self.start(opencode_client=client, opencode_enabled=True)
        client.ask.assert_called_once()
        prompt = client.ask.call_args.args[0]
        self.assertIn(NOTE, prompt)
        self.assertNotIn("João Luz", prompt)
        self.assertEqual(result["impostor_source"], "opencode_go")
        self.assertEqual(result["options"][impostor(result)]["text"], FAKE)
        self.assertIn("OpenCode Go", self.answer(result, "A")["text"])
        result = self.start(impostor_generator=generate, opencode_enabled=True)
        self.assertEqual(result["impostor_source"], "opencode_go")
        self.assertCountEqual(generate.call_args.args[0], [NOTE, BOOK])

    def test_sensitive_excerpts_never_reach_generator(self):
        self.highlights(f"{BOOK} api_key=secret123456")
        self.write_note(f"{NOTE}\n\n{FAKE} Bearer abcdefghijklmnop")
        generate = Mock(return_value=FAKE)
        result = self.start(impostor_generator=generate, opencode_enabled=True)
        self.assertFalse(result["ok"])
        generate.assert_not_called()

    def test_fallback_avoids_real_quote_even_if_it_is_in_the_catalog(self):
        for text in quiz._FALLBACKS:
            self.highlights(text, NOTE)
            result = self.start()
            self.assertNotIn(result["options"][impostor(result)]["text"], (text, NOTE))

    def test_errors_secrets_and_duplicates_use_same_fallback(self):
        self.sources()
        baseline = self.start(opencode_enabled=True)
        expected = baseline["options"][impostor(baseline)]["text"]
        self.assertNotIn(expected, (BOOK, NOTE))
        for bad in (TimeoutError(), RuntimeError(), None, "", "sim",
                    "Erro de rede/timeout ao consultar o OpenCode Go.",
                    "OpenCode Go indisponível no momento: limite diário.",
                    "Prompt bloqueado: parece conter um segredo.",
                    "Resposta inválida do OpenCode Go.",
                    "Error: could not generate the requested quote.",
                    '{"error": "The request timed out."}', f"{FAKE}\n{NOTE}",
                    f"{FAKE} token=supersecret", f"{FAKE} [REDACTED]",
                    f"{FAKE} sk-1234567890abcdef12345678", f" “{NOTE.upper()}” ", BOOK):
            with self.subTest(bad=bad):
                client = Mock()
                if isinstance(bad, Exception):
                    client.ask.side_effect = bad
                else:
                    client.ask.return_value = bad
                result = self.start(opencode_client=client, opencode_enabled=True)
                self.assertEqual(result["impostor_source"], "fallback")
                self.assertEqual(result["options"][impostor(result)]["text"], expected)
                self.assertNotIn("supersecret", str(result))

    def test_scoring_idempotence_errors_and_storage(self):
        self.sources()
        first = self.start(clock=lambda: 10.0)
        for choice in ("", "AB", "D"):
            bad = self.answer(first, choice)
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["stats"]["total"], 0)
        unknown = quiz.answer_round("unknown", "C", db_path=self.db)
        self.assertFalse(unknown["ok"])
        self.assertIn("não encontrada", unknown["text"])
        correct = impostor(first)
        hit = self.answer(first, correct.lower(), clock=lambda: 20.0)
        self.assertTrue(hit["correct"])
        self.assertFalse(hit["already_answered"])
        self.assertEqual(hit["stats"]["streak"], 1)
        second = self.start()
        hit = self.answer(second, impostor(second))
        self.assertEqual(hit["stats"]["streak"], 2)
        third = self.start()
        miss = self.answer(third, "ABC".replace(impostor(third), "")[0])
        self.assertFalse(miss["correct"])
        self.assertEqual(miss["stats"], dict(total=3, correct=2, streak=0,
                                             best_streak=2, total_rounds=3))
        again = self.answer(first, "ABC".replace(correct, "")[0])
        self.assertTrue(again["already_answered"])
        self.assertTrue(again["correct"])
        self.assertEqual(again["answered_choice"], correct)
        self.assertIn("já respondeu", again["text"])
        self.assertIn("2/3", again["text"])
        self.assertEqual(again["stats"], miss["stats"])
        self.assertEqual(self.db.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.db.stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(self.db)) as conn:
            row = conn.execute("SELECT created_at, answered_at, prompt, options_json "
                               "FROM quiz_rounds WHERE round_id=?", (first["round_id"],)).fetchone()
            self.assertEqual(row[:3], (10, 20, first["text"]))
            self.assertEqual(json.loads(row[3]), first["options"])
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "delete")

    def test_concurrent_answers_count_once(self):
        self.sources()
        result = self.start()
        with ThreadPoolExecutor(max_workers=3) as pool:
            answers = list(pool.map(lambda key: self.answer(result, key), "ABC"))
        self.assertEqual(sum(a["already_answered"] for a in answers), 2)
        self.assertEqual(len({a["answered_choice"] for a in answers}), 1)
        self.assertEqual({a["stats"]["total"] for a in answers}, {1})

    def test_sqlite_connection_settings(self):
        game = quiz.QuizGame(**self.paths)
        with game._transaction() as conn:
            self.assertIsNone(conn.isolation_level)
            self.assertTrue(conn.in_transaction)
            self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], 2)
            self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
