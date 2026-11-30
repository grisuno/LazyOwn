"""Domain Generation Algorithm (DGA) — seeded domain rotation for beacon channels.

Deterministic, date-seeded domain generation shared by the DNS and DoH beacon
transports. Domains are derived with HMAC-SHA256 over the rotation window so
operator and beacon derive the same sequence from a shared secret without
network negotiation. The decoy list provides lookup dilution: high reputation
domains recorded near real C2 lookups so burst analytics spread.

Contract:
    - DgaGenerator: deterministic per-window domain stream from a shared secret.
    - decoy_pool(): decoy domains for lookup dilution (config override wins).
    - domain_for_window(): single-domain helper for stateless callers.

All values are derived, never random at runtime: same secret plus same window
plus same index always yields the same domain on both ends.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, date, datetime

DEFAULT_LABEL_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"
DEFAULT_LABEL_LENGTH = 12
DEFAULT_WINDOW_SECONDS = 86400
DEFAULT_TLD = ".com"

DECOY_DOMAINS: tuple[str, ...] = (
    "microsoft.com",
    "login.microsoftonline.com",
    "cloudflare.com",
    "chatgpt.com",
    "google.com",
    "amazon.com",
    "bing.com",
    "akamai.com",
)

# Public placeholder seed for the decoy pool only: it gates which known-good
# domains fill decoy slots, never the real DGA streams (operator-supplied).
DECOY_POOL_SEED = "decoy-only"

_ROTATION_EPOCH = date(2026, 1, 1)


class DgaGenerator:
    """Deterministic DGA domain stream from a shared secret.

    Args:
        seed_secret: Shared secret between operator and beacon. Never
            transmitted; domains are HMAC outputs over it.
        window_seconds: Rotation window length (domains change per window).
        label_length: Length of the generated domain label.
        alphabet: Characters allowed in the generated label.
        tld: Top level domain suffix.
        decoys: Optional decoy domain tuple overriding DECOY_DOMAINS.

    Raises:
        ValueError: If window_seconds, label_length or alphabet is invalid.
    """

    def __init__(
        self,
        seed_secret: str,
        window_seconds: int = DEFAULT_WINDOW_SECONDS,
        label_length: int = DEFAULT_LABEL_LENGTH,
        alphabet: str = DEFAULT_LABEL_ALPHABET,
        tld: str = DEFAULT_TLD,
        decoys: tuple[str, ...] | None = None,
    ) -> None:
        if window_seconds < 1:
            raise ValueError("window_seconds must be >= 1")
        if label_length < 1:
            raise ValueError("label_length must be >= 1")
        if not alphabet:
            raise ValueError("alphabet must not be empty")
        if not seed_secret:
            raise ValueError("seed_secret must not be empty")
        self._secret = seed_secret.encode()
        self._window_seconds = int(window_seconds)
        self._label_length = int(label_length)
        self._alphabet = alphabet
        self._tld = tld if tld.startswith(".") else f".{tld}"
        self._decoys = decoys if decoys is not None else DECOY_DOMAINS

    @property
    def window_seconds(self) -> int:
        """Return the rotation window in seconds."""
        return self._window_seconds

    def _window_index(self, when: datetime) -> int:
        """Return the integer rotation window index for a timestamp."""
        reference = datetime(_ROTATION_EPOCH.year, _ROTATION_EPOCH.month, _ROTATION_EPOCH.day, tzinfo=UTC)
        elapsed = max(0.0, (when - reference).total_seconds())
        return int(elapsed // self._window_seconds)

    def _digest(self, window_index: int, slot: int) -> bytes:
        """Return the HMAC digest for one window and slot."""
        message = f"{window_index}.{slot}".encode()
        return hmac.new(self._secret, message, hashlib.sha256).digest()

    def label_for(self, window_index: int, slot: int = 0) -> str:
        """Return the deterministic label for one window and slot.

        Args:
            window_index: Rotation window index.
            slot: Stream slot inside the window (0 = primary).

        Returns:
            The generated domain label.
        """
        digest = self._digest(window_index, slot)
        alphabet = self._alphabet
        chars: list[str] = []
        value = int.from_bytes(digest, "big")
        for _ in range(self._label_length):
            value, remainder = divmod(value, len(alphabet))
            chars.append(alphabet[remainder])
        return "".join(chars)

    def domain_for(self, window_index: int, slot: int = 0) -> str:
        """Return the full domain (label + tld) for one window and slot."""
        return f"{self.label_for(window_index, slot)}{self._tld}"

    def current_window(self, when: datetime | None = None) -> int:
        """Return the window index covering ``when`` (now by default)."""
        return self._window_index(when or datetime.now(UTC))

    def current_domain(self, when: datetime | None = None) -> str:
        """Return the active C2 domain for the current window."""
        return self.domain_for(self.current_window(when))

    def domain_schedule(self, count: int, start: datetime | None = None) -> list[str]:
        """Return the next ``count`` domains starting from the current window.

        Args:
            count: Number of domains to generate.
            start: Window anchor datetime (now by default).

        Returns:
            Ordered list of upcoming domains (oldest first).
        """
        if count < 1:
            return []
        anchor = start or datetime.now(UTC)
        first_window = self.current_window(anchor)
        return [self.domain_for(first_window + offset) for offset in range(count)]

    def validate_domain(self, candidate: str, when: datetime | None = None, lookahead: int = 1) -> bool:
        """Check whether a candidate domain matches the current or next windows.

        Args:
            candidate: Domain observed in telemetry.
            when: Anchor datetime (now by default).
            lookahead: Number of future windows to accept.

        Returns:
            True when the candidate is in the accepted window range.
        """
        clean = candidate.strip().lower().rstrip(".")
        anchor_window = self.current_window(when)
        for offset in range(lookahead + 1):
            if clean == self.domain_for(anchor_window + offset):
                return True
        return False

    def decoy_pool(self, count: int = 0) -> list[str]:
        """Return the decoy dilution pool.

        Args:
            count: Number of decoys to draw (all when 0 or negative).

        Returns:
            List of decoy domains, optionally shuffled.
        """
        pool = list(self._decoys)
        if count and count > 0:
            pool = pool[:count]
        return pool


def decoy_pool(count: int = 0) -> list[str]:
    """Module-level decoy domain pool accessor.

    Args:
        count: Number of decoys to draw (all when 0 or negative).

    Returns:
        List of high-reputation decoy domains.
    """
    generator = DgaGenerator(seed_secret=DECOY_POOL_SEED, decoys=DECOY_DOMAINS)
    return generator.decoy_pool(count)


def domain_for_window(seed_secret: str, window_index: int, tld: str = DEFAULT_TLD) -> str:
    """Stateless single-domain helper.

    Args:
        seed_secret: Shared secret between operator and beacon.
        window_index: Rotation window index.
        tld: Top level domain suffix.

    Returns:
        The deterministic domain for that window.
    """
    generator = DgaGenerator(seed_secret=seed_secret, tld=tld)
    return generator.domain_for(window_index)


def generate_seed() -> str:
    """Generate a fresh DGA seed secret for operator distribution.

    Returns:
        A URL-safe random seed string.
    """
    return secrets.token_urlsafe(24)


__all__ = [
    "DECOY_DOMAINS",
    "DEFAULT_LABEL_ALPHABET",
    "DEFAULT_LABEL_LENGTH",
    "DEFAULT_TLD",
    "DEFAULT_WINDOW_SECONDS",
    "DgaGenerator",
    "decoy_pool",
    "domain_for_window",
    "generate_seed",
]
