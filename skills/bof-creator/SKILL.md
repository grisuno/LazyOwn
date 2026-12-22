---
name: bof-creator
description: "Create a working Beacon Object File (BOF) from a GitHub URL or an idea in one shot. Knows the CRT-less C contract for Windows COFF (x86_64-w64-mingw32-gcc, beacon client) and Linux ELF (gcc -nostdlib, BlackSandBeacon client): the go(args, alen) entrypoint, Beacon API, loader symbol tables and limits, argument wire format, compile-and-verify checks, and the bofs/<name>.yaml delivery contract."
trigger: /bof-creator
---

# /bof-creator

A BOF is a position-independent object the beacon loads into its own process at
runtime: no new process, no shell, no interpreter, no disk. Two loaders exist in
LazyOwn:

- **Windows COFF** (`client: beacon`): `COFFLoader3.c` in `external/.exploit/beacon`
  maps sections, applies x64 relocations and resolves imports by DJB2 hash.
- **Linux ELF** (`client: blacksandbeacon`): the `RunELF` loader in
  `external/.exploit/blacksandbeacon/include/beacon_common.c` maps a PIC ELF
  object with W^X trampolines and 16-byte stack alignment.

Both speak the same C contract: one exported entrypoint `void go(char *args, int alen);`
that runs with the beacon's privileges and reports only through the Beacon API.
No CRT, no `main()`, no libc on Linux, no direct Win32 call on Windows unless the
symbol is in the loader table.

Given a GitHub URL or an idea, produce on the first try: the BOF source file(s),
the build wiring, and `bofs/<name>.yaml`. No iteration: fetch facts, pick the
platform, write the CRT-less C, compile, inspect symbols, validate the YAML.

## Usage

```
/bof-creator https://github.com/user/repo
/bof-creator list world-writable files owned by root and report them
/bof-creator both: desktop-style screen viewer
```

## Step 0 - Define the BOF before writing C

Answer these first; they decide everything downstream:

| Question | Drives |
|---|---|
| Windows, Linux, or both? | client, compiler, headers, YAML `platform` |
| One capability or a `mode` argument? | `go` argument parser shape |
| Which args, required vs optional? | YAML `required_args` / `optional_args`, guards |
| Text output or binary stream? | `BeaconPrintf` vs `BeaconOutput` |
| MITRE technique and category? | YAML `mitre_technique`, `category` |
| Does it need a symbol the loader does not expose? | Windows: loader table change; Linux: `dlsym` |

A cross-platform BOF is a **pair**: one source per platform sharing the same
operator contract and argument names, and two YAML files with distinct names
(e.g. `desktop_vnc` for Windows, `desktop_vnc_linux` for Linux). Staging is keyed
by BOF name, so the names must never collide.

## Step 1 - Fetch repo facts (GitHub input only)

```bash
REPO=user/repo
curl -fsSL "https://api.github.com/repos/$REPO" | python3 -c "import json,sys; m=json.load(sys.stdin); print(m['name'], '|', m['owner']['login'], '|', m['language'], '|', (m['description'] or '')[:200])"
curl -fsSL "https://api.github.com/repos/$REPO/contents/" | python3 -c "import json,sys; print([e['name'] for e in json.load(sys.stdin)])"
curl -fsSL "https://raw.githubusercontent.com/$REPO/HEAD/README.md" | head -c 4000
```

You need: what the tool does, the core syscalls / APIs it uses, whether it is a
Cobalt Strike BOF already (`#include "beacon.h"`, `BeaconPrintf`), and which
platform it targets. For an idea input, skip this step and derive the same facts
from Step 0.

## Step 2 - Pick the archetype

| # | Archetype | client | Compiler | Reference BOF |
|---|---|---|---|---|
| A | Windows COFF: file, registry, process, token, service | `beacon` | `x86_64-w64-mingw32-gcc` | `external/.exploit/beacon/bof/whoami` |
| B | Windows COFF: Winsock / GDI / threads | `beacon` | `x86_64-w64-mingw32-gcc` | `external/.exploit/beacon/bof/desktop_vnc` |
| C | Linux ELF: `/proc`, `/etc`, filesystem, users | `blacksandbeacon` | `gcc -nostdlib` | `external/.exploit/blacksandbeacon/bof/{cat,userenum,whoami}` |
| D | Linux ELF: sockets, X11 via `dlopen`/`dlsym` | `blacksandbeacon` | `gcc -nostdlib` | `external/.exploit/blacksandbeacon/bof/desktop_vnc` |
| E | Cross-platform pair | both | both | `bofs/desktop_vnc.yaml` + `bofs/desktop_vnc_linux.yaml` |
| F | Port of an existing Windows BOF to Linux | `blacksandbeacon` | `gcc -nostdlib` | `docs/beacons-linux-bof.md` |
| G | Suite of several BOFs packaged by one lazyaddon | `beacon` | `x86_64-w64-mingw32-gcc` | `lazyaddons/probofs.yaml` + `bofs/probofs_*.yaml` |

