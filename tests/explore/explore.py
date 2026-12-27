#!/usr/bin/env python3
"""Step-by-step browser explorer for web applications.

Uses a live web app the way a person does—one shell command per step—against a real
local backend and seeded data. After each step it prints the page state (URL, open
dialogs, focus, console/network errors, layout warnings, ARIA accessibility tree diff)
and saves a screenshot.

Usage:
    python3 explore.py start --url http://127.0.0.1:3000 [--device desktop|phone]
    python3 explore.py do STEP...
    python3 explore.py do audit
    python3 explore.py coverage
    python3 explore.py stop

Run inside a Docker Playwright container by launching `_serve` as the container
command and invoking `opening`, `do`, `coverage`, and `finish` with `docker exec`.

Requires Python 3.10+ and Playwright (`pip install playwright && playwright install chromium`).
"""

import argparse
import asyncio
import bisect
import difflib
import hashlib
import json
import os
import posixpath
import re
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.parse
import urllib.request
import zlib

# Register project-specific steps here, e.g. triggering a webhook or incoming email.
# Each handler has signature: async def handler(session, arguments: list[str]) -> None
def _post_fake(url: str, payload: dict) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


async def _step_provider(provider: str, env_var: str, default_url: str, session, arguments: list[str]) -> None:
    if not arguments:
        extra = " | simplefin token (types a new one)" if provider == "simplefin" else ""
        raise StepFailed(f"Usage: {provider} fail 401|500|network|none | {provider} reset{extra}")
    base = os.environ.get(env_var, default_url).rstrip("/")
    action = arguments[0]
    if action == "reset":
        _post_fake(f"{base}/_control/reset", {})
        return
    if action == "fail":
        if len(arguments) < 2:
            raise StepFailed(f"Usage: {provider} fail 401|500|network|none")
        mode = None if arguments[1] == "none" else arguments[1]
        _post_fake(f"{base}/_control/fail", {"mode": mode})
        return
    raise StepFailed(f"Unknown {provider} subcommand: {action}")


async def step_simplefin(session, arguments: list[str]) -> None:
    if arguments == ["token"]:
        base = os.environ.get("SIMPLEFIN_FAKE_URL", "http://127.0.0.1:9191").rstrip("/")
        token = _post_fake(f"{base}/_control/token", {})["token"]
        await session.type_text([token])  # into the field that has the focus
        return
    await _step_provider("simplefin", "SIMPLEFIN_FAKE_URL", "http://127.0.0.1:9191", session, arguments)


async def step_plaid(session, arguments: list[str]) -> None:
    base = os.environ.get("PLAID_FAKE_URL", "http://127.0.0.1:9192").rstrip("/")
    match arguments:
        case ["reset"]:
            _post_fake(f"{base}/_control/reset", {})
        case ["fail", code]:
            _post_fake(f"{base}/_control/fail", {"code": code})
        case ["connect" | "give_up" | "finish" as does]:
            _post_fake(f"{base}/_control/person", {"does": does})
        case _:
            raise StepFailed("Usage: plaid connect | give_up | finish | fail CODE | reset")


CUSTOM_STEPS: dict = {
    "simplefin": step_simplefin,
    "plaid": step_plaid,
}

DEVICES = {
    "desktop": {"viewport": {"width": 1280, "height": 800}},
    "phone": {
        "viewport": {"width": 390, "height": 844},
        "device_scale_factor": 2,
        "is_mobile": True,
        "has_touch": True,
    },
}

ACTION_TIMEOUT_MS = 5_000
PAGE_ANSWER_SECONDS = 5
DAEMON_TIMEOUT_SECONDS = 60
QUIET_SECONDS = 0.3
SETTLE_LIMIT_SECONDS = 5
SCROLL_PIXELS = 600
TOUCH_MOVES_PER_SWIPE = 10
TOUCH_MOVE_SECONDS = 0.03
FINGER_HOLD_SECONDS = 0.2
NARROWEST_OUTSIDE_PIXELS = 16
LONGEST_WAIT_SECONDS = 30
MOST_CHANGED_LINES = 80
MOST_LISTED_MATCHES = 10
UNREACHABLE_EXIT = 3

COV_NOT_CODE = 0
COV_NEVER_RAN = 1
COV_RAN = 2

FOCUS_TAKES_TYPING_JS = r"""(() => {
  const el = document.activeElement;
  if (el === null || el.disabled || el instanceof HTMLIFrameElement) return false;
  if (el instanceof HTMLTextAreaElement) return !el.readOnly;
  if (el instanceof HTMLInputElement) {
    return !el.readOnly && ["text", "search", "email", "url", "tel", "password", "number"].includes(el.type);
  }
  return Boolean(el.isContentEditable);
})()"""

OPEN_DIALOGS_JS = r"""(() => {
  const candidates = [...document.querySelectorAll('dialog[open], [role="dialog"], [role="alertdialog"]')];
  return candidates
    .filter((el) => {
      const style = getComputedStyle(el);
      if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") return false;
      const rect = el.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0;
    })
    .map((el) => {
      const labelledBy = el.getAttribute("aria-labelledby");
      let label = el.getAttribute("aria-label") || "";
      if (!label && labelledBy) {
        label = labelledBy
          .split(/\s+/)
          .map((id) => document.getElementById(id)?.innerText?.trim() || "")
          .filter(Boolean)
          .join(" ");
      }
      if (!label) {
        label = el.querySelector("h1, h2, h3, [role='heading']")?.innerText?.trim() || "";
      }
      return label || "(unnamed dialog)";
    });
})()"""

LARGEST_STRIP_OUTSIDE_DIALOG_JS = r"""(() => {
  const visible = (el) => {
    const style = getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden") return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  let dialogs = [...document.querySelectorAll("dialog:modal")].filter(visible);
  if (dialogs.length === 0) {
    dialogs = [...document.querySelectorAll('[role="dialog"][aria-modal="true"], [role="alertdialog"]')].filter(visible);
  }
  if (dialogs.length === 0) {
    dialogs = [...document.querySelectorAll('dialog[open], [role="dialog"]')].filter(visible);
  }
  if (dialogs.length === 0) return null;
  const box = dialogs[dialogs.length - 1].getBoundingClientRect();
  const width = document.documentElement.clientWidth;
  const height = document.documentElement.clientHeight;
  const clamp = (value, limit) => Math.min(Math.max(value, 0), limit);
  const top = clamp(box.top, height);
  const bottom = clamp(box.bottom, height);
  const left = clamp(box.left, width);
  const right = clamp(box.right, width);
  const strips = [
    { x: width / 2, y: top / 2, thickness: top, area: width * top },
    { x: width / 2, y: (bottom + height) / 2, thickness: height - bottom, area: width * (height - bottom) },
    { x: left / 2, y: height / 2, thickness: left, area: left * height },
    { x: (right + width) / 2, y: height / 2, thickness: width - right, area: (width - right) * height },
  ];
  return strips.reduce((largest, strip) => (strip.area > largest.area ? strip : largest));
})()"""

QUICK_LAYOUT_CHECK_JS = r"""(() => {
  const warnings = [];
  const doc = document.documentElement;
  const overflowX = Math.round(doc.scrollWidth - doc.clientWidth);
  if (overflowX > 1) {
    warnings.push(`horizontal page overflow of ${overflowX}px (scrollWidth=${doc.scrollWidth}, viewport=${doc.clientWidth})`);
  }
  const brokenImages = [];
  for (const img of document.querySelectorAll("img")) {
    const style = getComputedStyle(img);
    if (style.display === "none" || style.visibility === "hidden") continue;
    if (img.complete && img.naturalWidth === 0) {
      brokenImages.push(img.getAttribute("alt") || img.getAttribute("src") || "(unnamed img)");
    }
  }
  if (brokenImages.length > 0) {
    warnings.push(`broken image(s): ${brokenImages.slice(0, 5).join(", ")}`);
  }
  const active = document.activeElement;
  if (active && active !== document.body && active !== document.documentElement) {
    const rect = active.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) {
      const tag = active.tagName.toLowerCase();
      warnings.push(`focused element <${tag}> has zero size (${Math.round(rect.width)}x${Math.round(rect.height)})`);
    }
  }
  return warnings;
})()"""

