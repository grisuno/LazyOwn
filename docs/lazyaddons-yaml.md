# LazyAddons YAML System

Extending the LazyOwn RedTeam Framework's capabilities has never been so easy, even for non-programmers, thanks to the LazyAddons system that allows for extending functionalities using YAML files.

Declarative command creation through YAML configuration files.

## File Structure
lazyaddons/
├── addon1.yaml
├── addon2.yaml
└── example.yaml


## 🛠️ Addon Definition

### Minimal Example
```yaml
name: "shortname"  # CLI command (do_shortname)
enabled: true
update: true        # opt in to git fast-forward updates
description: "Tool description for help system"

tool:
  name: "Full Tool Name"
  repo_url: "https://github.com/user/repo"
  install_path: "tools/toolname"
  execute_command: "python tool.py -u {url}"
```
Advanced Configuration
```yaml
params:
  - name: "url"
    required: true
    description: "Target URL"
    default: "http://localhost"

  - name: "threads"
    required: false
    default: 4
```
Features
Auto-Installation
Tools clone from Git when missing, and opted-in addons update with
`git pull --ff-only` when the install path is an existing worktree
inside this repository:

```bash
git clone <repo_url> <install_path>
```
Parameter Substitution
Replaces {param} in commands with values from:

- Command arguments

- Default values

- self.params

- Help Integration

help <command> displays the YAML description.

Template

```yaml
name: ""
enabled: true
description: ""

tool:
  name: ""
  repo_url: ""
  install_path: ""
  install_command: ""  # Optional
  execute_command: ""

params:
  - name: ""
    required: true/false
    default: ""
    description: ""
```
▶️ Usage
Place YAML files in lazyaddons/

Start your CLI application

Execute registered commands:

```bash
(Cmd) help your_command
(Cmd) your_command -args
```
## Native addon arguments (`{argN}`)

`core/addon_args.py` is the single home for runtime arguments and command
rendering. Its `extract_cli_args(tokens, declared)` and
`render_command(template, values)` helpers let any addon accept
`--arg1 v1 --arg2 v2` flags without declaring each one in YAML:

```sh
LazyOwn> lazy_addon mytool --arg1 10.10.10.5 --arg2 443
# renders execute_command with {arg1}=10.10.10.5, {arg2}=443
```

Resolution order for a placeholder value: explicit CLI flags, then the
addon YAML `args:` defaults block, then live `payload.json` params.
Unresolved `{argN}` tokens drop together with the preceding flag, so no
empty flag reaches the tool. All values are `shlex.quote`-d before shell
insertion; `tests/test_placeholder_coverage.py` exempts `argN` tokens from
the generic unresolved-placeholder check.

Delegating surfaces call the same helpers: `utils.replace_command_placeholders`,
`cli/command_registration.py` (`wrapper_yaml`), `cli/commands/lazyops.py`
(`lazy addon run`) and `poc_tui/plugin_loader.py` (`_replace_placeholders`).
The curated 360-row catalogue lives in `modules/data/command_catalog.yaml`;
`CommandCatalog._populate` is its only loader. Tests:
`tests/test_addon_args.py`, `tests/test_placeholder_coverage.py`.

## Embedded Python (`lazyexploit`)

A lazyaddon can carry Python source directly in a top-level `lazyexploit`
field. Use a YAML literal block scalar so quotes, triple quotes, `#`, braces,
backslashes and the rest of the Python subset stay literal:

```yaml
name: demo_exploit
description: Embedded Python probe for the target service.
enabled: true
os: linux
category: 03. Exploitation

lazyexploit: |
  import sys
  target = sys.argv[1] if len(sys.argv) > 1 else ""
  payload = """
  triple quotes and # are source text, not YAML syntax
  """
  print(f"probing {target}: {payload!r}")
```

The explicit mapping form is accepted for future extension:

```yaml
lazyexploit:
  language: python
  code: |
    print("embedded python")
```

