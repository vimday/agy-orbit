"""Gemini Web DOM inspection, mode/model/thinking selection, upload, submission, and polling."""

from __future__ import annotations

import contextlib
import json
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .cdp import CDPError, CDPSession
from .constants import GEMINI_APP_URL, THINKING_LEVEL_ALIASES


def inspect_page_state(cdp: CDPSession, selectors: Dict[str, Any]) -> Dict[str, Any]:
    """Extract clean Markdown response text, auth state, active model, and generation indicators."""
    js = f"""
    (() => {{
      const cfg = {json.dumps(selectors)};
      const isVisible = (el) => {{
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
      }};
      const pickVisible = (sels) => {{
        for (const sel of sels) {{
          for (const n of document.querySelectorAll(sel)) {{
            if (isVisible(n)) return n;
          }}
        }}
        return null;
      }};

      const isInsideExcluded = (node, root) => {{
        let cur = node;
        while (cur && cur !== root) {{
          if (cur.nodeType === 1) {{
            for (const tSel of cfg.thought_containers) {{
              if (cur.matches && cur.matches(tSel)) return true;
            }}
            const tag = cur.tagName.toLowerCase();
            if (tag === "button" || tag === "svg" || tag === "style" || tag === "script") return true;
            const cls = (cur.className || "").toString().toLowerCase();
            if (cls.includes("code-block-decoration") || cls.includes("copy-button")) return true;
          }}
          cur = cur.parentNode;
        }}
        return false;
      }};

      const extractCleanMarkdown = (root) => {{
        const out = [];
        const walk = (node) => {{
          if (!node || isInsideExcluded(node, root)) return;
          if (node.nodeType === 3) {{
            out.push(node.nodeValue || "");
            return;
          }}
          if (node.nodeType !== 1) return;
          const tag = node.tagName.toLowerCase();
          if (tag === "pre") {{
            const codeEl = node.querySelector("code");
            const cls = codeEl ? (codeEl.className || "") : "";
            const langMatch = cls.match(/language-([a-zA-Z0-9_+-]+)/);
            const lang = langMatch ? langMatch[1] : "";
            const codeText = (codeEl || node).textContent || "";
            out.push("\\n```" + lang + "\\n" + codeText.replace(/\\n+$/, "") + "\\n```\\n");
            return;
          }}
          if (tag === "code") {{
            out.push("`" + (node.textContent || "") + "`");
            return;
          }}
          if (tag === "br") {{
            out.push("\\n");
            return;
          }}
          if (/^h[1-6]$/.test(tag)) {{
            const level = parseInt(tag[1], 10);
            out.push("\\n" + "#".repeat(level) + " ");
            for (const c of node.childNodes) walk(c);
            out.push("\\n");
            return;
          }}
          if (tag === "li") {{
            out.push("\\n- ");
            for (const c of node.childNodes) walk(c);
            return;
          }}
          if (tag === "table") {{
            const rows = Array.from(node.querySelectorAll("tr"));
            const mdRows = [];
            let headerEmitted = false;
            for (const tr of rows) {{
              const cells = Array.from(tr.querySelectorAll("th, td")).map(c =>
                (c.innerText || c.textContent || "").trim().replace(/\\s+/g, " ").replace(/\\|/g, "\\\\|")
              );
              if (cells.length === 0) continue;
              mdRows.push("| " + cells.join(" | ") + " |");
              if (!headerEmitted) {{
                mdRows.push("| " + cells.map(() => "---").join(" | ") + " |");
                headerEmitted = true;
              }}
            }}
            if (mdRows.length > 0) {{
              out.push("\\n" + mdRows.join("\\n") + "\\n");
            }}
            return;
          }}
          const blockTags = new Set(["p", "div", "section", "article", "blockquote", "tr"]);
          const skipLeadingNewline = tag === "p" && node.parentNode && node.parentNode.tagName &&
            node.parentNode.tagName.toLowerCase() === "li";
          if (blockTags.has(tag) && !skipLeadingNewline) out.push("\\n");
          for (const c of node.childNodes) walk(c);
          if (blockTags.has(tag)) out.push("\\n");
        }};
        walk(root);
        const joined = out.join("").replace(/\\n{{3,}}/g, "\\n\\n").trim();
        return joined || (root.innerText || "").trim();
      }};

      const href = location.href;
      const bodyText = document.body ? document.body.innerText : "";
      const hasSignInBtn = Array.from(
        document.querySelectorAll("button, a[role='button'], a[href*='ServiceLogin']")
      ).some(el => {{
        if (!isVisible(el)) return false;
        const txt = (el.innerText || "").trim();
        return /^(Sign in|登录|登入|ログイン)$/i.test(txt);
      }});
      const signedOut = href.includes("accounts.google.com") ||
        hasSignInBtn ||
        /Sign in to continue|登录以继续|ログインして続行/.test(bodyText.slice(0, 1500));

      const composer = pickVisible(cfg.composer);
      const stopBtn = pickVisible(cfg.stop_button);
      const progressNode = pickVisible(cfg.progress_indicators);
      let activeModel = "";
      for (const sel of (cfg.model_selector || [])) {{
        for (const el of document.querySelectorAll(sel)) {{
          if (!isVisible(el)) continue;
          const txt = (el.innerText || el.getAttribute("aria-label") || "").trim().replace(/\\s+/g, " ");
          if (txt && txt.length <= 60) {{
            activeModel = txt;
            break;
          }}
        }}
        if (activeModel) break;
      }}

      let responses = [];
      for (const sel of cfg.response_containers) {{
        const found = Array.from(document.querySelectorAll(sel))
          .filter(el => !el.closest('user-query, [data-message-author-role="user"]'))
          .map(el => extractCleanMarkdown(el))
          .filter(Boolean);
        if (found.length > 0) {{
          responses = found;
          break;
        }}
      }}

      const escapeRe = (s) => s.replace(/[.*+?^${{}}()|[\\]\\\\]/g, "\\\\$&");
      const matchesApprovalKw = (text, kw) => {{
        const t = (text || "").trim().replace(/\\s+/g, " ");
        if (!t || t.length > 48) return false;
        const lowT = t.toLowerCase();
        const lowK = kw.toLowerCase();
        if (lowT === lowK) return true;
        if (/^[\\x00-\\x7F]+$/.test(lowK)) {{
          return new RegExp("(^|\\\\b)" + escapeRe(lowK) + "(\\\\b|$)", "i").test(t);
        }}
        return t.length <= 24 && lowT.includes(lowK);
      }};
      const excludedSel = [
        'bard-sidenav',
        'side-navigation-content',
        '[role="navigation"]',
        'nav',
        'aside',
        'user-query',
        '[data-message-author-role="user"]',
        'message-content',
        '.thinking-header',
        '.spark-thinking-container',
        ...cfg.thought_containers
      ].join(", ");
      const buttons = Array.from(
        document.querySelectorAll(
          'button, [role="dialog"] [role="button"], mat-dialog-container [role="button"], .cdk-overlay-pane [role="button"]'
        )
      );
      let approvalPrompt = null;
      for (const b of buttons) {{
        if (!isVisible(b)) continue;
        if (b.disabled || b.getAttribute("aria-disabled") === "true") continue;
        if (b.classList.contains("done") || b.classList.contains("completed")) continue;
        if (b.closest(excludedSel)) continue;
        const r = b.getBoundingClientRect();
        const inDialog = Boolean(b.closest('[role="dialog"], mat-dialog-container, .cdk-overlay-pane'));
        const inViewport = r.bottom >= 0 && r.top <= (window.innerHeight || 1200);
        if (!inDialog && !inViewport) continue;
        const txt = (b.innerText || "").trim();
        const aria = (b.getAttribute("aria-label") || "").trim();
        for (const kw of cfg.approval_keywords) {{
          if (matchesApprovalKw(txt, kw) || matchesApprovalKw(aria, kw)) {{
            approvalPrompt = kw;
            break;
          }}
        }}
        if (approvalPrompt) break;
      }}

      let errorBanner = null;
      const recentTail = bodyText.slice(-2000);
      for (const errKw of cfg.error_banners) {{
        if (recentTail.toLowerCase().includes(errKw.toLowerCase())) {{
          errorBanner = errKw;
          break;
        }}
      }}

      return {{
        href,
        signedOut,
        hasComposer: Boolean(composer),
        isGenerating: Boolean(stopBtn) || Boolean(progressNode),
        hasStopButton: Boolean(stopBtn),
        hasProgress: Boolean(progressNode),
        responseCount: responses.length,
        lastResponse: responses.length > 0 ? responses[responses.length - 1] : "",
        activeModel,
        approvalPrompt,
        errorBanner
      }};
    }})()
    """
    state = cdp.eval_js(js)
    if not isinstance(state, dict):
        raise CDPError(f"Unexpected page state payload: {state}")
    return state


