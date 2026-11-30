"""Standalone disposition push, independent of the AWS Lambda.

Does the same job the Lambda's hourly CDR-sync was supposed to do (pull
today's calls, push dispositions to Zoho) but runs on GitHub Actions
instead -- the Lambda got stuck in an AWS-side concurrency deadlock
unrelated to this code, so this exists as a working path that doesn't
depend on untangling that. Reuses the exact same fetch and push
functions the Lambda uses (src.ozonetel_cdr._fetch_day,
src.zoho_push.push_dispositions) rather than duplicating their logic.
"""
import os
import sys
from datetime import datetime, timedelta, timezone

from src.ozonetel_cdr import _fetch_day
from src.zoho_push import push_dispositions

IST = timezone(timedelta(hours=5, minutes=30))


def main():
    api_key = os.environ["OZONETEL_API_KEY"]
    username = os.environ.get("OZONETEL_USERNAME", "leadzo")
    endpoint = "https://in1-ccaas-api.ozonetel.com/ca_reports/fetchCDRDetails"

    today = datetime.now(IST).strftime("%Y-%m-%d")
    records = _fetch_day(endpoint, today, api_key, username)

    client_id = os.environ["ZOHO_CLIENT_ID"]
    client_secret = os.environ["ZOHO_CLIENT_SECRET"]
    refresh_token = os.environ["ZOHO_REFRESH_TOKEN"]
    accounts_domain = os.environ.get("ZOHO_ACCOUNTS_DOMAIN", "https://accounts.zoho.in")
    api_domain = os.environ.get("ZOHO_API_DOMAIN", "https://www.zohoapis.in")

    result = push_dispositions(records, client_id, client_secret, refresh_token, accounts_domain, api_domain)
    print(f"Fetched {len(records)} call record(s) for {today}.")
    print(f"pushed={result['pushed']} skipped={result['skipped']} errors={result['errors']}")


if __name__ == "__main__":
    sys.exit(main())
