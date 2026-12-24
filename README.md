# Signup Bot — all in one (desktop window)

One program: a real desktop window (no browser tab for the panel) plus the
signup runner. The signup itself opens Chrome, since it fills a real website.

## Run it
- Windows: double-click `start.bat` (installs Playwright, opens the window)
- Or: `pip install -r requirements.txt && python app.py`
- Browser-panel fallback: `python app.py --web`

## Email verification viewer + auto-fill
1. Create a Google **App Password**: Google Account → Security →
   2-Step Verification → App passwords. (Your normal Gmail password won't work.)
2. In the app, enter your base Gmail + the app password, click
   **Connect & load inbox**. The app password stays in memory only — never saved.
3. Leave **"Automatically fill the verification code"** checked. When a signup
   reaches the code step, the app watches Gmail for a fresh message addressed
   to that exact plus-address, extracts the code, and fills it in for you.
4. You can also click any email in the viewer to read it, see the detected
   code, and press **Use this code now**. Manual code entry still works too.

## Build SignupBot.exe
- On Windows: double-click `make_exe.bat` → `dist\SignupBot.exe`
- On GitHub: push this folder to a repo, then Actions → "Build SignupBot.exe"
  → Run workflow → download the `SignupBot-exe` artifact.

Flow: email → verification code (auto-filled) → first/last name → birthdate
(day/month/year), with a fresh Gmail plus-address, random name, and random
adult birthdate (21–45) per signup. Form fields are auto-detected: if a configured selector doesn't match,
the app scans the page and guesses fields by type, placeholder, label
and autocomplete (email, name, birthdate, code, buttons). Advanced
selectors and custom steps JSON are available for other signup shapes.
The left column scrolls with the mouse wheel on shorter screens.

Use only on sites you own or have permission to automate, and follow the
site's terms. No CAPTCHA/phone bypass — manual verification pauses for you.
