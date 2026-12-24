#!/usr/bin/env bash
# Signup Bot - all in one (Mac/Linux)
cd "$(dirname "$0")"
python3 -m pip install -r requirements.txt
python3 -m playwright install chromium
python3 app.py
