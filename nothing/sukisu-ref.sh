#!/usr/bin/env bash
# Report the upstream ref for the revision actually integrated by setup.sh.
set -euo pipefail

repo=$1
requested=$2
susfs=$3

head=$(git -C "$repo" rev-parse HEAD)
if ! expected=$(git -C "$repo" rev-parse --verify --end-of-options "$requested^{commit}" 2>/dev/null) \
  || [[ "$head" != "$expected" ]]; then
  echo "SukiSU-Nova setup did not check out the requested revision: $requested" >&2
  exit 1
fi

branch=$(git -C "$repo" branch --show-current)
if [[ -z "$branch" ]]; then
  preferred=main
  [[ "$susfs" != true ]] || preferred=builtin
  mapfile -t branches < <(git -C "$repo" for-each-ref --contains HEAD \
    --format='%(refname:lstrip=3)' refs/remotes/origin | sed '/^HEAD$/d')
  exact=${requested#refs/remotes/}
  exact=${exact#origin/}
  for candidate in "$exact" "$preferred"; do
    if printf '%s\n' "${branches[@]}" | grep -Fxq -- "$candidate"; then
      branch=$candidate
      break
    fi
  done
  if [[ -z "$branch" && ${#branches[@]} -eq 1 ]]; then
    branch=${branches[0]}
  fi
fi

if [[ ! "$branch" =~ ^[A-Za-z0-9][A-Za-z0-9._/+\-]*$ ]]; then
  echo "Cannot determine SukiSU-Nova's upstream branch for $requested ($head)" >&2
  exit 1
fi
printf '%s\n' "$branch"
