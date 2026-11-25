"""Deterministic split-substream PRNG for FSP-BPM&LB&T instance generation.

Design goals:
- Pure Python stdlib (hashlib + struct) with zero platform or CPython-version drift.
- Explicit domain separation between instance generation seeds and algorithm seeds.
- Cryptographically independent substreams (qty, route, skip, batch_pos, tp, tt)
  so varying one generator axis (e.g. tt_triangle_inequality) preserves Common
  Random Numbers across all unrelated substreams.
- Exact unbiased integer sampling (rejection sampling) and exact rational Bernoulli
  draws in basis points (1/10000) with zero binary float representation drift.
"""
from __future__ import annotations

import hashlib
import struct
from typing import Iterable, Sequence, TypeVar

T = TypeVar("T")

PRNG_ALGORITHM = "sha256-ctr-v1"
INSTANCE_DOMAIN = "sapper-lab/fsp-bpm-lb-t/instance-seed@v0"
ALGORITHM_DOMAIN = "sapper-lab/fsp-bpm-lb-t/algorithm-seed@v0"
INSTANCE_DOMAIN_V1 = "sapper-lab/fsp-bpm-lb-t/instance-seed@v1"
ALGORITHM_DOMAIN_V1 = "sapper-lab/fsp-bpm-lb-t/algorithm-seed@v1"
DEFAULT_SUBSTREAMS = ("qty", "route", "skip", "batch_pos", "tp", "tt")

_U64_MOD = 1 << 64
_U32_MOD = 1 << 32


def derive_substream_seed(
    *,
    namespace: str,
    config_key: str,
    master_seed: int,
    stream_name: str,
    domain: str = INSTANCE_DOMAIN,
    salt: str = "",
) -> bytes:
    """Derive a 32-byte deterministic seed for one named generator substream."""
    if not isinstance(master_seed, int) or isinstance(master_seed, bool) or master_seed < 0:
        raise ValueError(f"master_seed must be a non-negative integer, got {master_seed!r}")
    if not namespace or not config_key or not stream_name:
        raise ValueError("namespace, config_key, and stream_name must be non-empty strings")
    payload = f"{domain}|{namespace}|{config_key}|{master_seed}|{stream_name}|{salt}".encode("utf-8")
    return hashlib.sha256(payload).digest()


def derive_algorithm_seed(
    *,
    master_seed: int,
    instance_digest: str,
    run_index: int,
    namespace: str = "dev",
    domain: str = ALGORITHM_DOMAIN,
) -> int:
    """Derive a uint32 algorithm seed strictly separated from instance-generation seeds.

    Output lies in [0, 2^32 - 1], matching runspec@4's seed domain.
    """
    if not isinstance(master_seed, int) or isinstance(master_seed, bool) or master_seed < 0:
        raise ValueError(f"master_seed must be a non-negative integer, got {master_seed!r}")
    if not isinstance(run_index, int) or isinstance(run_index, bool) or run_index < 0:
        raise ValueError(f"run_index must be a non-negative integer, got {run_index!r}")
    if not instance_digest:
        raise ValueError("instance_digest must be non-empty")
    payload = f"{domain}|{namespace}|{instance_digest}|{master_seed}|{run_index}".encode("utf-8")
    digest = hashlib.sha256(payload).digest()
    return struct.unpack(">I", digest[:4])[0]