def inspect_dom_diagnostics(cdp: CDPSession, selectors: Dict[str, Any]) -> Dict[str, Any]:
    """Return privacy-safe selector probe metrics excluding sidebar conversation titles."""
    js = f"""
    (() => {{
      const cfg = {json.dumps(selectors)};
      const probe = (sels) => sels.map(sel => ({{
        selector: sel,
        totalMatches: document.querySelectorAll(sel).length,
        visibleMatches: Array.from(document.querySelectorAll(sel)).filter(el => {{
          const r = el.getBoundingClientRect();
          return r.width > 0 && r.height > 0;
        }}).length
      }}));
      const fileInputs = document.querySelectorAll('input[type="file"]').length;
      let activeModel = "";
      for (const sel of (cfg.model_selector || [])) {{
        for (const el of document.querySelectorAll(sel)) {{
          const r = el.getBoundingClientRect();
          if (r.width <= 0 || r.height <= 0) continue;
          const txt = (el.innerText || el.getAttribute("aria-label") || "").trim().replace(/\\s+/g, " ");
          if (txt && txt.length <= 60) {{
            activeModel = txt;
            break;
          }}
        }}
        if (activeModel) break;
      }}
      const visibleButtons = Array.from(document.querySelectorAll("button"))
        .filter(b => b.getBoundingClientRect().width > 0)
        .filter(b => !b.closest('bard-sidenav, side-navigation-content, [role="navigation"], nav, aside'))
        .slice(0, 25)
        .map(b => ({{
          className: (b.className || "").toString().slice(0, 60),
          ariaLabel: (b.getAttribute("aria-label") || "").slice(0, 50),
          dataTestId: (b.getAttribute("data-testid") || "").slice(0, 50),
          textPreview: (b.innerText || "").trim().slice(0, 30)
        }}));
      return {{
        pathPattern: location.pathname.replace(/\\/app\\/[a-zA-Z0-9_-]+/, "/app/<REDACTED_THREAD_ID>"),
        composerProbes: probe(cfg.composer),
        sendButtonProbes: probe(cfg.send_button),
        stopButtonProbes: probe(cfg.stop_button),
        responseProbes: probe(cfg.response_containers),
        thinkingProbes: probe(cfg.thinking_selector || []),
        activeModel,
        fileInputCount: fileInputs,
        visibleButtonsSample: visibleButtons
      }};
    }})()
    """
    res = cdp.eval_js(js)
    return res if isinstance(res, dict) else {}


