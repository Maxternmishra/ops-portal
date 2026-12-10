# Battery Smart Ops Portal

Live Ops (battery/charger 6h SLA), Tickets (USC/TF wise, status history) from your own sheets.

## Run locally
    pip install -r requirements.txt
    streamlit run app.py

## Push to GitHub
    git init
    git add app.py requirements.txt README.md
    git commit -m "ops portal"
    git branch -M main
    git remote add origin https://github.com/Maxternmishra/<repo-name>.git
    git push -u origin main

## Deploy
share.streamlit.io -> New app -> repo + app.py -> Deploy.

## Permanent storage (Streamlit Cloud)
1. Make a private Google Sheet, e.g. "Ops Store".
2. Google Cloud: enable Google Sheets API + Drive API, create a Service Account, download JSON key.
3. Share the sheet with the service account email (Editor).
4. App -> Settings -> Secrets:

       store_sheet = "Ops Store"
       BATTERY_SHEET_URL = "link of battery service sheet"
       CHARGER_SHEET_URL = "link of charger service sheet"
       TICKET_SHEET_URL = "link of ticket sheet"

       [gcp]
       type = "service_account"
       project_id = "..."
       private_key_id = "..."
       private_key = "-----BEGIN PRIVATE KEY-----\n...\n-----END PRIVATE KEY-----\n"
       client_email = "..."
       client_id = "..."
       token_uri = "https://oauth2.googleapis.com/token"

Never commit the JSON key to GitHub.
