"""Tests for deterministic split-substream PRNG and instance/algorithm seed isolation."""
from __future__ import annotations

import unittest

from packages.scheduling.generator.rng import (
    ALGORITHM_DOMAIN,
    DEFAULT_SUBSTREAMS,
    INSTANCE_DOMAIN,
    SHA256CounterRNG,
    build_substreams,
    derive_algorithm_seed,
    derive_substream_seed,
)


class TestSplitSubstreamRNG(unittest.TestCase):
    def test_determinism_and_repeatability(self) -> None:
        s1 = derive_substream_seed(namespace="dev", config_key="n6_m3_L1", master_seed=0, stream_name="qty")
        s2 = derive_substream_seed(namespace="dev", config_key="n6_m3_L1", master_seed=0, stream_name="qty")
        self.assertEqual(s1, s2)
        self.assertEqual(len(s1), 32)
        r1 = SHA256CounterRNG(s1)
        r2 = SHA256CounterRNG(s2)
        seq1 = [r1.randint(1, 6) for _ in range(50)]
        seq2 = [r2.randint(1, 6) for _ in range(50)]
        self.assertEqual(seq1, seq2)

    def test_substreams_and_namespaces_are_disjoint(self) -> None:
        subs = build_substreams(namespace="dev", config_key="n10_m6_L2", master_seed=42)
        self.assertEqual(set(subs.keys()), set(DEFAULT_SUBSTREAMS))
        hexes = [r.seed_hex for r in subs.values()]
        self.assertEqual(len(hexes), len(set(hexes)))

        holdout_subs = build_substreams(namespace="holdout", config_key="n10_m6_L2", master_seed=42)
        self.assertTrue(set(hexes).isdisjoint({r.seed_hex for r in holdout_subs.values()}))

    def test_instance_and_algorithm_domains_disjoint(self) -> None:
        self.assertNotEqual(INSTANCE_DOMAIN, ALGORITHM_DOMAIN)
        inst_seed = derive_substream_seed(
            namespace="dev", config_key="n6_m3_L1", master_seed=0, stream_name="qty"
        )
        alg_seed_0 = derive_algorithm_seed(
            master_seed=0, instance_digest="sha256:" + "0" * 64, run_index=0, namespace="dev"
        )
        alg_seed_1 = derive_algorithm_seed(
            master_seed=0, instance_digest="sha256:" + "0" * 64, run_index=1, namespace="dev"
        )
        self.assertIsInstance(alg_seed_0, int)
        self.assertGreaterEqual(alg_seed_0, 0)
        self.assertLessEqual(alg_seed_0, 0xFFFFFFFF)
        self.assertNotEqual(alg_seed_0, alg_seed_1)
        self.assertNotEqual(inst_seed[:4], alg_seed_0.to_bytes(4, "big"))

    def test_fork_does_not_mutate_parent(self) -> None:
        seed = derive_substream_seed(namespace="dev", config_key="n6_m3_L1", master_seed=7, stream_name="tp")
        parent_a = SHA256CounterRNG(seed)
        parent_b = SHA256CounterRNG(seed)
        _ = parent_a.fork("J1.L0.M1").randint(1, 70)
        self.assertEqual(parent_a.next_u64(), parent_b.next_u64())

    def test_bernoulli_bps_and_quantization_bounds(self) -> None:
        seed = derive_substream_seed(namespace="dev", config_key="test", master_seed=1, stream_name="skip")
        rng = SHA256CounterRNG(seed)
        self.assertFalse(any(rng.bernoulli_bps(0) for _ in range(100)))
        self.assertTrue(all(rng.bernoulli_bps(10_000) for _ in range(100)))

        hits = sum(1 for _ in range(4000) if rng.bernoulli_bps(1000))
        self.assertGreater(hits, 320)
        self.assertLess(hits, 480)

        vals = [rng.continuous_quantized_ticks(3, 7, resolution_ticks=1, rounding="half_even") for _ in range(500)]
        self.assertTrue(all(3 <= v <= 7 for v in vals))

    def test_sample_indices_exact(self) -> None:
        seed = derive_substream_seed(namespace="dev", config_key="test", master_seed=2, stream_name="route")
        rng = SHA256CounterRNG(seed)
        picked = rng.sample_indices(10, 4)
        self.assertEqual(len(picked), 4)
        self.assertEqual(picked, sorted(set(picked)))
        self.assertTrue(all(0 <= i < 10 for i in picked))


if __name__ == "__main__":
    unittest.main()
