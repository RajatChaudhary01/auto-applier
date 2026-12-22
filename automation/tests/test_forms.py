"""Form filler against a local HTML fixture shaped like real Easy Apply / Indeed forms.
Needs Playwright's bundled Chromium (no network)."""
import pytest
from playwright.sync_api import sync_playwright

from app import forms
from app.config import CANDIDATE

FORM = """
<form id="f">
  <div><label for="ph">Mobile phone number*</label><input id="ph" type="tel" required></div>
  <div><label for="em">Email address</label><input id="em" type="text" value="already@filled.com"></div>
  <div class="fb-dash-form-element">
    <label for="k8s">How many years of work experience do you have with Kubernetes?</label>
    <input id="k8s" type="text" required></div>
  <fieldset><legend>Are you legally authorized to work in India?</legend>
    <input type="radio" id="a1" name="auth" value="Yes"><label for="a1">Yes</label>
    <input type="radio" id="a2" name="auth" value="No"><label for="a2">No</label></fieldset>
  <div class="q"><span>Will you require visa sponsorship?</span>
    <label><input type="radio" name="spons" value="yes"> Yes</label>
    <label><input type="radio" name="spons" value="no"> No</label></div>
  <div><label for="yrs">Total experience</label>
    <select id="yrs" required><option>Select an option</option><option>0-1 years</option>
      <option>1-3 years</option><option>3-5 years</option></select></div>
  <label><input type="checkbox" id="tc" required> I agree to the terms and conditions</label>
  <div><label for="dob">Date of birth*</label><input id="dob" type="text" required></div>
  <div><label for="cv">Upload resume</label><input id="cv" type="file"></div>
</form>"""


@pytest.fixture(scope="module")
def page():
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        pg = b.new_page()
        yield pg
        b.close()


def test_fill(page, tmp_path):
    page.set_content(FORM)
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4 test")
    res = forms.fill(page, page.locator("#f"), resume_path=str(cv), use_llm=False)
    v = lambda sel: page.eval_on_selector(sel, "e => e.value")
    assert v("#ph") == CANDIDATE["phone_national"]
    assert v("#em") == "already@filled.com"            # pre-filled fields untouched
    assert v("#k8s") == "2"
    assert page.is_checked("#a1")
    assert page.is_checked('input[name="spons"][value="no"]')
    assert page.eval_on_selector("#yrs", "e => e.options[e.selectedIndex].text") == "1-3 years"
    assert page.is_checked("#tc")
    assert res.files_set == 1
    assert res.unanswered == ["Date of birth"], res.unanswered   # never guessed


# LinkedIn Easy Apply, 2026 markup: no <legend>; the question is a <p> before the fieldset and
# the aria-label of each <div role=radio>; option text is a <p> next to an empty <label>.
LI_2026 = """
<div id="li"><div>
  <p>Do you have experience with Azure DevOps?*</p>
  <fieldset role="radiogroup"><div>
    <div role="radio" aria-label="Do you have experience with Azure DevOps?" aria-checked="false">
      <div><input id="r1" type="radio" name="radio-group-x"><label for="r1"></label></div><div><p>Yes</p></div></div>
    <div role="radio" aria-label="Do you have experience with Azure DevOps?" aria-checked="false">
      <div><input id="r2" type="radio" name="radio-group-x"><label for="r2"></label></div><div><p>No</p></div></div>
  </div></fieldset>
</div></div>"""


def test_linkedin_2026_radio(page):
    page.set_content(LI_2026)
    fields = page.evaluate(forms._SCAN_JS, [page.locator("#li").element_handle(), "t"])
    radio = next(f for f in fields if f["kind"] == "radio")
    assert radio["label"] == "Do you have experience with Azure DevOps?"
    assert [o["label"] for o in radio["options"]] == ["Yes", "No"]
    res = forms.fill(page, page.locator("#li"), resume_path=None, use_llm=False)
    assert page.is_checked("#r1"), res.unanswered
