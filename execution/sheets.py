"""read_sheet / update_sheet — Google Sheets access.

Auth resolution order:
  1. GOOGLE_SERVICE_ACCOUNT_JSON  (cloud: full JSON on one line in the env)
  2. token.json + credentials.json (local: OAuth, browser flow on first run)

CLI:  python execution/sheets.py read <spreadsheet_id> "Sheet1!A1:D20"
      python execution/sheets.py update <spreadsheet_id> "Sheet1!A1" '[["a","b"]]'
"""

import json
import sys

from google.oauth2.credentials import Credentials
from google.oauth2.service_account import Credentials as ServiceCredentials
from googleapiclient.discovery import build

from config import ROOT, get

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]


def _credentials():
    raw = get("GOOGLE_SERVICE_ACCOUNT_JSON")
    if raw:
        return ServiceCredentials.from_service_account_info(json.loads(raw), scopes=SCOPES)

    token_path = ROOT / "token.json"
    if token_path.exists():
        return Credentials.from_authorized_user_file(str(token_path), SCOPES)

    return _run_oauth_flow()


def _run_oauth_flow():
    """First local run only: opens a browser, then writes token.json."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    credentials_path = ROOT / "credentials.json"
    if not credentials_path.exists():
        raise RuntimeError(
            "No Google credentials. Either set GOOGLE_SERVICE_ACCOUNT_JSON in .env, "
            "or download OAuth client credentials to credentials.json and re-run."
        )

    flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), SCOPES)
    creds = flow.run_local_server(port=0)
    (ROOT / "token.json").write_text(creds.to_json())
    return creds


def _service():
    return build("sheets", "v4", credentials=_credentials(), cache_discovery=False)


def read_sheet(spreadsheet_id: str, range_a1: str) -> list[list[str]]:
    """Read a range. Returns rows; short rows are NOT padded by the API."""
    result = (
        _service()
        .spreadsheets()
        .values()
        .get(spreadsheetId=spreadsheet_id, range=range_a1)
        .execute()
    )
    return result.get("values", [])


def update_sheet(spreadsheet_id: str, range_a1: str, values: list[list]) -> dict:
    """Overwrite a range with `values`, anchored at the range's top-left cell."""
    result = (
        _service()
        .spreadsheets()
        .values()
        .update(
            spreadsheetId=spreadsheet_id,
            range=range_a1,
            valueInputOption="USER_ENTERED",
            body={"values": values},
        )
        .execute()
    )
    return {"updated_cells": result.get("updatedCells", 0), "range": result.get("updatedRange", "")}


def append_sheet(spreadsheet_id: str, range_a1: str, values: list[list]) -> dict:
    """Append rows below the existing data in the range's table."""
    result = (
        _service()
        .spreadsheets()
        .values()
        .append(
            spreadsheetId=spreadsheet_id,
            range=range_a1,
            valueInputOption="USER_ENTERED",
            insertDataOption="INSERT_ROWS",
            body={"values": values},
        )
        .execute()
    )
    updates = result.get("updates", {})
    return {"updated_cells": updates.get("updatedCells", 0), "range": updates.get("updatedRange", "")}


if __name__ == "__main__":
    if len(sys.argv) < 4:
        sys.exit(__doc__)

    command, sheet_id, range_a1 = sys.argv[1], sys.argv[2], sys.argv[3]

    if command == "read":
        for row in read_sheet(sheet_id, range_a1):
            print(row)
    elif command in ("update", "append"):
        rows = json.loads(sys.argv[4])
        fn = update_sheet if command == "update" else append_sheet
        print(fn(sheet_id, range_a1, rows))
    else:
        sys.exit(f"Unknown command: {command}")