FULL_VISUAL_AUDIT_JS = r"""((isTouch) => {
  const vw = document.documentElement.clientWidth;
  const vh = document.documentElement.clientHeight;
  const isVisible = (el) => {
    const style = getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden" || parseFloat(style.opacity) === 0) {
      return false;
    }
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const describe = (el) => {
    const tag = el.tagName.toLowerCase();
    const role = el.getAttribute("role");
    const label = (
      el.getAttribute("aria-label") ||
      el.innerText ||
      el.getAttribute("placeholder") ||
      el.getAttribute("title") ||
      ""
    ).trim().replace(/\s+/g, " ").slice(0, 40);
    const id = el.id ? `#${el.id}` : "";
    const kind = role ? `${tag}[role=${role}]` : tag;
    return label ? `${kind}${id} "${label}"` : `${kind}${id}`;
  };

  // 1. Horizontal overflow
  const overflowX = Math.round(document.documentElement.scrollWidth - vw);
  const overflowing = [];
  if (overflowX > 1) {
    for (const el of document.querySelectorAll("body *")) {
      if (!isVisible(el)) continue;
      const rect = el.getBoundingClientRect();
      if (rect.right > vw + 2 && el.children.length === 0) {
        overflowing.push(`${describe(el)} (right=${Math.round(rect.right)}px > ${vw}px)`);
        if (overflowing.length >= 8) break;
      }
    }
  }

  // 2. Broken images
  const brokenImages = [];
  for (const img of document.querySelectorAll("img")) {
    const style = getComputedStyle(img);
    if (style.display === "none" || style.visibility === "hidden") continue;
    if (img.complete && img.naturalWidth === 0) {
      brokenImages.push(img.getAttribute("alt") || img.getAttribute("src") || "(unnamed img)");
    }
  }

  // 3. Interactive controls: clipping, off-screen, unnamed, touch targets, overlaps
  const interactiveSelector = [
    "a[href]",
    "button",
    "input:not([type='hidden'])",
    "select",
    "textarea",
    "[role='button']",
    "[role='link']",
    "[role='tab']",
    "[role='menuitem']",
  ].join(", ");
  const controls = [...document.querySelectorAll(interactiveSelector)].filter(isVisible);

  const clippedControls = [];
  const unnamedControls = [];
  const smallTouchTargets = [];
  const controlBoxes = [];

  for (const el of controls) {
    const rect = el.getBoundingClientRect();
    controlBoxes.push({ el, rect });

    // Clipped horizontally outside viewport
    if (rect.right > vw + 2 || rect.left < -2) {
      clippedControls.push(`${describe(el)} extends outside viewport (${Math.round(rect.left)}..${Math.round(rect.right)}px)`);
    } else {
      // Check clipping by overflow:hidden/clip ancestors
      let parent = el.parentElement;
      while (parent && parent !== document.body) {
        const ps = getComputedStyle(parent);
        if (["hidden", "clip"].includes(ps.overflowX) || ["hidden", "clip"].includes(ps.overflowY)) {
          const pr = parent.getBoundingClientRect();
          if (
            (["hidden", "clip"].includes(ps.overflowX) && (rect.right > pr.right + 4 || rect.left < pr.left - 4)) ||
            (["hidden", "clip"].includes(ps.overflowY) && (rect.bottom > pr.bottom + 4 || rect.top < pr.top - 4))
          ) {
            clippedControls.push(`${describe(el)} clipped by ${describe(parent)}`);
            break;
          }
        }
        parent = parent.parentElement;
      }
    }

    // Accessible name check
    let hasName = Boolean(
      (el.innerText || "").trim() ||
      (el.getAttribute("aria-label") || "").trim() ||
      (el.getAttribute("aria-labelledby") || "").trim() ||
      (el.getAttribute("title") || "").trim() ||
      (el.getAttribute("placeholder") || "").trim() ||
      (el.getAttribute("value") || "").trim()
    );
    if (!hasName && el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)) {
      hasName = true;
    }
    if (!hasName && el.closest("label")) {
      hasName = true;
    }
    if (!hasName) {
      const imgWithAlt = el.querySelector("img[alt]:not([alt=''])");
      if (imgWithAlt) hasName = true;
    }
    if (!hasName) {
      unnamedControls.push(describe(el));
    }

    // Touch target size on phone (skip inline links inside prose paragraphs)
    if (isTouch) {
      const isInlineProseLink = el.tagName === "A" && getComputedStyle(el).display === "inline" && el.closest("p");
      if (!isInlineProseLink && (rect.width < 44 || rect.height < 44)) {
        smallTouchTargets.push(`${describe(el)} (${Math.round(rect.width)}x${Math.round(rect.height)}px)`);
      }
    }
  }

  // Overlapping interactive controls (non-nested)
  const overlaps = [];
  for (let i = 0; i < controlBoxes.length && overlaps.length < 8; i++) {
    for (let j = i + 1; j < controlBoxes.length && overlaps.length < 8; j++) {
      const a = controlBoxes[i];
      const b = controlBoxes[j];
      if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
      const ox = Math.min(a.rect.right, b.rect.right) - Math.max(a.rect.left, b.rect.left);
      const oy = Math.min(a.rect.bottom, b.rect.bottom) - Math.max(a.rect.top, b.rect.top);
      if (ox > 4 && oy > 4) {
        overlaps.push(`${describe(a.el)} overlaps ${describe(b.el)} by ${Math.round(ox)}x${Math.round(oy)}px`);
      }
    }
  }

  // 4. WCAG text contrast check on visible text elements
  const parseRgba = (str) => {
    const match = str.match(/rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:[,\s/]+([\d.]+))?\s*\)/);
    if (!match) return null;
    return {
      r: Number(match[1]),
      g: Number(match[2]),
      b: Number(match[3]),
      a: match[4] === undefined ? 1 : Number(match[4]),
    };
  };
  const blendOver = (fg, bg) => ({
    r: fg.r * fg.a + bg.r * (1 - fg.a),
    g: fg.g * fg.a + bg.g * (1 - fg.a),
    b: fg.b * fg.a + bg.b * (1 - fg.a),
    a: 1,
  });
  const effectiveBg = (el) => {
    const layers = [];
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const bg = parseRgba(getComputedStyle(cur).backgroundColor);
      if (bg && bg.a > 0) {
        layers.push(bg);
        if (bg.a >= 0.99) break;
      }
      cur = cur.parentElement;
    }
    let color = { r: 255, g: 255, b: 255, a: 1 };
    for (let i = layers.length - 1; i >= 0; i--) {
      color = blendOver(layers[i], color);
    }
    return color;
  };
  const luminance = ({ r, g, b }) => {
    const ch = [r, g, b].map((v) => {
      const s = v / 255;
      return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
  };
  const contrastRatio = (c1, c2) => {
    const l1 = luminance(c1);
    const l2 = luminance(c2);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  };

  const lowContrast = [];
  const seenContrast = new Set();
  for (const el of document.querySelectorAll("body *")) {
    if (lowContrast.length >= 8) break;
    if (!isVisible(el)) continue;
    const directText = [...el.childNodes]
      .filter((n) => n.nodeType === Node.TEXT_NODE)
      .map((n) => n.textContent.trim())
      .join(" ")
      .trim();
    if (!directText) continue;
    const style = getComputedStyle(el);
    const fgRaw = parseRgba(style.color);
    if (!fgRaw || fgRaw.a === 0) continue;
    const bg = effectiveBg(el);
    const fg = fgRaw.a < 1 ? blendOver(fgRaw, bg) : fgRaw;
    const ratio = contrastRatio(fg, bg);
    const fontSize = parseFloat(style.fontSize) || 16;
    const weight = parseInt(style.fontWeight, 10) || 400;
    const isLarge = fontSize >= 24 || (fontSize >= 18.66 && weight >= 700);
    const threshold = isLarge ? 3.0 : 4.5;
    if (ratio < threshold) {
      const key = `${el.tagName}:${directText.slice(0, 25)}:${ratio.toFixed(1)}`;
      if (!seenContrast.has(key)) {
        seenContrast.add(key);
        lowContrast.push(`${describe(el)} contrast ${ratio.toFixed(2)}:1 (min ${threshold}:1)`);
      }
    }
  }

  const fonts = new Set();
  for (const el of [document.body, ...document.querySelectorAll("h1, h2, p, button")].slice(0, 20)) {
    if (!el) continue;
    const ff = getComputedStyle(el).fontFamily;
    if (ff) fonts.add(ff.split(",")[0].trim().replace(/^["']|["']$/g, ""));
  }

  const missingViewportMeta = Boolean(isTouch && !document.querySelector('meta[name="viewport"]'));

  return {
    viewport: `${vw}x${vh}`,
    scroll: `${document.documentElement.scrollWidth}x${document.documentElement.scrollHeight}`,
    fonts: [...fonts],
    missing_viewport_meta: missingViewportMeta,
    overflow_x: overflowX,
    overflowing,
    broken_images: brokenImages.slice(0, 8),
    clipped_controls: clippedControls.slice(0, 8),
    overlaps,
    small_touch_targets: smallTouchTargets.slice(0, 8),
    unnamed_controls: unnamedControls.slice(0, 8),
    low_contrast: lowContrast,
  };
})"""