## Step 3 - The BOF contract (both platforms)

```c
void go(char *args, int alen);
```

Rules that the loaders enforce or that silently break:

1. **Exactly one exported entrypoint `go`**, global (never `static`). No `main`.
2. **Return, never terminate the beacon.** Linux has no libc; `exit` is in the
   loader table but calling it kills the beacon process. Windows: no
   `ExitProcess` unless the capability is explicitly "kill the beacon".
3. **`args` is raw bytes, `alen` is `int`.** The loader passes the operator text
   after the BOF URL verbatim; there is no automatic serialisation.
   - Guard before touching args: `!args || alen <= 0` means "no args" (Linux may
     pass a negative `alen`; Windows passes `""`/0). Return only when the
     capability requires an argument; otherwise run the no-arg path.
   - String-shaped args are NUL-terminated; binary payloads are not. Never treat
     binary args as a string.
4. **Output only through the Beacon API.**
   - `BeaconPrintf(CALLBACK_OUTPUT, fmt, ...)` for text.
   - `BeaconOutput(CALLBACK_OUTPUT, data, len)` for raw/binary chunks (`len` may
     be 0 for a NUL-terminated string).
   - `CALLBACK_ERROR` for failures. Output accumulates in the beacon's buffer:
     keep total output bounded (Linux default 64 KiB, raise `bof.output_buffer_size`
     in the beacon config for large streams; Windows beacon response buffer is 1 MiB).
5. **No CRT.** No `printf`, `malloc`, `strlen`, `memcpy`, `exit`, `fopen`, C++
   exceptions, or static initialisers that need a runtime. Linux: use the syscall
   wrappers and `bsf_*` helpers. Windows: use `__imp_*` Win32 thunks and the
   Beacon API.
6. **Keep the object small.** Linux trampoline cache and relocation windows are
   finite: stay under a few hundred KB.

## Step 4 - Windows COFF (client: beacon)

### Headers and imports

Include `<windows.h>` and use the local beacon header
`external/.exploit/beacon/bof/beacon.h` (or declare the API yourself):

```c
#include <windows.h>

#define CALLBACK_OUTPUT 0x0
#define CALLBACK_ERROR  0x0D

extern void BeaconPrintf(int type, const char *fmt, ...);
extern void BeaconOutput(int type, const char *data, int len);
extern PVOID __imp_GetTickCount64;

void go(char *args, int alen)
{
    ULONGLONG tick = ((ULONGLONG(WINAPI *)(void))__imp_GetTickCount64)();
    BeaconPrintf(CALLBACK_OUTPUT, "[demo] args=%.*s tick=%llu\n",
                 alen > 0 ? alen : 0, args ? args : "", tick);
}
```

- **Always call Win32 through `extern PVOID __imp_FunctionName;`** cast to the
  real prototype. Never call `GetModuleHandleA()` directly: the loader patches
  `__imp_*` thunk relocations, not the import library symbol.
- The loader resolves symbols by DJB2 hash from `g_symbol_table[]` in
  `COFFLoader3.c`. Both `__imp_X` and plain `X` entries exist for many functions,
  and `KERNEL32$` / `OLE32$` / `OLEAUT32$` prefixes are stripped before hashing.
- **If the symbol you need is missing** (check `grep -n "__imp_YourApi" external/.exploit/beacon/COFFLoader3.c`):
  either resolve it at runtime through `__imp_LoadLibraryA` + `__imp_GetProcAddress`,
  or add it to `imp_functions` in `external/.exploit/beacon/generate_hashs.py`
  and regenerate the loader + rebuild the beacon. A loader change is a beacon
  change, not a BOF-only change: say so explicitly.
- Do not use MSVC `#pragma comment(linker, ...)`, SEH (`__try`/`__except`), or
  C++ exceptions.

### Compile

```bash
x86_64-w64-mingw32-gcc -c -fPIC -O2 -fno-stack-protector -nostdlib -fno-builtin \
  -masm=intel -fno-asynchronous-unwind-tables bof.c -o bof.x64.o
```

Minimum that must stay: `-c -fPIC -O2 -fno-stack-protector`. The probofs suite
uses `-c -fno-stack-protector -s -O2 -masm=intel`.

### Verify

