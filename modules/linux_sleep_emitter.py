"""Native Linux sleep-mask emitter: generated C source, compile and probe.

The emitted program allocates a private heap page, fills it with a marker,
removes execute/write access while sleeping (mprotect PROT_NONE), then
restores access and decrypts the marker. The marker is the detection
surface for the bundled YARA rule.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

_MARKER = "LZ_SLEEP_MASK_V1"


def validate_delay(delay_ms: int) -> int:
    """Validate and return the sleep delay in milliseconds."""
    value = int(delay_ms)
    if value < 0 or value > 60000:
        raise ValueError("delay_ms must be between 0 and 60000")
    return value


def render_linux_sleep_mask(delay_ms: int = 100, key: int = 0x55) -> str:
    """Return C source implementing the Linux sleep-mask technique."""
    delay = validate_delay(delay_ms)
    key_byte = int(key) & 0xFF
    return f"""#define _GNU_SOURCE
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>

#define LZ_PAGE 4096
#define LZ_DELAY_MS {delay}
#define LZ_KEY 0x{key_byte:02x}
#define LZ_MARKER "{_MARKER}"

static void xor_page(unsigned char *page, size_t len, unsigned char key) {{
    for (size_t i = 0; i < len; i++) page[i] ^= key;
}}

int main(void) {{
    unsigned char *page = mmap(NULL, LZ_PAGE, PROT_READ | PROT_WRITE,
                               MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (page == MAP_FAILED) return 2;
    memset(page, 0, LZ_PAGE);
    memcpy(page, LZ_MARKER, strlen(LZ_MARKER));
    xor_page(page, LZ_PAGE, LZ_KEY);
    if (mprotect(page, LZ_PAGE, PROT_NONE) != 0) return 3;
    struct timespec req = {{ LZ_DELAY_MS / 1000, (LZ_DELAY_MS % 1000) * 1000000L }};
    nanosleep(&req, NULL);
    if (mprotect(page, LZ_PAGE, PROT_READ | PROT_WRITE) != 0) return 4;
    xor_page(page, LZ_PAGE, LZ_KEY);
    int ok = strncmp((const char *)page, LZ_MARKER, strlen(LZ_MARKER)) == 0;
    munmap(page, LZ_PAGE);
    return ok ? 0 : 5;
}}
"""


def compile_and_run(delay_ms: int = 20, workdir: Path | None = None) -> dict[str, object]:
    """Compile and execute the emitted program with gcc when available."""
    gcc = shutil.which("gcc")
    if gcc is None:
        return {"status": "skipped", "reason": "gcc not installed"}
    root = Path(workdir) if workdir is not None else Path("/tmp")
    source = root / "lz_linux_sleep_mask.c"
    binary = root / "lz_linux_sleep_mask"
    source.write_text(render_linux_sleep_mask(delay_ms=delay_ms), encoding="utf-8")
    compiled = subprocess.run(
        [gcc, "-O2", "-Wall", "-Wextra", str(source), "-o", str(binary)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if compiled.returncode != 0:
        return {"status": "compile_failed", "stderr": compiled.stderr[:400]}
    ran = subprocess.run([str(binary)], capture_output=True, text=True, timeout=10, check=False)
    return {
        "status": "ok" if ran.returncode == 0 else "run_failed",
        "returncode": ran.returncode,
        "source": str(source),
    }


__all__ = ["render_linux_sleep_mask", "compile_and_run", "validate_delay"]
