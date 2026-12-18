#!/usr/bin/env bash
set -euo pipefail

id=agent-window-placement
[[ -f "$HOME/.local/share/kwin/scripts/$id/contents/code/main.js" ]] || { echo 'Run the repository installer to link the KWin script first.' >&2; exit 1; }
# KWin matches "resourceName resourceClass". Test Chromium inherits T3's
# CHROME_DESKTOP, but the editor itself has resourceName "t3code".
browser='^(.* (google-chrome|chromium|chrome|org[.]chromium[.]Chromium|com[.]google[.]Chrome)(-.*)?|(chrome|chromium|com[.]t3tools[.]T3Code [(]/.*[)]) com[.]t3tools[.]T3Code)$'
kwriteconfig6 --file kwinrc --group "Script-$id" --key Browser "$browser"
kwriteconfig6 --file kwinrc --group Plugins --key "${id}Enabled" true

# Map minimized so Wayland never redirects the keyboard before windowAdded.
# Extreme focus stealing prevention also blocks XWayland's later activation.
rule=(kwriteconfig6 --file kwinrulesrc --group "$id" --key)
"${rule[@]}" Description 'Open Chrome on the side monitor without taking focus'
"${rule[@]}" wmclass "(?i)$browser"
"${rule[@]}" wmclasscomplete true
"${rule[@]}" wmclassmatch 3
"${rule[@]}" types 1
"${rule[@]}" minimize true
"${rule[@]}" minimizerule 3
"${rule[@]}" fsplevel 4
"${rule[@]}" fsplevelrule 2

rules=$(kreadconfig6 --file kwinrulesrc --group General --key rules)
if [[ -z "$rules" ]]; then
  # Older KWin configs have only a count and numbered groups.
  count=$(kreadconfig6 --file kwinrulesrc --group General --key count --default 0)
  for ((i=1; i<=count; i++)); do rules="${rules:+$rules,}$i"; done
fi
if [[ ",$rules," != *",$id,"* ]]; then
  kwriteconfig6 --file kwinrulesrc --group General --key rules "${rules:+$rules,}$id"
fi

qdbus6 org.kde.KWin /Scripting org.kde.kwin.Scripting.unloadScript "$id" >/dev/null 2>&1 || true
qdbus6 org.kde.KWin /KWin org.kde.KWin.reconfigure >/dev/null 2>&1 || true
