#!/usr/bin/env bash
# Mac -> new Verda instance: copy the read-only GitHub deploy key, clone the repo, start bootstrap.sh in tmux.
#
#   bash setup_server.sh              # phase 1
#   bash setup_server.sh --phase2     # + AnySplat
#
# One-time before the first use (on the Mac):
#   ssh-keygen -t ed25519 -N "" -C patchwork-readonly -f ~/.ssh/patchwork_deploy
#   then GitHub: banahdang/patchwork -> Settings -> Deploy keys -> Add deploy key, paste ~/.ssh/patchwork_deploy.pub,
#   leave "Allow write access" unchecked.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=SCRIPTDIR/_common.sh
source "$HERE/_common.sh"
KEY="${PATCHWORK_DEPLOY_KEY:-$HOME/.ssh/patchwork_deploy}"
[ -f "$KEY" ] || { echo "ERROR: $KEY not found - see the one-time step at the top of this script" >&2; exit 1; }
ARGS="$*"
$SSH_CMD "$REMOTE" 'mkdir -p ~/.ssh && chmod 700 ~/.ssh'
scp -i "$VERDA_KEY" -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new "$KEY" "$REMOTE:.ssh/patchwork_deploy"
# shellcheck disable=SC2087  # expand REMOTE_PW and ARGS on the Mac on purpose
$SSH_CMD "$REMOTE" bash -s <<REMOTE_EOF
set -e
chmod 600 ~/.ssh/patchwork_deploy
command -v git >/dev/null || { apt-get update -y && apt-get install -y git tmux; }
command -v tmux >/dev/null || { apt-get update -y && apt-get install -y tmux; }
ssh-keyscan -t ed25519 github.com >> ~/.ssh/known_hosts 2>/dev/null
mkdir -p ~/$REMOTE_PW
if [ ! -d ~/$REMOTE_PW/patchwork/.git ]; then
  GIT_SSH_COMMAND="ssh -i ~/.ssh/patchwork_deploy -o IdentitiesOnly=yes" git clone git@github.com:banahdang/patchwork.git ~/$REMOTE_PW/patchwork
fi
git -C ~/$REMOTE_PW/patchwork config core.sshCommand "ssh -i ~/.ssh/patchwork_deploy -o IdentitiesOnly=yes"
tmux new -d -s boot "bash ~/$REMOTE_PW/patchwork/recon/eval/server/bootstrap.sh $ARGS; exec bash"
REMOTE_EOF
echo "bootstrap is running on the server in tmux session 'boot' (30-60 min for phase 1)."
echo "Watch it:  $SSH_CMD -t $REMOTE tmux attach -t boot     (leave with Ctrl-b d)"
