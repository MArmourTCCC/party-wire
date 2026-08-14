# Security Policy

Party Wire is a self-hosted, single-tenant application meant to run on a private Asterisk box (for
example, a home Raspberry Pi). It has no built-in network listener of its own and no multi-user
accounts; its main external attack surface is the outbound HTTP calls it makes to fetch weather,
jokes, LibriVox metadata, podcast RSS feeds, and podcast/story media, plus the Asterisk AGI
interface used by phone calls.

## Reporting a vulnerability

Please **do not** open a public GitHub issue for security reports. Instead, use GitHub's private
reporting flow:

1. Go to the [Security tab](https://github.com/MArmourTCCC/party-wire/security) of this repository.
2. Click **"Report a vulnerability"** to open a private advisory.

Include what you found, how to reproduce it, and its potential impact. You should get an initial
response within a few days. There is no bug bounty; this is a personal project maintained on a
best-effort basis.

## Scope

Of particular interest:

- Anything that lets remote feed/API content (RSS titles, JokeAPI/LibriVox responses, HTTP
  redirects or headers) escape validation and reach a filesystem path, shell command, or SQL
  statement.
- Anything that lets a caller's DTMF input reach something other than the strictly validated
  digit/extension selectors in `partywire/podcast_agi.py`.
- Anything that could expose `config/secrets.yaml` contents or bypass the HTTPS/size/content-type
  checks on downloaded media and feeds.

Out of scope: the security of Asterisk itself, the host OS, or the underlying telephony hardware —
please report those upstream.
