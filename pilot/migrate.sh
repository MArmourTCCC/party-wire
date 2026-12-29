#!/bin/bash
# Run as the owner of the temporary clone so only that user needs Git credentials.
set -euo pipefail
cd "$(dirname "$0")/.."
normal=/opt/partywire
clone=$(pwd -P)
test "$clone" = "$HOME/partywire-case-pilot"
test "$(git branch --show-current)" = pilot/rotary-case-files
test "$(git rev-parse HEAD)" = "$(git rev-parse origin/pilot/rotary-case-files)"
if [[ -n $(git status --porcelain --untracked-files=all) ]]; then
  echo "Save local pilot edits before continuing." >&2
  exit 1
fi
repo() {
  sudo git -c safe.directory="$normal" -C "$normal" "$@"
}
if [[ ${1:-} == cleanup ]]; then
  test "$(repo rev-parse HEAD)" = "$(git rev-parse HEAD)"
  sudo test -f "$normal/var/case/installed"
  sudo asterisk -rx 'core show channels count' | grep -E '^[[:space:]]*0 active channels'
  for ext in 610 611 612 613 614; do
    sudo asterisk -rx "dialplan show $ext@partywire-services" | grep -F "EAGI($normal/pilot/"
  done
  sudo python3 - <<'PY'
import pathlib, shutil, re
old = pathlib.Path("/opt/partywire-case")
new = pathlib.Path("/opt/partywire/var/case")
if old.exists():
    assert not old.is_symlink() and not old.is_mount()
    for path in pathlib.Path('/etc/asterisk').rglob('*.conf'):
        if b'/opt/partywire-case/' in path.read_bytes():
            raise SystemExit(f'Legacy reference in {path}')
    for p in old.iterdir():
        if p.name not in {'model','env','state','media','profiles.json','case.py','episodes.py','run','__pycache__'} and not re.fullmatch(r'(case\.py|run)\.\d+|[\w-]+\.ulaw',p.name):
            raise SystemExit(f'Unexpected file {p}. Review before removal.')
    for folder in ('state','media'):
        for path in (old/folder).iterdir():
            if not path.is_file() or not (new/folder/path.name).is_file():
                raise SystemExit(f'Unmigrated file {path}')
    assert (new/'profiles.json').read_bytes() == (old/'profiles.json').read_bytes()
    shutil.rmtree(old)
PY
  git diff --quiet
  git diff --cached --quiet
  test -z "$(git ls-files --others --exclude-standard)"
  test -z "$(git ls-files --others --ignored --exclude-standard | grep -vE '(^|/)__pycache__/[^/]+\.pyc$' || true)"
  test "$(git for-each-ref --format='%(refname)' refs/heads refs/stash)" = refs/heads/pilot/rotary-case-files
  cd "$HOME"
  rm -rf -- "$clone"
  echo "Legacy pilot removed. Use /opt/partywire."
  exit
fi
repo -c core.fileMode=false diff --quiet
repo diff --cached --quiet
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
git bundle create "$tmp/update.bundle" refs/heads/pilot/rotary-case-files
repo fetch "$tmp/update.bundle" refs/heads/pilot/rotary-case-files
test "$(repo rev-parse FETCH_HEAD)" = "$(git rev-parse HEAD)"
repo diff --exit-code HEAD FETCH_HEAD -- scripts/install.sh partywire/services/podcasts.py asterisk/extensions_partywire.conf
if [[ $(repo branch --show-current) != pilot/rotary-case-files ]]; then
  repo -c core.fileMode=false switch --no-overwrite-ignore -c pilot/rotary-case-files FETCH_HEAD
else
  repo merge --ff-only FETCH_HEAD
fi
test "$(repo rev-parse HEAD)" = "$(git rev-parse HEAD)"
sudo chmod 755 "$normal"/bin/partywire{,-joke-agi,-story-agi,-podcast-agi}
repo update-ref refs/remotes/origin/pilot/rotary-case-files "$(git rev-parse HEAD)"
repo config branch.pilot/rotary-case-files.remote origin
repo config branch.pilot/rotary-case-files.merge refs/heads/pilot/rotary-case-files
sudo bash "$normal/pilot/install.sh"
