#!/usr/bin/env python3
"""
Signup Bot — Python runner (hybrid setup)

The web app is the dashboard: it stores your settings, generates Gmail
plus-addresses, and tracks results. This script is the part that actually
performs signups in a real browser (Playwright), using a config JSON
exported from the app (or edited by hand — see config.example.json).

Use this only on sites you own or have permission to automate, and follow
that site's terms. There is no CAPTCHA / phone-verification bypass here:
if a page asks for manual verification, the runner pauses and waits for you.

Quick start:
    pip install -r requirements.txt
    playwright install chromium
    python signup_bot.py --config config.json --dry-run   # preview only
    python signup_bot.py --config config.json             # real run
"""

from __future__ import annotations

import argparse
import csv
import getpass
import os
import json
import secrets
import string
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

@dataclass
class FieldMapping:
    """One signup-form field: where it is, and what value to put in it.

    selector: CSS selector, e.g. "input[name='email']" or "#email"
    value:    literal text, or a placeholder:
                {email}    -> generated Gmail plus-address for this run
                {name}     -> generated display name
                {username} -> generated username
                {password} -> generated password (also saved to results)
    action:   "fill" (default), "click" (checkboxes/buttons), or "select"
    """

    selector: str
    value: str = ""
    action: str = "fill"


@dataclass
class Step:
    """One screen of a signup wizard. The general-purpose flow format.

    type: "form" (fill fields, click submit), "code" (prompt for the
    emailed verification code, fill it, click submit), or "manual"
    (pause for the user to do something in the browser, then continue).
    """

    name: str = "Step"
    type: str = "form"
    fields: list[FieldMapping] = field(default_factory=list)
    submit_selector: str = ""


@dataclass
class Config:
    # Target — decide later in the web app, then export, or edit by hand.
    signup_url: str = ""
    # Gmail plus-addressing: base address you own, e.g. "you@gmail.com"
    base_gmail: str = ""
    tag_prefix: str = "signup"
    start_index: int = 1
    # How many signups to attempt in this run.
    count: int = 1
    # Form mapping + submit/success detection.
    fields: list[FieldMapping] = field(default_factory=list)
    submit_selector: str = "button[type='submit']"
    success_text: str = ""          # text that appears after a successful signup
    success_url_contains: str = ""  # ...or a URL fragment after redirect
    # Politeness / safety.
    delay_between_seconds: float = 5.0
    headless: bool = False          # keep False so you can do manual verification
    pause_for_manual_verification: bool = True
    results_csv: str = "results.csv"
    # Password handling:
    #   "generate"    -> a fresh random password per signup (saved to results)
    #   "same_prompt" -> you type ONE password at run time (hidden input,
    #                    never stored in config/results); reused for every signup
    #   "env"         -> same, but read from the SIGNUP_PASSWORD env variable
    password_mode: str = "generate"
    password_env: str = "SIGNUP_PASSWORD"
    # Auth mode:
    #   "password"   -> classic email + password signup
    #   "email_code" -> passwordless: enter email, a verification code is
    #                   sent to that email, enter the code. No password.
    auth_mode: str = "email_code"
    code_selector: str = "input[name='code']"   # single input, or a selector
                                                # matching each OTP digit box
    code_submit_selector: str = ""              # blank = reuse submit_selector
    code_length: int = 6
    # Birthdate handling (many email+code flows ask for one):
    #   "generate_adult"  -> fresh random adult birthdate (age 21-45) per signup
    #   "same_generated"  -> one generated adult birthdate reused for all
    #   "fixed"           -> the fixed_birthdate below, for every signup
    birthdate_mode: str = "generate_adult"
    fixed_birthdate: str = ""            # YYYY-MM-DD, only used in fixed mode
    birthdate_format: str = "%Y-%m-%d"   # for single-field birthdate inputs
    # Multi-step wizard after the code, e.g.
    #   email -> code -> first/last name -> birthdate (day/month/year)
    flow: str = "email_code_name_birthdate"
    name_mode: str = "generate"  # generate | same_generated | fixed
    fixed_first_name: str = ""
    fixed_last_name: str = ""
    name_fields: list[FieldMapping] = field(default_factory=list)
    name_submit_selector: str = ""       # Continue button on the name screen
    birthdate_fields: list[FieldMapping] = field(default_factory=list)
    profile_fields: list[FieldMapping] = field(default_factory=list)  # name+birthdate on one screen
    profile_submit_selector: str = ""    # final submit button
    # General-purpose flow: if steps is non-empty, the runner executes
    # these screens in order and ignores the legacy single-flow keys.
    # This makes the bot work for any signup shape, not just one preset.
    steps: list[Step] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> "Config":
        data = json.loads(path.read_text(encoding="utf-8"))
        lists = {}
        for key in ("fields", "name_fields", "birthdate_fields", "profile_fields"):
            lists[key] = [FieldMapping(**f) for f in data.pop(key, [])]
        steps = [
            Step(
                name=st.get("name", "Step"),
                type=st.get("type", "form"),
                fields=[FieldMapping(**f) for f in st.get("fields", [])],
                submit_selector=st.get("submit_selector", ""),
            )
            for st in data.pop("steps", [])
        ]
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(steps=steps, **lists, **known)

    def validate(self, dry_run: bool) -> list[str]:
        problems = []
        if "@" not in self.base_gmail:
            problems.append("base_gmail is not set (your existing Gmail address).")
        if not dry_run:
            if not self.signup_url.startswith(("http://", "https://")):
                problems.append("signup_url is not set (decide the target site first).")
            if not self.fields and not self.steps:
                problems.append("fields/steps are empty (map the signup form first).")
            for st in self.steps:
                if st.type not in ("form", "code", "manual"):
                    problems.append(f"step {st.name!r}: type must be form, code, or manual.")
        if self.count < 1:
            problems.append("count must be at least 1.")
        if self.password_mode not in ("generate", "same_prompt", "env"):
            problems.append("password_mode must be generate, same_prompt, or env.")
        if self.auth_mode not in ("password", "email_code"):
            problems.append("auth_mode must be password or email_code.")
        if self.name_mode not in ("generate", "same_generated", "fixed"):
            problems.append("name_mode must be generate, same_generated, or fixed.")
        if self.name_mode == "fixed" and not (self.fixed_first_name and self.fixed_last_name):
            problems.append("fixed_first_name/fixed_last_name are required in fixed name mode.")
        if self.birthdate_mode not in ("generate_adult", "same_generated", "fixed"):
            problems.append("birthdate_mode must be generate_adult, same_generated, or fixed.")
        if self.birthdate_mode == "fixed":
            try:
                date.fromisoformat(self.fixed_birthdate)
            except ValueError:
                problems.append("fixed_birthdate must be a valid YYYY-MM-DD date.")
        if not dry_run and self.auth_mode == "email_code" and not self.code_selector:
            problems.append("code_selector is empty (where the verification code goes).")
        return problems


# --------------------------------------------------------------------------
# Identity generation
# --------------------------------------------------------------------------

def plus_address(base_gmail: str, tag_prefix: str, index: int) -> str:
    """you@gmail.com + tag 'signup' + 1 -> you+signup001@gmail.com"""
    local, _, domain = base_gmail.partition("@")
    local = local.split("+", 1)[0]  # strip any existing tag
    return f"{local}+{tag_prefix}{index:03d}@{domain}"


