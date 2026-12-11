"""Gemini Web DOM inspection, mode/model/thinking selection, upload, submission, and polling."""

from __future__ import annotations

import contextlib
import json
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .cdp import CDPError, CDPSession, extract_thread_id
from .constants import (
    EXACT_APPROVAL_KEYWORDS,
    FAILED_UPLOAD_KEYWORDS,
    GEMINI_APP_URL,
    INLINE_APPROVAL_PHRASES,
    STOP_BUTTON_KEYWORDS,
    THINKING_LEVEL_ALIASES,
)


def inspect_page_state(cdp: CDPSession, selectors: Dict[str, Any]) -> Dict[str, Any]:
    """Extract clean Markdown response text, auth state, active model, and generation indicators."""
    js = f"""
    (() => {{
      const cfg = {json.dumps(selectors)};
      const isVisible = (el) => {{
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
      }};
      const pickVisible = (sels, excludeContainerSel = "") => {{
        for (const sel of sels) {{
          for (const n of document.querySelectorAll(sel)) {{
            if (excludeContainerSel && n.closest(excludeContainerSel)) continue;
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
          if (node.classList && (node.classList.contains("katex-display") || node.classList.contains("katex"))) {{
            const ann = node.querySelector('annotation[encoding="application/x-tex"], annotation');
            const tex = ann ? (ann.textContent || "").trim() : "";
            if (tex) {{
              const isBlock = node.classList.contains("katex-display") ||
                Boolean(node.querySelector('math[display="block"]')) ||
                Boolean(node.closest("math-block, .math-block"));
              out.push(isBlock ? ("\\n$$\\n" + tex + "\\n$$\\n") : ("$" + tex + "$"));
              return;
            }}
          }}
          if (node.classList && node.classList.contains("katex-html")) {{
            const pNode = node.parentNode;
            if (pNode && pNode.querySelector && pNode.querySelector(".katex-mathml")) return;
          }}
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
      const stopBtn = pickVisible(cfg.stop_button, 'bard-sidenav, side-navigation-content, [role="navigation"], nav, aside');
      const progressNode = pickVisible(
        cfg.progress_indicators,
        'input-area-v2, .input-area-container, .attachment-preview-wrapper, bard-sidenav, side-navigation-content, [role="navigation"], nav, aside'
      );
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

      const modelResponses = Array.from(document.querySelectorAll('model-response, [data-message-author-role="model"]'));
      const lastMR = modelResponses.length ? modelResponses[modelResponses.length - 1] : null;
      const lastResponseHasActions = Boolean(
        lastMR &&
        Array.from(
          lastMR.querySelectorAll(
            'copy-button, button[aria-label*="Copy" i], button[aria-label*="复制"], button[aria-label*="複製"], button[aria-label*="コピー"]'
          )
        ).some(isVisible)
      );
      const lastResponseHasSpinner = Boolean(
        lastMR &&
        Array.from(
          lastMR.querySelectorAll('mat-progress-bar, mat-spinner, [role="progressbar"], .thinking-progress')
        ).some(isVisible)
      );
      const lastResponseThinkingDone = Boolean(
        lastMR &&
        Array.from(lastMR.querySelectorAll('.thinking-header')).some(
          el => el.classList.contains("done") || el.classList.contains("completed")
        )
      );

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
      const exactApprovalKws = {json.dumps(list(EXACT_APPROVAL_KEYWORDS))};
      const matchesExactApprovalKw = (text, kw) => {{
        const t = (text || "").trim().replace(/\\s+/g, " ").toLowerCase();
        const k = (kw || "").trim().toLowerCase();
        if (!t || !k) return false;
        return t === k;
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
        'input-area-v2',
        '.input-area-container',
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
        if (!approvalPrompt) {{
          const exactLabel = txt || aria;
          for (const kw of exactApprovalKws) {{
            if (matchesExactApprovalKw(exactLabel, kw)) {{
              approvalPrompt = kw;
              break;
            }}
          }}
        }}
        if (approvalPrompt) break;
      }}

      const inlineApprovalPhrases = {json.dumps(list(INLINE_APPROVAL_PHRASES))};
      if (!approvalPrompt && lastMR) {{
        const inlineExcludeSel = [
          '.thinking-header',
          '.spark-thinking-container',
          'message-actions',
          'pre',
          'code',
          ...cfg.thought_containers
        ].join(", ");
        const inlineBtns = Array.from(lastMR.querySelectorAll('button, [role="button"]')).filter(b => {{
          if (!isVisible(b)) return false;
          if (b.disabled || b.getAttribute("aria-disabled") === "true") return false;
          if (b.classList.contains("done") || b.classList.contains("completed")) return false;
          if (b.closest(inlineExcludeSel)) return false;
          return true;
        }});
        let matchedInlineBtn = null;
        for (const b of inlineBtns) {{
          const txt = (b.innerText || "").trim();
          const aria = (b.getAttribute("aria-label") || "").trim();
          for (const kw of cfg.approval_keywords) {{
            if (matchesApprovalKw(txt, kw) || matchesApprovalKw(aria, kw)) {{
              matchedInlineBtn = kw;
              break;
            }}
          }}
          if (!matchedInlineBtn) {{
            const exactLabel = txt || aria;
            for (const kw of exactApprovalKws) {{
              if (matchesExactApprovalKw(exactLabel, kw)) {{
                matchedInlineBtn = kw;
                break;
              }}
            }}
          }}
          if (matchedInlineBtn) break;
        }}
        const lastMRText = (lastMR.innerText || "").trim().replace(/\\s+/g, " ");
        const lastMRLow = lastMRText.toLowerCase();
        const matchedInlinePhrase = inlineApprovalPhrases.find(p => lastMRLow.includes(p.toLowerCase()));
        if (matchedInlinePhrase && (!lastResponseHasActions || Boolean(matchedInlineBtn))) {{
          approvalPrompt = matchedInlineBtn || matchedInlinePhrase;
        }} else if (!lastResponseHasActions && matchedInlineBtn) {{
          approvalPrompt = matchedInlineBtn;
        }}
      }}

      let errorBanner = null;
      const recentTail = bodyText.slice(-2000);
      for (const errKw of cfg.error_banners) {{
        if (recentTail.toLowerCase().includes(errKw.toLowerCase())) {{
          errorBanner = errKw;
          break;
        }}
      }}

      const userQueries = Array.from(document.querySelectorAll('user-query, [data-message-author-role="user"]'));
      const userQueryCount = userQueries.length;
      const lastUQ = userQueries.length ? userQueries[userQueries.length - 1] : null;
      const lastUserQuery = lastUQ ? (lastUQ.innerText || "").trim().slice(0, 160) : "";
      const composerLength = composer ? (composer.innerText || "").trim().length : 0;

      const resolveDescribedTooltip = (el) => {{
        if (!el) return "";
        const idAttr = el.getAttribute("aria-describedby") || "";
        if (!idAttr) return "";
        const parts = [];
        for (const tid of idAttr.split(/\\s+/)) {{
          if (!tid) continue;
          const tipNode = document.getElementById(tid);
          const t = tipNode ? (tipNode.textContent || "").trim() : "";
          if (t) parts.push(t);
        }}
        return parts.join(" ").trim();
      }};

      const stopKws = {json.dumps(list(STOP_BUTTON_KEYWORDS))};
      const isStopControl = (el) => {{
        if (!el) return false;
        const host = el.closest('gem-icon-button, .send-button, [data-test-id="send-button-container"]');
        if (el.classList.contains("stop") || (host && host.classList.contains("stop"))) return true;
        const combined = (
          (el.getAttribute("aria-label") || "") + " " +
          (el.getAttribute("title") || "") + " " +
          (el.innerText || "")
        ).toLowerCase();
        return stopKws.some(k => combined.includes(k));
      }};

      let sendButtonState = "missing";
      let sendButtonTooltip = "";
      let sawStopSendBtn = false;
      let stopSendTip = "";
      for (const sel of (cfg.send_button || [])) {{
        for (const btn of document.querySelectorAll(sel)) {{
          if (!isVisible(btn)) continue;
          const host = btn.closest('gem-icon-button, [data-test-id="send-button-container"]');
          const container = btn.closest('[data-test-id="send-button-container"]');
          if (isStopControl(btn)) {{
            sawStopSendBtn = true;
            stopSendTip = resolveDescribedTooltip(btn) || (btn.getAttribute("aria-label") || "").trim();
            continue;
          }}
          const isDisabled = Boolean(
            btn.disabled ||
            btn.getAttribute("aria-disabled") === "true" ||
            (host && (host.getAttribute("aria-disabled") === "true" || host.classList.contains("disabled"))) ||
            (container && (container.getAttribute("aria-disabled") === "true" || container.classList.contains("disabled")))
          );
          sendButtonState = isDisabled ? "disabled" : "ready";
          sendButtonTooltip = resolveDescribedTooltip(btn) || resolveDescribedTooltip(host) || resolveDescribedTooltip(container);
          break;
        }}
        if (sendButtonState !== "missing") break;
      }}
      if (sendButtonState === "missing" && sawStopSendBtn) {{
        sendButtonState = "stop";
        sendButtonTooltip = stopSendTip;
      }}

      let chromeError = "";
      const errFrame = document.querySelector("#main-frame-error, .interstitial-wrapper");
      if (href.startsWith("chrome-error://") || errFrame) {{
        const codeEl = document.querySelector(".error-code");
        const msgEl = document.querySelector("#main-message");
        const rawErr = ((codeEl && codeEl.innerText) || (msgEl && msgEl.innerText) || bodyText || href).trim().replace(/\\s+/g, " ");
        chromeError = rawErr.slice(0, 160);
      }}

      let pageHint = "";
      if (!composer) {{
        const mainRoot = document.querySelector("main, chat-window") || document.body;
        const visParts = [];
        if (mainRoot) {{
          for (const el of mainRoot.querySelectorAll("h1, h2, p, span, [role='alert'], .message-text")) {{
            if (el.closest('bard-sidenav, side-navigation-content, [role="navigation"], nav, aside')) continue;
            if (!isVisible(el)) continue;
            const t = (el.innerText || "").trim().replace(/\\s+/g, " ");
            if (t) {{
              visParts.push(t);
              if (visParts.join(" | ").length >= 100) break;
            }}
          }}
        }}
        const snippet = visParts.join(" | ").slice(0, 100);
        pageHint = `title=${{JSON.stringify((document.title || "").slice(0, 60))}}, readyState=${{document.readyState}}${{snippet ? ", text=" + JSON.stringify(snippet) : ""}}`;
      }}

      return {{
        href,
        signedOut,
        hasComposer: Boolean(composer),
        composerLength,
        isGenerating: Boolean(stopBtn) || Boolean(progressNode),
        hasStopButton: Boolean(stopBtn),
        hasProgress: Boolean(progressNode),
        lastResponseHasActions,
        lastResponseHasSpinner,
        lastResponseThinkingDone,
        documentVisibility: document.visibilityState || "",
        responseCount: responses.length,
        lastResponse: responses.length > 0 ? responses[responses.length - 1] : "",
        userQueryCount,
        lastUserQuery,
        activeModel,
        sendButtonState,
        sendButtonTooltip,
        approvalPrompt,
        errorBanner,
        chromeError,
        pageHint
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
      const isVis = (el) => {{
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
      }};
      const probe = (sels) => sels.map(sel => ({{
        selector: sel,
        totalMatches: document.querySelectorAll(sel).length,
        visibleMatches: Array.from(document.querySelectorAll(sel)).filter(isVis).length
      }}));
      const pickVis = (sels, excludeContainerSel = "") => {{
        for (const sel of sels) {{
          for (const el of document.querySelectorAll(sel)) {{
            if (excludeContainerSel && el.closest(excludeContainerSel)) continue;
            if (isVis(el)) return el;
          }}
        }}
        return null;
      }};
      const resolveTip = (el) => {{
        if (!el) return "";
        const idAttr = el.getAttribute("aria-describedby") || "";
        if (!idAttr) return "";
        const parts = [];
        for (const tid of idAttr.split(/\\s+/)) {{
          if (!tid) continue;
          const n = document.getElementById(tid);
          const t = n ? (n.textContent || "").trim() : "";
          if (t) parts.push(t);
        }}
        return parts.join(" ").trim();
      }};
      const fileInputs = document.querySelectorAll('input[type="file"]').length;
      const composerEl = pickVis(cfg.composer || []);
      const composerCharCount = composerEl ? (composerEl.innerText || "").trim().length : 0;
      const stopKws = {json.dumps(list(STOP_BUTTON_KEYWORDS))};
      const isStopCtrl = (el) => {{
        if (!el) return false;
        const host = el.closest('gem-icon-button, .send-button, [data-test-id="send-button-container"]');
        if (el.classList.contains("stop") || (host && host.classList.contains("stop"))) return true;
        const combined = (
          (el.getAttribute("aria-label") || "") + " " +
          (el.getAttribute("title") || "") + " " +
          (el.innerText || "")
        ).toLowerCase();
        return stopKws.some(k => combined.includes(k));
      }};
      let sendButtonState = "missing";
      let sendButtonTooltip = "";
      let sawStopCtrl = false;
      let stopCtrlTip = "";
      for (const sel of (cfg.send_button || [])) {{
        for (const btn of document.querySelectorAll(sel)) {{
          if (!isVis(btn)) continue;
          const host = btn.closest('gem-icon-button, [data-test-id="send-button-container"]');
          const container = btn.closest('[data-test-id="send-button-container"]');
          if (isStopCtrl(btn)) {{
            sawStopCtrl = true;
            stopCtrlTip = resolveTip(btn) || (btn.getAttribute("aria-label") || "").trim();
            continue;
          }}
          const isDis = Boolean(
            btn.disabled ||
            btn.getAttribute("aria-disabled") === "true" ||
            (host && (host.getAttribute("aria-disabled") === "true" || host.classList.contains("disabled"))) ||
            (container && (container.getAttribute("aria-disabled") === "true" || container.classList.contains("disabled")))
          );
          sendButtonState = isDis ? "disabled" : "ready";
          sendButtonTooltip = resolveTip(btn) || resolveTip(host) || resolveTip(container);
          break;
        }}
        if (sendButtonState !== "missing") break;
      }}
      if (sendButtonState === "missing" && sawStopCtrl) {{
        sendButtonState = "stop";
        sendButtonTooltip = stopCtrlTip;
      }}
      let activeModel = "";
      for (const sel of (cfg.model_selector || [])) {{
        for (const el of document.querySelectorAll(sel)) {{
          if (!isVis(el)) continue;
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
        composerCharCount,
        sendButtonState,
        sendButtonTooltip,
        userQueryCount: document.querySelectorAll('user-query, [data-message-author-role="user"]').length,
        responseCount: document.querySelectorAll('model-response, [data-message-author-role="model"]').length,
        isGenerating: Boolean(
          pickVis(cfg.stop_button || [], 'bard-sidenav, side-navigation-content, [role="navigation"], nav, aside') ||
          pickVis(cfg.progress_indicators || [], 'input-area-v2, .input-area-container, .attachment-preview-wrapper, bard-sidenav, side-navigation-content, [role="navigation"], nav, aside')
        ),
        documentVisibility: document.visibilityState || "",
        fileInputCount: fileInputs,
        visibleButtonsSample: visibleButtons
      }};
    }})()
    """
    res = cdp.eval_js(js)
    return res if isinstance(res, dict) else {}


