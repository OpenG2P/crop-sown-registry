#!/usr/bin/env python3
"""End-to-end smoke test of a running Crop Sown Registry through its partner API.

Records one crop season (plan → prepare → sow → observe → infestation) as a
partner, checks that the harvest is refused while the sowing awaits a
supervisor's verification, checks idempotency and a blocked out-of-order
activity, corrects one of its own activities, then reads the activities back
with DCI search.

    python3 scripts/e2e_smoke.py --partner-url http://localhost:18006 [--db-url postgresql://...]
        [--staff-url http://localhost:18005 --staff-token <access token>]

A harvest needs a verified sowing, and only staff verify. With --staff-url and
--staff-token (a staff user allowed to verify activities) the sowing is verified
through the staff API and the harvest is recorded too; without them the season
stops at growing.

With --db-url it also checks, in the registry database, the crop-season
projection and that the Celery outbox worker processed the events.

The partner API must accept unsigned requests (hybrid run) or you pass
--signature for a pre-signed body; the Helm install enforces signatures.
Only the standard library is used (plus psycopg if --db-url is given).
"""

import argparse
import json
import sys
import time
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

REG = "CropSown"
# The plot's woreda (Sheno town, North Shewa (OR), Oromia) in the ETH pack Master Data holds.
WOREDA = "ET040611"


def dci_search(signature, now, record_type: str, farmer_id: str) -> dict:
    """A DCI search on the CropSown register by farmer ID. The record type picks activities
    (spdci-extensions-agri:CropActivity) or the farmer's aggregates (…:ActivityAggregate)."""
    return {
        "signature": signature or "",
        "header": {"version": "1.0.0", "message_id": str(uuid.uuid4()), "message_ts": now.isoformat(),
                   "action": "search", "sender_id": "csr-smoke-test", "receiver_id": "crop-sown-registry",
                   "total_count": 1},
        "message": {"transaction_id": str(uuid.uuid4()), "search_request": [{
            "reference_id": "1", "timestamp": now.isoformat(),
            "search_criteria": {"reg_type": REG, "reg_record_type": record_type,
                                "query_type": "idtype-value",
                                "query": {"type": "idtype-value", "value": {"id_type": "farmer_id",
                                                                            "id_value": farmer_id}},
                                "pagination": {"page_size": 20, "page_number": 1}},
        }]},
    }


