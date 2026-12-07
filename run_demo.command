#!/bin/bash
# Double-click in Finder to start the Expert Insights demo. Close the Terminal window to stop it.
cd "$(dirname "$0")"
[ -f ~/.bash_profile ] && source ~/.bash_profile
python3 scripts/streamlit_auth.py
# Port fixed at 8501: Google sign-in returns to localhost:8501. If it's busy, an older copy is still
# running: close its Terminal window first.
python3 -m streamlit run scripts/Expert_Insights.py --server.port 8501 --server.headless false \
  --browser.gatherUsageStats false --client.toolbarMode viewer \
  $(python3 -c "import sys; sys.path.insert(0,'scripts'); from ui_common import THEME_FLAGS; print(' '.join(THEME_FLAGS))")