def is_failed_upload_tooltip(tooltip: str) -> bool:
    """Return True when a disabled send tooltip indicates a failed attachment upload."""
    low = tooltip.strip().lower()
    if not low:
        return False
    return any(kw.lower() in low for kw in FAILED_UPLOAD_KEYWORDS)


def is_stuck_stop_state(state: Dict[str, Any]) -> bool:
    """Return True when the Stop button stays visible after the latest response already finished."""
    return (
        bool(state.get("isGenerating"))
        and bool(state.get("hasStopButton"))
        and not bool(state.get("hasProgress"))
        and not bool(state.get("lastResponseHasSpinner"))
        and bool(state.get("lastResponseHasActions"))
    )


def recover_stuck_stop_state(
    cdp: CDPSession,
    selectors: Dict[str, Any],
    *,
    expected_url: Optional[str] = None,
) -> bool:
    """Reload a bound Gemini thread to clear a stuck Stop button left over from a finished turn."""
    state = inspect_page_state(cdp, selectors)
    if not is_stuck_stop_state(state):
        return True
    href = str(state.get("href") or "")
    target_url = expected_url or (href if extract_thread_id(href) else "")
    if not target_url:
        return False
    cdp.call("Page.navigate", {"url": target_url})
    time.sleep(0.8)
    refreshed = wait_for_composer(cdp, selectors, timeout=25.0, expected_url=target_url)
    return str(refreshed.get("sendButtonState") or "") != "stop"


