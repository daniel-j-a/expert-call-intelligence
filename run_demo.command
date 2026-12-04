#!/bin/bash
# Double-click in Finder to start the Expert Insights demo. Close the Terminal window to stop it.
cd "$(dirname "$0")"
[ -f ~/.bash_profile ] && source ~/.bash_profile
python3 scripts/streamlit_auth.py
python3 -m streamlit run scripts/app.py --server.headless false --browser.gatherUsageStats false