def wait_for_composer(
    cdp: CDPSession,
    selectors: Dict[str, Any],
    timeout: float = 30.0,
    toolbar_wait: float = 4.0,
) -> Dict[str, Any]:
    """Wait for signed-in Gemini Web composer and initial toolbar controls to become ready."""
    deadline = time.monotonic() + timeout
    last_state: Dict[str, Any] = {}
    while time.monotonic() < deadline:
        last_state = inspect_page_state(cdp, selectors)
        if last_state.get("signedOut"):
            raise CDPError(
                "Dedicated Reviewer Chrome is not signed into Google. "
                "Sign into https://gemini.google.com/app once in the Reviewer Chrome window."
            )
        if last_state.get("hasComposer"):
            break
        time.sleep(0.5)
    else:
        raise CDPError(f"Timed out waiting for Gemini composer at {last_state.get('href', GEMINI_APP_URL)}")

    if not last_state.get("activeModel") and toolbar_wait > 0:
        tb_deadline = min(deadline, time.monotonic() + toolbar_wait)
        while time.monotonic() < tb_deadline:
            time.sleep(0.25)
            cur = inspect_page_state(cdp, selectors)
            if cur.get("signedOut"):
                raise CDPError(
                    "Dedicated Reviewer Chrome is not signed into Google. "
                    "Sign into https://gemini.google.com/app once in the Reviewer Chrome window."
                )
            last_state = cur
            if cur.get("activeModel"):
                break
    return last_state


def _probe_mode_toggle_js(keywords: List[str], *, click: bool) -> str:
    action = (
        "el.click(); return hasAttr ? 'clicked' : 'clicked_no_attr';"
        if click
        else "return hasAttr ? 'inactive' : 'no_attr';"
    )
    return f"""
    (() => {{
      const kws = {json.dumps(keywords)}.map(s => s.toLowerCase());
      const candidates = Array.from(
        document.querySelectorAll("button, [role='tab'], [role='radio'], mat-button-toggle button")
      );
      for (const el of candidates) {{
        if (el.closest('bard-sidenav, side-navigation-content, [role="navigation"], nav, aside')) continue;
        const rect = el.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) continue;
        const text = (el.innerText || "").trim().toLowerCase();
        const aria = (el.getAttribute("aria-label") || "").trim().toLowerCase();
        if (kws.some(k => text === k || aria === k || aria.includes(k))) {{
          const hasAttr = el.hasAttribute("aria-pressed") ||
                          el.hasAttribute("aria-selected") ||
                          el.classList.contains("mat-button-toggle");
          const pressed = el.getAttribute("aria-pressed") === "true" ||
                          el.getAttribute("aria-selected") === "true" ||
                          el.classList.contains("mat-button-toggle-checked");
          if (pressed) return "already";
          {action}
        }}
      }}
      return "not_found";
    }})()
    """


def switch_gemini_mode(
    cdp: CDPSession,
    selectors: Dict[str, Any],
    mode: str,
    wait_timeout: float = 8.0,
) -> bool:
    """Wait for segmented mode toggle hydration if needed, switch ('task'/'chat'), and confirm active."""
    keywords = selectors["task_toggle_keywords"] if mode == "task" else selectors["chat_toggle_keywords"]
    click_js = _probe_mode_toggle_js(keywords, click=True)
    verify_js = _probe_mode_toggle_js(keywords, click=False)
    deadline = time.monotonic() + wait_timeout

    while True:
        status = str(cdp.eval_js(click_js) or "")
        if status == "already":
            return True
        if status == "clicked_no_attr":
            time.sleep(0.6)
            return True
        if status == "clicked":
            confirm_deadline = min(deadline, time.monotonic() + 1.5)
            while True:
                time.sleep(0.15)
                if str(cdp.eval_js(verify_js) or "") == "already":
                    return True
                if time.monotonic() >= confirm_deadline:
                    break
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)