def clear_failed_uploads(cdp: CDPSession) -> bool:
    """Clear failed/stale attachment chips and reset non-empty file inputs on the page."""
    js = """
    (() => {
      /* orbitClearUploads */
      let acted = false;
      const previewRootSel = '.attachment-preview-wrapper, uploader-file-preview, file-preview, [data-test-id*="file-preview"]';
      const removeKw = /remove|delete|cancel|close|移除|删除|取消|關閉|关闭|削除/i;
      for (const root of document.querySelectorAll(previewRootSel)) {
        for (const btn of root.querySelectorAll('button, [role="button"]')) {
          const r = btn.getBoundingClientRect();
          if (r.width <= 0 || r.height <= 0) continue;
          const label = ((btn.getAttribute("aria-label") || "") + " " + (btn.innerText || "")).trim();
          if (!label || removeKw.test(label)) {
            btn.click();
            acted = true;
          }
        }
      }
      for (const inp of document.querySelectorAll('input[type="file"]')) {
        if (inp.files && inp.files.length > 0) {
          try {
            inp.value = "";
            inp.dispatchEvent(new Event("change", { bubbles: true }));
            acted = true;
          } catch (_e) {}
        }
      }
      return acted;
    })()
    """
    with contextlib.suppress(CDPError):
        return bool(cdp.eval_js(js))
    return False