def default_state_dir():
    env = os.environ.get("EXPLORE_STATE_DIR")
    if env:
        return os.path.abspath(env)
    # Keep Unix socket paths short (<104 bytes on macOS) and scoped per project location.
    anchor = os.path.abspath(os.path.dirname(__file__))
    digest = hashlib.sha256(anchor.encode()).hexdigest()[:10]
    return os.path.join(tempfile.gettempdir(), f"explore-{digest}")


def default_output_dir():
    env = os.environ.get("EXPLORE_OUTPUT")
    if env:
        return os.path.abspath(env)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")


def display_path(path):
    cwd = os.getcwd()
    if cwd == os.sep:
        return path
    try:
        rel = os.path.relpath(path, cwd)
        if not rel.startswith(os.pardir):
            return rel
    except ValueError:
        pass
    return path


def make_sample_png(width, height):
    """Generates a valid solid-grey PNG image using stdlib only."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = (b"\x00" + b"\x80" * width) * height
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def sample_files():
    return {
        "notes.txt": b"Checklist\n- item one\n- item two\n",
        "photo.png": make_sample_png(64, 48),
        "report.pdf": b"%PDF-1.4\n% Sample PDF fixture.\n%%EOF\n",
    }


def as_text(lines):
    return "\n".join(lines) + "\n"


def expect_arguments(arguments, count, usage, choices=None):
    if len(arguments) != count or (choices is not None and arguments[0] not in choices):
        raise StepFailed(f"use {usage}")
    return arguments


def screen_changes(before, after):
    """Returns compact unified-diff lines between ARIA snapshots, capped at MOST_CHANGED_LINES."""
    diff = list(difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=0))
    changed = [line for line in diff[2:] if not line.startswith("@@")]
    if not changed:
        return ["(no change)"]
    if len(changed) > MOST_CHANGED_LINES:
        more = len(changed) - MOST_CHANGED_LINES
        return changed[:MOST_CHANGED_LINES] + [f"... {more} more changed lines; run `do look` for the full screen"]
    return changed


def short_url(url, app_origin):
    parts = urllib.parse.urlsplit(url)
    if f"{parts.scheme}://{parts.netloc}" != app_origin:
        return url
    return parts.path + (f"?{parts.query}" if parts.query else "")


def format_audit_report(data):
    """Formats the structured JS visual audit dict into concise report lines."""
    lines = [
        f"Audit ({data['viewport']}, scroll {data['scroll']}, fonts: {', '.join(data['fonts']) or 'default'}):",
    ]
    findings = []
    if data.get("missing_viewport_meta"):
        findings.append('  missing <meta name="viewport"> tag (page renders zoomed-out on mobile)')
    if data["overflow_x"] > 1:
        extra = f" ({'; '.join(data['overflowing'])})" if data["overflowing"] else ""
        findings.append(f"  horizontal overflow: {data['overflow_x']}px{extra}")
    if data["broken_images"]:
        findings.append(f"  broken images: {', '.join(data['broken_images'])}")
    if data["clipped_controls"]:
        findings.append("  clipped/off-screen controls:")
        findings.extend(f"    - {item}" for item in data["clipped_controls"])
    if data["overlaps"]:
        findings.append("  overlapping controls:")
        findings.extend(f"    - {item}" for item in data["overlaps"])
    if data["small_touch_targets"]:
        findings.append("  small touch targets (<44px):")
        findings.extend(f"    - {item}" for item in data["small_touch_targets"])
    if data["unnamed_controls"]:
        findings.append("  unnamed interactive controls:")
        findings.extend(f"    - {item}" for item in data["unnamed_controls"])
    if data["low_contrast"]:
        findings.append("  low text contrast:")
        findings.extend(f"    - {item}" for item in data["low_contrast"])

    if not findings:
        lines.append("  no layout or accessibility issues found.")
    else:
        lines.extend(findings)
    return lines


def playwright_problem(error):
    head, _, log = error.message.partition("Call log:")
    logged = [line.strip(" -") for line in log.splitlines() if line.strip(" -")]
    retries = [idx for idx, line in enumerate(logged) if line.startswith("retrying")]
    if retries and retries[-1] > 0:
        return f"{head.strip()}; {logged[retries[-1] - 1]}"
    return head.strip()


def utf16_length(text):
    return len(text.encode("utf-16-le")) // 2


def read_js_source(path):
    with open(path, encoding="utf-8-sig", newline="") as file:
        return file.read()


def resolve_local_js(url, app_origin, source_root, source_prefix):
    """Maps an app-origin script URL to (display_path, abs_path) if it matches a local JS file."""
    parts = urllib.parse.urlsplit(url)
    if f"{parts.scheme}://{parts.netloc}" != app_origin:
        return None
    raw_path = posixpath.normpath(urllib.parse.unquote(parts.path)).lstrip("/")
    if not raw_path or raw_path.startswith(".."):
        return None
    segments = raw_path.split("/")
    if any(seg in ("node_modules", "vendor") or seg.startswith("@") for seg in segments):
        return None
    if not source_root or not raw_path.endswith((".js", ".mjs")):
        return None
    root = os.path.realpath(source_root)
    candidates = []
    if source_prefix:
        candidates.append(os.path.join(root, source_prefix.strip("/"), raw_path))
    else:
        candidates.append(os.path.join(root, raw_path))
        for common in ("web", "public"):
            candidates.append(os.path.join(root, common, raw_path))
    for candidate in candidates:
        real = os.path.realpath(candidate)
        if os.path.commonpath([root, real]) == root and os.path.isfile(real):
            rel = os.path.relpath(real, root).replace(os.sep, "/")
            return rel, real
    return None


def counts_in_reading(script_functions, size):
    """Paints V8 function/block ranges from outermost in so the innermost count wins."""
    counts = [None] * size
    ranges = [block for fn in script_functions for block in fn["ranges"]]
    ranges.sort(key=lambda b: (b["startOffset"], -b["endOffset"]))
    for block in ranges:
        start = block["startOffset"]
        end = min(block["endOffset"], size)
        if start < end:
            counts[start:end] = [block["count"]] * (end - start)
    return counts


def code_offsets_by_line(source):
    offset = 0
    for number, line in enumerate(source.split("\n"), start=1):
        offsets = []
        for ch in line:
            if not ch.isspace():
                offsets.append(offset)
            offset += utf16_length(ch)
        offset += 1
        yield number, offsets


def line_starts(source):
    starts = [0]
    offset = 0
    for ch in source:
        offset += utf16_length(ch)
        if ch == "\n":
            starts.append(offset)
    return starts


def summarize_source_coverage(source, characters, fn_names):
    """Summarizes covered/uncovered lines, uncalled functions, and unreached blocks."""
    states = {}
    for number, offsets in code_offsets_by_line(source):
        found = {characters[o] if o < len(characters) else COV_NOT_CODE for o in offsets}
        if COV_RAN in found and COV_NEVER_RAN in found:
            states[number] = "partly_covered"
        elif COV_RAN in found:
            states[number] = "covered"
        elif COV_NEVER_RAN in found:
            states[number] = "uncovered"

    starts = line_starts(source)
    line_of = lambda offset: bisect.bisect_right(starts, offset)

    functions_never_ran = []
    functions_that_ran = set()
    for (start, end), name in sorted(fn_names.items()):
        if COV_RAN in characters[start:end]:
            functions_that_ran.add((start, end))
        else:
            functions_never_ran.append({
                "name": name,
                "first_line": line_of(start),
                "last_line": line_of(max(start, end - 1)),
            })

    owners = [None] * len(characters)
    for start, end in sorted(fn_names, key=lambda span: (span[0], -span[1])):
        stop = min(end, len(characters))
        if start < stop:
            owners[start:stop] = [(start, end)] * (stop - start)

    block_lines = {
        number
        for number, offsets in code_offsets_by_line(source)
        if states.get(number) == "uncovered"
        and any(
            (characters[o] if o < len(characters) else COV_NOT_CODE) == COV_NEVER_RAN
            and owners[o] in functions_that_ran
            for o in offsets
        )
    }
    blocks_never_ran = []
    block = None
    for number in sorted(states):
        if number in block_lines:
            if block is None:
                block = [number, number]
                blocks_never_ran.append(block)
            block[1] = number
        else:
            block = None

    return {
        "counted": sorted(states),
        "covered": [n for n in sorted(states) if states[n] == "covered"],
        "partly_covered": [n for n in sorted(states) if states[n] == "partly_covered"],
        "uncovered": [n for n in sorted(states) if states[n] == "uncovered"],
        "functions_never_ran": functions_never_ran,
        "blocks_never_ran": blocks_never_ran,
    }


def span_text(first, last):
    return str(first) if first == last else f"{first}-{last}"


class CoverageTracker:
    """Collects V8 precise coverage over a session, mapping local JS files when possible
    and always keeping raw V8 entries for external sourcemap tools (such as c8)."""

    def __init__(self, ask, app_origin, source_root, source_prefix, timeout):
        self.ask = ask
        self.app_origin = app_origin
        self.source_root = source_root
        self.source_prefix = source_prefix
        self.timeout = timeout
        self.pending = None
        self.raw_readings = []
        self.sources = {}
        self.accumulator = {}
        self.functions = {}
        self.unmapped_scripts = {}

    async def take(self):
        await self.wait_for_pending()
        self.pending = asyncio.ensure_future(self.ask())
        await self.wait_for_pending()

    async def wait_for_pending(self):
        if self.pending is None:
            return
        await asyncio.wait({self.pending}, timeout=self.timeout)
        if not self.pending.done():
            raise TimeoutError(f"coverage reading did not arrive within {self.timeout}s")
        reading, self.pending = self.pending, None
        self.merge(reading.result())

    def merge(self, reading):
        entries = reading.get("result", [])
        app_entries = [
            script for script in entries
            if script.get("url", "").startswith(self.app_origin + "/")
        ]
        if app_entries:
            self.raw_readings.append({"result": app_entries})

        for script in app_entries:
            url = script["url"]
            resolved = resolve_local_js(url, self.app_origin, self.source_root, self.source_prefix)
            max_end = max(
                (block["endOffset"] for fn in script["functions"] for block in fn["ranges"]),
                default=0,
            )
            mapped = False
            if resolved is not None:
                rel, abs_path = resolved
                if rel not in self.sources:
                    try:
                        self.sources[rel] = read_js_source(abs_path)
                    except OSError:
                        self.sources[rel] = None
                source = self.sources[rel]
                if source is not None and max_end <= utf16_length(source):
                    mapped = True
                    size = utf16_length(source)
                    chars = self.accumulator.setdefault(rel, bytearray(size))
                    for offset, count in enumerate(counts_in_reading(script["functions"], size)):
                        if count is None:
                            continue
                        if count > 0:
                            chars[offset] = COV_RAN
                        elif chars[offset] == COV_NOT_CODE:
                            chars[offset] = COV_NEVER_RAN
                    names = self.functions.setdefault(rel, {})
                    for fn in script["functions"]:
                        whole = fn["ranges"][0]
                        names[(whole["startOffset"], whole["endOffset"])] = fn["functionName"] or "(anonymous)"

            if not mapped:
                rel_url = short_url(url, self.app_origin)
                segments = rel_url.split("?", 1)[0].lstrip("/").split("/")
                if any(seg in ("node_modules", "vendor") or seg.startswith("@") for seg in segments):
                    continue
                fn_map = self.unmapped_scripts.setdefault(rel_url, {})
                for fn in script["functions"]:
                    name = fn["functionName"] or "(anonymous)"
                    whole = fn["ranges"][0]
                    key = (whole["startOffset"], whole["endOffset"], name)
                    ran = any(r["count"] > 0 for r in fn["ranges"])
                    fn_map[key] = fn_map.get(key, False) or ran

    def summary(self):
        files = {
            path: summarize_source_coverage(self.sources[path], self.accumulator[path], self.functions.get(path, {}))
            for path in sorted(self.accumulator)
        }
        unmapped = {}
        for url, fn_map in sorted(self.unmapped_scripts.items()):
            named_total = sum(1 for (_, _, name) in fn_map if name != "(anonymous)")
            named_ran = sum(1 for (_, _, name), ran in fn_map.items() if name != "(anonymous)" and ran)
            never_ran = sorted({name for (_, _, name), ran in fn_map.items() if not ran and name != "(anonymous)"})
            unmapped[url] = {
                "functions_total": len(fn_map),
                "functions_ran": sum(1 for ran in fn_map.values() if ran),
                "named_functions_total": named_total,
                "named_functions_ran": named_ran,
                "functions_never_ran": never_ran,
            }
        return {"files": files, "unmapped_scripts": unmapped}

    def report(self, self_navigations=0):
        lines = []
        if self_navigations:
            times = "1 time" if self_navigations == 1 else f"{self_navigations} times"
            lines.append(
                f"Note: page navigated on its own {times}; code executed right before each navigation may be uncounted."
            )
        data = self.summary()
        total_counted = total_covered = 0
        for path, info in data["files"].items():
            counted, covered = len(info["counted"]), len(info["covered"])
            total_counted += counted
            total_covered += covered
            pct = covered * 100 // counted if counted else 0
            lines.append(f"{path}: {pct}% of {counted} lines ({covered} covered, {len(info['partly_covered'])} partly)")
            if info["functions_never_ran"]:
                listed = ", ".join(
                    f"{fn['name']} ({span_text(fn['first_line'], fn['last_line'])})"
                    for fn in info["functions_never_ran"][:15]
                )
                more = f" (+{len(info['functions_never_ran']) - 15} more)" if len(info["functions_never_ran"]) > 15 else ""
                lines.append(f"  functions that never ran: {listed}{more}")
            if info["blocks_never_ran"]:
                listed = ", ".join(span_text(a, b) for a, b in info["blocks_never_ran"][:15])
                more = f" (+{len(info['blocks_never_ran']) - 15} more)" if len(info["blocks_never_ran"]) > 15 else ""
                lines.append(f"  blocks that never ran: {listed}{more}")

        if total_counted:
            pct = total_covered * 100 // total_counted
            lines.append(f"Total (mapped JS): {pct}% of {total_counted} lines")

        if data["unmapped_scripts"]:
            if lines:
                lines.append("")
            lines.append("Bundled/transpiled scripts (raw V8 JSON saved on stop for sourcemap tools like c8):")
            for url, info in data["unmapped_scripts"].items():
                total_fn, ran_fn = info["functions_total"], info["functions_ran"]
                pct = ran_fn * 100 // total_fn if total_fn else 0
                lines.append(f"  {url}: {pct}% of {total_fn} functions ran ({ran_fn}/{total_fn})")
                if info["functions_never_ran"]:
                    listed = ", ".join(info["functions_never_ran"][:15])
                    more = f" (+{len(info['functions_never_ran']) - 15} more)" if len(info["functions_never_ran"]) > 15 else ""
                    lines.append(f"    named functions that never ran: {listed}{more}")

        if not lines:
            lines.append("No app-origin JavaScript coverage recorded yet.")
        return "\n".join(lines) + "\n"


async def accessible_name(locator):
    line = (await locator.aria_snapshot()).splitlines()[0].removeprefix("- ").removesuffix(":")
    if line.startswith("'") and line.endswith("'"):
        line = line[1:-1].replace("''", "'")
    quoted = re.match(r'\S+ ("(?:[^"\\]|\\.)*")', line)
    return json.loads(quoted.group(1)) if quoted else ""


class StepFailed(Exception):
    """Raised when a user step cannot be completed."""


class PageDidNotAnswer(StepFailed):
    """Raised when the page stops responding (for example, paused by a browser dialog)."""


class Session:
    """Holds one live browser page and processes sequential shell steps."""

    def __init__(
        self,
        page,
        cdp,
        app_url,
        output_dir,
        files_dir,
        touch,
        stop_event,
        coverage_enabled=True,
        source_root=None,
        source_prefix="",
    ):
        self.page = page
        self.cdp = cdp
        self.app_url = app_url
        parsed = urllib.parse.urlsplit(app_url)
        self.app_origin = f"{parsed.scheme}://{parsed.netloc}"
        self.output_dir = output_dir
        self.files_dir = files_dir
        self.touch = touch
        self.stop_event = stop_event
        self.coverage_enabled = coverage_enabled
        self.lock = asyncio.Lock()
        self.steps_taken = 0
        self.opening = None
        self.screen = ""
        self.browser_dialog = None
        self.file_chooser = None
        self.pending_action = None
        self.action_met_browser_dialog = False
        self.browser_dialog_opened = asyncio.Event()
        self.problems = []
        self.requests_in_flight = set()
        self.last_request_ended = 0.0
        self.main_frame = None
        self.self_navigations = 0
        self.navigated_since_last_step = False
        self.coverage = (
            CoverageTracker(
                ask=lambda: cdp.send("Profiler.takePreciseCoverage"),
                app_origin=self.app_origin,
                source_root=source_root,
                source_prefix=source_prefix,
                timeout=PAGE_ANSWER_SECONDS,
            )
            if coverage_enabled
            else None
        )
        self.steps = {
            "look": self.look,
            "goto": self.goto,
            "click": self.click,
            "tap": self.tap,
            "press": self.press,
            "type": self.type_text,
            "scroll": self.scroll,
            "resize": self.resize,
            "back": self.go_back,
            "forward": self.go_forward,
            "reload": self.reload,
            "wait": self.wait,
            "choose": self.choose,
            "answer": self.answer,
            "audit": self.audit,
        }
        for name, handler in CUSTOM_STEPS.items():
            self.steps[name] = lambda args, fn=handler: fn(self, args)

        page.on("dialog", self.on_browser_dialog)
        page.on("filechooser", self.on_file_chooser)
        page.on("pageerror", self.on_page_error)
        page.on("console", self.on_console_message)
        page.on("request", self.on_request)
        page.on("requestfinished", self.on_request_ended)
        page.on("requestfailed", self.on_request_failed)
        page.on("response", self.on_response)
        cdp.on("Page.frameRequestedNavigation", self.on_navigation_requested)

    def on_navigation_requested(self, navigation):
        if navigation.get("frameId") == self.main_frame:
            self.self_navigations += 1
            self.navigated_since_last_step = True

    def on_browser_dialog(self, dialog):
        self.browser_dialog = dialog
        if self.pending_action is not None:
            self.action_met_browser_dialog = True
        self.browser_dialog_opened.set()

    def on_file_chooser(self, file_chooser):
        self.file_chooser = file_chooser

    def on_page_error(self, error):
        self.problems.append(f"uncaught {error.name}: {error.message}")

    def on_console_message(self, message):
        if message.type in ("error", "warning"):
            self.problems.append(f"console {message.type}: {message.text}")

    def on_request(self, request):
        if request.resource_type not in ("eventsource", "websocket"):
            self.requests_in_flight.add(request)

    def on_request_ended(self, request):
        self.requests_in_flight.discard(request)
        self.last_request_ended = time.monotonic()

    def on_request_failed(self, request):
        self.on_request_ended(request)
        self.problems.append(f"{request.method} {short_url(request.url, self.app_origin)} failed: {request.failure}")

    def on_response(self, response):
        if response.status >= 400:
            self.problems.append(f"{response.request.method} {short_url(response.url, self.app_origin)} {response.status}")

    async def handle_connection(self, reader, writer):
        raw = await reader.read()
        request = json.loads(raw)
        should_stop = False
        async with self.lock:
            try:
                text, should_stop = await self.handle_request(request)
                response = {"ok": True, "text": text}
            except Exception:
                traceback.print_exc()
                response = {"ok": False, "text": f"The explorer failed:\n{traceback.format_exc()}"}
        writer.write(json.dumps(response).encode())
        await writer.drain()
        writer.close()
        await writer.wait_closed()
        if should_stop:
            self.stop_event.set()

    async def handle_request(self, request):
        command = request["command"]
        if command == "opening":
            return self.opening, False
        if command == "do":
            return await self.do(request["step"]), False
        if command == "coverage":
            return await self.coverage_report(), False
        if command == "finish":
            return await self.finish(), True
        raise ValueError(f"Unknown command {command!r}")

    async def open_app(self):
        await self.send_cdp("Page.enable")
        self.main_frame = (await self.send_cdp("Page.getFrameTree"))["frameTree"]["frame"]["id"]
        if self.coverage is not None:
            await self.send_cdp("Profiler.enable")
            await self.send_cdp("Profiler.startPreciseCoverage", {"callCount": True, "detailed": True})
        try:
            await self.act(lambda: self.page.goto(self.app_url))
            outcome = "done"
        except StepFailed as failure:
            outcome = f"failed: {failure}"
        self.opening = await self.observe("start", outcome, whole_screen=True)

    async def do(self, words):
        self.steps_taken += 1
        extra_lines = []
        full_page = False
        try:
            result = await self.take_step(words)
            if isinstance(result, list):
                extra_lines = result
            if words[:1] == ["audit"]:
                full_page = True
            outcome = "done"
        except StepFailed as failure:
            outcome = f"failed: {failure}"
        return await self.observe(
            shlex.join(words),
            outcome,
            whole_screen=words[:1] == ["look"],
            extra_lines=extra_lines,
            full_page=full_page,
        )

    async def coverage_report(self):
        if self.coverage is None:
            return "Coverage collection is disabled for this session (started with --no-coverage).\n"
        if self.browser_dialog is None:
            try:
                await self.take_coverage()
            except PageDidNotAnswer:
                pass
        note = ""
        if self.browser_dialog is not None:
            dialog = self.browser_dialog
            note = (
                f'Note: newest coverage waits for {dialog.type} "{dialog.message}" to be answered; '
                "this report omits code run since the previous step.\n"
            )
        elif self.coverage.pending is not None:
            note = "Note: a coverage reading is still pending; this report omits recent execution.\n"
        return note + self.coverage.report(self.self_navigations)

    async def finish(self):
        note = ""
        if self.browser_dialog is not None:
            dialog = self.browser_dialog
            note = f'Dismissed waiting {dialog.type} "{dialog.message}" before stopping.\n'
            try:
                await self.answer_browser_dialog(yes=False)
            except StepFailed:
                pass
        header = f"{note}Session stopped after {self.steps_taken} steps.\n"
        if self.coverage is None:
            return header
        text = await self.coverage_report()
        with open(os.path.join(self.output_dir, "coverage.txt"), "w") as file:
            file.write(text)
        summary = {"self_navigations": self.self_navigations, **self.coverage.summary()}
        with open(os.path.join(self.output_dir, "coverage.json"), "w") as file:
            json.dump(summary, file, indent=2)
        if self.coverage.raw_readings:
            v8_dir = os.path.join(self.output_dir, "v8-coverage")
            os.makedirs(v8_dir, exist_ok=True)
            for idx, reading in enumerate(self.coverage.raw_readings):
                with open(os.path.join(v8_dir, f"reading-{idx:03}.json"), "w") as file:
                    json.dump(reading, file)
        return header + "\n" + text

    async def take_step(self, words):
        if not words:
            raise StepFailed(f"no step given; valid steps are {', '.join(self.steps)}")
        name, arguments = words[0], words[1:]
        if name not in self.steps:
            raise StepFailed(f"unknown step {name!r}; valid steps are {', '.join(self.steps)}")
        if self.browser_dialog is not None and name not in ("answer", "look"):
            raise StepFailed(
                f'a {self.browser_dialog.type} dialog is waiting: "{self.browser_dialog.message}"; '
                "use `answer yes` or `answer no`"
            )
        if self.file_chooser is not None and name not in ("choose", "look"):
            raise StepFailed("a file picker is open; use `choose FILE...` or `choose none`")
        return await self.steps[name](arguments)

    async def look(self, arguments):
        expect_arguments(arguments, 0, "look")

    async def goto(self, arguments):
        (target,) = expect_arguments(arguments, 1, "goto PATH_OR_URL")
        await self.take_coverage()
        destination = urllib.parse.urljoin(self.app_url.rstrip("/") + "/", target)
        await self.act(lambda: self.page.goto(destination))

    async def click(self, arguments):
        if arguments == ["outside"]:
            x, y = await self.point_outside_dialog("click")
            await self.act(lambda: self.page.mouse.click(x, y))
            return
        target = await self.find(arguments, "click")
        await self.act(target.click)

    async def tap(self, arguments):
        if not self.touch:
            raise StepFailed("this session started on desktop (no touch screen); use `click`")
        if arguments == ["outside"]:
            x, y = await self.point_outside_dialog("tap")
            await self.act(lambda: self.page.touchscreen.tap(x, y))
            return
        target = await self.find(arguments, "tap")
        await self.act(target.tap)

    async def press(self, arguments):
        (keys,) = expect_arguments(arguments, 1, "press KEYS")
        if self.touch:
            if len(keys) != 1 and keys not in ("Enter", "Backspace"):
                raise StepFailed(
                    f'a phone on-screen keyboard has no "{keys}" key; '
                    "in a phone session, press only accepts Enter, Backspace, or a single character"
                )
            await self.expect_focus_takes_typing()
        await self.act(lambda: self.page.keyboard.press(keys))

    async def type_text(self, arguments):
        (text,) = expect_arguments(arguments, 1, "type TEXT (quoted if it has spaces)")
        if self.touch:
            await self.expect_focus_takes_typing()
        await self.act(lambda: self.page.keyboard.type(text))

    async def scroll(self, arguments):
        (direction,) = expect_arguments(arguments, 1, "scroll up|down", choices=("up", "down"))
        viewport = self.page.viewport_size
        if self.touch:
            x, mid_y = viewport["width"] / 2, viewport["height"] / 2
            lower, upper = mid_y + SCROLL_PIXELS / 2, mid_y - SCROLL_PIXELS / 2
            start_y, end_y = (lower, upper) if direction == "down" else (upper, lower)

            async def send_touch(kind, y=None):
                points = [] if y is None else [{"x": x, "y": y}]
                await self.send_cdp("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})

            async def drag_finger():
                await send_touch("touchStart", start_y)
                for step in range(1, TOUCH_MOVES_PER_SWIPE + 1):
                    await asyncio.sleep(TOUCH_MOVE_SECONDS)
                    await send_touch("touchMove", start_y + (end_y - start_y) * step / TOUCH_MOVES_PER_SWIPE)
                await asyncio.sleep(FINGER_HOLD_SECONDS)
                await send_touch("touchEnd")

            await self.act(drag_finger)
            return

        async def wheel():
            await self.page.mouse.move(viewport["width"] / 2, viewport["height"] / 2)
            await self.page.mouse.wheel(0, SCROLL_PIXELS if direction == "down" else -SCROLL_PIXELS)

        await self.act(wheel)

    async def resize(self, arguments):
        (device,) = expect_arguments(arguments, 1, "resize desktop|phone", choices=tuple(DEVICES))
        await self.act(lambda: self.page.set_viewport_size(DEVICES[device]["viewport"]))

    async def go_back(self, arguments):
        expect_arguments(arguments, 0, "back")
        await self.take_coverage()
        await self.act(self.page.go_back)

    async def go_forward(self, arguments):
        expect_arguments(arguments, 0, "forward")
        await self.take_coverage()
        await self.act(self.page.go_forward)

    async def reload(self, arguments):
        expect_arguments(arguments, 0, "reload")
        await self.take_coverage()
        await self.act(self.page.reload)

    async def wait(self, arguments):
        usage = f"wait SECONDS (0 to {LONGEST_WAIT_SECONDS})"
        (text,) = expect_arguments(arguments, 1, usage)
        try:
            seconds = float(text)
        except ValueError:
            raise StepFailed(f"use {usage}") from None
        if not 0 <= seconds <= LONGEST_WAIT_SECONDS:
            raise StepFailed(f"use {usage}")
        await asyncio.sleep(seconds)

    async def choose(self, arguments):
        if self.file_chooser is None:
            raise StepFailed("no file picker is open")
        built_in = set(sample_files())
        if not arguments:
            raise StepFailed(f"use `choose FILE...` or `choose none`; built-in files: {', '.join(sorted(built_in))}")
        chooser = self.file_chooser
        if arguments == ["none"]:
            await self.act(lambda: chooser.element.dispatch_event("cancel"))
        else:
            paths = []
            for arg in arguments:
                if arg in built_in:
                    paths.append(os.path.join(self.files_dir, arg))
                elif os.path.isfile(arg):
                    paths.append(os.path.abspath(arg))
                else:
                    raise StepFailed(
                        f"file not found: {arg!r}; built-in files are {', '.join(sorted(built_in))}"
                    )
            await self.act(lambda: chooser.set_files(paths))
        self.file_chooser = None

    async def answer(self, arguments):
        if self.browser_dialog is None:
            raise StepFailed("no browser dialog is waiting")
        (reply,) = expect_arguments(arguments, 1, "answer yes|no", choices=("yes", "no"))
        await self.answer_browser_dialog(yes=reply == "yes")

    async def audit(self, arguments):
        expect_arguments(arguments, 0, "audit")
        data = await self.from_page(self.page.evaluate(FULL_VISUAL_AUDIT_JS, self.touch))
        return format_audit_report(data)

    async def answer_browser_dialog(self, yes):
        dialog, self.browser_dialog = self.browser_dialog, None
        self.browser_dialog_opened.clear()
        if yes:
            await dialog.accept(dialog.default_value)
        else:
            await dialog.dismiss()
        if self.pending_action is not None:
            await self.wait_for_pending_action()

    async def find(self, arguments, verb):
        from playwright.async_api import Error as PlaywrightError

        if len(arguments) not in (2, 3):
            raise StepFailed(f"use `{verb} ROLE NAME [N]`")
        role, name = arguments[:2]
        matches = self.page.get_by_role(role, name=name)
        try:
            count = await self.from_page(matches.count())
        except PlaywrightError as error:
            raise StepFailed(playwright_problem(error)) from None
        if count == 0:
            raise StepFailed(f'no {role} element with accessible name matching "{name}"')
        if len(arguments) == 3:
            number = int(arguments[2]) if arguments[2].isdigit() else 0
            if not 1 <= number <= count:
                raise StepFailed(f'N must be 1..{count}: {count} {role} elements match "{name}"')
            return matches.nth(number - 1)
        if count > 1:
            listed = [
                f"  {idx + 1}. {await accessible_name(matches.nth(idx))}"
                for idx in range(min(count, MOST_LISTED_MATCHES))
            ]
            raise StepFailed(
                f'{count} {role} elements match "{name}"; add N to pick one:\n' + "\n".join(listed)
            )
        return matches

    async def point_outside_dialog(self, verb):
        strip = await self.evaluate_value(LARGEST_STRIP_OUTSIDE_DIALOG_JS)
        if strip is None:
            raise StepFailed(f"no modal dialog is open, so there is no outside to {verb}")
        if strip["thickness"] < NARROWEST_OUTSIDE_PIXELS:
            raise StepFailed(f"the dialog fills the viewport, so there is no outside to {verb}")
        return strip["x"], strip["y"]

    async def expect_focus_takes_typing(self):
        if not await self.evaluate_value(FOCUS_TAKES_TYPING_JS):
            raise StepFailed("on a phone, the keyboard only appears when an editable field has focus; tap one first")

    async def act(self, action):
        self.action_met_browser_dialog = False
        self.browser_dialog_opened.clear()
        self.pending_action = asyncio.ensure_future(action())
        await self.wait_for_pending_action()

    async def wait_for_pending_action(self):
        from playwright.async_api import Error as PlaywrightError
        from playwright.async_api import TimeoutError as PlaywrightTimeoutError

        opened = asyncio.ensure_future(self.browser_dialog_opened.wait())
        await asyncio.wait({self.pending_action, opened}, return_when=asyncio.FIRST_COMPLETED)
        opened.cancel()
        if not self.pending_action.done():
            return
        action, self.pending_action = self.pending_action, None
        try:
            action.result()
        except PlaywrightTimeoutError as error:
            if not self.action_met_browser_dialog:
                raise StepFailed(playwright_problem(error)) from None
        except PlaywrightError as error:
            raise StepFailed(playwright_problem(error)) from None

    async def observe(self, step, outcome, whole_screen, extra_lines=None, full_page=False):
        from playwright.async_api import Error as PlaywrightError

        unsettled = await self.settle()
        lines = [f"Step {self.steps_taken}: {step}", outcome]
        if unsettled:
            lines.append(unsettled)
        lines.append(f"Address: {self.address()}")
        if self.navigated_since_last_step:
            if self.coverage is not None:
                lines.append("Note: page navigated on its own; code run just before navigation may be uncounted.")
            self.navigated_since_last_step = False
        if self.browser_dialog is None:
            try:
                body = await self.page_lines(whole_screen, full_page=full_page)
                if extra_lines:
                    body = extra_lines + body
                return as_text(lines + body)
            except (PlaywrightError, PageDidNotAnswer) as error:
                if self.browser_dialog is None:
                    problem = playwright_problem(error) if isinstance(error, PlaywrightError) else str(error)
                    return as_text(lines + self.take_problems() + [f"The page could not be read: {problem}"])
        lines.append(f'Browser dialog waiting: {self.browser_dialog.type} "{self.browser_dialog.message}"')
        lines.append("Page is paused until the dialog is answered.")
        return as_text(lines + self.take_problems())

    async def page_lines(self, whole_screen, full_page=False):
        lines = []
        if self.file_chooser is not None:
            lines.append(f"File picker open (multiple: {'yes' if self.file_chooser.is_multiple() else 'no'})")
        await self.take_coverage()
        lines.append(f"Open dialogs: {await self.open_dialogs()}")
        lines.append(f"Focus: {await self.focus()}")
        layout_warnings = await self.evaluate_value(QUICK_LAYOUT_CHECK_JS) or []
        if layout_warnings:
            lines.append("Layout warnings:")
            lines.extend(f"  {warning}" for warning in layout_warnings)
        lines.extend(self.take_problems())
        lines.extend(await self.screen_lines(whole_screen))
        screenshot_name = f"step-{self.steps_taken:03}.png"
        screenshot_path = os.path.join(self.output_dir, screenshot_name)
        await self.page.screenshot(path=screenshot_path, full_page=full_page)
        lines.append(f"Screenshot: {display_path(screenshot_path)}")
        return lines

    async def settle(self):
        started = time.monotonic()
        while True:
            now = time.monotonic()
            if not self.requests_in_flight and now - max(started, self.last_request_ended) >= QUIET_SECONDS:
                return None
            if now - started >= SETTLE_LIMIT_SECONDS:
                busy = sorted(f"{r.method} {short_url(r.url, self.app_origin)}" for r in self.requests_in_flight)
                waiting = ", ".join(busy) if busy else "continuous requests"
                return f"Not settled after {SETTLE_LIMIT_SECONDS}s; still waiting for {waiting}"
            await asyncio.sleep(0.05)

    def address(self):
        parts = urllib.parse.urlsplit(self.page.url)
        if f"{parts.scheme}://{parts.netloc}" != self.app_origin:
            return self.page.url
        route = parts.path or "/"
        if parts.query:
            route += f"?{parts.query}"
        if parts.fragment:
            route += f"#{parts.fragment}"
        return route

    def take_problems(self):
        problems, self.problems = self.problems, []
        if not problems:
            return []
        return ["Errors since last step:", *(f"  {problem}" for problem in problems)]

    async def open_dialogs(self):
        names = await self.evaluate_value(OPEN_DIALOGS_JS) or []
        return ", ".join(f'"{name}"' for name in names) or "none"

    async def focus(self):
        node = await self.accessibility_node("document.activeElement === document.body ? null : document.activeElement")
        if node is None:
            return "the page"
        role, name = node
        return f'{role} "{name}"'

    async def from_page(self, coro):
        try:
            return await asyncio.wait_for(coro, PAGE_ANSWER_SECONDS)
        except TimeoutError:
            raise PageDidNotAnswer(f"the page did not answer within {PAGE_ANSWER_SECONDS}s") from None

    async def send_cdp(self, method, params=None):
        return await self.from_page(self.cdp.send(method, params))

    async def evaluate_value(self, expression):
        result = await self.send_cdp("Runtime.evaluate", {"expression": expression, "returnByValue": True})
        return result["result"].get("value")

    async def accessibility_node(self, expression):
        found = await self.send_cdp("Runtime.evaluate", {"expression": expression})
        object_id = found["result"].get("objectId")
        if object_id is None:
            return None
        tree = await self.send_cdp("Accessibility.getPartialAXTree", {"objectId": object_id, "fetchRelatives": False})
        node = tree["nodes"][0]
        return node.get("role", {}).get("value", ""), node.get("name", {}).get("value", "")

    async def screen_lines(self, whole_screen):
        snapshot = await self.page.locator("body").aria_snapshot()
        previous, self.screen = self.screen, snapshot
        if whole_screen:
            return ["Screen:", *snapshot.splitlines()]
        return ["Screen:", *screen_changes(previous, snapshot)]

    async def take_coverage(self):
        if self.coverage is None:
            return
        try:
            await self.coverage.take()
        except TimeoutError:
            raise PageDidNotAnswer(f"the page did not answer within {PAGE_ANSWER_SECONDS}s") from None


def socket_path(state_dir):
    return os.path.join(state_dir, "explore.sock")


def pid_path(state_dir):
    return os.path.join(state_dir, "daemon.pid")


def ask_daemon(state_dir, request, quiet_unreachable=False):
    chunks = []
    sock_file = socket_path(state_dir)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(DAEMON_TIMEOUT_SECONDS)
        try:
            conn.connect(sock_file)
            conn.sendall(json.dumps(request).encode())
            conn.shutdown(socket.SHUT_WR)
            while chunk := conn.recv(65536):
                chunks.append(chunk)
        except TimeoutError:
            print(f"The explorer daemon did not answer within {DAEMON_TIMEOUT_SECONDS}s.", file=sys.stderr)
            sys.exit(UNREACHABLE_EXIT)
        except OSError:
            if not quiet_unreachable:
                print(
                    "No active explorer session. Start one with: python3 explore.py start --url <URL>",
                    file=sys.stderr,
                )
            sys.exit(UNREACHABLE_EXIT)
    if not chunks:
        print("The explorer daemon stopped before answering.", file=sys.stderr)
        sys.exit(UNREACHABLE_EXIT)
    return json.loads(b"".join(chunks))


def ask_daemon_optional(state_dir, request):
    sock_file = socket_path(state_dir)
    if not os.path.exists(sock_file):
        return None
    chunks = []
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(10)
        try:
            conn.connect(sock_file)
            conn.sendall(json.dumps(request).encode())
            conn.shutdown(socket.SHUT_WR)
            while chunk := conn.recv(65536):
                chunks.append(chunk)
        except OSError:
            return None
    return json.loads(b"".join(chunks)) if chunks else None


def read_pid(state_dir):
    try:
        with open(pid_path(state_dir)) as file:
            return int(file.read().strip())
    except (OSError, ValueError):
        return None


def pid_alive(pid):
    if pid is None:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def stop_session(state_dir, quiet=False):
    response = ask_daemon_optional(state_dir, {"command": "finish"})
    if response and not quiet:
        print(response["text"], end="")
    pid = read_pid(state_dir)
    deadline = time.monotonic() + 5
    while pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    if pid_alive(pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        deadline = time.monotonic() + 2
        while pid_alive(pid) and time.monotonic() < deadline:
            time.sleep(0.1)
    if pid_alive(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    for path in (socket_path(state_dir), pid_path(state_dir)):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
    if not response and not quiet:
        print("No active explorer session found; cleaned up any leftover state.")


async def run_daemon(url, device, output_dir, state_dir, coverage_enabled, source_root, source_prefix):
    from playwright.async_api import async_playwright

    os.makedirs(output_dir, exist_ok=True)
    os.makedirs(state_dir, exist_ok=True)
    files_dir = os.path.join(state_dir, "files")
    os.makedirs(files_dir, exist_ok=True)
    for name, content in sample_files().items():
        with open(os.path.join(files_dir, name), "wb") as file:
            file.write(content)

    with open(pid_path(state_dir), "w") as file:
        file.write(str(os.getpid()))

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    sock_file = socket_path(state_dir)
    if os.path.exists(sock_file):
        os.remove(sock_file)

    async with async_playwright() as pw:
        # Disable V8 compilation cache so reloaded scripts still report block-level coverage.
        launch_args = ["--js-flags=--no-compilation-cache"] if coverage_enabled else []
        browser = await pw.chromium.launch(args=launch_args)
        try:
            context = await browser.new_context(**DEVICES[device])
            context.set_default_timeout(ACTION_TIMEOUT_MS)
            page = await context.new_page()
            cdp = await context.new_cdp_session(page)
            session = Session(
                page=page,
                cdp=cdp,
                app_url=url,
                output_dir=output_dir,
                files_dir=files_dir,
                touch=DEVICES[device].get("has_touch", False),
                stop_event=stop_event,
                coverage_enabled=coverage_enabled,
                source_root=source_root,
                source_prefix=source_prefix,
            )
            await session.open_app()
            server = await asyncio.start_unix_server(session.handle_connection, path=sock_file)
            print(f"Exploring {url} on {device}; socket {sock_file}", flush=True)
            async with server:
                await stop_event.wait()
        finally:
            await browser.close()
            for path in (sock_file, pid_path(state_dir)):
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass


def start_session(url, device, output_dir, state_dir, coverage_enabled, source_root, source_prefix):
    stop_session(state_dir, quiet=True)
    shutil.rmtree(output_dir, ignore_errors=True)
    os.makedirs(output_dir, exist_ok=True)
    os.makedirs(state_dir, exist_ok=True)
    log_path = os.path.join(output_dir, "daemon.log")
    command = [
        sys.executable,
        os.path.abspath(__file__),
        "_serve",
        "--url", url,
        "--device", device,
        "--output", output_dir,
        "--state-dir", state_dir,
    ]
    if not coverage_enabled:
        command.append("--no-coverage")
    if source_root:
        command.extend(["--source-root", source_root])
    if source_prefix:
        command.extend(["--source-prefix", source_prefix])
    with open(log_path, "w") as log_file:
        proc = subprocess.Popen(
            command,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    deadline = time.monotonic() + DAEMON_TIMEOUT_SECONDS
    while True:
        response = ask_daemon_optional(state_dir, {"command": "opening"})
        if response is not None:
            print(response["text"], end="")
            sys.exit(0 if response["ok"] else 1)
        if proc.poll() is not None:
            with open(log_path) as log_file:
                tail = "".join(log_file.readlines()[-30:])
            sys.exit(f"The explorer daemon exited early (code {proc.returncode}). Log:\n{tail}")
        if time.monotonic() > deadline:
            stop_session(state_dir, quiet=True)
            sys.exit(f"The explorer did not start within {DAEMON_TIMEOUT_SECONDS}s; see {display_path(log_path)}")
        time.sleep(0.25)


def main():
    parser = argparse.ArgumentParser(description="Step-by-step web app explorer.", allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)

    def add_state_arg(p):
        p.add_argument("--state-dir", default=default_state_dir(), help="directory for session socket and pid")

    def add_coverage_args(p):
        p.add_argument("--no-coverage", action="store_true", help="disable V8 JavaScript coverage collection")
        p.add_argument(
            "--source-root",
            default=os.environ.get("EXPLORE_SOURCE_ROOT", os.getcwd()),
            help="repo root used to map served JS URLs back to local source files",
        )
        p.add_argument(
            "--source-prefix",
            default=os.environ.get("EXPLORE_SOURCE_PREFIX", ""),
            help="optional subdir under --source-root where served JS lives (e.g. web)",
        )

    p_start = sub.add_parser("start", help="start a new browser session")
    p_start.add_argument("--url", default=os.environ.get("EXPLORE_URL"), required=not os.environ.get("EXPLORE_URL"))
    p_start.add_argument("--device", choices=list(DEVICES), default="desktop")
    p_start.add_argument("--output", default=default_output_dir())
    add_state_arg(p_start)
    add_coverage_args(p_start)

    p_serve = sub.add_parser("_serve", help="run the browser daemon in the foreground (used by start or Docker)")
    p_serve.add_argument("--url", required=True)
    p_serve.add_argument("--device", choices=list(DEVICES), default="desktop")
    p_serve.add_argument("--output", default=default_output_dir())
    add_state_arg(p_serve)
    add_coverage_args(p_serve)

    p_do = sub.add_parser("do", help="execute one step and print the observation")
    add_state_arg(p_do)
    p_do.add_argument("step", nargs=argparse.REMAINDER)

    p_coverage = sub.add_parser("coverage", help="print the JavaScript coverage report so far")
    add_state_arg(p_coverage)

    p_opening = sub.add_parser("opening", help="print the opening observation (for Docker wrappers)")
    add_state_arg(p_opening)

    p_finish = sub.add_parser("finish", help="stop the daemon gracefully over its socket")
    add_state_arg(p_finish)

    p_stop = sub.add_parser("stop", help="stop the running browser session")
    add_state_arg(p_stop)

    args = parser.parse_args()
    if args.command == "start":
        start_session(
            args.url,
            args.device,
            os.path.abspath(args.output),
            os.path.abspath(args.state_dir),
            coverage_enabled=not args.no_coverage,
            source_root=os.path.abspath(args.source_root) if args.source_root else None,
            source_prefix=args.source_prefix,
        )
    elif args.command == "_serve":
        asyncio.run(
            run_daemon(
                args.url,
                args.device,
                os.path.abspath(args.output),
                os.path.abspath(args.state_dir),
                coverage_enabled=not args.no_coverage,
                source_root=os.path.abspath(args.source_root) if args.source_root else None,
                source_prefix=args.source_prefix,
            )
        )
    elif args.command == "do":
        response = ask_daemon(os.path.abspath(args.state_dir), {"command": "do", "step": args.step})
        print(response["text"], end="")
        sys.exit(0 if response["ok"] else 1)
    elif args.command == "coverage":
        response = ask_daemon(os.path.abspath(args.state_dir), {"command": "coverage"})
        print(response["text"], end="")
        sys.exit(0 if response["ok"] else 1)
    elif args.command == "opening":
        response = ask_daemon(os.path.abspath(args.state_dir), {"command": "opening"}, quiet_unreachable=True)
        print(response["text"], end="")
        sys.exit(0 if response["ok"] else 1)
    elif args.command == "finish":
        response = ask_daemon(os.path.abspath(args.state_dir), {"command": "finish"})
        print(response["text"], end="")
        sys.exit(0 if response["ok"] else 1)
    elif args.command == "stop":
        stop_session(os.path.abspath(args.state_dir))


if __name__ == "__main__":
    main()
