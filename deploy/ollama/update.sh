#!/bin/bash
# Update Ollama and restart the canonical user launchd job only when it changed.
set -euo pipefail
export PATH=/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin
log_dir="$HOME/Library/Logs/ai-provider-ollama"
mkdir -p "$log_dir"
exec >> "$log_dir/update.log" 2>&1
binary=/opt/homebrew/bin/ollama
before=$(/usr/bin/shasum -a 256 "$binary" | /usr/bin/awk '{print $1}')
/opt/homebrew/bin/brew update
HOMEBREW_NO_AUTO_UPDATE=1 /opt/homebrew/bin/brew upgrade ollama
after=$(/usr/bin/shasum -a 256 "$binary" | /usr/bin/awk '{print $1}')
if [[ "$before" != "$after" ]]; then
    /bin/launchctl kickstart -k "gui/$(/usr/bin/id -u)/com.wolfini.ollama-serve"
    echo "$(/bin/date -u) Restarted com.wolfini.ollama-serve after Ollama update"
else
    echo "$(/bin/date -u) Ollama unchanged; serving process retained"
fi
