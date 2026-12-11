"""Pushes the highest-priority callback leads to Ozonetel every 5 minutes.

Zoho's own Schedule feature can't run more often than hourly, which is fine
for most of the pipeline but too slow for leads already in a live
conversation (Connected - Follow-up, Negotiation, Demo Scheduled) -- a
callback due at 2:05pm shouldn't wait until a 3:00pm hourly sweep. This
script covers only that one priority tier; `dial_scheduler` in Zoho still
runs hourly and handles everything else (New, No Response, Payment Link
Shared, Free Lead Live). Deliberately narrow, not a full re-implementation.

Mirrors dial_scheduler's campaign-routing logic exactly: no agent assigned
yet -> LeadzoStarterPack, agent already assigned -> LeadzoStarterPackFollowup.
Priority is always 90 here since this script only ever touches that tier.
"""
import os
import sys

import requests

CALLBACK_STATUSES = {"Connected - Follow-up", "Negotiation", "Demo Scheduled"}
OZONETEL_USERNAME = "leadzo"
OZONETEL_DOMAIN = "https://in1-ccaas-api.ozonetel.com"

# Zoho only has a single login -- there are no per-agent Zoho Users, so Owner
# can never distinguish which Ozonetel agent actually spoke to a lead, and the
# Agents module that was meant to bridge Owner -> Ozonetel_Agent_ID is empty.
# Last_Called_By is written directly from Ozonetel's own CDR (by
# zoho_push.py), so it's the one field that's actually agent-specific.
# Mapping it straight to the Ozonetel agent ID needed for agent-wise routing,
# instead of going through Owner/Agents at all. Update this map if agents
# change; there are only two today.
AGENT_NAME_TO_OZONETEL_ID = {
    "Rakshit Honakeri": "rakshit@leadzo.co.in",
    "Gopika Nair": "gopika.g@leadzo.co.in",
}
# Last_Called_By is sometimes typed by hand (not just written by the CDR sync),
# so match case-insensitively rather than silently losing agent-wise routing
# over a casing mismatch.
AGENT_NAME_TO_OZONETEL_ID_CI = {k.lower(): v for k, v in AGENT_NAME_TO_OZONETEL_ID.items()}