def wait_for_composer(
    cdp: CDPSession,
    selectors: Dict[str, Any],
    timeout: float = 30.0,
    toolbar_wait: float = 4.0,
    expected_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Wait for signed-in Gemini Web composer, auto-recovering transient chrome-error pages."""
    target_url = expected_url or GEMINI_APP_URL
    deadline = time.monotonic() + timeout
    last_state: Dict[str, Any] = {}
    nav_retries = 0
    max_nav_retries = 3
    blank_since: Optional[float] = None

    while time.monotonic() < deadline:
        last_state = inspect_page_state(cdp, selectors)
        if last_state.get("signedOut"):
            raise CDPError(
                "Dedicated Reviewer Chrome is not signed into Google. "
                "Sign into https://gemini.google.com/app once in the Reviewer Chrome window."
            )
        if last_state.get("hasComposer"):
            break

        href = str(last_state.get("href") or "")
        chrome_err = str(last_state.get("chromeError") or "")
        remaining = deadline - time.monotonic()
        if href.startswith("chrome-error://") or bool(chrome_err):
            blank_since = None
            if nav_retries < max_nav_retries and remaining > 0.2:
                nav_retries += 1
                time.sleep(min(1.2 * nav_retries, max(0.05, remaining * 0.25)))
                cdp.call("Page.navigate", {"url": target_url})
                time.sleep(0.5)
                continue
        elif href in ("", "about:blank"):
            if blank_since is None:
                blank_since = time.monotonic()
            elif time.monotonic() - blank_since >= 2.0 and nav_retries < max_nav_retries and remaining > 0.2:
                nav_retries += 1
                cdp.call("Page.navigate", {"url": target_url})
                time.sleep(0.5)
                blank_since = None
                continue
        else:
            blank_since = None

        time.sleep(0.5)
    else:
        final_href = str(last_state.get("href") or target_url)
        chrome_err = str(last_state.get("chromeError") or "")
        page_hint = str(last_state.get("pageHint") or "")
        if nav_retries > 0 or chrome_err:
            detail = f" ({chrome_err})" if chrome_err else ""
            raise CDPError(
                f"Timed out waiting for Gemini composer at {final_href} after {nav_retries} reload "
                f"retries{detail}. Check Chrome network/proxy access to {target_url}."
            )
        hint_detail = f" ({page_hint})" if page_hint else ""
        raise CDPError(f"Timed out waiting for Gemini composer at {final_href}{hint_detail}")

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


def recover_failed_upload_state(
    cdp: CDPSession,
    selectors: Dict[str, Any],
    *,
    expected_url: Optional[str] = None,
) -> bool:
    """Clear a stuck failed-upload state, reloading the bound thread URL if a ghost lock persists."""
    clear_failed_uploads(cdp)
    time.sleep(0.3)
    state = inspect_page_state(cdp, selectors)
    if not is_failed_upload_tooltip(str(state.get("sendButtonTooltip") or "")):
        return True

    href = str(state.get("href") or "")
    target_url = expected_url or (href if extract_thread_id(href) else "")
    if not target_url:
        return False

    cdp.call("Page.navigate", {"url": target_url})
    time.sleep(0.8)
    refreshed = wait_for_composer(cdp, selectors, timeout=25.0, expected_url=target_url)
    return not is_failed_upload_tooltip(str(refreshed.get("sendButtonTooltip") or ""))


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
        time.sleep(0.2)
    if cdp.eval_js(still_open_js):
        with contextlib.suppress(CDPError):
            cdp.eval_js(
                """(() => {
                  const bd = document.querySelector('.cdk-overlay-backdrop');
                  if (bd) { bd.click(); return true; }
                  return false;
                })()"""
            )
        time.sleep(0.2)
        _dismiss_overlay(cdp)


def _cdp_mouse_click_import_confirm(cdp: CDPSession, selectors: Dict[str, Any]) -> bool:
    """Click the active Import confirm button in the dialog using real CDP mouse coordinates."""
    confirm_kws = selectors.get("import_confirm_keywords", ["导入", "Import"])
    coords_js = f"""
    (() => {{
      /* orbitImportConfirmCoords */
      const kws = {json.dumps([k.lower() for k in confirm_kws])};
      const btns = Array.from(document.querySelectorAll('.cdk-overlay-pane button, [role="dialog"] button, mat-dialog-container button'));
      for (const b of btns) {{
        if (b.disabled || b.getAttribute("aria-disabled") === "true") continue;
        const r = b.getBoundingClientRect();
        if (r.width <= 0 || r.height <= 0) continue;
        const t = (b.innerText || "").trim().toLowerCase();
        if (kws.includes(t)) {{
          return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }};
        }}
      }}
      return null;
    }})()
    """
    pos = cdp.eval_js(coords_js)
    if not isinstance(pos, dict) or "x" not in pos or "y" not in pos:
        return False
    x = float(pos["x"])
    y = float(pos["y"])
    with contextlib.suppress(CDPError):
        cdp.call(
            "Input.dispatchMouseEvent",
            {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1},
        )
        cdp.call(
            "Input.dispatchMouseEvent",
            {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1},
        )
        return True
    return False


def import_github_repo_via_cdp(
    cdp: CDPSession,
    selectors: Dict[str, Any],
    repo_url: str,
    branch: str = "",
    timeout: float = 45.0,
    reason_out: Optional[List[str]] = None,
) -> bool:
    """Attach a GitHub repository/branch via Gemini Web's Import Code dialog."""
    cdp.set_focus_emulation(True)

    def _fail(reason: str) -> bool:
        if reason_out is not None:
            reason_out.append(reason)
        return False

    clean_url = repo_url.strip().rstrip("/")
    if not clean_url:
        return _fail("empty_repo_url")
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
      const candidates = [];
      for (const sel of {json.dumps(selectors.get("upload_menu_triggers", []))}) {{
        for (const btn of document.querySelectorAll(sel)) {{
          const r = btn.getBoundingClientRect();
          if (r.width <= 0 || r.height <= 0) continue;
          const isListItem = btn.classList.contains("mat-mdc-list-item");
          candidates.push({{ btn, rank: isListItem ? 1 : 0 }});
        }}
      }}
      if (candidates.length === 0) return false;
      candidates.sort((a, b) => a.rank - b.rank);
      candidates[0].btn.click();
      return true;
    }})()
    """
    if not cdp.eval_js(open_upload_js):
        return _fail("upload_trigger_not_found")

    time.sleep(0.45)
    menu_items = selectors.get("thinking_menu_items", selectors.get("model_menu_items", []))
    import_kws = selectors.get("import_code_items", ["导入代码", "Import code"])
    more_kws = selectors.get("more_upload_items", ["更多上传选项", "More upload options"])

    if not _click_dropdown_item(cdp, menu_items, import_kws):
        if not _click_dropdown_item(cdp, menu_items, more_kws):
            _dismiss_overlay(cdp)
            return _fail("more_upload_options_not_found")
        time.sleep(0.5)
        if not _click_dropdown_item(cdp, menu_items, import_kws, last_pane_only=True):
            _dismiss_overlay(cdp)
            time.sleep(0.15)
            _dismiss_overlay(cdp)
            return _fail("import_code_item_not_found")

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
        return _fail("import_dialog_input_not_found")

    if input_status == "focused":
        cdp.call("Input.insertText", {"text": target_url})

    confirm_kws = selectors.get("import_confirm_keywords", ["导入", "Import"])
    confirm_js = f"""
    (() => {{
      const kws = {json.dumps([k.lower() for k in confirm_kws])};
      const btns = Array.from(document.querySelectorAll('.cdk-overlay-pane button, [role="dialog"] button, mat-dialog-container button'));
      for (const b of btns) {{
        if (b.disabled || b.getAttribute("aria-disabled") === "true") continue;
        const r = b.getBoundingClientRect();
        if (r.width <= 0 || r.height <= 0) continue;
        const t = (b.innerText || "").trim().toLowerCase();
        if (kws.includes(t)) {{ b.click(); return true; }}
      }}
      return false;
    }})()
    """
    confirm_deadline = time.monotonic() + min(4.0, timeout)
    confirmed_click = False
    while True:
        if cdp.eval_js(confirm_js):
            confirmed_click = True
            break
        if time.monotonic() >= confirm_deadline:
            break
        time.sleep(0.25)
    if not confirmed_click:
        _close_import_dialog(cdp, selectors)
        return _fail("import_confirm_button_disabled_or_missing")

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
      const previewArea = document.querySelector(".attachment-preview-wrapper, uploader-file-preview, file-preview");
      const areaText = area ? ((area.innerText || area.textContent || "").toLowerCase()) : "";
      const prevText = previewArea ? ((previewArea.innerText || previewArea.textContent || "").toLowerCase()) : "";
      const hasCodeLink = Array.from(
        document.querySelectorAll('input-area-v2 a[href*="github.com"], .input-area-container a[href*="github.com"], .attachment-preview-wrapper a[href*="github.com"], [data-test-id="code-link-preview-container"]')
      ).some(el => {{
        if (!isVis(el)) return false;
        const h = (el.getAttribute("href") || "").toLowerCase();
        const tx = (el.textContent || "").toLowerCase();
        return h.includes(slug) || h.includes(name) || tx.includes(slug) || tx.includes(name);
      }});
      const hasChip = Array.from(
        document.querySelectorAll('input-area-v2 button, input-area-v2 [aria-label], .input-area-container button, .attachment-preview-wrapper [aria-label], [data-test-id="uploaded-file"]')
      ).some(b => {{
        if (!isVis(b)) return false;
        const lbl = (b.getAttribute("aria-label") || "").toLowerCase();
        const tx = (b.innerText || b.textContent || "").toLowerCase();
        return lbl.includes(slug) || lbl.includes(name) || tx.includes(slug) || tx.includes(name);
      }});
      const importing = Array.from(
        document.querySelectorAll('input-area-v2 mat-progress-bar, input-area-v2 mat-progress-spinner, input-area-v2 [role="progressbar"], .attachment-preview-wrapper [role="progressbar"], .cdk-overlay-pane [role="progressbar"], [role="dialog"] [role="progressbar"]')
      ).some(isVis);
      return {{
        dialogOpen,
        attached: hasCodeLink || hasChip || areaText.includes(slug) || areaText.includes(name) || prevText.includes(slug) || prevText.includes(name),
        importing,
        dialogError,
      }};
    }})()
    """
    poll_start = time.monotonic()
    deadline = poll_start + timeout
    retry_after = min(5.0, max(0.05, timeout * 0.2))
    stall_abort_after = min(10.0, max(0.1, timeout * 0.35))
    retried_confirm = False
    stalled_since: Optional[float] = None
    last_st: Dict[str, Any] = {}
    while time.monotonic() < deadline:
        time.sleep(0.5)
        st = cdp.eval_js(poll_js)
        if isinstance(st, dict):
            last_st = st
            if st.get("dialogOpen") and st.get("dialogError"):
                _close_import_dialog(cdp, selectors)
                return _fail(f"dialog_error:{str(st['dialogError'])[:80]}")
            if (not st.get("dialogOpen")) and st.get("attached") and (not st.get("importing")):
                time.sleep(0.3)
                _dismiss_overlay(cdp)
                return True
            if st.get("dialogOpen") and (not st.get("importing")) and (not st.get("attached")):
                now = time.monotonic()
                if not retried_confirm and (now - poll_start) >= retry_after:
                    retried_confirm = True
                    stalled_since = now
                    with contextlib.suppress(CDPError):
                        cdp.call("Page.bringToFront")
                    if not _cdp_mouse_click_import_confirm(cdp, selectors):
                        with contextlib.suppress(CDPError):
                            cdp.eval_js(confirm_js)
                elif (
                    retried_confirm
                    and stalled_since is not None
                    and (now - stalled_since) >= stall_abort_after
                ):
                    _close_import_dialog(cdp, selectors)
                    return _fail("timeout_dialog_still_open")
            else:
                stalled_since = None

    if last_st.get("dialogOpen"):
        _close_import_dialog(cdp, selectors)
        return _fail("timeout_dialog_still_open")
    if last_st.get("importing"):
        return _fail("timeout_still_importing")
    return _fail("timeout_no_chip_detected")


