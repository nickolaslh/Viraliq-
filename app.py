import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests
import streamlit as st

API_BASE = "https://www.googleapis.com/youtube/v3"
DB_PATH = "shorts_tracker.sqlite3"

st.set_page_config(page_title="VIRALIQ | Shorts Discovery", page_icon="⚡", layout="wide")


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS snapshots (
            video_id TEXT NOT NULL,
            checked_at TEXT NOT NULL,
            view_count INTEGER NOT NULL,
            PRIMARY KEY (video_id, checked_at)
        )
    """)
    conn.commit()
    return conn


def yt_get(endpoint, params, api_key):
    response = requests.get(
        f"{API_BASE}/{endpoint}",
        params={**params, "key": api_key},
        timeout=30,
    )
    if response.status_code != 200:
        try:
            detail = response.json().get("error", {}).get("message", response.text)
        except Exception:
            detail = response.text
        raise RuntimeError(f"YouTube API-feil ({response.status_code}): {detail}")
    return response.json()


def duration_seconds(value):
    match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", value or "")
    if not match:
        return 0
    hours, minutes, seconds = (int(x or 0) for x in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def scan_one_topic(api_key, topic, days, per_topic):
    published_after = (
        datetime.now(timezone.utc) - timedelta(days=days)
    ).isoformat()

    search = yt_get(
        "search",
        {
            "part": "snippet",
            "type": "video",
            "q": topic,
            "order": "date",
            "publishedAfter": published_after,
            "videoDuration": "short",
            "maxResults": per_topic,
            "regionCode": "NO",
            "relevanceLanguage": "en",
        },
        api_key,
    )

    ids = [item["id"]["videoId"] for item in search.get("items", [])]
    if not ids:
        return []

    details = yt_get(
        "videos",
        {
            "part": "snippet,contentDetails,statistics",
            "id": ",".join(ids),
            "maxResults": 50,
        },
        api_key,
    )

    rows = []
    for video in details.get("items", []):
        seconds = duration_seconds(video.get("contentDetails", {}).get("duration"))
        # YouTube's API does not provide a definitive Shorts-only search filter.
        if seconds > 180:
            continue

        stats = video.get("statistics", {})
        snippet = video.get("snippet", {})
        published = snippet.get("publishedAt", "")
        try:
            age_hours = max(
                (
                    datetime.now(timezone.utc)
                    - datetime.fromisoformat(published.replace("Z", "+00:00"))
                ).total_seconds() / 3600,
                1,
            )
        except Exception:
            age_hours = 1

        views = int(stats.get("viewCount", 0))
        rows.append(
            {
                "Topic": topic,
                "Title": snippet.get("title", ""),
                "Channel": snippet.get("channelTitle", ""),
                "Published": published[:10],
                "Duration (sec)": seconds,
                "Views": views,
                "Views/hour (lifetime avg)": round(views / age_hours, 1),
                "Likes": int(stats.get("likeCount", 0)),
                "Comments": int(stats.get("commentCount", 0)),
                "Video": f"https://www.youtube.com/watch?v={video['id']}",
                "Video ID": video["id"],
            }
        )
    return rows


def scan_topics(api_key, topics, days, per_topic):
    combined = []
    errors = []

    # Run several topic searches concurrently, while keeping concurrency modest.
    with ThreadPoolExecutor(max_workers=min(5, len(topics))) as executor:
        futures = {
            executor.submit(scan_one_topic, api_key, topic, days, per_topic): topic
            for topic in topics
        }
        for future in as_completed(futures):
            topic = futures[future]
            try:
                combined.extend(future.result())
            except Exception as exc:
                errors.append(f"{topic}: {exc}")

    # A video may appear for multiple topics. Keep one row and preserve topic labels.
    unique = {}
    for row in combined:
        video_id = row["Video ID"]
        if video_id not in unique:
            unique[video_id] = row.copy()
        else:
            existing = unique[video_id]
            topics_seen = existing["Topic"].split(", ")
            if row["Topic"] not in topics_seen:
                existing["Topic"] += f", {row['Topic']}"

    return list(unique.values()), errors


st.title("⚡ VIRALIQ")
st.caption("Multi-topic YouTube Shorts discovery · MVP 1.1")

with st.sidebar:
    st.header("Scan settings")
    api_key = st.text_input(
        "YouTube Data API key",
        type="password",
        help="Your key is used for the scan. Never share it publicly.",
    )
    raw_terms = st.text_area(
        "Topics / search terms (one per line)",
        "supercars\nfootball skills\ninteresting facts\nAI technology\nfitness motivation\nanimals",
        height=170,
        help="Add several topics. VIRALIQ searches them concurrently.",
    )
    days = st.slider("Look back (days)", 1, 30, 7)
    max_per_term = st.slider("Videos per topic", 5, 50, 20, step=5)
    run = st.button("⚡ Scan all topics", type="primary", use_container_width=True)

topics = list(dict.fromkeys(
    line.strip() for line in raw_terms.splitlines() if line.strip()
))

st.info(
    "Add multiple topics, one per line. VIRALIQ will search up to 5 topics at the same time. "
    "The API's short-video filter does not prove that every result is a vertical YouTube Short."
)

if topics:
    st.caption(f"{len(topics)} topic(s) ready: " + " · ".join(topics[:10]) +
               (" · …" if len(topics) > 10 else ""))

if run:
    if not api_key.strip():
        st.error("Add your YouTube Data API key in the sidebar.")
    elif not topics:
        st.error("Add at least one topic.")
    elif len(topics) > 10:
        st.error("For this MVP, use a maximum of 10 topics per scan to help control API quota.")
    else:
        try:
            with st.spinner(f"Scanning {len(topics)} topics…"):
                rows, errors = scan_topics(
                    api_key.strip(), topics, days, max_per_term
                )

            if errors:
                st.warning("Some searches could not be completed:\n\n" + "\n".join(errors))

            if not rows:
                st.warning("No matching short videos found. Try broader topics or a longer date range.")
                st.session_state.pop("results", None)
            else:
                now = datetime.now(timezone.utc).isoformat()
                conn = db()
                for row in rows:
                    conn.execute(
                        "INSERT OR REPLACE INTO snapshots(video_id, checked_at, view_count) VALUES (?, ?, ?)",
                        (row["Video ID"], now, row["Views"]),
                    )
                conn.commit()
                conn.close()
                st.session_state["results"] = rows
                st.session_state["last_scan"] = now
                st.session_state["topics_scanned"] = topics

        except Exception as exc:
            st.error(str(exc))

rows = st.session_state.get("results", [])
if rows:
    df = pd.DataFrame(rows).sort_values(
        "Views/hour (lifetime avg)", ascending=False
    )
    c1, c2, c3 = st.columns(3)
    c1.metric("Unique videos found", len(df))
    c2.metric("Total views", f"{int(df['Views'].sum()):,}")
    c3.metric("Topics scanned", len(st.session_state.get("topics_scanned", [])))

    st.subheader("Topic overview")
    topic_rows = []
    for topic in st.session_state.get("topics_scanned", []):
        matching = df[df["Topic"].str.split(", ").apply(lambda values: topic in values)]
        topic_rows.append(
            {
                "Topic": topic,
                "Videos found": len(matching),
                "Total views": int(matching["Views"].sum()) if len(matching) else 0,
                "Top views/hour": (
                    float(matching["Views/hour (lifetime avg)"].max())
                    if len(matching) else 0
                ),
            }
        )
    st.dataframe(pd.DataFrame(topic_rows), use_container_width=True, hide_index=True)

    st.subheader("Promising recent short-video candidates")
    st.dataframe(
        df[
            [
                "Topic", "Title", "Channel", "Published", "Duration (sec)",
                "Views", "Views/hour (lifetime avg)", "Likes", "Comments", "Video",
            ]
        ],
        use_container_width=True,
        hide_index=True,
        column_config={"Video": st.column_config.LinkColumn("Open video")},
    )
    st.caption(
        "Views/hour is a lifetime average since publication, not measured recent growth. "
        "Repeated scans and stored snapshots are needed to estimate actual growth over time. "
        "YouTube's API can return short videos up to 3 minutes and does not confirm vertical format."
    )
    csv = df.to_csv(index=False).encode("utf-8")
    st.download_button(
        "Download all results as CSV",
        csv,
        "viraliq_multi_topic_results.csv",
        "text/csv",
    )
else:
    st.subheader("Your results will appear here")
    st.write("Enter your API key, add several topics, and press **Scan all topics**.")

st.divider()
st.caption("VIRALIQ MVP 1.1 · Multi-topic discovery")
