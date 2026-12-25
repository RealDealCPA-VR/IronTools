#!/usr/bin/env bash
# Commit (and push) only the given tool directory, retrying around git lock contention.
# Usage: scripts/checkpoint.sh tools/<tool-dir> "commit subject" ["body"]
set -u
dir="$1"; subject="$2"; body="${3:-}"
cd "$(dirname "$0")/.."
msg="$subject"
[ -n "$body" ] && msg="$msg

$body"
msg="$msg

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
for i in $(seq 1 30); do
  if git add -- "$dir" 2>/dev/null && git commit -q -m "$msg" -- "$dir" 2>/tmp/ckpt_err_$$; then
    echo "committed: $subject"; break
  fi
  if grep -qi "nothing to commit\|no changes added" /tmp/ckpt_err_$$ 2>/dev/null; then echo "nothing to commit"; break; fi
  sleep $((RANDOM % 3 + 1))
done
for i in $(seq 1 30); do
  if git push -q origin main 2>/dev/null; then echo "pushed"; exit 0; fi
  sleep $((RANDOM % 4 + 1))
done
echo "push failed after retries (commit is local)"; exit 0
