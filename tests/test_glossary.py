import sqlite3
import unittest

import learn


def mem():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE glossary (term TEXT PRIMARY KEY, definition TEXT, added INTEGER, category TEXT DEFAULT '')")
    return con


class Aliases(unittest.TestCase):
    def test_acronyms_and_spellings_collide(self):
        a = learn.term_aliases("RAG (retrieval-augmented generation)")
        self.assertTrue(a & learn.term_aliases("RAG"))
        self.assertTrue(a & learn.term_aliases("Retrieval-augmented generation"))
        self.assertTrue(learn.term_aliases("Fine-tuning") & learn.term_aliases("fine tuning"))
        self.assertTrue(learn.term_aliases("Guardrails") & learn.term_aliases("guardrail"))

    def test_different_terms_do_not_collide(self):
        self.assertFalse(learn.term_aliases("RAG") & learn.term_aliases("RLHF"))
        self.assertFalse(learn.term_aliases("Prompt") & learn.term_aliases("Prompt injection"))


class AddTerms(unittest.TestCase):
    def test_duplicates_by_name_or_acronym_are_skipped(self):
        con = mem()
        learn._add_terms(con, [{"term": "RAG (retrieval-augmented generation)", "definition": "d1"}])
        n = learn._add_terms(con, [{"term": "RAG", "definition": "d2"}, {"term": "Rubric", "definition": "d3"}])
        self.assertEqual(n, 1)
        self.assertEqual(con.execute("SELECT count(*) FROM glossary").fetchone()[0], 2)

    def test_category_must_be_a_known_topic(self):
        con = mem()
        learn._add_terms(con, [{"term": "A term", "definition": "d", "category": "Antennas & feedlines"}, {"term": "Other term", "definition": "d", "category": "Made up"}])
        cats = dict(con.execute("SELECT term, category FROM glossary").fetchall())
        self.assertEqual(cats["A term"], "Antennas & feedlines")
        self.assertEqual(cats["Other term"], "")

    def test_blank_entries_are_ignored(self):
        con = mem()
        self.assertEqual(learn._add_terms(con, [{"term": "", "definition": "d"}, {"term": "x", "definition": ""}]), 0)


if __name__ == "__main__":
    unittest.main()
