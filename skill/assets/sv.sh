#!/usr/bin/env bash
# Start, restart, or stop the sessions of this supervisor directory: sv, sv-watch, sv-chat, and sv-advisor when
# ## Locations sets advisor. Placed by `setup`, which overwrites a changed copy. Run it from a Herdr terminal other than sv.
set -eu
unset CDPATH # with it, cd prints the path
dir=$(cd "$(dirname "$0")" && pwd)

if [ $# -ne 1 ] || [[ ! $1 =~ ^(start|restart|stop|chat|advisor)$ ]]; then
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
fi
exec "$dir/.supervisor/svctl" session "$1" --dir "$dir"
