set -eu
export CODEX_HOME="$HOME/.codex"
mkdir -p "$CODEX_HOME"
chmod 700 "$CODEX_HOME"
test "$(uname -m)" = aarch64
codex --version
codex exec --ignore-user-config --ignore-rules --ephemeral --skip-git-repo-check \
  -s read-only --disable shell_tool --disable unified_exec --disable apps \
  --disable multi_agent -c 'web_search="disabled"' --help >/dev/null
printf '%s\n' 'ARM64 CLI argument check passed. No login or model call.'
