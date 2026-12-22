"""Generic application-form filler shared by every platform.

One JS pass inside the form tags every input/select/textarea/radio-group/
checkbox with a `data-aa-id` and works out its question text (label[for],
aria-labelledby, wrapping label, fieldset legend, or the surrounding text for
radio groups). Python then asks app.answers for each one and fills it.

Fields that already have a value (e.g. LinkedIn pre-fills email/phone) are
left alone. Required fields we can't answer are returned in `unanswered`; the
caller must NOT submit in that case.
"""
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Optional

from app import answers

logger = logging.getLogger("forms")

_SCAN_JS = r"""
([root, prefix]) => {
  root = root || document;
  const doc = root.ownerDocument || document;
  const txt = e => e ? (e.innerText || e.textContent || '').replace(/\s+/g, ' ').trim() : '';
  const vis = e => { if (!e) return false; const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
                     return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const byIds = ids => (ids || '').split(/\s+/).map(id => txt(doc.getElementById(id))).join(' ').trim();
  const labelOf = el => {
    let t = byIds(el.getAttribute('aria-labelledby')); if (t) return t;
    if (el.id) { const l = doc.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l && txt(l)) return txt(l); }
    const wrap = el.closest('label'); if (wrap && txt(wrap)) return txt(wrap);
    if (el.type === 'radio' || el.type === 'checkbox') {      // <div role=radio><input><p>Yes</p></div>
      const r = el.closest('[role="radio"],[role="checkbox"]'); if (r && txt(r)) return txt(r);
    }
    if (el.getAttribute('aria-label')) return el.getAttribute('aria-label').trim();
    let p = el.parentElement;
    for (let i = 0; i < 4 && p && p !== root; i++, p = p.parentElement) {
      const lab = [...p.querySelectorAll('label, legend, [class*="label"], [class*="question"], [class*="Label"]')]
        .find(l => !l.contains(el) && txt(l));
      if (lab) return txt(lab);
    }
    return (el.placeholder || el.name || '').trim();
  };
  const groupQuestion = (inputs) => {
    const fs = inputs[0].closest('fieldset');
    if (fs) { const lg = fs.querySelector('legend'); if (lg && txt(lg)) return txt(lg); }
    const rg = inputs[0].closest('[role="radiogroup"],[role="group"]');
    if (rg) { const t = rg.getAttribute('aria-label') || byIds(rg.getAttribute('aria-labelledby')); if (t) return t.trim(); }
    // LinkedIn 2026: each <div role=radio> carries the question as its aria-label
    const r0 = inputs[0].closest('[role="radio"]');
    if (r0 && r0.getAttribute('aria-label') && r0.getAttribute('aria-label').trim() !== txt(r0))
      return r0.getAttribute('aria-label').trim();
    // ...or the question is the text right before the fieldset / radiogroup
    const box = fs || rg;
    if (box && box.previousElementSibling && txt(box.previousElementSibling)) return txt(box.previousElementSibling);
    let c = inputs[0].parentElement;
    while (c && c !== root && !inputs.every(i => c.contains(i))) c = c.parentElement;
    const optText = inputs.map(i => labelOf(i)).filter(Boolean);
    for (let depth = 0; c && depth < 4; depth++, c = c.parentElement) {
      let t = txt(c);
      for (const o of optText) t = t.split(o).join(' ');
      t = t.replace(/\s+/g, ' ').trim();
      if (t.length > 2) return t.slice(0, 400);
      if (c === root) break;
    }
    return '';
  };
  const out = []; let n = 0;
  const tag = el => { const id = `${prefix}${n++}`; el.setAttribute('data-aa-id', id); return id; };
  const isReq = (el, label) => el.required || el.getAttribute('aria-required') === 'true' || /\*\s*$/.test(label || '');

  for (const el of root.querySelectorAll('input, textarea, select')) {
    const type = (el.type || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'search', 'radio', 'checkbox'].includes(type)) continue;
    if (type === 'file') { out.push({id: tag(el), kind: 'file', label: labelOf(el), accept: el.accept || ''}); continue; }
    if (!vis(el) || el.disabled || el.readOnly) continue;
    const label = labelOf(el);
    if (el.tagName === 'SELECT') {
      const opts = [...el.options].map(o => o.textContent.trim());
      const sel = el.selectedIndex >= 0 ? el.options[el.selectedIndex].textContent.trim() : '';
      out.push({id: tag(el), kind: 'select', label, options: opts, value: sel, required: isReq(el, label)});
    } else {
      out.push({id: tag(el), kind: el.tagName === 'TEXTAREA' ? 'textarea' : 'text', inputType: type, label,
                value: el.value || '', required: isReq(el, label),
                combobox: el.getAttribute('role') === 'combobox' || !!el.getAttribute('aria-autocomplete')});
    }
  }
  const groups = {};
  for (const el of root.querySelectorAll('input[type=radio], input[type=checkbox]')) {
    const key = el.type + ':' + (el.name || el.id || Math.random());
    (groups[key] = groups[key] || []).push(el);
  }
  for (const [key, inputs] of Object.entries(groups)) {
    const container = inputs[0].closest('label') || inputs[0].parentElement;
    if (!inputs.some(i => vis(i) || vis(i.closest('label')) || vis(container))) continue;
    const isRadio = key.startsWith('radio');
    const options = inputs.map(i => ({id: tag(i), label: labelOf(i) || i.value, checked: i.checked}));
    const q = (isRadio || inputs.length > 1) ? groupQuestion(inputs) : (options[0].label || '');
    out.push({kind: isRadio ? 'radio' : 'checkbox', label: q, options, required: inputs.some(i => i.required)
              || /\*\s*$/.test(q)});
  }
  return out;
}
"""


