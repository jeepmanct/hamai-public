import sqlite3
import unittest

import predictions
import selfimprove


class Review(unittest.TestCase):
    def mem(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        con.executescript("CREATE TABLE items (id INTEGER PRIMARY KEY, title TEXT, url TEXT, source TEXT, summary TEXT, published INTEGER);")
        predictions.ensure(con)
        for i, who in enumerate(["A", "A", "B", "C", "D"], 1):
            con.execute("INSERT INTO items VALUES(?,?,?,?,?,?)", (i, f"t{i}", f"u{i}", "src", "s", 1))
            con.execute("INSERT INTO predictions(item_id,who,claim,due,made,ts) VALUES(?,?,?,?,?,?)", (i, who, f"claim number {i}", "2027", i, i))
        return con

    def test_queue_is_spread_over_speakers_and_review_labels(self):
        con = self.mem()
        q = predictions.review_queue(con)
        self.assertEqual(len(q), 3)
        self.assertEqual(len({p["who"] for p in q}), 3)
        predictions.review(con, q[0]["id"], True)
        predictions.review(con, q[1]["id"], False)
        self.assertEqual(predictions.review_left(con), 3)
        labs = {l["claim"]: l["label"] for l in selfimprove._pred_labels(con, now=100)}      # 'real' counts as keep at once, 'not' as drop
        self.assertEqual(sorted(labs.values()), ["drop", "keep"])
        self.assertEqual(con.execute("SELECT status FROM predictions WHERE id=?", (q[1]["id"],)).fetchone()[0], "dismissed")
        self.assertNotIn(q[0]["id"], [p["id"] for p in predictions.review_queue(con, 10)])

    def test_unknown_id_is_an_error(self):
        with self.assertRaises(ValueError):
            predictions.review(self.mem(), 999, True)


if __name__ == "__main__":
    unittest.main()
