import unittest

import numpy as np

import taste


def unit(*v):
    a = np.array(v, dtype=np.float64)
    return a / np.linalg.norm(a)


class EventGroups(unittest.TestCase):
    def test_close_vectors_share_an_event(self):
        X = np.stack([unit(1, 0, 0), unit(0.95, 0.2, 0), unit(0, 1, 0), unit(0, 0.97, 0.2)])
        g = taste.event_groups(X)
        self.assertEqual(g[0], g[1])
        self.assertEqual(g[2], g[3])
        self.assertNotEqual(g[0], g[2])

    def test_copies_stay_in_one_fold(self):
        rng = np.random.default_rng(0)
        base = rng.normal(size=(30, 8))
        X = np.vstack([base, base + rng.normal(scale=0.01, size=base.shape)])
        X /= np.linalg.norm(X, axis=1, keepdims=True)
        y = np.tile(np.arange(30) % 2, 2)
        groups = taste.event_groups(X)
        # labels are random noise: honest event-aware CV must sit near 0.5, leaky CV with copies across folds would not
        honest = np.mean([taste.cross_val_auc(X, y, np.ones(60), groups=groups, seed=s) for s in range(6)])
        self.assertLess(honest, 0.7)


if __name__ == "__main__":
    unittest.main()
