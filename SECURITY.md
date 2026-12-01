# Security Policy

## Reporting a Vulnerability

If you believe you have found a security issue in GuXun, please report it privately through [GitHub Security Advisories](https://github.com/enred233/guxun/security/advisories/new).

Do not open a public issue or pull request for an unfixed vulnerability, and do not attach logs that contain access tokens, API keys, or `.env` files. We will acknowledge reports as soon as we can and work on a fix before any disclosure.

## Self-Hosting Recommendations

GuXun is designed to run on a machine you control. A few practices go a long way:

- **Always set `API_TOKEN`.** Leave it empty only on a tightly trusted loopback-only experiment. With a token configured, every route except `GET /`, `HEAD /`, `/v1/health` and CORS preflight requires the `X-Api-Token` header (or a `token` query parameter). Use a long, random value and enter the same token in the Android app.
- **Do not expose the API as raw HTTP on the public internet.** Prefer a private overlay such as Tailscale or another VPN, or put the service behind HTTPS (a reverse proxy with a real certificate). Plain HTTP is acceptable on a trusted LAN or tailnet; it is not a good way to carry a token across an untrusted network.
- **Never commit `.env`, key files, or database dumps.** The templates [`.env.example`](.env.example) and [`backend/.env.example`](backend/.env.example) are the only environment files that belong in git. Rotate a credential if it may have been copied into a ticket, chat, or screenshot.
- **Do not distribute personal APKs.** The public build leaves the bundled server URL, candidate list, and access token empty on purpose. If you create a private build that injects your own server or token through Gradle properties, keep that APK off public channels and treat it like a secret.
- **Limit what the process can do.** The Docker image and the systemd unit run as a dedicated non-root user. Keep the data volume and `.env` readable only by that account. Review `DISABLED_NEWS_SOURCES` and `DISABLED_QUOTE_PROVIDERS` if you want a smaller outbound footprint.
- **Bring your own LLM key, and cap spend.** Provider keys stay on the host (or in your orchestrator secret store), not in the app. Use the budget and rate-limit variables in `.env.example`, and still monitor the provider's own billing dashboard.

The built-in token in a custom APK, if you set one, is still extractable from the package. Application-level tokens are not a substitute for network isolation and TLS on an untrusted path.