def _select_file_input_node_id(cdp: CDPSession, root_id: int, suffix: str) -> int:
    """Select the file input node best matching suffix (excluding image/video-only inputs)."""
    node_ids: List[int] = []
    with contextlib.suppress(CDPError):
        q_all = cdp.call("DOM.querySelectorAll", {"nodeId": root_id, "selector": 'input[type="file"]'})
        raw_ids = q_all.get("nodeIds", [])
        if isinstance(raw_ids, list):
            node_ids = [int(nid) for nid in raw_ids if int(nid) > 0]

    if len(node_ids) == 1:
        return node_ids[0]
    if len(node_ids) > 1:
        norm_suffix = suffix.strip().lower()
        fallback_nid = 0
        for nid in node_ids:
            attrs_list: List[str] = []
            with contextlib.suppress(CDPError):
                attr_res = cdp.call("DOM.getAttributes", {"nodeId": nid})
                raw_attrs = attr_res.get("attributes", [])
                if isinstance(raw_attrs, list):
                    attrs_list = [str(a) for a in raw_attrs]
            attrs: Dict[str, str] = {}
            for idx in range(0, len(attrs_list) - 1, 2):
                attrs[attrs_list[idx]] = attrs_list[idx + 1]
            accept = attrs.get("accept", "").lower()
            if norm_suffix and norm_suffix in accept:
                return nid
            tokens = [tok.strip() for tok in accept.split(",") if tok.strip()]
            is_media_only = bool(tokens) and all(tok.startswith(("image/", "video/")) for tok in tokens)
            if not is_media_only and not fallback_nid:
                fallback_nid = nid
        return fallback_nid or node_ids[0]

    q = cdp.call("DOM.querySelector", {"nodeId": root_id, "selector": 'input[type="file"]'})
    return int(q.get("nodeId", 0) or 0)