def zoho_access_token(client_id, client_secret, refresh_token, accounts_domain):
    resp = requests.post(
        f"{accounts_domain}/oauth/v2/token",
        data={
            "grant_type": "refresh_token",
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
        },
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def main():
    client_id = os.environ["ZOHO_CLIENT_ID"]
    client_secret = os.environ["ZOHO_CLIENT_SECRET"]
    refresh_token = os.environ["ZOHO_REFRESH_TOKEN"]
    accounts_domain = os.environ.get("ZOHO_ACCOUNTS_DOMAIN", "https://accounts.zoho.in")
    api_domain = os.environ.get("ZOHO_API_DOMAIN", "https://www.zohoapis.in")
    ozonetel_api_key = os.environ["OZONETEL_API_KEY"]

    access_token = zoho_access_token(client_id, client_secret, refresh_token, accounts_domain)
    headers = {"Authorization": f"Zoho-oauthtoken {access_token}", "Content-Type": "application/json"}

    # Deliberately NOT filtering on Ozonetel_Queued here. That flag means
    # "has this lead ever been pushed to Ozonetel, at any point" -- it gets
    # set True on first push and nothing ever resets it, so gating on
    # `=false` made every lead invisible to this script forever after its
    # first call, even once a brand-new callback was scheduled on it
    # (Last_Called_By + Next_Call_At set again). The real duplicate-push
    # guards are Next_Call_At <= now (below) and Dials_Today < 2 (below) --
    # Ozonetel_Queued isn't needed for correctness here, and Ozonetel's own
    # API safely no-ops with "Already Existed" if we do push a number it
    # already has queued.
    criteria = (
        "(Lead_Status:equals:Connected - Follow-up)"
        "or(Lead_Status:equals:Negotiation)"
        "or(Lead_Status:equals:Demo Scheduled)"
    )
    resp = requests.get(
        f"{api_domain}/crm/v2/Leads/search",
        headers=headers,
        params={"criteria": criteria},
        timeout=20,
    )
    if resp.status_code == 204:
        print("No candidate leads.")
        return
    resp.raise_for_status()
    candidates = resp.json().get("data", [])

    pushed = 0
    for lead in candidates:
        status = lead.get("Lead_Status", "")
        if status not in CALLBACK_STATUSES:
            continue

        phone = lead.get("Phone") or ""
        if not phone:
            continue

        next_call_at = lead.get("Next_Call_At")
        if not next_call_at:
            continue
        # Next_Call_At is ISO8601 with +05:30 offset, same as "now" in that zone --
        # plain string comparison works since both share the same format/offset.
        from datetime import datetime, timedelta, timezone
        ist = timezone(timedelta(hours=5, minutes=30))
        now_iso = datetime.now(ist).strftime("%Y-%m-%dT%H:%M:%S+05:30")
        if next_call_at > now_iso:
            continue

        dials_today = lead.get("Dials_Today") or 0
        if dials_today >= 2:
            continue

        last_called_by = lead.get("Last_Called_By") or ""
        ozonetel_agent_id = AGENT_NAME_TO_OZONETEL_ID_CI.get(last_called_by.strip().lower(), "")

        campaign_name = "LeadzoStarterPackFollowup" if ozonetel_agent_id else "LeadzoStarterPack"

        # Confirmed live against the real endpoint: JSON body (not form data),
        # apiKey as a header (not a body field).
        # Ozonetel's seller_signups mapping has exactly 3 open custom slots on
        # the agent screen pop -- used for Category, the Admin Panel link, and
        # the most recent disposition label so the agent has context before
        # the call connects. Mirrors dial_scheduler's fields exactly.
        #
        # Ozonetel's "name" field rejects "&" and "'" outright ("Please Pass
        # Valid Name", HTTP 400) -- both common in real company names ("X &
        # Associates", "Chocho cake's"). Sanitized rather than losing the push.
        safe_name = (lead.get("Company") or "").replace("&", "and").replace("'", "")

        params = {
            "userName": OZONETEL_USERNAME,
            "campaignName": campaign_name,
            "phoneNumber": phone,
            "name": safe_name,
            "priority": 90,
            "checkDuplicate": "true",
            "customFields1": lead.get("Category") or "",
            "customFields2": lead.get("Admin_Panel_URL") or "",
            "customFields3": lead.get("Last_Disposition") or "",
        }
        if ozonetel_agent_id:
            params["agentId"] = ozonetel_agent_id

        oz_resp = requests.post(
            f"{OZONETEL_DOMAIN}/ca_apis/AddCampaignData",
            json=params,
            headers={"apiKey": ozonetel_api_key},
            timeout=20,
        )
        oz_body = oz_resp.json() if oz_resp.content else {}
        oz_status = str(oz_body.get("status", "")).lower()
        oz_message = str(oz_body.get("message", "")).lower()
        # "Already Existed" means Ozonetel already has this number queued from
        # a prior call -- treat as queued, not as a failure to retry forever.
        push_ok = oz_resp.status_code == 200 and (oz_status == "success" or "already existed" in oz_message)
        if not push_ok:
            print(f"Ozonetel push failed for lead {lead.get('id')}: {oz_resp.status_code} {oz_resp.text[:300]}")
            continue

        update_resp = requests.put(
            f"{api_domain}/crm/v2/Leads/{lead['id']}",
            headers=headers,
            json={"data": [{"Ozonetel_Queued": True}], "trigger": ["workflow"]},
            timeout=20,
        )
        if update_resp.status_code == 200:
            pushed += 1
        else:
            print(f"Zoho update failed for lead {lead.get('id')}: {update_resp.status_code} {update_resp.text[:300]}")

    print(f"Pushed {pushed} urgent callback lead(s).")


if __name__ == "__main__":
    sys.exit(main())
