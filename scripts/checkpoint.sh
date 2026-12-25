#!/usr/bin/env bash
# Commit (and push) only the given path, retrying around git lock contention.
# Usage: scripts/checkpoint.sh <path> "commit subject" ["body"]
set -uo pipefail

if [ "$#" -lt 2 ]; then
  echo "Usage: $0 <path> \"commit subject\" [\"body\"]" >&2
  exit 2
fi

dir="$1"
subject="$2"
body="${3:-}"

repo_root="$(cd "$(dirname "$0")/.." && pwd)" || exit 1
cd "$repo_root" || exit 1

if [ ! -e "$dir" ] && [ -z "$(git ls-files -- "$dir")" ]; then
  echo "error: path not found: $dir" >&2
  exit 2
fi

msg="$subject"
if [ -n "$body" ]; then
  msg="$msg

$body"
fi

errfile="$(mktemp "${TMPDIR:-/tmp}/irontools-ckpt.XXXXXX")" || exit 1
trap 'rm -f "$errfile"' EXIT

committed=0
nothing=0
for _ in $(seq 1 30); do
  if git add -- "$dir" >"$errfile" 2>&1 && git commit -q -m "$msg" -- "$dir" >"$errfile" 2>&1; then
    echo "committed: $subject"
    committed=1
    break
  fi
  if grep -Eqi 'nothing to commit|no changes added' "$errfile" 2>/dev/null; then
    echo "nothing to commit"
    nothing=1
    break
  fi
  sleep $((RANDOM % 3 + 1))
done

if [ "$nothing" -eq 1 ]; then
  exit 0
fi

if [ "$committed" -ne 1 ]; then
  echo "error: commit failed after retries:" >&2
  cat "$errfile" >&2
  exit 1
fi

branch="$(git rev-parse --abbrev-ref HEAD)"
if [ "$branch" = "HEAD" ]; then
  echo "error: detached HEAD; skipping push (commit is local)" >&2
  exit 1
fi

for _ in $(seq 1 30); do
  if git push -q origin "$branch" 2>"$errfile"; then
    echo "pushed ($branch)"
    exit 0
  fi
  sleep $((RANDOM % 4 + 1))
done

echo "error: push to origin/$branch failed after retries (commit is local):" >&2
cat "$errfile" >&2
exit 1