```bash
x86_64-w64-mingw32-nm bof.x64.o | grep -E ' T | U '
x86_64-w64-mingw32-objdump -r bof.x64.o
```

- `go` must be a defined global (`T go`).
- Every `U` symbol must be an `__imp_*` name present in `g_symbol_table[]`
  (or resolved dynamically inside the BOF). `.refptr.__imp_X` comdat sections
  are normal mingw output for `extern PVOID __imp_X;`.
- Relocation types must be supported: `ADDR64`, `ADDR32`, `ADDR32NB`, `REL32`,
  `REL32_1..5`. `SECTION`, `SECREL`, `SECREL7`, `TOKEN`, `SREL32`, `PAIR`,
  `SSPAN32` are not implemented: avoid constructs that emit them.

### Windows pitfalls

- **Stack frames over one page emit `___chkstk_ms`**, an undefined libgcc helper
  the loader cannot resolve. Keep total locals under ~4 KiB, or use static /
  global buffers, or `VirtualAlloc` through its `__imp_*` thunk.
- String literals for DLL names are an EDR signature: build names in stack
  buffers (`char k32[] = {'k','e','r','n','e','l','3','2','.','d','l','l',0};`).
- The stack is 16-byte aligned by the loader before `go`; do not write inline
  assembly that breaks that assumption.
- Object files are COFF x64 only: no x86, no ARM.

## Step 5 - Linux ELF (client: blacksandbeacon)

### Headers and libc substitute

Include the local headers (compile with `-I bof/include` from the checkout):

```c
#include "beacon_api.h"
#include "syscalls.h"

void go(char *args, int alen)
{
    (void)args;
    if (alen < 0)
        alen = 0;

    long uid = syscall1(SYS_geteuid, 0);
    BeaconPrintf(CALLBACK_OUTPUT, "[demo] euid=%ld alen=%d\n", uid, alen);
    BeaconOutput(CALLBACK_OUTPUT, "demo", 4);
}
```

- `syscalls.h` provides `syscall0..syscall4`, `SYS_*` numbers, `AT_FDCWD`, and
  `bsf_strlen` / `bsf_strcmp` / `bsf_memcmp`. Add a wrapper there if a syscall is
  missing (keep it in the shared header, not in the BOF).
- **Loader-resolved symbols** (exact list from `beacon_common.c`): `printf`,
  `strlen`, `memcpy`, `memset`, `exit`, `dlsym`, `dlerror`, `dlopen`, `dlclose`,
  `write`, `mmap`, `munmap`, `BeaconPrintf`, `BeaconOutput`, `socket`, `connect`,
  `inet_addr`, `htons`, `send`, `recv`, `close`, `getaddrinfo`, `freeaddrinfo`.
- Anything else must be defined inside the BOF or resolved at runtime:
  `extern void *dlsym(void *, const char *);` then `dlsym((void *)0, "name")`
  (see the desktop BOF, which resolves libc and X11 that way).

### Compile

```bash
gcc -c -fPIC -nostdlib -m64 -O2 -Wall -Wextra -fno-builtin \
  -I bof/include bof/<name>/bof.c -o build/bof/<name>.x64.o
```

Flags that must stay: `-c -fPIC -nostdlib -m64`.

### Verify

```bash
nm build/bof/<name>.x64.o | grep -E ' T | U '
```

Expect `T go`, `U BeaconPrintf` / `U BeaconOutput` (only what you use), and no
libc leaks. Forbidden undefined symbols: `printf`, `puts`, `fprintf`, `exit`,
`malloc`, `free`, `strlen`, `strcmp`, `memcpy`.

### Wire the BOF into the BlackSandBeacon checkout

`external/.exploit/blacksandbeacon/Makefile`:

```
BOFS = whoami is_sudo cat userenum suid_enum desktop_vnc <name>
bof-<name>: $(BOF_OUT)/<name>.x64.o
```

and add `<name>` to the `BOFS` list in
`external/.exploit/blacksandbeacon/tests/test_bof_compile.py`.

### Linux pitfalls

- `alen < 0` means no args; check it.
- `args` is NUL-terminated for string args only; binary payloads are not.
- Large BOFs hit trampoline/relocation limits: keep it small.
- The BOF runs **forked** with the output buffer in shared memory: never expect
  to mutate the beacon's state, and always flush output through the Beacon API.
- Do not use `exit()`; return instead.

## Step 6 - Argument parsing

Wire format: `bof_run <name> <beacon_id> arg1,arg2` becomes
`bof:https://<lhost>:<c2_port>/bof/<name> arg1,arg2`; everything after the first
space is the `args` buffer. Tokens are joined with commas, so a BOF that wants
several args parses commas itself.