def generate_password(length: int = 16) -> str:
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*"
    return "".join(secrets.choice(alphabet) for _ in range(length))


FIRST_NAMES = ["Alex", "Ben", "Chris", "David", "Emma", "Finn", "Grace",
               "Hana", "Ivan", "Jane", "Ken", "Lily", "Marco", "Nina",
               "Omar", "Paul", "Rosa", "Sam", "Tara", "Victor"]
LAST_NAMES = ["Adams", "Brown", "Clark", "Davis", "Evans", "Ford", "Green",
              "Harris", "Irwin", "Jones", "Kim", "Lee", "Moore", "Nguyen",
              "Owens", "Park", "Reed", "Smith", "Tanaka", "Wilson"]


def generate_name() -> tuple[str, str]:
    return (FIRST_NAMES[secrets.randbelow(len(FIRST_NAMES))],
            LAST_NAMES[secrets.randbelow(len(LAST_NAMES))])


def generate_adult_birthdate() -> date:
    """Random birthdate for an age between 21 and 45 (always 18+)."""
    today = date.today()
    earliest = today - timedelta(days=45 * 365)
    latest = today - timedelta(days=21 * 365)
    return earliest + timedelta(days=secrets.randbelow((latest - earliest).days))


@dataclass
class Identity:
    email: str
    name: str
    username: str
    password: str
    birthdate: date = date(1990, 1, 1)
    birthdate_format: str = "%Y-%m-%d"
    first_name: str = ""
    last_name: str = ""

    def render(self, template: str) -> str:
        return (
            template.replace("{email}", self.email)
            .replace("{first_name}", self.first_name)
            .replace("{last_name}", self.last_name)
            .replace("{name}", self.name)
            .replace("{username}", self.username)
            .replace("{password}", self.password)
            .replace("{birthdate}", self.birthdate.strftime(self.birthdate_format))
            .replace("{birth_day}", f"{self.birthdate.day:02d}")
            .replace("{birth_month}", f"{self.birthdate.month:02d}")
            .replace("{birth_year}", str(self.birthdate.year))
            .replace("{age}", str((date.today() - self.birthdate).days // 365))
        )


def make_identity(cfg: Config, index: int, password: str | None = None,
                  birthdate: date | None = None,
                  name: tuple[str, str] | None = None) -> Identity:
    suffix = f"{index:03d}"
    if name is not None:
        first, last = name
    elif cfg.name_mode == "fixed":
        first, last = cfg.fixed_first_name, cfg.fixed_last_name
    else:
        first, last = generate_name()
    return Identity(
        email=plus_address(cfg.base_gmail, cfg.tag_prefix, index),
        name=f"{first} {last}",
        first_name=first,
        last_name=last,
        username=f"{cfg.tag_prefix}{suffix}",
        password=password if password is not None else generate_password(),
        birthdate=birthdate if birthdate is not None else generate_adult_birthdate(),
        birthdate_format=cfg.birthdate_format,
    )


# --------------------------------------------------------------------------
# Results
# --------------------------------------------------------------------------

def append_result(path: Path, row: dict) -> None:
    exists = path.exists()
    with path.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(row.keys()))
        if not exists:
            writer.writeheader()
        writer.writerow(row)


# --------------------------------------------------------------------------
# Browser run
# --------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Auto-detect form fields
#
# The configured selector is tried first. If it doesn't match anything
# visible, the page is scanned and each field is scored by type,
# autocomplete, name/id, placeholder, aria-label and its <label> text,
# so sites that name fields differently (user_email, fname, dob_day,
# "Enter your email", ...) still work without manual selector editing.
# ---------------------------------------------------------------------------

_FIELD_KEYWORDS = {
    "email": (["email", "e-mail", "e_mail", "mail address"], ["password", "code"]),
    "first_name": (["first name", "firstname", "first_name", "fname",
                    "given name", "given_name"], ["last", "surname", "family"]),
    "last_name": (["last name", "lastname", "last_name", "lname", "surname",
                   "family name", "family_name"], ["first", "given"]),
    "name": (["full name", "fullname", "full_name", "your name", "name"],
             ["first", "last", "user", "surname"]),
    "username": (["username", "user name", "user_name", "handle"], []),
    "password": (["password", "passwd", "pwd"], []),
    "birth_day": (["birth day", "birth_day", "day of birth", "dob day",
                   "dob_day", "bday-day", "day", "dd"], ["month", "year"]),
    "birth_month": (["birth month", "birth_month", "month of birth",
                     "dob month", "dob_month", "bday-month", "month", "mm"],
                    ["day", "year"]),
    "birth_year": (["birth year", "birth_year", "year of birth", "dob year",
                    "dob_year", "bday-year", "year", "yyyy"], ["day", "month"]),
    "birthdate": (["date of birth", "birthdate", "birth date", "dob",
                   "birthday"], []),
    "age": (["age"], []),
    "code": (["verification code", "verify code", "one-time", "one time",
              "otp", "code", "pin", "confirm"], ["password", "email"]),
}

_AUTOCOMPLETE_KIND = {
    "email": "email", "given-name": "first_name", "family-name": "last_name",
    "name": "name", "username": "username", "new-password": "password",
    "current-password": "password", "bday": "birthdate",
    "bday-day": "birth_day", "bday-month": "birth_month",
    "bday-year": "birth_year", "one-time-code": "code",
}


def _kind_from_template(template: str) -> str:
    for kind in ("birth_day", "birth_month", "birth_year", "birthdate",
                 "first_name", "last_name", "username", "password",
                 "email", "code", "age", "name"):
        if "{" + kind + "}" in (template or ""):
            return kind
    return ""


def _scan_fields(page) -> list[dict]:
    try:
        return page.evaluate(
            """() => [...document.querySelectorAll('input, select, textarea')]
              .map((el, i) => {
                const r = el.getBoundingClientRect();
                const style = getComputedStyle(el);
                let label = '';
                if (el.id) {
                  const l = document.querySelector(`label[for="${el.id}"]`);
                  if (l) label = l.innerText || '';
                }
                if (!label && el.closest('label'))
                  label = el.closest('label').innerText || '';
                return {
                  index: i, tag: el.tagName.toLowerCase(),
                  type: (el.getAttribute('type') || '').toLowerCase(),
                  name: el.getAttribute('name') || '',
                  id: el.id || '',
                  placeholder: el.getAttribute('placeholder') || '',
                  aria: el.getAttribute('aria-label') || '',
                  autocomplete: (el.getAttribute('autocomplete') || '').toLowerCase(),
                  maxlength: el.getAttribute('maxlength') || '',
                  label: label.trim().slice(0, 80),
                  visible: r.width > 0 && r.height > 0 &&
                           style.visibility !== 'hidden' &&
                           style.display !== 'none' &&
                           el.type !== 'hidden',
                };
              })""")
    except Exception:
        return []


def _score_field(field: dict, kind: str) -> int:
    if not field.get("visible") or field.get("type") in (
            "hidden", "submit", "button", "checkbox", "radio", "file"):
        return -999
    hay = " ".join(str(field.get(k, "")) for k in
                   ("name", "id", "placeholder", "aria", "label")).lower()
    hay = hay.replace("-", " ").replace("_", " ")
    score = 0
    if _AUTOCOMPLETE_KIND.get(field.get("autocomplete", "")) == kind:
        score += 50
    if kind == "email" and field.get("type") == "email":
        score += 40
    if kind == "password" and field.get("type") == "password":
        score += 40
    if kind == "birthdate" and field.get("type") == "date":
        score += 40
    if kind in ("birth_day", "birth_month", "birth_year", "age", "code") \
            and field.get("type") in ("number", "tel"):
        score += 5
    keywords, negatives = _FIELD_KEYWORDS.get(kind, ([], []))
    for kw in keywords:
        if kw.replace("_", " ") in hay:
            score += 20 if " " in kw else 12
    for kw in negatives:
        if kw in hay:
            score -= 25
    if kind == "code" and field.get("maxlength") == "1":
        score += 15
    return score


def detect_field(page, kind: str):
    """Best-matching visible field for `kind`, or None."""
    if not kind:
        return None
    best, best_score = None, 0
    for field in _scan_fields(page):
        score = _score_field(field, kind)
        if score > best_score:
            best, best_score = field, score
    if best is None:
        return None
    return page.locator("input, select, textarea").nth(best["index"])


def detect_code_boxes(page, selector: str):
    """Configured code selector, else auto-detected OTP boxes."""
    boxes = page.locator(selector)
    try:
        if boxes.count() and boxes.first.is_visible():
            return boxes
    except Exception:
        pass
    fields = [f for f in _scan_fields(page)
              if _score_field(f, "code") > 0]
    single = [f for f in fields if f.get("maxlength") == "1"]
    chosen = single if len(single) >= 4 else fields[:1]
    if not chosen:
        return boxes
    indexes = [f["index"] for f in chosen]
    # Build a locator covering exactly the chosen inputs, in page order.
    return _IndexedLocator(page, indexes)


class _IndexedLocator:
    """Minimal locator stand-in over specific field indexes (OTP boxes)."""

    def __init__(self, page, indexes):
        self._all = page.locator("input, select, textarea")
        self._indexes = indexes

    def count(self):
        return len(self._indexes)

    @property
    def first(self):
        return self._all.nth(self._indexes[0])

    def nth(self, i):
        return self._all.nth(self._indexes[i])


def _say(msg: str) -> None:
    fn = globals().get("log")
    if callable(fn):
        fn(msg)
    else:
        print(msg)




def _select_value(locator, value: str) -> None:
    """Select by value, label, number, or month name -- whatever matches."""
    months = ["January", "February", "March", "April", "May", "June",
              "July", "August", "September", "October", "November", "December"]
    candidates = [value]
    if value.isdigit():
        candidates += [str(int(value)), f"{int(value):02d}"]
        if 1 <= int(value) <= 12:
            candidates += [months[int(value) - 1], months[int(value) - 1][:3]]
    last = None
    for cand in candidates:
        for kwargs in ({"value": cand}, {"label": cand}):
            try:
                locator.select_option(**kwargs)
                return
            except Exception as exc:
                last = exc
    raise last


def fill_fields(page, cfg: Config, identity: Identity, fields) -> None:
    for f in fields:
        if cfg.auth_mode == "email_code" and "{password}" in f.value:
            continue  # passwordless flow: no password field to fill
        value = identity.render(f.value)
        locator = page.locator(f.selector).first
        try:
            locator.wait_for(state="visible", timeout=6_000)
        except Exception:
            kind = _kind_from_template(f.value)
            detected = detect_field(page, kind)
            if detected is None:
                locator.wait_for(state="visible", timeout=9_000)  # raise as before
            _say(f"  Auto-detected the {kind or 'form'} field "
                 f"(selector {f.selector!r} not found).")
            locator = detected
        if f.action == "click":
            locator.click()
        elif f.action == "select":
            _select_value(locator, value)
        else:
            try:
                locator.fill(value)
            except Exception:
                _select_value(locator, value)  # it was a <select> after all


def click_and_wait(page, selector: str) -> None:
    if not selector:
        return
    button = page.locator(selector).first
    try:
        button.wait_for(state="visible", timeout=4_000)
    except Exception:
        button = None
        for text in ("Continue", "Next", "Sign up", "Create account",
                      "Verify", "Submit", "Register", "Join", "Get started"):
            cand = page.get_by_role("button", name=text).first
            try:
                if cand.is_visible():
                    button = cand
                    _say(f"  Auto-detected the {text!r} button.")
                    break
            except Exception:
                continue
        if button is None:
            page.locator(selector).first.click()  # raise the original error
            return
    button.click()
    page.wait_for_load_state("domcontentloaded", timeout=30_000)
    page.wait_for_timeout(1_500)


def enter_code(page, cfg: Config, identity: Identity) -> bool:
    """Prompt for the emailed code and fill it. False if none entered."""
    print(f"  Verification code sent to {identity.email} "
          f"(check your Gmail inbox).")
    try:
        code = input("  Enter the code: ").strip()
    except EOFError:
        code = ""
    if not code:
        return False
    boxes = detect_code_boxes(page, cfg.code_selector)
    boxes.first.wait_for(state="visible", timeout=15_000)
    if boxes.count() >= len(code) and boxes.count() > 1:
        for i, digit in enumerate(code):  # one-digit-per-box OTP layout
            boxes.nth(i).fill(digit)
    else:
        boxes.first.fill(code)
    return True


def run_steps(page, cfg: Config, identity: Identity) -> tuple[str, str]:
    """Execute the general steps array in order (any signup shape)."""
    page.goto(cfg.signup_url, wait_until="domcontentloaded", timeout=60_000)
    for i, step in enumerate(cfg.steps):
        print(f"  Step {i + 1}/{len(cfg.steps)}: {step.name} ({step.type})")
        if step.type == "manual":
            try:
                input("  Do this step in the browser, then press Enter... ")
            except EOFError:
                pass
        elif step.type == "code":
            if step.fields:
                fill_fields(page, cfg, identity, step.fields)
            if not enter_code(page, cfg, identity):
                return "manual", f"no code entered at step {step.name!r}"
        else:  # form
            fill_fields(page, cfg, identity, step.fields)
        click_and_wait(page, step.submit_selector)
    return finish(page, cfg)


def finish(page, cfg: Config) -> tuple[str, str]:
    return finish(page, cfg)


def run_signup(page, cfg: Config, identity: Identity) -> tuple[str, str]:
    """Returns (status, detail). Status: success | submitted | failed | manual."""
    if cfg.steps:
        return run_steps(page, cfg, identity)
    page.goto(cfg.signup_url, wait_until="domcontentloaded", timeout=60_000)

    # Step 1: email (plus any other first-screen fields)
    fill_fields(page, cfg, identity, cfg.fields)

    if cfg.pause_for_manual_verification:
        print(
            "  Form filled. If the page shows a CAPTCHA or verification step,\n"
            "  complete it in the browser window now, then press Enter here\n"
            "  to submit (or just press Enter if there is nothing to do)."
        )
        try:
            input("  Press Enter to submit... ")
        except EOFError:
            pass

    page.locator(cfg.submit_selector).first.click()
    page.wait_for_load_state("domcontentloaded", timeout=30_000)
    page.wait_for_timeout(2_000)

    if cfg.auth_mode == "email_code":
        # The code was emailed to the plus-address, which lands in the
        # user's normal Gmail inbox. They type it here; it is used once
        # and never stored.
        if not enter_code(page, cfg, identity):
            return "manual", "no code entered; finish verification in the browser"
        verify = cfg.code_submit_selector or cfg.submit_selector
        page.locator(verify).first.click()
        page.wait_for_load_state("domcontentloaded", timeout=30_000)
        page.wait_for_timeout(2_000)

    # Step 3: first + last name (its own wizard screen, if configured)
    if cfg.name_fields:
        print(f"  Name step: {identity.first_name} {identity.last_name}")
        fill_fields(page, cfg, identity, cfg.name_fields)
        click_and_wait(page, cfg.name_submit_selector)

    # Step 4: birthdate day/month/year (its own screen, if configured)
    if cfg.birthdate_fields:
        print(f"  Birthdate step: {identity.birthdate.isoformat()}")
        fill_fields(page, cfg, identity, cfg.birthdate_fields)
        click_and_wait(page, cfg.profile_submit_selector)
    elif cfg.profile_fields:
        # Name + birthdate together on one screen after the code
        fill_fields(page, cfg, identity, cfg.profile_fields)
        click_and_wait(page, cfg.profile_submit_selector)

    return finish(page, cfg)


def inspect_page(url: str) -> int:
    """List a signup page's form fields and suggest a field mapping.

    This is what makes "just paste the target site" work: fill the target
    URL in the control panel, run --inspect once, and copy the suggested
    mapping back into the panel (or into config.json).
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright is not installed. Run:\n"
              "  pip install -r requirements.txt\n"
              "  playwright install chromium")
        return 2

    guesses = [
        ("email", "{email}"), ("e-mail", "{email}"),
        ("password", "{password}"), ("passwd", "{password}"),
        ("username", "{username}"), ("user_name", "{username}"),
        ("full_name", "{name}"), ("fullname", "{name}"), ("name", "{name}"),
        ("birth", "{birthdate}"), ("dob", "{birthdate}"), ("date_of_birth", "{birthdate}"),
        ("first_name", "{first_name}"), ("firstname", "{first_name}"),
        ("last_name", "{last_name}"), ("lastname", "{last_name}"),
        ("surname", "{last_name}"),
    ]
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=False, channel='chrome')
        except Exception:
            browser = pw.chromium.launch(headless=False)
        try:
            page = browser.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_timeout(1_500)
            elements = page.evaluate(
                """() => [...document.querySelectorAll('input, select, textarea, button')]
                    .map(el => ({
                        tag: el.tagName.toLowerCase(),
                        type: el.getAttribute('type') || '',
                        name: el.getAttribute('name') || '',
                        id: el.id || '',
                        placeholder: el.getAttribute('placeholder') || '',
                        text: (el.innerText || '').trim().slice(0, 40),
                    }))"""
            )
        finally:
            browser.close()

    print(f"Form elements on {url}:\n")
    suggested = []
    for el in elements:
        selector = (
            f"#{el['id']}" if el["id"]
            else f"{el['tag']}[name='{el['name']}']" if el["name"]
            else el["tag"] + (f"[type='{el['type']}']" if el["type"] else "")
        )
        label = " ".join([el["name"], el["id"], el["placeholder"], el["type"]]).lower()
        guess = next((v for k, v in guesses if k in label), "")
        if el["type"] == "email":
            guess = "{email}"
        elif el["type"] == "password":
            guess = "{password}"
        elif el["type"] == "date":
            guess = "{birthdate}"
        print(f"  {selector:40s} type={el['type'] or '-':10s} "
              f"placeholder={el['placeholder']!r} text={el['text']!r}")
        if guess and el["tag"] in ("input", "textarea"):
            suggested.append({"selector": selector, "value": guess, "action": "fill"})

    print("\nSuggested \"fields\" mapping (paste into the control panel / config.json):")
    print(json.dumps(suggested, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Automated signup runner")
    parser.add_argument("--config", default="config.json", help="Config JSON path")
    parser.add_argument("--dry-run", action="store_true",
                        help="Preview generated emails/identities; open no browser")
    parser.add_argument("--inspect", action="store_true",
                        help="List the target page's form fields and suggest a mapping")
    parser.add_argument("--url", default="",
                        help="Target signup URL (overrides signup_url in config)")
    parser.add_argument("--count", type=int, default=None,
                        help="Override count from config")
    args = parser.parse_args(argv)

    if args.inspect:
        url = args.url
        if not url and Path(args.config).exists():
            url = Config.load(Path(args.config)).signup_url
        if not url.startswith(("http://", "https://")):
            print("Set the target site first: fill it in the control panel and "
                  "export config.json, or pass --url https://example.com/signup")
            return 2
        return inspect_page(url)

    cfg_path = Path(args.config)
    if not cfg_path.exists():
        print(f"Config not found: {cfg_path}\n"
              f"Copy config.example.json to config.json and fill it in, "
              f"or export it from the web app.")
        return 2
    cfg = Config.load(cfg_path)
    if args.url:
        cfg.signup_url = args.url
    if args.count is not None:
        cfg.count = args.count

    problems = cfg.validate(dry_run=args.dry_run)
    if problems:
        print("Cannot run yet:")
        for p in problems:
            print(f"  - {p}")
        return 2

    shared_password = None
    if cfg.auth_mode == "email_code":
        shared_password = ""  # passwordless: email + code only
    elif cfg.password_mode == "env":
        shared_password = os.environ.get(cfg.password_env, "")
        if not shared_password and not args.dry_run:
            print(f"password_mode is 'env' but ${cfg.password_env} is not set.")
            return 2
    elif cfg.password_mode == "same_prompt" and not args.dry_run:
        shared_password = getpass.getpass("Password to use for every signup (hidden): ")
        if shared_password != getpass.getpass("Type it again to confirm: "):
            print("Passwords did not match; nothing was submitted.")
            return 2
        if not shared_password:
            print("Password was empty; nothing was submitted.")
            return 2

    if cfg.birthdate_mode == "fixed":
        shared_birthdate = date.fromisoformat(cfg.fixed_birthdate)
    elif cfg.birthdate_mode == "same_generated":
        shared_birthdate = generate_adult_birthdate()
    else:
        shared_birthdate = None  # fresh adult birthdate per signup

    shared_name = generate_name() if cfg.name_mode == "same_generated" else None
    identities = [make_identity(cfg, cfg.start_index + i, shared_password,
                                shared_birthdate, shared_name)
                  for i in range(cfg.count)]

    if args.dry_run:
        print(f"Dry run — {cfg.count} identit{'y' if cfg.count == 1 else 'ies'} "
              f"for {cfg.signup_url or '(target not decided yet)'}:")
        for ident in identities:
            print(f"  {ident.email}  name={ident.first_name} {ident.last_name}  "
                  f"birthdate={ident.birthdate.isoformat()}")
        print("No browser opened, nothing submitted.")
        return 0

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright is not installed. Run:\n"
              "  pip install -r requirements.txt\n"
              "  playwright install chromium")
        return 2

    results_path = Path(cfg.results_csv)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=cfg.headless)
        try:
            for i, identity in enumerate(identities):
                print(f"[{i + 1}/{cfg.count}] Signing up {identity.email} ...")
                context = browser.new_context()  # fresh cookies per signup
                page = context.new_page()
                try:
                    status, detail = run_signup(page, cfg, identity)
                except Exception as exc:  # keep going; record the failure
                    status, detail = "failed", f"{type(exc).__name__}: {exc}"
                finally:
                    context.close()
                print(f"  -> {status}: {detail}")
                append_result(results_path, {
                    "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                    "email": identity.email,
                    "username": identity.username,
                    "first_name": identity.first_name,
                    "last_name": identity.last_name,
                    "birthdate": identity.birthdate.isoformat(),
                    "password": "(passwordless: email + code)" if cfg.auth_mode == "email_code" else identity.password if cfg.password_mode == "generate" else "(same password, not stored)",
                    "status": status,
                    "detail": detail,
                    "signup_url": cfg.signup_url,
                })
                if i + 1 < len(identities) and cfg.delay_between_seconds > 0:
                    time.sleep(cfg.delay_between_seconds)
        finally:
            browser.close()

    print(f"Done. Results saved to {results_path} "
          f"(import this file back into the web app to track them).")
    return 0

# ==========================================================================
# ALL-IN-ONE LOCAL APP
# One program: control panel (HTML in your browser) + signup runner.
# Run:  python app.py        then open http://127.0.0.1:8765
# Or double-click start.bat (Windows) / start.sh (Mac/Linux).
# To make a Windows .exe: run make_exe.bat (uses PyInstaller).
# ==========================================================================

import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = {
    "running": False,
    "waiting_code": False,
    "log": [],
    "results": [],
}
CODE_EVENT = threading.Event()
CODE_VALUE = {"code": ""}


def log(msg: str) -> None:
    STATE["log"].append(str(msg))
    print(msg)


# Override the terminal code prompt: ask in the web UI instead.
def enter_code(page, cfg, identity) -> bool:  # noqa: F811
    log(f"Verification code sent to {identity.email} — check your Gmail, "
        f"then type the code in the app and click Submit code.")
    STATE["waiting_code"] = True
    STATE["current_email"] = identity.email
    STATE["code_requested_at"] = time.time()
    CODE_EVENT.clear()
    CODE_VALUE["code"] = ""
    CODE_EVENT.wait(timeout=600)
    STATE["waiting_code"] = False
    code = CODE_VALUE["code"].strip()
    if not code:
        return False
    boxes = detect_code_boxes(page, cfg.code_selector)
    boxes.first.wait_for(state="visible", timeout=15_000)
    if boxes.count() >= len(code) and boxes.count() > 1:
        for i, digit in enumerate(code):
            boxes.nth(i).fill(digit)
    else:
        boxes.first.fill(code)
    return True


def build_config(data: dict) -> Config:
    """Turn the form into a Config. Preset flow, or custom steps JSON."""
    cfg = Config(
        signup_url=data.get("signup_url", "").strip(),
        base_gmail=data.get("base_gmail", "").strip(),
        tag_prefix=data.get("tag_prefix", "signup").strip() or "signup",
        start_index=int(data.get("start_index", 1) or 1),
        count=int(data.get("count", 1) or 1),
        auth_mode="email_code",
        code_selector=data.get("code_selector") or "input[name='code']",
        code_length=int(data.get("code_length", 6) or 6),
        name_mode=data.get("name_mode", "generate"),
        fixed_first_name=data.get("fixed_first_name", ""),
        fixed_last_name=data.get("fixed_last_name", ""),
        birthdate_mode=data.get("birthdate_mode", "generate_adult"),
        fixed_birthdate=data.get("fixed_birthdate", ""),
        delay_between_seconds=float(data.get("delay", 5) or 5),
        pause_for_manual_verification=False,
    )
    steps_json = (data.get("steps_json") or "").strip()
    if steps_json:
        raw = json.loads(steps_json)
        cfg.steps = [
            Step(name=s.get("name", "Step"), type=s.get("type", "form"),
                 fields=[FieldMapping(**f) for f in s.get("fields", [])],
                 submit_selector=s.get("submit_selector", ""))
            for s in raw
        ]
        return cfg
    btn = "button[type='submit']"
    cfg.steps = [
        Step("Email", "form",
             [FieldMapping(data.get("email_selector") or "input[name='email']", "{email}")], btn),
        Step("Verification code", "code", [], btn),
        Step("Name", "form",
             [FieldMapping(data.get("first_name_selector") or "input[name='first_name']", "{first_name}"),
              FieldMapping(data.get("last_name_selector") or "input[name='last_name']", "{last_name}")], btn),
        Step("Birthdate", "form",
             [FieldMapping(data.get("birth_day_selector") or "input[name='birth_day']", "{birth_day}"),
              FieldMapping(data.get("birth_month_selector") or "input[name='birth_month']", "{birth_month}"),
              FieldMapping(data.get("birth_year_selector") or "input[name='birth_year']", "{birth_year}")], btn),
    ]
    return cfg


def run_job(data: dict) -> None:
    STATE["running"] = True
    try:
        cfg = build_config(data)
        problems = cfg.validate(dry_run=bool(data.get("dry_run")))
        if problems:
            for p in problems:
                log("Cannot run: " + p)
            return
        shared_birthdate = (
            date.fromisoformat(cfg.fixed_birthdate) if cfg.birthdate_mode == "fixed"
            else generate_adult_birthdate() if cfg.birthdate_mode == "same_generated"
            else None
        )
        shared_name = generate_name() if cfg.name_mode == "same_generated" else None
        identities = [
            make_identity(cfg, cfg.start_index + i, "", shared_birthdate, shared_name)
            for i in range(cfg.count)
        ]
        if data.get("dry_run"):
            for ident in identities:
                log(f"[dry run] {ident.email}  {ident.first_name} {ident.last_name}  "
                    f"birthdate {ident.birthdate.isoformat()}")
            log("Dry run done — nothing submitted.")
            return
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            log("Playwright is not installed. Run: pip install playwright "
                "&& playwright install chromium")
            return
        results_path = Path("results.csv")
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(headless=False, channel='chrome')
            except Exception:
                browser = pw.chromium.launch(headless=False)
            try:
                for i, identity in enumerate(identities):
                    log(f"[{i + 1}/{cfg.count}] Signing up {identity.email} ...")
                    context = browser.new_context()
                    page = context.new_page()
                    try:
                        status, detail = run_signup(page, cfg, identity)
                    except Exception as exc:
                        status, detail = "failed", f"{type(exc).__name__}: {exc}"
                    finally:
                        context.close()
                    log(f"  -> {status}: {detail}")
                    row = {
                        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                        "email": identity.email,
                        "first_name": identity.first_name,
                        "last_name": identity.last_name,
                        "birthdate": identity.birthdate.isoformat(),
                        "status": status,
                        "detail": detail,
                        "signup_url": cfg.signup_url,
                    }
                    STATE["results"].append(row)
                    append_result(results_path, row)
                    if i + 1 < len(identities):
                        time.sleep(cfg.delay_between_seconds)
            finally:
                browser.close()
        log("Done. Results saved to results.csv")
    except Exception as exc:
        log(f"Error: {type(exc).__name__}: {exc}")
    finally:
        STATE["running"] = False
        STATE["waiting_code"] = False


HTML = """<!doctype html><html><head><meta charset="utf-8">
<title>Signup Bot</title><meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{font-family:system-ui,sans-serif;max-width:760px;margin:24px auto;padding:0 16px;background:#111;color:#eee}
h1{font-size:22px} label{display:block;margin:12px 0 4px;font-size:13px;color:#bbb}
input,select,textarea{width:100%;padding:9px;border-radius:8px;border:1px solid #444;background:#1c1c1c;color:#eee;box-sizing:border-box}
button{padding:11px 18px;border:0;border-radius:9px;background:#4f7cff;color:#fff;font-weight:600;cursor:pointer;margin:14px 8px 0 0}
button.secondary{background:#333} .row{display:grid;grid-template-columns:1fr 1fr;gap:12px}
#log{background:#000;border:1px solid #333;border-radius:9px;padding:12px;height:220px;overflow:auto;white-space:pre-wrap;font-size:13px}
#codebox{display:none;background:#2a2100;border:1px solid #a80;padding:14px;border-radius:9px;margin-top:14px}
small{color:#999}
</style></head><body>
<h1>Signup Bot — all in one</h1>
<p><small>Flow: Email → Code → First/Last name → Birthdate (day/month/year).
Use only on sites you own or have permission to automate.</small></p>
<label>Target signup URL</label><input id="signup_url" placeholder="https://your-site.example/signup">
<div class="row"><div><label>Your Gmail</label><input id="base_gmail" placeholder="you@gmail.com"></div>
<div><label>Tag pattern (after the +)</label><input id="tag_prefix" value="signup"></div></div>
<div class="row"><div><label>How many signups</label><input id="count" type="number" value="1" min="1"></div>
<div><label>Start number</label><input id="start_index" type="number" value="1" min="1"></div></div>
<div class="row"><div><label>Name</label><select id="name_mode">
<option value="generate">Random name each time</option>
<option value="same_generated">Same random name for all</option>
<option value="fixed">Fixed name (below)</option></select></div>
<div><label>Birthdate</label><select id="birthdate_mode">
<option value="generate_adult">Random adult date each time</option>
<option value="same_generated">Same random date for all</option>
<option value="fixed">Fixed date (below)</option></select></div></div>
<div class="row"><div><label>Fixed first name</label><input id="fixed_first_name"></div>
<div><label>Fixed last name</label><input id="fixed_last_name"></div></div>
<label>Fixed birthdate (YYYY-MM-DD)</label><input id="fixed_birthdate" placeholder="1995-03-14">
<details><summary style="margin-top:16px;cursor:pointer">Advanced: field selectors / custom steps</summary>
<label>Email field</label><input id="email_selector" value="input[name='email']">
<label>Code field</label><input id="code_selector" value="input[name='code']">
<div class="row"><div><label>First name field</label><input id="first_name_selector" value="input[name='first_name']"></div>
<div><label>Last name field</label><input id="last_name_selector" value="input[name='last_name']"></div></div>
<div class="row"><div><label>Birth day field</label><input id="birth_day_selector" value="input[name='birth_day']"></div>
<div><label>Birth month field</label><input id="birth_month_selector" value="input[name='birth_month']"></div></div>
<label>Birth year field</label><input id="birth_year_selector" value="input[name='birth_year']">
<label>Custom steps JSON (optional — overrides the preset; for other signup flows)</label>
<textarea id="steps_json" rows="6" placeholder='[{"name":"Email","type":"form","fields":[{"selector":"input[name=email]","value":"{email}","action":"fill"}],"submit_selector":"button[type=submit]"}]'></textarea>
</details>
<button onclick="run(false)">▶ Run signup</button>
<button class="secondary" onclick="run(true)">Dry run (preview only)</button>
<div id="codebox"><b>Enter the verification code from your Gmail:</b>
<input id="code" style="margin-top:8px" placeholder="123456">
<button onclick="submitCode()">Submit code</button></div>
<h3>Log</h3><div id="log"></div>
<script>
const ids=["signup_url","base_gmail","tag_prefix","count","start_index","name_mode","birthdate_mode",
"fixed_first_name","fixed_last_name","fixed_birthdate","email_selector","code_selector",
"first_name_selector","last_name_selector","birth_day_selector","birth_month_selector",
"birth_year_selector","steps_json"];
async function run(dry){
  const data={dry_run:dry};
  ids.forEach(id=>data[id]=document.getElementById(id).value);
  await fetch("/api/run",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)});
}
async function submitCode(){
  await fetch("/api/code",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({code:document.getElementById("code").value})});
  document.getElementById("code").value="";
}
setInterval(async()=>{
  const s=await (await fetch("/api/status")).json();
  document.getElementById("log").textContent=s.log.join("\\n");
  document.getElementById("codebox").style.display=s.waiting_code?"block":"none";
},800);
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/status":
            self._json(STATE)
        else:
            body = HTML.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        data = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/api/run":
            if STATE["running"]:
                self._json({"ok": False, "error": "already running"}, 409)
                return
            threading.Thread(target=run_job, args=(data,), daemon=True).start()
            self._json({"ok": True})
        elif self.path == "/api/code":
            CODE_VALUE["code"] = data.get("code", "")
            CODE_EVENT.set()
            self._json({"ok": True})
        else:
            self._json({"ok": False}, 404)


def app_main() -> int:
    port = 8765
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}"
    print(f"Signup Bot is running at {url}  (Ctrl+C to stop)")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0



# ---------------------------------------------------------------------------
# Email verification viewer (Gmail via IMAP) + automatic code filling
#
# The viewer logs into Gmail over IMAP with a Google *App Password*
# (Google Account -> Security -> 2-Step Verification -> App passwords).
# The app password is kept only in memory for this session: it is never
# written to disk, config, results, or logs. Verification codes are likewise
# never stored -- they are passed straight to the signup page.
# ---------------------------------------------------------------------------

import html as _html
import imaplib
import re as _re
import email as _email
from email.header import decode_header as _decode_header
from email.utils import parsedate_to_datetime as _parsedate

MAILBOX = {"gmail": "", "app_password": "", "messages": [], "connected": False}
STATE.setdefault("current_email", "")
STATE.setdefault("code_requested_at", 0.0)


def _decode_hdr(value: str) -> str:
    parts = []
    for chunk, enc in _decode_header(value or ""):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(enc or "utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts).strip()


def _body_text(msg) -> str:
    plain, rich = "", ""
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype not in ("text/plain", "text/html"):
                continue
            try:
                payload = part.get_payload(decode=True) or b""
                text = payload.decode(part.get_content_charset() or "utf-8",
                                      errors="replace")
            except Exception:
                continue
            if ctype == "text/plain" and not plain:
                plain = text
            elif ctype == "text/html" and not rich:
                rich = text
    else:
        try:
            payload = msg.get_payload(decode=True) or b""
            plain = payload.decode(msg.get_content_charset() or "utf-8",
                                   errors="replace")
        except Exception:
            plain = ""
    if plain.strip():
        return plain.strip()
    if rich:
        text = _re.sub(r"(?is)<(script|style).*?</\1>", " ", rich)
        text = _re.sub(r"(?s)<[^>]+>", " ", text)
        return _re.sub(r"\s+", " ", _html.unescape(text)).strip()
    return ""


_CODE_KEYWORDS = ("code", "verification", "verify", "otp", "one-time",
                  "one time", "pin", "confirm", "security")


def extract_code(subject: str, body: str) -> str:
    """Best-guess verification code from an email. Keyword-nearby wins."""
    text = f"{subject}\n{body}"
    candidates = []  # (score, position, code)
    for m in _re.finditer(r"(?<!\d)(\d{4,8})(?!\d)", text):
        window = text[max(0, m.start() - 80):m.start()].lower()
        score = sum(2 for kw in _CODE_KEYWORDS if kw in window)
        if len(m.group(1)) == 6:
            score += 1
        candidates.append((score, -m.start(), m.group(1)))
    for m in _re.finditer(r"(?<![A-Za-z0-9])([A-Z0-9]{6})(?![A-Za-z0-9])", text):
        if m.group(1).isdigit():
            continue
        window = text[max(0, m.start() - 80):m.start()].lower()
        score = sum(2 for kw in _CODE_KEYWORDS if kw in window)
        if score:
            candidates.append((score, -m.start(), m.group(1)))
    if not candidates:
        return ""
    candidates.sort(reverse=True)
    return candidates[0][2]


def fetch_messages(gmail: str, app_password: str, limit: int = 20,
                   recipient: str = "") -> list[dict]:
    """Latest inbox messages (newest first). Read-only; marks nothing read."""
    gmail = gmail.strip()
    app_password = app_password.replace(" ", "")
    if not gmail or not app_password:
        raise ValueError("Enter your base Gmail and a Google App Password first.")
    conn = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=30)
    try:
        conn.login(gmail, app_password)
        conn.select("INBOX", readonly=True)
        if recipient:
            status, data = conn.search(None, "TO", f'"{recipient}"')
            if status != "OK" or not data or not data[0]:
                status, data = conn.search(None, "ALL")
        else:
            status, data = conn.search(None, "ALL")
        ids = (data[0].split() if data and data[0] else [])[-limit:]
        messages = []
        for mid in reversed(ids):
            status, fetched = conn.fetch(mid, "(BODY.PEEK[])")
            if status != "OK" or not fetched or not fetched[0]:
                continue
            raw = fetched[0][1]
            msg = _email.message_from_bytes(raw)
            subject = _decode_hdr(msg.get("Subject", ""))
            body = _body_text(msg)
            try:
                when = _parsedate(msg.get("Date", ""))
                ts = when.timestamp() if when else 0.0
            except Exception:
                ts = 0.0
            messages.append({
                "id": mid.decode(errors="replace"),
                "from": _decode_hdr(msg.get("From", "")),
                "to": _decode_hdr(msg.get("To", "")),
                "subject": subject,
                "date": msg.get("Date", ""),
                "timestamp": ts,
                "body": body[:8000],
                "code": extract_code(subject, body),
            })
        return messages
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def submit_code(code: str) -> None:
    CODE_VALUE["code"] = code.strip()
    CODE_EVENT.set()


def auto_fill_worker(auto_enabled) -> None:
    """While a signup waits for its code, poll Gmail and fill it automatically.

    Only accepts a message addressed to the exact plus-address being signed
    up, received after the code was requested, so an old code is never reused.
    """
    handled_for = ""
    while True:
        time.sleep(3)
        if not (STATE.get("waiting_code") and auto_enabled()
                and MAILBOX["connected"] and STATE.get("current_email")):
            continue
        target = STATE["current_email"]
        if handled_for == target + str(STATE.get("code_requested_at")):
            continue
        try:
            messages = fetch_messages(MAILBOX["gmail"], MAILBOX["app_password"],
                                      limit=10, recipient=target)
        except Exception as exc:
            log(f"Email viewer: could not check Gmail ({type(exc).__name__}). "
                f"You can still type the code manually.")
            time.sleep(12)
            continue
        MAILBOX["messages"] = messages
        since = STATE.get("code_requested_at", 0) - 120  # small clock slack
        for msg in messages:
            if not msg["code"]:
                continue
            if target.lower() not in msg["to"].lower():
                continue
            if msg["timestamp"] and msg["timestamp"] < since:
                continue
            log(f"Email viewer: found verification code for {target} "
                f"— filling it automatically.")
            handled_for = target + str(STATE.get("code_requested_at"))
            submit_code(msg["code"])
            break


# ---------------------------------------------------------------------------
# Desktop window (Tkinter — no browser tab for the panel)
# ---------------------------------------------------------------------------

def desktop_main() -> int:
    import tkinter as tk
    from tkinter import ttk, messagebox

    root = tk.Tk()
    root.title("Signup Bot")
    root.geometry(f"1180x{min(820, root.winfo_screenheight() - 80)}")
    root.minsize(900, 560)

    vars_ = {}
    def var(name, default=""):
        vars_[name] = tk.StringVar(value=default)
        return vars_[name]

    auto_fill = tk.BooleanVar(value=True)
    status_var = tk.StringVar(value="Ready.")
    code_var = tk.StringVar()
    detected_var = tk.StringVar(value="Detected code: —")

    main_frame = ttk.Frame(root, padding=10)
    main_frame.pack(fill="both", expand=True)

    # Left column scrolls (mouse wheel + scrollbar) so nothing is cut off
    # on shorter screens.
    left_canvas = tk.Canvas(main_frame, width=330, highlightthickness=0)
    left_scroll = ttk.Scrollbar(main_frame, orient="vertical",
                                command=left_canvas.yview)
    left_canvas.configure(yscrollcommand=left_scroll.set)
    left_canvas.pack(side="left", fill="y")
    left_scroll.pack(side="left", fill="y", padx=(0, 10))
    left = ttk.Frame(left_canvas)
    left_window = left_canvas.create_window((0, 0), window=left, anchor="nw")
    left.bind("<Configure>", lambda e: left_canvas.configure(
        scrollregion=left_canvas.bbox("all")))
    left_canvas.bind("<Configure>", lambda e: left_canvas.itemconfigure(
        left_window, width=e.width))

    def _wheel(event):
        left_canvas.yview_scroll(int(-event.delta / 120), "units")
    left_canvas.bind("<Enter>", lambda e: left_canvas.bind_all(
        "<MouseWheel>", _wheel))
    left_canvas.bind("<Leave>", lambda e: left_canvas.unbind_all(
        "<MouseWheel>"))

    right = ttk.Frame(main_frame)
    right.pack(side="right", fill="both", expand=True)

    def field(parent, label, name, default="", width=42, show=None):
        ttk.Label(parent, text=label).pack(anchor="w", pady=(6, 0))
        entry = ttk.Entry(parent, textvariable=var(name, default),
                          width=width, show=show or "")
        entry.pack(fill="x")
        return entry

    ttk.Label(left, text="Signup Bot", font=("", 16, "bold")).pack(anchor="w")
    ttk.Label(left, text="Email → code → name → birthdate",
              foreground="#666").pack(anchor="w")

    field(left, "Target signup URL", "signup_url", "https://example.com/signup")
    field(left, "Base Gmail", "base_gmail", "you@gmail.com")
    row = ttk.Frame(left); row.pack(fill="x", pady=(6, 0))
    for label, name, default in (("Tag prefix", "tag_prefix", "signup"),
                                 ("Count", "count", "1"),
                                 ("Start #", "start_index", "1")):
        cell = ttk.Frame(row); cell.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ttk.Label(cell, text=label).pack(anchor="w")
        ttk.Entry(cell, textvariable=var(name, default), width=10).pack(fill="x")

    ttk.Label(left, text="Name").pack(anchor="w", pady=(8, 0))
    ttk.Combobox(left, textvariable=var("name_mode", "generate"),
                 values=["generate", "same_generated", "fixed"],
                 state="readonly").pack(fill="x")
    field(left, "Fixed first / last name (if fixed)", "fixed_first_name")
    field(left, "", "fixed_last_name")

    ttk.Label(left, text="Birthdate").pack(anchor="w", pady=(8, 0))
    ttk.Combobox(left, textvariable=var("birthdate_mode", "generate_adult"),
                 values=["generate_adult", "same_generated", "fixed"],
                 state="readonly").pack(fill="x")
    field(left, "Fixed birthdate YYYY-MM-DD (if fixed)", "fixed_birthdate")

    adv = ttk.LabelFrame(left, text="Advanced selectors (optional)", padding=8)
    adv.pack(fill="x", pady=(12, 0))
    for label, name, default in (
            ("Email", "email_selector", "input[name='email']"),
            ("Code", "code_selector", "input[name='code']"),
            ("First name", "first_name_selector", "input[name='first_name']"),
            ("Last name", "last_name_selector", "input[name='last_name']"),
            ("Birth day", "birth_day_selector", "input[name='birth_day']"),
            ("Birth month", "birth_month_selector", "input[name='birth_month']"),
            ("Birth year", "birth_year_selector", "input[name='birth_year']")):
        ttk.Label(adv, text=label).pack(anchor="w")
        ttk.Entry(adv, textvariable=var(name, default), width=42).pack(fill="x")

    # --- Email verification viewer ---
    viewer = ttk.LabelFrame(right, text="Email verification viewer (Gmail)",
                            padding=8)
    viewer.pack(fill="both", expand=True)
    ttk.Label(viewer, wraplength=560, foreground="#666", text=(
        "Uses a Google App Password (Google Account → Security → "
        "2-Step Verification → App passwords). Kept in memory only, "
        "never saved.")).pack(anchor="w")
    pw_row = ttk.Frame(viewer); pw_row.pack(fill="x", pady=(6, 0))
    ttk.Entry(pw_row, textvariable=var("app_password"),
              show="•", width=30).pack(side="left", fill="x", expand=True)
    connect_btn = ttk.Button(pw_row, text="Connect & load inbox")
    connect_btn.pack(side="left", padx=(6, 0))
    refresh_btn = ttk.Button(pw_row, text="Refresh")
    refresh_btn.pack(side="left", padx=(6, 0))
    ttk.Checkbutton(viewer, text="Automatically fill the verification code "
                                 "when it arrives",
                    variable=auto_fill).pack(anchor="w", pady=(6, 0))

    listbox = tk.Listbox(viewer, height=8)
    listbox.pack(fill="x", pady=(6, 0))
    preview = tk.Text(viewer, height=10, wrap="word")
    preview.pack(fill="both", expand=True, pady=(6, 0))
    code_row = ttk.Frame(viewer); code_row.pack(fill="x", pady=(6, 0))
    ttk.Label(code_row, textvariable=detected_var).pack(side="left")
    use_btn = ttk.Button(code_row, text="Use this code now")
    use_btn.pack(side="right")

    # --- Run controls + manual code fallback + log ---
    controls = ttk.Frame(right); controls.pack(fill="x", pady=(10, 0))
    dry_btn = ttk.Button(controls, text="Dry run")
    dry_btn.pack(side="left")
    run_btn = ttk.Button(controls, text="▶ Run signup")
    run_btn.pack(side="left", padx=(8, 0))
    ttk.Label(controls, text="Manual code:").pack(side="left", padx=(16, 4))
    ttk.Entry(controls, textvariable=code_var, width=14).pack(side="left")
    ttk.Button(controls, text="Submit code",
               command=lambda: submit_code(code_var.get())).pack(side="left", padx=(6, 0))
    ttk.Label(right, textvariable=status_var, foreground="#666").pack(anchor="w", pady=(6, 0))
    log_box = tk.Text(right, height=9, wrap="word", state="disabled")
    log_box.pack(fill="both", expand=True, pady=(4, 0))

    def collect(dry_run=False):
        data = {name: v.get().strip() for name, v in vars_.items()
                if name != "app_password"}
        data["dry_run"] = dry_run
        return data

    def start(dry_run=False):
        if STATE["running"]:
            messagebox.showinfo("Signup Bot", "A run is already in progress.")
            return
        threading.Thread(target=run_job, args=(collect(dry_run),),
                         daemon=True).start()

    dry_btn.config(command=lambda: start(dry_run=True))
    run_btn.config(command=lambda: start(dry_run=False))

    def show_messages(messages):
        MAILBOX["messages"] = messages
        listbox.delete(0, "end")
        for msg in messages:
            code = f"  [code: {msg['code']}]" if msg["code"] else ""
            listbox.insert("end", f"{msg['subject'] or '(no subject)'} — "
                                  f"{msg['from']}{code}")
        if messages:
            listbox.selection_set(0)
            on_select()

    def on_select(_event=None):
        sel = listbox.curselection()
        if not sel or sel[0] >= len(MAILBOX["messages"]):
            return
        msg = MAILBOX["messages"][sel[0]]
        preview.delete("1.0", "end")
        preview.insert("end", f"From: {msg['from']}\nTo: {msg['to']}\n"
                              f"Subject: {msg['subject']}\nDate: {msg['date']}\n\n"
                              f"{msg['body']}")
        detected_var.set(f"Detected code: {msg['code'] or '—'}")

    listbox.bind("<<ListboxSelect>>", on_select)

    def load_inbox():
        gmail = vars_["base_gmail"].get().strip()
        password = vars_["app_password"].get()
        status_var.set("Connecting to Gmail…")

        def work():
            try:
                messages = fetch_messages(gmail, password, limit=20)
            except Exception as exc:
                MAILBOX["connected"] = False
                root.after(0, lambda: status_var.set(
                    f"Gmail connection failed: {exc}"))
                return
            MAILBOX.update(gmail=gmail, app_password=password.replace(" ", ""),
                           connected=True)
            root.after(0, lambda: (show_messages(messages),
                                   status_var.set(
                                       f"Connected — {len(messages)} messages. "
                                       f"Auto-fill is "
                                       f"{'ON' if auto_fill.get() else 'OFF'}.")))
        threading.Thread(target=work, daemon=True).start()

    connect_btn.config(command=load_inbox)
    refresh_btn.config(command=load_inbox)

    def use_code():
        sel = listbox.curselection()
        if sel and sel[0] < len(MAILBOX["messages"]):
            code = MAILBOX["messages"][sel[0]]["code"]
            if code:
                code_var.set(code)
                submit_code(code)
                status_var.set("Code submitted to the signup page.")
                return
        messagebox.showinfo("Signup Bot", "No code detected in that email.")

    use_btn.config(command=use_code)

    threading.Thread(target=auto_fill_worker,
                     args=(lambda: auto_fill.get(),), daemon=True).start()

    seen = {"log": 0}
    def poll():
        lines = STATE["log"][seen["log"]:]
        if lines:
            seen["log"] = len(STATE["log"])
            log_box.config(state="normal")
            for line in lines:
                log_box.insert("end", line + "\n")
            log_box.see("end")
            log_box.config(state="disabled")
        if STATE.get("waiting_code"):
            status_var.set("Waiting for verification code… "
                           + ("watching Gmail automatically."
                              if MAILBOX["connected"] and auto_fill.get()
                              else "connect Gmail above, or type it manually."))
        elif STATE["running"]:
            status_var.set("Running…")
        root.after(500, poll)

    poll()
    root.mainloop()
    return 0


if __name__ == "__main__":
    # No arguments -> desktop window. --web -> browser panel. Else CLI runner.
    if "--web" in sys.argv:
        sys.exit(app_main())
    if len(sys.argv) > 1:
        sys.exit(main())
    try:
        sys.exit(desktop_main())
    except Exception:
        # No display / Tkinter unavailable: fall back to the browser panel.
        sys.exit(app_main())