class SHA256CounterRNG:
    """Counter-mode SHA-256 deterministic PRNG with exact unbiased discrete draws."""

    def __init__(self, seed_bytes: bytes) -> None:
        if not isinstance(seed_bytes, (bytes, bytearray)) or len(seed_bytes) != 32:
            raise ValueError("seed_bytes must be exactly 32 bytes")
        self._key = bytes(seed_bytes)
        self._counter = 0
        self._buffer: list[int] = []

    @property
    def seed_hex(self) -> str:
        return self._key.hex()

    def _refill(self) -> None:
        block = hashlib.sha256(self._key + struct.pack(">Q", self._counter)).digest()
        self._counter += 1
        # Unpack 4 big-endian uint64 values; pop from end in reverse for deterministic FIFO order.
        u0, u1, u2, u3 = struct.unpack(">4Q", block)
        self._buffer = [u3, u2, u1, u0]

    def next_u64(self) -> int:
        if not self._buffer:
            self._refill()
        return self._buffer.pop()

    def fork(self, tag: str) -> "SHA256CounterRNG":
        """Derive a deterministic child stream without mutating this stream's state."""
        child_key = hashlib.sha256(self._key + b"|fork|" + tag.encode("utf-8")).digest()
        return SHA256CounterRNG(child_key)

    def rand_below(self, n: int) -> int:
        """Exact unbiased uniform integer in [0, n)."""
        if not isinstance(n, int) or isinstance(n, bool) or n <= 0:
            raise ValueError(f"n must be a positive integer, got {n!r}")
        if n == 1:
            return 0
        if n >= _U64_MOD:
            raise ValueError(f"n must be < 2^64, got {n}")
        limit = _U64_MOD - (_U64_MOD % n)
        while True:
            x = self.next_u64()
            if x < limit:
                return x % n

    def randint(self, lo: int, hi: int) -> int:
        """Exact unbiased uniform integer in [lo, hi] inclusive."""
        if lo > hi:
            raise ValueError(f"lo ({lo}) must be <= hi ({hi})")
        return lo + self.rand_below(hi - lo + 1)

    def bernoulli_bps(self, rate_bps: int, scale: int = 10_000) -> bool:
        """Exact rational Bernoulli(rate_bps / scale) draw."""
        if not isinstance(rate_bps, int) or isinstance(rate_bps, bool):
            raise ValueError(f"rate_bps must be int, got {rate_bps!r}")
        if rate_bps < 0 or rate_bps > scale:
            raise ValueError(f"rate_bps must be in [0, {scale}], got {rate_bps}")
        if rate_bps == 0:
            return False
        if rate_bps == scale:
            return True
        return self.rand_below(scale) < rate_bps

    def continuous_quantized_ticks(
        self,
        min_ticks: int,
        max_ticks: int,
        resolution_ticks: int = 1,
        rounding: str = "half_even",
        subgrid: int = 1_000_000,
    ) -> int:
        """Simulate continuous U[min_ticks, max_ticks] quantized to multiples of resolution_ticks.

        Uses exact integer arithmetic on a 10^6 sub-tick grid so there is zero
        IEEE-754 floating-point drift across platforms.
        """
        if min_ticks > max_ticks:
            raise ValueError("min_ticks must be <= max_ticks")
        if resolution_ticks <= 0:
            raise ValueError("resolution_ticks must be positive")
        span = (max_ticks - min_ticks) * subgrid
        offset = self.rand_below(span + 1)
        numer = min_ticks * subgrid + offset
        denom = resolution_ticks * subgrid
        q, r = divmod(numer, denom)
        twice_r = 2 * r
        if rounding == "half_even":
            if twice_r > denom or (twice_r == denom and (q & 1) == 1):
                q += 1
        elif rounding == "half_up":
            if twice_r >= denom:
                q += 1
        else:
            raise ValueError(f"unsupported rounding mode: {rounding!r}")
        val = q * resolution_ticks
        if val < min_ticks:
            val = min_ticks
        elif val > max_ticks:
            val = max_ticks
        return val

    def choice(self, seq: Sequence[T]) -> T:
        if not seq:
            raise ValueError("cannot choose from empty sequence")
        return seq[self.rand_below(len(seq))]

    def shuffled(self, items: Iterable[T]) -> list[T]:
        arr = list(items)
        for i in range(len(arr) - 1, 0, -1):
            j = self.rand_below(i + 1)
            arr[i], arr[j] = arr[j], arr[i]
        return arr

    def sample_indices(self, n: int, k: int) -> list[int]:
        """Exact uniform sample of k distinct indices from range(n), returned sorted."""
        if k < 0 or k > n:
            raise ValueError(f"k ({k}) must be in [0, {n}]")
        if k == 0:
            return []
        pool = list(range(n))
        for i in range(k):
            j = i + self.rand_below(n - i)
            pool[i], pool[j] = pool[j], pool[i]
        return sorted(pool[:k])


def build_substreams(
    *,
    namespace: str,
    config_key: str,
    master_seed: int,
    stream_names: Sequence[str] = DEFAULT_SUBSTREAMS,
    domain: str = INSTANCE_DOMAIN,
    salt: str = "",
) -> dict[str, SHA256CounterRNG]:
    """Create independent named substream PRNGs for one instance."""
    return {
        name: SHA256CounterRNG(
            derive_substream_seed(
                namespace=namespace,
                config_key=config_key,
                master_seed=master_seed,
                stream_name=name,
                domain=domain,
                salt=salt,
            )
        )
        for name in stream_names
    }
