# VIRALIQ MVP

A small Streamlit prototype for researching recent short-duration YouTube videos using the official YouTube Data API.

## Run locally or in a hosted Python workspace

```bash
pip install -r requirements.txt
streamlit run app.py --server.address 0.0.0.0 --server.port 3000
```

## API key

Create a YouTube Data API v3 key in Google Cloud Console and paste it into the password field in the app. Do not commit API keys to GitHub or put them in source code.

## Current limitations

- YouTube Data API search does not provide a definitive Shorts-only filter. This MVP uses short video duration as a proxy.
- Views/hour is lifetime views divided by hours since publication, not actual recent view velocity.
- Public metrics and API quotas are subject to YouTube API terms and limits.
- This is a prototype, not a multi-user SaaS yet. Authentication, database persistence, per-user quotas, billing, privacy policy, and production hosting must be added before offering it to customers.
