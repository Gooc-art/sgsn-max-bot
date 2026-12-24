#!/bin/sh
# Optional design-reference checkout; never execute third-party hooks or tools.
set -eu
cd "$(dirname "$0")"
if [ -e .reference ]; then
  echo "Reference already exists; verify the revision before reuse."
  exit 1
fi
git -c core.hooksPath=/dev/null clone --filter=blob:none --no-checkout https://github.com/21ar/open-ui.git .reference
git -C .reference -c core.hooksPath=/dev/null sparse-checkout init --cone
git -C .reference -c core.hooksPath=/dev/null sparse-checkout set guides design library/by-app/Revolut/shots/1108-revolut-graph-glow-drag-interaction library/by-app/CRED/shots/1148-cred-foresight-predict-score-animation library/by-app/Linear/shots/1627-linear-issue-actions-popup-interaction
git -C .reference -c core.hooksPath=/dev/null checkout --detach 9cb21bdeb84792eefdb07a08a99145890113c048
