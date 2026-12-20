# LazyOwn Vulnerability Disclosure Policy (VDP)

## Supported versions

| Version | Supported |
|---|---|
| 0.5.x (current release line) | Yes |
| Older 0.x releases | No |

Security fixes land on the current release line and are disclosed through the
repository security advisory feed.

## Scope

In scope:

- Core framework code, CLI, C2, MCP server and tool handlers in this
  repository.
- Install scripts, container definitions, release workflows and supply-chain
  configuration.
- Security-relevant defects in shipped detection rules and lab automation.

Out of scope:

- Third-party tools, addons or external exploits under `external/` unless the
  vulnerability is in LazyOwn's own integration code.
- Targets, credentials, payloads or data used in your own engagement.
- Social engineering, physical attacks, volumetric denial of service, or
  testing against systems you do not own or have written permission to test.
- Missing hardening headers or best-practice reports without a demonstrated
  security impact.

## How to report

Preferred: open a private GitHub Security Advisory at
<https://github.com/grisuno/LazyOwn/security/advisories/new>.

Alternative: email [security@lazyown.com](mailto:security@lazyown.com) with a
concise description, reproduction steps, affected version/commit and impact.
Do not include live secrets or third-party personal data.

Do not open a public issue, discussion or social-media post before a fix and
disclosure date are coordinated.

## What to expect

- Acknowledgement within 2 business days.
- Initial assessment and severity triage within 7 business days.
- Status updates at least every 14 days while a report is open.
- A coordinated fix and advisory; the default disclosure window is 90 days
  after acknowledgement, adjusted for severity and user safety.
- Credit in the advisory unless you ask to remain anonymous. No bug bounty is
  promised by this policy.

## Safe harbor

Good-faith research that follows this policy is authorized for testing on
your own installation or an isolated lab you control. We will not pursue
legal action for accidental, minor impact discovered during good-faith
research, provided you:

- avoid privacy violations, data destruction, service disruption and
  extortion;
- stop testing and report immediately if you encounter real user data or
  third-party systems;
- do not exploit a finding beyond the minimum needed to demonstrate it; and
- give us reasonable time to remediate before public disclosure.

This policy does not authorize testing against LazyOwn users, their targets or
any third-party service.

## Operational security note

LazyOwn is an offensive red-team framework. Reports about the framework's
defensive boundaries are welcome. Reports that only describe the intended
offensive behavior of the framework, or target a lab/by design, are not
vulnerabilities.

Thank you for helping keep LazyOwn safer for operators and defenders.
