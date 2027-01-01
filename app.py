import os
import re
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests
import streamlit as st

API = "https://www.googleapis.com/youtube/v3"

st.set_page_config(page_title="VIRALIQ", page_icon="⚡", layout="wide")

def duration_seconds(value):
    m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", value or "")
    if not m:
        return 0
    h, minute, sec = (int(x or 0) for x in m.groups())
    return h * 3600 + minute * 60 + sec

def yt_get(endpoint, params, key):
    r = requests.get(f"{API}/{endpoint}", params={**params, "key": key}, timeout=30)
    if r.status_code != 200:
        try:
            msg = r.json().get("error", {}).get("message", r.text)
        except Exception:
            msg = r.text
        raise RuntimeError(f"YouTube API error {r.status_code}: {msg}")
    return r.json()

def search_recent_short_videos(key, topics, days, per_topic):
    after = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    found = {}
    for topic in topics:
        result = yt_get("search", {
            "part": "snippet", "type": "video", "q": topic,
            "order": "date", "publishedAfter": after,
            "videoDuration": "short", "maxResults": per_topic,
            "regionCode": "US", "relevanceLanguage": "en"
        }, key)
        ids = [x["id"]["videoId"] for x in result.get("items", [])]
        if not ids:
            continue
        details = yt_get("videos", {
            "part": "snippet,contentDetails,statistics",
            "id": ",".join(ids), "maxResults": 50
        }, key)
        for v in details.get("items", []):
            seconds = duration_seconds(v.get("contentDetails", {}).get("duration"))
            # Duration is only a proxy: YouTube's API does not confirm Shorts format.
            if seconds > 180:
                continue
            s = v.get("statistics", {})
            published = v["snippet"].get("publishedAt", "")
            try:
                dt = datetime.fromisoformat(published.replace("Z", "+00:00"))
                age_hours = max((datetime.now(timezone.utc) - dt).total_seconds()/3600, 1)
            except Exception:
                age_hours = 1
            views = int(s.get("viewCount", 0))
            found[v["id"]] = {
                "Title": v["snippet"].get("title", ""),
                "Channel": v["snippet"].get("channelTitle", ""),
                "Published": published[:10],
                "Duration (sec)": seconds,
                "Views": views,
                "Avg views/hour since upload": round(views / age_hours, 1),
                "Likes": int(s.get("likeCount", 0)),
                "Comments": int(s.get("commentCount", 0)),
                "URL": f"https://www.youtube.com/watch?v={v['id']}"
            }
    return pd.DataFrame(found.values())

st.title("⚡ VIRALIQ")
st.caption("YouTube Shorts research · MVP")
st.write("Discover recent short-form videos, compare public metrics, and build a shortlist of ideas.")

with st.sidebar:
    st.header("Scan settings")
    api_key = st.text_input("YouTube Data API key", type="password")
    topics_text = st.text_area(
        "Topics (one per line)",
        "supercars\nfootball skills\ninteresting facts\nAI technology\nfitness motivation\nanimals"
    )
    days = st.slider("Published within (days)", 1, 30, 7)
    per_topic = st.slider("Results per topic", 5, 50, 20, 5)
    scan = st.button("Scan YouTube", type="primary", use_container_width=True)

if scan:
    topics = [x.strip() for x in topics_text.splitlines() if x.strip()]
    if not api_key:
        st.error("Enter your YouTube Data API key.")
    elif not topics:
        st.error("Enter at least one topic.")
    else:
        try:
            with st.spinner("Searching public YouTube data..."):
                df = search_recent_short_videos(api_key.strip(), topics, days, per_topic)
            if df.empty:
                st.warning("No matching videos found. Try broader topics or a longer date range.")
            else:
                st.session_state["df"] = df.sort_values("Avg views/hour since upload", ascending=False)
        except Exception as e:
            st.error(str(e))

if "df" in st.session_state:
    df = st.session_state["df"]
    a, b, c = st.columns(3)
    a.metric("Videos found", len(df))
    b.metric("Combined views", f"{int(df['Views'].sum()):,}")
    c.metric("Channels found", df["Channel"].nunique())
    st.subheader("Recent video opportunities")
    st.dataframe(
        df, use_container_width=True, hide_index=True,
        column_config={"URL": st.column_config.LinkColumn("Open video")}
    )
    st.download_button(
        "Export CSV", df.to_csv(index=False).encode("utf-8"),
        "viraliq_candidates.csv", "text/csv"
    )
    st.info(
        "Important: the YouTube API does not identify Shorts directly. "
        "This prototype filters short-duration videos (up to 3 minutes), so some results may not be Shorts. "
        "Views/hour is a lifetime average, not a measured recent growth rate."
    )
else:
    st.subheader("Your research workspace")
    st.write("Choose topics in the sidebar and run your first scan.")

st.divider()
st.caption("VIRALIQ MVP · Public metadata only · No video downloading or reposting")