At execution LazyOwn writes the source to a traceable script named
`sessions/lazyexploit/lazyaddon_<addon>_lazyexploit_<UTC timestamp>_<nonce>.py`
and runs `python3 <script> [target]`; when a target is supplied it is passed
as `sys.argv[1]`. A `sessions/lazyexploit/runs.jsonl` audit row records the
addon, YAML path and hash, script path and source hash, command, target,
duration, exit code and output hash. The script and audit ledger persist for
campaign review. The embedded code is not placeholder-rendered (safe for
Python braces and f-strings); read `payload.json` or use `sys.argv` instead.
Code is trusted operator code and executes with the operator's privileges.

When `lazyexploit` is present it takes precedence over `tool.execute_command`.
`tool.execute_command` remains required only when no `lazyexploit` is given.

## Updates

Every shipped addon declares `update: true`. Update one addon, a named
list, or the full catalogue:

```bash
lazy_addon update phantom2
lazy_addon update --all
lazy_addon update --all --dry-run
marketplace update-addons --dry-run
```

The updater never runs a shell, never follows `..` or absolute install
paths, refuses a dirty worktree, skips addons without `repo_url`, skips
paths that are not separate git worktrees and never pulls the LazyOwn
repository itself. Decisions land in `sessions/addon_updates.jsonl`.
Addons that are vendored, installed by a custom command or missing from
disk stay `update: true` and are reported as skipped with a reason.

## Addons as loop verbs

Every enabled addon is also a catalog verb (`addon:<name>`, phase mapped
from `category`, trigger tokens as keywords) that the autonomous loop can
propose once you turn it on:

```sh
LazyOwn> verb sync
LazyOwn> verb list addon
  [off] addon:adcs_attacks   phase=privesc  risk=safe  ADCS audit tool.
LazyOwn> verb on addon:adcs_attacks
[+] verb addon:adcs_attacks is now on
LazyOwn> verb off addon:adcs_attacks
[+] verb addon:adcs_attacks is now off
```

Dropping a new `*.yaml` into `lazyaddons/` is enough: `verb sync` lists it
the next time, and `lazy addon <name>` remains the explicit one-to-one
runner. Full loop context: [`docs/autonomous-loop.md`](autonomous-loop.md).

## Troubleshooting
Missing parameters: Verify required fields in YAML

Install failures: Check network/git access

Command errors: Validate execute_command syntax


Key features:
- Clean GitHub-flavored markdown
- Focused only on YAML addons
- Includes ready-to-use templates
- Documents the parameter substitution system
- Provides troubleshooting tips

Would you like me to add any specific examples or usage scenarios?

![LazyOwnGris3](https://github.com/user-attachments/assets/04f48e49-5d7f-4c3d-af6d-81d05dbdacbf)


LazyOwn on Reddit

Revolutionize Your Pentesting with LazyOwn: Automate the intrusion on Linux, MAC OSX, and Windows VICTIMS

<https://www.reddit.com/r/LazyOwn/>


<https://github.com/grisuno/LazyOwn/assets/1097185/eec9dbcc-88cb-4e47-924d-6dce2d42f79a>

Discover LazyOwn, the ultimate solution for automating the pentesting workflow to attack Linux, MacOSX and Windows systems. Our powerful tool simplifies pentesting, making it more efficient and effective. Watch this video to learn how LazyOwn can streamline your security assessments and enhance your cybersecurity toolkit.

```sh
LazyOwn> assign rhost 192.168.1.1
[SET] rhost set to 192.168.1.1
LazyOwn> run lazynmap
[INFO] Running Nmap scan on 192.168.1.1
...
```

LazyOwn is ideal for cybersecurity professionals seeking a centralized and automated solution for their pentesting needs, saving time and enhancing efficiency in identifying and exploiting vulnerabilities.

![Captura de pantalla 2024-05-22 021136](https://github.com/grisuno/LazyOwn/assets/1097185/9a348e76-d667-4526-bdef-863159ba452d)
