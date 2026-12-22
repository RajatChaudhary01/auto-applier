"""Platform.run_steps() against a local two-step modal (no network)."""
import pytest
from playwright.sync_api import sync_playwright

from app.models import READY, MANUAL, APPLIED
from app.platforms.base import Platform

MODAL = """
<div role="dialog" id="m">
  <div id="s1"><label for="ph">Mobile phone number</label><input id="ph" required>
    <button type="button" aria-label="Continue to next step"
      onclick="document.getElementById('s1').remove(); document.getElementById('s2').style.display='block'">Next</button></div>
  <div id="s2" style="display:none">
    <fieldset><legend>Are you legally authorized to work in India?</legend>
      <input type="radio" id="y" name="a"><label for="y">Yes</label>
      <input type="radio" id="n" name="a"><label for="n">No</label></fieldset>
    %EXTRA%
    <button type="button" aria-label="Submit application"
      onclick="document.body.innerHTML='<h2>Your application was sent</h2>'">Submit</button></div>
</div>"""


class Fake(Platform):
    name = "fake"


@pytest.fixture()
def plat():
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        ctx = b.new_context()
        yield Fake(ctx, ctx.new_page())
        b.close()


def run(plat, extra="", submit=False):
    plat.page.set_content(MODAL.replace("%EXTRA%", extra))
    return plat.run_steps(lambda: plat.page.locator('[role="dialog"]').first, None, submit,
                          next_pattern=r"continue to next step", submit_pattern=r"submit application",
                          success_fn=lambda: plat.text_visible(r"application was sent"))


def test_dry_run_stops_before_submit(plat):
    r = run(plat)
    assert r.status == READY, r
    assert plat.text_visible("Are you legally authorized")     # still on the form, nothing sent
    assert [q["question"] for q in r.questions] == ["Mobile phone number", "Are you legally authorized to work in India?"]


def test_unknown_required_question_blocks(plat):
    r = run(plat, extra='<label for="d">Date of birth*</label><input id="d" required>', submit=True)
    assert r.status == MANUAL and "Date of birth" in r.unanswered


def test_live_submit(plat):
    r = run(plat, submit=True)
    assert r.status == APPLIED, r
