from __future__ import annotations

import re

from playwright.sync_api import Page, expect

from tests.browser.conftest import WebSession
from tests.support.scenarios import make_contract, make_snapshot
from tests.support.web import planning_payload, seed_snapshot


def test_two_tabs_cannot_apply_a_proposal_the_older_tab_never_reviewed(
    page: Page, web_session: WebSession
) -> None:
    app, clock = web_session.app, web_session.clock
    app.scan({"regions": [10]})
    app.solve(planning_payload())
    page.goto(web_session.url)
    expect(page.get_by_role("button", name="Start trip")).to_be_enabled()
    second = page.context.new_page()
    try:
        seed_snapshot(
            app,
            make_snapshot(
                clock.value,
                make_contract(clock.value, 1, 101, 102),
                make_contract(clock.value, 2, 101, 102),
            ),
        )
        second.goto(web_session.url)
        second.get_by_label(re.compile("^Start system")).fill("Alpha")
        second.get_by_role("option", name=re.compile("Alpha")).first.click()
        second.get_by_role("button", name=re.compile("Find route"), exact=False).click()
        expect(second.get_by_role("button", name="Start trip")).to_be_enabled(timeout=15000)
        page.locator("#locked-confirm").check()
        page.get_by_role("button", name="Start trip").click()
        expect(page.locator("#notice")).to_contain_text("workspace changed")
        assert app.trip is None
        page.reload()
        page.locator("#locked-confirm").check()
        page.get_by_role("button", name="Start trip").click()
        expect(page.locator("#exec-active")).to_have_text("2")
    finally:
        second.close()


def test_rolling_replan_requires_apply_before_using_the_refreshed_policy(
    page: Page, web_session: WebSession
) -> None:
    from tests.support.rolling_policy import prepare_rolling_policy_refresh

    app = web_session.app
    prepare_rolling_policy_refresh(app, web_session.clock.value)
    page.goto(web_session.url)
    expect(page.locator("#replan-button")).to_be_enabled()
    page.locator("#replan-button").click()
    apply = page.get_by_role("button", name="Apply new route")
    expect(apply).to_be_visible(timeout=15000)
    expect(apply).to_be_enabled()
    expect(page.locator('#route-body button[data-action="pickup"]')).to_be_disabled()
    assert app.trip is not None and 2 in app.trip.security.threat_avoided_system_ids
    apply.click()
    pickup = page.locator('#route-body button[data-action="pickup"]')
    expect(pickup).to_be_enabled()
    assert app.trip is not None
    pickup.click()
    expect(page.locator("#exec-active")).to_have_text("1")
    assert app.trip is not None
    assert not app.trip.security.threat_avoided_system_ids
    assert app.trip.active_shipments[0].picked


def test_new_solve_requires_its_own_locked_acceptance(page: Page, web_session: WebSession) -> None:
    app = web_session.app
    app.scan({"regions": [10]})
    app.solve(planning_payload())
    page.goto(web_session.url)
    confirm = page.locator("#locked-confirm")
    confirm.check()
    page.locator("#solve-button").click()
    expect(confirm).not_to_be_checked(timeout=15000)
    page.locator("#start-execution").click()
    expect(page.locator("#notice")).to_contain_text("Acceptance confirmation required")
    assert app.trip is None


def test_recording_a_delivery_clears_unapproved_pickups(
    page: Page, web_session: WebSession
) -> None:
    from eve_courier_optimizer.web.operations import ProposedPlan
    from tests.support.web import proposal_input

    app, now = web_session.app, web_session.clock.value
    seed_snapshot(app, make_snapshot(now, make_contract(now, 1, 101, 102)))
    app.solve({**planning_payload(), "collateral_mode": "rolling"})
    app.start_execution(proposal_input(app))
    app.record_action({"action": "pickup", "contract_id": 1})
    assert app.trip is not None
    latest = make_snapshot(now, make_contract(now, 2, 102, 103))
    plan = app.planner.replan(latest, app.trip, at=now)
    app.publish(ProposedPlan(latest, plan), expected_revision=app.revision)
    page.goto(web_session.url)
    new_pickup = page.get_by_role("button", name="Record pickup #2", exact=True)
    expect(new_pickup).to_be_disabled()
    page.get_by_role("button", name="Record delivery #1", exact=True).click()
    expect(page.locator("#exec-active")).to_have_text("0")
    expect(new_pickup).to_have_count(0)
    page.reload()
    expect(page.locator("#replan-button")).to_be_enabled()
    expect(new_pickup).to_have_count(0)


def test_decimal_comma_preview_uses_the_selected_unit(page: Page, web_session: WebSession) -> None:
    page.goto(web_session.url)
    page.locator("#collateral-unit").select_option("b")
    page.locator("#collateral-isk").fill("1,5")
    expect(page.locator("#collateral-preview")).to_be_visible()
    expect(page.locator("#collateral-preview")).to_have_text("Using 1,500,000,000 ISK")