Portable splitter (no libc):

```c
static int next_token(char **cursor, char *end, char *out, int outsz)
{
    char *p = *cursor;
    int n = 0;
    while (p < end && *p == ',')
        p++;
    if (p >= end)
        return -1;
    while (p < end && *p != ',' && n < outsz - 1)
        out[n++] = *p++;
    out[n] = '\0';
    if (p < end && *p == ',')
        p++;
    *cursor = p;
    return n;
}
```

On Windows you may instead use the CS-style `datap` API
(`BeaconDataParse` / `BeaconDataInt` / `BeaconDataExtract`). Note the LazyOwn
beacon passes the raw comma string: `BeaconDataParse` only switches to the
length-prefixed format when the first 4 bytes are an `int32` equal to `size - 4`,
so use `datap` only when you control the packing, otherwise parse manually.

Always guard: missing token, empty token, oversized token, `alen <= 0`.

## Step 7 - Write `bofs/<name>.yaml`

```yaml
name: shortname
description: >-
  One-line capability. Document required args and the output shape.
author: LazyOwn RedTeam
url: https://github.com/user/repo
source_file: bof/<name>/bof.c   # source path inside the url repo
client: beacon                 # beacon (Windows COFF) | blacksandbeacon (Linux ELF)
platform: windows             # windows for beacon, linux for blacksandbeacon
category: reconnaissance      # reconnaissance|enumeration|credential_access|persistence|execution|collection|privilege_escalation
client_artifact: bof/<name>/<name>.x64.o   # relative to the client addon install_path; Linux: build/bof/<name>.x64.o
required_args: []
optional_args: []
mitre_technique: T1082
enabled: true
```

Validation contract (`modules/bof_admin.py` `validate_bof`, file must stay
under 50 000 bytes):

- `name` matches `^[a-z0-9][a-z0-9_-]{0,63}$` and equals the filename stem.
- Required fields: `name description author url source_file client platform`.
- `client` is `beacon` or `blacksandbeacon`; `platform` must match
  (`beacon` -> `windows`, `blacksandbeacon` -> `linux`).
- `category` from the seven above; `mitre_technique` matches `^T\d{4}(\.\d{3})?$`.
- `client_artifact` is repository-relative inside the client checkout: forward
  slashes only, no leading `/`, no `..`.
- `required_args` / `optional_args` are lists of strings (documentation shown by
  `bof_info`; the BOF must still guard missing args itself).
- `enabled: false` keeps the YAML on disk but out of the served catalog.
  Optional extras understood by the catalog loader: `sha256`,
  `min_beacon_version`, `dependencies`.

`client_artifact` is resolved against the client lazyaddon `tool.install_path`
(`external/.exploit/beacon` or `external/.exploit/blacksandbeacon`), with
fallbacks to `build/bof/<name>.x64.o` and a repository-wide search. Set it
explicitly anyway.

## Step 8 - Build, stage, run

```bash
# Windows: build inside the beacon checkout
cd external/.exploit/beacon/bof/<name> && x86_64-w64-mingw32-gcc -c -fPIC -O2 \
  -fno-stack-protector bof.c -o <name>.x64.o

# Linux: build through the project Makefile
cd external/.exploit/blacksandbeacon && make bof-<name>
```

Inside the LazyOwn shell (a live beacon is required):

```
bof_catalog
bof_stage <name>
bof_run <name> <beacon_client_id> [args...] [--wait 30]
bof_results <beacon_client_id>
```

From a lazymode script (or any SDK caller) the same flow is available on
the facade, with `run` scope-checked against the beacon client id:

```python
rows = lazy.bof.catalog("whoami", platform="linux")
path = lazy.bof.stage("<name>")
outcome = lazy.bof.run("<name>", "<beacon_client_id>", args=["arg1"], wait=30)
records = lazy.bof.results("<beacon_client_id>")
result = {"catalog": rows, "staged": path, "outcome": outcome, "records": records}
```

A suite (archetype G) is packaged like probofs: one lazyaddon that clones,
cross-compiles and stages every object, plus one YAML per BOF
(`lazyaddons/probofs.yaml`, `bofs/probofs_*.yaml`, `scripts/stage_probofs_bofs.sh`).
Validate only in the gyms (`chains/gym_metasploitable_ms2_beacon_bofs.yaml`,
`chains/gym_winbox_desktop_vnc.yaml`), never against anything outside the lab.

## Step 9 - Self-check (run before writing)

