#!/usr/bin/env bash
set -euo pipefail

usage() {
  printf 'Usage: %s [--codex] [--t3 [--with-codex-rules]] [--with-hooks] [--with-heavy] [--with-op] [--with-kwin] [--with-emulator-gate] [--dry-run]\n' "$0"
}

with_codex=false
with_heavy=false
with_hooks=false
with_t3=false
with_codex_rules=false
with_op=false
with_kwin=false
with_emulator_gate=false
dry_run=false
for argument in "$@"; do
  case "$argument" in
    --codex) with_codex=true ;;
    --with-heavy) with_heavy=true ;;
    --with-hooks) with_hooks=true ;;
    --t3) with_t3=true; with_codex=true; with_hooks=true; with_heavy=true ;;
    --with-codex-rules) with_codex_rules=true ;;
    --with-op) with_op=true ;;
    --with-kwin) with_kwin=true ;;
    --with-emulator-gate) with_emulator_gate=true ;;
    --dry-run) dry_run=true ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; printf 'Unknown option: %s\n' "$argument" >&2; exit 2 ;;
  esac
done
if $with_codex_rules && ! $with_t3; then
  printf '%s\n' '--with-codex-rules requires --t3' >&2
  exit 2
fi

# Resolve script links without GNU-only readlink options.
source_path=${BASH_SOURCE[0]}
while [[ -L "$source_path" ]]; do
  source_dir=$(cd -P "$(dirname "$source_path")" && pwd)
  source_path=$(readlink "$source_path")
  [[ "$source_path" == /* ]] || source_path="$source_dir/$source_path"
done
repo_dir=$(cd -P "$(dirname "$source_path")" && pwd)

case "${HOME:-}" in
  /*) ;;
  *) printf 'HOME must be an absolute path.\n' >&2; exit 1 ;;
esac
home_dir=${HOME%/}
[[ -n "$home_dir" ]] || home_dir=/
if ! command -v python3 >/dev/null 2>&1; then
  printf 'Python 3 is required.\n' >&2
  exit 1
fi

sources=()
destinations=()
add_mapping() {
  sources+=("$repo_dir/$1")
  destinations+=("$home_dir/$2")
}

add_mapping instructions/CLAUDE.md .claude/CLAUDE.md
add_mapping instructions/AGENTS.md .claude/AGENTS.md
add_mapping instructions .claude/agent-instructions
# CLI workers and reviewers load these directly even without hook registration.
add_mapping hooks/agent_slot.py .claude/hooks/agent_slot.py
add_mapping hooks/orchestration_mode.py .claude/hooks/orchestration_mode.py
sources_check=("$repo_dir/instructions/modes/astra-led.md" "$repo_dir/instructions/modes/neon-led.md" \
               "$repo_dir/instructions/modes/orchestration.md")
for agent in scout worker designer advisor reviewer; do
  add_mapping "agents/$agent.md" ".claude/agents/$agent.md"
done

shopt -s nullglob
skill_files=("$repo_dir"/skills/*/SKILL.md)
if [[ ${#skill_files[@]} -eq 0 ]]; then
  printf 'No skills found in %s/skills.\n' "$repo_dir" >&2
  exit 1
fi
for skill_file in "${skill_files[@]}"; do
  skill_dir=${skill_file%/SKILL.md}
  skill_name=${skill_dir##*/}
  if [[ "$skill_name" == unslop ]]; then
    $with_codex && add_mapping skills/unslop .codex/skills/unslop
    continue
  fi
  add_mapping "skills/$skill_name" ".claude/skills/$skill_name"
  if $with_codex; then
    add_mapping "skills/$skill_name" ".agents/skills/$skill_name"
  fi
done
if $with_codex; then
  add_mapping instructions/AGENTS.md .codex/AGENTS.md
fi
if $with_heavy; then
  add_mapping bin/heavy .local/bin/heavy
fi
if $with_op; then
  add_mapping bin/op .local/bin/op
  add_mapping bin/vault-meta .local/bin/vault-meta
fi
if $with_kwin; then
  add_mapping config/kwin/agent-window-placement .local/share/kwin/scripts/agent-window-placement
  sources_check+=("$repo_dir/config/kwin/install.sh")
  for tool in kwriteconfig6 kreadconfig6 qdbus6; do
    if ! $dry_run && ! command -v "$tool" >/dev/null; then
      printf 'Missing KDE tool: %s\n' "$tool" >&2
      exit 1
    fi
  done
fi
if $with_t3; then
  add_mapping instructions/AGENTS.md .t3/codex-home/AGENTS.md
  # Antigravity (Neon) cuts each rule file at 24,000 bytes, so gemini_rules.py
  # writes the global rules to ~/.gemini in two parts after validation; Neon's
  # Stop hook rewrites them after edits. T3 runs it with its own GEMINI_HOME
  # under providers/, which links to them and to the shared skills.
  for gemini_home in "$home_dir"/.t3/userdata/providers/antigravity/*/; do
    for part in GEMINI.md AGENTS.md; do
      sources+=("$home_dir/.gemini/$part")
      destinations+=("${gemini_home%/}/$part")
    done
    for skill in review-fix-loop hill-climb catch-up my-writing-style gmail whatsapp; do
      add_mapping "skills/$skill" "${gemini_home#"$home_dir"/}config/skills/$skill"
    done
  done
  sources_check+=("$repo_dir/hooks/gemini_rules.py")
  for tool in mac-gui-run mac-slot openai-use scratch-tidy chrome-relaunch-when-quiet chrome-show-window; do
    add_mapping "bin/$tool" ".local/bin/$tool"
  done
  sources_check+=("$repo_dir/hooks/antigravity-hooks.json")
fi
emulator="$home_dir/Android/Sdk/emulator/emulator"
if $with_emulator_gate; then
  if [[ "$(uname -s)" != Linux || ( ! -f "$emulator" && ! -f "$emulator.real" ) ]]; then
    printf '%s\n' "--with-emulator-gate needs Linux and $emulator" >&2
    exit 1
  fi
  if [[ -L "$emulator" && "$(readlink "$emulator")" != */bin/emulator-gate ]]; then
    printf 'Refusing to replace a link that is not the gate: %s\n' "$emulator" >&2
    exit 1
  fi
  sources_check+=("$repo_dir/bin/emulator-gate")
fi
if $with_codex_rules; then
  rules="$home_dir/.t3/codex-home/rules"
  if [[ -e "$rules" || -L "$rules" ]]; then
    printf 'Keeping existing T3 rules at %s\n' "$rules"
  elif [[ -d "$home_dir/.codex/rules" ]]; then
    sources+=("$home_dir/.codex/rules")
    destinations+=("$rules")
  else
    printf 'Missing local Codex rules directory\n' >&2
    exit 1
  fi
fi
if $with_hooks; then
  for hook in background_job_guard.py scratch_delete_guard.py signin_handoff_check.py chrome_tab_cleanup_check.py \
              secret_file_guard.py brief_signin_guard.py placement_guard.py executor_call_guard.py \
              antigravity_idle_stop.py gemini_rules.py tests; do
    add_mapping "hooks/$hook" ".claude/hooks/$hook"
  done
  # Configuration is merged, not symlinked over an existing settings file.
  sources_check+=("$repo_dir/hooks/install_hooks.py" "$repo_dir/hooks/codex-hooks.json" "$repo_dir/hooks/codex_hook_trust.py")
fi

# Validate every selected source and destination parent before changing HOME.
for source_item in "${sources[@]}" "${sources_check[@]}"; do
  # gemini_rules.py writes these after validation.
  [[ "$source_item" != "$home_dir/.gemini/"* ]] || continue
  if [[ ! -e "$source_item" ]]; then
    printf 'Missing repo item: %s\n' "$source_item" >&2
    exit 1
  fi
done
for destination in "${destinations[@]}"; do
  parent=$(dirname "$destination")
  while :; do
    if [[ -L "$parent" ]]; then
      printf 'Refusing destination parent symlink: %s\n' "$parent" >&2
      exit 1
    fi
    if [[ -e "$parent" && ! -d "$parent" ]]; then
      printf 'Destination parent is not a directory: %s\n' "$parent" >&2
      exit 1
    fi
    [[ "$parent" != "$home_dir" && "$parent" != / ]] || break
    parent=$(dirname "$parent")
  done
done

# Validate all JSON and configuration parents before creating any links.
hook_flags=(--home "$home_dir" --repo "$repo_dir")
if $with_hooks; then
  $with_codex && hook_flags+=(--codex)
  $with_t3 && hook_flags+=(--t3)
  python3 "$repo_dir/hooks/install_hooks.py" "${hook_flags[@]}" --validate
fi

# os.replace replaces a destination symlink itself, including directory links.
move_item() {
  python3 -c 'import os, sys; os.replace(sys.argv[1], sys.argv[2])' "$1" "$2"
}

link_item() {
  local path=$1 target=$2 backup='' stamp counter=0 staging

  if [[ -L "$path" && "$(readlink "$path")" == "$target" ]]; then
    printf 'ok %s\n' "$path"
    return
  fi
  if $dry_run; then
    if [[ -e "$path" && ! -L "$path" ]]; then
      printf 'would back up %s to %s.bak-<UTC stamp>\n' "$path" "$path"
    fi
    printf 'would link %s -> %s\n' "$path" "$target"
    return
  fi

  mkdir -p "$(dirname "$path")"
  if [[ -e "$path" && ! -L "$path" ]]; then
    stamp=$(date -u +%Y%m%d-%H%M%S)
    backup="$path.bak-$stamp"
    while [[ -e "$backup" || -L "$backup" ]]; do
      counter=$((counter + 1))
      backup="$path.bak-$stamp-$counter"
    done
    move_item "$path" "$backup"
  fi

  staging=$(mktemp -d "${path}.link-XXXXXX") || {
    [[ -z "$backup" ]] || move_item "$backup" "$path"
    return 1
  }
  if ! ln -s "$target" "$staging/link" || ! move_item "$staging/link" "$path"; then
    rm -f "$staging/link"
    rmdir "$staging"
    [[ -z "$backup" ]] || move_item "$backup" "$path"
    return 1
  fi
  rmdir "$staging"

  if [[ -n "$backup" ]]; then
    printf 'linked %s (backup: %s)\n' "$path" "$backup"
  else
    printf 'linked %s\n' "$path"
  fi
}

for ((index = 0; index < ${#destinations[@]}; index++)); do
  link_item "${destinations[$index]}" "${sources[$index]}"
done
if $with_t3; then
  if $dry_run; then
    printf 'would write %s/.gemini/GEMINI.md and AGENTS.md\n' "$home_dir"
  else
    # gemini_rules.py replaces these files, so first back up any regular file
    # that is not one of the current parts (a user's own Gemini rules).
    for part in GEMINI.md AGENTS.md; do
      path="$home_dir/.gemini/$part"
      if [[ -f "$path" && ! -L "$path" ]] && ! python3 -B - "$repo_dir/hooks" "$path" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import gemini_rules
sys.exit(open(sys.argv[2]).read() not in gemini_rules.split(gemini_rules.SOURCE.read_text()))
PY
      then
        backup="$path.bak-$(date -u +%Y%m%d-%H%M%S)"
        move_item "$path" "$backup"
        printf 'backed up %s to %s\n' "$path" "$backup"
      fi
    done
    python3 "$repo_dir/hooks/gemini_rules.py" || printf 'warning: Neon keeps its previous global rules\n' >&2
  fi
fi
if $with_hooks; then
  $dry_run && hook_flags+=(--dry-run)
  python3 "$repo_dir/hooks/install_hooks.py" "${hook_flags[@]}"
  # Codex silently skips a new or changed hook until it is trusted, so trust
  # the hooks merged above in each Codex home that has a config.
  if $with_codex && ! $dry_run && command -v codex >/dev/null; then
    for codex_home in "$home_dir/.codex" "$home_dir/.t3/codex-home"; do
      if [[ -f "$codex_home/config.toml" && -f "$codex_home/hooks.json" ]]; then
        python3 "$repo_dir/hooks/codex_hook_trust.py" "$codex_home"
      fi
    done
  fi
fi
# The gate starts the original as emulator.real. An SDK update puts the original
# program back; installing again gates the new one.
if $with_emulator_gate; then
  if $dry_run && [[ -f "$emulator" && ! -L "$emulator" ]]; then
    printf 'would move %s to %s.real and link the gate\n' "$emulator" "$emulator"
  else
    if [[ -f "$emulator" && ! -L "$emulator" ]]; then
      move_item "$emulator" "$emulator.real"
    fi
    link_item "$emulator" "$repo_dir/bin/emulator-gate"
  fi
fi
if $with_kwin; then
  if $dry_run; then
    printf 'would configure KWin window placement\n'
  else
    bash "$repo_dir/config/kwin/install.sh"
  fi
fi
