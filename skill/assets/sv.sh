#!/usr/bin/env bash
# Start, restart, or stop the sessions of this supervisor directory: sv, sv-watch, sv-chat, and sv-advisor when
# ## Locations sets advisor (each named with the name_prefix of ## Locations in CLAUDE.md, and given a pane in its
# herdr_space when set).
# Placed by `state_tool.py setup`, which overwrites a changed copy. Run it from a Herdr terminal other than sv.
set -eu
dir=$(cd "$(dirname "$0")" && pwd)
# An invalid ## Locations stops here, before anything starts under a wrong name.
p=$(python3 "$dir/.supervisor/state_tool.py" locations --dir "$dir" --key name_prefix)
space=$(python3 "$dir/.supervisor/state_tool.py" locations --dir "$dir" --key herdr_space)
advisor=$(python3 "$dir/.supervisor/state_tool.py" locations --dir "$dir" --key advisor)
shown= first_tab= target=

usage() {
  cat >&2 <<'EOF'
usage: sv.sh start|restart|stop|chat|advisor
  start    start sv, sv-watch, sv-chat, and sv-advisor (sv must not exist; sv-chat and sv-advisor only when they
           do not exist, sv-advisor only with advisor in ## Locations),
           resume the project managers a restart left as a shell or removed, and give the live ones a pane
  restart  end sv-watch and sv, then start them again (sv-chat and sv-advisor are left as they are),
           resume the project managers a restart left as a shell or removed, and give the live ones a pane
  stop     end sv-watch, sv, sv-chat, and sv-advisor (workers and managers keep running)
  chat     end sv-chat, then start it again
  advisor  end sv-advisor, then start it again (needs advisor in ## Locations)
EOF
  exit 2
}

end() {
  for t in "$@"; do
    hc kill "$t" >/dev/null 2>&1 || true
    hc rm "$t" >/dev/null 2>&1 || true
  done
}

# Give the terminal a pane (a tab) in the Herdr window, as `hc run --bg` starts it without one.
# Right after `hc run` the window may not know the terminal yet, so this retries for about 5 seconds.
keep() {
  id=$(hc get "$1" --json | python3 -c 'import json, sys; print(json.load(sys.stdin)["address"])')
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    if out=$(herdr-app do terminal.keep --terminal "$id" 2>&1); then
      [ -z "$space" ] || wait_pane "$1"
      return 0
    fi
    sleep 0.5
  done
  echo "warning: herdr-app do terminal.keep --terminal $id failed: $out" >&2
  echo "warning: give $1 a pane in Herdr (run the command above by hand)" >&2
}

# terminal.keep answers before the pane exists ("pending"). With herdr_space, wait up to about 5 seconds for it: until
# then, leave_space's closing the first tab could end the space (and the pane with it) and showing another space could
# put the pane there.
wait_pane() {
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    hc get "$1" --json | python3 -c 'import json, sys; sys.exit("herdr.tab" not in json.load(sys.stdin).get("labels", {}))' &&
      return 0
    sleep 0.5
  done
  echo "warning: $1 has no pane in Herdr yet" >&2
}

# Quote $1 as one word for the shell of a terminal (sh, bash, zsh, and fish all read 'a'\''b' as a'b).
quote() {
  printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
}

# Wait up to about 10 seconds for the terminal $1 to run the resumed manager: live, with claude in the foreground
# (hc get gives no agent; status.app becomes claude-code once Claude Code reports).
resumed() {
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    sleep 0.5
    hc get "$1" --json 2>/dev/null | python3 -c 'import json, os, sys
t = json.load(sys.stdin)
argv = (t.get("foreground") or {}).get("argv") or [""]
sys.exit(t.get("state") != "live" or not (os.path.basename(argv[0]) == "claude"
                                          or (t.get("status") or {}).get("app") == "claude-code"))' &&
      return 0
  done
  return 1
}

# Project managers run under sv, so their panes go with it; give each live one (p-NNNN) a pane again.
# After a Herdr restart a kept manager's terminal holds only a shell (hc keep): resume the manager's conversation in
# that shell first (launch-plan --resume --exec), so that the terminal keeps its address and the workers started under
# the manager (their parent, fixed at start) stay under it in Herdr. hc send from a terminal wraps the text in an
# <hc from="..."> tag that the shell cannot run, so it is sent without this terminal's identity (HC_TERMINAL_ID,
# HC_SCOPE). When the terminal does not switch to the manager, end it and resume the manager in a new one under sv.
# Only a login shell counts: a running manager shows claude-code, or env while hc has not recognized it yet, and must
# not be ended. A manager whose terminal is gone altogether (a machine restart, for example) is resumed in a new one
# under sv first (vanished-managers); one whose resume does not come up, or whose terminal
# finished, is left to the supervisor (references/projects.md 6.12). managers-resumed tells state_tool.py the time, from
# which the waits for a manager count anew.
keep_managers() {
  py=$(command -v python3)
  for t in $(python3 "$dir/.supervisor/state_tool.py" vanished-managers --state "$dir/state.json"); do
    python3 "$dir/.supervisor/state_tool.py" launch-plan --state "$dir/state.json" --claude-md "$dir/CLAUDE.md" \
      --worker "$t" --resume --run >/dev/null && : >"$dir/.supervisor/managers-resumed" ||
      echo "warning: could not resume the project manager $p$t" >&2
  done
  for t in $(hc ls --json | python3 -c 'import json, os, re, sys
shells = {"sh", "bash", "zsh", "fish", "nu", "dash", "ksh", "tcsh", "csh", "elvish", "xonsh", os.path.basename(os.environ.get("SHELL", "sh"))}
for t in json.load(sys.stdin)["terminals"]:
    if re.fullmatch(re.escape(sys.argv[1]) + r"p-[0-9]{4}", t.get("name", "")):
        print(t["name"] + (":shell" if os.path.basename(t.get("agent") or "") in shells else ""))' "$p"); do
    case "$t" in
      *:shell)
        t=${t%:shell}
        set -- launch-plan --state "$dir/state.json" --claude-md "$dir/CLAUDE.md" --worker "${t#"$p"}" --resume
        if ! python3 "$dir/.supervisor/state_tool.py" "$@" >/dev/null; then
          end "$t"
          echo "warning: could not resume the project manager $t" >&2
          continue
        fi
        line="exec $(quote "$py") $(quote "$dir/.supervisor/state_tool.py")"
        for a in "$@" --exec; do line="$line $(quote "$a")"; done
        if ! env -u HC_TERMINAL_ID -u HC_SCOPE hc send "$t" "$line" >/dev/null || ! resumed "$t"; then
          echo "warning: could not resume $t in its terminal; resuming it in a new one (its workers lose it as parent)" >&2
          end "$t"
          python3 "$dir/.supervisor/state_tool.py" "$@" --run >/dev/null ||
            { echo "warning: could not resume the project manager $t" >&2; continue; }
        fi
        : >"$dir/.supervisor/managers-resumed"
        ;;
    esac
    keep "$t"
  done
}

# The JSON ids of the Herdr spaces named $space, one per line.
space_ids() {
  herdr-app ls | python3 -c 'import json, sys
for s in json.load(sys.stdin).get("spaces", []):
    if s.get("name") == sys.argv[1]: print(json.dumps(s["id"]))' "$space"
}

# The JSON id of the space Herdr shows (empty when none).
shown_space() {
  herdr-app ls | python3 -c 'import json, sys
for s in json.load(sys.stdin).get("spaces", []):
    if s.get("active"): print(json.dumps(s["id"]))'
}

# With herdr_space, select that space (creating it when missing) so that keep gives the panes there. A failure only warns.
use_space() {
  [ -n "$space" ] || return 0
  if ! shown=$(shown_space) || ! ids=$(space_ids); then
    shown=
    echo "warning: herdr-app ls failed; the panes go to the current space, not $space" >&2
    return 0
  fi
  created=
  if [ -z "$ids" ]; then
    new=$(python3 -c 'import json, sys; print(json.dumps({"name": sys.argv[1], "focus": False}))' "$space")
    if ! out=$(herdr-app do space.new "$new" 2>&1) || ! ids=$(space_ids) || [ -z "$ids" ]; then
      shown=
      echo "warning: could not create the Herdr space $space: ${out:-}; the panes go to the current space" >&2
      return 0
    fi
    created=$ids
    first_tab=$(printf '%s' "$out" | python3 -c 'import json, sys; print(json.dumps(json.load(sys.stdin)["tab"]))' 2>/dev/null) ||
      first_tab=
  fi
  set -- $ids
  if [ $# -gt 1 ]; then
    echo "warning: $# Herdr spaces are named $space; using the first ($1)" >&2
  fi
  target=$1
  if ! out=$(herdr-app do space.select "{\"id\": $1}" 2>&1); then
    shown= first_tab=
    echo "warning: herdr-app do space.select failed: $out; the panes go to the current space" >&2
    # Close only a space this run created, never one the user had.
    for id in $created; do
      herdr-app do space.close "{\"id\": $id, \"confirmed\": true}" >/dev/null 2>&1 || true
    done
  fi
}

# After the panes are given: close the shell tab that space.new opens in a space this run created (keeping it from
# being the space's only tab is why this waits), and show again the space Herdr showed before use_space.
leave_space() {
  if [ -n "$first_tab" ]; then
    herdr-app do tab.close "{\"id\": $first_tab, \"confirmed\": true}" >/dev/null 2>&1 ||
      echo "warning: could not close the first tab of the new Herdr space $space" >&2
  fi
  if [ -n "$shown" ] && [ "$shown" != "$target" ]; then
    herdr-app do space.select "{\"id\": $shown}" >/dev/null 2>&1 ||
      echo "warning: could not show the Herdr space shown before" >&2
  fi
}

start_sv() {
  # The system prompt survives compaction, so sv always has its core rules.
  local rules="$dir/.supervisor/core-rules.md"
  set --
  if [ -s "$rules" ]; then
    set -- --append-system-prompt "$(cat "$rules")"
  else
    echo "warning: $rules is missing; run setup to install it" >&2
  fi
  hc run --bg --no-parent --name "${p}sv" --cwd "$dir" env PATH="$PATH" claude ${1+"$@"} --model opus --permission-mode auto \
    "session-supervisor skill で監督を再開してください"
  hc run --bg --name "${p}sv-watch" --parent "${p}sv" --label sv=watch --outlive-parent --cwd "$dir" \
    python3 .supervisor/state_tool.py watch-vault --state state.json --notify "${p}sv" --interval 10
  keep "${p}sv"
}

start_chat() {
  hc run --bg --no-parent --name "${p}sv-chat" --cwd "$dir/chat" env PATH="$PATH" claude --model opus --permission-mode auto
  keep "${p}sv-chat"
}

# The advisor session: a new conversation in the advisor directory, with its brief as an appended system prompt so
# that it survives compaction. An invalid advisor only warns, so that the other sessions still start.
start_advisor() {
  [ -n "$advisor" ] || return 0
  if ! brief=$(python3 "$dir/.supervisor/state_tool.py" advisor-brief --dir "$dir"); then
    echo "warning: sv-advisor not started; fix advisor in the ## Locations of $dir/CLAUDE.md" >&2
    return 0
  fi
  hc run --bg --no-parent --name "${p}sv-advisor" --cwd "$advisor" env PATH="$PATH" claude --model opus \
    --permission-mode auto --append-system-prompt "$brief"
  keep "${p}sv-advisor"
}

[ $# -eq 1 ] || usage
case "$1" in
  start)
    if hc get "${p}sv" >/dev/null 2>&1; then
      echo "error: ${p}sv exists; use restart" >&2
      exit 1
    fi
    end "${p}sv-watch"
    use_space
    start_sv
    hc get "${p}sv-chat" >/dev/null 2>&1 || start_chat
    [ -z "$advisor" ] || hc get "${p}sv-advisor" >/dev/null 2>&1 || start_advisor
    keep_managers
    leave_space
    ;;
  restart)
    end "${p}sv-watch" "${p}sv"
    use_space
    start_sv
    keep_managers
    leave_space
    ;;
  stop)
    end "${p}sv-watch" "${p}sv" "${p}sv-chat" "${p}sv-advisor"
    ;;
  chat)
    end "${p}sv-chat"
    use_space
    start_chat
    leave_space
    ;;
  advisor)
    if [ -z "$advisor" ]; then
      echo "error: no advisor in the ## Locations of $dir/CLAUDE.md" >&2
      exit 1
    fi
    end "${p}sv-advisor"
    use_space
    start_advisor
    leave_space
    ;;
  *) usage ;;
esac
hc ls