def _wait_for_upload_completion(
    cdp: CDPSession,
    file_name: str,
    timeout: float = 15.0,
) -> bool:
    """Poll attachment preview and upload tooltips until upload succeeds, fails, or times out."""
    stem = Path(file_name).stem.lower()
    fname = file_name.lower()
    probe_js = f"""
    (() => {{
      /* orbitUploadProbe */
      const kws = {json.dumps([k.lower() for k in FAILED_UPLOAD_KEYWORDS])};
      const fname = {json.dumps(fname)};
      const stem = {json.dumps(stem)};
      const isVis = (el) => {{
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
      }};
      const area = document.querySelector("input-area-v2, .input-area-container, fieldset");
      if (area) {{
        for (const el of area.querySelectorAll("[aria-describedby]")) {{
          const idAttr = el.getAttribute("aria-describedby") || "";
          for (const tid of idAttr.split(/\\s+/)) {{
            if (!tid) continue;
            const tipNode = document.getElementById(tid);
            const tip = tipNode ? (tipNode.textContent || "").trim() : "";
            if (tip && kws.some(k => tip.toLowerCase().includes(k))) {{
              return {{ status: "failed", tooltip: tip }};
            }}
          }}
        }}
        for (const spin of area.querySelectorAll('mat-progress-bar, mat-progress-spinner, mat-spinner, [role="progressbar"]')) {{
          if (isVis(spin)) {{
            return {{ status: "uploading", tooltip: "" }};
          }}
        }}
      }}
      const previews = Array.from(
        document.querySelectorAll('.attachment-preview-wrapper, uploader-file-preview, file-preview, [data-test-id*="file-preview"]')
      );
      for (const prev of previews) {{
        const txt = (prev.innerText || "").trim();
        const low = txt.toLowerCase();
        if (txt && kws.some(k => low.includes(k))) {{
          return {{ status: "failed", tooltip: txt.slice(0, 160) }};
        }}
        if (fname && low.includes(fname)) {{
          return {{ status: "attached", tooltip: "" }};
        }}
        if (stem && stem.length >= 4 && low.includes(stem)) {{
          return {{ status: "attached", tooltip: "" }};
        }}
        const hasChip = Array.from(prev.querySelectorAll('uploader-file-preview, file-preview, [data-test-id*="file-preview"], mat-chip')).some(isVis);
        if (hasChip) {{
          return {{ status: "attached", tooltip: "" }};
        }}
      }}
      if (area) {{
        const busyBtn = Array.from(
          area.querySelectorAll(
            'gem-icon-button[aria-disabled="true"], button[aria-disabled="true"][aria-label*="Send" i], button[aria-disabled="true"][aria-label*="发送"], button[aria-disabled="true"][aria-label*="傳送"], button[aria-disabled="true"][aria-label*="送信"]'
          )
        ).some(isVis);
        if (busyBtn) {{
          return {{ status: "uploading", tooltip: "" }};
        }}
      }}
      return {{ status: "unknown", tooltip: "" }};
    }})()
    """
    deadline = time.monotonic() + timeout
    unknown_since: Optional[float] = None
    while time.monotonic() < deadline:
        res = cdp.eval_js(probe_js)
        if not isinstance(res, dict):
            time.sleep(0.5)
            return True
        status = str(res.get("status") or "unknown")
        if status == "attached":
            return True
        if status == "failed":
            clear_failed_uploads(cdp)
            return False
        if status == "uploading":
            unknown_since = None
        else:
            if unknown_since is None:
                unknown_since = time.monotonic()
            elif time.monotonic() - unknown_since >= 2.0:
                return True
        time.sleep(0.3)

    clear_failed_uploads(cdp)
    return False


def upload_attachment_via_cdp(
    cdp: CDPSession,
    selectors: Dict[str, Any],
    file_path: Path,
    timeout: float = 15.0,
) -> bool:
    """Attach a local file via Shadow-DOM query or Page.setInterceptFileChooserDialog and verify completion."""
    resolved_file = str(file_path.resolve())
    suffix = file_path.suffix
    cdp.call("DOM.enable")
    try:
        doc = cdp.call("DOM.getDocument", {"depth": -1, "pierce": True})
    except CDPError:
        doc = cdp.call("DOM.getDocument", {"depth": 1})
    root_id = doc.get("root", {}).get("nodeId")
    if not root_id:
        return False

    node_id = _select_file_input_node_id(cdp, int(root_id), suffix)
    if node_id:
        cdp.call("DOM.setFileInputFiles", {"nodeId": node_id, "files": [resolved_file]})
        return _wait_for_upload_completion(cdp, file_path.name, timeout=timeout)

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
                return _wait_for_upload_completion(cdp, file_path.name, timeout=timeout)

        try:
            doc = cdp.call("DOM.getDocument", {"depth": -1, "pierce": True})
        except CDPError:
            doc = cdp.call("DOM.getDocument", {"depth": 1})
        root_id = doc.get("root", {}).get("nodeId", 0)
        if root_id:
            node_id = _select_file_input_node_id(cdp, int(root_id), suffix)
            if node_id:
                cdp.call("DOM.setFileInputFiles", {"nodeId": node_id, "files": [resolved_file]})
                return _wait_for_upload_completion(cdp, file_path.name, timeout=timeout)
        return False
    finally:
        if intercepted:
            with contextlib.suppress(CDPError):
                cdp.call("Page.setInterceptFileChooserDialog", {"enabled": False})


def _dispatch_composer_input_event(cdp: CDPSession, selectors: Dict[str, Any]) -> None:
    """Dispatch a synthetic input event on the active Gemini composer so Angular updates controls."""
    js = f"""
    (() => {{
      const sels = {json.dumps(selectors["composer"])};
      for (const sel of sels) {{
        for (const el of document.querySelectorAll(sel)) {{
          const rect = el.getBoundingClientRect();
          if (rect.width > 0 && rect.height > 0) {{
            el.focus();
            try {{
              el.dispatchEvent(new InputEvent("input", {{ bubbles: true, inputType: "insertText" }}));
            }} catch (_e) {{
              el.dispatchEvent(new Event("input", {{ bubbles: true }}));
            }}
            return true;
          }}
        }}
      }}
      return false;
    }})()
    """
    with contextlib.suppress(CDPError):
        cdp.eval_js(js)


def _cdp_mouse_click_send_button(cdp: CDPSession, selectors: Dict[str, Any]) -> bool:
    """Click the active non-stop Send button using real CDP mouse coordinates."""
    coords_js = f"""
    (() => {{
      const sels = {json.dumps(selectors["send_button"])};
      const stopKws = {json.dumps(list(STOP_BUTTON_KEYWORDS))};
      const isStop = (el) => {{
        const host = el.closest('gem-icon-button, .send-button, [data-test-id="send-button-container"]');
        if (el.classList.contains("stop") || (host && host.classList.contains("stop"))) return true;
        const combined = (
          (el.getAttribute("aria-label") || "") + " " +
          (el.getAttribute("title") || "") + " " +
          (el.innerText || "")
        ).toLowerCase();
        return stopKws.some(k => combined.includes(k));
      }};
      for (const sel of sels) {{
        for (const btn of document.querySelectorAll(sel)) {{
          const r = btn.getBoundingClientRect();
          if (r.width <= 0 || r.height <= 0) continue;
          if (isStop(btn)) continue;
          if (btn.disabled || btn.getAttribute("aria-disabled") === "true") continue;
          return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }};
        }}
      }}
      return null;
    }})()
    """
    pos = cdp.eval_js(coords_js)
    if not isinstance(pos, dict) or "x" not in pos or "y" not in pos:
        return False
    x = float(pos["x"])
    y = float(pos["y"])
    with contextlib.suppress(CDPError):
        cdp.call(
            "Input.dispatchMouseEvent",
            {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1},
        )
        cdp.call(
            "Input.dispatchMouseEvent",
            {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1},
        )
        return True
    return False