def _click_dropdown_item(
    cdp: CDPSession,
    item_selectors: List[str],
    keywords: List[str],
    *,
    last_pane_only: bool = False,
    exclude_test_id_prefix: str = "",
) -> str:
    pick_js = f"""
    (() => {{
      const kws = {json.dumps([k.lower() for k in keywords])};
      const itemSels = {json.dumps(item_selectors)};
      const lastPaneOnly = {"true" if last_pane_only else "false"};
      const excludePrefix = {json.dumps(exclude_test_id_prefix)};
      const panes = Array.from(document.querySelectorAll(".cdk-overlay-pane")).filter(p => {{
        const r = p.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
      }});
      const root = (lastPaneOnly && panes.length > 0) ? panes[panes.length - 1] : document;
      const seen = new Set();
      const matches = [];
      for (const sel of itemSels) {{
        for (const el of root.querySelectorAll(sel)) {{
          if (seen.has(el)) continue;
          seen.add(el);
          if (el.closest('bard-sidenav, side-navigation-content, [role="navigation"], nav, aside')) continue;
          if (excludePrefix) {{
            const tid = el.getAttribute("data-test-id") || el.getAttribute("data-testid") || "";
            if (tid.startsWith(excludePrefix)) continue;
          }}
          const r = el.getBoundingClientRect();
          if (r.width <= 0 || r.height <= 0) continue;
          const txt = (el.innerText || "").trim().replace(/\\s+/g, " ");
          const aria = (el.getAttribute("aria-label") || "").trim().replace(/\\s+/g, " ");
          const lowTxt = txt.toLowerCase();
          const lowAria = aria.toLowerCase();
          const firstTok = lowTxt.split(" ")[0] || "";
          let rank = -1;
          if (kws.some(k => lowTxt === k || lowAria === k || firstTok === k || lowTxt.startsWith(k + " "))) {{
            rank = 0;
          }} else if (kws.some(k => lowTxt.includes(k) || lowAria.includes(k))) {{
            rank = 1;
          }}
          if (rank >= 0) {{
            matches.push({{ el, rank, len: (txt || aria).length }});
          }}
        }}
      }}
      if (matches.length === 0) return "";
      matches.sort((a, b) => (a.rank - b.rank) || (a.len - b.len));
      const chosen = matches[0].el;
      chosen.click();
      return (chosen.innerText || chosen.getAttribute("aria-label") || "").trim();
    }})()
    """
    return str(cdp.eval_js(pick_js) or "")


