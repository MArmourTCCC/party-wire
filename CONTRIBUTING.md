# Contributing to Party Wire

Thanks for considering a contribution. Party Wire is a small, opinionated framework, so the goal of
this guide is to keep changes consistent with its existing shape rather than to gatekeep.

## Getting set up

```bash
git clone https://github.com/MArmourTCCC/party-wire.git
cd party-wire
python3 -m venv venv
venv/bin/pip install -r requirements-dev.txt
```

## Running tests

```bash
venv/bin/python -m pytest
```

Tests never call live APIs (weather, JokeAPI, LibriVox, or podcast RSS feeds) and never require
`sox`, `ffmpeg`, `espeak-ng`, or a Piper voice model to be installed; external processes are
replaced with fakes. If a change needs a new external dependency in tests, prefer a fake/stub over
requiring the real binary, matching the existing style in `tests/test_audio.py` and
`tests/test_tts.py`. All pull requests run this same suite in CI across the supported Python
versions.

## Coding conventions

- Match the existing style: dataclasses for records, small pure functions for parsing/formatting,
  and strict regex validation for anything that becomes a filename or Asterisk playback path.
- Keep the call-time rule intact: a live telephone call must never perform network access, TTS
  generation, or media transcoding. That work belongs in `refresh()`/`maintain()` paths, not in the
  AGI adapters (`partywire/*_agi.py`), which are read-only, fast, and read only the configuration
  fields they strictly need.
- New services should preserve the README's call-time design: prepare remote content and generated
  audio ahead of time, then keep live Asterisk selection local and fast.
- Validate configuration eagerly (raise `ConfigurationError` with a specific, actionable message)
  rather than failing later at call time.
- Don't add abstractions, config flags, or fallbacks for cases the project doesn't need yet.

## Pull requests

- Keep PRs focused; unrelated cleanup makes review harder.
- Add or update tests for behavior changes. A PR that changes selection, caching, or dialplan logic
  without a test covering the change will likely be asked to add one.
- Update `README.md` when you change configuration keys, CLI commands, or dialplan behavior — it's
  the primary reference for deploying this project and tends to drift quickly otherwise.
- Describe *why* the change is needed, not just what changed.

## Reporting bugs

Open a GitHub issue with:

- What you expected vs. what happened.
- The relevant `services.yaml` section (with secrets/coordinates redacted).
- Log output from `logs/partywire.log`, if applicable.

For security issues, see [SECURITY.md](SECURITY.md) instead of opening a public issue.