@dataclass
class FillResult:
    answered: list = field(default_factory=list)    # [{"question", "answer", "source"}]
    unanswered: list = field(default_factory=list)  # question texts
    files_set: int = 0


def _clean(label: str) -> str:
    return re.sub(r"\s+", " ", (label or "").replace("*", "")).strip()


def scan(page, scope=None) -> list:
    root = scope.element_handle() if scope is not None else None
    prefix = f"aa{int(time.time() * 1000) % 100000}_"
    return page.evaluate(_SCAN_JS, [root, prefix])


def fill(page, scope=None, resume_path: Optional[str] = None, use_llm: bool = True) -> FillResult:
    """Fill every visible, empty field inside `scope` (a Locator, or the whole page)."""
    res = FillResult()
    for f in scan(page, scope):
        q = _clean(f.get("label", ""))
        kind = f["kind"]
        try:
            if kind == "file":
                if resume_path and (re.search(r"resume|cv|upload", q, re.I) or not q):
                    page.locator(f'[data-aa-id="{f["id"]}"]').set_input_files(resume_path)
                    res.files_set += 1
                continue

            if kind in ("text", "textarea"):
                if f.get("value", "").strip():
                    continue
                want = "number" if f.get("inputType") in ("number", "tel") and not re.search(r"phone|mobile", q, re.I) else "text"
                ans = answers.answer(q, kind=want, use_llm=use_llm)
                if not ans:
                    if f.get("required") or not q:
                        res.unanswered.append(q or f"(unlabelled {kind})")
                    continue
                loc = page.locator(f'[data-aa-id="{f["id"]}"]')
                loc.fill(ans.value)
                if f.get("combobox"):
                    time.sleep(1.5)
                    opt = page.locator('[role="listbox"] [role="option"]:visible').first
                    if opt.count():
                        opt.click()
                res.answered.append({"question": q, "answer": ans.value, "source": ans.source})

            elif kind == "select":
                cur = (f.get("value") or "").strip()
                if cur and not re.match(r"^(select|choose|--|please)", cur, re.I):
                    continue
                ans = answers.answer(q, kind="choice", options=f["options"], use_llm=use_llm)
                if not ans:
                    if f.get("required", True):
                        res.unanswered.append(q)
                    continue
                page.locator(f'[data-aa-id="{f["id"]}"]').select_option(label=ans.value)
                res.answered.append({"question": q, "answer": ans.value, "source": ans.source})

            elif kind in ("radio", "checkbox"):
                opts = f["options"]
                if kind == "radio" and any(o["checked"] for o in opts):
                    continue
                if kind == "checkbox" and len(opts) == 1:
                    # single checkbox: consent / yes-no style
                    if opts[0]["checked"]:
                        continue
                    ans = answers.answer(q, kind="choice", options=["Yes", "No"], use_llm=False)
                    if ans and ans.value == "Yes":
                        _check(page, opts[0]["id"])
                        res.answered.append({"question": q, "answer": "checked", "source": ans.source})
                    elif f.get("required"):
                        res.unanswered.append(q)
                    continue
                if kind == "checkbox":
                    # multi-select checkbox group: only fine if not required
                    if f.get("required") and not any(o["checked"] for o in opts):
                        res.unanswered.append(q)
                    continue
                labels = [o["label"] for o in opts]
                ans = answers.answer(q, kind="choice", options=labels, use_llm=use_llm)
                if not ans:
                    res.unanswered.append(q or f"(radio: {' / '.join(labels)})")
                    continue
                target = next(o for o in opts if o["label"] == ans.value)
                _check(page, target["id"])
                res.answered.append({"question": q, "answer": ans.value, "source": ans.source})
        except Exception as e:
            logger.warning("could not fill %r (%s): %s", q, kind, e)
            res.unanswered.append(q or kind)
    return res


def _check(page, aa_id: str) -> None:
    el = page.locator(f'[data-aa-id="{aa_id}"]')
    try:
        el.check(force=True, timeout=3000)
        return
    except Exception:
        pass
    el_id = el.get_attribute("id")
    if el_id:
        page.locator(f'label[for="{el_id}"]').first.click()
    else:
        el.locator("xpath=ancestor::label[1]").click()


def visible_errors(page, scope=None) -> list:
    """Validation messages currently shown in the form."""
    root = scope if scope is not None else page
    msgs = []
    for sel in ['[role="alert"]', ".artdeco-inline-feedback--error", '[class*="error"]:not(input)', '[class*="Error"]']:
        loc = root.locator(sel)
        for i in range(min(loc.count(), 10)):
            el = loc.nth(i)
            try:
                if el.is_visible():
                    t = el.inner_text().strip()
                    if t and len(t) < 200 and t not in msgs:
                        msgs.append(t)
            except Exception:
                pass
    return msgs