def _dismiss_overlay(cdp: CDPSession) -> None:
    cdp.call(
        "Input.dispatchKeyEvent",
        {"type": "keyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27},
    )
    cdp.call(
        "Input.dispatchKeyEvent",
        {"type": "keyUp", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27},
    )


def switch_gemini_model(
    cdp: CDPSession,
    selectors: Dict[str, Any],
    target_model: str,
    wait_timeout: float = 8.0,
) -> Tuple[bool, str]:
    """Select target_model (e.g., 'Neon') in Gemini Web's model dropdown after hydration."""
    wanted = (target_model or "").strip()
    if not wanted or wanted.lower() in ("auto", "default", "none"):
        return True, ""

    open_menu_js = f"""
    (() => {{
      for (const sel of {json.dumps(selectors.get("model_selector", []))}) {{
        for (const el of document.querySelectorAll(sel)) {{
          if (el.closest('bard-sidenav, side-navigation-content, [role="navigation"], nav, aside')) continue;
          const r = el.getBoundingClientRect();
          if (r.width > 0 && r.height > 0) {{
            el.click();
            return true;
          }}
        }}
      }}
      return false;
    }})()
    """

    deadline = time.monotonic() + wait_timeout
    cur_model = ""
    opened = False
    while True:
        cur_state = inspect_page_state(cdp, selectors)
        cur_model = str(cur_state.get("activeModel") or "")
        if cur_model and wanted.lower() in cur_model.lower():
            return True, cur_model
        if cdp.eval_js(open_menu_js):
            opened = True
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(0.25)

    if not opened:
        return False, cur_model

    time.sleep(0.45)
    clicked_label = _click_dropdown_item(cdp, selectors.get("model_menu_items", []), [wanted])
    if not clicked_label:
        _dismiss_overlay(cdp)
        return False, cur_model

    confirm_deadline = time.monotonic() + 2.0
    new_model = clicked_label
    while time.monotonic() < confirm_deadline:
        time.sleep(0.2)
        new_state = inspect_page_state(cdp, selectors)
        candidate = str(new_state.get("activeModel") or "")
        if candidate:
            new_model = candidate
            if wanted.lower() in new_model.lower():
                return True, new_model
    return (wanted.lower() in new_model.lower()), new_model


def switch_thinking_level(
    cdp: CDPSession,
    selectors: Dict[str, Any],
    thinking_level: str,
    wait_timeout: float = 1.5,
) -> Tuple[bool, str]:
    """Select reasoning/thinking tier via standalone button or nested model-menu submenu."""
    wanted = (thinking_level or "").strip()
    if not wanted or wanted.lower() in ("auto", "default", "none"):
        return True, "auto"

    keywords = THINKING_LEVEL_ALIASES.get(wanted.lower(), [wanted])
    menu_items = selectors.get("thinking_menu_items", selectors.get("model_menu_items", []))

    def _open_visible(sel_list: List[str]) -> str:
        return f"""
        (() => {{
          for (const sel of {json.dumps(sel_list)}) {{
            for (const el of document.querySelectorAll(sel)) {{
              if (el.closest('bard-sidenav, side-navigation-content, [role="navigation"], nav, aside')) continue;
              const r = el.getBoundingClientRect();
              if (r.width > 0 && r.height > 0) {{
                el.click();
                return true;
              }}
            }}
          }}
          return false;
        }})()
        """

    standalone_js = _open_visible(selectors.get("thinking_selector", []))
    standalone_deadline = time.monotonic() + min(wait_timeout, 0.4)
    while True:
        if cdp.eval_js(standalone_js):
            time.sleep(0.4)
            clicked = _click_dropdown_item(cdp, menu_items, keywords)
            if not clicked:
                _dismiss_overlay(cdp)
                return False, ""
            time.sleep(0.35)
            return True, clicked
        if time.monotonic() >= standalone_deadline:
            break
        time.sleep(0.2)

    model_menu_js = _open_visible(selectors.get("model_selector", []))
    deadline = time.monotonic() + wait_timeout
    opened_model_menu = False
    while True:
        if cdp.eval_js(model_menu_js):
            opened_model_menu = True
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(0.25)
    if not opened_model_menu:
        return False, ""

    time.sleep(0.45)
    submenu_kws = selectors.get("thinking_submenu_keywords", ["思考等级", "Thinking level"])
    submenu_clicked = _click_dropdown_item(cdp, menu_items, submenu_kws)
    if not submenu_clicked:
        _dismiss_overlay(cdp)
        return False, ""

    time.sleep(0.5)
    picked = _click_dropdown_item(
        cdp,
        menu_items,
        keywords,
        last_pane_only=True,
        exclude_test_id_prefix="bard-mode-option-",
    )
    if not picked:
        _dismiss_overlay(cdp)
        time.sleep(0.15)
        _dismiss_overlay(cdp)
        return False, ""

    time.sleep(0.35)
    _dismiss_overlay(cdp)
    return True, picked


def _close_import_dialog(cdp: CDPSession, selectors: Dict[str, Any]) -> None:
    close_js = """
    (() => {
      const btnSels = [
        'button[aria-label*="取消代码导入"]',
        'button[aria-label*="Cancel code import" i]',
        '.cdk-overlay-pane button[aria-label*="取消"]',
        '[role="dialog"] button[aria-label*="cancel" i]',
        '[role="dialog"] button[aria-label*="close" i]',
        '.cdk-overlay-pane button[aria-label*="close" i]'
      ];
      for (const sel of btnSels) {
        for (const b of document.querySelectorAll(sel)) {
          const r = b.getBoundingClientRect();
          if (r.width > 0 && r.height > 0) { b.click(); return true; }
        }
      }
      return false;
    })()
    """
    cdp.eval_js(close_js)
    time.sleep(0.2)
    still_open_js = f"""
    (() => {{
      for (const sel of {json.dumps(selectors.get("import_code_inputs", []))}) {{
        for (const inp of document.querySelectorAll(sel)) {{
          const r = inp.getBoundingClientRect();
          if (r.width > 0 && r.height > 0) return true;
        }}
      }}
      return false;
    }})()
    """
    if cdp.eval_js(still_open_js):
        _dismiss_overlay(cdp)


def import_github_repo_via_cdp(
    cdp: CDPSession,
    selectors: Dict[str, Any],
    repo_url: str,
    branch: str = "",
    timeout: float = 25.0,
) -> bool:
    """Attach a GitHub repository/branch via Gemini Web's Import Code dialog."""
    clean_url = repo_url.strip().rstrip("/")
    if not clean_url:
        return False
    clean_branch = branch.strip()
    target_url = (
        f"{clean_url}/tree/{clean_branch}"
        if clean_branch and clean_branch != "HEAD" and "/tree/" not in clean_url
        else clean_url
    )
    parts = [p for p in urllib.parse.urlparse(clean_url).path.split("/") if p]
    repo_slug = "/".join(parts[-2:]) if len(parts) >= 2 else (parts[-1] if parts else clean_url)
    repo_name = parts[-1] if parts else clean_url

    open_upload_js = f"""
    (() => {{
      for (const sel of {json.dumps(selectors.get("upload_menu_triggers", []))}) {{
        for (const btn of document.querySelectorAll(sel)) {{
          const r = btn.getBoundingClientRect();
          if (r.width > 0 && r.height > 0) {{ btn.click(); return true; }}
        }}
      }}
      return false;
    }})()
    """
    if not cdp.eval_js(open_upload_js):
        return False

    time.sleep(0.45)
    menu_items = selectors.get("thinking_menu_items", selectors.get("model_menu_items", []))
    import_kws = selectors.get("import_code_items", ["导入代码", "Import code"])
    more_kws = selectors.get("more_upload_items", ["更多上传选项", "More upload options"])

    if not _click_dropdown_item(cdp, menu_items, import_kws):
        if not _click_dropdown_item(cdp, menu_items, more_kws):
            _dismiss_overlay(cdp)
            return False
        time.sleep(0.5)
        if not _click_dropdown_item(cdp, menu_items, import_kws, last_pane_only=True):
            _dismiss_overlay(cdp)
            time.sleep(0.15)
            _dismiss_overlay(cdp)
            return False

    set_input_js = f"""
    (() => {{
      const sels = {json.dumps(selectors.get("import_code_inputs", []))};
      const url = {json.dumps(target_url)};
      for (const sel of sels) {{
        for (const inp of document.querySelectorAll(sel)) {{
          const r = inp.getBoundingClientRect();
          if (r.width > 0 && r.height > 0) {{
            inp.focus();
            const desc = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value");
            if (desc && desc.set) {{
              desc.set.call(inp, url);
            }} else {{
              inp.value = url;
            }}
            inp.dispatchEvent(new Event("input", {{ bubbles: true }}));
            inp.dispatchEvent(new Event("change", {{ bubbles: true }}));
            return (inp.value || "").trim() === url ? "set" : "focused";
          }}
        }}
      }}
      return "";
    }})()
    """
    input_deadline = time.monotonic() + 5.0
    input_status = ""
    while True:
        input_status = str(cdp.eval_js(set_input_js) or "")
        if input_status:
            break
        if time.monotonic() >= input_deadline:
            break
        time.sleep(0.25)

    if not input_status:
        _close_import_dialog(cdp, selectors)
        return False

    if input_status == "focused":
        cdp.call("Input.insertText", {"text": target_url})
    time.sleep(0.5)

    confirm_kws = selectors.get("import_confirm_keywords", ["导入", "Import"])
    confirm_js = f"""
    (() => {{
      const kws = {json.dumps([k.lower() for k in confirm_kws])};
      const btns = Array.from(document.querySelectorAll('.cdk-overlay-pane button, [role="dialog"] button, mat-dialog-container button'));
      for (const b of btns) {{
        if (b.disabled) continue;
        const r = b.getBoundingClientRect();
        if (r.width <= 0 || r.height <= 0) continue;
        const t = (b.innerText || "").trim().toLowerCase();
        if (kws.includes(t)) {{ b.click(); return true; }}
      }}
      return false;
    }})()
    """
    if not cdp.eval_js(confirm_js):
        _close_import_dialog(cdp, selectors)
        return False

    poll_js = f"""
    (() => {{
      const isVis = (el) => {{ const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; }};
      let dialogOpen = false;
      for (const sel of {json.dumps(selectors.get("import_code_inputs", []))}) {{
        for (const inp of document.querySelectorAll(sel)) {{
          if (isVis(inp)) {{ dialogOpen = true; break; }}
        }}
        if (dialogOpen) break;
      }}
      const errEl = Array.from(
        document.querySelectorAll('.cdk-overlay-pane mat-error, [role="dialog"] mat-error, [role="dialog"] [role="alert"], .cdk-overlay-pane [role="alert"], .cdk-overlay-pane .error-message')
      ).find(isVis);
      const dialogError = errEl ? (errEl.innerText || "").trim() : "";
      const slug = {json.dumps(repo_slug.lower())};
      const name = {json.dumps(repo_name.lower())};
      const area = document.querySelector("input-area-v2, .input-area-container, fieldset");
      const areaText = area ? (area.innerText || "").toLowerCase() : "";
      const hasChip = Array.from(document.querySelectorAll("input-area-v2 button, .input-area-container button"))
        .some(b => isVis(b) && (b.getAttribute("aria-label") || "").toLowerCase().includes(name));
      return {{
        dialogOpen,
        attached: hasChip || areaText.includes(slug) || areaText.includes(name),
        dialogError,
      }};
    }})()
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.5)
        st = cdp.eval_js(poll_js)
        if isinstance(st, dict):
            if st.get("dialogOpen") and st.get("dialogError"):
                _close_import_dialog(cdp, selectors)
                return False
            if (not st.get("dialogOpen")) and st.get("attached"):
                time.sleep(0.3)
                _dismiss_overlay(cdp)
                return True

    _close_import_dialog(cdp, selectors)
    return False


def upload_attachment_via_cdp(
    cdp: CDPSession,
    selectors: Dict[str, Any],
    file_path: Path,
) -> bool:
    """Attach a local file via Shadow-DOM query or Page.setInterceptFileChooserDialog."""
    resolved_file = str(file_path.resolve())
    cdp.call("DOM.enable")
    try:
        doc = cdp.call("DOM.getDocument", {"depth": -1, "pierce": True})
    except CDPError:
        doc = cdp.call("DOM.getDocument", {"depth": 1})
    root_id = doc.get("root", {}).get("nodeId")
    if not root_id:
        return False

    q = cdp.call("DOM.querySelector", {"nodeId": root_id, "selector": 'input[type="file"]'})
    node_id = q.get("nodeId", 0)
    if node_id:
        cdp.call("DOM.setFileInputFiles", {"nodeId": node_id, "files": [resolved_file]})
        time.sleep(1.0)
        return True

    intercepted = False
    try:
        try:
            cdp.call("Page.setInterceptFileChooserDialog", {"enabled": True})
            intercepted = True
        except CDPError:
            intercepted = False

        click_trigger_js = f"""
        (() => {{
          for (const sel of {json.dumps(selectors.get("upload_menu_triggers", []))}) {{
            for (const btn of document.querySelectorAll(sel)) {{
              const r = btn.getBoundingClientRect();
              if (r.width > 0 && r.height > 0) {{ btn.click(); return true; }}
            }}
          }}
          return false;
        }})()
        """
        if cdp.eval_js(click_trigger_js):
            time.sleep(0.35)
            click_item_js = f"""
            (() => {{
              const items = {json.dumps(selectors.get("upload_menu_items", []))}.map(s => s.toLowerCase());
              const nodes = Array.from(
                document.querySelectorAll("button, [role='menuitem'], [role='option'], mat-list-item")
              );
              for (const n of nodes) {{
                const r = n.getBoundingClientRect();
                if (r.width <= 0 || r.height <= 0) continue;
                const txt = ((n.innerText || "") + " " + (n.getAttribute("aria-label") || ""))
                  .trim().toLowerCase();
                if (items.some(it => txt.includes(it))) {{
                  n.click();
                  return true;
                }}
              }}
              return false;
            }})()
            """
            cdp.eval_js(click_item_js)

        if intercepted:
            ev = cdp.wait_for_event("Page.fileChooserOpened", timeout=3.0)
            if isinstance(ev, dict) and ev.get("backendNodeId"):
                cdp.call(
                    "DOM.setFileInputFiles",
                    {"backendNodeId": ev["backendNodeId"], "files": [resolved_file]},
                )
                time.sleep(1.0)
                return True

        try:
            doc = cdp.call("DOM.getDocument", {"depth": -1, "pierce": True})
        except CDPError:
            doc = cdp.call("DOM.getDocument", {"depth": 1})
        root_id = doc.get("root", {}).get("nodeId", 0)
        if root_id:
            q = cdp.call("DOM.querySelector", {"nodeId": root_id, "selector": 'input[type="file"]'})
            node_id = q.get("nodeId", 0)
            if node_id:
                cdp.call("DOM.setFileInputFiles", {"nodeId": node_id, "files": [resolved_file]})
                time.sleep(1.0)
                return True
        return False
    finally:
        if intercepted:
            with contextlib.suppress(CDPError):
                cdp.call("Page.setInterceptFileChooserDialog", {"enabled": False})


def submit_prompt(
    cdp: CDPSession,
    selectors: Dict[str, Any],
    prompt_text: str,
    *,
    preserve_existing: bool = False,
) -> None:
    """Focus composer, inject prompt text (optionally preserving attached blots), and submit."""
    focus_js = f"""
    (() => {{
      const sels = {json.dumps(selectors["composer"])};
      const preserve = {"true" if preserve_existing else "false"};
      for (const sel of sels) {{
        for (const el of document.querySelectorAll(sel)) {{
          const rect = el.getBoundingClientRect();
          if (rect.width > 0 && rect.height > 0) {{
            el.focus();
            const selObj = window.getSelection();
            if (selObj) {{
              if (preserve) {{
                const range = document.createRange();
                range.selectNodeContents(el);
                range.collapse(false);
                selObj.removeAllRanges();
                selObj.addRange(range);
              }} else {{
                selObj.selectAllChildren(el);
                selObj.deleteFromDocument();
              }}
            }}
            return preserve && (el.innerText || "").trim().length > 0 ? "nonempty" : "ok";
          }}
        }}
      }}
      return "";
    }})()
    """
    focus_state = str(cdp.eval_js(focus_js) or "")
    if not focus_state:
        raise CDPError("Could not focus Gemini prompt editor")

    outgoing_text = ("\n" + prompt_text) if focus_state == "nonempty" else prompt_text
    exec_insert_js = f"""
    (() => {{
      const sels = {json.dumps(selectors["composer"])};
      const text = {json.dumps(outgoing_text)};
      const expectedMin = {min(20, len(prompt_text.strip()) // 2)};
      for (const sel of sels) {{
        for (const el of document.querySelectorAll(sel)) {{
          const rect = el.getBoundingClientRect();
          if (rect.width > 0 && rect.height > 0) {{
            el.focus();
            const ok = document.execCommand && document.execCommand("insertText", false, text);
            if (!ok) return false;
            const actualLen = (el.innerText || "").trim().length;
            return actualLen >= expectedMin;
          }}
        }}
      }}
      return false;
    }})()
    """
    injected_atomically = False
    try:
        injected_atomically = bool(cdp.eval_js(exec_insert_js))
    except CDPError:
        injected_atomically = False

    if not injected_atomically:
        lines = outgoing_text.split("\n")
        if len(lines) <= 60:
            for idx, line in enumerate(lines):
                if line:
                    cdp.call("Input.insertText", {"text": line})
                if idx < len(lines) - 1:
                    cdp.call(
                        "Input.dispatchKeyEvent",
                        {
                            "type": "keyDown",
                            "modifiers": 8,
                            "key": "Enter",
                            "code": "Enter",
                            "windowsVirtualKeyCode": 13,
                        },
                    )
                    cdp.call(
                        "Input.dispatchKeyEvent",
                        {
                            "type": "keyUp",
                            "modifiers": 8,
                            "key": "Enter",
                            "code": "Enter",
                            "windowsVirtualKeyCode": 13,
                        },
                    )
        else:
            chunk_size = 20
            for idx in range(0, len(lines), chunk_size):
                chunk_text = "\n".join(lines[idx : idx + chunk_size])
                if chunk_text:
                    cdp.call("Input.insertText", {"text": chunk_text})
                if idx + chunk_size < len(lines):
                    cdp.call(
                        "Input.dispatchKeyEvent",
                        {
                            "type": "keyDown",
                            "modifiers": 8,
                            "key": "Enter",
                            "code": "Enter",
                            "windowsVirtualKeyCode": 13,
                        },
                    )
                    cdp.call(
                        "Input.dispatchKeyEvent",
                        {
                            "type": "keyUp",
                            "modifiers": 8,
                            "key": "Enter",
                            "code": "Enter",
                            "windowsVirtualKeyCode": 13,
                        },
                    )
    time.sleep(0.4)

    click_send_js = f"""
    (() => {{
      const sels = {json.dumps(selectors["send_button"])};
      for (const sel of sels) {{
        for (const btn of document.querySelectorAll(sel)) {{
          const rect = btn.getBoundingClientRect();
          const disabled = btn.disabled || btn.getAttribute("aria-disabled") === "true";
          if (rect.width > 0 && rect.height > 0 && !disabled) {{
            btn.click();
            return true;
          }}
        }}
      }}
      return false;
    }})()
    """
    if not cdp.eval_js(click_send_js):
        cdp.call(
            "Input.dispatchKeyEvent",
            {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13},
        )
        cdp.call(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13},
        )


def poll_for_response(
    cdp: CDPSession,
    selectors: Dict[str, Any],
    *,
    baseline_count: int,
    baseline_last_text: str,
    mode: str,
    timeout_sec: float,
    poll_interval: float = 2.0,
) -> Tuple[str, str, Optional[str], Optional[str]]:
    """Poll Gemini Web until generation completes or approval/error banner triggers."""
    stable_needed = 5 if mode == "task" else 2

    stable_ticks = 0
    last_candidate = ""
    current_href = GEMINI_APP_URL
    deadline = time.monotonic() + timeout_sec

    time.sleep(min(1.5, poll_interval * 2))

    while time.monotonic() < deadline:
        state = inspect_page_state(cdp, selectors)
        current_href = str(state.get("href") or current_href)

        if state.get("approvalPrompt"):
            return (
                str(state.get("lastResponse", "")),
                current_href,
                str(state["approvalPrompt"]),
                None,
            )

        count = int(state.get("responseCount", 0))
        latest = str(state.get("lastResponse") or "").strip()
        is_generating = bool(state.get("isGenerating"))
        err_banner = state.get("errorBanner")

        has_new_output = bool(latest) and (count > baseline_count or latest != baseline_last_text.strip())

        if err_banner and not is_generating and not has_new_output:
            return latest, current_href, None, str(err_banner)

        if has_new_output and not is_generating:
            if latest == last_candidate:
                stable_ticks += 1
                if stable_ticks >= stable_needed:
                    return latest, current_href, None, (str(err_banner) if err_banner else None)
            else:
                last_candidate = latest
                stable_ticks = 1
        else:
            if latest:
                last_candidate = latest
            stable_ticks = 0

        time.sleep(poll_interval)

    raise CDPError(
        f"Timed out after {int(timeout_sec)}s waiting for Gemini {mode} response at {current_href}"
    )