def submit_prompt(
    cdp: CDPSession,
    selectors: Dict[str, Any],
    prompt_text: str,
    *,
    preserve_existing: bool = False,
    send_wait: float = 6.0,
    verify_wait: float = 5.0,
) -> None:
    """Focus composer, inject prompt text, click Send with readiness polling, and verify submission."""
    cdp.set_focus_emulation(True)
    baseline = inspect_page_state(cdp, selectors)
    if (
        str(baseline.get("sendButtonState") or "") == "stop"
        and bool(baseline.get("hasStopButton"))
        and not bool(baseline.get("lastResponseHasActions"))
    ):
        raise CDPError(
            f"Gemini is still generating on {baseline.get('href', GEMINI_APP_URL)} "
            "(send button is in Stop state) — wait or run with --collect-only before sending a new prompt."
        )
    base_resp_count = int(baseline.get("responseCount", 0))
    base_last_resp = str(baseline.get("lastResponse") or "").strip()
    base_uq_count = int(baseline.get("userQueryCount", 0))
    base_last_uq = str(baseline.get("lastUserQuery") or "").strip()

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
                if (document.execCommand) {{
                  try {{
                    document.execCommand("selectAll", false, null);
                    document.execCommand("delete", false, null);
                  }} catch (_e) {{}}
                }}
                if ((el.innerText || "").trim().length > 0) {{
                  selObj.selectAllChildren(el);
                  selObj.deleteFromDocument();
                }}
                if ((el.innerText || "").trim().length > 0) {{
                  el.innerHTML = "<p><br></p>";
                  el.dispatchEvent(new Event("input", {{ bubbles: true }}));
                }}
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
            try {{
              el.dispatchEvent(new InputEvent("input", {{ bubbles: true, inputType: "insertText" }}));
            }} catch (_e) {{
              el.dispatchEvent(new Event("input", {{ bubbles: true }}));
            }}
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
        _dispatch_composer_input_event(cdp, selectors)

    click_send_js = f"""
    (() => {{
      const sels = {json.dumps(selectors["send_button"])};
      const stopKws = {json.dumps(list(STOP_BUTTON_KEYWORDS))};
      const isStop = (el) => {{
        const host = el.closest('gem-icon-button, .send-button, [data-test-id="send-button-container"]');
        if (el.classList.contains("stop") || (host && host.classList.contains("stop"))) return true;
        const combined = (
          (el.getAttribute("aria-label") || "") + " " +
          (el.getAttribute("title") || "") + " " +
          (el.innerText || "")
        ).toLowerCase();
        return stopKws.some(k => combined.includes(k));
      }};
      const resolveTip = (el) => {{
        if (!el) return "";
        const idAttr = el.getAttribute("aria-describedby") || "";
        if (!idAttr) return "";
        const parts = [];
        for (const tid of idAttr.split(/\\s+/)) {{
          if (!tid) continue;
          const n = document.getElementById(tid);
          const t = n ? (n.textContent || "").trim() : "";
          if (t) parts.push(t);
        }}
        return parts.join(" ").trim();
      }};
      let sawStop = false;
      let stopTip = "";
      for (const sel of sels) {{
        for (const btn of document.querySelectorAll(sel)) {{
          const rect = btn.getBoundingClientRect();
          if (rect.width <= 0 || rect.height <= 0) continue;
          if (isStop(btn)) {{
            sawStop = true;
            stopTip = resolveTip(btn) || (btn.getAttribute("aria-label") || "").trim();
            continue;
          }}
          const host = btn.closest('gem-icon-button, [data-test-id="send-button-container"]');
          const container = btn.closest('[data-test-id="send-button-container"]');
          const disabled = Boolean(
            btn.disabled ||
            btn.getAttribute("aria-disabled") === "true" ||
            (host && (host.getAttribute("aria-disabled") === "true" || host.classList.contains("disabled"))) ||
            (container && (container.getAttribute("aria-disabled") === "true" || container.classList.contains("disabled")))
          );
          if (!disabled) {{
            btn.click();
            return {{ status: "clicked", tooltip: "" }};
          }}
          const tip = resolveTip(btn) || resolveTip(host) || resolveTip(container);
          return {{ status: "disabled", tooltip: tip }};
        }}
      }}
      if (sawStop) {{
        return {{ status: "stop", tooltip: stopTip }};
      }}
      return {{ status: "missing", tooltip: "" }};
    }})()
    """

    send_start = time.monotonic()
    send_deadline = send_start + send_wait
    clicked = False
    btn_status = "missing"
    btn_tooltip = ""
    retriggered_input = False
    while True:
        raw_res = cdp.eval_js(click_send_js)
        if raw_res is True or (isinstance(raw_res, dict) and raw_res.get("status") == "clicked"):
            clicked = True
            break
        if isinstance(raw_res, dict):
            btn_status = str(raw_res.get("status") or "missing")
            btn_tooltip = str(raw_res.get("tooltip") or "")
        else:
            btn_status = "missing"
            btn_tooltip = ""

        if btn_status == "stop":
            raise CDPError(
                f"Gemini send button is currently in Stop state ({btn_tooltip or 'Stop'}) at "
                f"{baseline.get('href', GEMINI_APP_URL)} — wait or run with --collect-only."
            )
        if btn_status == "disabled" and is_failed_upload_tooltip(btn_tooltip):
            raise CDPError(
                f"Gemini send button is disabled ({btn_tooltip}) at {baseline.get('href', GEMINI_APP_URL)}."
            )
        if btn_status == "missing" and not retriggered_input and (time.monotonic() - send_start) >= 1.5:
            retriggered_input = True
            _dispatch_composer_input_event(cdp, selectors)
        if time.monotonic() >= send_deadline:
            break
        time.sleep(0.25)

    if not clicked:
        if btn_status == "disabled":
            detail = f" ({btn_tooltip})" if btn_tooltip else ""
            raise CDPError(
                f"Gemini send button remained disabled{detail} at {baseline.get('href', GEMINI_APP_URL)}."
            )
        cdp.call(
            "Input.dispatchKeyEvent",
            {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13},
        )
        cdp.call(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13},
        )

    injected_len = len(prompt_text.strip())
    verify_start = time.monotonic()
    verify_deadline = verify_start + verify_wait
    retried_click = False
    last_state: Dict[str, Any] = baseline
    while True:
        cur = inspect_page_state(cdp, selectors)
        last_state = cur
        latest_resp = str(cur.get("lastResponse") or "").strip()
        latest_uq = str(cur.get("lastUserQuery") or "").strip()
        composer_cleared = (
            "composerLength" in cur
            and injected_len >= 10
            and int(cur.get("composerLength", injected_len)) <= max(5, injected_len // 4)
        )
        composer_still_full = (
            "composerLength" in cur
            and injected_len >= 20
            and int(cur.get("composerLength", 0)) >= injected_len // 2
        )
        generating_confirmed = bool(cur.get("hasStopButton")) or (
            bool(cur.get("isGenerating")) and not composer_still_full
        )
        confirmed = (
            int(cur.get("responseCount", 0)) > base_resp_count
            or (bool(latest_resp) and latest_resp != base_last_resp)
            or generating_confirmed
            or int(cur.get("userQueryCount", 0)) > base_uq_count
            or (bool(latest_uq) and latest_uq != base_last_uq)
            or composer_cleared
        )
        if confirmed:
            return

        cur_btn_state = str(cur.get("sendButtonState") or "")
        cur_tip = str(cur.get("sendButtonTooltip") or "")
        if cur_btn_state == "disabled" and is_failed_upload_tooltip(cur_tip):
            break

        if (
            not retried_click
            and (time.monotonic() - verify_start) >= min(2.0, verify_wait * 0.4)
            and cur_btn_state == "ready"
        ):
            retried_click = True
            with contextlib.suppress(CDPError):
                cdp.call("Page.bringToFront")
            _dispatch_composer_input_event(cdp, selectors)
            if not _cdp_mouse_click_send_button(cdp, selectors):
                with contextlib.suppress(CDPError):
                    cdp.eval_js(click_send_js)

        if time.monotonic() >= verify_deadline:
            break
        time.sleep(0.25)

    cur_href = str(last_state.get("href") or baseline.get("href") or GEMINI_APP_URL)
    cur_tip = str(last_state.get("sendButtonTooltip") or "")
    cur_err = str(last_state.get("errorBanner") or "")
    tip_detail = f", tooltip={cur_tip!r}" if cur_tip else ""
    err_detail = f", banner={cur_err!r}" if cur_err else ""
    raise CDPError(
        f"Prompt submission could not be verified at {cur_href} "
        f"(composer_chars={last_state.get('composerLength', '?')}, "
        f"send_button={last_state.get('sendButtonState', '?')}{tip_detail}{err_detail}). "
        "Check Reviewer Chrome tab."
    )


def _is_transient_ws_error(exc: CDPError) -> bool:
    """Return True for recoverable CDP WebSocket disconnect/timeout errors."""
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in (
            "websocket connection closed",
            "websocket closed by browser",
            "websocket read failed",
            "websocket send failed",
            "eof during websocket",
            "timed out waiting for browser response",
        )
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
    reconnect_fn: Optional[Callable[[], Optional[CDPSession]]] = None,
) -> Tuple[str, str, Optional[str], Optional[str]]:
    """Poll Gemini Web until generation completes or approval/error banner triggers."""
    stable_needed = 5 if mode == "task" else 2

    stable_ticks = 0
    last_candidate = ""
    current_href = GEMINI_APP_URL
    last_state: Dict[str, Any] = {}
    deadline = time.monotonic() + timeout_sec
    active_cdp = cdp
    owned_cdp: Optional[CDPSession] = None
    reconnect_attempts = 0
    max_reconnects = 3

    time.sleep(min(1.5, poll_interval * 2, max(0.0, timeout_sec * 0.25)))

    try:
        while True:
            try:
                state = inspect_page_state(active_cdp, selectors)
                reconnect_attempts = 0
            except CDPError as exc:
                if (
                    reconnect_fn is not None
                    and _is_transient_ws_error(exc)
                    and reconnect_attempts < max_reconnects
                    and time.monotonic() < deadline
                ):
                    reconnect_attempts += 1
                    remaining = max(0.0, deadline - time.monotonic())
                    time.sleep(min(float(reconnect_attempts), remaining * 0.25))
                    reconnected = reconnect_fn()
                    if reconnected is not None:
                        if owned_cdp is not None:
                            owned_cdp.close()
                        owned_cdp = reconnected
                        active_cdp = reconnected
                        with contextlib.suppress(CDPError):
                            active_cdp.call("Page.enable")
                        active_cdp.set_focus_emulation(True)
                        continue
                raise

            last_state = state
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
            send_tip = str(state.get("sendButtonTooltip") or "")

            has_new_output = bool(latest) and (count > baseline_count or latest != baseline_last_text.strip())

            if not is_generating and not has_new_output and is_failed_upload_tooltip(send_tip):
                raise CDPError(
                    f"Gemini upload failed before generation started ({send_tip}) at {current_href}."
                )

            if err_banner and not is_generating and not has_new_output:
                return latest, current_href, None, str(err_banner)

            stuck_stop_complete = has_new_output and is_stuck_stop_state(state)
            effective_complete = (has_new_output and not is_generating) or stuck_stop_complete
            required_ticks = max(stable_needed, 5) if stuck_stop_complete else stable_needed

            if effective_complete:
                if latest == last_candidate:
                    stable_ticks += 1
                    if stable_ticks >= required_ticks:
                        return latest, current_href, None, (str(err_banner) if err_banner else None)
                else:
                    last_candidate = latest
                    stable_ticks = 1
            else:
                if latest:
                    last_candidate = latest
                stable_ticks = 0

            if time.monotonic() >= deadline:
                break
            time.sleep(poll_interval)
    finally:
        if owned_cdp is not None:
            owned_cdp.close()

    still_gen = bool(last_state.get("isGenerating"))
    has_partial = bool(last_candidate)
    extra = (
        f"is_generating={still_gen}, has_partial_output={has_partial}, "
        f"composer_chars={last_state.get('composerLength', '?')}, "
        f"send_button={last_state.get('sendButtonState', '?')}"
    )
    collect_hint = " Gemini is still generating — re-run with --collect-only." if still_gen else ""
    raise CDPError(
        f"Timed out after {int(timeout_sec)}s waiting for Gemini {mode} response at {current_href} "
        f"({extra}).{collect_hint}"
    )