```bash
# YAML contract
python3 -c "from modules.bof_admin import load_bof, validate_bof; e=validate_bof(load_bof('bofs/<name>.yaml')); print(e or 'OK')"

# Registry / delivery regressions
python3 -m pytest tests/test_bof_registry.py tests/test_bof_delivery.py -q

# Linux object (run from external/.exploit/blacksandbeacon)
gcc -c -fPIC -nostdlib -m64 -O2 -Wall -Wextra -fno-builtin -I bof/include bof/<name>/bof.c -o /tmp/<name>.x64.o
nm /tmp/<name>.x64.o | grep -E ' T | U '

# Windows object
x86_64-w64-mingw32-gcc -c -fPIC -O2 -fno-stack-protector -nostdlib -fno-builtin -masm=intel -fno-asynchronous-unwind-tables bof.c -o /tmp/<name>.x64.o
x86_64-w64-mingw32-nm /tmp/<name>.x64.o | grep -E ' T | U '
x86_64-w64-mingw32-objdump -r /tmp/<name>.x64.o
```

Manual assertions, all must hold:

1. `go` is the only exported entrypoint; no `main`.
2. No CRT references (Linux: forbidden UND list; Windows: every UND is a
   resolvable `__imp_*` or defined in the BOF).
3. Every Windows import exists in `g_symbol_table[]` or is resolved dynamically.
4. No `___chkstk_ms` (Windows) and no relocation type outside the supported set.
5. Args guarded (`!args`, `alen <= 0`, token bounds); output bounded.
6. YAML validates clean and `client_artifact` exists after the build.
7. `client`/`platform` coherent; name unique across `bofs/`.
8. Output only through `BeaconPrintf`/`BeaconOutput`; no `exit`/`ExitProcess`
   unless the capability says so.
9. Object size sane (well under a few hundred KB).
10. Description documents args, platform and the loader that delivers it.

## Step 10 - Write and register

Write the source into the client checkout (`external/.exploit/beacon/bof/<name>/`
or `external/.exploit/blacksandbeacon/bof/<name>/`), the YAML into
`bofs/<name>.yaml`, then in the LazyOwn shell run `bof_catalog` (or restart) and
confirm with `bof_info <name>` and `bof_stage <name>`.

## Porting notes

- **Windows BOF -> Linux**: keep `go(args, alen)` and the datap API; replace
  Win32 calls with syscalls or libc-via-`dlsym`; replace `__imp_*` calls with
  direct functions; do not include `<windows.h>`.
- **Cobalt Strike BOF -> LazyOwn**: keep the logic, replace the CS `beacon.h`
  with the local header, convert direct Win32 calls to `__imp_*` thunks, and
  normalize MSVC-isms for mingw (no `#pragma comment`, no SEH, no MSVC
  intrinsics).
- **Linux -> Windows**: replace syscalls with `__imp_*` Win32 equivalents,
  re-parse args (no negative `alen` signal on Windows), and rebuild the YAML with
  a `_win` suffix so the two BOF names never collide.

## Reference implementations

| Need | Read |
|---|---|
| Linux authoring guide (contract, build, pitfalls) | `external/.exploit/blacksandbeacon/docs/BOF_AUTHORING.md` |
| Windows loader internals and symbol table | `external/.exploit/beacon/COFFLoader3.c`, `external/.exploit/beacon/generate_hashs.py` |
| Windows BOF authoring section | `external/.exploit/beacon/README.md` ("How to Create Your Own BOFs") |
| Linux loader + symbol table | `external/.exploit/blacksandbeacon/include/beacon_common.c` |
| Delivery contract and catalog | `bofs/README.md`, `modules/bof_admin.py`, `modules/bof_registry.py`, `modules/bof_delivery.py` |
| Porting Windows BOF to Linux | `docs/beacons-linux-bof.md` |
| Minimal Linux BOFs | `external/.exploit/blacksandbeacon/bof/whoami/bof.c`, `.../bof/cat/bof.c` |
| Parsing `/etc` without libc | `external/.exploit/blacksandbeacon/bof/userenum/bof.c` |
| Complex Linux BOF (`dlopen`/`dlsym`, sockets, fork) | `external/.exploit/blacksandbeacon/bof/desktop_vnc/bof.c` |
| Minimal Windows BOF | `external/.exploit/beacon/bof/whoami/whoami.c` |
| Windows `__imp_*` import style | `external/.exploit/beacon/bof/test/getenv.c` |
| Complex Windows BOF (Winsock, GDI, thread) | `external/.exploit/beacon/bof/desktop_vnc/desktop_vnc.c` |
| Suite packaging | `lazyaddons/probofs.yaml`, `scripts/stage_probofs_bofs.sh` |