def post(url: str, body: dict) -> dict:
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def staff_post(url: str, token: str, payload: dict) -> dict:
    """A staff API call: the platform's request envelope, with the staff user's bearer token."""
    body = {
        "request_header": {"sender_app_mnemonic": "csr-smoke-test", "sender_app_url": "csr-smoke-test",
                           "request_id": str(uuid.uuid4()),
                           "request_timestamp": datetime.now(timezone.utc).isoformat()},
        "request_body": {"request_payload": payload},
    }
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def envelope(activities: list[dict], signature: str | None = None) -> dict:
    return {
        "signature": signature,
        "header": {"sender_id": "csr-smoke-test", "message_id": str(uuid.uuid4()),
                   "message_ts": datetime.now(timezone.utc).isoformat()},
        "message": {"activities": activities, "atomic": False},
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--partner-url", required=True)
    parser.add_argument("--db-url")
    parser.add_argument("--signature")
    parser.add_argument("--staff-url", help="staff API, to verify the sowing so the harvest can be recorded")
    parser.add_argument("--staff-token", help="access token of a staff user allowed to verify activities")
    args = parser.parse_args()
    verify = bool(args.staff_url and args.staff_token)
    base = args.partner_url.rstrip("/")
    run = uuid.uuid4().hex[:8].upper()
    plot = f"LND-SMOKE-{run}"
    now = datetime.now(timezone.utc).replace(microsecond=0)

    def activity(kind: str, days_ago: int, **payload) -> dict:
        return {
            "register_mnemonic": REG,
            "activity_type": kind,
            "occurred_at": (now - timedelta(days=days_ago)).isoformat(),
            "idempotency_key": f"smoke:{run}:{kind}",
            "payload": {"farmer_id": f"FR-SMOKE-{run}", "plot_id": plot, "crop_year": 2019,
                        "season": "SEASON_MEHER", "crop": "CROP_TEFF",
                        "geo_lowest_level_value_id": WOREDA, **payload},
        }

    # Codes are Master Data's (ETH pack, agriculture domain).
    season = [
        activity("PLANNED", 110, area_ha=1.0, variety="VAR_TEFF_QUNCHO", cropping_system="CSYS_PURE"),
        activity("LAND_PREPARED", 105, preparation_method="LPM_OXEN", soil_fertility="SF_MEDIUM"),
        activity("SOWN", 100, area_ha=0.9, seed_type="SEED_IMPROVED", seed_source="SEEDSRC_COOPERATIVE",
                 sowing_method="SOW_ROW", fertilizers=[{"fertilizer_type": "FERT_NPS", "quantity_kg": 100}]),
        activity("GROWTH_OBSERVED", 55, growth_stage="GS_VEGETATIVE", crop_condition="CC_GOOD", area_ha=0.9),
        activity("INFESTATION_REPORTED", 45, infestation_type="INFT_PEST", agent="AGENT_FALL_ARMYWORM",
                 severity="SEV_MEDIUM", area_ha=0.2, action_taken="CTRL_CHEMICAL"),
    ]
    harvest_activity = activity("HARVESTED", 2, area_ha=0.9, quantity_qt=15.3, stored_qt=8, sold_qt=5, consumed_qt=2)
    expected = len(season) + (1 if verify else 0)  # current activities at the end
    failures = []

    def check(condition: bool, message: str):
        print(("  ok   " if condition else "  FAIL ") + message)
        if not condition:
            failures.append(message)

    print(f"Recording a crop season for plot {plot}")
    result = post(f"{base}/partner/activity/append_activities", envelope(season, args.signature))
    outcomes = [r["outcome"] for r in result.get("results", [])]
    check(result.get("status") == "SUCCESS" and outcomes == ["CREATED"] * 5, f"five activities created ({outcomes})")
    sowing = result["results"][2].get("activity") or {}
    check(sowing.get("verification_status") == "SUBMITTED", "sowing awaits verification")

    # A harvest needs a sowing a supervisor has verified.
    refused = post(f"{base}/partner/activity/append_activities", envelope([harvest_activity], args.signature))
    check(refused["results"][0]["outcome"] == "FAILED" and refused["results"][0]["error_code"] == "ACT-ERR-009",
          "harvest refused while the sowing awaits verification")
    if verify:
        verified = staff_post(f"{args.staff_url.rstrip('/')}/activity/verify_activity", args.staff_token,
                              {"register_mnemonic": REG, "activity_id": sowing.get("activity_id"),
                               "reason": "Smoke test: sowing checked"})
        check((verified.get("response_body") or {}).get("response_payload", {}).get("verification_status")
              == "VERIFIED", "sowing verified through the staff API")
        # The refused harvest was not recorded, so its idempotency key is free.
        harvested = post(f"{base}/partner/activity/append_activities", envelope([harvest_activity], args.signature))
        check(harvested["results"][0]["outcome"] == "CREATED", "harvest recorded on the verified sowing")
        harvest = harvested["results"][0].get("activity") or {}
        check(harvest.get("payload", {}).get("yield_qt_per_ha") == 17.0, "yield derived on the harvest (17 qt/ha)")
    else:
        print("  skip harvest: pass --staff-url and --staff-token to verify the sowing and record it")

    again = post(f"{base}/partner/activity/append_activities", envelope(season[:1], args.signature))
    check(again["results"][0]["outcome"] == "DUPLICATE", "re-sent activity is a duplicate (idempotency)")

    blocked = activity("HARVESTED", 1, area_ha=1, quantity_qt=1)
    blocked["payload"]["plot_id"] = f"{plot}-NEW"
    blocked["idempotency_key"] = f"smoke:{run}:blocked"
    out = post(f"{base}/partner/activity/append_activities", envelope([blocked], args.signature))
    check(out["results"][0]["outcome"] == "FAILED" and out["results"][0]["error_code"] == "ACT-ERR-009",
          "harvest before sowing is blocked")

    # A partner corrects its own record: the observation is superseded, not edited.
    observed = result["results"][3].get("activity") or {}
    correction = {
        "signature": args.signature,
        "header": {"sender_id": "csr-smoke-test", "message_id": str(uuid.uuid4()),
                   "message_ts": datetime.now(timezone.utc).isoformat()},
        "message": {"corrections": [{
            "register_mnemonic": REG, "activity_id": observed.get("activity_id"), "action": "SUPERSEDE",
            "reason": "Smoke test: condition re-assessed", "payload": {"crop_condition": "CC_FAIR"},
            "idempotency_key": f"smoke:{run}:corrected",
        }]},
    }
    corrected = post(f"{base}/partner/activity/correct_activities", correction)
    fixed = (corrected.get("results") or [{}])[0]
    check(fixed.get("outcome") == "SUPERSEDED"
          and (fixed.get("activity") or {}).get("payload", {}).get("crop_condition") == "CC_FAIR",
          f"partner correction supersedes its own activity ({fixed.get('outcome')} {fixed.get('error_code') or ''})")

    search = post(f"{base}/dci/registry/sync/search", dci_search(
        args.signature, now, "spdci-extensions-agri:CropActivity", f"FR-SMOKE-{run}"))
    items = (search.get("message") or {}).get("search_response") or []
    records = ((items[0].get("data") or {}).get("reg_records") or []) if items else []
    check(len(records) == expected, f"DCI search returns the season's {expected} current activities ({len(records)})")
    if records:
        check(records[0].get("crop_season", {}).get("plot_id") == plot, "DCI record renders the crop season")
        levels = (records[0].get("location") or {}).get("levels") or {}
        check((levels.get("woreda") or {}).get("code") == WOREDA and bool(levels.get("region")),
              f"DCI record carries the location by level ({levels.get('region')})")

    # The farmer's season summary is computed asynchronously by the outbox worker.
    summary = []
    for _ in range(12):
        found = post(f"{base}/dci/registry/sync/search", dci_search(
            args.signature, now, "spdci-extensions-agri:ActivityAggregate", f"FR-SMOKE-{run}"))
        items = (found.get("message") or {}).get("search_response") or []
        summary = ((items[0].get("data") or {}).get("reg_records") or []) if items else []
        if summary:
            break
        time.sleep(5)
    check(len(summary) == 1
          and summary[0].get("crop_season", {}).get("aggregate_type") == "FARMER_SEASON_SUMMARY",
          "DCI returns the farmer's season summary (aggregate)")
    if summary and verify:
        check(summary[0].get("measures", {}).get("quantity_harvested_qt") == 15.3,
              "season summary totals the harvest (15.3 qt)")
    elif summary:
        check(summary[0].get("measures", {}).get("area_sown_ha") == 0.9, "season summary totals the area sown (0.9 ha)")

    # The crop season's current state — what a subsidy or loan decision reads.
    found = post(f"{base}/dci/registry/sync/search", dci_search(
        args.signature, now, "spdci-extensions-agri:CropSeason", f"FR-SMOKE-{run}"))
    items = (found.get("message") or {}).get("search_response") or []
    seasons = ((items[0].get("data") or {}).get("reg_records") or []) if items else []
    stage = "HARVESTED" if verify else "GROWING"
    check(len(seasons) == 1 and seasons[0].get("crop_season", {}).get("stage") == stage,
          f"DCI returns the crop season's current state, {stage} ({len(seasons)} season(s))")
    if seasons:
        measures = seasons[0].get("measures", {})
        check(measures.get("area_sown_ha") == 0.9 and (not verify or measures.get("yield_qt_per_ha") == 17.0),
              "crop season state carries area sown" + (" and yield" if verify else ""))

    if args.db_url:
        import psycopg

        with psycopg.connect(args.db_url) as conn:
            row = conn.execute(
                "select stage, activity_count, yield_qt_per_ha, infestation_count from "
                "g2p_activity_projection_crop_sown where plot_id = %s", (plot,)).fetchone()
            check(row is not None and row[0] == stage and row[1] == expected,
                  f"projection is {stage} with {expected} ({row})")
            deadline = time.time() + 90
            pending = None
            while time.time() < deadline:
                pending = conn.execute(
                    "select count(*) from g2p_activity_outbox o join g2p_activity_crop_sown a "
                    "on a.activity_id = o.activity_id where a.plot_id = %s and o.status <> 'PROCESSED'",
                    (plot,)).fetchone()[0]
                if pending == 0:
                    break
                time.sleep(5)
            check(pending == 0, "Celery processed every outbox event")

    print("PASSED" if not failures else f"FAILED ({len(failures)})")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
