# Security Policy

## Supported Versions

| Version | Supported |
| --- | --- |
| `0.1.x` | Yes |

Security fixes are released as patch updates on the active minor release line.

## Security Model & Built-In Defenses

IronTools is designed to inspect, verify, and test autonomous agents safely without pulling in third-party runtime dependencies. Every tool follows these core controls:

- **Subprocess execution & sandboxing**:
  - Commands are invoked with explicit `argv` lists rather than `shell=True` on untrusted input, with bounded timeouts and isolated temporary working directories (`environment-cloner`, `experiment-engine`, `skill-compiler`, `objective-verifier`).
  - `knowledge-compiler` applies ~45 static risk rules (`KC101–KC170`) and refuses high-risk commands unless explicitly opted in; `exception-engine` remediation runbooks and `knowledge-compiler` executors default to dry-run or sandboxed modes.
- **HTTP client hardening (live LLM providers)**:
  - Live HTTP providers in `model-profiler`, `skill-compiler`, and `workflow-distiller` install a custom `_NoRedirect` handler so `Authorization`, `x-api-key`, and `x-goog-api-key` headers are never forwarded across 3xx redirects.
  - Request URLs, credentials in netlocs, sensitive query parameters (`key`, `api_key`, `token`, `secret`), and sensitive headers are sanitized before logging or raising errors, and all network calls enforce explicit timeouts.
- **Local Web Dashboard confinement (`irontools ui`)**:
  - Binds to `127.0.0.1` by default and exposes read-only JSON/HTML routes.
  - Emits strict response headers (`Content-Security-Policy` with `default-src 'self'` and `frame-ancestors 'none'`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store` for API routes).
  - Confines every workspace path query with `Path.resolve().is_relative_to(workspace)` and walks directories with `followlinks=False`, skipping symlinks to block path traversal.
- **CDP WebSocket client bounds (`gui-mapper`)**:
  - The pure-stdlib RFC 6455 client validates `Sec-WebSocket-Accept`, enforces explicit header (`_MAX_HEADER_BYTES = 65536`) and frame payload (`_MAX_FRAME_BYTES = 64 MiB`) bounds, applies socket timeouts, and guarantees socket cleanup on error.
- **Secret redaction**:
  - `flight-recorder` applies deterministic pattern and key-name redaction (`Redactor`) by default across live recordings and all 6 trace importers (API keys for OpenAI, Anthropic, Google, AWS, GitHub, Slack, and Stripe; JWTs; bearer tokens; basic-auth URLs; private key blocks; and password/secret assignments).
  - `state-inspector` masks sensitive environment variables by default in snapshots and diffs.

## Reporting a Vulnerability

**Please do not report security vulnerabilities through public GitHub issues or pull requests.**

Instead, report vulnerabilities privately via GitHub Security Advisories:

- **Private disclosure form**: <https://github.com/RealDealCPA-VR/IronTools/security/advisories/new>

Please include:

1. Affected package(s), tool(s), or module path(s).
2. IronTools version, Python version, and operating system.
3. Minimal reproduction steps or proof-of-concept input.
4. Impact assessment and any suggested mitigation.

### What to Expect

- **Acknowledgement**: within 3 business days of receiving a report.
- **Triage & fix**: we will confirm scope, work with you on a patch and regression test, and coordinate a release advisory once a fix is ready.
